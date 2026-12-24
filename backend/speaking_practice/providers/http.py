"""固定的 HTTPS 目标，独立的一次性连接，流式与普通请求共用总时限。"""

import asyncio
import json
import socket
import ssl
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from enum import Enum
from http.client import HTTPException, HTTPResponse, HTTPSConnection

CONNECT_TIMEOUT = 8.0
REQUEST_TIMEOUT = 40.0
MAX_RESPONSE = 8 << 20
# 长响应不能占满管道读写所用的默认执行器。线程在首次请求时才启动。
_NETWORK = ThreadPoolExecutor(max_workers=8, thread_name_prefix="https")
type Consume = Callable[[bytes], Awaitable[None]]


class Endpoint(Enum):
    MODELS = ("GET", "api.deepseek.com", "/models")
    CHAT = ("POST", "api.deepseek.com", "/chat/completions")
    SOE = ("POST", "soe.tencentcloudapi.com", "/")


class CloudError(Exception):
    """只包含应用预设提示，不携带响应、请求参数或下层异常文字。"""


def _status(endpoint: Endpoint, status: int) -> None:
    if status == 200:
        return
    service = "腾讯云 SOE" if endpoint is Endpoint.SOE else "DeepSeek"
    if status in (401, 403):
        raise CloudError(
            "腾讯云鉴权失败，请检查系统时间、SOE 权限及设置中的凭据。"
            if endpoint is Endpoint.SOE
            else "DeepSeek 密钥无效或无权访问，请在设置中更换。"
        )
    if status == 402:
        raise CloudError(f"{service} 余额不足，请检查账号余额。")
    if status == 429:
        raise CloudError(f"{service} 请求频繁，请稍后重试。")
    raise CloudError(f"{service} 请求失败，请检查服务状态后重试。")


class _Exchange:
    """阻塞 I/O 在工作线程运行。取消时中止套接字并禁止排队中的发送。"""

    def __init__(self) -> None:
        self.stopped = threading.Event()
        self.sock: socket.socket | None = None
        self.connection: HTTPSConnection | None = None
        self.response: HTTPResponse | None = None

    def connect(self, host: str) -> None:
        context = ssl.create_default_context()
        conn = HTTPSConnection(host, timeout=CONNECT_TIMEOUT, context=context)
        conn.auto_open = 0  # 只允许本次显式连接，断线不重连。
        self.connection = conn
        try:
            if self.stopped.is_set():
                raise ConnectionError
            conn.connect()
            self.sock = conn.sock
            if self.sock is None:
                raise ConnectionError
            self.sock.settimeout(REQUEST_TIMEOUT)
        finally:
            if self.stopped.is_set():
                conn.close()

    def send(
        self, method: str, path: str, body: bytes | None, headers: dict[str, str]
    ) -> HTTPResponse:
        conn = self.connection
        if conn is None or self.stopped.is_set():
            raise ConnectionError
        conn.request(method, path, body=body, headers=headers)
        response = self.response = conn.getresponse()
        if self.stopped.is_set():
            response.close()
            raise ConnectionError
        return response

    def close(self) -> None:
        self.stopped.set()
        if self.sock:
            with suppress(OSError):
                self.sock.shutdown(socket.SHUT_RDWR)
        with suppress(OSError):
            if self.connection:
                self.connection.close()
        with suppress(OSError):
            if self.response:
                self.response.close()


async def request(
    endpoint: Endpoint,
    authorization: str,
    body: bytes | None = None,
    *,
    timestamp: int | None = None,
    consume: Consume | None = None,
    before_send: Callable[[], Awaitable[None]] | None = None,
) -> bytes:
    """流模式按收到的原始字节回调。只在非流模式累积响应。"""
    if (
        not isinstance(endpoint, Endpoint)
        or (endpoint is Endpoint.MODELS) != (body is None)
        or (endpoint is Endpoint.SOE) != (timestamp is not None)
        or (timestamp is not None and type(timestamp) is not int)
        or not authorization.strip()
        or not authorization.isascii()
        or not authorization.isprintable()
    ):
        raise CloudError("云端请求参数无效。")
    method, host, path = endpoint.value
    service = "腾讯云 SOE" if endpoint is Endpoint.SOE else "DeepSeek"
    headers = {"Authorization": authorization}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if endpoint is Endpoint.SOE:
        headers.update(
            {
                "Content-Type": "application/json; charset=utf-8",
                "X-TC-Action": "TransmitOralProcessWithInit",
                "X-TC-Version": "2018-07-24",
                "X-TC-Timestamp": str(timestamp),
                "X-TC-Region": "ap-shanghai",
            }
        )
    exchange = _Exchange()
    loop = asyncio.get_running_loop()
    data = bytearray()
    size = 0
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            async with asyncio.timeout(CONNECT_TIMEOUT):
                await loop.run_in_executor(_NETWORK, exchange.connect, host)
            if before_send:
                await before_send()
            response = await loop.run_in_executor(
                _NETWORK, exchange.send, method, path, body, headers
            )
            _status(endpoint, response.status)
            while piece := await loop.run_in_executor(
                _NETWORK, response.read1, 64 << 10
            ):
                size += len(piece)
                if size > MAX_RESPONSE:
                    raise HTTPException()
                if consume:
                    await consume(piece)
                else:
                    data.extend(piece)
            if response.length or not size:
                raise HTTPException()
    except TimeoutError:
        raise CloudError(f"{service} 请求超时，请检查网络后重试。") from None
    except (HTTPException, ValueError, RecursionError):
        raise CloudError(f"{service} 返回格式异常，请稍后重试。") from None
    except OSError:
        raise CloudError(f"无法连接{service}，请检查网络后重试。") from None
    finally:
        exchange.close()
    return bytes(data)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


async def verify_deepseek(key: str) -> None:
    body = await request(Endpoint.MODELS, f"Bearer {key}")
    try:
        response = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
        # Python 解码器默认接受 NaN、溢出为无穷大的数值和孤立代理字符。
        # 验证整份返回值可按标准 JSON 和 UTF-8 表示之后才允许更换凭据。
        json.dumps(response, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        raise CloudError("DeepSeek 返回格式异常，请稍后重试。") from None
    if not isinstance(response, dict) or not isinstance(response.get("data"), list):
        raise CloudError("DeepSeek 返回内容不完整，请重试。")
    if not any(
        isinstance(item, dict) and item.get("id") == "deepseek-flash"
        for item in response["data"]
    ):
        raise CloudError("当前账号无法访问 DeepSeek Flash，请检查账号的模型权限。")
