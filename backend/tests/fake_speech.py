"""以真实管道模拟模型卡死、异常输出和分段回调。"""

import os
import struct
import sys
import time

test = sys.argv[1]
if "SPEECH_TEST_SENTINEL" in os.environ:
    sys.exit(3)
if test == "blocked_input":
    time.sleep(60)

source, sink = sys.stdin.buffer, sys.stdout.buffer


def emit(data: bytes, partial: bool = False) -> None:
    sink.write(struct.pack("<II", serial, len(data) | (partial << 31)) + data)
    sink.flush()


while raw := source.read(8):
    serial, size = struct.unpack("<II", raw)
    data = source.read(size)
    match test:
        case "silence" | "after" | "combined" | "body" | "wrong_id":
            if test == "after":
                emit(b"One", True)
            flags = 1 << 30
            if test == "combined":
                flags |= 1 << 31
            if test == "body":
                flags |= 1
            sink.write(struct.pack("<II", serial + (test == "wrong_id"), flags))
            sink.flush()
        case "hang":
            emit(b"One", True)
            time.sleep(60)
        case "short":
            sink.write(struct.pack("<II", serial, 3) + b"A")
            break
        case "oversize":
            sink.write(struct.pack("<II", serial, (32 << 20) + 1))
            break
        case "stale":
            serial += 1
            emit(b"9")
        case "duplicate":
            emit(b"9")
            emit(b"8")
        case "partial":
            emit(b"One", True)
            emit(b"One two", True)
            emit(b"One two 3")
        case "changed":
            emit(b"One", True)
            emit(b"Two")
        case "vad":
            emit(b"\1")
        case _:
            emit(bytes.fromhex(test))
