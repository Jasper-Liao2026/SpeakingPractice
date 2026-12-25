"""通过命令层观察实际请求、交错回调和重启后的文件。只用临时库与内存传输。"""

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from test_vault import FakeHost

from speaking_practice import narration
from speaking_practice.commands import Sandbox
from speaking_practice.errors import Rejected
from speaking_practice.providers import offline
from speaking_practice.providers.http import CloudError
from speaking_practice.speech import SpeechError
from speaking_practice.speech.wav import header
from speaking_practice.storage.store import Store


class Voice:
    async def recognize(self, wav, progress):
        raise AssertionError("已确认的录音不能重复预览")

    def __init__(self):
        self.texts = []
        self.failure = None

    async def detect(self, wav):
        raise AssertionError("已确认的录音不能重复检测")

    async def transcribe(self, wav, progress=None):
        raise AssertionError("已确认的录音不能重复转写")

    async def synthesize(self, text):
        self.texts.append(text)
        if self.failure == "model":
            raise SpeechError("failure")
        rate = 16_000 if self.failure == "rate" else 24_000
        return header(rate, 4) + bytes([len(self.texts)]) * 4


async def ignore(_):
    pass


@asynccontextmanager
async def window(root):
    host = FakeHost()
    host.data.update(deepseek="mock-key", soe='["example","test"]')
    app = Sandbox(host.vault, root, Voice())

    async def call(op, key, progress=ignore, **args):
        return await app.dispatch(op, {"id": key, **args}, b"", progress)

    try:
        yield app, call
    finally:
        await app.storage.close()


def test_outbound_history_is_limited_to_surviving_earlier_pairs(tmp_path: Path):
    async def exercise():
        async with window(tmp_path) as (app, call):
            requests = []

            async def request(_, auth, body, *, consume):
                requests.append(json.loads(body)["messages"][1:])
                await consume(offline.event("Done.", "stop"))

            app.deepseek.request = request
            run = app.storage.run
            pairs = []
            for n in range(13):
                q = await run(Store.add, f"Q{n}")
                a = await run(Store.reply, q["id"], str(uuid4()), f"A{n}")
                await run(Store.stage, a["id"], "translate", "译文")
                pairs.append((q["id"], a["id"]))
            await call("remove", pairs[6][0])
            await call("remove", pairs[9][1])
            current = await run(Store.add, "here")
            later = await run(Store.add, "future")
            await run(Store.reply, later["id"], str(uuid4()), "later")
            await call("stream_chat", current["id"])
            assert [m["content"] for m in requests[0]] == [
                f"{role}{n}" for n in range(1, 13) if n not in (6, 9) for role in "QA"
            ] + ["here"]
            await call("configure", None, action="topic", value="", secretId="")
            new = await run(Store.add, "new")
            await call("stream_chat", new["id"])
            assert requests[1] == [{"role": "user", "content": "new"}]

    asyncio.run(exercise())


def test_first_part_before_stop_and_merged_replay_after_restart(tmp_path: Path):
    async def exercise():
        async with window(tmp_path) as (app, call):
            key = (await app.storage.run(Store.add, "Hi"))["id"]
            events = []

            async def progress(event):
                events.append(event)
                if event.get("index") == 0:
                    rid = event["id"]
                    assert not (await app.storage.run(Store.require, key))["replied"]
                    first = await call("sentence_audio", rid, index=0)
                    assert first == header(24_000, 4) + bytes([1]) * 4
                    for invalid in (0, 1, True, -1):
                        with pytest.raises(Rejected):
                            await call("sentence_audio", rid, index=invalid)

            async def request(*args, consume):
                await consume(offline.event("One! "))
                assert app.speech.texts == ["One!"]
                await consume(offline.event("Two.", "stop"))

            app.deepseek.request = request
            reply = await call("stream_chat", key, progress)
            rid = reply["id"]
            assert reply["sentences"] == ["One!", "Two."]
            assert events == [
                {"id": rid, name: value}
                for name, value in [
                    ("delta", "One! "),
                    ("index", 0),
                    ("delta", "Two."),
                    ("index", 1),
                ]
            ]
            await call("remove", key)
            await call("sentence_audio", rid, index=1)
            await call("finish_audio", rid, failed=False)
            with pytest.raises(Rejected):
                await call("finish_audio", rid, failed=False)
        async with window(tmp_path) as (_, call):
            assert await call("audio", rid) == (
                header(24_000, 8) + bytes([1]) * 4 + bytes([2]) * 4
            )

    asyncio.run(asyncio.wait_for(exercise(), 5))


