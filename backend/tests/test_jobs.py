"""阶段准入、延迟返回和删除/撤权与写回的顺序。"""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest

from speaking_practice.errors import Rejected
from speaking_practice.jobs import Job, Jobs, eligible
from speaking_practice.storage.store import Storage, Store, message

WAV = (
    Path(__file__).resolve().parents[2] / "specs/002-python-backend/baseline/16000.wav"
).read_bytes()


def test_eligibility_matches_legacy_zero_and_partial_results() -> None:
    user = message(1, "")
    user.update(voice=True, audio=True)
    assert eligible(user, "detect", None) and not eligible(user, "chat", None)
    user.update(detected=True, consent="active")
    assert eligible(user, "transcribe", None) and not eligible(user, "detect", None)
    user.update(text="Hi")
    assert eligible(user, "chat", None) and eligible(user, "analyze", None)
    assert not eligible(user, "soe", "old")
    user.update(scores={"accuracy": 0}, report={"partial": True})
    assert eligible(user, "soe", "active") and eligible(user, "analyze", None)
    user.update(scores={"accuracy": 0, "fluency": 0}, report={}, replied=True)
    assert not any(
        eligible(user, s, "active")
        for s in (
            "analyze",
            "soe",
            "chat",
            "translate",
            "synthesize",
            "transcribe",
            "bad",
        )
    )
    reply = message(1, "Hello", "assistant")
    assert eligible(reply, "translate", None) and eligible(reply, "synthesize", None)
    reply.update(translation="你好", audio=True)
    assert not any(
        eligible(reply, s, None) for s in ("translate", "synthesize", "chat")
    )


@pytest.mark.parametrize("stop", ["revoke", "single", "clear"])
def test_late_results_do_not_resurrect_messages_or_consent(
    tmp_path: Path, stop: str
) -> None:
    async def exercise() -> None:
        db = Storage(tmp_path)
        jobs = Jobs(db)
        token = str(uuid4())
        started = asyncio.Event()

        async def late(job: Job) -> object:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # 模拟不响应取消并迟到的第三方调用。
                return {"accuracy": 90}
            raise AssertionError

        async def independent(job: Job) -> object:
            return {"partial": True}

        try:
            await db.run(Store.configure, {"consent": token})
            row = await db.run(Store.add, "hello", WAV, token)
            other = await db.run(Store.add, "hello", WAV, token)
            key = row["id"]
            task = asyncio.create_task(jobs.run(key, "soe", late))
            await started.wait()
            with pytest.raises(Rejected):
                await jobs.run(key, "soe", late)
            await jobs.run(key, "analyze", independent)
            await jobs.run(other["id"], "analyze", independent)
            if stop == "revoke":
                await jobs.revoke()
                await db.run(Store.configure, {"consent": str(uuid4())})
                with pytest.raises(Rejected):
                    await jobs.run(key, "soe", late)
            else:
                await jobs.remove(key if stop == "single" else None)
            with pytest.raises(Rejected):
                await task
            rows = (await db.run(Store.snapshot))["messages"]
            assert len(rows) == {"clear": 0, "single": 1, "revoke": 2}[stop]
            assert all(m["scores"] is None and m["report"]["partial"] for m in rows)
            assert not jobs.active
        finally:
            await db.close()

    asyncio.run(asyncio.wait_for(exercise(), 5))


@pytest.mark.parametrize("stop", ["revoke", "single", "clear"])
def test_cancel_after_commit_cannot_leave_soe_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: str
) -> None:
    async def exercise() -> None:
        db = Storage(tmp_path)
        jobs = Jobs(db)
        queued = asyncio.Event()
        committed = asyncio.Event()
        release = asyncio.Event()
        sent = []
        run = db.run

        async def delayed_result(action, *args):
            value = await run(action, *args)
            if action in (Store.configure, Store.remove):
                committed.set()
                await asyncio.Event().wait()
            return value

        async def upload(job: Job) -> object:
            await jobs.authorized(job)
            queued.set()
            await release.wait()
            sent.append(job.version)
            return {"accuracy": 85}

        try:
            token = str(uuid4())
            await run(Store.configure, {"consent": token})
            key = (await run(Store.add, "Hi", WAV, token))["id"]
            task = asyncio.create_task(jobs.run(key, "soe", upload))
            await queued.wait()
            monkeypatch.setattr(db, "run", delayed_result)
            change = asyncio.create_task(
                jobs.revoke()
                if stop == "revoke"
                else jobs.remove(key if stop == "single" else None)
            )
            await committed.wait()
            change.cancel()
            with pytest.raises(asyncio.CancelledError):
                await change
            release.set()
            with pytest.raises(Rejected):
                await task
            assert not sent and not jobs.active
        finally:
            await db.close()

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_host_cancelled_work_cannot_commit_a_late_success(tmp_path: Path) -> None:
    async def exercise() -> None:
        db = Storage(tmp_path)
        jobs = Jobs(db)
        started = asyncio.Event()

        async def late(job: Job) -> str:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return "late"
            raise AssertionError

        async def retry(job: Job) -> str:
            return "manual"

        try:
            row = await db.run(Store.add, "hi")
            key = row["id"]
            task = asyncio.create_task(jobs.run(key, "chat", late))
            await started.wait()
            version = jobs.active[key, "chat"].version
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert (await db.run(Store.snapshot))["messages"] == [row]
            reply = await jobs.run(key, "chat", retry)
            assert reply["text"] == "manual" and reply["id"] != version
        finally:
            await db.close()

    asyncio.run(exercise())
