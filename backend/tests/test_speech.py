"""模型管道故障注入使用模拟工作进程，测试数据均不经过网络或正式库。"""

import asyncio
import shutil
from pathlib import Path

import pytest

from speaking_practice.speech import Speech, SpeechError, service
from speaking_practice.speech.frames import MAX_FRAME
from speaking_practice.speech.wav import (
    MAX_RECORDING,
    RATE,
    header,
    validate_recording,
    validate_wav,
)

ROOT = Path(__file__).resolve().parents[2] / "src-tauri/speech"
WAV = header(RATE, 3200) + bytes(3200)


def test_pcm_header_and_limit() -> None:
    assert MAX_RECORDING == 1_920_044
    maximum = MAX_RECORDING - 44
    validate_recording(header(RATE, maximum) + bytes(maximum))
    validate_wav(header(24_000, 2) + bytes(2), 24_000)
    for size in (0, 1, maximum + 2):
        with pytest.raises(ValueError):
            validate_recording(header(RATE, size) + bytes(size))
    for i in range(44):
        broken = bytearray(WAV)
        broken[i] ^= 1
        with pytest.raises(ValueError):
            validate_recording(bytes(broken))


def test_silence_is_distinct_from_empty_transcription(fake) -> None:
    speech, replies = fake
    replies["asr"] = "silence"

    async def exercise() -> None:
        try:
            assert await speech.recognize(WAV) is None
            process = speech._asr.process
            with pytest.raises(SpeechError, match="未识别到英语"):
                await speech.transcribe(WAV)
            assert process and speech._asr.process is process
            assert speech._vad.process is None
        finally:
            await speech.close()
        replies["asr"] = ""
        other = Speech(speech._asr.root)
        try:
            with pytest.raises(SpeechError, match="未识别到英语"):
                await other.recognize(WAV)
        finally:
            await other.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("mode", "reply"),
    [
        ("asr", "after"),
        ("asr", "combined"),
        ("asr", "body"),
        ("asr", "wrong_id"),
        ("vad", "silence"),
        ("tts", "silence"),
    ],
)
def test_illegal_silence_frame_stops_worker(fake, mode: str, reply: str) -> None:
    speech, replies = fake
    replies[mode] = reply
    slot = getattr(speech, "_" + mode)

    async def exercise() -> None:
        try:
            with pytest.raises(SpeechError, match="组件不可用"):
                await asyncio.wait_for(slot.infer(WAV), 5)
            assert slot.process is None
            replies["asr"] = "partial"
            assert await speech.recognize(WAV) == "One two 3"
        finally:
            await speech.close()

    asyncio.run(exercise())


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    original = service._command
    replies = {"asr": "partial", "vad": "vad", "tts": "ff"}

    def command(mode: str) -> list[str]:
        return [
            *original(mode)[:-2],
            str(Path(__file__).with_name("fake_speech.py")),
            replies[mode],
        ]

    monkeypatch.setenv("SPEECH_TEST_SENTINEL", "do-not-inherit")
    monkeypatch.setattr(service, "_command", command)
    return Speech(tmp_path), replies


def test_lazy_serial_workers_and_partial_progress(fake) -> None:
    speech, _ = fake
    seen: list[str] = []

    async def collect(text: str) -> None:
        seen.append(text)
        await asyncio.sleep(0)

    async def exercise() -> None:
        assert speech._vad.process is speech._asr.process is speech._tts.process is None
        with pytest.raises(ValueError):
            await speech.detect(b"RIFF")
        with pytest.raises(SpeechError, match="没有可朗读"):
            await speech.synthesize(" \t")
        assert speech._vad.process is speech._tts.process is None
        try:
            results = await asyncio.gather(
                *(speech.transcribe(WAV, collect) for _ in range(3))
            )
            assert results == ["One two 3"] * 3
            assert seen == ["One", "One two"] * 3
            process = speech._asr.process
            assert process and speech._vad.process is speech._tts.process is None
            assert await speech.transcribe(WAV) == results[0]
            assert speech._asr.process is process
        finally:
            await speech.close()
        assert process.returncode is not None
        with pytest.raises(SpeechError):
            await speech.transcribe(WAV)

    asyncio.run(exercise())


def test_idle_exit_restarts_before_sending_the_next_request(fake) -> None:
    speech, _ = fake

    async def exercise() -> None:
        try:
            assert await speech.detect(WAV)
            old = speech._vad.process
            old.kill()
            await old.wait()
            assert await speech.detect(WAV)
            assert speech._vad.process is not old
            assert speech._vad.request == 2
        finally:
            await speech.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "reply", ["short", "oversize", "stale", "changed", "ff", "duplicate"]
)
def test_corrupt_response_isolated_and_rebuilt(fake, reply: str) -> None:
    speech, replies = fake
    replies["asr"] = reply

    async def exercise() -> None:
        try:
            assert await speech.detect(WAV)
            vad = speech._vad.process
            if reply == "duplicate":
                assert await speech.transcribe(WAV) == "9"
            with pytest.raises(SpeechError, match="组件不可用"):
                await speech.transcribe(WAV)
            assert speech._asr.process is None
            assert await speech.detect(WAV) and speech._vad.process is vad
            replies["asr"] = b"7".hex()
            assert await speech.transcribe(WAV) == "7"
            with pytest.raises(SpeechError):
                await speech.synthesize("Hi!")
            assert speech._tts.process is None
        finally:
            await speech.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("text", ["", "。", "１２", "é", "A", "0"])
