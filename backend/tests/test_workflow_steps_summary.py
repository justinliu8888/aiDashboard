"""五步工作摘要（``build_workflow_steps``）的确定性整理（验收 07-手动验收v1）。

只喂**事件字典**（纯函数），逐条核对：

* 五步各自的取材来源（请求摘要 / 定位 / 提交操作 / 试做批次 / 结果）；
* 同一步重试在该步内**合并概括**（多次提交、多次试做）；
* 只有调用记录没有结果 → 「已调用某工具，结果未记录」；
* 「处理结果」四件事严格分开：工具调用成功 ≠ 试做成功 ≠ 候选出卡 ≠
  正式草稿提交 —— 谁有事件依据写谁；
* 没走到的步骤**不铺占位**（直接缺席）。
"""

from __future__ import annotations

from app.services import edit_trace_service as trace
from app.services.edit_trace_service import build_workflow_steps


def _request_source(summary: str) -> dict:
    return {
        "stage": trace.STAGE_AGENT_REPLY,
        "name": "request_source",
        "result": {"requestSummary": summary},
    }


def _tool_call(name: str, params: dict | None = None, result: dict | None = None,
               call_id: str = "call_1") -> dict:
    return {
        "stage": trace.STAGE_TOOL_CALL,
        "toolCallId": call_id,
        "name": name,
        "params": params or {},
        "result": result or {},
    }


def _trial(batch_id: str, index: int, ok: bool, *, title: str = "",
           region_id: str = "", message: str = "") -> dict:
    return {
        "stage": trace.STAGE_TRIAL,
        "batchId": batch_id,
        "result": {
            "index": index,
            "ok": ok,
            **({"title": title} if title else {}),
            **({"regionId": region_id} if region_id else {}),
            **({"message": message} if message else {}),
        },
    }


def _steps_by_name(steps: list[dict]) -> dict[str, str]:
    return {step["step"]: step["summary"] for step in steps}


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------


def test_empty_events_yield_no_steps():
    assert build_workflow_steps([]) == []
    assert build_workflow_steps(None) == []


def test_empty_trace_summary_still_carries_workflow_fields():
    summary = trace.trace_summary()
    assert summary["workflowSteps"] == []
    assert summary["requestSummary"] == ""


# ---------------------------------------------------------------------------
# 成功出卡（候选确认前）
# ---------------------------------------------------------------------------


def test_successful_candidate_flow_has_five_steps():
    events = [
        _request_source("把核心巡检指标总览的三个指标排成一行"),
        _tool_call(
            "get_current_draft",
            result={"regions": [{"id": "kpi_overview"}]},
        ),
        _tool_call(
            "submit_edit_plan",
            params={"operations": [{"op": "SET_METRIC_GROUP",
                                    "params": {"regionId": "kpi_overview"}}]},
        ),
        _trial("b1", 0, True, title="核心巡检指标总览", region_id="kpi_overview"),
        {"stage": trace.STAGE_CANDIDATE, "candidateRegistered": True},
    ]
    steps = _steps_by_name(build_workflow_steps(events))
    assert len(steps) == 5
    assert "核心巡检指标总览" in steps["理解任务"]
    assert "核心巡检指标总览" in steps["定位卡片"]
    assert "SET_METRIC_GROUP" in steps["编排工具"]
    assert "试做通过" in steps["草稿试做"]
    # 出卡 ≠ 提交：正式草稿**待确认**，不是「已更新」。
    assert steps["处理结果"] == "已生成修改确认卡，正式草稿待确认（未提交）。"


# ---------------------------------------------------------------------------
# 08 的失败案例夹具：核心巡检指标总览 → 一行
# ---------------------------------------------------------------------------


