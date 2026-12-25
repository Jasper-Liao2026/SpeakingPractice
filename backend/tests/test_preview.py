"""只用隔离目录和基线中的短 WAV，验证预览、作废和确认的边界。"""

import asyncio
import os
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from speaking_practice.errors import Rejected
from speaking_practice.preview import Preview
from speaking_practice.speech import SpeechError
from speaking_practice.speech.service import Progress
from speaking_practice.storage.store import Storage, Store

WAV = (
    Path(__file__).resolve().parents[2] / "specs/002-python-backend/baseline/16000.wav"
).read_bytes()
TEXT = "I go shopping."


async def ignore(_: str) -> None:
    pass


class FakeSpeech:
    def __init__(self) -> None:
        self.detect = AsyncMock(return_value=True)
        self.transcribe = AsyncMock(return_value=TEXT)

    async def recognize(self, wav: bytes, progress: Progress) -> str | None:
        if not await self.detect(wav):
            return None
        return await self.transcribe(wav, progress)


def test_private_until_one_confirmation_and_no_second_recognition(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        storage = Storage(tmp_path)
        speech = FakeSpeech()
        draft = Preview(storage, speech)
        seen: list[str] = []

        async def collect(text: str) -> None:
            seen.append(text)

        async def transcribe(wav: bytes, progress: Progress) -> str:
            assert wav == WAV
            await progress("I")
            await progress("I go")
            return " " + TEXT + "  "

        speech.transcribe.side_effect = transcribe
        try:
            key = await draft.begin()
            with pytest.raises(Rejected):
                await draft.confirm(key, None)
            assert await draft.preview(key, WAV, collect) == TEXT
            assert seen == ["I", "I go"]
            assert not list(tmp_path.iterdir())
            with pytest.raises(Rejected):
                await draft.preview(key, WAV, collect)
            token = str(uuid4())
            await storage.run(Store.configure, {"consent": token})
            submitted = await asyncio.gather(
                *(draft.confirm(key, token) for _ in range(8)), return_exceptions=True
            )
            assert sum(isinstance(result, Rejected) for result in submitted) == 7
            (saved,) = (await storage.run(Store.snapshot))["messages"]
            assert saved in submitted
            assert saved["voice"] and saved["audio"] and saved["detected"]
            assert saved["text"] == TEXT and saved["consent"] == token
            assert await storage.run(Store.audio, saved["id"]) == WAV
            speech.detect.assert_awaited_once_with(WAV)
            speech.transcribe.assert_awaited_once()
        finally:
            await storage.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("result", [None, "", "……", SpeechError("故障")])
def test_silence_failure_and_retry_from_new_round(
    tmp_path: Path, result: object
) -> None:
    async def exercise() -> None:
        storage = Storage(tmp_path)
        speech = FakeSpeech()
        draft = Preview(storage, speech)
        try:
            first = await draft.begin()
            if result is None:
                speech.detect.return_value = False
                assert await draft.preview(first, WAV, ignore) is None
                speech.transcribe.assert_not_awaited()
            else:
                speech.transcribe.side_effect = [result]
                with pytest.raises(SpeechError):
                    await draft.preview(first, WAV, ignore)
            with pytest.raises(Rejected):
                await draft.confirm(first, None)
            assert not list(tmp_path.iterdir())
            speech.detect.return_value = True
            speech.transcribe.side_effect = None
            next_key = await draft.begin()
            assert next_key != first
            assert await draft.preview(next_key, WAV, ignore) == TEXT
            await draft.discard(first)
            await draft.discard(next_key)
            with pytest.raises(Rejected):
                await draft.confirm(next_key, None)
            assert not list(tmp_path.iterdir())
        finally:
            await storage.close()

    asyncio.run(exercise())


def test_invalid_input_never_reaches_recognizer(tmp_path: Path) -> None:
    async def exercise() -> None:
        storage = Storage(tmp_path)
        speech = FakeSpeech()
        draft = Preview(storage, speech)
        try:
            key = await draft.begin()
            with pytest.raises(Rejected) as error:
                await draft.preview(key, WAV[:-2], ignore)
            assert error.value.code == "invalid"
            speech.detect.assert_not_awaited()
            speech.transcribe.assert_not_awaited()
            assert not list(tmp_path.iterdir())
        finally:
            await storage.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("phase", ["detect", "transcribe"])
def test_late_inference_cannot_replace_new_draft(tmp_path: Path, phase: str) -> None:
    async def exercise() -> None:
        storage = Storage(tmp_path)
        speech = FakeSpeech()
        draft = Preview(storage, speech)
        started, release = asyncio.Event(), asyncio.Event()
        seen: list[str] = []

        async def collect(text: str) -> None:
            seen.append(text)

        async def slow(_wav: bytes, progress: Progress | None = None) -> str | bool:
            started.set()
            try:
                await asyncio.Event().wait()
                raise AssertionError
            except asyncio.CancelledError:
                # 模拟取消时已有模型输出在途。
                await release.wait()
                if progress:
                    await progress("stale")
                    return "old"
                return True

        blocked = getattr(speech, phase)
        blocked.side_effect = slow
        try:
            first = await draft.begin()
            late = asyncio.create_task(draft.preview(first, WAV, collect))
            await started.wait()
            with pytest.raises(Rejected):
                await draft.preview(first, WAV, collect)
            with pytest.raises(Rejected):
                await draft.confirm(first, None)
            second = await draft.begin()
            blocked.side_effect = None
            assert await draft.preview(second, WAV, collect) == TEXT
            release.set()
            with pytest.raises(Rejected):
                await late
            assert not seen and not list(tmp_path.iterdir())
            await draft.discard(first)
            current = await draft.confirm(second, None)
            assert current["text"] == TEXT
            assert (await storage.run(Store.snapshot))["messages"] == [current]
        finally:
            await storage.close()

    asyncio.run(asyncio.wait_for(exercise(), 5))


@pytest.mark.parametrize("outer", [True, False])
def test_cancellation_only_disposes_the_matching_attempt(
    tmp_path: Path, outer: bool
) -> None:
    async def exercise() -> None:
        storage = Storage(tmp_path)
        speech = FakeSpeech()
        draft = Preview(storage, speech)
        started = asyncio.Event()

        async def detect(_wav: bytes) -> bool:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError

        speech.detect.side_effect = detect
        try:
            key = await draft.begin()
            pending = asyncio.create_task(draft.preview(key, WAV, ignore))
            await started.wait()
            if outer:
                pending.cancel()
            else:
                await draft.discard(key)
            with pytest.raises(asyncio.CancelledError if outer else Rejected):
                await pending
            with pytest.raises(Rejected):
                await draft.confirm(key, None)
            speech.transcribe.assert_not_awaited()
            assert not list(tmp_path.iterdir())
        finally:
            await storage.close()

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_inflight_progress_can_finish_while_clearing(tmp_path: Path) -> None:
    async def exercise() -> None:
        storage = Storage(tmp_path)
        speech = FakeSpeech()
        draft = Preview(storage, speech)
        started, release = asyncio.Event(), asyncio.Event()
        sent: list[str] = []

        async def collect(text: str) -> None:
            started.set()
            await release.wait()
            sent.append(text)

        async def transcribe(_wav: bytes, progress: Progress) -> str:
            await progress("first")
            await progress("stale")
            return TEXT

        speech.transcribe.side_effect = transcribe
        try:
            key = await draft.begin()
            pending = asyncio.create_task(draft.preview(key, WAV, collect))
            await started.wait()
            async with draft.lock:
                draft.invalidate()
            release.set()
            with pytest.raises(Rejected):
                await pending
            assert sent == ["first"]
            with pytest.raises(Rejected):
                await draft.confirm(key, None)
            assert not list(tmp_path.iterdir())
        finally:
            await storage.close()

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_explicit_failure_can_retry_but_interrupted_commit_cannot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        storage = Storage(tmp_path)
        speech = FakeSpeech()
        draft = Preview(storage, speech)
        writing, release = Event(), Event()

        def blocked(_fd: int) -> None:
            writing.set()
            assert release.wait(5)

        def full(_fd: int) -> None:
            raise OSError

        try:
            key = await draft.begin()
            await draft.preview(key, WAV, ignore)
            with monkeypatch.context() as patch:
                patch.setattr(os, "fsync", full)
                with pytest.raises(Rejected) as error:
                    await draft.confirm(key, None)
                assert error.value.code == "storage"
                assert not (await storage.run(Store.snapshot))["messages"]
            with monkeypatch.context() as patch:
                patch.setattr(os, "fsync", blocked)
                pending = asyncio.create_task(draft.confirm(key, None))
                assert await asyncio.to_thread(writing.wait, 3)
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
                release.set()
                with pytest.raises(Rejected):
                    await draft.confirm(key, None)
                (saved,) = (await storage.run(Store.snapshot))["messages"]
            assert await storage.run(Store.audio, saved["id"]) == WAV
            speech.transcribe.assert_awaited_once()
        finally:
            release.set()
            await storage.close()

    asyncio.run(exercise())
