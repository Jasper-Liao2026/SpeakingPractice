"""兼容旧 Rust Store。预检本身不初始化数据库，也不清理任何音频。"""

import json
import math
import os
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

Record = dict[str, Any]
DATABASE = "chat.sqlite3"
DEFAULTS = {
    "topic": 1,
    "level": "B1",
    "english": False,
    "greeted": False,
    "consent": None,
}
SCHEMA = (
    "CREATE TABLE settings(id INTEGER PRIMARY KEY, data TEXT NOT NULL)",
    (
        "CREATE TABLE messages(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, "
        "topic INTEGER NOT NULL, data TEXT NOT NULL)"
    ),
    "CREATE INDEX by_topic ON messages(topic,seq)",
)


class Incompatible(Exception):
    """未知结构或损坏的记录。禁止启动写入或清理。"""


def check(condition: bool) -> None:
    if not condition:
        raise Incompatible


def canonical(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _unique(pairs: list[tuple[str, Any]]) -> Record:
    result: Record = {}
    for key, value in pairs:
        check(key not in result)
        result[key] = value
    return result


def encode(row: Record) -> str:
    return json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def decode(raw: str) -> Record:
    check(isinstance(raw, str))
    try:
        row = json.loads(raw, object_pairs_hook=_unique)
        check(isinstance(row, dict))
        # 同时检查嵌套扩展字段中的非有限浮点数和孤立代理字符。
        encode(row).encode("utf-8")
        return row
    except (ValueError, RecursionError) as exc:
        raise Incompatible from exc


def _common(row: Record) -> None:
    topic = row.get("topic")
    check(type(topic) is int and 0 < topic < 2**63)
    check("consent" in row and (row["consent"] is None or canonical(row["consent"])))


def validate_settings(row: Record) -> None:
    _common(row)
    check(row.get("level") in ("A1", "B1", "C1"))
    check(all(type(row.get(k)) is bool for k in ("english", "greeted")))


def validate_message(row: Record) -> None:
    _common(row)
    check(canonical(row.get("id")))
    check("parent" in row and (row["parent"] is None or canonical(row["parent"])))
    check(row.get("role") in ("user", "assistant") and isinstance(row.get("text"), str))
    check(
        all(type(row.get(k)) is bool for k in ("voice", "audio", "detected", "replied"))
    )
    seconds = row.get("seconds")
    check(
        isinstance(seconds, (int, float))
        and not isinstance(seconds, bool)
        and 0 <= seconds <= 1e308
        and math.isfinite(seconds)
    )
    for key, kind in (("translation", str), ("report", dict), ("scores", dict)):
        check(key in row and (row[key] is None or isinstance(row[key], kind)))
    errors = row.get("errors")
    check(isinstance(errors, dict) and all(isinstance(v, str) for v in errors.values()))


def plain(path: Path) -> None:
    check(not path.is_symlink() and not path.is_junction())


def _connect(path: Path, mode: str) -> sqlite3.Connection:
    # pathlib 会把扩展盘符的问号编码为 URI 主机名。只处理普通本地盘符，
    # 去掉前缀后仍须指向同一文件，不能把设备路径或 UNC 改写成本机路径。
    if os.name == "nt" and re.fullmatch(r"\\\\\?\\[A-Za-z]:", path.drive):
        local = Path(str(path)[4:])
        check(local.parent.samefile(path.parent))
        if path.exists():
            check(local.samefile(path))
        path = local
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=0.5)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        check(db.execute("PRAGMA secure_delete=ON").fetchone() == (1,))
        check(db.execute("SELECT json_extract('[7]', '$[0]')").fetchone() == (7,))
        return db
    except BaseException:
        db.close()
        raise


def _sql(sql: str) -> tuple[str, ...]:
    # 忽略排版，保留词界。TEXTUNIQUE 是合法类型名，不能当作 TEXT UNIQUE。
    return tuple(re.findall(r"\w+|[^\s\w]", sql.lower()))


