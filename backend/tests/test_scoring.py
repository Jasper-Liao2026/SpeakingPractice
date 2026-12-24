"""用模拟响应核对旧版评分、翻译和重试规则，不读取用户数据。"""

import asyncio
import json
from typing import Any

import pytest

from speaking_practice.providers.deepseek import BUDGET, DeepSeek, encode
from speaking_practice.providers.http import CloudError, Consume, Endpoint
from speaking_practice.providers.scoring import (
    INVALID_REPORT,
    SCORE_PROMPT,
    TRANSLATE_PROMPT,
    analyze,
    merge_scores,
    parse_report,
    score_messages,
    translate,
)

TEXT = "Yesterday I go shopping."
ISSUE = {"quote": "I go", "explanation": "过去时应用 I went。"}
NORMAL: dict[str, Any] = {
    "grammar": {"score": 82, "reason": "注意过去时。"},
    "structure": {"score": 100, "reason": "主谓顺序清楚。"},
    "issues": [ISSUE],
    "rewrite": "Yesterday I went shopping.",
}


def test_escaped_budget_and_whole_recent_pairs() -> None:
    history = [(str(i), "answer") for i in range(12)]
    result = score_messages(history, TEXT)
    assert len(result) == 2 and result[0] == {"role": "system", "content": SCORE_PROMPT}
    assert result[1]["role"] == "user"
    payload = json.loads(result[1]["content"])
    assert set(payload) == {"context", "transcript"} and payload["transcript"] == TEXT
    assert [m["content"] for m in payload["context"][::2]] == [
        str(i) for i in range(2, 12)
    ]
    text = '"😊你好\n' + '"' * 5000
    result = score_messages([("old", "\\" * 4000), ("latest", "Mia")], text)
    payload = json.loads(result[1]["content"])
    assert payload == {
        "context": [
            {"role": "user", "content": "latest"},
            {"role": "assistant", "content": "Mia"},
        ],
        "transcript": text,
    }
    assert (
        len(SCORE_PROMPT.encode()) + len(result[1]["content"].encode()) + 64 <= BUDGET
    )
    room = (
        BUDGET
        - len(SCORE_PROMPT.encode())
        - len(encode({"context": [], "transcript": ""}))
        - 64
    )
    assert len(score_messages([], "x" * room)) == 2
    with pytest.raises(CloudError, match="录音转写过长"):
        score_messages([], "x" * (room + 1))
    with pytest.raises(CloudError, match="没有可发送"):
        score_messages([], " \n ")


def test_accept_complete_json_and_fenced_report() -> None:
    raw = encode(NORMAL)
    for answer in (
        raw,
        " \ufeff ```JSON\r\n" + raw + "\r\n``` ",
        "```\n" + raw + "\n```",
    ):
        assert parse_report(answer, TEXT) == NORMAL


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "{}",
        "[]",
        "null",
        "```js\n" + encode(NORMAL) + "\n```",
        "extra " + encode(NORMAL),
        encode(NORMAL) * 2,
        "```json\n" + encode(NORMAL),
        "```json\n" + encode(NORMAL) + "\n```extra",
        encode(NORMAL)[:-1],
        '{"grammar":{"score":1,"reason":"ok"},"invalid":NaN}',
        '{"grammar":{"score":0,"score":20,"reason":"ok"}}',
    ],
)
def test_reject_malformed_reports_without_exposing_raw_response(bad: str) -> None:
    with pytest.raises(CloudError) as caught:
        parse_report(bad, TEXT)
    assert str(caught.value) == INVALID_REPORT


@pytest.mark.parametrize("bad", ["90", 101, -1, 3.5, 90.0, True, False, [], {}])
def test_zero_score_and_invalid_dimension_remain_distinct(bad: object) -> None:
    report = parse_report(
        encode(
            {
                **NORMAL,
                "grammar": {"score": 0, "reason": " 有误 "},
                "structure": {"score": bad, "reason": " 清楚 "},
                "issues": [ISSUE, {"quote": "I went", "explanation": "wrong"}, 4],
                "pronunciation": 100,
            }
        ),
        TEXT,
    )
    assert report["grammar"] == {"score": 0, "reason": "有误"}
    assert report["structure"] == {
        "score": None,
        "reason": "评测失败，请重试",
        "invalid": True,
    }
    assert report["issues"] == [ISSUE] and report["partial"] and report["badIssues"]
    assert "pronunciation" not in report


