"""T009 设置使用真实存储队列和凭据帧，服务和宿主只使用测试值。"""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from speaking_practice.errors import Rejected
from speaking_practice.protocol import Frame
from speaking_practice.providers.http import CloudError
from speaking_practice.providers.vault import Vault, VaultError
from speaking_practice.settings import Settings
from speaking_practice.storage.preflight import DATABASE, Record
from speaking_practice.storage.store import GREETING, Storage, Store


class Harness:
    def __init__(self, root: Path, credentials: dict[str, str]):
        self.db = Storage(root, sandbox=True)
        self.credentials = credentials
        self.vault = Vault("local", self.send)
        self.settings = Settings(
            self.db, self.vault, self.verify, self.revoke, self.topic
        )
        self.verified: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.reject_write = False
        self.revocations = 0

    async def send(self, frame: Frame) -> None:
        slot = frame.data["slot"]
        assert isinstance(slot, str)
        op = frame.operation
        if slot == "soe" and op in ("write", "clear"):
            # 主动在写凭据前读取持久状态，验证即使失败也已撤权。
            assert (await self.db.run(Store.settings))["consent"] is None
            assert self.revocations
        value: object = None
        if self.reject_write and op in ("write", "clear"):
            self.vault.accept(
                replace(frame, kind="vault_result", data={"error": "vault"})
            )
            return
        if op == "configured":
            value = bool(self.credentials.get(slot))
        elif op == "read":
            value = self.credentials.get(slot)
        elif op == "clear":
            self.credentials.pop(slot, None)
        else:
            assert op == "write"
            raw = frame.data["value"]
            assert isinstance(raw, str)
            self.credentials[slot] = raw
        self.vault.accept(replace(frame, kind="vault_result", data={"value": value}))

    async def verify(self, key: str) -> None:
        self.verified.append(key)
        if key == "invalid-secret":
            raise CloudError("invalid-secret")
        if key == "delayed-secret":
            self.started.set()
            await self.release.wait()

    async def revoke(self) -> None:
        await self.db.run(Store.configure, {"consent": None})
        self.revocations += 1

    async def topic(self) -> None:
        settings = await self.db.run(Store.settings)
        await self.db.run(Store.configure, {"topic": settings["topic"] + 1})

    async def apply(
        self, action: str, value: str = "", secret_id: str = ""
    ) -> Record | None:
        return await self.settings.configure(
            {"action": action, "value": value, "secretId": secret_id}
        )


def test_reopen_saved_slots_no_secret_and_single_greeting(tmp_path: Path) -> None:
    credentials = {"deepseek": "legacy-key", "soe": '["legacyId","legacy-secret"]'}

    async def exercise() -> None:
        for attempt in range(2):
            h = Harness(tmp_path, credentials)
            try:
                results = await asyncio.gather(
                    *(h.apply("test", "ignored") for _ in range(4))
                )
                assert h.verified == ["legacy-key"] * 4
                assert sum(result is not None for result in results) == 1 - attempt
                state = await h.settings.snapshot()
                assert state["deepseek"] is True and state["soe"] is True
                (greeting,) = state["messages"]
                assert greeting["text"] == GREETING and state["settings"]["greeted"]
                if attempt:
                    await h.apply("clearKey")
                    assert not (await h.settings.snapshot())["deepseek"]
                    with pytest.raises(Rejected) as exc:
                        await h.apply("test")
                    assert exc.value.code == "missing_deepseek"
                    assert await h.apply("deepseek", "  new-key ") is None
                    assert credentials["deepseek"] == "new-key"
            finally:
                await h.db.close()
            for secret in ("legacy-key", "legacyId", "legacy-secret", "new-key"):
                assert secret not in json.dumps(state)
                assert secret.encode() not in (tmp_path / DATABASE).read_bytes()

    asyncio.run(exercise())


@pytest.mark.parametrize("slot", ["deepseek", "soe"])
def test_snapshot_does_not_mix_old_slot_with_new_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slot: str
) -> None:
    async def exercise() -> None:
        h = Harness(tmp_path, {})
        configured = h.vault.configured
        ready, release = asyncio.Event(), asyncio.Event()

        async def delayed(name: str) -> bool:
            saved = await configured(name)
            if name == slot and not ready.is_set():
                ready.set()
                await release.wait()
            return saved

        monkeypatch.setattr(h.vault, "configured", delayed)
        try:
            pending = asyncio.create_task(h.settings.snapshot())
            await ready.wait()
            await h.apply(slot, "mock-new", "mockId" if slot == "soe" else "")
            if slot == "soe":
                await h.apply("enable")
            release.set()
            state = await pending
            assert state[slot] is True
            assert state["settings"]["consent" if slot == "soe" else "greeted"]
        finally:
            await h.db.close()

    asyncio.run(asyncio.wait_for(exercise(), 4))


