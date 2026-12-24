"""验证出站请求、相邻聊天的隔离和非流式完成。始终注入内存传输。"""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from speaking_practice.errors import Rejected
from speaking_practice.providers.deepseek import (
    BUDGET,
    DeepSeek,
    encode,
    messages,
    partner,
)
from speaking_practice.providers.http import CloudError, Consume, Endpoint


def test_utf8_budget_newest_ten_no_gaps_and_exact_limit() -> None:
    history = [(f"q{i}", f"a{i}") for i in range(12)]
    chat = messages("system", history, "现在")
    assert [m["content"] for m in chat] == [
        "system",
        *(v for pair in history[2:] for v in pair),
        "现在",
    ]
    assert [m["role"] for m in chat] == [
        "system",
        *(["user", "assistant"] * 10),
        "user",
    ]
    history[10] = ("old", "猫" * 6000)
    assert [m["content"] for m in messages("system", history, "now")] == [
        "system",
        "q11",
        "a11",
        "now",
    ]
    text = "猫🙂" * 100 + "a" * (BUDGET - 64 - 700 - 1)
    assert messages("s", [], text)[1]["content"] == text
    with pytest.raises(CloudError, match="过长"):
        messages("s", [], text + "a")
    with pytest.raises(CloudError, match="没有可发送"):
        messages("s", [], " ")
    assert len(messages("s", [("a", "猫")], "x" * (BUDGET - 64 - 1 - 68))) == 4
    assert len(messages("s", [("a", "猫")], "x" * (BUDGET - 64 - 1 - 67))) == 2


@pytest.mark.parametrize(
    ("level", "span"), [("A1", "10–25"), ("B1", "20–50"), ("C1", "30–80")]
)
def test_chat_body_sentence_precedes_stop_and_eof(level: str, span: str) -> None:
    async def run() -> None:
        vault = AsyncMock()
        vault.read_deepseek.return_value = "mock-key"
        seen: list[str] = []
        deltas: list[str] = []
        early, resume = asyncio.Event(), asyncio.Event()

        async def send(
            endpoint: Endpoint,
            auth: str,
            body: bytes,
            *,
            consume: Consume | None = None,
        ) -> bytes:
            assert endpoint == Endpoint.CHAT and auth == "Bearer mock-key" and consume
            payload = json.loads(body)
            assert payload == {
                "model": "deepseek-flash",
                "max_tokens": 2048,
                "stream": True,
                "thinking": {"type": "disabled"},
                "messages": messages(partner(level), [("q", "a")], "你好"),
            }
            assert "Mia" in payload["messages"][0]["content"] and span in partner(level)
            await consume(b'data: {"choices":[{"delta":{"content":"Hi!"}}]}\n\n')
            early.set()
            await resume.wait()
            await consume(
                b'data: {"choices":[{"delta":{"content":" How are you?"},"finish_reason":"stop"}]}\n\n'
            )
            pytest.fail("收到 stop 后不应再等下一次读取")

        async def emit(text: str) -> None:
            deltas.append(text)

        async def sentence(text: str) -> None:
            seen.append(text)

        service = DeepSeek(vault, send)
        task = asyncio.create_task(
            service.chat(level, [("q", "a")], "你好", emit, sentence)
        )
        await early.wait()
        assert not task.done() and seen == deltas == ["Hi!"]
        resume.set()
        assert await task == "Hi! How are you?"
        assert seen == ["Hi!", "How are you?"]
        assert deltas == ["Hi!", " How are you?"]
        vault.read_deepseek.assert_awaited_once()

    asyncio.run(asyncio.wait_for(run(), 3))


def test_broken_stream_does_not_retry_or_pollute_the_next_answer() -> None:
    async def run() -> None:
        vault = AsyncMock()
        vault.read_deepseek.return_value = "mock-key"
        replies = [
            b'data: {"choices":[{"delta":{"content":"Partial"}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"New"},"finish_reason":"stop"}]}\n\n',
        ]

        async def send(
            endpoint: Endpoint,
            auth: str,
            body: bytes,
            *,
            consume: Consume | None = None,
        ) -> bytes:
            assert consume
            await consume(replies.pop(0))
            return b""

        service = DeepSeek(vault, send)
        with pytest.raises(CloudError, match="中断"):
            await service.chat("B1", [], "test", AsyncMock(), AsyncMock())
        assert len(replies) == 1
        assert await service.chat("B1", [], "next", AsyncMock(), AsyncMock()) == "New"

    asyncio.run(run())


def test_missing_credentials_and_budget_fail_before_http() -> None:
    vault, request = AsyncMock(), AsyncMock()
    vault.read_deepseek.return_value = None
    client = DeepSeek(vault, request)
    with pytest.raises(CloudError):
        asyncio.run(client.chat("B1", [], "猫" * BUDGET, AsyncMock(), AsyncMock()))
    vault.read_deepseek.assert_not_awaited()
    with pytest.raises(Rejected) as error:
        asyncio.run(client.chat("B1", [], "hello", AsyncMock(), AsyncMock()))
    assert error.value.code == "missing_deepseek"
    request.assert_not_awaited()


@pytest.mark.parametrize("report", [True, False])
def test_complete_settings_and_stops(report: bool) -> None:
    vault, request = AsyncMock(), AsyncMock()
    vault.read_deepseek.return_value = "mock-key"
    choice = {"message": {"content": " result "}, "finish_reason": "stop"}
    request.return_value = encode({"choices": [choice]}).encode()
    client = DeepSeek(vault, request)
    items = messages("system", [], "hi")
    assert asyncio.run(client.complete(items, report)) == "result"
    request.assert_awaited_once()
    assert request.await_args is not None
    body = json.loads(request.await_args.args[2])
    assert body["stream"] is False and "response_format" not in body
    assert body["messages"] == items and body["thinking"] == {"type": "disabled"}
    assert body.get("temperature") == (0.2 if report else None)


@pytest.mark.parametrize(
    ("reason", "hint"),
    [
        ("length", "截断"),
        ("content_filter", "内容审核"),
        ("insufficient_system_resource", "资源不足"),
        ("other", "中断"),
        (None, "缺少完成状态"),
        ("stop", "未返回评分内容"),
    ],
)
def test_report_errors(reason: str | None, hint: str) -> None:
    vault, request = AsyncMock(), AsyncMock()
    vault.read_deepseek.return_value = "mock-key"
    request.return_value = encode(
        {"choices": [{"message": {"content": " "}, "finish_reason": reason}]}
    ).encode()
    with pytest.raises(CloudError, match=hint):
        asyncio.run(DeepSeek(vault, request).complete([], True))
