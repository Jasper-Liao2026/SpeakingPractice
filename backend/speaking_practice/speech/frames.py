"""每个模型只执行一个请求。编号防止重复终态流入下一个请求。"""

from struct import Struct

HEAD = Struct("<II")  # 请求编号、小端正文长度（最高位表示累计转写）
PARTIAL = 1 << 31
MAX_FRAME = 32 << 20


def frame(request: int, data: bytes, partial: bool = False) -> bytes:
    if len(data) > MAX_FRAME:
        raise ValueError("模型帧过长")
    return HEAD.pack(request, len(data) | (PARTIAL if partial else 0)) + data
