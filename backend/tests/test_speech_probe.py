from pathlib import Path

import pytest

from speaking_practice.speech.probe import SAMPLE, probe


@pytest.mark.skipif(
    not (Path(__file__).resolve().parents[2] / "src-tauri/speech").is_dir(),
    reason="需先准备原版模型",
)
def test_offline_round_trip() -> None:
    result = probe()
    assert result["sherpa"] == "1.12.36"
    assert result["ttsHz"] == 24_000
    assert result["silenceSegments"] == 0
    assert result["speechSegments"] == 1
    assert result["inputFrames"] == 160_000
    assert result["inputHz"] == 16_000
    assert SAMPLE[:-1].lower() in str(result["transcript"]).lower()
