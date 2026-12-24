"""开发窗口的内存传输。只生成协议响应，完全不创建网络连接。"""

import asyncio
import json
from collections.abc import Awaitable, Callable

from .http import CloudError, Consume, Endpoint


async def verify(key: str) -> None:
    if key not in ("mock-key", "mock-new"):
        raise CloudError("隔离测试验证失败。")


def event(text: str, reason: str | None = None) -> bytes:
    choice = {"delta": {"content": text}, "finish_reason": reason}
    return (
        "data: " + json.dumps({"choices": [choice]}, ensure_ascii=False) + "\r\n\r\n"
    ).encode()


async def request(
    endpoint: Endpoint,
    authorization: str,
    body: bytes | None = None,
    *,
    timestamp: int | None = None,
    consume: Consume | None = None,
    before_send: Callable[[], Awaitable[None]] | None = None,
) -> bytes:
    if before_send:
        await before_send()
    if not body:
        raise CloudError("云端请求参数无效。")
    data = json.loads(body)
    if endpoint is Endpoint.SOE:
        result = {"SessionId": data["SessionId"], "Status": "Evaluating"}
        if data["IsEnd"]:
            result.update(Status="Finished", PronAccuracy=0)
        return json.dumps({"Response": result}).encode()
    if endpoint is not Endpoint.CHAT:
        raise CloudError("云端请求参数无效。")
    if consume:
        await consume(event("Pretty "))
        await consume(event("good!"))
        # 给真实管道留出在 stop 前回读、提前合成和取消的窗口。
        await asyncio.sleep(0.12)
        await consume(event("", "stop"))
        return b""
    content = "很好！"
    if data["messages"][0]["content"].startswith("你是英语口语评阅员"):
        content = json.dumps(
            {
                "grammar": {"score": 0, "reason": "示例"},
                "issues": [],
                "rewrite": "I went shopping.",
            }
        )
    return json.dumps(
        {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
    ).encode()
