"""仅供候选包使用。宿主控制启动模式，工作进程不得再创建宿主。"""

import os
import sys
from pathlib import Path


def main(args: list[str]) -> None:
    if not getattr(sys, "frozen", False):
        raise ValueError
    if len(args) == 2 and args[0] == "--worker" and args[1] in {"asr", "tts", "vad"}:
        from speaking_practice.speech.worker import serve

        os.chdir(Path(sys.executable).parent / "speech")
        serve(args[1])
        return
    from speaking_practice.server import Runtime, run

    if args == ["--serve"]:
        mode = Runtime.INSTALLED
    elif args == ["--isolated-test"]:
        mode = Runtime.ISOLATED
    else:
        raise ValueError
    run(sys.stdin.buffer, sys.stdout.buffer, runtime=mode)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:  # noqa: BLE001 不输出请求或模型异常正文。
        # 标准输出只允许协议帧，启动失败和推理异常均由宿主给出固定提示。
        sys.exit(2)
