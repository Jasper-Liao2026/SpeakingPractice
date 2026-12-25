"""长期模型进程。只读取自己的私有管道，错误统一以进程退出告知主进程。"""

import sys
from pathlib import Path

if not __package__:
    # 开发宿主使用基础解释器和 -I -S，仅加入项目源码和锁定的依赖目录。
    backend = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(backend))
    sys.path.append(str(backend / ".venv/Lib/site-packages"))

from speaking_practice.speech.frames import HEAD, MAX_FRAME, SILENCE, frame


def serve(mode: str) -> None:
    from speaking_practice.speech import models

    # 由父进程确定模型工作目录。避免给 1.12.36 绑定传含中文的绝对路径。
    root = Path(".")
    source, sink = sys.stdin.buffer, sys.stdout.buffer

    def emit(value: bytes, partial: bool = False) -> None:
        sink.write(frame(request, value, partial))
        sink.flush()

    while head := source.read(HEAD.size):
        request, size = HEAD.unpack(head)
        if not 0 < size <= MAX_FRAME:
            raise ValueError
        data = source.read(size)
        if len(data) != size:
            raise EOFError
        if mode == "tts":
            emit(models.synthesize_wav(root, data.decode()))
        elif mode in ("vad", "asr"):
            segments = models.detect(root, models.read_samples(data))
            if mode == "vad":
                emit(bytes([bool(segments)]))
            elif not segments:
                # 预览和旧录音转写共用分段。静音时无需加载 Whisper。
                sink.write(HEAD.pack(request, SILENCE))
                sink.flush()
            else:
                text = models.transcribe(
                    root, segments, lambda s: emit(s.encode(), True)
                )
                emit(text.encode())
        else:
            raise ValueError


if __name__ == "__main__":
    try:
        serve(sys.argv[1])
    except Exception:  # noqa: BLE001 不向管道或日志暴露推理异常正文。
        sys.exit(2)