def _verify(db: sqlite3.Connection, folder: Path) -> tuple[str, ...]:
    check(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
    check(db.execute("PRAGMA user_version").fetchone() == (0,))
    expected = {_sql(s) for s in (*SCHEMA, "CREATE TABLE sqlite_sequence(name,seq)")}
    rows = db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL")
    check({_sql(s) for (s,) in rows} == expected)
    settings = db.execute("SELECT id,data FROM settings").fetchall()
    check(len(settings) == 1 and settings[0][0] == 1)
    current = decode(settings[0][1])
    validate_settings(current)
    missing = []
    last = 0
    for seq, key, topic, raw in db.execute(
        "SELECT seq,id,topic,data FROM messages ORDER BY seq"
    ):
        row = decode(raw)
        validate_message(row)
        check(type(topic) is int and row["id"] == key and row["topic"] == topic)
        check(seq > last and topic <= current["topic"])
        last = seq
        if row["audio"]:
            path = folder / f"{key}.wav"
            plain(path)
            if not path.is_file():
                missing.append(key)
    counter = db.execute("SELECT name,seq FROM sqlite_sequence").fetchall()
    if counter:
        name, high = counter[0]
        check(
            len(counter) == 1
            and name == "messages"
            and type(high) is int
            and high >= last
        )
    else:
        check(last == 0)
    return tuple(missing)


@dataclass(frozen=True)
class Inspection:
    fresh: bool
    missing: tuple[str, ...] = ()


def inspect(root: Path, *, sandbox: bool = False) -> Inspection:
    plain(root)
    folder = root / "audio"
    plain(folder)
    check(root.is_dir() and (not folder.exists() or folder.is_dir()))
    path = root / DATABASE
    files = [root / (DATABASE + suffix) for suffix in ("", "-journal", "-wal", "-shm")]
    for item in files:
        plain(item)
        if item.exists():
            check(item.is_file() and item.stat().st_nlink == 1)
    if not path.exists():
        check(not any(item.exists() for item in files[1:]))
        check(not folder.exists() or not any(folder.iterdir()))
        return Inspection(True)
    try:
        # WAL 即使以 ro 打开也可能改写共享内存。只在隔离样本上预演恢复，
        # 不让 SQLite 接触原件的配套日志，拒绝为正式用户自动制作副本。
        sidecars = any(item.exists() for item in files[1:])
        if sidecars and not sandbox:
            # 独占连接在提交后可能保留已清零的回滚日志。只读检查主库，
            # 不改写或删除日志，写入前仍由 SQLite 独占打开并重新验证。
            check(files[1].exists() and not any(item.exists() for item in files[2:]))
            with files[1].open("rb") as journal:
                check(journal.read(28) in (b"", bytes(28)))
            with closing(_connect(path, "ro&immutable=1")) as db:
                return Inspection(False, _verify(db, folder))
        if sidecars:
            with TemporaryDirectory() as temp:
                for item in files[:3]:
                    if item.exists():
                        shutil.copyfile(item, Path(temp) / item.name)
                with closing(_connect(Path(temp) / DATABASE, "rw")) as db:
                    return Inspection(False, _verify(db, folder))
        # 正常关闭的 WAL 库可能只剩主文件。确认没有配套日志后，禁止
        # 只读连接凭主文件头重建 -wal/-shm。独占打开后仍由 SQLite 复检。
        with path.open("rb") as source:
            wal = 2 in source.read(20)[18:20]
        with closing(_connect(path, "ro&immutable=1" if wal else "ro")) as db:
            return Inspection(False, _verify(db, folder))
    except sqlite3.DatabaseError as exc:
        raise Incompatible from exc


def _initialize(root: Path) -> None:
    # 仅在建表、初值、预检、关闭全部成功后公布新库。启动中断也不会
    # 把空文件误认为不可识别的旧库。目标若已被创建则禁止覆盖。
    with TemporaryDirectory(dir=root) as temp:
        candidate = Path(temp) / DATABASE
        with closing(_connect(candidate, "rwc")) as db, db:
            db.execute("BEGIN EXCLUSIVE")
            for sql in SCHEMA:
                db.execute(sql)
            db.execute("INSERT INTO settings VALUES(1,?)", (encode(DEFAULTS),))
            _verify(db, root / "audio")
        target = root / DATABASE
        if os.name == "nt":
            candidate.rename(target)
        else:
            os.link(candidate, target)


def open_database(root: Path, *, sandbox: bool = False) -> sqlite3.Connection:
    """调用方已取得宿主单实例资格。持有 SQLite 独占锁直到连接关闭。"""
    result = inspect(root, sandbox=sandbox)
    path = root / DATABASE
    if result.fresh:
        _initialize(root)
    db = _connect(path, "rw")
    try:
        db.execute("PRAGMA locking_mode=EXCLUSIVE")
        # 独占模式下已失效日志可能留到关库，提交后由 SQLite 截去旧页面。
        check(db.execute("PRAGMA journal_size_limit=0").fetchone() == (0,))
        with db:
            db.execute("BEGIN EXCLUSIVE")
            _verify(db, root / "audio")
        (root / "audio").mkdir(exist_ok=True)
        return db
    except BaseException:
        db.close()
        raise