def test_slow_verification_preserves_independent_updates(tmp_path: Path) -> None:
    async def exercise() -> None:
        h = Harness(tmp_path, {"deepseek": "previous"})
        try:
            old = await h.db.run(Store.add, "old")
            save = asyncio.create_task(h.apply("deepseek", "delayed-secret"))
            await h.started.wait()
            replacement = asyncio.create_task(h.apply("deepseek", "second"))
            await h.apply("level", "C1")
            await h.apply("english", "true")
            await h.apply("topic")
            await h.apply("soe", "test-key", "testId")
            await h.apply("enable")
            await h.db.run(Store.stage, old["id"], "analyze", {"partial": True})
            state = await h.settings.snapshot()
            assert state["settings"]["consent"] and state["deepseek"]
            assert (
                h.verified == ["delayed-secret"]
                and h.credentials["deepseek"] == "previous"
            )
            h.release.set()
            first, second = await asyncio.gather(save, replacement)
            assert first and first["topic"] == 2 and second is None
            assert h.verified == ["delayed-secret", "second"]
            assert h.credentials["deepseek"] == "second"
            result = await h.settings.snapshot()
            assert result["settings"] == {
                "topic": 2,
                "level": "C1",
                "english": True,
                "greeted": True,
                "consent": state["settings"]["consent"],
            }
            assert result["messages"] == [{**old, "report": {"partial": True}}, first]
        finally:
            h.release.set()
            await h.db.close()

    asyncio.run(asyncio.wait_for(exercise(), 4))


def test_deepseek_verification_failure_and_cancellation_keep_old_value(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        h = Harness(tmp_path, {"deepseek": "previous"})
        try:
            with pytest.raises(Rejected) as error:
                await h.apply("deepseek", "invalid-secret")
            assert error.value.code == "verification" and "secret" not in repr(
                error.value
            )
            h.reject_write = True
            with pytest.raises(VaultError):
                await h.apply("deepseek", "replacement")
            h.reject_write = False
            task = asyncio.create_task(h.apply("deepseek", "delayed-secret"))
            await h.started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert h.credentials == {"deepseek": "previous"}
            assert not (await h.settings.snapshot())["messages"]
            assert await h.apply("test")
        finally:
            await h.db.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("action", ["disable", "soe", "clearSoe"])
def test_revoke_then_explicit_reenable(tmp_path: Path, action: str) -> None:
    async def exercise() -> None:
        h = Harness(tmp_path, {})
        try:
            with pytest.raises(Rejected) as error:
                await h.apply("enable")
            assert error.value.code == "missing_soe"
            await h.apply("soe", " secret ", " clientId ")
            assert h.credentials == {"soe": '["clientId","secret"]'}
            assert (await h.settings.snapshot())["settings"]["consent"] is None
            await h.apply("enable")
            old = (await h.db.run(Store.settings))["consent"]
            await h.apply("enable")
            assert (await h.db.run(Store.settings))["consent"] == old
            await h.apply(action, "next-key", "nextId")
            assert (
                h.revocations == 2
                and (await h.db.run(Store.settings))["consent"] is None
            )
            if action == "clearSoe":
                assert not (await h.settings.snapshot())["soe"]
                await h.apply("soe", "third-key", "thirdId")
            elif action == "soe":
                assert await h.vault.read_soe() == ("nextId", "next-key")
            await asyncio.gather(h.apply("enable"), h.apply("enable"))
            new = (await h.db.run(Store.settings))["consent"]
            assert UUID(old) != UUID(new)
            h.reject_write = True
            before = h.credentials.copy()
            with pytest.raises(VaultError):
                await h.apply("soe", "replacement", "replacementId")
            assert (
                h.credentials == before
                and (await h.db.run(Store.settings))["consent"] is None
            )
        finally:
            await h.db.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("action", "value", "code"),
    [
        ("unknown", "", "settings"),
        ("level", "A2", "settings"),
        ("deepseek", "a b", "invalid_key"),
        ("soe", "key", "invalid_secret_id"),
    ],
)
def test_invalid_input_does_not_configure(
    tmp_path: Path, action: str, value: str, code: str
) -> None:
    async def exercise() -> None:
        h = Harness(tmp_path, {})
        try:
            with pytest.raises(Rejected) as error:
                await h.apply(action, value, "id!")
            assert error.value.code == code and not h.credentials and not h.verified
            with pytest.raises(Rejected) as error:
                await h.settings.configure({"action": "clearKey", "value": None})
            assert error.value.code == "invalid"
        finally:
            await h.db.close()

    asyncio.run(exercise())
