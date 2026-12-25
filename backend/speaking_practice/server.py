"""T004 私有管道。事件循环独占请求表，阻塞读写分属两个线程。"""

import asyncio
import json
import sys
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from itertools import count
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from .commands import Commands
from .errors import Rejected
from .protocol import MAX_BLOCK, Frame, encode, read_frame
from .providers.vault import VAULT_START, Vault, VaultError
from .speech import Speech
from .speech.service import Progress
from .speech.wav import header


class Runtime(Enum):
    DEVELOPMENT = "sandbox-1"
    ISOLATED = "candidate-test-1"
    INSTALLED = "candidate-1"


HELLO = {
    "build": Runtime.DEVELOPMENT.value,
    "capabilities": ["binary", "cancel", "progress", "vault"],
}
MAX_REQUESTS = 64
MAX_INPUT = 1_920_044
MAX_OUTPUT = 128 << 20


def _check(condition: bool) -> None:
    if not condition:
        raise ValueError("管道协议不兼容")


def _write(stream: BinaryIO, frame: Frame) -> None:
    data = memoryview(encode(frame))
    while data:
        sent = stream.write(data)
        if not sent:
            raise BrokenPipeError
        data = data[sent:]
    stream.flush()


class Writer:
    """各命令等待本帧发送成功再推进序号，控制帧可越过其他命令的二进制块。"""

    def __init__(self) -> None:
        self.counter = count()
        self.queue: asyncio.PriorityQueue[
            tuple[int, int, Frame, asyncio.Future[None]]
        ] = asyncio.PriorityQueue(MAX_REQUESTS + 1)

    async def send(self, frame: Frame) -> None:
        sent = asyncio.get_running_loop().create_future()
        self.queue.put_nowait(
            (int(frame.kind == "chunk"), next(self.counter), frame, sent)
        )
        await sent

    async def run(self, stream: BinaryIO) -> None:
        while True:
            _, _, frame, sent = await self.queue.get()
            await asyncio.to_thread(_write, stream, frame)
            if not sent.done():
                sent.set_result(None)


@dataclass
class Call:
    first: Frame
    writer: Writer
    remaining: int
    body: bytearray = field(default_factory=bytearray)
    next_chunk: int = 1
    next_reply: int = 0
    cancelled: bool = False
    task: asyncio.Task[None] | None = None
    interruptible: bool = False

    def check_active(self) -> None:
        if self.cancelled:
            raise Rejected()

    async def send(
        self, kind: str, data: dict[str, object], block: bytes = b""
    ) -> None:
        self.interruptible = False
        head = self.first
        # 帧入队后，即使业务子任务在等待写回时作废，终态仍须使用下一序号。
        seq = self.next_reply
        self.next_reply += 1
        await self.writer.send(
            Frame(
                head.generation,
                head.request,
                head.operation,
                kind,
                seq,
                data,
                block,
            )
        )

    async def progress(self, value: object) -> None:
        self.check_active()
        await self.send("progress", {"value": value})
        self.check_active()
        self.interruptible = True

    async def execute(self, commands: Commands) -> None:
        try:
            self.check_active()
            self.interruptible = True
            args = self.first.data["args"]
            assert isinstance(args, dict)
            result = await commands.dispatch(
                self.first.operation, args, bytes(self.body), self.progress
            )
            self.interruptible = False
            self.body.clear()
            try:
                await self.finish(result)
            finally:
                # 取消可能发生在回复提交后、最后一块应答送达前。
                if self.cancelled and self.first.operation == "stream_chat":
                    assert isinstance(result, dict)
                    commands.abandon_audio(result["id"])
        except VaultError:
            await self.send("error", {"code": "vault"})
        except Rejected as error:
            await self.send("error", {"code": error.code})
        except asyncio.CancelledError:
            if not self.cancelled:
                raise
            await self.send("error", {"code": "cancelled"})
        except Exception:  # noqa: BLE001 业务异常禁止把原始请求或异常正文带入应答。
            await self.send("error", {"code": "internal"})

    async def finish(self, value: object) -> None:
        if isinstance(value, bytes):
            payload, fmt = value, "wav"
        else:
            payload = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
            fmt = "json"
        if len(payload) > MAX_OUTPUT:
            raise Rejected("internal")
        for start in range(0, len(payload), MAX_BLOCK):
            self.check_active()
            await self.send("chunk", {}, payload[start : start + MAX_BLOCK])
        self.check_active()
        await self.send("success", {"bytes": len(payload), "format": fmt})


class _FixtureSpeech:
    """仅供命令契约重放。网页和管道不能切换识别器。"""

    async def recognize(self, wav: bytes, progress: Progress) -> str | None:
        if not await self.detect(wav):
            return None
        return await self.transcribe(wav, progress)

    async def detect(self, wav: bytes) -> bool:
        return any(wav[44:])

    async def transcribe(self, wav: bytes, progress: Progress | None = None) -> str:
        if progress:
            await progress("I go")
        return "I go shopping."

    async def synthesize(self, text: str) -> bytes:
        # 仅用于重放 T001 固定的 24 kHz 基线字节。
        pcm = (b"\0\x02" * 20 + b"\0\xfe" * 20) * 60
        return header(24_000, len(pcm)) + pcm

    async def close(self) -> None:
        pass


