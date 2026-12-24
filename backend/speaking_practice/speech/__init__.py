"""语音模型只在子进程内加载。"""

from .service import Speech, SpeechError

__all__ = ["Speech", "SpeechError"]
