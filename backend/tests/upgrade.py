"""由 Rust baseline 测试传入本次生成的临时旧库，检查后交还旧后端。"""

import sys
from contextlib import closing
from pathlib import Path
from tempfile import gettempdir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaking_practice.storage.preflight import inspect, open_database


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


if __name__ == "__main__":
    check_upgrade(Path(sys.argv[1]))
