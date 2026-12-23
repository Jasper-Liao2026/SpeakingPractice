"""T004 沙箱的命令替身。仅使用进程内状态和固定响应，不访问用户数据或云服务。"""

import asyncio
import io
import wave
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

Args = dict[str, Any]
Progress = Callable[[object], Awaitable[None]]
Configured = Callable[[str], Awaitable[bool]]
TRANSCRIPT = "I go shopping."
ANSWER = "Pretty good!"


class Rejected(Exception):
    """只传输固定错误码。"""

    def __init__(self, code: str = "cancelled"):
        self.code = code


def _tone() -> bytes:
    # 与旧版契约的 24 kHz 测试方波保持逐字节一致。
    buf = io.BytesIO()
    with wave.open(buf, "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", ""))
        output.writeframes((b"\0\x02" * 20 + b"\0\xfe" * 20) * 60)
    return buf.getvalue()


TONE = _tone()


def _message(topic: int, text: str, role: str = "user") -> Args:
    return {
        "id": str(uuid4()),
        "topic": topic,
        "parent": None,
        "role": role,
        "text": text,
        "voice": False,
        "audio": False,
        "seconds": 0.0,
        "detected": False,
        "consent": None,
        "translation": None,
        "report": None,
        "scores": None,
        "errors": {},
        "replied": False,
    }


