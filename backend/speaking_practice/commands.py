"""隔离开发入口。使用真实存储与本地识别，云端和回复合成仍为测试替身。"""

import asyncio
import io
import wave
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .errors import Rejected
from .jobs import Job, Jobs
from .preview import Preview, Recognizer
from .providers.http import CloudError
from .providers.vault import Vault
from .settings import Settings
from .speech import SpeechError
from .speech.service import NO_ENGLISH
from .storage.store import Storage, Store

Args = dict[str, Any]
Progress = Callable[[object], Awaitable[None]]
ANSWER = "Pretty good!"


async def _verify_fixture(key: str) -> None:
    if key not in ("mock-key", "mock-new"):
        raise CloudError("隔离测试验证失败。")


def speech_error(error: SpeechError) -> Rejected:
    return Rejected("no_english" if str(error) == NO_ENGLISH else "speech")


def _tone() -> bytes:
    # 与旧版契约的 24 kHz 测试方波保持逐字节一致。
    buf = io.BytesIO()
    with wave.open(buf, "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", ""))
        output.writeframes((b"\0\x02" * 20 + b"\0\xfe" * 20) * 60)
    return buf.getvalue()


TONE = _tone()


class Sandbox:
    def __init__(self, vault: Vault, root: Path, speech: Recognizer):
        self.storage = Storage(root, sandbox=True)
        self.jobs = Jobs(self.storage)
        self.preview = Preview(self.storage, speech)
        self.settings = Settings(
            self.storage, vault, _verify_fixture, self.jobs.revoke, self._topic
        )
        self.speech = speech
        self.sentences: dict[str, bool] = {}

    async def _topic(self) -> None:
        async with self.preview.lock:
            current = await self.storage.run(Store.settings)
            await self.storage.run(Store.configure, {"topic": current["topic"] + 1})
            self.preview.invalidate()

    async def _chat(self, key: str, progress: Progress) -> Args:
        rid = ""

        async def stream(job: Job) -> str:
            nonlocal rid
            rid = job.version
            for delta in ("Pretty ", "good!"):
                job.check()
                await progress({"id": rid, "delta": delta})
            job.check()
            self.sentences[rid] = False
            await progress({"id": rid, "index": 0})
            # 契约样例允许首句先于对话末帧返回。
            await asyncio.sleep(0.12)
            return ANSWER

        try:
            reply = await self.jobs.run(key, "chat", stream)
            return {**reply, "sentences": [ANSWER]}
        except BaseException:
            self.sentences.pop(rid, None)
            raise

    async def _compute(self, job: Job) -> object:
        match job.stage:
            case "analyze":
                return {
                    "grammar": {"score": 0, "reason": "示例"},
                    "structure": {"score": None, "reason": "示例", "invalid": True},
                    "issues": [],
                    "partial": True,
                    "badIssues": False,
                    "rewrite": "I went shopping.",
                }
            case "soe":
                return {"accuracy": 0, "fluency": None}
            case "synthesize":
                return TONE
            case "translate":
                return "很好！"
            case "detect" | "transcribe":
                wav = await self.storage.run(Store.audio, job.row["id"])
                job.check()
                try:
                    if job.stage == "detect":
                        return await self.speech.detect(wav)
                    return await self.speech.transcribe(wav)
                except SpeechError as error:
                    raise speech_error(error) from None
                except ValueError:
                    raise Rejected("audio") from None
            case _:
                raise Rejected

    async def dispatch(
        self, op: str, args: Args, wav: bytes, progress: Progress
    ) -> object:
        if op == "snapshot":
            return await self.settings.snapshot()
        if op == "configure":
            return await self.settings.configure(args)
        if op == "add":
            text = args.get("text")
            if not isinstance(text, str):
                raise Rejected("empty")
            return await self.storage.run(Store.add, text)
        if op == "begin_preview":
            return await self.preview.begin()
        if op == "remove" and "id" in args and args["id"] is None:
            async with self.preview.lock:
                await self.jobs.remove(None)
                self.sentences.clear()
                self.preview.invalidate()
            return None
        key = args.get("id")
        if not isinstance(key, str) or not key:
            raise Rejected("invalid")
        if op == "remove":
            await self.jobs.remove(key)
            self.sentences.pop(key, None)
            return None
        if op == "discard_preview":
            await self.preview.discard(key)
            return None
        if op == "preview":
            try:
                return await self.preview.preview(key, wav, progress)
            except SpeechError as error:
                raise speech_error(error) from None
        if op == "confirm_preview":
            consent = args.get("consent")
            if consent is not None and not isinstance(consent, str):
                raise Rejected("invalid")
            return await self.preview.confirm(key, consent)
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
        if op == "stream_chat":
            return await self._chat(key, progress)
        if op == "process":
            stage = args.get("stage")
            if not isinstance(stage, str) or stage == "chat":
                raise Rejected
            return await self.jobs.run(key, stage, self._compute)
        msg = await self.storage.run(Store.require, key)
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
        raise Rejected()