class Server:
    def __init__(
        self,
        hello: Frame,
        *,
        fixture_speech: bool = False,
        runtime: Runtime = Runtime.DEVELOPMENT,
    ):
        _check(not fixture_speech or runtime is Runtime.DEVELOPMENT)
        self.identity = {**HELLO, "build": runtime.value}
        self.writer = Writer()
        self.generation = hello.generation
        self.latest = hello.request
        self.vault = Vault(self.generation, self.writer.send)
        self.pending: dict[int, Call] = {}
        self.discarded: deque[tuple[int, str]] = deque(maxlen=MAX_REQUESTS)
        args = hello.data["args"]
        assert isinstance(args, dict)
        self.speech = (
            _FixtureSpeech() if fixture_speech else Speech(Path(args["models"]))
        )
        self.commands = Commands(
            self.vault,
            Path(args["root"]),
            self.speech,
            isolated=runtime is not Runtime.INSTALLED,
            replay=fixture_speech,
        )

    def accept(self, frame: Frame, group: asyncio.TaskGroup) -> None:
        _check(frame.generation == self.generation)
        key, op = frame.request, frame.operation
        if frame.kind != "chunk":
            _check(not frame.seq and not frame.payload)
        if frame.kind == "vault_result":
            self.vault.accept(frame)
            return
        if frame.kind == "request":
            _check(self.latest < key < VAULT_START and op != "hello")
            _check(len(self.pending) < MAX_REQUESTS)
            size = request_size(frame)
            self.latest = key
            call = self.pending[key] = Call(frame, self.writer, size)
        elif frame.kind == "chunk":
            _check(not frame.data and bool(frame.payload))
            if (key, op) in self.discarded:
                return
            call = self.pending[key]
            _check(call.first.operation == op and frame.seq == call.next_chunk)
            _check(len(frame.payload) <= call.remaining)
            call.next_chunk += 1
            call.remaining -= len(frame.payload)
            call.body.extend(frame.payload)
        elif frame.kind == "cancel":
            _check(key <= self.latest and not frame.data)
            if key not in self.pending:
                return
            call = self.pending[key]
            _check(call.first.operation == op)
            if call.cancelled:
                return
            call.cancelled = True
            if call.remaining:
                self.discarded.append((key, op))
                call.body.clear()
            if call.task:
                if call.interruptible:
                    call.task.cancel()
                return
        else:
            raise ValueError("不支持的输入帧")
        if not call.remaining or call.cancelled:
            call.task = group.create_task(self._run(call))

    async def _run(self, call: Call) -> None:
        try:
            await call.execute(self.commands)
        finally:
            self.pending.pop(call.first.request)

    async def serve(self, hello: Frame, source: BinaryIO, sink: BinaryIO) -> None:
        try:
            await self._serve(hello, source, sink)
        finally:
            await asyncio.gather(self.speech.close(), self.commands.storage.close())

    async def _serve(self, hello: Frame, source: BinaryIO, sink: BinaryIO) -> None:
        async with asyncio.TaskGroup() as group:
            writer = group.create_task(self.writer.run(sink))
            await Call(hello, self.writer, 0).finish(self.identity)
            while (frame := await asyncio.to_thread(read_frame, source)) is not None:
                self.accept(frame, group)
            for call in self.pending.values():
                if call.task:
                    call.cancelled = False  # 退出时停止写帧，不再发送取消应答。
                    call.task.cancel()
            writer.cancel()


def request_size(frame: Frame) -> int:
    _check(
        set(frame.data) == {"args", "bytes"} and isinstance(frame.data["args"], dict)
    )
    size = frame.data["bytes"]
    if type(size) is not int or not 0 <= size <= MAX_INPUT:
        raise ValueError("请求长度错误")
    _check((frame.operation == "preview") == (size > 0))
    return size


def handshake(hello: Frame, runtime: Runtime = Runtime.DEVELOPMENT) -> None:
    _check(hello.kind == "request" and hello.operation == "hello")
    _check(
        hello.request < VAULT_START and str(UUID(hello.generation)) == hello.generation
    )
    _check(not hello.seq and not hello.payload and request_size(hello) == 0)
    args = hello.data["args"]
    assert isinstance(args, dict)
    _check(set(args) == {"build", "capabilities", "root", "models"})
    _check(
        args["build"] == runtime.value and args["capabilities"] == HELLO["capabilities"]
    )
    for name in ("root", "models"):
        _check(isinstance(args[name], str))
        folder = Path(args[name])
        _check(folder.is_absolute() and folder.is_dir())
    if runtime is not Runtime.DEVELOPMENT:
        # Tauri、Windows 和冻结引导器可能对同一目录使用不同的长路径前缀。
        _check(Path(args["models"]).samefile(Path(sys.executable).parent / "speech"))
        root = Path(args["root"])
        if runtime is Runtime.INSTALLED:
            _check(root.name == "com.jasperliao.speakingpractice")
        else:
            _check(root.name.startswith("SpeakingPractice-test-"))


def run(
    source: BinaryIO,
    sink: BinaryIO,
    *,
    fixture_speech: bool = False,
    runtime: Runtime = Runtime.DEVELOPMENT,
) -> None:
    hello = read_frame(source)
    if hello is None:
        raise EOFError
    handshake(hello, runtime)
    args = hello.data["args"]
    assert isinstance(args, dict)
    root = Path(args["root"])
    _check(root.samefile(Path.cwd()))
    if runtime is Runtime.DEVELOPMENT:
        _check(root.name.startswith("SpeakingPractice-test-"))
    server = Server(hello, fixture_speech=fixture_speech, runtime=runtime)
    asyncio.run(server.serve(hello, source, sink))