def test_english_result_rule(fake, text: str) -> None:
    speech, replies = fake
    replies["asr"] = text.encode().hex()

    async def exercise() -> None:
        try:
            if text in ("A", "0"):
                assert await speech.transcribe(WAV) == text
            else:
                with pytest.raises(SpeechError, match="未识别到英语"):
                    await speech.transcribe(WAV)
        finally:
            await speech.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("abort", ["timeout", "cancel", "close", "blocked_progress"])
def test_hung_asr_does_not_block_other_tasks(fake, monkeypatch, abort: str) -> None:
    speech, replies = fake
    assert service.TIMEOUT == 90 and MAX_FRAME == 32 << 20
    replies["asr"] = "hang"
    monkeypatch.setattr(service, "TIMEOUT", 1.5)

    async def exercise() -> None:
        ready = asyncio.Event()

        async def progress(_: str) -> None:
            ready.set()
            if abort == "blocked_progress":
                await asyncio.Event().wait()

        task = asyncio.create_task(speech.transcribe(WAV, progress))
        try:
            await asyncio.wait_for(ready.wait(), 3)
            process = speech._asr.process
            assert await speech.detect(WAV) and not task.done()
            vad = speech._vad.process
            if abort == "cancel":
                task.cancel()
            if abort in ("close", "blocked_progress"):
                await asyncio.wait_for(speech.close(), 1)
            with pytest.raises(
                SpeechError if abort == "timeout" else asyncio.CancelledError
            ):
                await task
            assert process.returncode is not None and speech._asr.process is None
            if abort in ("cancel", "timeout"):
                replies["asr"] = "partial"
                assert await speech.transcribe(WAV) == "One two 3"
                assert await speech.detect(WAV) and speech._vad.process is vad
        finally:
            await speech.close()

    asyncio.run(asyncio.wait_for(exercise(), 6))


def test_queue_timeout_does_not_interrupt_active_request(fake, monkeypatch) -> None:
    speech, _ = fake

    async def exercise() -> None:
        ready, release = asyncio.Event(), asyncio.Event()

        async def hold(_: str) -> None:
            ready.set()
            await release.wait()

        active = asyncio.create_task(speech.transcribe(WAV, hold))
        try:
            await ready.wait()
            process = speech._asr.process
            monkeypatch.setattr(service, "TIMEOUT", 0.15)
            with pytest.raises(SpeechError):
                await asyncio.wait_for(speech.transcribe(WAV), 1)
            assert not active.done() and speech._asr.process is process
            assert speech._asr.request == 1
            release.set()
            assert await active == "One two 3"
        finally:
            release.set()
            await asyncio.gather(active, return_exceptions=True)
            await speech.close()

    asyncio.run(asyncio.wait_for(exercise(), 6))


def test_timeout_includes_pipe_writes(fake, monkeypatch) -> None:
    speech, replies = fake
    replies["vad"] = "blocked_input"
    monkeypatch.setattr(service, "TIMEOUT", 0.5)
    size = MAX_RECORDING - 44

    async def exercise() -> None:
        try:
            with pytest.raises(SpeechError):
                await speech.detect(header(RATE, size) + bytes(size))
            assert speech._vad.process is None
            replies["vad"] = "vad"
            monkeypatch.setattr(service, "TIMEOUT", 3)
            assert await speech.detect(WAV)
        finally:
            await speech.close()

    asyncio.run(asyncio.wait_for(exercise(), 5))


@pytest.mark.skipif(not (ROOT / "silero_vad.onnx").is_file(), reason="需准备原版模型")
def test_damaged_model_then_repair_in_unicode_folder(tmp_path: Path) -> None:
    root = tmp_path / "语音 测试"
    root.mkdir()
    target = root / "silero_vad.onnx"
    target.write_bytes(b"invalid model")
    speech = Speech(root)

    async def exercise() -> None:
        try:
            with pytest.raises(SpeechError, match="组件不可用"):
                await speech.detect(WAV)
            assert speech._vad.process is None
            shutil.copyfile(ROOT / target.name, target)
            assert not await speech.detect(WAV)
            assert speech._asr.process is speech._tts.process is None
            # 只提供 Silero，无 Whisper 时仍能正确结束静音预览。
            assert await speech.recognize(WAV) is None
        finally:
            await speech.close()
        target.unlink()

    asyncio.run(exercise())
