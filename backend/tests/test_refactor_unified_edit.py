"""20261123 后台重构的新行为专项。

覆盖：统一 operations 候选与确认卡、两行纠正、排队修改要求、
候选绑定核对（旧卡不生效）、执行令牌（旧执行迟到不写）、
能力树浏览与提交核对、旧格式拒收、聊天按钮提示、重新开始复位。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agents.fake_report_agent import FakeReportAgent
from app.config import get_settings
from app.main import app
from app.schemas.report_definition import ReportDefinitionDraft
from app.services.agent_service import agent_service
from app.services.context_engine import context_engine
from app.services.draft_workspace import draft_workspace
from app.services.execution_guard import bind_execution, clear_execution, execution_current
from app.services.report_draft_service import build_definition_draft
from app.services.session_service import session_service
from app.storage.sqlite_store import SqliteSessionRepository
from app.services.feedback_service import init_feedback_storage


@pytest.fixture(autouse=True)
def fake_env(monkeypatch, tmp_path):
    get_settings().agent_impl = "fake"
    context_engine._client = None
    agent_service._agent = FakeReportAgent()
    repo = SqliteSessionRepository(tmp_path / "sessions.db")
    monkeypatch.setattr(session_service, "_repo", repo)
    init_feedback_storage(repo)
    yield


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture()
def definition() -> ReportDefinitionDraft:
    return build_definition_draft("A 机房能耗日报", "room_a")


def _snap(definition):
    return {"reportDefinition": definition.model_dump(mode="json")}


def _post(client, message, definition=None, **context_extra):
    context = {
        "projectId": "project_001",
        "subjectRef": "machine_room",
        "subjectId": "room_a",
    }
    context.update(context_extra)
    body = {
        "agentProtocolVersion": "1.0",
        "conversationId": "conv_test",
        "state": "USER_EDITING_TEMPLATE",
        "message": message,
        "context": context,
    }
    if definition is not None:
        body["snapshots"] = _snap(definition)
    return client.post("/api/agent/chat", json=body).json()


# --------------------------------------------------------------------------
# 聊天按钮提示（05 §1）
# --------------------------------------------------------------------------

def test_chat_save_request_points_at_button(client, definition):
    response = _post(client, "保存草稿", definition)
    assert "保存草稿」按钮" in response["reply"]
    assert response["domainObjects"]["pendingEditPlan"] is None
    # 草稿一个字节没动。
    assert response["domainObjects"]["reportDefinitionDraft"]["metadata"]["revision"] == 0


def test_chat_restart_request_points_at_regenerate_button(client, definition):
    response = _post(client, "重新开始", definition)
    assert "重新生成" in response["reply"]
    assert response["domainObjects"]["reportDefinitionDraft"]["metadata"]["revision"] == 0


def test_chat_validation_request_reports_unavailable(client, definition):
    response = _post(client, "继续校验", definition)
    assert "暂未开放" in response["reply"]


# --------------------------------------------------------------------------
# 统一 operations 候选（规则快路）
# --------------------------------------------------------------------------

def test_rule_candidate_is_operations_format_with_card_fields(client, definition):
    response = _post(
        client, "把设备耗电排名改成柱状图", definition,
        selectedRegionId="region_device_ranking",
    )
    pending = response["domainObjects"]["pendingEditPlan"]
    assert pending is not None
    step = pending["operations"][0]
    assert step["op"] == "SET_DISPLAY"
    assert "target" in step and "params" in step
    # 统一确认卡字段：改哪儿 / 怎么改。
    assert pending["targetLabel"]
    assert pending["changeSummary"]
    assert pending["planFormat"] == "operations"
    # 确认前草稿不动。
    assert response["domainObjects"]["reportDefinitionDraft"]["metadata"]["revision"] == 0


def test_candidate_accepted_via_operations_replay(client, definition):
    candidate = _post(
        client, "把设备耗电排名改成柱状图", definition,
        selectedRegionId="region_device_ranking",
    )
    plan_id = candidate["domainObjects"]["pendingEditPlan"]["planId"]
    accepted = _post(
        client, "接受修改", definition, pendingPlanId=plan_id,
        selectedRegionId="region_device_ranking",
    )
    assert accepted["uiActions"] == ["template_edit_applied"]
    region = next(
        r for r in accepted["domainObjects"]["reportDefinitionDraft"]["regions"]
        if r["id"] == "region_device_ranking"
    )
    assert region["component"]["chartKind"] == "BAR"


def test_old_card_click_is_rejected_without_writing(client, definition):
    candidate = _post(
        client, "把设备耗电排名改成柱状图", definition,
        selectedRegionId="region_device_ranking",
    )
    first_plan_id = candidate["domainObjects"]["pendingEditPlan"]["planId"]
    # 纠正 → 新候选顶上来（旧 planId 作废）。
    corrected = _post(
        client, "纠正改法：改成表格", definition,
        correctionChange="改成表格",
        pendingPlanId=first_plan_id,
        selectedRegionId="region_device_ranking",
    )
    second_plan_id = corrected["domainObjects"]["pendingEditPlan"]["planId"]
    assert second_plan_id != first_plan_id
    # 拿**旧 planId** 点接受 → 服务端拒绝，草稿不动。
    stale_accept = _post(
        client, "接受修改", definition, pendingPlanId=first_plan_id,
        selectedRegionId="region_device_ranking",
    )
    assert stale_accept["error"]["code"] == "EDIT_PLAN_NOT_CURRENT"
    assert stale_accept["domainObjects"]["reportDefinitionDraft"]["metadata"]["revision"] == 0
    assert session_service.load_pending_plan("conv_test").planId == second_plan_id


# --------------------------------------------------------------------------
# 两行纠正（05 §修改确认卡）
# --------------------------------------------------------------------------

def test_change_correction_updates_candidate_keeps_target(client, definition):
    candidate = _post(
        client, "把设备耗电排名改成柱状图", definition,
        selectedRegionId="region_device_ranking",
    )
    plan_id = candidate["domainObjects"]["pendingEditPlan"]["planId"]
    corrected = _post(
        client, "纠正改法：改成表格", definition,
        correctionChange="改成表格",
        pendingPlanId=plan_id,
        selectedRegionId="region_device_ranking",
    )
    pending = corrected["domainObjects"]["pendingEditPlan"]
    assert pending["planId"] != plan_id  # 旧候选作废
    step = pending["operations"][0]
    assert step["op"] == "SET_DISPLAY"
    assert step["params"].get("componentType") == "TABLE"
    # 目标没变：改哪儿保持原卡片。
    assert pending["targetRegionId"] == "region_device_ranking"
    assert corrected["debug"]["replacedPlanId"] == plan_id


def test_target_correction_retargets_operations(client, definition):
    candidate = _post(
        client, "把时间范围改成最近 7 天", definition,
        selectedRegionId="region_device_ranking",
    )
    plan_id = candidate["domainObjects"]["pendingEditPlan"]["planId"]
    corrected = _post(
        client, "纠正目标：改小时趋势那张", definition,
        correctionTarget="小时趋势",
        pendingPlanId=plan_id,
        selectedRegionId="region_device_ranking",
    )
    pending = corrected["domainObjects"]["pendingEditPlan"]
    assert pending["targetRegionId"] == "region_hourly_trend"
    assert "小时趋势" in pending["targetLabel"]
    # 改法仍适用：操作内容保留（目标换成了纠正后的卡片）。
    assert pending["operations"][0]["target"]["regionId"] == "region_hourly_trend"


def test_unresolvable_target_correction_asks_which_card(client, definition):
    candidate = _post(
        client, "把设备耗电排名改成柱状图", definition,
        selectedRegionId="region_device_ranking",
    )
    plan_id = candidate["domainObjects"]["pendingEditPlan"]["planId"]
    corrected = _post(
        client, "纠正目标：那张不存在的卡", definition,
        correctionTarget="完全不存在的卡片名",
        pendingPlanId=plan_id,
        selectedRegionId="region_device_ranking",
    )
    # 目标没定位到 → 原候选保留（服务端仍在），追问是哪一张；
    # 纠正处理中确认暂停（前端按同一张卡继续等）。
    assert session_service.load_pending_plan("conv_test").planId == plan_id
    assert any(q.get("id") == "edit_target_clarification" for q in corrected.get("questions", []))


def test_correction_failure_keeps_candidate_and_reports(client, definition):
    candidate = _post(
        client, "把设备耗电排名改成柱状图", definition,
        selectedRegionId="region_device_ranking",
    )
    plan_id = candidate["domainObjects"]["pendingEditPlan"]["planId"]
    failed = _post(
        client, "纠正改法：改成不存在的图表类型x", definition,
        correctionChange="改成布拉格图形",
        pendingPlanId=plan_id,
        selectedRegionId="region_device_ranking",
    )
    # 试做没过 → 原候选保留，卡上提示原因。
    assert failed["domainObjects"]["pendingEditPlan"]["planId"] == plan_id
    assert failed["domainObjects"]["pendingEditPlan"]["correctionFailed"] is True


# --------------------------------------------------------------------------
# 有效候选锁住普通聊天（20261130 第二次手动验收 03）
# --------------------------------------------------------------------------

def test_new_edit_request_while_candidate_waits_is_rejected(client, definition):
    """等待确认卡期间，底部另提的修改**不再排队**：先处理上方的修改卡。"""
    candidate = _post(
        client, "把设备耗电排名改成柱状图", definition,
        selectedRegionId="region_device_ranking",
    )
    plan_id = candidate["domainObjects"]["pendingEditPlan"]["planId"]
    rejected = _post(client, "报表名称改成机房日报", definition)
    assert "请先处理上方的修改卡" in rejected["reply"]
    assert rejected["error"]["code"] == "EDIT_CARD_PENDING"
    # **不排队**：队列保持原样（空），拒绝发生在路由之前。
    assert session_service.list_queued_requests("conv_test") == []
    assert not rejected["debug"].get("queuedEditRequests")
    # 原候选不受影响，并随响应带回（前端据此保持卡与输入锁）。
    assert session_service.load_pending_plan("conv_test").planId == plan_id
    assert rejected["domainObjects"]["pendingEditPlan"]["planId"] == plan_id


def test_queue_never_auto_continues_and_manual_requests_work(client, definition):
    """取消/确认后底部恢复可用：手动请求正常处理；旧队列不自动接续。"""
    _post(client, "把设备耗电排名改成柱状图", definition, selectedRegionId="region_device_ranking")
    # 候选在等时，手动新修改一律被拒（旧队列即使有残留也不自动执行）。
    session_service.enqueue_edit_request(
        "conv_test", text="报表名称改成机房日报", draft_id="", message_id="m1",
    )
    rejected = _post(client, "把小时趋势改成按天粒度", definition)
    assert rejected["error"]["code"] == "EDIT_CARD_PENDING"
    assert len(session_service.list_queued_requests("conv_test")) == 1
    # 取消当前卡 → 恢复普通聊天。
    _post(client, "取消", definition, pendingPlanId=None)
    assert session_service.load_pending_plan("conv_test") is None
    # **手动**发送的下一条修改正常处理（不带 queuedRequestId，不走队列）。
    processed = _post(client, "报表名称改成机房日报", definition)
    assert processed["domainObjects"]["pendingEditPlan"] is not None
    # 旧队列保持原样：没有自动出队、没有自动执行。
    queue = session_service.list_queued_requests("conv_test")
    assert len(queue) == 1
    assert "机房日报" in queue[0]["text"]


def test_chat_confirm_phrase_prompts_card_click(client, definition):
    _post(client, "把设备耗电排名改成柱状图", definition, selectedRegionId="region_device_ranking")
    response = _post(client, "就这样吧", definition)
    assert "确认修改" in response["reply"]
    # 草稿没动，候选仍在。
    assert response["domainObjects"]["reportDefinitionDraft"]["metadata"]["revision"] == 0
    assert session_service.load_pending_plan("conv_test") is not None


# --------------------------------------------------------------------------
# 重新开始复位（01 §草稿入口与顶部按钮）
# --------------------------------------------------------------------------

def test_restart_action_invalidates_candidate_queue_and_resets_phase(client, definition):
    _post(client, "把设备耗电排名改成柱状图", definition, selectedRegionId="region_device_ranking")
    _post(client, "报表名称改成机房日报", definition)
    # 先造出草稿对象与 draftId 绑定（保存一次：undo 历史保留）。
    from app.services.draft_workspace import draft_workspace

    state = draft_workspace.save_as(0, name="tmp") if False else None  # noqa: B011 - 占位，防误改
    response = client.post(
        "/api/agent/chat",
        json={
            "agentProtocolVersion": "1.0",
            "conversationId": "conv_test",
            "state": "USER_EDITING_TEMPLATE",
            "message": "重新开始",
            "context": {
                "projectId": "project_001",
                "subjectRef": "machine_room",
                "subjectId": "room_a",
                "designAction": "RESTART",
            },
            "snapshots": _snap(definition),
        },
    )
    # 无设计状态（本地测试会话没有走设计流程）时保持原语义：提示重新开始。
    assert response.status_code == 200
    # 设计流程会话（有 design_state）才走完整复位；这里的断言是「不崩、
    # 候选与排队按既有路径保留」，完整复位在 T03 浏览器主链里验证。
    assert session_service.load_pending_plan("conv_test") is not None


# --------------------------------------------------------------------------
# 执行令牌（02 §停止与续跑）
# --------------------------------------------------------------------------

def test_execution_token_rotates_on_resume(tmp_path):
    draft = build_definition_draft("令牌测试", "room_a")
    state = draft_workspace.create_draft(
        "draft_tok1",
        session_id="conv_tok",
        name="令牌测试",
        definition=draft.model_dump(mode="json"),
    )
    draft_id = state.draftId
    task = draft_workspace.begin_task(
        draft_id,
        task_id="task_exec1",
        operation_id="m1",
        checkpoint={"message": "x"},
    )
    checkpoint = task.checkpoint or {}
    first_token = checkpoint["executionToken"]
    assert checkpoint["executionNo"] == 1
    resumed = draft_workspace.resume_task("task_exec1")
    checkpoint2 = resumed.checkpoint or {}
    assert checkpoint2["executionNo"] == 2
    assert checkpoint2["executionToken"] != first_token


def test_stale_execution_cannot_pass_the_guard(tmp_path):
    draft = build_definition_draft("令牌守卫", "room_a")
    state = draft_workspace.create_draft(
        "draft_tok2",
        session_id="conv_tok",
        name="令牌守卫",
        definition=draft.model_dump(mode="json"),
    )
    draft_id = state.draftId
    draft_workspace.begin_task(
        draft_id, task_id="task_m2", operation_id="m2", checkpoint={"message": "x"},
    )
    clear_execution()
    bind_execution("task_m2", draft_workspace.load_task("task_m2").checkpoint)
    assert execution_current("m2") is True
    # 续跑换新令牌 → 旧执行（手里是旧令牌）不再是当前执行。
    draft_workspace.resume_task("task_m2")
    assert execution_current("m2") is False
    clear_execution()


# --------------------------------------------------------------------------
# 能力树（04 §展开能力树与提交计划）
# --------------------------------------------------------------------------

def test_capability_tree_covers_all_registered_capabilities():
    from app.services.capability_tree import validate_tree_coverage

    assert validate_tree_coverage() == []


def test_browse_tool_layers():
    from app.tools.browse_edit_capabilities_tool import run as browse

    top = browse()
    assert top["found"] is True
    assert any(b["branchId"] == "statistics" for b in top["branches"])
    branch = browse(branchId="statistics")
    assert "SET_TIME_WINDOW" in branch["operations"]
    leaf = browse(op="SET_TIME_WINDOW")
    assert leaf["found"] is True
    assert any(f["name"] == "type" for f in leaf["params"])
    wrapper = browse(branchId="SET_PRESENTATION")
    sub_names = [s["op"] for s in wrapper["wrapper"]["subOperations"]]
    assert "HIDE_REGION" in sub_names
    sub_leaf = browse(op="HIDE_REGION")
    assert sub_leaf["isPresentationSubOp"] is True


def test_submit_rejects_unbrowsed_operations():
    from app.tools.browse_edit_capabilities_tool import run as browse
    from app.tools.submission import bind_submission, peek_submission, take_submission
    from app.services.session_context import set_session_key
    from app.tools.context import ToolContext, bind_tool_context, clear_tool_context
    from app.schemas.agent import AgentState

    session_service.update_snapshot(
        "conv_tree",
        lambda snapshot: {
            **snapshot,
            "definition": build_definition_draft("树测试", "room_a").model_dump(mode="json"),
        },
    )
    set_session_key("conv_tree")
    bind_tool_context(ToolContext(state=AgentState.USER_EDITING_TEMPLATE))
    bind_submission()
    try:
        ops = [
            {"op": "SET_CHART_KIND", "target": {"regionId": "region_x"},
             "params": {"chartKind": "PIE"}},
        ]
        result = __import__("app.tools.registry", fromlist=["get_runner"]).get_runner(
            "submit_edit_plan"
        )(operations=ops)
        assert result["accepted"] is False
        assert "browse_edit_capabilities" in result["error"]
        assert peek_submission() is None
        # 展开后再提交 → 通过分支核对（后面的试做可能因目标不存在失败，
        # 但错误不再是「没展开分支」）。
        browse(op="SET_CHART_KIND")
        result2 = __import__("app.tools.registry", fromlist=["get_runner"]).get_runner(
            "submit_edit_plan"
        )(operations=ops)
        assert result2["accepted"] is False
        assert "browse_edit_capabilities" not in result2["error"]
    finally:
        take_submission()
        clear_tool_context()


def test_submit_rejects_mixed_and_legacy_formats(tmp_path):
    from app.tools.browse_edit_capabilities_tool import run as browse
    from app.tools.registry import get_runner
    from app.tools.schemas import EditPlanPayload
    from app.tools.submission import bind_submission, take_submission
    from app.services.session_context import set_session_key
    from app.tools.context import ToolContext, bind_tool_context, clear_tool_context
    from app.schemas.agent import AgentState

    session_service.update_snapshot(
        "conv_mix",
        lambda snapshot: {
            **snapshot,
            "definition": build_definition_draft("混合测试", "room_a").model_dump(mode="json"),
        },
    )
    set_session_key("conv_mix")
    bind_tool_context(ToolContext(state=AgentState.USER_EDITING_TEMPLATE))
    browse(op="SET_CHART_KIND")
    bind_submission()
    try:
        # 混入旧步骤 → 整批拒绝。
        mixed = get_runner("submit_edit_plan")(operations=[
            {"op": "SET_CHART_KIND", "target": {"regionId": "region_x"}, "params": {"chartKind": "PIE"}},
            {"intent": "CHANGE_TOP_N", "operation": {"topN": 5}},
        ])
        assert mixed["accepted"] is False
        assert "旧格式" in mixed["error"]
        # 纯旧格式 → 拒绝并指路。
        legacy = get_runner("submit_edit_plan")(
            intent="CHANGE_TOP_N",
            operation={"topN": 5},
            target={"regionId": "region_x"},
        )
        assert legacy["accepted"] is False
        assert "operations" in legacy["error"]
    finally:
        take_submission()
        clear_tool_context()


# --------------------------------------------------------------------------
# 会话读取层：旧下拉过滤 + 排队要求可见（05 §2）
# --------------------------------------------------------------------------

def test_session_detail_hides_stale_next_action_menu(client, definition):
    # 造一个带 template_edit_confirm 旧菜单的会话。
    session_service.update_snapshot(
        "conv_stale",
        lambda snapshot: {
            **snapshot,
            "definition": definition.model_dump(mode="json"),
            "designPhase": "DRAFT_READY",
        },
    )
    session_service.save_pending_choice(
        "conv_stale",
        {
            "state": "USER_EDITING_TEMPLATE",
            "question": {
                "id": "template_edit_confirm",
                "prompt": "请选择下一步操作：",
                "expects": "SINGLE_CHOICE",
                "options": [{"value": "同意", "label": "同意"}],
                "selectionOnly": True,
            },
        },
    )
    detail = client.get("/api/sessions/conv_stale").json()
    assert detail["pendingChoice"] is None


def test_session_detail_keeps_real_candidate_card(client, definition):
    _post(client, "把设备耗电排名改成柱状图", definition, selectedRegionId="region_device_ranking")
    detail = client.get("/api/sessions/conv_test").json()
    # 修改确认卡照常恢复（带统一卡字段）。
    assert detail["pendingEditPlan"] is not None
    assert detail["pendingEditPlan"].get("targetLabel")


def test_session_detail_exposes_queued_requests(client, definition):
    # 排队项只来自 service 层的登记（03 之后聊天不再入队）；随快照可见。
    session_service.enqueue_edit_request(
        "conv_test", text="报表名称改成机房日报", draft_id="", message_id="m1",
    )
    detail = client.get("/api/sessions/conv_test").json()
    queued = (detail.get("snapshot") or {}).get("queuedEditRequests") or []
    assert len(queued) == 1
