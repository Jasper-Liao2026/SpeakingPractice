"""在文字尚未提交时，允许按序请求已经公布的句子。"""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

from .errors import Rejected
from .speech import SpeechError
from .speech.wav import header, validate_wav

MAX_AUDIO = 128 << 20
INCOMPLETE = "分句合成未完成，请重试合成。"
type Synthesize = Callable[[str], Coroutine[Any, Any, bytes]]


@dataclass
class Narration:
    parent: str
    sentences: list[str] = field(default_factory=list)
    committed: bool = False
    _pcm: bytearray = field(default_factory=bytearray)
    _next: int = 0
    _closed: bool = False
    _task: asyncio.Task[bytes] | None = None

    def publish(self, text: str) -> int:
        if self.committed or self._closed:
            raise Rejected
        self.sentences.append(text)
        return len(self.sentences) - 1

    def discard(self) -> None:
        self._closed = True
        self._pcm.clear()
        if self._task:
            self._task.cancel()

    async def part(self, index: object, synthesize: Synthesize) -> bytes:
        if (
            self._closed
            or self._task
            or type(index) is not int
            or index != self._next
            or index >= len(self.sentences)
        ):
            raise Rejected
        self._task = asyncio.create_task(synthesize(self.sentences[index]))
        try:
            wav = await self._task
            if self._closed:
                raise Rejected
            validate_wav(wav, 24_000)
            if len(self._pcm) + len(wav) > MAX_AUDIO:
                raise Rejected("segments")
            self._pcm.extend(memoryview(wav)[44:])
            self._next += 1
            return wav
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if caller and caller.cancelling():
                raise
            raise Rejected from None
        except (ValueError, SpeechError):
            raise Rejected("speech") from None
        finally:
            self._task = None

    def finish(self, failed: bool) -> bytes | None:
        try:
            if (
                failed
                or self._closed
                or not self._pcm
                or self._next != len(self.sentences)
            ):
                return None
            return header(24_000, len(self._pcm)) + self._pcm
        finally:
            self.discard()
