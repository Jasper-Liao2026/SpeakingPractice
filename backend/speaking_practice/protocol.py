"""本机管道帧。4 字节小端头长、UTF-8 JSON 头、可选二进制块。"""

import json
import math
import struct
from dataclasses import dataclass
from typing import BinaryIO

VERSION = 1
MAX_HEADER = 64 * 1024
MAX_BLOCK = 256 * 1024
KINDS = {
    "request",
    "cancel",
    "progress",
    "success",
    "error",
    "chunk",
    "vault",
    "vault_result",
}


@dataclass(frozen=True)
class Frame:
    generation: str
    request: int
    operation: str
    kind: str
    seq: int
    data: dict[str, object]
    payload: bytes = b""


def _validate(header: dict[str, object]) -> None:
    if set(header) != {
        "version",
        "generation",
        "request",
        "operation",
        "kind",
        "seq",
        "data",
        "size",
    }:
        raise ValueError("帧字段错误")
    for key in ("version", "request", "seq", "size"):
        value = header[key]
        if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
            raise ValueError("帧数字字段错误")
    if header["version"] != VERSION or not header["request"]:
        raise ValueError("协议版本或请求号错误")
    for key in ("generation", "operation", "kind"):
        field = header[key]
        if not isinstance(field, str) or not field or len(field) > 64:
            raise ValueError("帧标识错误")
    if header["kind"] not in KINDS or not isinstance(header["data"], dict):
        raise ValueError("帧类型错误")
    size = header["size"]
    if not isinstance(size, int) or size > MAX_BLOCK:
        raise ValueError("二进制块过大")


def encode(frame: Frame) -> bytes:
    head = {
        "version": VERSION,
        "generation": frame.generation,
        "request": frame.request,
        "operation": frame.operation,
        "kind": frame.kind,
        "seq": frame.seq,
        "data": frame.data,
        "size": len(frame.payload),
    }
    _validate(head)
    raw = json.dumps(head, ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > MAX_HEADER:
        raise ValueError("帧头过大")
    return struct.pack("<I", len(raw)) + raw + frame.payload


def _read(stream: BinaryIO, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = stream.read(size - len(buf))
        if not chunk:
            raise EOFError("帧意外中断")
        buf.extend(chunk)
    return bytes(buf)


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("帧字段重复")
    return fields


def _invalid_number(_: str) -> None:
    raise ValueError("非法数字")


def _finite_float(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("浮点数超出范围")
    return number


def read_frame(stream: BinaryIO) -> Frame | None:
    first = stream.read(1)
    if not first:
        return None
    (length,) = struct.unpack("<I", first + _read(stream, 3))
    if not 0 < length <= MAX_HEADER:
        raise ValueError("帧头长度错误")
    header = json.loads(
        _read(stream, length).decode("utf-8"),
        object_pairs_hook=_object,
        parse_constant=_invalid_number,
        parse_float=_finite_float,
    )
    if type(header) is not dict:
        raise ValueError("帧头错误")
    _validate(header)
    header.pop("version")
    payload = _read(stream, header.pop("size"))
    return Frame(**header, payload=payload)
