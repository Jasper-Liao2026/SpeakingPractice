"""DeepSeek 的请求预算、流式对话和非流式完成。传输由入口注入。"""

import json
from typing import Protocol

from ..errors import Rejected
from .http import CloudError, Consume, Endpoint
from .stream import Emit, Stream, parse_json

BUDGET = 16 * 1024
MODEL = "deepseek-flash"
INVALID_RESPONSE = "DeepSeek 返回内容不完整，请重试。"
_STYLE = {
    "A1": "A1–A2: use common words and simple sentences, around 10–25 words.",
    "B1": "B1–B2: use everyday language with some compound sentences, around 20–50 words.",
    "C1": "C1–C2: use rich vocabulary, idioms and complex phrasing, around 30–80 words.",
}

type History = list[tuple[str, str]]
type Messages = list[dict[str, str]]


class Credentials(Protocol):
    async def read_deepseek(self) -> str | None: ...


class Request(Protocol):
    async def __call__(
        self,
        endpoint: Endpoint,
        authorization: str,
        body: bytes,
        /,
        *,
        consume: Consume | None = None,
    ) -> bytes: ...


class _Stopped(Exception):
    """正常 stop 已处理。关闭本次响应，无需等服务端关闭长连接。"""


def encode(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def partner(level: str) -> str:
    style = _STYLE.get(level, _STYLE["B1"])
    return (
        "You are Mia, a warm, curious English-speaking friend who likes hiking and cooking. "
        "Reply only in natural spoken English, even to Chinese messages. Use plain text for audio. "
        "Continue the conversation and share bits of fictional daily life. Change topics naturally "
        "and sometimes end with a statement. Never grade or correct the speaker in chat. "
        "Do not assume memories beyond this conversation. Normally reply in 1–3 sentences. "
        f"{style} You may go longer for explicit requests for detail."
    )


def messages(system: str, history: History, text: str) -> Messages:
    # 沿用旧版的保守估算。系统与本条、每轮问答各留 64 字节结构开销。
    remaining = BUDGET - len(system.encode()) - len(text.encode()) - 64
    if remaining < 0:
        raise CloudError("这条消息过长，请分段发送。")
    if not text.strip():
        raise CloudError("没有可发送的内容。")
    start = len(history)
    for question, answer in reversed(history[-10:]):
        remaining -= len(question.encode()) + len(answer.encode()) + 64
        if remaining < 0:
            break
        start -= 1
    result = [{"role": "system", "content": system}]
    for question, answer in history[start:]:
        result.append({"role": "user", "content": question})
        result.append({"role": "assistant", "content": answer})
    result.append({"role": "user", "content": text})
    return result


def _body(items: Messages, *, stream: bool, report: bool = False) -> bytes:
    payload: dict[str, object] = {
        "model": MODEL,
        "messages": items,
        "max_tokens": 2048,
        "thinking": {"type": "disabled"},
        "stream": stream,
    }
    if report:
        payload["temperature"] = 0.2
    return encode(payload).encode()


def _completion(raw: bytes, report: bool) -> str:
    try:
        response = parse_json(raw)
    except ValueError:
        raise CloudError(INVALID_RESPONSE) from None
    if not isinstance(response, dict) or "error" in response:
        raise CloudError(INVALID_RESPONSE)
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise CloudError(INVALID_RESPONSE)
    choice = choices[0]
    reason = choice.get("finish_reason")
    if reason != "stop":
        if not report:
            raise CloudError(INVALID_RESPONSE)
        if not isinstance(reason, str):
            raise CloudError("评分响应缺少完成状态，请稍后重试。")
        errors = {
            "length": "语言评分达到输出上限，结果被截断。可重试评分或分段练习。",
            "content_filter": "评分服务未通过内容审核，请换个表达再试。",
            "insufficient_system_resource": "评分服务资源不足，请稍后重试。",
        }
        raise CloudError(errors.get(reason, "评分服务中断，请稍后重试。"))
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise CloudError(
            "DeepSeek 未返回评分内容，请稍后重试语言评分。"
            if report
            else INVALID_RESPONSE
        )
    return content.strip()


class DeepSeek:
    def __init__(self, vault: Credentials, request: Request):
        self.vault = vault
        self.request = request

    async def _authorization(self) -> str:
        key = await self.vault.read_deepseek()
        if not key:
            raise Rejected("missing_deepseek")
        return f"Bearer {key}"

    async def complete(self, messages: Messages, report: bool) -> str:
        raw = await self.request(
            Endpoint.CHAT,
            await self._authorization(),
            _body(messages, stream=False, report=report),
        )
        return _completion(raw, report)

    async def chat(
        self, level: str, history: History, text: str, delta: Emit, sentence: Emit
    ) -> str:
        body = _body(messages(partner(level), history, text), stream=True)
        stream = Stream(delta, sentence)

        async def consume(chunk: bytes) -> None:
            await stream.push(chunk)
            if stream.complete:
                raise _Stopped

        try:
            await self.request(
                Endpoint.CHAT, await self._authorization(), body, consume=consume
            )
        except _Stopped:
            pass
        return stream.finish()