@pytest.mark.parametrize("failure", ["model", "rate", "size", "missing"])
def test_interrupted_chat_then_incomplete_audio_retry_only_its_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
):
    async def exercise():
        async with window(tmp_path) as (app, call):
            key = (await app.storage.run(Store.add, "Hello"))["id"]
            attempts = 0

            async def request(*args, consume):
                nonlocal attempts
                attempts += 1
                await consume(offline.event("One! "))
                if attempts == 2:
                    await consume(offline.event("Two.", "stop"))
                return b""

            app.deepseek.request = request
            with pytest.raises(Rejected):
                await call("stream_chat", key)
            assert not app.sentences
            [row] = (await app.storage.run(Store.snapshot))["messages"]
            assert not row["replied"] and "中断" in row["errors"]["chat"]
            reply = await call("stream_chat", key)
            assert not (await app.storage.run(Store.require, key))["errors"]
            rid = reply["id"]
            await call("sentence_audio", rid, index=0)
            app.speech.failure = failure
            if failure == "size":
                monkeypatch.setattr(narration, "MAX_AUDIO", 48)
            if failure != "missing":
                with pytest.raises(Rejected):
                    await call("sentence_audio", rid, index=1)
            with pytest.raises(Rejected):
                await call("finish_audio", rid, failed=failure == "model")
            row = await app.storage.run(Store.require, rid)
            assert row["text"] == "One! Two." and not row["audio"]
            assert row["errors"]["synthesize"] == narration.INCOMPLETE
            assert not list((tmp_path / "audio").iterdir())
            app.speech.failure = None
            row = await call("process", rid, stage="synthesize")
            assert row["audio"] and not row["errors"] and attempts == 2

    asyncio.run(exercise())


def test_manual_retry_supersedes_unfinished_parts(tmp_path: Path):
    async def exercise():
        async with window(tmp_path) as (app, call):
            key = (await app.storage.run(Store.add, "Hello"))["id"]
            rid = (await call("stream_chat", key))["id"]
            started = asyncio.Event()

            async def slow(text):
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return header(24_000, 2) + bytes(2)

            app.speech.synthesize = slow
            part = asyncio.create_task(call("sentence_audio", rid, index=0))
            await started.wait()
            app.speech = Voice()
            await call("process", rid, stage="synthesize")
            with pytest.raises(Rejected):
                await part
            with pytest.raises(Rejected):
                await call("finish_audio", rid, failed=True)
            assert not app.sentences
            assert not (await app.storage.run(Store.require, rid))["errors"]
            assert await call("audio", rid) == header(24_000, 4) + bytes([1]) * 4

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_one_confirmed_voice_independent_requests_and_partial_retry(tmp_path: Path):
    async def exercise():
        async with window(tmp_path) as (app, call):
            release = asyncio.Event()
            started = asyncio.Event()
            calls = []
            token = str(uuid4())
            await app.storage.run(Store.configure, {"consent": token})
            wav = header(16_000, 1000) + bytes(1000)
            key = (await app.storage.run(Store.add, "I go.", wav, token))["id"]

            async def request(endpoint, auth, body, **kwargs):
                data = json.loads(body)
                if "SessionId" in data:
                    calls.append("soe")
                elif data["stream"]:
                    calls.append("chat")
                elif "temperature" in data:
                    calls.append("score")
                    payload = json.loads(data["messages"][-1]["content"])
                    assert payload == {"context": [], "transcript": "I go."}
                    if calls.count("score") == 1:
                        started.set()
                        await release.wait()
                    else:
                        report = {
                            "structure": {"score": 90, "reason": "清楚"},
                            "issues": [],
                        }
                        choice = {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps(report)},
                        }
                        return json.dumps({"choices": [choice]}).encode()
                else:
                    calls.append("translate")
                    if calls.count("translate") == 1:
                        raise CloudError("private")
                return await offline.request(endpoint, auth, body, **kwargs)

            app.deepseek.request = app.tencent.request = request
            score = asyncio.create_task(call("process", key, stage="analyze"))
            await started.wait()
            reply, soe = await asyncio.gather(
                call("stream_chat", key), call("process", key, stage="soe")
            )
            assert sorted(calls) == ["chat", "score", "soe"]
            assert soe["scores"]["accuracy"] == 0
            later = await app.storage.run(Store.add, "Later")
            release.set()
            original = await score
            assert original["replied"] and original["report"]["partial"]
            assert (await app.storage.run(Store.require, later["id"]))["report"] is None
            saved = await call("process", key, stage="analyze")
            report = saved["report"]
            assert not report["partial"] and report["grammar"]["score"] == 0
            assert (
                report["structure"]["score"] == 90 and saved["scores"]["accuracy"] == 0
            )
            await call("example", key)
            assert app.speech.texts == ["I went shopping."]
            rid = reply["id"]
            with pytest.raises(Rejected):
                await call("process", rid, stage="translate")
            bad = await app.storage.run(Store.require, rid)
            assert "private" not in bad["errors"]["translate"]
            ok = await call("process", rid, stage="translate")
            assert ok["translation"] == "很好！" and not ok["errors"]
            assert calls[3:] == ["score", "translate", "translate"]

    asyncio.run(asyncio.wait_for(exercise(), 5))
