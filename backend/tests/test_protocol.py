import io
import struct
from dataclasses import replace

import pytest

from speaking_practice.protocol import MAX_BLOCK, MAX_HEADER, Frame, encode, read_frame

SAMPLE = Frame(
    "test", 12, "sentence_audio", "success", 0, {"text": "口语"}, b"\x00\xff"
)


class Fragmented(io.BytesIO):
    def read(self, size: int | None = -1) -> bytes:
        return super().read(0 if size == 0 else 1)


def test_fragmented_headers_and_binary() -> None:
    stream = Fragmented(encode(SAMPLE) * 2)
    assert read_frame(stream) == read_frame(stream) == SAMPLE
    assert read_frame(stream) is None


def test_truncated_frame() -> None:
    blob = encode(SAMPLE)
    for cut in range(1, len(blob)):
        with pytest.raises(EOFError):
            read_frame(io.BytesIO(blob[:cut]))


@pytest.mark.parametrize("size", [0, MAX_HEADER + 1, 0xFFFFFFFF])
def test_header_limit(size: int) -> None:
    with pytest.raises(ValueError):
        read_frame(io.BytesIO(struct.pack("<I", size)))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("size", str(MAX_BLOCK + 1)),
        ("size", "-1"),
        ("size", "true"),
        ("size", '0, "size": 0'),
        ("size", "NaN"),
        ("size", "[]"),
        ("version", "2"),
        ("request", "0"),
        ("seq", "1.5"),
    ],
)
def test_invalid_header_before_payload(key: str, value: str) -> None:
    header = encode(SAMPLE)[4:-2]
    number = {"size": 2, "request": 12, "version": 1, "seq": 0}[key]
    header = header.replace(f'"{key}": {number}'.encode(), f'"{key}": {value}'.encode())
    with pytest.raises(ValueError):
        read_frame(io.BytesIO(struct.pack("<I", len(header)) + header))


def test_outgoing_size_limits() -> None:
    with pytest.raises(ValueError):
        encode(replace(SAMPLE, payload=bytes(MAX_BLOCK + 1)))
    with pytest.raises(ValueError):
        encode(replace(SAMPLE, data={"text": "啊" * MAX_HEADER}))


@pytest.mark.parametrize("number", [b"1e400", b"-1e400"])
def test_nested_number_overflow(number: bytes) -> None:
    header = encode(replace(SAMPLE, data={"scores": [0.25]}, payload=b""))[4:]
    header = header.replace(b"0.25", number)
    with pytest.raises(ValueError):
        read_frame(io.BytesIO(struct.pack("<I", len(header)) + header))