def test_no_sample_reason_and_missing_fields() -> None:
    insufficient = {"score": None, "reason": "样本不足。"}
    raw = {
        "grammar": insufficient,
        "structure": insufficient,
        "issues": [],
        "rewrite": "",
    }
    assert parse_report(encode(raw), TEXT) == raw
    for invalid in (
        {"score": 0, "reason": " "},
        {"reason": "只有原因"},
        {"score": 0},
        None,
    ):
        result = parse_report(encode({**raw, "grammar": invalid}), TEXT)
        assert result["partial"] and result["grammar"]["invalid"]
        assert result["structure"] == insufficient
    assert parse_report(encode({**NORMAL, "rewrite": ""}), TEXT)["partial"]
    assert parse_report(encode({**NORMAL, "issues": None}), TEXT)["badIssues"]


def test_merge_retries_keeps_successful_fields() -> None:
    old = parse_report(
        encode({**NORMAL, "grammar": {"score": 0, "reason": "有误"}, "structure": {}}),
        TEXT,
    )
    new = parse_report(encode({**NORMAL, "issues": [], "rewrite": ""}), TEXT)
    merged = merge_scores(old, new, language=True)
    assert (
        merged["grammar"]["score"] == 0 and merged["structure"] == NORMAL["structure"]
    )
    assert merged["issues"] == [ISSUE] and merged["rewrite"] == NORMAL["rewrite"]
    assert not merged["partial"] and not merged["badIssues"]
    assert new["issues"] == [] and old["structure"]["invalid"]
    assert merge_scores(
        {"accuracy": 0, "fluency": None},
        {"accuracy": 42, "fluency": 82},
        language=False,
    ) == {"accuracy": 0, "fluency": 82}


class Service:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.responses: list[str | CloudError] = []

    async def read_deepseek(self) -> str:
        return "mock-key"

    async def request(
        self,
        endpoint: Endpoint,
        authorization: str,
        body: bytes,
        *,
        consume: Consume | None = None,
    ) -> bytes:
        assert endpoint is Endpoint.CHAT and authorization == "Bearer mock-key"
        assert consume is None
        self.bodies.append(json.loads(body))
        response = self.responses.pop(0)
        if isinstance(response, CloudError):
            raise response
        return encode(
            {"choices": [{"finish_reason": "stop", "message": {"content": response}}]}
        ).encode()


def test_scoring_and_translation_do_not_retry_or_send_chat() -> None:
    async def exercise() -> None:
        service = Service()
        client = DeepSeek(service, service.request)
        service.responses = [
            CloudError("DeepSeek 请求超时，请检查网络后重试。"),
            encode(NORMAL),
            CloudError("翻译失败"),
            "  很好！ ",
        ]
        with pytest.raises(CloudError, match="超时"):
            await analyze(client, [], TEXT)
        assert len(service.bodies) == 1
        assert await analyze(client, [], TEXT) == NORMAL
        with pytest.raises(CloudError, match="翻译失败"):
            await translate(client, "Pretty good!")
        assert len(service.bodies) == 3
        assert await translate(client, "Pretty good!") == "很好！"
        first, second, third, fourth = service.bodies
        assert first == second and third == fourth
        assert all(
            not request["stream"] and request["max_tokens"] == 2048
            for request in service.bodies
        )
        assert first["temperature"] == 0.2 and "response_format" not in first
        assert first["messages"] == score_messages([], TEXT)
        assert "temperature" not in third
        assert third["messages"] == [
            {"role": "system", "content": TRANSLATE_PROMPT},
            {"role": "user", "content": "Pretty good!"},
        ]

    asyncio.run(exercise())
