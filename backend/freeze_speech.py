"""在 backend 下运行。只打包 T002 自检入口和原版模型清单。"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parent
BASELINE = ROOT.parent / "specs/002-python-backend/baseline/environment.json"
DIST = ROOT / "dist/speech-probe"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def package() -> None:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--log-level",
            "WARN",
            "--name",
            "speech-probe",
            "--specpath",
            "build",
            "--onedir",
            "--collect-binaries",
            "sherpa_onnx",
            "speaking_practice/speech/probe.py",
        ],
        cwd=ROOT,
        check=True,
    )
    baseline = json.loads(BASELINE.read_text(encoding="utf-8-sig"))
    for item in baseline["files"]:
        path = Path(item["path"])
        if path.parts[:2] != ("src-tauri", "speech") or ".." in path.parts:
            continue
        name = path.relative_to("src-tauri/speech")
        if name.parts[0] not in {"licenses", "espeak-ng-data"} and name.suffix not in {
            ".onnx",
            ".txt",
            ".bin",
        }:
            continue
        if name == Path("licenses/Node.txt"):
            continue
        source = ROOT.parent / path
        if digest(source) != item["sha256"].lower():
            raise ValueError(f"与原版资源不符 {name}")
        target = DIST / "speech" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    shutil.copyfile(
        Path(sys.base_prefix) / "LICENSE.txt", DIST / "speech/licenses/Python.txt"
    )
    shutil.copyfile(ROOT / "verify-offline.ps1", DIST / "verify-offline.ps1")
    manifest = {
        p.relative_to(DIST).as_posix(): digest(p)
        for p in sorted(DIST.rglob("*"))
        if p.is_file()
    }
    (DIST / "sha256.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def verify() -> None:
    # 限制 PATH，切换工作目录，检查随包 DLL 和相对资源定位。
    with tempfile.TemporaryDirectory(prefix="口语练习 ") as temp:
        copy = Path(temp) / "语音 模型"
        shutil.copytree(DIST, copy)
        env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP")}
        env["PATH"] = str(Path(env["SystemRoot"]) / "System32")

        def run(*args: str) -> tuple[dict[str, object], int]:
            started = perf_counter()
            result = subprocess.run(
                [copy / "speech-probe.exe", *args],
                cwd=temp,
                env=env,
                timeout=105,
                check=True,
                stdout=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return json.loads(result.stdout), round((perf_counter() - started) * 1000)

        _, runtime_ms = run("--runtime")
        report, elapsed_ms = run()
        report["runtimeMs"] = runtime_ms
        report["elapsedMs"] = elapsed_ms
        report["bundleBytes"] = sum(
            p.stat().st_size for p in copy.rglob("*") if p.is_file()
        )
    print(json.dumps(report))


if __name__ == "__main__":
    package()
    verify()
