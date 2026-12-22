"""T002 冻结试验。只使用固定的合成样本，不访问麦克风和聊天目录。"""

import json
import sqlite3
import ssl
import subprocess
import sys
from contextlib import chdir, closing
from pathlib import Path
from time import perf_counter

SAMPLE = "Yesterday I go shopping."


def model_probe(root: Path) -> dict[str, object]:
    import numpy as np
    import sherpa_onnx as sherpa

    from speaking_practice.speech.models import RATE, detect, synthesize, transcribe

    started = perf_counter()
    generated = synthesize(root, SAMPLE)
    synthesized = perf_counter()
    # 与旧版 offline_round_trip 一致，量化为 PCM16，每三帧取首尾两帧。
    pcm = np.floor(np.clip(generated.astype(np.float64), -1, 1) * 32767 + 0.5)
    voice = pcm[: pcm.size // 3 * 3].reshape(-1, 3)[:, ::2].flatten()
    recording = np.zeros(10 * RATE, dtype=np.float32)
    if detect(root, recording):
        raise RuntimeError("静音误判为人声")
    recording[: voice.size] = voice / 32768
    segments = detect(root, recording)
    detected = perf_counter()
    if not segments:
        raise RuntimeError("未检出合成人声")
    transcript = transcribe(root, segments)
    if SAMPLE.rstrip(".").lower() not in transcript.lower():
        raise RuntimeError("转写与固定样本不符")
    return {
        "sherpa": sherpa.__version__,
        "ttsHz": 24000,
        "ttsFrames": generated.size,
        "ttsMs": round((synthesized - started) * 1000),
        "silenceSegments": 0,
        "inputFrames": recording.size,
        "inputHz": RATE,
        "speechSegments": len(segments),
        "transcript": transcript,
        "asrMs": round((perf_counter() - detected) * 1000),
    }


def runtime_check() -> dict[str, str]:
    with closing(sqlite3.connect(":memory:")) as db:
        if db.execute("SELECT json_valid('{}')").fetchone() != (1,):
            raise RuntimeError("SQLite 缺少 JSON 支持")
    if not ssl.create_default_context().get_ca_certs():
        raise RuntimeError("未加载受信任证书")
    return {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version}


def probe() -> dict[str, object]:
    versions = runtime_check()
    cmd = [sys.executable]
    if not getattr(sys, "frozen", False):
        cmd += ["-m", "speaking_practice.speech.probe"]
    child = subprocess.run(
        [*cmd, "--models"],
        capture_output=True,
        check=True,
        timeout=90,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    result: dict[str, object] = json.loads(child.stdout)
    result.update(versions)
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["--models"]:
        if getattr(sys, "frozen", False):
            root = Path(sys.executable).parent / "speech"
        else:
            root = Path(__file__).resolve().parents[3] / "src-tauri" / "speech"
        # 1.12.36 的 Windows 原生绑定无法校验含中文的绝对路径。
        # 仅在独立模型子进程内切到由程序定位的目录，传给绑定的文件名均为 ASCII。
        with chdir(root):
            print(json.dumps(model_probe(Path("."))))
    elif sys.argv[1:] == ["--runtime"]:
        print(json.dumps(runtime_check()))
    else:
        print(json.dumps(probe()))
