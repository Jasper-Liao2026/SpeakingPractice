"""沿用旧 Rust 固定向量，通过本地假响应验证 SOE 协议与分片授权。"""

import asyncio
import base64
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from speaking_practice.errors import Rejected
from speaking_practice.jobs import Job, Jobs
from speaking_practice.protocol import Frame
from speaking_practice.providers import tencent
from speaking_practice.providers.http import CloudError, Endpoint
from speaking_practice.providers.tencent import CHUNK_BYTES, Check, Tencent
from speaking_practice.providers.vault import Vault
from speaking_practice.speech.wav import MAX_RECORDING, header
from speaking_practice.storage.store import Storage, Store

FIXED_TIME = 1_704_067_200
FIXED_SESSION = "1d67d6d4-acce-4293-aa54-234d587952c6"


def wav(size: int = 2000) -> bytes:
    return (
        header(16_000, size)
        + bytes(i % 251 for i in range(251)) * (size // 251)
        + bytes(size % 251)
    )


class Mock:
    def __init__(self) -> None:
        self.credentials: str | None = '["example","test"]'
        self.reads = 0
        self.vault = Vault("test", self.read)
        self.provider = Tencent(self.vault, self.request)
        self.packets: list[dict[str, Any]] = []
        self.scores: dict[str, object] = {"PronAccuracy": 85.5, "PronFluency": 0.145}
        self.allowed = True
        self.stop = ""

    async def check(self) -> None:
        if not self.allowed:
            raise Rejected

    async def read(self, frame: Frame) -> None:
        assert frame.operation == "read" and frame.data == {"slot": "soe"}
        self.reads += 1
        if self.stop == "credential":
            self.allowed = False
        self.vault.accept(
            replace(frame, kind="vault_result", data={"value": self.credentials})
        )

    async def request(
        self,
        endpoint: Endpoint,
        authorization: str,
        body: bytes,
        *,
        timestamp: int,
        before_send: Check,
    ) -> bytes:
        if self.stop == "connecting":
            self.allowed = False
        await before_send()
        assert endpoint is Endpoint.SOE
        assert authorization == tencent._authorization(
            "example", "test", body, timestamp
        )
        packet = json.loads(body)
        self.packets.append(packet)
        if self.stop == "network":
            raise CloudError("无法连接腾讯云 SOE，请检查网络后重试。")
        if self.stop == "first" or (self.stop == "last" and packet["IsEnd"]):
            self.allowed = False
        response = {
            "SessionId": packet["SessionId"],
            "Status": "Finished" if packet["IsEnd"] else "Evaluating",
            **self.scores,
        }
        return json.dumps({"Response": response}).encode()


def test_legacy_utc_tc3_vector_and_packet_bytes() -> None:
    # 来自 src-tauri/src/cloud/tencent.rs 固定的旧版互操作样例。
    assert tencent._authorization("example", "test", b"{}", FIXED_TIME) == (
        "TC3-HMAC-SHA256 Credential=example/2024-01-01/soe/tc3_request, "
        "SignedHeaders=content-type;host, "
        "Signature=836d7b29223bef40a6f0c6c23c8171bab5c032e9b0cf4ba3f980f49bec8c91f9"
    )
    assert tencent._packet("exercise", 1, True, b"\x01\x02") == (
        b'{"EvalMode":3,"IsAsync":0,"IsEnd":1,"RefText":"","ScoreCoeff":4.0,'
        b'"SeqId":1,"ServerType":0,"SessionId":"exercise","UserVoiceData":"AQI=",'
        b'"VoiceEncodeType":1,"VoiceFileType":1,"WorkMode":0}'
    )


@pytest.mark.parametrize("size", [2, CHUNK_BYTES, CHUNK_BYTES + 2, 60 * 32_000])
def test_one_session_16khz_packets_and_midpoint_scores(
    size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock = Mock()
    monkeypatch.setattr(tencent, "time", lambda: FIXED_TIME)
    monkeypatch.setattr(tencent, "uuid4", lambda: UUID(FIXED_SESSION))
    data = wav(size)
    assert asyncio.run(mock.provider.evaluate(data, mock.check)) == {
        "accuracy": 86,
        "fluency": 15,
    }
    count = (size + 524287) // 524288
    assert len(mock.packets) == count and mock.reads == 1
    sent = bytearray()
    for i, item in enumerate(mock.packets, 1):
        assert item["SeqId"] == i and item["SessionId"] == FIXED_SESSION
        assert item["IsEnd"] == int(i == count)
        part = base64.b64decode(item["UserVoiceData"], validate=True)
        assert 0 < len(part) <= 524288 and len(part) % 2 == 0
        sent.extend(part)
    assert sent == data[44:]


@pytest.mark.parametrize("size", [0, 1, MAX_RECORDING - 42])
def test_invalid_recording_is_rejected_before_credentials(size: int) -> None:
    mock = Mock()
    with pytest.raises(Rejected) as error:
        asyncio.run(mock.provider.evaluate(wav(size), mock.check))
    assert error.value.code == "audio"
    assert not mock.packets and not mock.reads


def test_missing_credentials_never_send() -> None:
    mock = Mock()
    mock.credentials = None
    with pytest.raises(Rejected) as error:
        asyncio.run(mock.provider.evaluate(wav(), mock.check))
    assert error.value.code == "missing_soe" and not mock.packets


@pytest.mark.parametrize(
    "phase, sent",
    [("initial", 0), ("credential", 0), ("connecting", 0), ("first", 1), ("last", 2)],
)
def test_recheck_permission_throughout_upload(phase: str, sent: int) -> None:
    mock = Mock()
    mock.allowed = phase != "initial"
    mock.stop = phase
    with pytest.raises(Rejected):
        asyncio.run(mock.provider.evaluate(wav(CHUNK_BYTES + 2), mock.check))
    assert len(mock.packets) == sent and mock.reads == int(phase != "initial")


@pytest.mark.parametrize(
    "part, score",
    [
        (0, 0),
        (1, 100),
        (0.285, 29),
        (0.565, 57),
        (0.145, 15),
        (None, None),
        (False, None),
        ("0", None),
        (1.01, None),
    ],
)
def test_invalid_dimension_keeps_valid_zero(part: object, score: int | None) -> None:
    mock = Mock()
    mock.scores = {"PronAccuracy": 0, "PronFluency": part}
    assert asyncio.run(mock.provider.evaluate(wav(), mock.check)) == {
        "accuracy": 0,
        "fluency": score,
    }
    mock.scores = {"PronAccuracy": True, "PronFluency": 0}
    assert asyncio.run(mock.provider.evaluate(wav(), mock.check)) == {
        "accuracy": None,
        "fluency": 0,
    }
    assert mock.packets[0]["SessionId"] != mock.packets[1]["SessionId"]


@pytest.mark.parametrize(
    "bad",
    [
        {"SessionId": "other", "PronAccuracy": 0},
        {"Status": "Failed", "PronAccuracy": 0},
        {"Status": "Evaluating", "PronAccuracy": 0},
        {"PronAccuracy": None, "PronFluency": True},
        {"PronAccuracy": -1, "PronFluency": -1},
        {"PronAccuracy": 101, "PronFluency": 1.1},
        {"PronAccuracy": float("inf"), "PronFluency": 0},
        {"PronAccuracy": float("nan")},
        {"SuggestedScore": 99, "PronCompletion": 0.9},
    ],
)
def test_invalid_final_response(bad: dict[str, object]) -> None:
    mock = Mock()
    mock.scores = bad
    with pytest.raises(CloudError, match="有效结果"):
        asyncio.run(mock.provider.evaluate(wav(), mock.check))
    assert len(mock.packets) == 1


@pytest.mark.parametrize(
    "code, message",
    [
        ("ResourceUnavailable.AuthorizeError", "余额"),
        ("InternalError.VoiceMsgTooShort", "样本不足"),
        ("InvalidParameterValue.AudioLimitExceeded", "缩短"),
        ("AuthFailure.SignatureFailure", "鉴权"),
        ("UnauthorizedOperation", "鉴权"),
        ("private", "服务状态"),
    ],
)
def test_error_never_leaks_contents_or_retries(code: str, message: str) -> None:
    mock = Mock()
    mock.scores = {"Error": {"Code": code, "Message": "private"}}
    with pytest.raises(CloudError, match=message) as error:
        asyncio.run(mock.provider.evaluate(wav(CHUNK_BYTES + 2), mock.check))
    assert "private" not in str(error.value) and len(mock.packets) == 1


def test_network_failure_on_first_packet_never_retries() -> None:
    mock = Mock()
    mock.stop = "network"
    with pytest.raises(CloudError):
        asyncio.run(mock.provider.evaluate(wav(CHUNK_BYTES + 2), mock.check))
    assert len(mock.packets) == 1


@pytest.mark.parametrize("phase, sent", [("queued", 0), ("first", 1), ("last", 2)])
@pytest.mark.parametrize("action", ["revoke", "delete", "clear"])
def test_cancel_queued_or_late_results(
    tmp_path: Path, phase: str, sent: int, action: str
) -> None:
    async def exercise() -> None:
        mock = Mock()
        storage = Storage(tmp_path)
        jobs = Jobs(storage)
        token = str(uuid4())
        data = wav(CHUNK_BYTES + 2)
        blocked = asyncio.Event()

        async def suspend() -> None:
            blocked.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # 模拟无法真正收回的已发请求，最终状态必须丢弃。
                pass

        async def request(
            endpoint: Endpoint,
            authorization: str,
            body: bytes,
            *,
            timestamp: int,
            before_send: Check,
        ) -> bytes:
            if phase == "queued":
                await suspend()
            result = await mock.request(
                endpoint,
                authorization,
                body,
                timestamp=timestamp,
                before_send=before_send,
            )
            if len(mock.packets) == sent:
                await suspend()
            return result

        async def compute(job: Job) -> object:
            return await Tencent(mock.vault, request).evaluate(
                data, lambda: jobs.authorized(job)
            )

        try:
            await storage.run(Store.configure, {"consent": token})
            row = await storage.run(Store.add, "hi", data, token)
            key = row["id"]
            work = asyncio.create_task(jobs.run(key, "soe", compute))
            await blocked.wait()
            if action == "revoke":
                await jobs.revoke()
                await storage.run(Store.configure, {"consent": str(uuid4())})
            else:
                await jobs.remove(key if action == "delete" else None)
            with pytest.raises(Rejected):
                await work
            with pytest.raises(Rejected):
                await jobs.run(key, "soe", compute)
            assert len(mock.packets) == sent
            saved = (await storage.run(Store.snapshot))["messages"]
            assert saved == ([row] if action == "revoke" else [])
        finally:
            await storage.close()

    asyncio.run(asyncio.wait_for(exercise(), 5))
