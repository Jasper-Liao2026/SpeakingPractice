"""T008 原版 Node 与 Python 离线对照。固定英文样本仅在内存流转。"""

import asyncio
import json
import os
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from speaking_practice.commands import Sandbox
from speaking_practice.protocol import Frame
from speaking_practice.providers.vault import Vault
from speaking_practice.speech import Speech
from speaking_practice.speech.frames import MAX_FRAME, PARTIAL
from speaking_practice.speech.wav import RATE, header, validate_wav
from speaking_practice.storage.store import Store

ROOT = Path(__file__).resolve().parents[2] / "src-tauri/speech"
SAMPLES = ["Yesterday I go shopping.", "Pretty good!"]


class Node:
    """复用原版进程与四字节帧协议。"""

    def __init__(self):
        self.workers: dict[str, asyncio.subprocess.Process] = {}

    async def infer(self, mode: str, data: bytes, progress: list[str]) -> bytes:
        async with asyncio.timeout(90):
            if mode not in self.workers:
                self.workers[mode] = await asyncio.create_subprocess_exec(
                    ROOT / "node.exe",
                    "speech-worker.cjs",
                    mode,
                    cwd=ROOT,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    env={
                        k: os.environ[k]
                        for k in ("SystemRoot", "TMP", "TEMP")
                        if k in os.environ
                    },
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            worker = self.workers[mode]
            assert worker.stdout and worker.stdin
            worker.stdin.write(struct.pack("<I", len(data)) + data)
            await worker.stdin.drain()
            while True:
                (flags,) = struct.unpack("<I", await worker.stdout.readexactly(4))
                size = flags & ~PARTIAL
                assert size <= MAX_FRAME
                result = await worker.stdout.readexactly(size)
                if not flags & PARTIAL:
                    return result
                progress.append(result.decode())

    async def close(self) -> None:
        for worker in self.workers.values():
            if worker.returncode is None:
                worker.kill()
            await worker.communicate()


def recording(seconds: int, *clips: tuple[int, bytes]) -> bytes:
    data = np.zeros(seconds * RATE, dtype="<i2")
    for start, wav in clips:
        pcm = np.frombuffer(wav, dtype="<i2", offset=44)
        voice = pcm[: pcm.size // 3 * 3].reshape(-1, 3)[:, ::2].flatten()
        offset = start * RATE if start >= 0 else data.size - voice.size
        data[offset : offset + voice.size] = voice
    return header(RATE, data.nbytes) + data.tobytes()


def elapsed(start: float) -> int:
    return round((perf_counter() - start) * 1000)


async def check_preview(
    speech: Speech, wav: bytes, expected: str, partials: list[str]
) -> None:
    """复用对照样本走命令层，只有确认时才允许写入测试目录。"""

    async def deny(_frame: Frame) -> None:
        raise AssertionError("录音预览不能访问凭据")

    events: list[object] = []

    async def progress(value: object) -> None:
        events.append(value)

    with TemporaryDirectory() as temp:
        root = Path(temp)
        app = Sandbox(Vault("test", deny), root, speech)
        try:
            key = await app.dispatch("begin_preview", {}, b"", progress)
            before = speech._vad.request, speech._asr.request
            text = await app.dispatch("preview", {"id": key}, wav, progress)
            assert text == expected and events == partials
            assert not list(root.iterdir())
            counts = speech._vad.request, speech._asr.request
            assert counts == (before[0], before[1] + 1)
            row = await app.dispatch("confirm_preview", {"id": key}, b"", progress)
            assert isinstance(row, dict) and row["text"] == text
            assert row["detected"] and row["seconds"] == 60
            assert await app.dispatch("audio", {"id": row["id"]}, b"", progress) == wav
            assert (await app.storage.run(Store.snapshot))["messages"] == [row]
            assert counts == (speech._vad.request, speech._asr.request)
            print(
                "preview: 60s, 2 partials, 1 saved, original WAV, no repeat inference"
            )
        finally:
            await app.storage.close()


async def compare(old: Node, new: Speech) -> None:
    clips = []
    generated = []
    for sample in SAMPLES:
        start = perf_counter()
        ref = await old.infer("tts", sample.encode(), [])
        old_ms = elapsed(start)
        start = perf_counter()
        actual = await new.synthesize(sample)
        new_ms = elapsed(start)
        validate_wav(ref, 24_000)
        validate_wav(actual, 24_000)
        # Kokoro 重复生成时波形和尾部静音长度会变化，同时记录原版自身波动。
        repeat = await old.infer("tts", sample.encode(), [])
        reference = np.frombuffer(ref, dtype="<i2", offset=44).astype(np.int32)
        pcm = np.frombuffer(actual, dtype="<i2", offset=44)
        again = np.frombuffer(repeat, dtype="<i2", offset=44)
        size = min(reference.size, pcm.size, again.size)
        diff = np.abs(reference[:size] - pcm[:size])
        control = np.abs(reference[:size] - again[:size])
        print(
            json.dumps(
                {
                    "text": sample,
                    "rate": 24_000,
                    "nodeFrames": reference.size,
                    "pythonFrames": pcm.size,
                    "nodeRepeatFrames": again.size,
                    "nodeMs": old_ms,
                    "pythonMs": new_ms,
                    "differentSamples": int(np.count_nonzero(diff)),
                    "meanAbsDiff": round(float(np.mean(diff)), 3),
                    "maxAbsDiff": int(np.max(diff)),
                    "nodeRepeatMeanAbsDiff": round(float(np.mean(control)), 3),
                }
            )
        )
        clips.append(ref)
        generated.append(actual)

    a, b = clips
    for label, wav, expected in [
        ("silence", recording(10), []),
        ("10s", recording(10, (0, a)), [SAMPLES[0]]),
        ("pause", recording(10, (0, a), (5, b)), SAMPLES),
        ("60s", recording(60, (0, a), (29, b), (-1, a)), [*SAMPLES, SAMPLES[0]]),
        ("python-tts", recording(10, (0, generated[0]), (5, generated[1])), SAMPLES),
    ]:
        before: list[str] = []
        after: list[str] = []

        async def progress(text: str, seen: list[str] = after) -> None:
            seen.append(text)

        start = perf_counter()
        vad = await old.infer("vad", wav, [])
        old_vad = elapsed(start)
        transcript = (await old.infer("asr", wav, before)).decode() if expected else ""
        old_ms = elapsed(start)
        start = perf_counter()
        present = await new.detect(wav)
        new_vad = elapsed(start)
        text = await new.transcribe(wav, progress) if expected else ""
        new_ms = elapsed(start)
        print(
            json.dumps(
                {
                    "case": label,
                    "rate": RATE,
                    "seconds": (len(wav) - 44) / 32000,
                    "nodeVadMs": old_vad,
                    "pythonVadMs": new_vad,
                    "nodeTotalMs": old_ms,
                    "pythonTotalMs": new_ms,
                    "nodeText": transcript,
                    "pythonText": text,
                    "nodeProgress": before,
                    "pythonProgress": after,
                }
            )
        )
        assert present is bool(expected) and vad == bytes([present])
        assert transcript.lower() == text.lower()
        assert [s.lower() for s in before] == [s.lower() for s in after]
        assert len(after) == max(0, len(expected) - 1)
        assert all(text.startswith(part + " ") for part in after)
        if label == "60s":
            await check_preview(new, wav, text, after)
        assert "".join(c for c in text.lower() if c.isalnum()) == "".join(
            c for c in "".join(expected).lower() if c.isalnum()
        )
    workers = [new._vad.process, new._asr.process, new._tts.process]
    assert len({worker.pid for worker in workers if worker}) == 3
    await new.close()
    assert all(worker and worker.returncode is not None for worker in workers)


async def main() -> None:
    old, new = Node(), Speech(ROOT)
    try:
        await compare(old, new)
    finally:
        await asyncio.gather(old.close(), new.close())


if __name__ == "__main__":
    asyncio.run(main())
