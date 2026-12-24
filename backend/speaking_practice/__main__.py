"""开发宿主以 python -I -B -S <绝对路径>/__main__.py 启动隔离后端。"""

import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaking_practice.server import run

if __name__ == "__main__":
    try:
        run(
            sys.stdin.buffer,
            sys.stdout.buffer,
            fixture_speech=sys.argv[1:] == ["--fixture-speech"],
        )
    except (EOFError, OSError, ValueError, RecursionError, ExceptionGroup):
        # 连接出现不可恢复的错误，让宿主唤醒本代全部等待者。
        sys.exit(2)
