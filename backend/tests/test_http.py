"""保留标准库真实 HTTP 编解码和 TLS 配置，仅用内存假套接字替代连接。"""

import asyncio
import io
import ssl
import threading
import time
from http.client import HTTPSConnection
from typing import Any, cast

import pytest

from speaking_practice.errors import Rejected
from speaking_practice.providers import http
from speaking_practice.providers.http import (
    CloudError,
    Endpoint,
    request,
    verify_deepseek,
)


class Wire:
    def __init__(self) -> None:
        self.hosts: list[str] = []
        self.sent = bytearray()
        self.closed = False
        self.reply: io.BytesIO = io.BytesIO()
        self.timeout: float | None = None
        self.connect_error: Exception | None = None

    def sendall(self, data: bytes) -> None:
        self.sent.extend(data)

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def makefile(self, mode: str) -> io.BytesIO:
        assert mode == "rb"
        return self.reply

    def shutdown(self, _: int) -> None:
        self.close()

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire()

    def connect(conn: Any) -> None:
        wire.hosts.append(conn.host)
        assert conn.port == 443 and conn.timeout == http.CONNECT_TIMEOUT
        assert conn._context.check_hostname
        assert conn._context.verify_mode == ssl.CERT_REQUIRED
        assert conn.auto_open == 0
        if wire.connect_error:
            raise wire.connect_error
        conn.sock = wire

    monkeypatch.setattr(HTTPSConnection, "connect", connect)
    return wire


def test_verification_and_legacy_timeout_settings(wire: Wire) -> None:
    assert (http.CONNECT_TIMEOUT, http.REQUEST_TIMEOUT) == (8, 40)
    wire.reply = io.BytesIO(
        b'HTTP/1.1 200 OK\r\n\r\n{"data":[{"id":"deepseek-flash"}]}'
    )
    asyncio.run(verify_deepseek("fake"))
    assert wire.sent.startswith(b"GET /models HTTP/1.1\r\n")
    assert b"Authorization: Bearer fake\r\n" in wire.sent
    assert wire.hosts == ["api.deepseek.com"]
    assert wire.timeout == 40
    assert wire.closed


def test_soe_prepared_bytes_are_not_reencoded(wire: Wire) -> None:
    wire.reply = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
    body = b'{"test": 1}'
    assert (
        asyncio.run(request(Endpoint.SOE, "mock-header", body, timestamp=123)) == b"{}"
    )
    assert wire.hosts == ["soe.tencentcloudapi.com"]
    assert wire.sent.startswith(b"POST / HTTP/1.1\r\n")
    assert b"X-TC-Timestamp: 123\r\n" in wire.sent
    assert b"Content-Type: application/json; charset=utf-8\r\n" in wire.sent
    assert wire.sent.endswith(body)


def test_soe_revoked_after_connect_sends_no_bytes(wire: Wire) -> None:
    async def revoked() -> None:
        assert wire.hosts == ["soe.tencentcloudapi.com"]
        raise Rejected

    with pytest.raises(Rejected):
        asyncio.run(
            request(Endpoint.SOE, "mock", b"{}", timestamp=123, before_send=revoked)
        )
    assert wire.closed and not wire.sent


def test_reject_arbitrary_urls_and_header_injection_before_connect(wire: Wire) -> None:
    for endpoint, auth in [
        ("http://api.deepseek.com/models", "mock"),
        ("https://example.test", "mock"),
        (Endpoint.MODELS, "mock\r\n next"),
    ]:
        with pytest.raises(CloudError):
            asyncio.run(request(cast(Endpoint, endpoint), auth))
    assert not wire.hosts


