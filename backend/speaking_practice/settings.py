"""设置只提交变化字段。凭据操作按服务串行，验证期间不持有存储队列。"""

import asyncio
from collections.abc import Awaitable, Callable
from uuid import uuid4

from .errors import Rejected
from .providers.http import CloudError
from .providers.vault import Vault, Verify
from .storage.preflight import Record
from .storage.store import Storage, Store

type Hook = Callable[[], Awaitable[None]]


def _key(value: str) -> str:
    key = value.strip()
    if not 0 < len(key) <= 1280 or not all("!" <= ch <= "~" for ch in key):
        raise Rejected("invalid_key")
    return key


class Settings:
    def __init__(
        self, storage: Storage, vault: Vault, verify: Verify, revoke: Hook, topic: Hook
    ):
        self.storage = storage
        self.vault = vault
        self.verify = verify
        self.revoke = revoke
        self.topic = topic
        self._deepseek = asyncio.Lock()
        self._soe = asyncio.Lock()
        self._revision = 0

    async def snapshot(self) -> Record:
        # 验证密钥可能较慢，读取不等服务锁。跨过配置提交时仅重读快照。
        while True:
            revision = self._revision
            deepseek = await self.vault.configured("deepseek")
            soe = await self.vault.configured("soe")
            state = await self.storage.run(Store.snapshot)
            if revision == self._revision:
                return {**state, "deepseek": deepseek, "soe": soe}

    async def configure(self, args: Record) -> Record | None:
        action, value, secret_id = (
            args.get("action"),
            args.get("value"),
            args.get("secretId"),
        )
        if (
            not isinstance(action, str)
            or not isinstance(value, str)
            or not isinstance(secret_id, str)
        ):
            raise Rejected("invalid")
        match action:
            case "test" | "deepseek" | "clearKey":
                async with self._deepseek:
                    try:
                        return await self._configure_deepseek(action, value)
                    finally:
                        self._revision += 1
            case "soe" | "clearSoe" | "disable" | "enable":
                async with self._soe:
                    try:
                        await self._configure_soe(action, value, secret_id)
                    finally:
                        self._revision += 1
            case "topic":
                await self.topic()
            case "level" if value in ("A1", "B1", "C1"):
                await self.storage.run(Store.configure, {"level": value})
            case "english":
                await self.storage.run(Store.configure, {"english": value == "true"})
            case _:
                raise Rejected("settings")
        return None

    async def _configure_deepseek(self, action: str, value: str) -> Record | None:
        if action == "clearKey":
            await self.vault.clear("deepseek")
            return None
        try:
            if action == "test":
                saved = await self.vault.read_deepseek()
                if saved is None:
                    raise Rejected("missing_deepseek")
                await self.verify(saved)
            else:
                await self.vault.save_deepseek(_key(value), self.verify)
        except CloudError:
            raise Rejected("verification") from None
        # 验证期间可能已经换题。同一事务读取当前设置并首次插入问候。
        return await self.storage.run(Store.configure, {}, True)

    async def _configure_soe(self, action: str, value: str, secret_id: str) -> None:
        if action == "enable":
            if await self.vault.read_soe() is None:
                raise Rejected("missing_soe")
            current = await self.storage.run(Store.settings)
            if current["consent"] is None:
                await self.storage.run(Store.configure, {"consent": str(uuid4())})
            return
        # 必须先持久撤销并取消在途任务。即使换钥失败，旧账号也不能继续上传。
        await self.revoke()
        if action == "clearSoe":
            await self.vault.clear("soe")
        elif action == "soe":
            key = _key(value)
            secret_id = secret_id.strip()
            if not secret_id.isascii() or not secret_id.isalnum():
                raise Rejected("invalid_secret_id")
            await self.vault.save_soe(secret_id, key)