def test_metric_group_failure_case_matches_the_spec_example():
    """「把这三个放到一行去」失败案例：两次试做都未通过、无候选出卡。"""
    events = [
        _request_source("核心巡检指标总览，把这三个放到一行去"),
        _tool_call("get_current_draft", result={"regions": []}),
        _tool_call(
            "submit_edit_plan",
            params={"operations": [{"op": "SET_METRIC_GROUP",
                                    "params": {"regionId": "kpi_overview"}}]},
        ),
        _trial("b1", 0, False, title="核心巡检指标总览",
               message="卡片类型不匹配：普通指标卡不能 SET_METRIC_GROUP"),
        _trial("b2", 0, False, title="核心巡检指标总览",
               message="生成预览失败：field_values 未赋值"),
    ]
    steps = _steps_by_name(build_workflow_steps(events))
    assert "核心巡检指标总览" in steps["理解任务"]
    assert "核心巡检指标总览" in steps["定位卡片"]
    assert "SET_METRIC_GROUP" in steps["编排工具"]
    # 两次试做**合并在一步**里，各写明卡在哪。
    trial_text = steps["草稿试做"]
    assert "第 1 次" in trial_text and "卡片类型不匹配" in trial_text
    assert "第 2 次" in trial_text and "field_values" in trial_text
    # 没出卡：明说草稿没动。
    assert steps["处理结果"] == "未生成修改确认卡，正式草稿未改动。"


# ---------------------------------------------------------------------------
# 只有读取记录：调用无结果要明说
# ---------------------------------------------------------------------------


def test_read_only_calls_say_result_not_recorded():
    events = [
        _request_source("看看现在的草稿"),
        _tool_call("get_current_draft", call_id="call_read_1"),
        _tool_call("get_current_region", params={"regionId": "kpi_overview"},
                   call_id="call_read_2"),
    ]
    steps = _steps_by_name(build_workflow_steps(events))
    assert steps["定位卡片"] == (
        "已调用 get_current_draft，结果未记录；已调用 get_current_region，结果未记录"
    )
    # 没提交、没试做 → 连「处理结果」都不铺。
    assert "编排工具" not in steps
    assert "草稿试做" not in steps
    assert "处理结果" not in steps


def test_read_call_with_recorded_result_says_what_was_read():
    events = [
        _tool_call("get_current_draft", result={"regions": []}),
    ]
    steps = _steps_by_name(build_workflow_steps(events))
    assert steps["定位卡片"] == "已读取草稿结构"


# ---------------------------------------------------------------------------
# 处理结果：四件事分开
# ---------------------------------------------------------------------------


def test_tool_success_is_not_trial_success_is_not_candidate():
    """工具调用 businessOk=True、试做失败：处理结果必须写「未出卡」。"""
    events = [
        _request_source("把表格再宽一点"),
        _tool_call(
            "submit_edit_plan",
            params={"operations": [{"op": "SET_STYLE"}]},
            result={"accepted": True},
        ),
        _trial("b1", 0, False, title="巡检数据表", message="宽度超出可用列数"),
    ]
    steps = _steps_by_name(build_workflow_steps(events))
    assert steps["处理结果"] == "未生成修改确认卡，正式草稿未改动。"


def test_trial_pass_is_not_candidate_is_not_apply():
    """试做通过但没有候选登记事件：不能写「已生成确认卡」，也不能写「已提交」。"""
    events = [
        _request_source("换一行"),
        _tool_call("submit_edit_plan",
                   params={"operations": [{"op": "SET_GRAIN"}]}),
        _trial("b1", 0, True, title="能耗趋势"),
    ]
    steps = _steps_by_name(build_workflow_steps(events))
    text = steps["处理结果"]
    assert "已生成" not in text and "已提交" not in text
    assert "未生成修改确认卡" in text and "未改动" in text


def test_apply_beats_candidate_in_result_step():
    events = [
        _request_source("确认刚才的修改"),
        {"stage": trace.STAGE_CANDIDATE, "candidateRegistered": True},
        {
            "stage": trace.STAGE_APPLY,
            "applied": True,
            # 事件顶层的 revision 是**事件序号**；工作区版本在 params/result。
            "params": {"revision": 7, "draftId": "draft_1"},
            "result": {"committed": True, "revision": 7},
        },
    ]
    steps = _steps_by_name(build_workflow_steps(events))
    assert steps["处理结果"] == "修改已提交，正式草稿已更新（工作区版本 7）。"


