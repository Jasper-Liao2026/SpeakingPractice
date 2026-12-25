"""仅用 pytest 临时目录验证隔离库。"""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from speaking_practice.storage import preflight
from speaking_practice.storage.preflight import (
    DATABASE,
    DEFAULTS,
    SCHEMA,
    Incompatible,
    decode,
    inspect,
    open_database,
)


def inventory(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }


def test_new_install_and_sole_writer(tmp_path: Path) -> None:
    root = tmp_path / "隔离 # %"
    root.mkdir()
    assert inspect(root).fresh and not list(root.iterdir())
    with closing(open_database(root)) as db:
        assert db.execute("PRAGMA secure_delete").fetchone() == (1,)
        assert decode(db.execute("SELECT data FROM settings").fetchone()[0]) == DEFAULTS
        with pytest.raises((sqlite3.DatabaseError, Incompatible)):
            open_database(root)
    assert not inspect(root).fresh


@pytest.mark.skipif(os.name != "nt", reason="仅 Windows 本地扩展路径")
def test_extended_drive_path_uses_same_database(tmp_path: Path) -> None:
    root = tmp_path / "中文 目录 # %"
    root.mkdir()
    extended = Path("\\\\?\\" + str(root))
    with closing(open_database(extended)) as db, db:
        db.execute("UPDATE settings SET data=json_set(data,'$.topic',3)")
    for folder in (root, extended):
        with closing(open_database(folder)) as db:
            assert db.execute(
                "SELECT json_extract(data,'$.topic') FROM settings"
            ).fetchone() == (3,)


def test_committed_data_survives_killed_exclusive_owner(tmp_path: Path) -> None:
    code = """
import os, sys
from pathlib import Path
from speaking_practice.storage.store import Store
store = Store(Path(sys.argv[1]))
old = store.add("deleted private sample")
store.add("keep")
store.remove(old["id"])
os._exit(17)
"""
    proc = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        timeout=15,
    )
    assert proc.returncode == 17
    before = inventory(tmp_path)
    assert before.get(DATABASE + "-journal", b"") == b""
    assert all(b"deleted private sample" not in data for data in before.values())
    assert not inspect(tmp_path).fresh
    assert inventory(tmp_path) == before
    with closing(open_database(tmp_path)) as db:
        assert db.execute(
            "SELECT json_extract(data,'$.text') FROM messages"
        ).fetchall() == [("keep",)]


