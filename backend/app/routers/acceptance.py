"""第三批**验收专用**的隔离运行状态切换入口。

**这不是产品功能**：它是给验收用的**测试入口**，只对**验收命名空间**里的
草稿开放（定义里带 ``metadata.acceptanceProfile = "batch3_acceptance"``）。

**它改的是什么**：**运行状态** —— 测试载荷与运行参数（异常计数、参数当前
值、某个区域空 / 失败、窗口与质量是否已知）。

**它不改什么**：草稿 id、定义版本、定义内容、已接受规则、撤销历史、
业务撤销单位。切换**不是**一次业务编辑，也**不是**一次可撤销的修改。

**为什么要有它**：第三批要判「同一套规则在不同载荷下重新求值」，
得能在同一份定义上换载荷 —— 否则就只能改定义，而改定义就污染了
「规则没改，只是数据变了」的判据。

**它在哪**：独立的路由前缀 ``/api/acceptance`` + 独立的验收页面
（``/playground/pages/acceptance-state.html``）—— **不进产品工作台**，
不增加面向普通业务用户的测试开关。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.acceptance_simulation_service import (
    ACCEPTANCE_PROFILE,
    default_state,
    is_acceptance_state,
    normalize_state,
)
from app.services.draft_workspace import draft_workspace
from app.services.preview_service import SIMULATION_STATE_KEY
from app.services.session_service import session_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/acceptance", tags=["acceptance"])


class SimulationStateRequest(BaseModel):
    """验收运行状态的写入请求。"""

    #: 目标状态（形状见 ``acceptance_simulation_service.normalize_state``）。
    state: dict[str, Any] = Field(default_factory=dict)
    #: 复位成正常样例（清掉所有切换）。
    reset: bool = False


def _definition_of(draft_id: str) -> dict[str, Any]:
    """草稿当前的定义（只读）。"""
    state = draft_workspace.load_draft(draft_id)
    if state is None:
        raise HTTPException(status_code=404, detail=f"草稿 {draft_id!r} 不存在。")
    payload = state.to_dict() if hasattr(state, "to_dict") else dict(state or {})
    definition = payload.get("definition")
    return definition if isinstance(definition, dict) else {}


def _require_acceptance_draft(draft_id: str) -> dict[str, Any]:
    """只对**验收命名空间**里的草稿开放。"""
    definition = _definition_of(draft_id)
    metadata = definition.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    profile = str(metadata.get("acceptanceProfile") or "")
    if profile != ACCEPTANCE_PROFILE:
        raise HTTPException(
            status_code=403,
            detail=(
                "这个入口只对验收草稿开放（定义的 metadata.acceptanceProfile "
                f"= {ACCEPTANCE_PROFILE!r}）。普通草稿不受影响。"
            ),
        )
    return definition


def _session_id_of(draft_id: str) -> str:
    state = draft_workspace.load_draft(draft_id)
    if state is None:
        raise HTTPException(status_code=404, detail=f"草稿 {draft_id!r} 不存在。")
    payload = state.to_dict() if hasattr(state, "to_dict") else dict(state or {})
    session_id = str(payload.get("sessionId") or "").strip()
    if not session_id:
        raise HTTPException(
            status_code=409, detail="这份草稿还没有绑定会话，先在工作台里打开它。"
        )
    return session_id


def _read_state(session_id: str) -> dict[str, Any]:
    snapshot = session_service.load_snapshot(session_id) or {}
    context = snapshot.get("previewContext")
    context = context if isinstance(context, dict) else {}
    state = context.get(SIMULATION_STATE_KEY)
    return dict(state) if isinstance(state, dict) else {}


def _write_state(session_id: str, state: dict[str, Any]) -> None:
    """把运行状态写进**会话快照的示意上下文**。

    上下文是**落库**的 —— 所以刷新 / 重开都保持住「切到了哪个状态」，
    而草稿定义与撤销历史一个字节都不动。
    """

    def mutate(snapshot: dict[str, Any]) -> dict[str, Any]:
        updated = dict(snapshot)
        context = dict(updated.get("previewContext") or {})
        context[SIMULATION_STATE_KEY] = state
        updated["previewContext"] = context
        return updated

    session_service.update_snapshot(session_id, mutate)


@router.get("/simulation-state/{draft_id}")
def read_simulation_state(draft_id: str) -> dict[str, Any]:
    """读这份草稿当前的验收运行状态。"""
    _require_acceptance_draft(draft_id)
    session_id = _session_id_of(draft_id)
    state = _read_state(session_id)
    return {
        "draftId": draft_id,
        "sessionId": session_id,
        "profile": ACCEPTANCE_PROFILE,
        "state": state,
        "defaultState": default_state(),
    }


@router.post("/simulation-state/{draft_id}")
def write_simulation_state(
    draft_id: str, body: SimulationStateRequest
) -> dict[str, Any]:
    """写入验收运行状态（**只改运行状态**，不改定义、不进撤销历史）。"""
    _require_acceptance_draft(draft_id)
    session_id = _session_id_of(draft_id)
    if body.reset:
        state = default_state()
    else:
        raw = body.state if isinstance(body.state, dict) else {}
        if not is_acceptance_state(raw):
            raise HTTPException(
                status_code=422,
                detail=(
                    "运行状态必须带 profile="
                    f"{ACCEPTANCE_PROFILE!r}；不认识的一律拒绝（不静默忽略）。"
                ),
            )
        state = normalize_state(raw)
    _write_state(session_id, state)
    return {
        "draftId": draft_id,
        "sessionId": session_id,
        "profile": ACCEPTANCE_PROFILE,
        "state": state,
    }


__all__ = ["router"]
