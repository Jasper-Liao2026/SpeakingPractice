"""一轮录音只对应一个内存草稿。只有确认操作可以进入存储队列。"""

import asyncio
from dataclasses import dataclass
from typing import Protocol
from uuid import uuid4

from .errors import Rejected
from .speech import SpeechError
from .speech.service import NO_ENGLISH, Progress
from .speech.wav import validate_recording
from .storage.preflight import Record
from .storage.store import Storage, Store


class Recognizer(Protocol):
    async def detect(self, wav: bytes) -> bool: ...

    async def transcribe(self, wav: bytes, progress: Progress | None = None) -> str: ...


@dataclass
class _Draft:
    key: str
    task: asyncio.Task[str | None] | None = None
    emitting: bool = False
    ready: tuple[bytes, str] | None = None


class Preview:
    def __init__(self, storage: Storage, speech: Recognizer):
        self.storage = storage
        self.speech = speech
        self.lock = asyncio.Lock()
        self._draft: _Draft | None = None

    def invalidate(self) -> None:
        """持有 lock 时调用。换题和清空须在存储操作成功后作废草稿。"""
        draft, self._draft = self._draft, None
        if draft and draft.task and not draft.emitting:
            # 已开始发送的进度帧必须发完，避免同一管道请求重复使用序号。
            draft.task.cancel()

    async def begin(self) -> str:
        async with self.lock:
            self.invalidate()
            self._draft = _Draft(str(uuid4()))
            return self._draft.key

    async def discard(self, key: str) -> None:
        async with self.lock:
            if self._draft and key == self._draft.key:
                self.invalidate()

    def _require(self, key: str) -> _Draft:
        if not self._draft or self._draft.key != key:
            raise Rejected
        return self._draft

    async def _recognize(
        self, draft: _Draft, wav: bytes, progress: Progress
    ) -> str | None:
        async def emit(text: str) -> None:
            if self._draft is not draft or not draft.task or draft.task.done():
                raise Rejected
            draft.emitting = True
            try:
                await progress(text)
            finally:
                draft.emitting = False
            self._require(draft.key)

        if not await self.speech.detect(wav):
            return None
        self._require(draft.key)
        text = (await self.speech.transcribe(wav, emit)).strip()
        if not any(c.isascii() and c.isalnum() for c in text):
            raise SpeechError(NO_ENGLISH)
        return text

    async def preview(self, key: str, wav: bytes, progress: Progress) -> str | None:
        async with self.lock:
            draft = self._require(key)
            if draft.task or draft.ready:
                raise Rejected
            try:
                validate_recording(wav)
            except ValueError:
                raise Rejected("invalid") from None
            draft.task = asyncio.create_task(self._recognize(draft, wav, progress))

        try:
            text = await draft.task
            async with self.lock:
                caller = asyncio.current_task()
                if caller and caller.cancelling():
                    raise asyncio.CancelledError
                self._require(key)
                if text is not None:
                    draft.ready = wav, text
                    draft.task = None
                return text
        except SpeechError:
            self._require(key)
            raise
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if caller and caller.cancelling():
                raise
            # 作废草稿只取消推理子任务。命令本身仍须向宿主返回终态。
            raise Rejected from None
        finally:
            if draft.ready is None and self._draft is draft:
                await self.discard(key)

    async def confirm(self, key: str, consent: str | None) -> Record:
        draft = self._require(key)
        if draft.ready is None:
            raise Rejected
        async with self.lock:
            if self._draft is not draft:
                raise Rejected
            wav, text = draft.ready
            self.invalidate()
            try:
                return await self.storage.run(Store.add, text, wav, consent)
            except Rejected:
                # 明确失败允许手动重试，取消等待或丢失回包时不恢复旧提交资格。
                self._draft = _Draft(key, ready=(wav, text))
                raise
