"""所有数据库和文件操作在同一存储线程串行执行，网络和模型等待留在队列外。"""

import asyncio
import os
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Concatenate
from uuid import uuid4

from ..errors import Rejected
from ..providers.scoring import merge_scores
from ..speech.wav import validate_recording, validate_wav
from .preflight import (
    Incompatible,
    Record,
    canonical,
    decode,
    encode,
    open_database,
    plain,
    validate_message,
    validate_settings,
)

GREETING = "Hi, I'm Mia! I just got back from a walk. How's your day going?"


def message(topic: int, text: str, role: str = "user") -> Record:
    return {
        "id": str(uuid4()),
        "topic": topic,
        "parent": None,
        "role": role,
        "text": text,
        "voice": False,
        "audio": False,
        "seconds": 0.0,
        "detected": False,
        "consent": None,
        "translation": None,
        "report": None,
        "scores": None,
        "errors": {},
        "replied": False,
    }


class Store:
    def __init__(self, root: Path, *, sandbox: bool = False):
        self.folder = root / "audio"
        self.db = open_database(root, sandbox=sandbox)
        self.pending = False
        try:
            self._cleanup()
        except BaseException:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    def _cleanup(self) -> None:
        plain(self.folder)
        self.pending = False
        try:
            for path in self.folder.iterdir():
                if not canonical(path.stem) or path.suffix not in (".wav", ".tmp"):
                    continue
                if path.is_symlink() or path.is_junction() or not path.is_file():
                    continue
                if path.suffix == ".wav":
                    row = self._get(path.stem)
                    if row and row["audio"]:
                        continue
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    self.pending = True
        except OSError:
            self.pending = True

    def settings(self) -> Record:
        return decode(
            self.db.execute("SELECT data FROM settings WHERE id=1").fetchone()[0]
        )

    def snapshot(self) -> Record:
        if self.pending:
            self._cleanup()
        return {
            "settings": self.settings(),
            "messages": [
                decode(raw)
                for (raw,) in self.db.execute("SELECT data FROM messages ORDER BY seq")
            ],
            "pendingCleanup": self.pending,
        }

    def configure(self, changes: Record, greet: bool = False) -> Record | None:
        settings = self.settings()
        settings.update(changes)
        validate_settings(settings)
        greeting = None
        with self.db:
            if greet and not settings["greeted"]:
                settings["greeted"] = True
                greeting = message(settings["topic"], GREETING, "assistant")
                self._insert(greeting)
            self.db.execute(
                "UPDATE settings SET data=? WHERE id=1", (encode(settings),)
            )
        return greeting

    def _get(self, key: str) -> Record | None:
        row = self.db.execute("SELECT data FROM messages WHERE id=?", (key,)).fetchone()
        return decode(row[0]) if row else None

    def require(self, key: str) -> Record:
        row = self._get(key)
        if row is None:
            raise Rejected
        return row

    def history(self, key: str) -> list[tuple[str, str]]:
        """仅取同话题、早于当前问题、双方仍存在的最近十轮原文。"""
        pairs = self.db.execute(
            """
            SELECT json_extract(q.data,'$.text'), json_extract(a.data,'$.text')
            FROM messages current JOIN messages q ON q.topic=current.topic
            JOIN messages a ON json_extract(a.data,'$.parent')=q.id AND a.topic=q.topic
            WHERE current.id=? AND q.seq < current.seq
              AND json_extract(q.data,'$.role')='user'
              AND json_extract(a.data,'$.role')='assistant'
            ORDER BY q.seq DESC LIMIT 10
            """,
            (key,),
        ).fetchall()
        return pairs[::-1]

    def _insert(self, row: Record) -> None:
        validate_message(row)
        self.db.execute(
            "INSERT INTO messages(id,topic,data) VALUES(?,?,?)",
            (row["id"], row["topic"], encode(row)),
        )

    def _update(self, row: Record) -> None:
        validate_message(row)
        changed = self.db.execute(
            "UPDATE messages SET data=? WHERE id=? AND topic=?",
            (encode(row), row["id"], row["topic"]),
        )
        if changed.rowcount != 1:
            raise Rejected

    def add(
        self, text: str, wav: bytes | None = None, consent: str | None = None
    ) -> Record:
        if not text.strip() or (wav is None and len(text.encode()) > 14000):
            raise Rejected("empty")
        settings = self.settings()
        row = message(settings["topic"], text)
        if wav is not None:
            validate_recording(wav)
            row.update(
                voice=True,
                detected=True,
                seconds=(len(wav) - 44) / 32000,
                consent=consent if settings["consent"] == consent else None,
            )
            self._save_audio(row, wav, self._insert)
        else:
            with self.db:
                self._insert(row)
        return row

    def reply(self, parent: str, key: str, text: str) -> Record:
        current = self.require(parent)
        if current["role"] != "user" or current["replied"] or not text.strip():
            raise Rejected
        answer = message(current["topic"], text, "assistant")
        answer.update(id=key, parent=parent)
        current["replied"] = True
        current["errors"].pop("chat", None)
        with self.db:
            self._update(current)
            self._insert(answer)
        return answer

    def stage(
        self, key: str, name: str, value: object = None, error: str | None = None
    ) -> Record:
        row = self.require(key)
        if error is not None:
            row["errors"][name] = error
        else:
            row["errors"].pop(name, None)
            if name == "synthesize":
                if (
                    row["role"] != "assistant"
                    or row["audio"]
                    or not isinstance(value, bytes)
                ):
                    raise Rejected
                validate_wav(value, 24000)
                self._save_audio(row, value, self._update)
                return row
            if name == "soe" and (
                not row["consent"] or row["consent"] != self.settings()["consent"]
            ):
                raise Rejected
            field = {
                "translate": "translation",
                "analyze": "report",
                "soe": "scores",
                "detect": "detected",
                "transcribe": "text",
            }.get(name)
            if not field:
                raise Rejected
            if name in ("analyze", "soe") and isinstance(value, dict):
                value = merge_scores(row[field], value, name == "analyze")
            row[field] = value
        with self.db:
            self._update(row)
        return row

    def _save_audio(
        self, row: Record, wav: bytes, write: Callable[[Record], None]
    ) -> None:
        plain(self.folder)
        path = self.folder / (row["id"] + ".wav")
        temp = path.with_suffix(".tmp")
        if path.exists() or len(wav) > 128 << 20:
            raise Rejected("storage")
        try:
            with temp.open("xb") as output:
                if output.write(wav) != len(wav):
                    raise OSError
                output.flush()
                os.fsync(output.fileno())
            temp.rename(path)
            row["audio"] = True
            with self.db:
                write(row)
        except BaseException:
            # 提交失败后依照当前引用决定是否清理，不能误删已经提交的 WAV。
            self._cleanup()
            raise

    def audio(self, key: str) -> bytes:
        if not self.require(key)["audio"]:
            raise Rejected("audio")
        path = self.folder / (key + ".wav")
        plain(self.folder)
        plain(path)
        try:
            if not path.is_file() or path.stat().st_size > 128 << 20:
                raise Rejected("audio")
            return path.read_bytes()
        except OSError:
            raise Rejected("audio") from None

    def remove(self, key: str | None) -> None:
        with self.db:
            self.db.execute("DELETE FROM messages WHERE ? IS NULL OR id=?", (key, key))
        self._cleanup()


class Storage:
    """一个宿主目录仅由一个线程使用。取消等待不会重放已入队的事务。"""

    def __init__(self, root: Path, *, sandbox: bool = False):
        self.root = root
        self.sandbox = sandbox
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="storage")
        self.store: Store | None = None

    async def run[T, **P](
        self,
        action: Callable[Concatenate[Store, P], T],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> T:
        def execute() -> T:
            try:
                if self.store is None:
                    self.store = Store(self.root, sandbox=self.sandbox)
                return action(self.store, *args, **kwargs)
            except Incompatible:
                raise Rejected("incompatible") from None
            except (OSError, sqlite3.Error):
                raise Rejected("storage") from None

        return await asyncio.get_running_loop().run_in_executor(self.executor, execute)

    async def close(self) -> None:
        def finish() -> None:
            if self.store:
                self.store.close()

        try:
            await asyncio.get_running_loop().run_in_executor(self.executor, finish)
        finally:
            self.executor.shutdown(wait=False)