@pytest.mark.parametrize(
    "status,hint",
    [
        (301, "请求失败"),
        (307, "请求失败"),
        (401, "密钥无效"),
        (402, "余额不足"),
        (403, "密钥无效"),
        (429, "频繁"),
        (503, "请求失败"),
    ],
)
def test_no_redirect_no_retry_no_response_leaks(
    wire: Wire, status: int, hint: str
) -> None:
    wire.reply = io.BytesIO(
        f"HTTP/1.1 {status} private\r\nLocation: https://example.test/\r\n\r\nprivate".encode()
    )
    with pytest.raises(CloudError, match=hint) as exc:
        asyncio.run(request(Endpoint.CHAT, "private-header", b"private-text"))
    assert "private" not in repr(exc.value)
    assert wire.hosts == ["api.deepseek.com"]
    assert wire.sent.count(b"POST /chat/completions") == 1
    assert wire.closed


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("private"),
        ssl.SSLCertVerificationError("private"),
        OSError("private"),
    ],
)
def test_network_failures_are_sanitized_without_reconnect(
    wire: Wire, error: Exception
) -> None:
    wire.connect_error = error
    with pytest.raises(CloudError) as exc:
        asyncio.run(verify_deepseek("private"))
    assert "private" not in repr(exc.value)
    assert wire.hosts == ["api.deepseek.com"]
    assert not wire.sent


@pytest.mark.parametrize(
    "response",
    [
        b"Content-Length: 100\r\n\r\n{}",
        b"\r\nprivate-data",
        b"\r\n{}",
        b'\r\n{"data":[]}',
        b"Transfer-Encoding: chunked\r\n\r\n6\r\nabc",
    ],
)
def test_reject_truncation_and_invalid_model_responses(
    wire: Wire, response: bytes
) -> None:
    wire.reply = io.BytesIO(b"HTTP/1.1 200 OK\r\n" + response)
    with pytest.raises(CloudError) as exc:
        asyncio.run(verify_deepseek("private"))
    assert "private" not in repr(exc.value)
    assert len(wire.hosts) == 1


def test_stream_first_chunk_can_be_processed_before_second(wire: Wire) -> None:
    wire.reply = io.BytesIO(
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"1\r\na\r\n1\r\nb\r\n0\r\n\r\n"
    )
    pieces: list[bytes] = []

    async def consume(chunk: bytes) -> None:
        pieces.append(chunk)
        assert not wire.closed
        await asyncio.sleep(0)

    assert asyncio.run(request(Endpoint.CHAT, "mock", b"{}", consume=consume)) == b""
    assert pieces == [b"a", b"b"]
    assert wire.closed


def test_total_timeout_includes_drip_feed(
    wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Slow(io.BytesIO):
        def read1(self, size: int | None = -1) -> bytes:
            time.sleep(0.01)
            return super().read1(1)

    context = ssl.create_default_context()
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    monkeypatch.setattr(http, "REQUEST_TIMEOUT", 0.15)
    wire.reply = Slow(b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 300)
    with pytest.raises(CloudError, match="超时"):
        asyncio.run(request(Endpoint.CHAT, "mock", b"{}"))
    assert len(wire.hosts) == 1 and wire.closed


def test_connect_timeout_prevents_late_send(
    wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = ssl.create_default_context()
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    monkeypatch.setattr(http, "CONNECT_TIMEOUT", 0.08)
    original = HTTPSConnection.connect
    release = threading.Event()
    closed = threading.Event()
    original_close = wire.close

    def close() -> None:
        original_close()
        closed.set()

    monkeypatch.setattr(wire, "close", close)

    def slow(conn: HTTPSConnection) -> None:
        release.wait(timeout=2)
        original(conn)

    monkeypatch.setattr(HTTPSConnection, "connect", slow)

    async def exercise() -> None:
        try:
            with pytest.raises(CloudError, match="超时"):
                await request(Endpoint.CHAT, "mock", b"{}")
        finally:
            release.set()

    asyncio.run(exercise())
    assert closed.wait(timeout=2) and not wire.sent


def test_cancel_stream_closes_without_retry(wire: Wire) -> None:
    wire.reply = io.BytesIO(b"HTTP/1.1 200 OK\r\n\r\ntest")
    started = asyncio.Event()

    async def pause(_: bytes) -> None:
        started.set()
        await asyncio.Event().wait()

    async def exercise() -> None:
        task = asyncio.create_task(request(Endpoint.CHAT, "mock", b"{}", consume=pause))
        await asyncio.wait_for(started.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    assert wire.closed and len(wire.hosts) == 1