@pytest.mark.parametrize("content", [b"", bytes(28) + b"old pages"])
def test_inactive_journal_preflight_does_not_copy_or_change_files(
    tmp_path: Path, content: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_database(tmp_path).close()
    (tmp_path / (DATABASE + "-journal")).write_bytes(content)
    before = inventory(tmp_path)
    monkeypatch.setattr(
        preflight, "TemporaryDirectory", lambda: pytest.fail("不应复制用户库")
    )
    assert not inspect(tmp_path).fresh
    assert inventory(tmp_path) == before
    open_database(tmp_path).close()


@pytest.mark.parametrize(
    "suffix,content",
    [
        ("-journal", bytes(27)),
        ("-journal", b"bad" + bytes(512)),
        ("-wal", b""),
        ("-shm", b""),
    ],
)
def test_unknown_sidecars_stop_before_recovery(
    tmp_path: Path, suffix: str, content: bytes
) -> None:
    open_database(tmp_path).close()
    (tmp_path / (DATABASE + "-journal")).touch()
    (tmp_path / (DATABASE + suffix)).write_bytes(content)
    before = inventory(tmp_path)
    with pytest.raises(Incompatible):
        open_database(tmp_path)
    assert inventory(tmp_path) == before


def test_failed_first_install_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failed(*_args: object) -> None:
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(preflight, "_connect", failed)
        with pytest.raises(sqlite3.OperationalError):
            open_database(tmp_path)
    assert not list(tmp_path.iterdir())
    open_database(tmp_path).close()
    assert not inspect(tmp_path).fresh


def test_preexisting_empty_database_is_protected(tmp_path: Path) -> None:
    path = tmp_path / DATABASE
    path.touch()
    with pytest.raises(Incompatible):
        open_database(tmp_path)
    assert inventory(tmp_path) == {DATABASE: b""}


def test_type_name_is_not_a_unique_constraint(tmp_path: Path) -> None:
    with closing(open_database(tmp_path)) as db, db:
        db.execute("DROP TABLE messages")
        db.execute(SCHEMA[1].replace("TEXT UNIQUE", "TEXTUNIQUE"))
        db.execute(SCHEMA[2])
        assert len(db.execute("PRAGMA index_list(messages)").fetchall()) == 1
    with pytest.raises(Incompatible):
        inspect(tmp_path)


@pytest.mark.parametrize(
    "sql",
    [
        "PRAGMA user_version = 9",
        "DROP INDEX by_topic",
        "CREATE TRIGGER unexpected AFTER DELETE ON messages BEGIN DELETE FROM settings; END",
        "DELETE FROM settings",
        "UPDATE settings SET data='{'",
        """UPDATE settings SET data=replace(data, '"topic":1', '"topic":1,"topic":1')""",
        """UPDATE settings SET data=json_set(data,'$.english',0)""",
        """UPDATE settings SET data=json_set(data,'$.level','B2')""",
        """UPDATE settings SET data=json_set(data,'$.consent','non-uuid')""",
        "INSERT INTO sqlite_sequence VALUES('messages',-1)",
        "INSERT INTO messages VALUES(1,'bad',1,'{}')",
    ],
)
def test_reject_unknown_without_writes(tmp_path: Path, sql: str) -> None:
    with closing(open_database(tmp_path)) as db, db:
        db.execute(sql)
    (tmp_path / "audio" / f"{uuid4()}.tmp").write_bytes(b"keep")
    before = inventory(tmp_path)
    with pytest.raises(Incompatible):
        open_database(tmp_path, sandbox=True)
    assert inventory(tmp_path) == before


def test_do_not_reinitialize_or_follow_links(tmp_path: Path) -> None:
    folder = tmp_path / "audio"
    folder.mkdir()
    clip = folder / f"{uuid4()}.wav"
    clip.write_bytes(b"keep")
    with pytest.raises(Incompatible):
        open_database(tmp_path)
    path = tmp_path / DATABASE
    assert not path.exists()
    path.write_bytes(b"corrupt")
    with pytest.raises(Incompatible):
        open_database(tmp_path)
    assert path.read_bytes() == b"corrupt" and clip.read_bytes() == b"keep"
    path.unlink()
    os.link(clip, path)
    with pytest.raises(Incompatible):
        open_database(tmp_path)


@pytest.mark.parametrize("version", [0, 7])
def test_closed_wal_does_not_create_sidecars(tmp_path: Path, version: int) -> None:
    open_database(tmp_path).close()
    with closing(sqlite3.connect(tmp_path / DATABASE)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(f"PRAGMA user_version={version}")
    before = inventory(tmp_path)
    assert set(before) == {DATABASE}
    if version:
        with pytest.raises(Incompatible):
            inspect(tmp_path, sandbox=True)
    else:
        assert not inspect(tmp_path, sandbox=True).fresh
    assert inventory(tmp_path) == before


@pytest.mark.parametrize("wal", [True, False])
def test_crash_recovery_by_sqlite_only(tmp_path: Path, wal: bool) -> None:
    with closing(open_database(tmp_path)) as db:
        assert db.execute("SELECT COUNT(*) FROM messages").fetchone() == (0,)
    code = """
import sqlite3, os, sys
db = sqlite3.connect(sys.argv[1])
if sys.argv[2] == 'True':
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA wal_autocheckpoint=0')
    db.execute("UPDATE settings SET data=json_set(data,'$.topic',2)")
    db.commit()
db.execute('PRAGMA cache_size=2')
db.execute("UPDATE settings SET data=zeroblob(1000000)")
os._exit(17)
"""
    path = tmp_path / DATABASE
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code, str(path), str(wal)], check=False, timeout=15
    )
    assert proc.returncode == 17
    log = tmp_path / (DATABASE + ("-wal" if wal else "-journal"))
    assert log.stat().st_size > 512
    if not wal:
        assert log.read_bytes()[:8] != bytes(8)
    before = inventory(tmp_path)
    with pytest.raises(Incompatible):
        open_database(tmp_path)
    assert inventory(tmp_path) == before
    assert not inspect(tmp_path, sandbox=True).fresh
    assert before == inventory(tmp_path)
    with closing(open_database(tmp_path, sandbox=True)) as db:
        assert decode(db.execute("SELECT data FROM settings").fetchone()[0])[
            "topic"
        ] == (2 if wal else 1)
    assert not inspect(tmp_path, sandbox=True).fresh