class Sandbox:
    def __init__(self, configured: Configured):
        self.configured = configured
        self.settings: Args = {
            "topic": 1,
            "level": "B1",
            "english": False,
            "greeted": False,
            "consent": None,
        }
        self.messages: dict[str, Args] = {}
        self.audio: dict[str, bytes] = {}
        self.sentences: dict[str, bool] = {}
        self.chats: set[str] = set()
        self.draft: str | None = None
        self.recording = b""
        self.config_lock = asyncio.Lock()
        self.flags: dict[str, bool] = {}

    def _store(self, msg: Args, audio: bytes = b"") -> Args:
        self.messages[msg["id"]] = msg
        if audio:
            msg["audio"] = True
            self.audio[msg["id"]] = audio
        return msg

    async def _configured(self, slot: str) -> bool:
        if slot in self.flags:
            return self.flags[slot]
        return await self.configured(slot)

    async def _configure(self, args: Args) -> object:
        action, value = args.get("action"), args.get("value")
        if not isinstance(value, str) or not isinstance(args.get("secretId"), str):
            raise Rejected("invalid")
        settings = self.settings
        match action:
            case "test" | "deepseek":
                # 不保留传入的值，模拟槽位只记录有无配置。
                if action == "deepseek":
                    self.flags["deepseek"] = True
                if not await self._configured("deepseek"):
                    raise Rejected("settings")
                if not settings["greeted"]:
                    settings["greeted"] = True
                    text = "Hi, I'm Mia! I just got back from a walk. How's your day going?"
                    return self._store(_message(settings["topic"], text, "assistant"))
            case "clearKey":
                self.flags["deepseek"] = False
            case "soe" | "clearSoe" | "disable":
                settings["consent"] = None
                if action != "disable":
                    self.flags["soe"] = action == "soe"
            case "enable":
                if not await self._configured("soe"):
                    raise Rejected("settings")
                settings["consent"] = settings["consent"] or str(uuid4())
            case "level" if value in ("A1", "B1", "C1"):
                settings["level"] = value
            case "english":
                settings["english"] = value == "true"
            case "topic":
                settings["topic"] += 1
                self.draft, self.recording = None, b""
            case _:
                raise Rejected("settings")
        return None

    async def _chat(self, msg: Args, progress: Progress) -> Args:
        key = msg["id"]
        if msg["role"] != "user" or msg["replied"] or key in self.chats:
            raise Rejected()
        self.chats.add(key)
        reply = _message(msg["topic"], ANSWER, "assistant")
        reply["parent"] = key
        rid = reply["id"]
        try:
            for delta in ("Pretty ", "good!"):
                await progress({"id": rid, "delta": delta})
                if key not in self.messages:
                    raise Rejected()
            self.sentences[rid] = False
            await progress({"id": rid, "index": 0})
            # 模拟末帧延迟，允许音频、快照或取消请求在对话结束前进入。
            await asyncio.sleep(0.12)
            if key not in self.messages:
                raise Rejected()
            msg["replied"] = True
            self._store(reply)
            return {**reply, "sentences": [ANSWER]}
        finally:
            self.chats.discard(key)
            if rid not in self.messages:
                self.sentences.pop(rid, None)

    def _process(self, msg: Args, stage: object) -> Args:
        ai = msg["role"] == "assistant"
        match stage:
            case "analyze" if msg["voice"] and msg["text"]:
                msg["report"] = {
                    "grammar": {"score": 0, "reason": "示例"},
                    "structure": {"score": None, "reason": "示例", "invalid": True},
                    "issues": [],
                    "partial": True,
                    "badIssues": False,
                    "rewrite": "I went shopping.",
                }
            case "soe" if (
                msg["detected"]
                and msg["consent"]
                and msg["consent"] == self.settings["consent"]
            ):
                msg["scores"] = {"accuracy": 0, "fluency": None}
            case "synthesize" if ai and not msg["audio"]:
                self._store(msg, TONE)
                msg["errors"].pop("synthesize", None)
            case "translate" if ai and msg["translation"] is None:
                msg["translation"] = "很好！"
            case "detect" if msg["voice"] and not msg["detected"]:
                msg["detected"] = True
            case "transcribe" if msg["detected"] and not msg["text"]:
                msg["text"] = TRANSCRIPT
            case _:
                raise Rejected()
        return msg

    async def dispatch(
        self, op: str, args: Args, wav: bytes, progress: Progress
    ) -> object:
        topic = self.settings["topic"]
        if op == "snapshot":
            deepseek = await self._configured("deepseek")
            soe = await self._configured("soe")
            return {
                "settings": self.settings,
                "messages": list(self.messages.values()),
                "pendingCleanup": False,
                "deepseek": deepseek,
                "soe": soe,
            }
        if op == "configure":
            async with self.config_lock:
                return await self._configure(args)
        if op == "add":
            text = args.get("text")
            if (
                not isinstance(text, str)
                or not text.strip()
                or len(text.encode()) > 14000
            ):
                raise Rejected("empty")
            return self._store(_message(topic, text))
        if op == "begin_preview":
            self.draft, self.recording = str(uuid4()), b""
            return self.draft
        if op == "remove" and "id" in args and args["id"] is None:
            self.messages.clear()
            self.audio.clear()
            self.sentences.clear()
            self.draft, self.recording = None, b""
            return None
        key = args.get("id")
        if not isinstance(key, str) or not key:
            raise Rejected("invalid")
        if op == "remove":
            self.messages.pop(key, None)
            self.audio.pop(key, None)
            self.sentences.pop(key, None)
            return None
        if op == "discard_preview":
            if self.draft == key:
                self.draft, self.recording = None, b""
            return None
        if op == "preview":
            if self.draft != key or self.recording:
                raise Rejected()
            if len(wav) < 46 or len(wav) % 2 or not wav.startswith(b"RIFF"):
                raise Rejected("invalid")
            if not any(wav[44:]):
                self.draft = None
                return None
            await progress("I go")
            if self.draft != key or self.recording:
                raise Rejected()
            self.recording = wav
            return TRANSCRIPT
        if op == "confirm_preview":
            if self.draft != key or not self.recording:
                raise Rejected()
            msg = _message(topic, TRANSCRIPT)
            msg.update(
                voice=True, detected=True, seconds=(len(self.recording) - 44) / 32000
            )
            if self.settings["consent"] == args.get("consent"):
                msg["consent"] = self.settings["consent"]
            self._store(msg, self.recording)
            self.draft, self.recording = None, b""
            return msg
        if op == "sentence_audio":
            if (
                self.sentences.get(key) is not False
                or type(args.get("index")) is not int
                or args["index"] != 0
            ):
                raise Rejected()
            self.sentences[key] = True
            return TONE
        if key not in self.messages:
            raise Rejected()
        msg = self.messages[key]
        if op == "stream_chat":
            return await self._chat(msg, progress)
        if (
            op == "finish_audio"
            and key in self.sentences
            and type(args.get("failed")) is bool
        ):
            if not self.sentences.pop(key) or args["failed"]:
                msg["errors"]["synthesize"] = "分句合成未完成，请重试合成。"
                raise Rejected("internal")
            self._store(msg, TONE)
            return None
        if op == "audio" and key in self.audio:
            return self.audio[key]
        if op == "example" and msg["report"] and msg["report"]["rewrite"]:
            return TONE
        if op == "process":
            return self._process(msg, args.get("stage"))
        raise Rejected()
