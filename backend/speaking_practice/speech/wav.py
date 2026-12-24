"""与录音器和旧版语音进程共用的单声道 PCM16 WAV 格式。"""

import struct

RATE = 16_000
MAX_RECORDING = 44 + 60 * RATE * 2


def header(rate: int, size: int) -> bytes:
    return struct.pack(
        "<4sI8sIHHIIHH4sI",
        b"RIFF",
        size + 36,
        b"WAVEfmt ",
        16,
        1,
        1,
        rate,
        rate * 2,
        2,
        16,
        b"data",
        size,
    )


def validate_wav(wav: bytes, rate: int) -> None:
    size = len(wav) - 44
    if not 0 < size <= 0xFFFFFFFF - 36 or size % 2 or rate not in (RATE, 24_000):
        raise ValueError("音频格式无效")
    if wav[:44] != header(rate, size):
        raise ValueError("音频格式无效")


def validate_recording(wav: bytes) -> None:
    if len(wav) > MAX_RECORDING:
        raise ValueError("录音时长超过 60 秒")
    validate_wav(wav, RATE)
