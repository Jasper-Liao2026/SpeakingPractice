"""隔离宿主使用临时 SQLite 和本地 WAV。云端和模型仍返回固定测试结果。"""

import asyncio
import io
import wave
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from .errors import Rejected
from .speech.wav import validate_recording
from .storage.store import Storage, Store

Args = dict[str, Any]
Progress = Callable[[object], Awaitable[None]]
Configured = Callable[[str], Awaitable[bool]]
TRANSCRIPT = "I go shopping."
ANSWER = "Pretty good!"


def _tone() -> bytes:
    # 与旧版契约的 24 kHz 测试方波保持逐字节一致。
    buf = io.BytesIO()
    with wave.open(buf, "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", ""))
        output.writeframes((b"\0\x02" * 20 + b"\0\xfe" * 20) * 60)
    return buf.getvalue()


TONE = _tone()


class Sandbox:
    def __init__(self, configured: Configured, root: Path):
        self.configured = configured
        self.storage = Storage(root, sandbox=True)
        self.sentences: dict[str, bool] = {}
        self.chats: set[str] = set()
        self.draft: str | None = None
        self.recording = b""
        self.config_lock = asyncio.Lock()
        self.preview_lock = asyncio.Lock()
        self.flags: dict[str, bool] = {}

    async def _configured(self, slot: str) -> bool:
        if slot in self.flags:
            return self.flags[slot]
        return await self.configured(slot)

    async def _configure(self, args: Args) -> object:
        action, value = args.get("action"), args.get("value")
        if not isinstance(value, str) or not isinstance(args.get("secretId"), str):
            raise Rejected("invalid")
        settings = await self.storage.run(Store.settings)
        changes: Args = {}
        match action:
            case "test" | "deepseek":
                # 不保留传入的值，模拟槽位只记录有无配置。
                if action == "deepseek":
                    self.flags["deepseek"] = True
                if not await self._configured("deepseek"):
                    raise Rejected("settings")
                return await self.storage.run(Store.configure, {}, True)
            case "clearKey":
                self.flags["deepseek"] = False
            case "soe" | "clearSoe" | "disable":
                changes["consent"] = None
                if action != "disable":
                    self.flags["soe"] = action == "soe"
            case "enable":
                if not await self._configured("soe"):
                    raise Rejected("settings")
                changes["consent"] = settings["consent"] or str(uuid4())
            case "level" if value in ("A1", "B1", "C1"):
                changes["level"] = value
            case "english":
                changes["english"] = value == "true"
            case "topic":
                changes["topic"] = settings["topic"] + 1
                async with self.preview_lock:
                    await self.storage.run(Store.configure, changes)
                    self.draft, self.recording = None, b""
                return None
            case _:
                raise Rejected("settings")
        if changes:
            await self.storage.run(Store.configure, changes)
        return None

    async def _chat(self, msg: Args, progress: Progress) -> Args:
        key = msg["id"]
        if msg["role"] != "user" or msg["replied"] or key in self.chats:
            raise Rejected()
        self.chats.add(key)
        rid = str(uuid4())
        committed = False
        try:
            for delta in ("Pretty ", "good!"):
                await progress({"id": rid, "delta": delta})
            self.sentences[rid] = False
            await progress({"id": rid, "index": 0})
            # 模拟末帧延迟，允许音频、快照或取消请求在对话结束前进入。
            await asyncio.sleep(0.12)
            reply = await self.storage.run(Store.reply, key, rid, ANSWER)
            committed = True
            return {**reply, "sentences": [ANSWER]}
        finally:
            self.chats.discard(key)
            if not committed:
                self.sentences.pop(rid, None)

    async def _process(self, msg: Args, stage: object) -> Args:
        if not isinstance(stage, str):
            raise Rejected
        value: object
        ai = msg["role"] == "assistant"
        match stage:
            case "analyze" if msg["voice"] and msg["text"]:
                value = {
                    "grammar": {"score": 0, "reason": "示例"},
                    "structure": {"score": None, "reason": "示例", "invalid": True},
                    "issues": [],
                    "partial": True,
                    "badIssues": False,
                    "rewrite": "I went shopping.",
                }
            case "soe" if msg["detected"] and msg["consent"]:
                value = {"accuracy": 0, "fluency": None}
            case "synthesize" if ai and not msg["audio"]:
                value = TONE
            case "translate" if ai and msg["translation"] is None:
                value = "很好！"
            case "detect" if msg["voice"] and not msg["detected"]:
                value = True
            case "transcribe" if msg["detected"] and not msg["text"]:
                value = TRANSCRIPT
            case _:
                raise Rejected()
        return await self.storage.run(Store.stage, msg["id"], stage, value)

    async def dispatch(
        self, op: str, args: Args, wav: bytes, progress: Progress
    ) -> object:
        if op == "snapshot":
            deepseek = await self._configured("deepseek")
            soe = await self._configured("soe")
            snapshot = await self.storage.run(Store.snapshot)
            return {**snapshot, "deepseek": deepseek, "soe": soe}
        if op == "configure":
            async with self.config_lock:
                return await self._configure(args)
        if op == "add":
            text = args.get("text")
            if not isinstance(text, str):
                raise Rejected("empty")
            return await self.storage.run(Store.add, text)
        if op == "begin_preview":
            async with self.preview_lock:
                self.draft, self.recording = str(uuid4()), b""
                return self.draft
        if op == "remove" and "id" in args and args["id"] is None:
            async with self.preview_lock:
                await self.storage.run(Store.remove, None)
                self.sentences.clear()
                self.draft, self.recording = None, b""
            return None
        key = args.get("id")
        if not isinstance(key, str) or not key:
            raise Rejected("invalid")
        if op == "remove":
            await self.storage.run(Store.remove, key)
            self.sentences.pop(key, None)
            return None
        if op == "discard_preview":
            async with self.preview_lock:
                if self.draft == key:
                    self.draft, self.recording = None, b""
            return None
        if op == "preview":
            if self.draft != key or self.recording:
                raise Rejected()
            try:
                validate_recording(wav)
            except ValueError:
                raise Rejected("invalid") from None
            if not any(wav[44:]):
                self.draft = None
                return None
            await progress("I go")
            if self.draft != key or self.recording:
                raise Rejected()
            self.recording = wav
            return TRANSCRIPT
        if op == "confirm_preview":
            async with self.preview_lock:
                if self.draft != key or not self.recording:
                    raise Rejected()
                try:
                    result = await self.storage.run(
                        Store.add, TRANSCRIPT, self.recording, args.get("consent")
                    )
                except asyncio.CancelledError:
                    # 存储线程可能已提交。此时仅允许通过快照确认。
                    self.draft, self.recording = None, b""
                    raise
                self.draft, self.recording = None, b""
                return result
        if op == "sentence_audio":
            if (
                self.sentences.get(key) is not False
                or type(args.get("index")) is not int
                or args["index"] != 0
            ):
                raise Rejected()
            self.sentences[key] = True
            return TONE
        if op == "audio":
            return await self.storage.run(Store.audio, key)
        msg = await self.storage.run(Store.require, key)
        if op == "stream_chat":
            return await self._chat(msg, progress)
        if (
            op == "finish_audio"
            and key in self.sentences
            and type(args.get("failed")) is bool
        ):
            if not self.sentences.pop(key) or args["failed"]:
                await self.storage.run(
                    Store.stage, key, "synthesize", error="分句合成未完成，请重试合成。"
                )
                raise Rejected("internal")
            await self.storage.run(Store.stage, key, "synthesize", TONE)
            return None
        if op == "example" and msg["report"] and msg["report"]["rewrite"]:
            return TONE
        if op == "process":
            return await self._process(msg, args.get("stage"))
        raise Rejected()
