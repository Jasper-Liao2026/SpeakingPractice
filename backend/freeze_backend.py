"""在独立的 onedir 目录中冻结业务入口和三个模型进程。"""

import json
import platform
import shutil
import subprocess
import sys
from importlib.metadata import distribution, version
from pathlib import Path

from freeze_speech import BASELINE, ROOT, digest

DIST = ROOT / "dist/sp-backend"


def stage_models(target: Path) -> None:
    baseline = json.loads(BASELINE.read_text(encoding="utf-8-sig"))
    for item in baseline["files"]:
        path = Path(item["path"])
        if path.parts[:2] != ("src-tauri", "speech") or ".." in path.parts:
            continue
        name = path.relative_to("src-tauri/speech")
        if name.parts[0] not in {"licenses", "espeak-ng-data"} and not (
            len(name.parts) == 1 and name.suffix in {".onnx", ".txt", ".bin"}
        ):
            continue
        if name == Path("licenses/Node.txt"):
            continue
        source = ROOT.parent / path
        if digest(source) != item["sha256"].lower():
            raise ValueError(f"语音资源与基线不符 {name}")
        dest = target / "speech" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if name == Path("licenses/Sources.txt"):
            lines = source.read_text(encoding="utf-8-sig").splitlines()
            sources = [line for line in lines if not line.startswith("Node.js ")]
            sources.extend(
                [
                    f"CPython {platform.python_version()} https://www.python.org/downloads/source/",
                    f"NumPy {version('numpy')} https://github.com/numpy/numpy",
                    f"PyInstaller {version('pyinstaller')} https://github.com/pyinstaller/pyinstaller",
                ]
            )
            dest.write_text("\n".join(sources) + "\n", encoding="utf-8")
        else:
            shutil.copyfile(source, dest)

    licenses = target / "speech/licenses"
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", licenses / "Python.txt")
    for package, filename in (("numpy", "LICENSE.txt"), ("pyinstaller", "COPYING.txt")):
        dist = distribution(package)
        (license_path,) = (
            p for p in dist.files or [] if p.name == filename and ".dist-info" in str(p)
        )
        shutil.copyfile(
            Path(str(dist.locate_file(license_path))), licenses / f"{package}.txt"
        )


def package() -> None:
    if (
        sys.platform != "win32"
        or sys.version_info[:2] != (3, 12)
        or sys.maxsize < 2**32
    ):
        raise RuntimeError("候选包需要 Windows x64 CPython 3.12")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--log-level",
            "WARN",
            "--name",
            DIST.name,
            "--specpath",
            "build",
            "--onedir",
            "--console",
            "--noupx",
            "--collect-binaries",
            "sherpa_onnx",
            "--add-data",
            str(ROOT / "speaking_practice/cloud_errors.json") + ":speaking_practice",
            "frozen.py",
        ],
        cwd=ROOT,
        check=True,
    )
    stage_models(DIST)
    files = {
        p.relative_to(DIST).as_posix(): digest(p)
        for p in sorted(DIST.rglob("*"))
        if p.is_file()
    }
    if any(
        Path(name).suffix.lower() in {".node", ".cjs", ".js"}
        or Path(name).name.lower() == "node.exe"
        for name in files
    ):
        raise ValueError("暂存目录混入旧版资源")
    manifest = {
        "python": platform.python_version(),
        "sherpa-onnx": version("sherpa-onnx"),
        "numpy": version("numpy"),
        "pyinstaller": version("pyinstaller"),
        "files": files,
    }
    (DIST / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    print(f"{len(files)} files in {DIST}")


if __name__ == "__main__":
    package()