# ---------------------------------------------------------------------------
# 同一步重试：合并概括
# ---------------------------------------------------------------------------


def test_multiple_submissions_merge_into_one_tool_step():
    events = [
        _request_source("改排序"),
        _tool_call("submit_edit_plan",
                   params={"operations": [{"op": "SET_SORT"}]},
                   call_id="call_a"),
        _tool_call("submit_edit_plan",
                   params={"operations": [{"op": "SET_SORT"}, {"op": "SET_GRAIN"}]},
                   call_id="call_b"),
        _trial("b1", 0, True, title="能耗排行"),
    ]
    text = _steps_by_name(build_workflow_steps(events))["编排工具"]
    assert "SET_SORT" in text and "SET_GRAIN" in text
    assert "提交了 2 次" in text and "调整重试" in text


# ---------------------------------------------------------------------------
# 路由层的「正式生效」记录：只在草稿**真的写进去**时记（验收 08 四事区分）
# ---------------------------------------------------------------------------


def test_baseline_creation_is_not_reported_as_submission():
    """首轮把草稿登记进工作区（建基线）≠「修改已提交」——出卡口径照旧。"""
    events = [
        _request_source("把核心巡检指标总览隐藏"),
        _tool_call("submit_edit_plan",
                   params={"operations": [{"op": "SET_PRESENTATION"}]}),
        _trial("b1", 0, True, title="核心巡检指标总览"),
        {"stage": trace.STAGE_CANDIDATE, "candidateRegistered": True},
        {
            "stage": trace.STAGE_APPLY,
            "name": "baseline_created",
            "applied": True,
            "params": {"revision": 1, "draftId": "draft_1"},
            "result": {"committed": True, "revision": 1},
        },
    ]
    steps = _steps_by_name(build_workflow_steps(events))
    assert steps["处理结果"] == "已生成修改确认卡，正式草稿待确认（未提交）。"


def test_router_apply_event_records_only_real_workspace_writes():
    """没写工作区（纯聊天 / 拒绝轮）不记「已生效」；写了才记，且带版本。"""
    from types import SimpleNamespace

    from app.routers import agent as agent_router

    trace.start_trace(session_id="conv_x")
    try:
        agent_router._record_apply_committed(None, baseline=True)
        events = list(trace.current_trace()["events"])
        assert build_workflow_steps(events) == []

        fake = SimpleNamespace(draftId="draft_1", revision=3)
        agent_router._record_apply_committed(
            fake, baseline=False, label="template_edit_applied"
        )
        steps = _steps_by_name(build_workflow_steps(list(trace.current_trace()["events"])))
        assert steps["处理结果"] == "修改已提交，正式草稿已更新（工作区版本 3）。"
    finally:
        trace.clear_trace()


def test_router_refresh_trace_debug_updates_response_summary():
    """落库前刷新：响应上的摘要重算成当前事件全集（含 workflowSteps）。"""
    from app.routers import agent as agent_router
    from app.schemas.agent import AgentResponse, AgentState

    trace.start_trace(session_id="conv_x")
    try:
        trace.record(
            trace.STAGE_TOOL_CALL, name="get_current_draft",
            toolCallId="c1", result={"regions": []},
        )
        response = AgentResponse(
            conversationId="conv_x",
            state=AgentState.USER_EDITING_TEMPLATE,
            reply="x",
        )
        response.debug["traceSummary"] = {"traceId": ""}
        agent_router._refresh_trace_debug(response)
        refreshed = response.debug["traceSummary"]
        assert refreshed.get("traceId")
        assert isinstance(refreshed.get("workflowSteps"), list)
    finally:
        trace.clear_trace()
