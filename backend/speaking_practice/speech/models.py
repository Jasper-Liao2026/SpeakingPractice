"""与旧版共用模型、VAD 分段参数和 Kokoro 音色。"""

from pathlib import Path

import numpy as np
import sherpa_onnx as sherpa
from numpy.typing import NDArray

RATE = 16_000
WINDOW = 512
Samples = NDArray[np.float32]


def synthesize(root: Path, text: str) -> Samples:
    kokoro = sherpa.OfflineTtsKokoroModelConfig(
        model=str(root / "model.int8.onnx"),
        voices=str(root / "voices.bin"),
        tokens=str(root / "tokens.txt"),
        data_dir=str(root / "espeak-ng-data"),
        lang="en-us",
    )
    config = sherpa.OfflineTtsConfig(
        model=sherpa.OfflineTtsModelConfig(
            kokoro=kokoro, num_threads=4, provider="cpu"
        ),
        max_num_sentences=1,
    )
    if not config.validate():
        raise ValueError("合成资源不可用")
    audio = sherpa.OfflineTts(config).generate(text, sid=3, speed=1.0)
    samples = np.asarray(audio.samples, dtype=np.float32)
    if (
        audio.sample_rate != 24_000
        or not samples.size
        or not np.isfinite(samples).all()
    ):
        raise ValueError("合成音频无效")
    return samples


def detect(root: Path, samples: Samples) -> list[Samples]:
    config = sherpa.VadModelConfig()
    config.sample_rate = RATE
    config.num_threads = 1
    config.silero_vad.model = str(root / "silero_vad.onnx")
    config.silero_vad.threshold = 0.5
    config.silero_vad.min_speech_duration = 0.18
    config.silero_vad.min_silence_duration = 0.45
    config.silero_vad.max_speech_duration = 24
    config.silero_vad.window_size = WINDOW
    if not config.validate():
        raise ValueError("人声检测资源不可用")
    vad = sherpa.VoiceActivityDetector(config, buffer_size_in_seconds=62)
    for start in range(0, samples.size, WINDOW):
        vad.accept_waveform(samples[start : start + WINDOW])
    vad.flush()
    segments = []
    while not vad.empty():
        segment = vad.front
        segments.append(samples[segment.start : segment.start + len(segment.samples)])
        vad.pop()
    return segments


def transcribe(root: Path, segments: list[Samples]) -> str:
    asr = sherpa.OfflineRecognizer.from_whisper(
        encoder=str(root / "base.en-encoder.int8.onnx"),
        decoder=str(root / "base.en-decoder.int8.onnx"),
        tokens=str(root / "base.en-tokens.txt"),
        task="transcribe",
        provider="cpu",
        num_threads=4,
    )
    words = []
    for segment in segments:
        stream = asr.create_stream()
        stream.accept_waveform(RATE, segment)
        asr.decode_stream(stream)
        text = stream.result.text.strip()
        if text:
            words.append(text)
    return " ".join(words)
