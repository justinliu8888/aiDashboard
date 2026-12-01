"""第三批主链实跑暴露的 **D9：陈旧写锁把草稿永久锁死** 的回归断言。

现场（第三批主链第 9 次实跑 final9，第 19 步f）：驱动在开发期改了后端代码，
uvicorn ``--reload`` 重启了服务 —— **持锁的那一轮被进程带走，锁行留在库里**。
之后这份草稿的每一次撤销 / 保存都是：

    HTTP 409：这个草稿正在被另一个窗口修改，请先在那边停止或等它结束。

锁是「谁在改这份草稿」的互斥，**不是**永久封条：持有者那一轮早就结束了
（进程没了），锁就该被回收 —— 否则这份草稿再也动不了。

判据（都要「那一轮确实不在了」才回收）：

* 任务**已结束**（FAILED / ROLLED_BACK）→ 回收；
* 任务还在 RUNNING / STOPPING，但锁**超时**（15 分钟）→ 回收；
* 任务**没有记录**（进程死在登记之前）→ 按更短的时限（5 分钟）回收；
* **STOPPED 不回收** —— 契约 0002 §7.1：被停掉的那一轮不放锁，用户要先
  选「继续 / 撤销」。

纪律：只用 ``tmp_path`` 里的临时 SQLite，**绝不碰** ``backend/data/haewu.db``。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.services.draft_workspace import (
    DraftLocked,
    DraftWorkspace,
    _STALE_LOCK_SECONDS,
    _STALE_ORPHAN_LOCK_SECONDS,
)
from app.storage.sqlite_store import SqliteSessionRepository


@pytest.fixture()
def workspace(tmp_path):
    repo = SqliteSessionRepository(tmp_path / "drafts.db")
    return DraftWorkspace(repository=repo)


def _draft(workspace: DraftWorkspace, draft_id: str = "d1") -> None:
    workspace.create_draft(
        draft_id, session_id="s1", name="报表草稿", definition={"v": 0}
    )


def _owner(message_id: str = "msg_1") -> str:
    """锁持有者标识（与 ``app/routers/agent.py`` 的规则一致）。"""
    return f"chat:s1:{message_id}"


def _task_id(message_id: str = "msg_1") -> str:
    return f"task_{message_id}"


def _age_lock(workspace: DraftWorkspace, draft_id: str, seconds: float) -> None:
    """把锁的取得时间往前挪（模拟「拿了很久」）。"""
    moment = (datetime.now() - timedelta(seconds=seconds)).isoformat(
        timespec="seconds"
    )
    workspace.adapter.connection.execute(
        "UPDATE draft_locks SET acquired_at = ? WHERE draft_id = ?",
        (moment, draft_id),
    )
    workspace.adapter.connection.commit()


# --------------------------------------------------------------------------
# 活着的锁：照旧挡住
# --------------------------------------------------------------------------


def test_live_lock_from_a_running_turn_still_blocks(workspace):
    """持锁那一轮**还在跑** → 照旧 409（这一条不能被回收逻辑放松）。"""
    _draft(workspace)
    workspace.begin_task(
        "d1", task_id=_task_id(), operation_id="msg_1", checkpoint={}
    )
    assert workspace.acquire("d1", _owner()) is True
    with pytest.raises(DraftLocked):
        workspace.require_unlocked("d1")
    # 别的持有者也拿不到锁。
    assert workspace.acquire("d1", _owner("msg_2")) is False


def test_stopped_turn_keeps_its_lock(workspace):
    """**STOPPED 不回收**：契约 0002 §7.1 —— 用户要先选「继续 / 撤销」。"""
    _draft(workspace)
    workspace.begin_task(
        "d1", task_id=_task_id(), operation_id="msg_1", checkpoint={}
    )
    workspace.adapter.update_task_state(_task_id(), "STOPPED")
    assert workspace.acquire("d1", _owner()) is True
    _age_lock(workspace, "d1", _STALE_LOCK_SECONDS * 4)
    with pytest.raises(DraftLocked):
        workspace.require_unlocked("d1")


# --------------------------------------------------------------------------
# 陈旧的锁：回收
# --------------------------------------------------------------------------


def test_lock_of_a_finished_turn_is_reclaimed(workspace):
    """持锁那一轮**已经结束**（进程被杀 / 崩了，没能放锁）→ 回收。"""
    _draft(workspace)
    workspace.begin_task(
        "d1", task_id=_task_id(), operation_id="msg_1", checkpoint={}
    )
    workspace.adapter.update_task_state(_task_id(), "FAILED")
    assert workspace.acquire("d1", _owner()) is True
    # 写动作不再被挡。
    workspace.require_unlocked("d1")
    assert workspace.lock_owner("d1") is None


def test_stale_running_lock_is_reclaimed_after_the_timeout(workspace):
    """进程死在**任务进行中**：任务行永远停在 RUNNING → 超时后回收。"""
    _draft(workspace)
    workspace.begin_task(
        "d1", task_id=_task_id(), operation_id="msg_1", checkpoint={}
    )
    assert workspace.acquire("d1", _owner()) is True
    # 还没超时：照旧挡住。
    _age_lock(workspace, "d1", _STALE_LOCK_SECONDS - 60)
    with pytest.raises(DraftLocked):
        workspace.require_unlocked("d1")
    # 超时了：回收。
    _age_lock(workspace, "d1", _STALE_LOCK_SECONDS + 60)
    workspace.require_unlocked("d1")
    assert workspace.lock_owner("d1") is None


def test_orphan_lock_without_a_task_row_is_reclaimed(workspace):
    """进程死在**登记任务之前**：没有任务记录 → 按更短的时限回收。"""
    _draft(workspace)
    assert workspace.acquire("d1", _owner()) is True
    _age_lock(workspace, "d1", _STALE_ORPHAN_LOCK_SECONDS + 60)
    workspace.require_unlocked("d1")
    assert workspace.lock_owner("d1") is None


def test_acquire_takes_over_a_stale_lock(workspace):
    """新的一轮**拿得到**被落下的锁（否则第一件事就 409）。"""
    _draft(workspace)
    workspace.begin_task(
        "d1", task_id=_task_id(), operation_id="msg_1", checkpoint={}
    )
    workspace.adapter.update_task_state(_task_id(), "FAILED")
    assert workspace.acquire("d1", _owner()) is True
    assert workspace.acquire("d1", _owner("msg_2")) is True
    assert workspace.lock_owner("d1") == _owner("msg_2")
