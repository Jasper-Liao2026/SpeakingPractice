"""从 WiX 解包结果核对安装路径和字节。可选在隔离窗口实测解出的文件。"""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from freeze_backend import DIST, ROOT, digest

TARGET = ROOT.parent / "src-tauri/target/t016/release"
CONFIG = ROOT.parent / "src-tauri/tauri.candidate.conf.json"
WIX = "{http://schemas.microsoft.com/wix/2006/wi}"


def check(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def payload(xml: Path, version: str, upgrade: str) -> dict[str, Path]:
    product = ET.parse(xml).find(f"{WIX}Product")
    if product is None:
        raise ValueError("缺少产品信息")
    check(product.get("Name") == "SpeakingPractice", "产品名称不符")
    check(product.get("Version") == version, "产品版本不符")
    check(
        product.get("UpgradeCode", "").strip("{}").lower() == upgrade.lower(),
        "升级标识不符",
    )
    check(product.find(f"{WIX}Package[@Platform='x64']") is not None, "架构不符")
    install = product.find(f".//{WIX}Directory[@Id='INSTALLDIR']")
    if install is None:
        raise ValueError("缺少安装目录")
    files = {}

    def visit(directory: ET.Element, prefix: str) -> None:
        for entry in directory.findall(f"{WIX}Component/{WIX}File"):
            name = prefix + entry.attrib["Name"]
            check(name not in files, "重复安装路径")
            source = Path(entry.attrib["Source"]).resolve()
            check(
                source.parent == (xml.parent / "payload/File").resolve(), "异常解包目录"
            )
            files[name] = source
        for folder in directory.findall(f"{WIX}Directory"):
            visit(folder, prefix + folder.attrib["Name"] + "/")

    visit(install, "")
    check(len(files) == len(product.findall(f".//{WIX}File")), "存在安装目录外的文件")
    return files


def verify(window: bool) -> None:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    version = config["version"]
    upgrade = config["bundle"]["windows"]["wix"]["upgradeCode"]
    msi = TARGET / f"bundle/msi/SpeakingPractice_{version}_x64_zh-CN.msi"
    dark = Path(os.environ["LOCALAPPDATA"]) / "tauri/WixTools-3.14.1/dark.exe"
    manifest = DIST / "manifest.json"
    hashes = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    expected = {"backend/" + name: value for name, value in hashes.items()}
    expected["backend/manifest.json"] = digest(manifest)
    expected["WebView2Loader.dll"] = digest(TARGET / "WebView2Loader.dll")
    host = "speaking-practice.exe"
    with TemporaryDirectory(prefix="SP-MSI-") as temp:
        root = Path(temp)
        xml = root / "product.wxs"
        # WiX 对内建对话框的反编译提示不影响 File 表，命令失败仍中止。
        subprocess.run(
            [dark, "-nologo", "-sw1059", msi, "-x", root / "payload", "-o", xml],
            check=True,
        )
        files = payload(xml, version, upgrade)
        check(files.keys() == set(expected) | {host}, "MSI 文件与暂存清单不一致")
        # Tauri 在封装时会为宿主临时写入 MSI 类型标记，封装后恢复原 exe。
        binary = files[host].read_bytes()
        original = (TARGET / host).read_bytes()
        marker = b"__TAURI_BUNDLE_TYPE_VAR_UNK"
        check(
            original.count(marker) == 1
            and binary == original.replace(marker, b"__TAURI_BUNDLE_TYPE_VAR_MSI"),
            "MSI 宿主与本次构建不符",
        )
        check(
            b"candidate-test-1" in binary and b"candidate-1" in binary, "不是候选宿主"
        )
        check(
            b"chat.sqlite3" not in binary and b"speech-worker.cjs" not in binary,
            "旧版业务混入宿主",
        )
        for name, sha in expected.items():
            check(
                not Path(name).is_absolute() and ".." not in Path(name).parts,
                "非法安装路径",
            )
            check(
                Path(name).suffix.lower() not in {".js", ".cjs", ".node", ".exe"}
                or name == "backend/sp-backend.exe",
                "意外运行文件",
            )
            check(digest(files[name]) == sha, f"内容不符 {name}")
        checksum = digest(msi)
        expected[host] = digest(files[host])
        msi.with_suffix(".files.json").write_text(
            json.dumps({"msi": checksum, "files": expected}, indent=2), encoding="utf-8"
        )
        print(
            f"{msi.name} {msi.stat().st_size} bytes, {len(files)} files, SHA256 {checksum}",
            flush=True,
        )
        if window:
            folder = root / "中文 安装路径"
            for name, source in files.items():
                dest = folder / name
                dest.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(source, dest)
            subprocess.run(
                ["node", "scripts/check-python-host.cjs", "--candidate", folder / host],
                cwd=ROOT.parent,
                check=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--window", action="store_true", help="用 MSI 内的程序启动临时隔离窗口"
    )
    verify(parser.parse_args().window)
