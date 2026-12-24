"""模拟内部凭据帧，与 Rust 的隔离 Windows keyring 测试互补。"""

import asyncio
from dataclasses import replace

import pytest

from speaking_practice.protocol import Frame
from speaking_practice.providers import http
from speaking_practice.providers.http import CloudError
from speaking_practice.providers.vault import VAULT_START, Vault, VaultError


class FakeHost:
    def __init__(self) -> None:
        self.vault = Vault("run", self.send)
        self.data: dict[str, str] = {}
        self.calls: list[Frame] = []
        self.fail = False

    async def send(self, frame: Frame) -> None:
        assert frame.request == VAULT_START + len(self.calls)
        self.calls.append(frame)
        slot = frame.data["slot"]
        assert isinstance(slot, str)
        value: object = None
        if self.fail:
            data: dict[str, object] = {"error": "vault"}
        else:
            match frame.operation:
                case "read":
                    value = self.data.get(slot)
                case "configured":
                    value = bool(self.data.get(slot))
                case "clear":
                    self.data.pop(slot, None)
                case "write":
                    raw = frame.data["value"]
                    assert isinstance(raw, str)
                    self.data[slot] = raw
                case _:
                    pytest.fail("凭据操作不受支持")
            data = {"value": value}
        self.vault.accept(replace(frame, kind="vault_result", data=data))


@pytest.mark.parametrize(
    "invalid", [b"NaN", b"1e400", b"-Infinity", b'"\\udfff"', b'NaN,"extra":1']
)
def test_bad_verification_response_preserves_saved_key(
    monkeypatch: pytest.MonkeyPatch, invalid: bytes
) -> None:
    host = FakeHost()
    host.data["deepseek"] = "previous"

    async def response(*_args: object) -> bytes:
        return b'{"data":[{"id":"deepseek-flash","extra":' + invalid + b"}]}"

    monkeypatch.setattr(http, "request", response)
    with pytest.raises(CloudError):
        asyncio.run(host.vault.save_deepseek("new", http.verify_deepseek))
    assert host.data == {"deepseek": "previous"} and not host.calls


def test_legacy_pair_missing_clear_and_safe_replacement() -> None:
    async def exercise() -> None:
        host = FakeHost()
        vault = host.vault
        assert await vault.read_deepseek() is None
        assert await vault.read_soe() is None
        host.data["soe"] = '["mockId","old"]'
        assert await vault.read_soe() == ("mockId", "old")
        await vault.save_soe(" newId ", " changed ")
        assert host.data["soe"] == '["newId","changed"]'
        host.data["deepseek"] = "previous"

        async def deny(_: str) -> None:
            raise CloudError("验证失败")

        with pytest.raises(CloudError):
            await vault.save_deepseek("invalid", deny)
        assert await vault.read_deepseek() == "previous"
        host.fail = True
        with pytest.raises(VaultError):
            await vault.save_soe("third", "key")
        with pytest.raises(VaultError):
            await vault.configured("deepseek")
        host.fail = False
        assert await vault.read_soe() == ("newId", "changed")
        for _ in range(2):
            await vault.clear("soe")
        assert not await vault.configured("soe")
        assert await vault.configured("deepseek")

    asyncio.run(exercise())


def test_reject_malformed_legacy_values_and_unknown_accounts() -> None:
    async def exercise() -> None:
        host = FakeHost()
        for value in ["", "raw", "[1,2]", '["user","a b"]', '["secret","abc",2]']:
            host.data["soe"] = value
            with pytest.raises(VaultError) as exc:
                await host.vault.read_soe()
            assert "secret" not in repr(exc.value)
        previous = len(host.calls)
        with pytest.raises(VaultError):
            await host.vault.configured("other")
        with pytest.raises(VaultError):
            await host.vault.clear("other")
        for secret_id, key in [("x!", "y"), ("x", "z" * 1280), ("x", "a\tb")]:
            with pytest.raises(VaultError):
                await host.vault.save_soe(secret_id, key)
        assert len(host.calls) == previous

    asyncio.run(exercise())


def test_serialize_save_per_slot_without_stalling_other_work() -> None:
    async def exercise() -> None:
        host = FakeHost()
        vault = host.vault
        started, release = asyncio.Event(), asyncio.Event()
        seen = []

        async def verify(key: str) -> None:
            seen.append(key)
            started.set()
            await release.wait()

        first = asyncio.create_task(vault.save_deepseek("first", verify))
        await started.wait()
        second = asyncio.create_task(vault.save_deepseek("second", verify))
        await asyncio.sleep(0)
        await vault.save_soe("testId", "fake")
        assert seen == ["first"]
        assert await vault.read_deepseek() is None
        release.set()
        await asyncio.gather(first, second)
        assert seen == ["first", "second"]
        assert await vault.read_deepseek() == "second"

    asyncio.run(exercise())


def test_correlated_replies_and_cancellation() -> None:
    async def exercise() -> None:
        sent: asyncio.Queue[Frame] = asyncio.Queue()
        vault = Vault("run", sent.put)
        read = asyncio.create_task(vault.read_deepseek())
        config = asyncio.create_task(vault.configured("soe"))
        first = replace(await sent.get(), kind="vault_result", data={"value": "fake"})
        second = replace(await sent.get(), kind="vault_result", data={"value": True})
        for bad in [
            replace(first, operation="write"),
            replace(first, generation="stale"),
            replace(first, seq=1),
            replace(first, data={"value": True}),
            replace(second, data={"value": "private"}),
            replace(second, data={"value": True, "other": 1}),
            replace(second, data={"error": "private"}),
        ]:
            with pytest.raises(ValueError):
                vault.accept(bad)
        vault.accept(second)
        assert await config
        read.cancel()
        with pytest.raises(asyncio.CancelledError):
            await read
        vault.accept(first)
        with pytest.raises(ValueError):
            vault.accept(first)

    asyncio.run(exercise())
