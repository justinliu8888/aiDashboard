"""执行编号与写入资格（20261123 后台重构 02 §停止与续跑）。

同一条消息的 ``messageId`` 保持不变；**每次实际执行**由程序分配独立的
执行编号与令牌：任务首次开跑时发一枚（``begin_task``），续跑时换新
（``resume_task``）。本轮入口把令牌绑进请求作用域（ContextVar）；
**保存检查点、写候选、提交草稿、放锁之前**都要核对：
令牌对不上 = 本轮已被更新的执行取代 → 一律不写。

旧执行迟到的模型回包因此不能：
覆盖第二次执行的候选、写检查点、提交草稿，或把新执行的锁放掉。
"""
from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import Any

logger = logging.getLogger(__name__)


class ExecutionSuperseded(RuntimeError):
    """本轮已被更新的执行取代：结果不再写入。"""


class _Execution:
    __slots__ = ("task_id", "token", "no")

    def __init__(self, task_id: str, token: str, no: int) -> None:
        self.task_id = task_id
        self.token = token
        self.no = no


_execution: ContextVar[_Execution | None] = ContextVar(
    "turn_execution", default=None
)


def bind_execution(task_id: str, checkpoint: dict[str, Any] | None) -> None:
    """把本轮的执行令牌绑进请求作用域。"""
    checkpoint = checkpoint or {}
    token = str(checkpoint.get("executionToken") or "")
    if not token:
        # 旧任务没有令牌（历史遗留）：按第 1 次执行处理，不阻塞本轮。
        token = "legacy"
    _execution.set(
        _Execution(task_id=task_id, token=token, no=int(checkpoint.get("executionNo") or 1))
    )


def clear_execution() -> None:
    _execution.set(None)


def current_execution() -> _Execution | None:
    return _execution.get()


def execution_current(message_id: str | None) -> bool:
    """这轮（按 messageId 推导任务）还是不是**当前**那次执行。

    没绑执行上下文（无任务的轻轮次）恒为 True。
    """
    bound = _execution.get()
    if bound is None:
        return True
    if message_id and bound.task_id != f"task_{str(message_id).strip()}":
        # 绑定与本轮消息对不上（不该发生）：按当前处理，不误伤。
        return True
    from app.services.draft_workspace import draft_workspace

    try:
        task = draft_workspace.load_task(bound.task_id)
    except Exception:  # noqa: BLE001 — 读不到任务按当前处理（别误杀正常轮）
        return True
    if task is None:
        return True
    checkpoint = getattr(task, "checkpoint", None) or {}
    token = str(checkpoint.get("executionToken") or "")
    if not token:
        return True
    return token == bound.token


# --------------------------------------------------------------------------
# 期望工作区版本（验收 R01）：接受路径读到权威工作区版本后记在这里，
# 最终事务提交草稿时作为 ``commit_edit`` 的乐观锁期望值 —— 别的窗口
# 在这中间提交了新版本时，本提交抛 DraftRevisionConflict 整体回滚。
# --------------------------------------------------------------------------

_expected_workspace_revision: ContextVar[int | None] = ContextVar(
    "expected_workspace_revision", default=None
)


def set_expected_workspace_revision(revision: int | None) -> None:
    _expected_workspace_revision.set(revision)


def pop_expected_workspace_revision() -> int | None:
    value = _expected_workspace_revision.get()
    _expected_workspace_revision.set(None)
    return value


# --------------------------------------------------------------------------
# 全轮模型调用额度（验收 R06）：主入口（路由/Context Engine）与子执行
# （编辑 ReAct）共用同一份本轮账本 —— 子执行拿到的迭代预算 = 本轮总额
# - 已消耗。路由层在请求入口开户，模型调用处记账，编辑 Agent 取余数。
# --------------------------------------------------------------------------

_round_budget: ContextVar[dict[str, int] | None] = ContextVar(
    "round_model_budget", default=None
)


def open_round_budget(total: int) -> None:
    _round_budget.set({"total": int(total), "used": 0})


def charge_round_budget(cost: int = 1) -> None:
    ledger = _round_budget.get()
    if ledger is not None:
        ledger["used"] = int(ledger.get("used") or 0) + int(cost)


def remaining_round_budget() -> int | None:
    ledger = _round_budget.get()
    if ledger is None:
        return None
    total = int(ledger.get("total") or 0)
    used = int(ledger.get("used") or 0)
    return max(0, total - used)


# --------------------------------------------------------------------------
# 全轮截止时间（验收 R06）：路由入口记本轮开始时刻与截止时刻，
# 子执行在启动前检查剩余时间 —— 主、子共用本轮截止时间。
# --------------------------------------------------------------------------

_round_deadline: ContextVar[float | None] = ContextVar(
    "round_deadline", default=None
)


def open_round_deadline(timeout_seconds: float) -> None:
    import time as _time

    _round_deadline.set(_time.monotonic() + float(timeout_seconds))


def round_deadline_passed() -> bool:
    import time as _time

    deadline = _round_deadline.get()
    if deadline is None:
        return False
    return _time.monotonic() >= deadline


def round_seconds_left() -> float | None:
    import time as _time

    deadline = _round_deadline.get()
    if deadline is None:
        return None
    return max(0.0, deadline - _time.monotonic())
