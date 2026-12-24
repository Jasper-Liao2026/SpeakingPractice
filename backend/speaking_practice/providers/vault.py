"""主进程专用凭据接口。网页命令只允许查询配置状态。"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from itertools import count

from ..protocol import Frame

VAULT_START = 1 << 31
SLOTS = ("deepseek", "soe")
type Send = Callable[[Frame], Awaitable[None]]
type Verify = Callable[[str], Awaitable[None]]


class VaultError(Exception):
    """上层只把固定错误码交给宿主。"""


def _graphic(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value.isascii()
        and value.isprintable()
        and " " not in value
    )


def _pair(secret_id: object, key: object) -> bool:
    return (
        isinstance(secret_id, str)
        and secret_id.isascii()
        and secret_id.isalnum()
        and _graphic(key)
    )


class Vault:
    def __init__(self, generation: str, send: Send):
        self._generation = generation
        self._send = send
        self._next = count(VAULT_START)
        self._pending: dict[int, tuple[str, asyncio.Future[object]]] = {}
        self._locks = {slot: asyncio.Lock() for slot in SLOTS}

    def accept(self, frame: Frame) -> None:
        pending = self._pending.get(frame.request)
        if (
            frame.kind != "vault_result"
            or frame.generation != self._generation
            or frame.seq
            or frame.payload
            or not pending
            or frame.operation != pending[0]
        ):
            raise ValueError("凭据应答不匹配")
        op, waiter = pending
        value = frame.data.get("value")
        failure = frame.data == {"error": "vault"}
        if not failure and (
            set(frame.data) != {"value"}
            or (op == "configured" and type(value) is not bool)
            or (op == "read" and value is not None and not isinstance(value, str))
            or (op in ("write", "clear") and value is not None)
        ):
            raise ValueError("凭据应答格式错误")
        del self._pending[frame.request]
        if not waiter.done():
            # 取消可能与写线程确认交错，在等待方生成异常，避免无人读取异常。
            waiter.set_result(VaultError() if failure else value)

    async def _call(self, op: str, slot: str, **args: str) -> object:
        if slot not in SLOTS or len(self._pending) >= 64:
            raise VaultError()
        request = next(self._next)
        if request > 0xFFFFFFFF:
            raise VaultError()
        frame = Frame(self._generation, request, op, "vault", 0, {"slot": slot, **args})
        waiter = asyncio.get_running_loop().create_future()
        self._pending[request] = (op, waiter)
        try:
            await self._send(frame)
            value = await waiter
        except asyncio.CancelledError:
            # 帧可能已经出队。保留请求号，仅允许它再收到一次迟到的应答。
            waiter.cancel()
            raise
        except (asyncio.QueueFull, OSError, ValueError):
            self._pending.pop(request, None)
            raise VaultError() from None
        if isinstance(value, VaultError):
            raise value
        return value

    async def configured(self, slot: str) -> bool:
        return await self._call("configured", slot) is True

    async def read_deepseek(self) -> str | None:
        value = await self._call("read", "deepseek")
        if value is None:
            return None
        if not isinstance(value, str) or not _graphic(value):
            raise VaultError()
        return value

    async def read_soe(self) -> tuple[str, str] | None:
        value = await self._call("read", "soe")
        if value is None:
            return None
        if not isinstance(value, str):
            raise VaultError()
        try:
            pair = json.loads(value)
        except (ValueError, RecursionError):
            raise VaultError() from None
        if not isinstance(pair, list) or len(pair) != 2 or not _pair(*pair):
            raise VaultError()
        return pair[0], pair[1]

    async def save_deepseek(self, key: str, verify: Verify) -> None:
        key = key.strip()
        if not _graphic(key) or len(key) > 1280:
            raise VaultError()
        async with self._locks["deepseek"]:
            await verify(key)
            await self._call("write", "deepseek", value=key)

    async def save_soe(self, secret_id: str, key: str) -> None:
        secret_id, key = secret_id.strip(), key.strip()
        if not _pair(secret_id, key):
            raise VaultError()
        pair = json.dumps([secret_id, key], separators=(",", ":"))
        if len(pair) > 1280:  # Windows 单条凭据最多 2560 字节 UTF-16。
            raise VaultError()
        async with self._locks["soe"]:
            await self._call("write", "soe", value=pair)

    async def clear(self, slot: str) -> None:
        if slot not in SLOTS:
            raise VaultError()
        async with self._locks[slot]:
            await self._call("clear", slot)
