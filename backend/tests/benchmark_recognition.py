"""T017 同机交替对照实际 Node 与冻结 Python 语音进程，不访问应用或用户数据。"""

import argparse
import asyncio
import ctypes
import hashlib
import json
import platform
import sys
import winreg
from ctypes import wintypes
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any
from unittest.mock import patch

from compare_speech import ROOT, SAMPLES, Node, elapsed, recording

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from freeze_speech import BASELINE, digest
from speaking_practice.speech import Speech, service
from speaking_practice.speech.wav import validate_wav

BUNDLE = ROOT.parent / "target/t016/release/backend"
EXE = BUNDLE / "sp-backend.exe"
Row = dict[str, Any]


def peak_bytes(pid: int) -> int:
    """各进程自创建以来的峰值工作集，不把两个峰值相加。"""

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("page_faults", wintypes.DWORD),
            ("peak_working_set", ctypes.c_size_t),
            ("remaining", ctypes.c_size_t * 7),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    query = kernel.K32GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        if not query(handle, ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return counters.peak_working_set
    finally:
        kernel.CloseHandle(handle)


def environment() -> Row:
    base = json.loads(BASELINE.read_text(encoding="utf-8-sig"))
    manifest = json.loads((BUNDLE / "manifest.json").read_text())
    if (
        b"candidate-test-1"
        not in (BUNDLE.parent / "speaking-practice.exe").read_bytes()
    ):
        raise ValueError("缺少候选宿主")
    for item in base["files"]:
        name = item["path"].removeprefix("src-tauri/speech/")
        if name == item["path"] or name.startswith("licenses/"):
            continue
        expected = item["sha256"].lower()
        if digest(ROOT / name) != expected:
            raise ValueError(f"原版资源与 T001 不符 {name}")
        if (
            name.endswith((".onnx", ".bin", ".txt"))
            and "/" not in name
            and digest(BUNDLE / "speech" / name) != expected
        ):
            raise ValueError(f"候选模型与 T001 不符 {name}")
    for name, expected in manifest["files"].items():
        if digest(BUNDLE / name) != expected:
            raise ValueError(f"候选文件与清单不符 {name}")
    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
    ) as key:
        cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    return {
        "os": platform.version(),
        "cpu": cpu,
        "node": base["node"],
        "python": manifest["python"],
        "sherpa": manifest["sherpa-onnx"],
        "nodeSha256": digest(ROOT / "node.exe"),
        "pythonSha256": manifest["files"][EXE.name],
        "manifestSha256": digest(BUNDLE / "manifest.json"),
        "limits": base["limits"],
    }


async def samples() -> dict[int, bytes]:
    generator = Node()
    try:
        a, b = [await generator.infer("tts", text.encode(), []) for text in SAMPLES]
        for wav in (a, b):
            validate_wav(wav, 24000)
        return {10: recording(10, (0, a)), 60: recording(60, (0, a), (29, b), (-1, a))}
    finally:
        await generator.close()


async def measure(engine: Node | Speech, wav: bytes, separate: bool) -> Row:
    parts: list[str] = []

    async def progress(text: str) -> None:
        parts.append(text)

    vad: int | None = None
    start = perf_counter()
    if isinstance(engine, Node):
        if await engine.infer("vad", wav, []) != b"\1":
            raise ValueError("原版未检出人声")
        vad = elapsed(start)
        text = (await engine.infer("asr", wav, parts)).decode()
        processes = engine.workers
    else:
        if separate:
            if not await engine.detect(wav):
                raise ValueError("候选未检出人声")
            vad = elapsed(start)
        result = await engine.recognize(wav, progress)
        if result is None:
            raise ValueError("候选转写错误地返回静音")
        text = result
        processes = {s.mode: s.process for s in (engine._vad, engine._asr) if s.process}
    total = elapsed(start)
    return {
        "ms": total,
        "vadMs": vad,
        "text": text,
        "partials": parts,
        "peakBytes": {name: peak_bytes(p.pid) for name, p in processes.items()},
    }


def normalize(s: str) -> str:
    return "".join(c for c in s.lower() if c.isalnum())


async def series(seconds: int, wav: bytes, limits: Row, separate: bool) -> list[Row]:
    expected = [SAMPLES[0]] if seconds == 10 else [*SAMPLES, SAMPLES[0]]
    rows: list[Row] = []
    engines: dict[str, Node | Speech] = {}
    try:
        for i in range(limits["cold"] + limits["warm"]):
            cold = i < limits["cold"]
            if cold:
                for engine in engines.values():
                    await engine.close()
                engines = {"node": Node(), "python": Speech(BUNDLE / "speech")}
            order = list(engines)
            if i % 2:
                order.reverse()
            pair = {name: await measure(engines[name], wav, separate) for name in order}
            for field in ("text", "partials"):
                if pair["node"][field] != pair["python"][field]:
                    raise ValueError("转写或进度不一致")
            text = pair["node"]["text"]
            parts = pair["node"]["partials"]

            if (
                normalize(text) != normalize(" ".join(expected))
                or len(parts) != len(expected) - 1
                or any(not text.startswith(part + " ") for part in parts)
            ):
                raise ValueError("未识别出预期样本")
            rows.append({"cold": cold, "order": order, **pair})
            print(seconds, i, pair["node"]["ms"], pair["python"]["ms"], flush=True)
    finally:
        for engine in engines.values():
            await engine.close()
    return rows


def summarize(rows: list[Row], limits: Row, seconds: int) -> Row:
    result = {}
    for label, cold in (("cold", True), ("warm", False)):
        group = [row for row in rows if row["cold"] == cold]
        if len(group) != limits[label]:
            raise ValueError("轮次不足")
        summary: Row = {}
        for name in ("node", "python"):
            values = [row[name]["ms"] for row in group]
            summary[name] = {"medianMs": median(values), "maxMs": max(values)}
        if seconds == 10:
            before = summary["node"]["medianMs"]
            limit = before + max(limits["absoluteMs"], before * limits["relative"])
            summary.update(
                limitMs=limit, withinLimit=summary["python"]["medianMs"] <= limit
            )
        result[label] = summary
    return result


async def run(separate: bool) -> Row:
    info = environment()
    report: Row = {"environment": info, "separateVad": separate, "cases": []}
    with patch.object(service, "_command", lambda mode: [str(EXE), "--worker", mode]):
        for seconds, wav in (await samples()).items():
            rows = await series(seconds, wav, info["limits"], separate)
            summary = summarize(rows, info["limits"], seconds)
            report["cases"].append(
                {
                    "seconds": seconds,
                    "wavSha256": hashlib.sha256(wav).hexdigest(),
                    "summary": summary,
                    "runs": rows,
                }
            )
            print(summary)
        # 旧冻结程序也能识别有声样本，必须再核对合并路径的静音终态。
        if not separate:
            check = Speech(BUNDLE / "speech")
            try:
                if (
                    await check.recognize(recording(10)) is not None
                    or check._vad.process
                ):
                    raise ValueError("合并识别未正确处理静音")
            finally:
                await check.close()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--separate", action="store_true", help="重放 T016 单独检测后再转写的顺序"
    )
    args = parser.parse_args()
    data = asyncio.run(run(args.separate))
    args.output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
