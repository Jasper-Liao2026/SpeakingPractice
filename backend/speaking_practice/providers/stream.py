"""逐行解析 DeepSeek SSE。有效文本先交给界面，分句回调随后独立投递。"""

import json
import re
from collections.abc import Awaitable, Callable

from .http import CloudError

type Emit = Callable[[str], Awaitable[None]]
BROKEN = "Mia 的回复中断，内容未完成。请重试回复。"
MAX_EVENT = 64 << 10
MAX_ANSWER = 128 << 10
# 每个控制字符在宿主管道中最多编码成六个 ASCII 字节。预留头部与回复 ID。
MAX_DELTA_CHARS = 8192
_END = re.compile(r"[.!?。！？\n]")
_SUFFIX = re.compile(r'[!?."”’)]*')
_INITIALS = re.compile(r"[A-Za-z](?:\.[A-Za-z])*")
_TITLES = {"mr", "mrs", "ms", "dr", "prof", "st", "jr", "sr", "vs", "e.g", "i.e", "etc"}


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def parse_json(data: bytes | str) -> object:
    """按 UTF-8 严格解析，拒绝歧义字段、非有限数和孤立代理字符。"""
    try:
        if isinstance(data, bytes):
            data = data.decode()
        result = json.loads(data, object_pairs_hook=_unique)
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        return result
    except (ValueError, RecursionError):
        raise ValueError("响应格式异常") from None


def _period(text: str, index: int) -> bool:
    after = text[index + 1 : index + 2]
    if after == "." or (after.isascii() and after.isalpha()):
        return False
    words = text[:index].rsplit(None, 1)
    token = words[-1].lstrip('"“(') if words else ""
    if token.lower() in _TITLES or _INITIALS.fullmatch(token):
        return False
    # 数字后的点可能是跨 delta 的小数点。待下一个字符到来再判定。
    digit = token[-1:]
    return not (
        digit.isascii()
        and digit.isdigit()
        and (not after or (after.isascii() and after.isdigit()))
    )


class Stream:
    def __init__(self, delta: Emit, sentence: Emit):
        self._delta = delta
        self._sentence = sentence
        self._line = bytearray()
        self._data = bytearray()
        self._answer: list[str] = []
        self._size = 0
        self._tail = ""
        self._cursor = 0
        self.complete = False

    async def push(self, chunk: bytes) -> None:
        start = 0
        while start < len(chunk) and not self.complete:
            end = chunk.find(b"\n", start)
            size = (len(chunk) if end < 0 else end) - start
            if len(self._line) + size > MAX_EVENT:
                raise CloudError(BROKEN)
            self._line.extend(chunk[start : start + size])
            if end < 0:
                return
            start = end + 1
            try:
                line = self._line.decode().removesuffix("\r")
            except UnicodeDecodeError:
                raise CloudError(BROKEN) from None
            self._line.clear()
            if line.startswith("data:"):
                field = line[5:].lstrip().encode()
                if len(self._data) + len(field) + 1 > MAX_EVENT:
                    raise CloudError(BROKEN)
                self._data.extend(field)
                self._data.append(10)
            elif not line and self._data:
                await self._event()
                self._data.clear()

    async def _event(self) -> None:
        try:
            value = parse_json(bytes(self._data))
        except ValueError:
            raise CloudError(BROKEN) from None
        if not isinstance(value, dict) or "error" in value:
            raise CloudError(BROKEN)
        choices = value.get("choices")
        if choices == []:
            return
        if not isinstance(choices, list) or not isinstance(choices[0], dict):
            raise CloudError(BROKEN)
        choice = choices[0]
        reason = choice.get("finish_reason")
        if reason not in (None, "stop"):
            raise CloudError(BROKEN)
        delta = choice.get("delta", {})
        if not isinstance(delta, dict):
            raise CloudError(BROKEN)
        content = delta.get("content")
        if content is not None and not isinstance(content, str):
            raise CloudError(BROKEN)
        if content:
            self._size += len(content.encode())
            if self._size > MAX_ANSWER:
                raise CloudError(BROKEN)
            self._answer.append(content)
            for start in range(0, len(content), MAX_DELTA_CHARS):
                await self._delta(content[start : start + MAX_DELTA_CHARS])
            self._tail += content
            await self._split()
        if reason == "stop":
            if any(c.isalnum() for c in self._tail):
                await self._sentence(self._tail.strip())
            self.complete = True

    async def _split(self) -> None:
        # 只回看上个增量末尾尚未判定的点，避免反复扫描长尾句。
        text = self._tail
        start = 0
        for mark in _END.finditer(text, self._cursor):
            pos = mark.start()
            if pos < start:
                continue
            if mark[0] == "." and not _period(text[start:], pos - start):
                continue
            suffix = _SUFFIX.match(text, pos + 1)
            assert suffix is not None
            part = text[start : suffix.end()].strip()
            start = suffix.end()
            if any(c.isalnum() for c in part):
                await self._sentence(part)
        self._tail = text[start:]
        self._cursor = len(self._tail) - int(self._tail.endswith("."))

    def finish(self) -> str:
        text = "".join(self._answer).strip()
        if not self.complete or not any(c.isalnum() for c in text):
            raise CloudError(BROKEN)
        return text
