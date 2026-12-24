"""腾讯云 SOE 英文自由说。每条确认录音拥有独立会话，每片只尝试一次。"""

import base64
import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from time import time
from typing import Protocol
from uuid import uuid4

from ..errors import Rejected
from ..speech.wav import validate_recording
from .http import CloudError, Endpoint, _unique_fields
from .vault import Vault

CHUNK_BYTES = 512 * 1024
INVALID_RESULT = "腾讯云发音评测未返回有效结果，请重试。"
type Check = Callable[[], Awaitable[None]]


class Request(Protocol):
    async def __call__(
        self,
        endpoint: Endpoint,
        authorization: str,
        body: bytes,
        *,
        timestamp: int,
        before_send: Check,
    ) -> bytes: ...


def _authorization(secret_id: str, key: str, body: bytes, timestamp: int) -> str:
    """按 TC3 规范对实际发送的字节签名，时间与请求头相同。"""
    date = datetime.fromtimestamp(timestamp, UTC).date().isoformat()
    scope = f"{date}/soe/tc3_request"
    method, host, path = Endpoint.SOE.value
    canonical = (
        f"{method}\n{path}\n\ncontent-type:application/json; charset=utf-8\n"
        f"host:{host}\n\ncontent-type;host\n{hashlib.sha256(body).hexdigest()}"
    )
    signed = (
        f"TC3-HMAC-SHA256\n{timestamp}\n{scope}\n"
        f"{hashlib.sha256(canonical.encode()).hexdigest()}"
    )
    signing_key = f"TC3{key}".encode()
    for part in (date, "soe", "tc3_request"):
        signing_key = hmac.digest(signing_key, part.encode(), "sha256")
    signature = hmac.digest(signing_key, signed.encode(), "sha256").hex()
    return (
        f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, "
        f"SignedHeaders=content-type;host, Signature={signature}"
    )


def _packet(session: str, seq: int, last: bool, pcm: bytes) -> bytes:
    # 与旧版 serde_json::Value 的键序和紧凑编码一致。
    data = {
        "SessionId": session,
        "SeqId": seq,
        "IsEnd": int(last),
        "WorkMode": 0,
        "EvalMode": 3,
        "ServerType": 0,
        "ScoreCoeff": 4.0,
        "RefText": "",
        "VoiceFileType": 1,
        "VoiceEncodeType": 1,
        "UserVoiceData": base64.b64encode(pcm).decode("ascii"),
        "IsAsync": 0,
    }
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def _service_error(code: object) -> str:
    if code == "ResourceUnavailable.AuthorizeError":
        return "请检查腾讯云口语评测是否已开通及账号余额。"
    if code == "InternalError.VoiceMsgTooShort":
        return "发音评测样本不足，请录制更长的英语语音。"
    if code in (
        "InvalidParameterValue.AudioLimitExceeded",
        "InvalidParameterValue.VoiceLengthTooLong",
        "InvalidParameterValue.AudioDataSizeLimitExceeded",
    ):
        return "录音超过腾讯云评测限制，请缩短后重录。"
    if isinstance(code, str) and code.startswith(
        ("AuthFailure", "UnauthorizedOperation")
    ):
        return "腾讯云鉴权失败，请检查系统时间、SOE 权限及设置中的凭据。"
    return "腾讯云评测失败，请检查服务状态后重试。"


def _response(raw: bytes, session: str, last: bool) -> dict[str, object]:
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        raise CloudError(INVALID_RESULT) from None
    reply = result.get("Response") if isinstance(result, dict) else None
    if not isinstance(reply, dict):
        raise CloudError(INVALID_RESULT)
    if "Error" in reply:
        error = reply["Error"]
        raise CloudError(
            _service_error(error.get("Code") if isinstance(error, dict) else None)
        )
    if reply.get("SessionId") != session or reply.get("Status") == "Failed":
        raise CloudError(INVALID_RESULT)
    # 旧版允许部分返回缺少 Status。存在时只接受完成状态的末片。
    if last and reply.get("Status", "Finished") != "Finished":
        raise CloudError(INVALID_RESULT)
    return reply


def _score(raw: object, maximum: int) -> int | None:
    if (
        not isinstance(raw, (int, float))
        or isinstance(raw, bool)
        or not 0 <= raw <= maximum
    ):
        return None
    # 直接比对各百分位中点，避免 0.145 * 100 落到 14.5 下方。
    return sum(raw >= (n + 0.5) / (100 // maximum) for n in range(100))


class Tencent:
    def __init__(self, vault: Vault, request: Request):
        self.vault = vault
        self.request = request

    async def evaluate(self, wav: bytes, check: Check) -> dict[str, int | None]:
        try:
            validate_recording(wav)
        except ValueError:
            raise Rejected("audio") from None
        await check()
        pair = await self.vault.read_soe()
        if pair is None:
            raise Rejected("missing_soe")
        session = str(uuid4())
        for seq, start in enumerate(range(44, len(wav), CHUNK_BYTES), 1):
            end = start + CHUNK_BYTES
            last = end >= len(wav)
            body = _packet(session, seq, last, wav[start:end])
            timestamp = int(time())
            authorization = _authorization(*pair, body, timestamp)
            # 凭据、TLS 连接及响应都可能等待。每次跨过等待点后复查任务和授权。
            await check()
            raw = await self.request(
                Endpoint.SOE,
                authorization,
                body,
                timestamp=timestamp,
                before_send=check,
            )
            await check()
            reply = _response(raw, session, last)
            if last:
                accuracy = _score(reply.get("PronAccuracy"), 100)
                fluency = _score(reply.get("PronFluency"), 1)
                if accuracy is None and fluency is None:
                    raise CloudError(INVALID_RESULT)
                return {"accuracy": accuracy, "fluency": fluency}
        raise CloudError(INVALID_RESULT)
