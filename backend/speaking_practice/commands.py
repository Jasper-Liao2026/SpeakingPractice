"""宿主启动时选定传输与存储策略，网页命令不能切换。"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

from .errors import Rejected
from .jobs import Job, Jobs
from .narration import INCOMPLETE, Narration
from .preview import Preview, Recognizer
from .providers import http, offline, scoring
from .providers.deepseek import DeepSeek
from .providers.tencent import Tencent
from .providers.vault import Vault
from .settings import Settings
from .speech import SpeechError
from .speech.service import NO_ENGLISH
from .storage.store import Storage, Store

Args = dict[str, Any]
Progress = Callable[[object], Awaitable[None]]


class Models(Recognizer, Protocol):
    async def detect(self, wav: bytes) -> bool: ...

    async def transcribe(self, wav: bytes) -> str: ...

    async def synthesize(self, text: str) -> bytes: ...


def speech_error(error: SpeechError) -> Rejected:
    return Rejected("no_english" if str(error) == NO_ENGLISH else "speech")


class Commands:
    def __init__(
        self,
        vault: Vault,
        root: Path,
        speech: Models,
        *,
        isolated: bool,
        replay: bool = False,
    ):
        if replay and not isolated:
            raise ValueError("正式模式不能回放测试结果")
        self.storage = Storage(root, sandbox=isolated)
        self.jobs = Jobs(self.storage)
        self.preview = Preview(self.storage, speech)
        self.settings = Settings(
            self.storage,
            vault,
            offline.verify if isolated else http.verify_deepseek,
            self.jobs.revoke,
            self._topic,
        )
        self.speech = speech
        request = offline.request if isolated else http.request
        self.deepseek = DeepSeek(vault, request)
        self.tencent = Tencent(vault, request)
        self.replay = replay
        self.sentences: dict[str, Narration] = {}

    async def _topic(self) -> None:
        async with self.preview.lock:
            current = await self.storage.run(Store.settings)
            await self.storage.run(Store.configure, {"topic": current["topic"] + 1})
            self.preview.invalidate()

    def abandon_audio(self, rid: str) -> None:
        story = self.sentences.pop(rid, None)
        if story:
            story.discard()

    def _discard(self, owner: str | None) -> None:
        for rid, story in list(self.sentences.items()):
            if (
                owner is None
                or owner == rid
                or (story.parent == owner and not story.committed)
            ):
                self.abandon_audio(rid)

    async def _chat(self, key: str, progress: Progress) -> Args:
        rid = ""
        story = Narration(key)

        async def stream(job: Job) -> str:
            nonlocal rid
            rid = job.version
            self.sentences[rid] = story

            async def delta(text: str) -> None:
                job.check()
                await progress({"id": rid, "delta": text})

            async def sentence(text: str) -> None:
                job.check()
                index = story.publish(text)
                await progress({"id": rid, "index": index})

            settings = await self.storage.run(Store.settings)
            history = await self.storage.run(Store.history, key)
            job.check()
            return await self.deepseek.chat(
                settings["level"], history, job.row["text"], delta, sentence
            )

        try:
            reply = await self.jobs.run(key, "chat", stream)
            story.committed = True
            return {**reply, "sentences": story.sentences.copy()}
        except BaseException:
            self.sentences.pop(rid, None)
            story.discard()
            raise

    async def _synthesize(self, text: str) -> bytes:
        try:
            return await self.speech.synthesize(text)
        except SpeechError as error:
            raise speech_error(error) from None

    async def _compute(self, job: Job) -> object:
        row = job.row
        key = row["id"]
        match job.stage:
            case "analyze":
                history = await self.storage.run(Store.history, key)
                report = await scoring.analyze(self.deepseek, history, row["text"])
                if self.replay:
                    # T001 的旧 Rust 替身直接给出这两个字段，不经过正式报告解析。
                    report["structure"]["reason"] = "示例"
                    report["badIssues"] = False
                return report
            case "soe":
                wav = await self.storage.run(Store.audio, key)
                return await self.tencent.evaluate(
                    wav, lambda: self.jobs.authorized(job)
                )
            case "synthesize":
                return await self._synthesize(row["text"])
            case "translate":
                return await scoring.translate(self.deepseek, row["text"])
            case "detect" | "transcribe":
                wav = await self.storage.run(Store.audio, key)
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

    async def _finish(self, key: str, failed: object) -> None:
        story = self.sentences.get(key)
        if not story or not story.committed or type(failed) is not bool:
            raise Rejected
        wav = self.sentences.pop(key).finish(failed)
        if wav is None:
            await self.storage.run(Store.stage, key, "synthesize", error=INCOMPLETE)
            raise Rejected("segments")
        try:
            await self.storage.run(Store.stage, key, "synthesize", wav)
        except Rejected as error:
            if error.code == "storage":
                await self.storage.run(Store.stage, key, "synthesize", error=INCOMPLETE)
            raise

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
                self._discard(None)
                self.preview.invalidate()
            return None
        key = args.get("id")
        if not isinstance(key, str) or not key:
            raise Rejected("invalid")
        if op == "remove":
            await self.jobs.remove(key)
            self._discard(key)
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
            story = self.sentences.get(key)
            if not story:
                raise Rejected
            return await story.part(args.get("index"), self._synthesize)
        if op == "finish_audio":
            await self._finish(key, args.get("failed"))
            return None
        if op == "audio":
            return await self.storage.run(Store.audio, key)
        if op == "stream_chat":
            return await self._chat(key, progress)
        if op == "process":
            stage = args.get("stage")
            if not isinstance(stage, str) or stage == "chat":
                raise Rejected
            if stage == "synthesize" and key in self.sentences:
                # 回复可能已提交，但宿主丢失了终态。显式整条重试接管未完成的分句。
                if not self.sentences[key].committed:
                    raise Rejected
                self.abandon_audio(key)
            return await self.jobs.run(key, stage, self._compute)
        if op == "example":
            msg = await self.storage.run(Store.require, key)
            rewrite = (msg["report"] or {}).get("rewrite")
            if not isinstance(rewrite, str) or not rewrite.strip():
                raise Rejected
            audio = await self._synthesize(rewrite)
            await self.storage.run(Store.require, key)
            return audio
        raise Rejected


class Sandbox(Commands):
    """离线对照脚本始终使用临时数据与内存响应。"""

    def __init__(self, vault: Vault, root: Path, speech: Models):
        super().__init__(vault, root, speech, isolated=True)
