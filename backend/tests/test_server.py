"""验证分帧和异步请求调度，不加载正式程序、语音模型或账号。"""

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from uuid import uuid4

import pytest

from speaking_practice.protocol import MAX_BLOCK, Frame
from speaking_practice.server import HELLO, MAX_INPUT, VAULT_START, Server, handshake
from speaking_practice.speech import SpeechError
from speaking_practice.speech.service import NO_ENGLISH
from speaking_practice.storage.store import Store

BASE = Path(__file__).resolve().parents[2] / "specs/002-python-backend/baseline"


def start(root: Path) -> Frame:
    args = {**HELLO, "root": str(root), "models": str(root)}
    return Frame(str(uuid4()), 1, "hello", "request", 0, {"args": args, "bytes": 0})


class Client:
    """在事件循环内模拟宿主，主动控制读取进度和取消时机。"""

    def __init__(self, root: Path):
        self.hello = start(root)
        self.server = Server(self.hello, fixture_speech=True)
        self.group = asyncio.TaskGroup()
        self.last = 1
        self.last_vault = VAULT_START - 1

    async def __aenter__(self) -> Self:
        await self.group.__aenter__()
        return self

    async def __aexit__(
        self,
        tp: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            await self.group.__aexit__(tp, exc, tb)
        finally:
            await self.server.commands.storage.close()

    def input(self, frame: Frame) -> None:
        self.server.accept(frame, self.group)

    def request(self, operation: str, args: dict[str, Any], size: int = 0) -> Frame:
        self.last += 1
        frame = Frame(
            self.hello.generation,
            self.last,
            operation,
            "request",
            0,
            {"args": args, "bytes": size},
        )
        self.input(frame)
        return frame

    async def next(self) -> Frame:
        async with asyncio.timeout(3):
            while True:
                _, _, frame, sent = await self.server.writer.queue.get()
                sent.set_result(None)
                assert frame.generation == self.hello.generation
                if frame.kind != "vault":
                    return frame
                assert frame.request > self.last_vault
                self.last_vault = frame.request
                assert frame.operation in ("configured", "read")
                assert frame.data["slot"] in ("deepseek", "soe")
                value = (
                    True
                    if frame.operation == "configured"
                    else (
                        "mock-key"
                        if frame.data["slot"] == "deepseek"
                        else '["mockId","mock-key"]'
                    )
                )
                self.input(replace(frame, kind="vault_result", data={"value": value}))

    async def result(self, request: Frame) -> dict[str, Any]:
        events = []
        chunks = bytearray()
        seq = 0
        while True:
            item = await self.next()
            assert (item.request, item.operation, item.seq) == (
                request.request,
                request.operation,
                seq,
            )
            seq += 1
            match item.kind:
                case "progress":
                    assert not chunks
                    events.append(item.data["value"])
                case "chunk":
                    assert 0 < len(item.payload) <= MAX_BLOCK
                    chunks.extend(item.payload)
                case "error":
                    return {"error": item.data["code"]}
                case "success":
                    assert item.data["bytes"] == len(chunks)
                    content = (
                        bytes(chunks)
                        if item.data["format"] == "wav"
                        else json.loads(chunks)
                    )
                    return {"result": content, "events": events}
                case _:
                    pytest.fail("非预期应答")

    async def send(self, command: str, args: dict[str, Any], blob: bytes = b"") -> Any:
        request = self.request(command, args, len(blob))
        for i in range(0, len(blob), MAX_BLOCK):
            self.input(
                replace(
                    request,
                    kind="chunk",
                    data={},
                    seq=i // MAX_BLOCK + 1,
                    payload=blob[i : i + MAX_BLOCK],
                )
            )
        return await self.result(request)


def test_cancel_during_committed_reply_still_allows_audio_retry(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with Client(tmp_path) as client:
            key = (await client.send("add", {"text": "Hi"}))["result"]["id"]
            chat = client.request("stream_chat", {"id": key})
            for _ in range(3):
                assert (await client.next()).kind == "progress"
            _, _, chunk, sent = await client.server.writer.queue.get()
            assert chunk.kind == "chunk"
            rid = json.loads(chunk.payload)["id"]
            client.input(replace(chat, kind="cancel", data={}))
            sent.set_result(None)
            terminal = await client.next()
            assert terminal.kind == "error" and terminal.data == {"code": "cancelled"}
            assert not client.server.commands.sentences
            await client.send("remove", {"id": key})
            retry = await client.send("process", {"id": rid, "stage": "synthesize"})
            assert retry["result"]["audio"]
            [saved] = (await client.send("snapshot", {}))["result"]["messages"]
            assert saved["id"] == rid and saved["text"] == "Pretty good!"

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_large_data_and_explicit_clear(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with Client(tmp_path) as client:
            for _ in range(21):
                await client.send("add", {"text": "练习" * 2300})
            assert await client.send("remove", {}) == {"error": "invalid"}
            assert len((await client.send("snapshot", {}))["result"]["messages"]) == 21
            draft = (await client.send("begin_preview", {}))["result"]
            blob = bytearray((BASE / "16000.wav").read_bytes())
            blob.extend(bytes(MAX_INPUT - len(blob)))
            blob[4:8] = (len(blob) - 8).to_bytes(4, "little")
            blob[40:44] = (len(blob) - 44).to_bytes(4, "little")
            await client.send("preview", {"id": draft}, bytes(blob))
            msg = (
                await client.send("confirm_preview", {"id": draft, "consent": None})
            )["result"]
            assert (await client.send("audio", {"id": msg["id"]}))["result"] == blob
            await client.send("remove", {"id": None})
            assert (await client.send("snapshot", {}))["result"]["messages"] == []

    asyncio.run(exercise())


@pytest.mark.parametrize("action", ["topic", "clear"])
def test_reset_only_invalidates_draft_after_storage_success(
    tmp_path: Path, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failed(*_args: object) -> None:
        raise OSError

    async def exercise() -> None:
        async with Client(tmp_path) as client:
            old = (await client.send("add", {"text": "keep"}))["result"]
            key = (await client.send("begin_preview", {}))["result"]
            await client.send("preview", {"id": key}, (BASE / "16000.wav").read_bytes())
            change = {"action": "topic", "value": "", "secretId": ""}
            with monkeypatch.context() as patch:
                if action == "topic":
                    patch.setattr(Store, "configure", failed)
                    result = await client.send("configure", change)
                else:
                    patch.setattr(Store, "remove", failed)
                    result = await client.send("remove", {"id": None})
                assert result == {"error": "storage"}
            assert client.server.commands.preview._require(key).ready
            if action == "topic":
                assert (await client.send("configure", change))["result"] is None
            else:
                assert (await client.send("remove", {"id": None}))["result"] is None
            assert (await client.send("confirm_preview", {"id": key})) == {
                "error": "cancelled"
            }
            state = (await client.send("snapshot", {}))["result"]
            assert state["messages"] == ([old] if action == "topic" else [])
            assert state["settings"]["topic"] == (2 if action == "topic" else 1)
            assert not list((tmp_path / "audio").iterdir())

    asyncio.run(exercise())


def test_legacy_recording_only_recognized_on_demand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        wav = (BASE / "16000.wav").read_bytes()
        async with Client(tmp_path) as client:
            storage = client.server.commands.storage
            row = await storage.run(Store.add, "legacy", wav)
            key = row["id"]
            await storage.run(Store.stage, key, "transcribe", "")
            await storage.run(Store.stage, key, "detect", False)
        async with Client(tmp_path) as client:
            state = (await client.send("snapshot", {}))["result"]
            assert (
                not state["messages"][0]["detected"]
                and not state["messages"][0]["text"]
            )
            args = {"id": key, "stage": "transcribe"}
            assert await client.send("process", args) == {"error": "cancelled"}
            detected = await client.send("process", {"id": key, "stage": "detect"})
            assert detected["result"]["detected"] and not detected["result"]["text"]

            async def empty(_wav: bytes) -> str:
                raise SpeechError(NO_ENGLISH)

            with monkeypatch.context() as patch:
                patch.setattr(client.server.speech, "transcribe", empty)
                assert await client.send("process", args) == {"error": "no_english"}
            failed = (await client.send("snapshot", {}))["result"]["messages"][0]
            assert failed["errors"] == {"transcribe": NO_ENGLISH}
            updated = (await client.send("process", args))["result"]
            assert updated["text"] == "I go shopping." and not updated["errors"]
            assert await client.send("process", args) == {"error": "cancelled"}
            assert (await client.send("audio", {"id": key}))["result"] == wav
            assert (await client.send("snapshot", {}))["result"]["messages"] == [
                updated
            ]

    asyncio.run(exercise())


def test_cancel_during_upload_and_stream(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with Client(tmp_path) as client:
            upload = client.request("preview", {"id": "old"}, 12)
            client.input(replace(upload, kind="chunk", data={}, seq=1, payload=b"abcd"))
            client.input(replace(upload, kind="cancel", data={}))
            client.input(
                replace(upload, kind="chunk", data={}, seq=2, payload=b"12345678")
            )
            assert await client.result(upload) == {"error": "cancelled"}
            msg = (await client.send("add", {"text": "hi"}))["result"]
            chat = client.request("stream_chat", {"id": msg["id"]})
            for seq in range(3):
                progress = await client.next()
                assert (progress.kind, progress.seq) == ("progress", seq)
            client.input(replace(chat, kind="cancel", data={}))
            item = await client.next()
            assert (item.kind, item.seq, item.data) == (
                "error",
                3,
                {"code": "cancelled"},
            )
            client.input(replace(chat, kind="cancel", data={}))
            state = (await client.send("snapshot", {}))["result"]
            assert state["messages"] == [msg]
            assert not client.server.commands.sentences

    asyncio.run(exercise())


def test_confirm_failure_retry_and_lost_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_fd: int) -> None:
        raise OSError

    async def exercise() -> None:
        wav = (BASE / "16000.wav").read_bytes()
        async with Client(tmp_path) as client:
            key = (await client.send("begin_preview", {}))["result"]
            await client.send("preview", {"id": key}, wav)
            with monkeypatch.context() as patch:
                patch.setattr(os, "fsync", fail)
                failed = await client.send("confirm_preview", {"id": key})
            assert failed == {"error": "storage"}
            assert not (await client.send("snapshot", {}))["result"]["messages"]
            assert not list((tmp_path / "audio").iterdir())
            # 存储已提交，宿主未收到任何有效结果就丢失连接。
            request = client.request("confirm_preview", {"id": key})
            async with asyncio.timeout(3):
                _, _, frame, _ = await client.server.writer.queue.get()
            assert frame.request == request.request and frame.kind == "chunk"
            task = client.server.pending[request.request].task
            assert task
            task.cancel()
        async with Client(tmp_path) as recovered:
            (saved,) = (await recovered.send("snapshot", {}))["result"]["messages"]
            assert (await recovered.send("audio", {"id": saved["id"]}))["result"] == wav
            retry = await recovered.send("confirm_preview", {"id": key})
            assert retry == {"error": "cancelled"}
            assert (await recovered.send("snapshot", {}))["result"]["messages"] == [
                saved
            ]

    asyncio.run(exercise())


def test_waiting_for_vault_does_not_stop_other_commands(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with Client(tmp_path) as client:
            snapshot = client.request("snapshot", {})
            async with asyncio.timeout(2):
                _, _, vault, written = await client.server.writer.queue.get()
            assert vault.kind == "vault" and vault.request >= VAULT_START
            written.set_result(None)
            assert (await client.send("add", {"text": "hi"}))["result"]["text"] == "hi"
            client.input(replace(snapshot, kind="cancel", data={}))
            assert await client.result(snapshot) == {"error": "cancelled"}
            # 取消后的凭据状态只清理原有等待者，不产生第二个终态。
            stale = replace(vault, kind="vault_result", data={"value": True})
            client.input(stale)
            with pytest.raises(ValueError):
                client.input(stale)
            assert len((await client.send("snapshot", {}))["result"]["messages"]) == 1

    asyncio.run(exercise())


def test_handshake_and_request_limits(tmp_path: Path) -> None:
    first = start(tmp_path)
    handshake(first)
    original = first.data["args"]
    assert isinstance(original, dict)
    invalid: list[dict[str, object]] = [
        {"build": "old"},
        {"capabilities": []},
        {"root": "."},
        {"models": str(tmp_path / "missing")},
    ]
    for changes in invalid:
        altered = {**original, **changes}
        with pytest.raises(ValueError):
            handshake(replace(first, data={"args": altered, "bytes": 0}))
    client = Client(tmp_path)
    for frame in [
        replace(
            first,
            request=2,
            operation="preview",
            data={"args": {}, "bytes": MAX_INPUT + 1},
        ),
        replace(
            client.hello,
            request=2,
            operation="preview",
            data={"args": {}, "bytes": MAX_INPUT + 1},
        ),
        replace(
            client.hello, request=2, operation="add", data={"args": {}, "bytes": 1}
        ),
        replace(
            client.hello, request=2, operation="add", data={"args": {}, "bytes": False}
        ),
    ]:
        with pytest.raises(ValueError):
            client.input(frame)
    upload = client.request("preview", {"id": "draft"}, 2)
    with pytest.raises(ValueError):
        client.input(upload)
    with pytest.raises(ValueError):
        client.input(replace(upload, kind="chunk", seq=2, data={}, payload=b"x"))
    with pytest.raises(ValueError):
        client.input(replace(upload, kind="chunk", seq=1, data={}, payload=b"xyz"))
