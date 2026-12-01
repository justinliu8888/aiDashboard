"""D6 缺陷的回归断言：**已保存草稿上的「改现有草稿」必须走模板编辑**。

现场（第三批主链第 5 次实跑 ``mainchain-final6``，说明书第 20 步c）
------------------------------------------------------------------------
第 20 步a 选「同意」把草稿存下来之后，会话状态落到 ``ANALYZING``、设计流程
随之复位；紧接着用户提「恢复「在线率提醒」规则：在线率低于90%时卡片背景浅橙色」，
这一轮本该是**改现有草稿**，实际却被发到「生成报表」那条链上：

* 编辑类工具只在 ``USER_EDITING_TEMPLATE`` / ``WAITING_USER_CONFIRM`` 可用
  （``EDIT_PLAN_STATES``），``ANALYZING`` 下模型根本调不到 ``submit_edit_plan``；
* 「模板已确认」那一段把 ``request.snapshots`` 清空了 —— 这一轮连
  「当前草稿是什么」都不知道。

结果：模型交了「修改方案」，服务端回一张框架阶段的「请对修改方案做出选择」，
**没有可接受、可撤销的候选** —— 用户在已保存的草稿上根本改不了东西。

修法（``agent_service``）：草稿**保存过** + 这一轮被判成「修改当前草稿」+
当前状态不是编辑态 → 这一轮按**模板编辑**节点处理（编辑类工具 + 编辑态提示词）。

断言落在**真实执行路径**上（``/api/agent/chat``），不碰正式草稿。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.schemas.agent import AgentResponse, AgentState
from app.services.agent_service import agent_service
from app.services.context_engine import RouteDecision, RoutingAction, UserIntent, context_engine
from app.services.draft_workspace import draft_workspace
from app.services.session_service import session_service

FIXTURE = Path(__file__).parent / "support" / "batch3_acceptance_definition.json"

EDIT_MESSAGE = "恢复「在线率提醒」规则：在线率低于90%时卡片背景浅橙色，其他情况保持白色。"


@pytest.fixture()
def definition() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text("utf-8"))


class _RecordingAgent:
    """记下这一轮交给业务 Agent 时的状态。"""

    def __init__(self) -> None:
        self.seen_state: AgentState | None = None
        self.seen_snapshots: Any = None

    async def ahandle(self, request):
        self.seen_state = request.state
        self.seen_snapshots = request.snapshots
        return AgentResponse(
            conversationId=request.conversationId,
            state=request.state,
            reply="（录制用）",
        )


def _saved_scene(monkeypatch, definition, *, saved: bool):
    """把会话现场与草稿状态摆成测试要的样子。"""
    snapshot = {
        "draftId": "draft_batch3_test",
        "definition": definition,
        "policy": {"projectId": "project_001", "subjectRef": "machine_room"},
    }
    monkeypatch.setattr(session_service, "load_snapshot", lambda _key: snapshot)

    class _Workspace:
        savedRevision = 3 if saved else None
        currentRevision = 3

    monkeypatch.setattr(draft_workspace, "load_draft", lambda _draft_id: _Workspace())
    return snapshot


def _route_modify(monkeypatch):
    async def _route(request, emit=None):
        return RouteDecision(
            userIntent=UserIntent.MODIFY,
            routingAction=RoutingAction.CONTINUE_CURRENT,
            engineStage="test",
            reason="测试：这一轮被判成修改当前草稿",
        )

    monkeypatch.setattr(context_engine, "route", _route)


# --------------------------------------------------------------------------
# _saved_draft_scene：只有「保存过」的草稿才算
# --------------------------------------------------------------------------


def test_unsaved_draft_is_not_a_saved_draft_scene(monkeypatch, definition):
    """没保存过的草稿 = 还在「生成」那条流程里，不归编辑节点管。"""
    _saved_scene(monkeypatch, definition, saved=False)
    assert agent_service._saved_draft_scene("conv_test") is None


def test_saved_draft_exposes_its_scene(monkeypatch, definition):
    """保存过的草稿：现场里要有定义、策略、版本号。"""
    _saved_scene(monkeypatch, definition, saved=True)
    scene = agent_service._saved_draft_scene("conv_test")
    assert scene is not None
    assert scene["draftId"] == "draft_batch3_test"
    assert scene["definition"]["metadata"]["name"]
    assert scene["revision"] == scene["definition"]["metadata"]["revision"]


# --------------------------------------------------------------------------
# 端到端：这一轮交给业务 Agent 时，状态必须已经是「模板编辑」
# --------------------------------------------------------------------------


def test_saved_draft_edit_turn_reaches_agent_as_template_editing(
    monkeypatch, client, base_context, definition
):
    """已保存草稿上的修改请求 → 业务 Agent 看到的是 USER_EDITING_TEMPLATE。"""
    _saved_scene(monkeypatch, definition, saved=True)
    _route_modify(monkeypatch)
    recorder = _RecordingAgent()
    monkeypatch.setattr(agent_service, "_agent", recorder)

    body = {
        "agentProtocolVersion": "1.0",
        "conversationId": "conv_test",
        "state": "ANALYZING",
        "message": EDIT_MESSAGE,
        "context": {**base_context},
    }
    response = client.post("/api/agent/chat", json=body)
    assert response.status_code == 200, response.text
    assert recorder.seen_state is AgentState.USER_EDITING_TEMPLATE, (
        "已保存草稿上的修改请求必须按模板编辑处理；"
        f"实际交给业务 Agent 的状态是 {recorder.seen_state}"
    )
    # 这一轮也得看得见当前草稿（否则模型不知道在改什么）。
    assert recorder.seen_snapshots is not None
    assert recorder.seen_snapshots.reportDefinition is not None


def test_unsaved_draft_edit_turn_is_not_switched(monkeypatch, client, base_context, definition):
    """没保存过的草稿：这一轮**不**改节点（生成流程不受影响）。"""
    _saved_scene(monkeypatch, definition, saved=False)
    _route_modify(monkeypatch)
    recorder = _RecordingAgent()
    monkeypatch.setattr(agent_service, "_agent", recorder)

    body = {
        "agentProtocolVersion": "1.0",
        "conversationId": "conv_test",
        "state": "ANALYZING",
        "message": EDIT_MESSAGE,
        "context": {**base_context},
    }
    client.post("/api/agent/chat", json=body)
    assert recorder.seen_state is not AgentState.USER_EDITING_TEMPLATE
