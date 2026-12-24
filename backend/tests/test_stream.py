"""复用旧版 SSE 样例并覆盖单字节边界和过大事件。"""

import asyncio
import json

import pytest

from speaking_practice.providers.http import CloudError
from speaking_practice.providers.stream import BROKEN, MAX_EVENT, Stream


def event(text: str, finish: str | None = None) -> bytes:
    choice = {"delta": {"content": text}, "finish_reason": finish}
    return (
        "data: " + json.dumps({"choices": [choice]}, ensure_ascii=False) + "\r\n\r\n"
    ).encode()


class Capture:
    def __init__(self) -> None:
        self.data: list[tuple[str, str]] = []
        self.stream = Stream(self.delta, self.sentence)

    async def delta(self, text: str) -> None:
        self.data.append(("delta", text))

    async def sentence(self, text: str) -> None:
        self.data.append(("sentence", text))


def test_split_utf8_multiline_and_early_sentence() -> None:
    async def run() -> None:
        capture = Capture()
        await capture.stream.push(b': heartbeat\r\n\r\ndata: {"choices":[]}\n\n')
        await capture.stream.push(
            b'data: {"choices":\r\ndata: [{"delta":{"content":"I"}}]}\r\n\r\n'
        )
        assert capture.data == [("delta", "I")]
        await capture.stream.push(event(" went there."))
        assert capture.data[-2:] == [
            ("delta", " went there."),
            ("sentence", "I went there."),
        ]
        texts = [
            " Ask Dr.",
            " Smith about 3.",
            "5 miles. It’s fun!",
            " 🐈 你好！",
            " One more",
        ]
        for text in texts:
            for byte in event(text):
                await capture.stream.push(bytes([byte]))
        assert not capture.stream.complete
        await capture.stream.push(event(" thing", "stop") + b"data: [DONE]\n\n")
        await capture.stream.push(event("stale", "stop"))
        assert [text for kind, text in capture.data if kind == "sentence"] == [
            "I went there.",
            "Ask Dr. Smith about 3.5 miles.",
            "It’s fun!",
            "🐈 你好！",
            "One more thing",
        ]
        assert capture.stream.finish() == "I went there." + "".join(texts) + " thing"

    asyncio.run(run())


@pytest.mark.parametrize(
    ("answer", "sentences"),
    [
        (
            "Mr. Smith met Prof. Grant at St. James.",
            ["Mr. Smith met Prof. Grant at St. James."],
        ),
        ("“Really?!” Sure... Let’s go", ["“Really?!”", "Sure...", "Let’s go"]),
        ("U.S. customs, e.g. tips.\nFinal", ["U.S. customs, e.g. tips.", "Final"]),
        ("He’s 3. 🎂\nNext", ["He’s 3.", "Next"]),
        ("A total of 3.", ["A total of 3."]),
        ("一。二？三！", ["一。", "二？", "三！"]),
    ],
)
def test_boundaries(answer: str, sentences: list[str]) -> None:
    capture = Capture()
    asyncio.run(capture.stream.push(event(answer, "stop")))
    assert capture.stream.finish() == answer
    assert capture.data == [("delta", answer), *(("sentence", s) for s in sentences)]


@pytest.mark.parametrize(
    "raw",
    [
        b"data: [DONE]\n\n",
        b"data: {bad}\n\n",
        b'data: {"error":"sensitive"}\n\n',
        b"data: \xff\n\n",
        b"data: []\n\n",
        b"data: {}\n\n",
        b'data: {"choices":[{"finish_reason":12}]}\n\n',
        b'data: {"choices":[{"delta":{"content":7}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"\\udfff"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"x"}}],"choices":[]}\n\n',
        b"x" * (MAX_EVENT + 1),
        b"data: " + b"x" * 33000 + b"\ndata: " + b"x" * 33000 + b"\n",
        event("sensitive", "length"),
        event("sensitive", "content_filter"),
    ],
)
def test_malformed_stream_fails_without_leaking_data(raw: bytes) -> None:
    capture = Capture()
    with pytest.raises(CloudError) as exc:
        asyncio.run(capture.stream.push(raw))
    assert str(exc.value) == BROKEN
    assert not capture.data
    with pytest.raises(CloudError):
        capture.stream.finish()


def test_stop_required_and_oversize_delta_is_chunked() -> None:
    async def run() -> None:
        capture = Capture()
        for _ in range(4):
            await capture.stream.push(event("🐈" * 8192))
        with pytest.raises(CloudError):
            await capture.stream.push(event("!", "stop"))
        with pytest.raises(CloudError):
            capture.stream.finish()
        for raw in [event("words"), event("...", "stop"), event("words", "stop")[:-1]]:
            stream = Capture().stream
            await stream.push(raw)
            with pytest.raises(CloudError):
                stream.finish()
        capture = Capture()
        text = "a" * 50000
        await capture.stream.push(event(text, "stop"))
        assert capture.stream.finish() == text
        parts = [value for kind, value in capture.data if kind == "delta"]
        assert len(parts) > 1 and "".join(parts) == text

    asyncio.run(run())
