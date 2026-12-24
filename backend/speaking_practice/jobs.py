"""消息阶段的准入、版本与取消。管道请求和业务任务各有独立生命周期。"""

import asyncio
import json
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from .errors import Rejected
from .providers.http import CloudError
from .providers.vault import VaultError
from .speech.service import NO_ENGLISH, PROBLEM
from .storage.preflight import Record
from .storage.store import Storage, Store


def eligible(row: Record, stage: str, consent: str | None) -> bool:
    assistant = row["role"] == "assistant"
    match stage:
        case "detect":
            return row["voice"] and not row["detected"]
        case "transcribe":
            return row["detected"] and not row["text"]
        case "chat":
            return not assistant and not row["replied"] and bool(row["text"])
        case "analyze":
            report = row["report"]
            return (
                row["voice"]
                and bool(row["text"])
                and (report is None or report.get("partial") is True)
            )
        case "soe":
            scores = row["scores"] or {}
            return (
                row["voice"]
                and row["detected"]
                and consent is not None
                and row["consent"] == consent
                and (scores.get("accuracy") is None or scores.get("fluency") is None)
            )
        case "translate":
            return assistant and row["translation"] is None
        case "synthesize":
            return assistant and not row["audio"]
        case _:
            return False


def _load(db: Store, owner: str, stage: str) -> Record:
    row = db.require(owner)
    if not eligible(row, stage, db.settings()["consent"]):
        raise Rejected
    return row


@dataclass
class Job:
    row: Record
    stage: str
    version: str = field(default_factory=lambda: str(uuid4()))
    task: asyncio.Task[object] | None = None
    invalid: bool = False

    def check(self) -> None:
        # 子调用可能吞掉 CancelledError。写回前还要核对调用者本身的状态。
        caller = asyncio.current_task()
        if caller and caller.cancelling():
            raise asyncio.CancelledError
        if self.invalid:
            raise Rejected


type Work = Callable[[Job], Coroutine[Any, Any, object]]


class Jobs:
    def __init__(self, storage: Storage):
        self.storage = storage
        self.lock = asyncio.Lock()
        self.active: dict[tuple[str, str], Job] = {}

    def _cancel(self, owner: str | None = None, stage: str | None = None) -> None:
        for key, job in list(self.active.items()):
            if (owner is None or key[0] == owner) and (
                stage is None or key[1] == stage
            ):
                del self.active[key]
                job.invalid = True
                if job.task:
                    job.task.cancel()

    async def revoke(self) -> None:
        async with self.lock:
            # 先停止排队中的发送。即使宿主取消等待，存储线程仍可能提交撤权。
            self._cancel(stage="soe")
            await self.storage.run(Store.configure, {"consent": None})

    async def remove(self, owner: str | None) -> None:
        async with self.lock:
            self._cancel(owner)
            await self.storage.run(Store.remove, owner)

    async def authorized(self, job: Job) -> None:
        async with self.lock:
            job.check()
            owner = job.row["id"]
            if self.active.get((owner, "soe")) is not job:
                raise Rejected
            current = await self.storage.run(_load, owner, "soe")
            if current["consent"] != job.row["consent"]:
                raise Rejected

    async def run(self, owner: str, stage: str, work: Work) -> Record:
        key = owner, stage
        async with self.lock:
            if key in self.active:
                raise Rejected
            row = await self.storage.run(_load, owner, stage)
            job = self.active[key] = Job(row, stage)
            job.task = asyncio.create_task(work(job))
        try:
            try:
                value = await job.task
            except asyncio.CancelledError:
                # 业务撤销必须给外层请求一次取消终态。宿主取消则交回协议层。
                current = asyncio.current_task()
                if current and current.cancelling():
                    raise
                raise Rejected from None
            except (Rejected, CloudError, VaultError) as failure:
                if isinstance(failure, CloudError):
                    error = Rejected(CLOUD_CODES.get(str(failure), "cloud_failed"))
                elif isinstance(failure, VaultError):
                    error = Rejected("vault")
                else:
                    error = failure
                async with self.lock:
                    job.check()
                    if error.code in STAGE_ERRORS:
                        await self.storage.run(
                            Store.stage, owner, stage, error=STAGE_ERRORS[error.code]
                        )
                raise error from None
            async with self.lock:
                job.check()
                if self.active.get(key) is not job:
                    raise Rejected
                if stage == "chat":
                    assert isinstance(value, str)
                    return await self.storage.run(
                        Store.reply, owner, job.version, value
                    )
                if stage == "detect" and value is False:
                    # 沿用旧版规则，仅对手动恢复且确认无人声的旧录音执行删除。
                    await self.storage.run(Store.remove, owner)
                    self._cancel(owner)
                    raise Rejected("silent")
                return await self.storage.run(Store.stage, owner, stage, value)
        finally:
            if self.active.get(key) is job:
                del self.active[key]


CLOUD_MESSAGES: dict[str, str] = json.loads(
    Path(__file__).with_name("cloud_errors.json").read_text(encoding="utf-8")
)
CLOUD_CODES = {message: code for code, message in CLOUD_MESSAGES.items()}
STAGE_ERRORS = {
    **CLOUD_MESSAGES,
    "vault": "无法访问 Windows 凭据管理器，请检查系统凭据服务后重试。",
    "missing_deepseek": "请先在设置中保存 DeepSeek 密钥。",
    "missing_soe": "请先保存腾讯云凭据。",
    "speech": PROBLEM,
    "no_english": NO_ENGLISH,
    "audio": "本地音频无法读取，请检查应用数据目录。",
}
