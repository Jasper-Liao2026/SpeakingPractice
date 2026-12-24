"""T006 事务、清理和断线。故障注入只作用于本测试创建的库。"""

import asyncio
import errno
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from speaking_practice.errors import Rejected
from speaking_practice.storage.preflight import DATABASE, Incompatible, inspect
from speaking_practice.storage.store import Storage, Store

BASE = Path(__file__).resolve().parents[2] / "specs/002-python-backend/baseline"
VOICE = (BASE / "16000.wav").read_bytes()
TONE = (BASE / "24000.wav").read_bytes()


def test_atomic_greeting_reply_clear_and_no_resurrection(tmp_path: Path) -> None:
    with closing(Store(tmp_path)) as store:
        store.db.execute("""CREATE TEMP TRIGGER fail BEFORE UPDATE ON settings
                          BEGIN SELECT RAISE(ABORT,'fail'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            store.configure({}, True)
        assert not store.settings()["greeted"] and not store.snapshot()["messages"]
        store.db.execute("DROP TRIGGER fail")
        first = store.configure({"english": True, "extra": {"v": 1}}, True)
        assert first and not store.configure({}, True)
        row = store.add("hi")
        with pytest.raises(sqlite3.IntegrityError):
            store.reply(row["id"], first["id"], "failed")
        assert not store.require(row["id"])["replied"]
        key = str(uuid4())
        store.reply(row["id"], key, "reply")
        store.stage(key, "synthesize", TONE)
        store.remove(row["id"])
        assert store.require(key)["parent"] == row["id"]
        assert store.audio(key) == TONE
        with pytest.raises(Rejected):
            store.stage(row["id"], "analyze", {})
    with closing(Store(tmp_path)) as store:
        assert not store.configure({}, True)
        store.remove(None)
        assert not store.snapshot()["messages"] and not list(store.folder.iterdir())
        assert store.settings()["english"] and store.settings()["extra"] == {"v": 1}


def test_serial_merge_and_revocation(tmp_path: Path) -> None:
    async def exercise() -> None:
        storage = Storage(tmp_path)
        try:
            token = str(uuid4())
            await storage.run(Store.configure, {"consent": token})
            row = await storage.run(Store.add, "hi", VOICE, token)
            key = row["id"]
            await asyncio.gather(
                storage.run(Store.stage, key, "analyze", {"partial": True}),
                storage.run(Store.stage, key, "soe", {"accuracy": 0}),
                storage.run(Store.reply, key, str(uuid4()), "answer"),
            )
            merged = await storage.run(Store.require, key)
            assert merged["replied"] and merged["report"]["partial"]
            assert merged["scores"]["accuracy"] == 0
            await storage.run(Store.configure, {"consent": None})
            with pytest.raises(Rejected):
                await storage.run(Store.stage, key, "soe", {"accuracy": 100})
            assert (await storage.run(Store.add, "hi", VOICE, token))["consent"] is None
        finally:
            await storage.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("stage", ["temp", "rename", "commit"])
def test_interrupted_at_audio_boundary(tmp_path: Path, stage: str) -> None:
    code = """
import os, sys
from pathlib import Path
from speaking_practice.storage.store import Store
root, wav, stage = sys.argv[1:]
db = Store(Path(root), sandbox=True)
def stop(*args):
    os._exit(33)
if stage == 'temp':
    Path.rename = stop
elif stage == 'rename':
    db._insert = stop
db.add("same", Path(wav).read_bytes())
stop()
"""
    with closing(Store(tmp_path)) as db:
        original = db.add("same", VOICE)
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path), str(BASE / "16000.wav"), stage],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        timeout=15,
    )
    assert result.returncode == 33
    folder = tmp_path / "audio"
    assert len(list(folder.iterdir())) == 2
    assert bool(list(folder.glob("*.tmp"))) == (stage == "temp")
    with closing(Store(tmp_path, sandbox=True)) as db:
        messages = db.snapshot()["messages"]
        assert messages[0] == original
        assert (
            len(messages)
            == len(list(folder.iterdir()))
            == (2 if stage == "commit" else 1)
        )
        assert len({m["id"] for m in messages}) == len(messages)
        assert all(db.audio(m["id"]) == VOICE for m in messages)


def test_disk_full_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_fd: int) -> None:
        raise OSError(errno.ENOSPC, "full")

    with closing(Store(tmp_path)) as db:
        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", full)
            with pytest.raises(OSError):
                db.add("hi", VOICE)
        db.db.execute("PRAGMA query_only=ON")
        with pytest.raises(sqlite3.DatabaseError):
            db.add("hi", VOICE)
        assert not db.snapshot()["messages"] and not list(db.folder.iterdir())
        db.db.execute("PRAGMA query_only=OFF")
        assert db.add("hi", VOICE)["audio"]


def test_missing_clip_and_unmanaged_files(tmp_path: Path) -> None:
    with closing(Store(tmp_path)) as db:
        key = db.add("hi", VOICE)["id"]
        (db.folder / f"{key}.wav").unlink()
        other = db.add("hi")
        unmanaged = [
            db.folder / name for name in ("notes.wav", "notes.tmp", f"{uuid4()}.txt")
        ]
        for path in unmanaged:
            path.write_bytes(b"keep")
    assert inspect(tmp_path).missing == (key,)
    with closing(Store(tmp_path)) as db:
        assert len(db.snapshot()["messages"]) == 2 and db.require(other["id"]) == other
        with pytest.raises(Rejected) as error:
            db.audio(key)
        assert error.value.code == "audio"
        db.remove(None)
        assert set(db.folder.iterdir()) == set(unmanaged)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE messages SET topic=2",
        "UPDATE messages SET seq=0",
        "UPDATE messages SET id='bad'",
        "UPDATE messages SET data=json_set(data,'$.parent','../')",
        "UPDATE messages SET data=json_set(data,'$.audio',1)",
        "UPDATE messages SET data=json_set(data,'$.errors.a',false)",
        "UPDATE sqlite_sequence SET seq=0",
    ],
)
def test_no_cleanup_before_validation(tmp_path: Path, sql: str) -> None:
    with closing(Store(tmp_path)) as db:
        db.add("test", VOICE)
        orphan = db.folder / f"{uuid4()}.tmp"
        orphan.write_bytes(b"keep")
        with db.db:
            db.db.execute(sql)
    before = (tmp_path / DATABASE).read_bytes()
    with pytest.raises(Incompatible):
        Store(tmp_path)
    assert (
        orphan.read_bytes() == b"keep" and (tmp_path / DATABASE).read_bytes() == before
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 文件共享模式")
def test_occupied_audio_retried_on_snapshot_and_restart(tmp_path: Path) -> None:
    with closing(Store(tmp_path)) as db:
        key = db.add("hi", VOICE)["id"]
        path = db.folder / f"{key}.wav"
        handle = path.open("rb")
        db.remove(key)
        assert db.snapshot()["pendingCleanup"]
    with closing(Store(tmp_path)) as db:
        try:
            assert db.snapshot()["pendingCleanup"] and path.exists()
        finally:
            handle.close()
        assert not db.snapshot()["pendingCleanup"] and not path.exists()
