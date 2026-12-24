"""由 Rust baseline 测试传入本次生成的临时旧库，检查后交还旧后端。"""

import sys
from contextlib import closing
from pathlib import Path
from tempfile import gettempdir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaking_practice.storage.preflight import inspect, open_database
from speaking_practice.storage.store import Store


def check_upgrade(root: Path) -> None:
    assert root.resolve().parent == Path(gettempdir()).resolve()
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert len(before) == 4
    result = inspect(root)
    assert not result.fresh and not result.missing
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with closing(open_database(root, sandbox=True)) as db:
        assert db.execute("SELECT count(*) FROM messages").fetchone() == (5,)
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


def round_trip(root: Path, mode: str) -> None:
    assert root.resolve().parent == Path(gettempdir()).resolve()
    if mode == "inspect":
        check_upgrade(root)
        return
    with closing(Store(root, sandbox=True)) as db:
        rows = db.snapshot()["messages"]
        if mode == "write":
            (old,) = [m for m in rows if m["voice"] and not m["detected"]]
            wav = db.audio(old["id"])
            db.remove(old["id"])
            db.configure({"level": "C1"})
            db.add("From Python", wav)
        else:
            assert mode == "reopen" and len(rows) == 6
            assert [row["text"] for row in rows[-2:]] == ["From Python", "From Rust"]
            assert not any(m["voice"] and not m["detected"] for m in rows)
            assert db.settings()["consent"] is None
            assert len(list(db.folder.iterdir())) == 3


if __name__ == "__main__":
    round_trip(Path(sys.argv[1]), sys.argv[2])
