"""T018 仅由 Rust 的 frozen_rollback 测试在其临时库内调用。"""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import gettempdir
from threading import Timer
from typing import Any, BinaryIO, cast
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT / "backend"), str(PROJECT / "backend/tests")]
from upgrade import inventory

from speaking_practice.protocol import Frame, encode, read_frame
from speaking_practice.server import HELLO

BASE = PROJECT / "specs/002-python-backend/baseline"
RELEASE = PROJECT / "src-tauri/target/t016/release"
EXE = RELEASE / "backend/sp-backend.exe"


class Host:
    """模拟宿主只回答布尔配置状态和清除操作，不提供任何密钥。"""

    def __init__(self, process: subprocess.Popen[bytes], slots: list[str]):
        self.process = process
        self.slots = slots
        self.generation = str(uuid4())
        self.request = 0

    def send(self, frame: Frame) -> None:
        sink = self.process.stdin
        assert sink
        sink.write(encode(frame))
        sink.flush()

    def call(self, op: str, *, error: str | None = None, **args: object) -> Any:
        self.request += 1
        data = {"args": args, "bytes": 0}
        self.send(Frame(self.generation, self.request, op, "request", 0, data))
        source = self.process.stdout
        assert source
        chunks = bytearray()
        seq = 0
        while True:
            item = read_frame(cast(BinaryIO, source))
            assert item and item.generation == self.generation
            if item.kind == "vault":
                slot = item.data["slot"]
                assert isinstance(slot, str) and slot in ("deepseek", "soe")
                if item.operation == "clear":
                    self.slots.remove(slot)
                    value = None
                else:
                    assert item.operation == "configured"
                    value = slot in self.slots
                self.send(replace(item, kind="vault_result", data={"value": value}))
                continue
            assert (item.request, item.operation, item.seq) == (self.request, op, seq)
            seq += 1
            if error:
                assert item.kind == "error" and item.data == {"code": error}
                return None
            if item.kind == "chunk":
                chunks.extend(item.payload)
                continue
            assert item.kind == "success", (op, item.data)
            fmt = "wav" if op == "audio" else "json"
            assert item.data == {"bytes": len(chunks), "format": fmt}
            return bytes(chunks) if fmt == "wav" else json.loads(chunks)

    def check(self, expected: dict[str, Any]) -> None:
        snapshot = self.call("snapshot")
        for slot in ("deepseek", "soe"):
            assert snapshot.pop(slot) is (slot in self.slots)
        assert snapshot == expected
        files = set()
        for row in expected["messages"]:
            if row["audio"]:
                rate = 16000 if row["voice"] else 24000
                wav = self.call("audio", id=row["id"])
                assert wav == (BASE / f"{rate}.wav").read_bytes()
                files.add(row["id"] + ".wav")
        assert {p.name for p in Path("audio").iterdir()} == files


def exercise(host: Host, root: Path, stage: str, expected: dict[str, Any]) -> None:
    identity: dict[str, Any] = {**HELLO, "build": "candidate-1"}
    assert (
        host.call(
            "hello", **identity, root=str(root), models=str(EXE.parent / "speech")
        )
        == identity
    )
    if stage == "incompatible":
        host.call("snapshot", error="incompatible")
        host.call("add", text="不能写入", error="incompatible")
        return
    host.check(expected)
    # 先确认候选连接已通过预检。另一个写入者不得获得保留锁。
    with closing(sqlite3.connect("chat.sqlite3", timeout=0)) as other:
        try:
            other.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            assert exc.sqlite_errorcode == sqlite3.SQLITE_BUSY
        else:
            raise AssertionError("发生双写")
    rows = expected["messages"]
    if stage == "upgrade":
        assert expected["settings"]["consent"] and len(rows) == 4
        assert host.call("configure", action="clearSoe", value="", secretId="") is None
        assert host.slots == ["deepseek"]
        expected["settings"]["consent"] = None
        host.check(expected)
        for action, value in (
            ("clearKey", ""),
            ("level", "C1"),
            ("english", "true"),
        ):
            assert (
                host.call("configure", action=action, value=value, secretId="") is None
            )
        expected["settings"].update(level="C1", english=True)
        assert host.call("remove", id=rows.pop()["id"]) is None
        rows.append(host.call("add", text="新版留言"))
    else:
        assert stage == "clear" and rows[-1]["text"] == "回退后新增"
        assert host.call("remove", id=None) is None
        rows.clear()
    host.check(expected)


def main() -> None:
    root = Path.cwd().resolve(strict=True)
    if not (
        __debug__
        and root.name == "com.jasperliao.speakingpractice"
        and root.parent.name.startswith("SP-T018-中文 ")
        and root.parent.parent == Path(gettempdir()).resolve()
    ):
        raise ValueError("只允许 Rust 回退演练创建的临时目录")
    request = json.load(sys.stdin.buffer)
    stage, expected = request["stage"], request["snapshot"]
    before = inventory(root)
    manifest = RELEASE / "bundle/msi/SpeakingPractice_0.2.0_x64_zh-CN.files.json"
    hashes = json.loads(manifest.read_bytes())["files"]
    assert (
        hashlib.sha256(EXE.read_bytes()).hexdigest() == hashes["backend/sp-backend.exe"]
    )
    with subprocess.Popen(
        [EXE, "--serve"],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        env={key: os.environ[key] for key in ("SystemRoot", "TEMP", "TMP")},
    ) as process:
        timer = Timer(20, process.kill)
        timer.start()
        try:
            host = Host(process, request["slots"])
            exercise(host, root, stage, expected)
            assert process.stdin
            process.stdin.close()
            assert process.wait(timeout=5) == 0
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
    if stage == "incompatible":
        assert inventory(root) == before
    print(json.dumps({"snapshot": expected, "slots": host.slots}))


if __name__ == "__main__":
    main()
