"""候选入口隔离测试，使用临时目录和内存凭据，不连接真实服务。"""

import asyncio
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from speaking_practice.protocol import Frame
from speaking_practice.providers import http, offline
from speaking_practice.server import HELLO, Runtime, Server, handshake
from speaking_practice.speech import service


def hello(root: Path, models: Path, runtime: Runtime) -> Frame:
    args = {**HELLO, "build": runtime.value, "root": str(root), "models": str(models)}
    return Frame(str(uuid4()), 1, "hello", "request", 0, {"args": args, "bytes": 0})


@pytest.mark.parametrize("runtime", [Runtime.ISOLATED, Runtime.INSTALLED])
def test_mode_binds_storage_network_and_model_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: Runtime
) -> None:
    installed = runtime is Runtime.INSTALLED
    other = Runtime.ISOLATED if installed else Runtime.INSTALLED
    roots = {
        Runtime.INSTALLED: tmp_path / "com.jasperliao.speakingpractice",
        Runtime.ISOLATED: tmp_path / "SpeakingPractice-test-temporary",
    }
    models = tmp_path / "中文 路径" / "speech"
    for folder in (*roots.values(), models):
        folder.mkdir(parents=True)
    monkeypatch.setattr(sys, "executable", str(models.parent / "sp-backend.exe"))
    good = hello(roots[runtime], models, runtime)
    handshake(good, runtime)
    if sys.platform == "win32":
        extended = Path("\\\\?\\" + str(models))
        handshake(hello(roots[runtime], extended, runtime), runtime)
    for bad in (
        hello(roots[other], models, runtime),
        hello(roots[runtime], tmp_path, runtime),
        hello(roots[runtime], models, other),
        hello(roots[runtime], models, Runtime.DEVELOPMENT),
    ):
        with pytest.raises(ValueError):
            handshake(bad, runtime)
    with pytest.raises(ValueError):
        Server(good, runtime=runtime, fixture_speech=True)
    server = Server(good, runtime=runtime)
    commands = server.commands
    try:
        assert commands.storage.sandbox is not installed
        assert commands.storage.root == roots[runtime]
        request = http.request if installed else offline.request
        assert commands.deepseek.request is commands.tencent.request is request
        assert commands.settings.verify is (
            http.verify_deepseek if installed else offline.verify
        )
        assert not commands.replay
        assert not any(roots[runtime].iterdir())
    finally:
        asyncio.run(commands.storage.close())


@pytest.mark.parametrize("mode", ["tts", "vad", "asr"])
def test_frozen_worker_reuses_executable(monkeypatch: pytest.MonkeyPatch, mode: str):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert service._command(mode) == [sys.executable, "--worker", mode]
