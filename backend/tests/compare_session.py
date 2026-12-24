"""T015 从标准输入逐步重放 Rust 命令和事件，对照正常解析路径及实际请求内容。"""

import asyncio
import base64
import json
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaking_practice.commands import Sandbox
from speaking_practice.errors import Rejected
from speaking_practice.jobs import CLOUD_MESSAGES
from speaking_practice.narration import INCOMPLETE
from speaking_practice.providers import offline
from speaking_practice.providers.deepseek import partner
from speaking_practice.providers.http import Endpoint
from speaking_practice.providers.scoring import SCORE_PROMPT, TRANSLATE_PROMPT
from speaking_practice.providers.vault import Vault
from speaking_practice.server import _FixtureSpeech

BASE = Path(__file__).resolve().parents[2] / "specs/002-python-backend/baseline"
VOICE = (BASE / "16000.wav").read_bytes()
TONE = (BASE / "24000.wav").read_bytes()
ERRORS = {**CLOUD_MESSAGES, "cancelled": "任务已取消", "segments": INCOMPLETE}


def pairs(items):
    assert [item["role"] for item in items] == ["user", "assistant"] * (len(items) // 2)
    return [
        [q["content"], a["content"]]
        for q, a in zip(items[::2], items[1::2], strict=True)
    ]


class Services:
    def __init__(self):
        self.vault = Vault("isolated", self.secret)
        self.calls = []

    async def secret(self, frame):
        values = {"deepseek": "mock-key", "soe": '["mockId","mock-key"]'}
        assert frame.operation in ("read", "configured")
        value = values[frame.data["slot"]] if frame.operation == "read" else True
        self.vault.accept(replace(frame, kind="vault_result", data={"value": value}))

    async def request(self, endpoint, authorization, body, **kwargs):
        data = json.loads(body)
        if endpoint is Endpoint.SOE:
            await kwargs.pop("before_send")()
            pcm = base64.b64decode(data["UserVoiceData"], validate=True)
            assert data["SeqId"] == data["IsEnd"] == 1 and pcm == VOICE[44:]
            self.calls.append(["soe", len(pcm)])
        else:
            assert endpoint is Endpoint.CHAT and authorization == "Bearer mock-key"
            system, *history, last = data["messages"]
            assert system["role"] == "system" and last["role"] == "user"
            prompt, text = system["content"], last["content"]
            if data["stream"]:
                assert prompt == partner("B1")
                self.calls.append(["chat", "B1", pairs(history), text])
                if sum(c[0] == "chat" for c in self.calls) == 2:
                    await kwargs["consume"](offline.event("Pretty "))
                    return b""  # 第二次聊天故意在 stop 前断流。
            elif prompt == SCORE_PROMPT:
                assert not history
                payload = json.loads(text)
                self.calls.append(
                    ["analyze", pairs(payload["context"]), payload["transcript"]]
                )
            else:
                assert prompt == TRANSLATE_PROMPT and not history
                self.calls.append(["translate", text])
        return await offline.request(endpoint, authorization, body, **kwargs)

    def open(self, root):
        app = Sandbox(self.vault, root, _FixtureSpeech())
        app.tencent.request = app.deepseek.request = self.request
        return app


def compare(expected, actual, ids, path):
    """UUID 必须一一对应。其余字段、类型和列表顺序逐项核对。"""
    if isinstance(expected, str) and expected.startswith("uuid-"):
        assert str(UUID(actual)) == actual, path
        if expected not in ids:
            assert actual not in ids.values(), path
            ids[expected] = actual
        assert ids[expected] == actual, path
        return
    assert type(actual) is type(expected), (path, type(actual), type(expected))
    if isinstance(expected, dict):
        assert actual.keys() == expected.keys(), (path, actual.keys(), expected.keys())
        for key, value in expected.items():
            compare(value, actual[key], ids, f"{path}.{key}")
    elif isinstance(expected, list):
        assert len(actual) == len(expected), (path, len(actual), len(expected))
        for i, value in enumerate(expected):
            compare(value, actual[i], ids, f"{path}[{i}]")
    else:
        assert expected == actual, (path, expected, actual)


async def replay(trace, root):
    services = Services()
    app = services.open(root)
    ids: dict[str, str] = {}
    events = []

    async def progress(value):
        events.append(value)

    try:
        for index, step in enumerate(trace["steps"]):
            op = step["op"]
            label = f"{index + 1}.{op}"
            args = {
                k: ids[v] if isinstance(v, str) and v.startswith("uuid-") else v
                for k, v in step["args"].items()
            }
            if op == "reopen":
                await app.storage.close()
                app = services.open(root)
                op = "snapshot"
            events.clear()
            try:
                result = await app.dispatch(
                    op, args, VOICE if op == "preview" else b"", progress
                )
            except Rejected as error:
                assert step.get("error") == ERRORS[error.code], (label, error.code)
            else:
                assert "result" in step, label
                expected = step["result"]
                if op in ("audio", "example", "sentence_audio"):
                    assert isinstance(result, bytes), label
                    sample = {"16000.wav": VOICE, "24000.wav": TONE}[expected["wav"]]
                    assert result == sample, label
                    assert len(result) == expected["bytes"], label
                else:
                    compare(expected, result, ids, label)
            compare(step.get("events", []), events, ids, label + ".events")
            assert len(services.calls) == step["sent"], label
            if op in ("preview", "confirm_preview"):
                assert not services.calls, label
        compare(trace["requests"], services.calls, ids, "requests")
        assert not app.jobs.active and not app.sentences
        assert not list((root / "audio").iterdir())
        print(
            f"T015: {len(trace['steps'])} steps, {len(services.calls)} mock requests, "
            f"{len(ids)} unique IDs, snapshots/events/errors/WAV matched"
        )
    finally:
        await app.storage.close()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="SP-T015-") as tmp:
        asyncio.run(
            asyncio.wait_for(replay(json.load(sys.stdin.buffer), Path(tmp)), 20)
        )
