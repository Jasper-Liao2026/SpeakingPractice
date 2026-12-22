"""T003 专用的确定性服务。只读写私有管道，不接触业务目录或外部服务。"""

import io
import sys
import time
import wave
from pathlib import Path

# 测试用 -I -B 从空临时目录启动，只加载同一源码树下的协议模块。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from speaking_practice.protocol import Frame, encode, read_frame


def wav() -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 24000, 0, "NONE", ""))
        audio.writeframes(b"\x01\x00" * 2400)
    return output.getvalue()


def send(
    request: Frame,
    data: dict[str, object],
    seq: int = 0,
    kind: str = "success",
    payload: bytes = b"",
) -> None:
    message = Frame(
        request.generation, request.request, request.operation, kind, seq, data, payload
    )
    sys.stdout.buffer.write(encode(message))
    sys.stdout.buffer.flush()


def serve() -> None:
    hello = read_frame(sys.stdin.buffer)
    if hello is None or (hello.kind, hello.operation, hello.seq) != (
        "request",
        "hello",
        0,
    ):
        raise ValueError
    send(hello, {"build": "duplex-test"})
    # 故意保留未完结请求，直到测试客户端确认收到首句 WAV 后才继续。
    pending: dict[int, Frame] = {}
    seen = {hello.request}
    while (msg := read_frame(sys.stdin.buffer)) is not None:
        if msg.generation != hello.generation or msg.seq or msg.payload:
            raise ValueError
        if msg.kind == "cancel":
            cancelled = pending.pop(msg.request)
            if cancelled.operation != msg.operation:
                raise ValueError
            send(cancelled, {}, 2, "error")
            continue
        if msg.kind != "request" or msg.request in seen:
            raise ValueError
        seen.add(msg.request)
        match msg.operation:
            case "stream_chat":
                pending[msg.request] = msg
                reply = f"reply-{msg.data['id']}"
                send(msg, {"id": reply, "delta": "Hello!"}, 0, "progress")
                send(msg, {"id": reply, "index": 0}, 1, "progress")
            case "sentence_audio":
                if msg.data != {"id": "reply-a", "index": 0} or not pending:
                    raise ValueError
                send(msg, {}, payload=wav())
            case "snapshot":
                send(msg, {"messages": [], "pending": len(pending)})
            case "release":
                if len(pending) != 1:
                    raise ValueError
                _, stream = pending.popitem()
                reply = f"reply-{stream.data['id']}"
                send(stream, {"id": reply, "delta": " Bye!"}, 2, "progress")
                send(stream, {"id": reply, "index": 1}, 3, "progress")
                send(stream, {"id": reply, "sentences": ["Hello!", "Bye!"]}, 4)
                send(msg, {})
            case "stall":
                continue
            case "stop_reading":
                send(msg, {})
                time.sleep(6)  # 如果宿主回收失效也不让故障注入无限卡住。
                return
            case "exit":
                return
            case "short" | "oversize":
                sys.stdout.buffer.write(
                    b"\x01\x00" if msg.operation == "short" else b"\xff" * 4
                )
                return
            case _:
                raise ValueError


if __name__ == "__main__":
    try:
        serve()
    except (KeyError, EOFError, ValueError, OSError, RecursionError):
        sys.exit(2)
