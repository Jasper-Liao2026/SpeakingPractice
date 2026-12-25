"""单个主事件循环下，三种推理分别排队、按需启动和独立回收。"""

import asyncio
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from .frames import HEAD, MAX_FRAME, PARTIAL, SILENCE, frame
from .wav import validate_recording, validate_wav

TIMEOUT = 90.0
PROBLEM = "本地语音组件不可用，请重试。若仍失败，请重新安装完整应用。"
NO_ENGLISH = "未识别到英语，请重试或靠近麦克风重新录音。"
Progress = Callable[[str], Awaitable[None]]


class SpeechError(Exception):
    """只携带固定的本地提示。"""


def _command(mode: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--worker", mode]
    # 跳过 Windows venv 启动器，保证超时终止的是执行推理的进程。
    return [
        getattr(sys, "_base_executable", sys.executable),
        "-I",
        "-B",
        "-S",
        str(Path(__file__).with_name("worker.py").resolve()),
        mode,
    ]


class _Slot:
    def __init__(self, root: Path, mode: str):
        self.root, self.mode = root, mode
        self.lock = asyncio.Lock()
        self.process: asyncio.subprocess.Process | None = None
        self._active: asyncio.Task[bytes | None] | None = None
        self.request = 0
        self.closed = False

    async def _spawn(self) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            *_command(self.mode),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=self.root,
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={
                k: os.environ[k]
                for k in ("SystemRoot", "TMP", "TEMP")
                if k in os.environ
            },
        )

    async def _stop(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        # 若取消时 stdout 的读取缓冲已满，单独 wait 会一直等待读端恢复。
        await process.communicate()

    async def close(self) -> None:
        self.closed = True
        if self._active:
            self._active.cancel()
        async with self.lock:
            await self._stop()

    async def infer(
        self, data: bytes, progress: Progress | None = None
    ) -> bytes | None:
        if not 0 < len(data) <= MAX_FRAME:
            raise SpeechError(PROBLEM)
        try:
            # 排队、启动、写管道和读取共用时限。未取到锁时不能回收别人的进程。
            async with asyncio.timeout(TIMEOUT), self.lock:
                if self.closed:
                    raise SpeechError(PROBLEM)
                try:
                    # 空闲期已退出时可在发送前重建。发送后出错不重放。
                    if self.process is not None and self.process.returncode is not None:
                        await self._stop()
                    if self.process is None:
                        self.process = await self._spawn()
                    if self.closed:
                        raise SpeechError(PROBLEM)
                    self._active = asyncio.create_task(
                        self._exchange(self.process, data, progress)
                    )
                    return await self._active
                except BaseException:
                    # 回调中断或取消也要丢弃该进程，防止下次读到旧录音的结果。
                    await self._stop()
                    raise
                finally:
                    self._active = None
        except (ValueError, OSError, EOFError):
            raise SpeechError(PROBLEM) from None

    async def _exchange(
        self,
        process: asyncio.subprocess.Process,
        data: bytes,
        progress: Progress | None,
    ) -> bytes | None:
        sink, source = process.stdin, process.stdout
        assert sink is not None and source is not None
        self.request = self.request % 0xFFFFFFFF + 1
        sink.write(frame(self.request, data))
        await sink.drain()
        previous = ""
        while True:
            request, flags = HEAD.unpack(await source.readexactly(HEAD.size))
            if request != self.request:
                raise ValueError
            if flags == SILENCE and self.mode == "asr" and not previous:
                return None
            size = flags & ~PARTIAL
            partial = bool(flags & PARTIAL)
            if size > MAX_FRAME or (partial and self.mode != "asr"):
                raise ValueError
            result = await source.readexactly(size)
            if self.mode == "asr":
                text = result.decode()
                if previous and not (
                    text.startswith(previous + " ")
                    or (not partial and text == previous)
                ):
                    raise ValueError
                if partial:
                    if not text:
                        raise ValueError
                    previous = text
                    if progress:
                        await progress(text)
                    continue
            elif self.mode == "vad":
                if result not in (b"\0", b"\1"):
                    raise ValueError
            else:
                validate_wav(result, 24_000)
            return result


class Speech:
    def __init__(self, root: Path):
        if not root.is_absolute():
            raise ValueError("需要绝对模型路径")
        self._vad = _Slot(root, "vad")
        self._asr = _Slot(root, "asr")
        self._tts = _Slot(root, "tts")

    async def detect(self, wav: bytes) -> bool:
        validate_recording(wav)
        return await self._vad.infer(wav) == b"\1"

    async def recognize(
        self, wav: bytes, progress: Progress | None = None
    ) -> str | None:
        validate_recording(wav)
        result = await self._asr.infer(wav, progress)
        if result is None:
            return None
        text = result.decode()
        if not any(c.isascii() and c.isalnum() for c in text):
            raise SpeechError(NO_ENGLISH)
        return text

    async def transcribe(self, wav: bytes, progress: Progress | None = None) -> str:
        text = await self.recognize(wav, progress)
        if text is None:
            raise SpeechError(NO_ENGLISH)
        return text

    async def synthesize(self, text: str) -> bytes:
        if not text.strip():
            raise SpeechError("没有可朗读的内容。")
        audio = await self._tts.infer(text.encode())
        assert audio is not None  # 仅转写进程允许静音终态。
        return audio

    async def close(self) -> None:
        await asyncio.gather(self._vad.close(), self._asr.close(), self._tts.close())
