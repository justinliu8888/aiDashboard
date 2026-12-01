"""20261130 第二次手动验收（09-第二次手动验收 01–05）的后端专项。

01 全宽要求：试做按画布列数核对最终位置；单独「宽一点」仍按相对加宽。
02 确认卡文案：summarize_facts 按真实差异说「从什么改成什么」，确认后
   才用完成口吻。
03 候选锁：有效候选锁住普通聊天（不排队）；卡内「提问」按候选回答。
04 统一目录：分支层给「继续读操作参数」的明确指引；MAP 经共享构造器
   保留配置（试做级断言见 .selfcheck/mgsr2/block2_postfix.py）。
05 跨轮方案：实际展示的建议随轮保存；「好用方案2」按编号解析，失效 /
   无效编号追问。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agents.fake_report_agent import FakeReportAgent
from app.config import get_settings
from app.main import app
from app.schemas.agent import AgentResponse, AgentState
from app.schemas.report_definition import ReportDefinitionDraft
from app.services.agent_service import agent_service
from app.services.context_engine import context_engine
from app.services.edit_trial_service import run_trial, summarize_facts
from app.services.preview_service import build_preview_context
from app.services.report_draft_service import build_definition_draft
from app.services.session_service import (
    session_service,
    extract_plan_options,
    normalize_plan_number,
)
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


# ==========================================================================
# 12 列画布的基础草稿（复刻 01 现场：指标卡第 1 列起占 4 列）
# ==========================================================================

def _canvas_draft(region_span=4) -> ReportDefinitionDraft:
    return ReportDefinitionDraft.model_validate({
        "metadata": {"name": "机房日报", "revision": 2},
        "regions": [
            {
                "id": "region_1", "name": "核心运行指标总览", "role": "SUMMARY",
                "component": {"type": "METRIC_CARD", "title": "核心运行指标总览",
                              "metric": {"id": "m1", "label": "总耗电",
                                         "fieldRef": "energyKwh",
                                         "format": {"kind": "NUMBER", "precision": 1,
                                                    "unitLabel": "kWh"}}},
                "layout": {"placement": {"type": "GRID", "column": 1,
                                         "columnSpan": region_span}},
                "data": {"inputs": {"main": {"type": "SIMULATED"}},
                         "pipeline": {"nodes": [],
                                      "outputs": {"main": {"nodeRef": "node:n"}}}},
                "binding": {"outputRef": "output:main"},
                "templateBinding": {"previewSpec": {"kind": "energy", "unit": "kWh"}},
            },
        ],
    })


def _placement_ops(span, region_id="region_1"):
    return [{
        "op": "SET_PRESENTATION",
        "target": {"regionId": region_id},
        "params": {"operations": [
            {"op": "SET_PLACEMENT",
             "params": {"regionId": region_id,
                        "placement": {"type": "GRID", "column": 1,
                                      "columnSpan": span}}},
        ]},
    }]


# ==========================================================================
# 01 全宽要求
# ==========================================================================

class TestFullWidth:
    def test_six_column_plan_with_full_width_words_is_rejected(self):
        draft = _canvas_draft()
        trial = run_trial(
            definition=draft, operations=_placement_ops(6),
            preview_context=build_preview_context(draft.model_dump(mode="json")),
            user_message="核心运行指标总览太丑了，你宽一点，至少就占满整个页面。",
        )
        assert not trial.ok
        first = (trial.errors or [{}])[0]
        assert first.get("reason") == "full_width_not_met"
        assert "6/12" in str(first.get("message"))
        assert "columnSpan=12" in str(first.get("message"))

    def test_twelve_column_plan_passes_and_replica_spans_full_row(self):
        draft = _canvas_draft()
        trial = run_trial(
            definition=draft, operations=_placement_ops(12),
            preview_context=build_preview_context(draft.model_dump(mode="json")),
            user_message="核心运行指标总览太丑了，你宽一点，至少就占满整个页面。",
        )
        assert trial.ok, trial.errors
        region = next(r for r in trial.definition.regions if r["id"] == "region_1")
        placement = (region.get("layout") or {}).get("placement") or {}
        assert placement.get("column") == 1
        assert int(placement.get("columnSpan") or 0) == 12

    def test_canvas_phrase_counts_as_full_width(self):
        draft = _canvas_draft()
        trial = run_trial(
            definition=draft, operations=_placement_ops(6),
            preview_context=build_preview_context(draft.model_dump(mode="json")),
            user_message="把核心运行指标总览占满报表画布。",
        )
        assert not trial.ok
        assert (trial.errors or [{}])[0].get("reason") == "full_width_not_met"

    def test_relative_widen_without_full_width_words_passes(self):
        draft = _canvas_draft()
        trial = run_trial(
            definition=draft, operations=_placement_ops(6),
            preview_context=build_preview_context(draft.model_dump(mode="json")),
            user_message="核心运行指标总览有点窄，宽一点。",
        )
        assert trial.ok, trial.errors
        region = next(r for r in trial.definition.regions if r["id"] == "region_1")
        placement = (region.get("layout") or {}).get("placement") or {}
        assert int(placement.get("columnSpan") or 0) == 6

    def test_full_width_without_any_placement_op_is_rejected(self):
        draft = _canvas_draft()
        trial = run_trial(
            definition=draft,
            operations=[{"op": "SET_REGION_NAME", "target": {"regionId": "region_1"},
                         "params": {"newName": "核心运行指标总览（宽）"}}],
            preview_context=build_preview_context(draft.model_dump(mode="json")),
            user_message="把核心运行指标总览占满整行。",
        )
        assert not trial.ok
        assert (trial.errors or [{}])[0].get("reason") == "full_width_not_met"

    def test_new_section_with_default_full_row_carries_the_requirement(self):
        draft = _canvas_draft()
        trial = run_trial(
            definition=draft,
            operations=[{"op": "ADD_SECTION", "target": {},
                         "params": {"title": "机房点位图", "componentType": "MAP",
                                    "componentSpec": {"mapMode": "POINT"}}}],
            preview_context=build_preview_context(draft.model_dump(mode="json")),
            user_message="新增一张占满整行的机房点位地图。",
        )
        assert trial.ok, trial.errors


# ==========================================================================
# 02 确认卡文案
# ==========================================================================

class TestChangeSummary:
    def test_layout_change_says_from_4_to_full_row_plan_tone(self):
        draft = _canvas_draft()
        trial = run_trial(
            definition=draft, operations=_placement_ops(12),
            preview_context=build_preview_context(draft.model_dump(mode="json")),
            user_message="把核心运行指标总览占满报表画布。",
        )
        summary = summarize_facts(trial.facts)
        assert "核心运行指标总览" in summary
        assert "从占 4 列改为占满一行" in summary
        assert summary.startswith("将把")
        assert "已" not in summary.split("\n")[0][:3]

    def test_half_row_change_names_the_span(self):
        draft = _canvas_draft()
        trial = run_trial(
            definition=draft, operations=_placement_ops(6),
            preview_context=build_preview_context(draft.model_dump(mode="json")),
            user_message="核心运行指标总览有点窄，宽一点。",
        )
        summary = summarize_facts(trial.facts)
        assert "从占 4 列改为占 6 列（半行）" in summary

    def test_confirmed_summary_uses_done_tone(self):
        draft = _canvas_draft()
        trial = run_trial(
            definition=draft, operations=_placement_ops(12),
            preview_context=build_preview_context(draft.model_dump(mode="json")),
            user_message="把核心运行指标总览占满报表画布。",
        )
        summary = summarize_facts(trial.facts, confirmed=True)
        assert summary.startswith("已把")
        assert "从占 4 列改为占满一行" in summary

    def test_step_summary_no_longer_carries_raw_receipt(self):
        from app.tools.submit_edit_plan_tool import _fill_step_summaries

        operations = [{"op": "SET_PRESENTATION", "target": {"regionId": "region_1"},
                       "params": {"operations": []}, "summary": ""}]
        resolved = [{
            "index": 0, "op": "SET_PRESENTATION", "title": "核心运行指标总览",
            "message": "已应用一批展示操作。",
            "changes": [{"regionId": "region_1",
                         "path": "/regions/region_1/layout/placement",
                         "before": None, "after": None, "summary": "调整排版位置"}],
        }]
        _fill_step_summaries(operations, resolved)
        assert "已应用一批展示操作" not in operations[0]["summary"]
        assert "核心运行指标总览" in operations[0]["summary"]
        assert "位置与尺寸" in operations[0]["summary"]


# ==========================================================================
# 03 候选锁 + 卡内提问
# ==========================================================================

class TestCandidateLockAndAsk:
    def _candidate(self, client, definition):
        return _post(
            client, "把设备耗电排名改成柱状图", definition,
            selectedRegionId="region_device_ranking",
        )

    def test_readonly_question_from_bottom_is_rejected_with_lock_hint(
        self, client, definition,
    ):
        candidate = self._candidate(client, definition)
        plan_id = candidate["domainObjects"]["pendingEditPlan"]["planId"]
        locked = _post(client, "当前都有哪些卡片？", definition)
        assert locked["error"]["code"] == "EDIT_CARD_PENDING"
        assert "请先处理上方的修改卡" in locked["reply"]
        # 队列没有新增，候选保持原样。
        assert session_service.list_queued_requests("conv_test") == []
        assert session_service.load_pending_plan("conv_test").planId == plan_id

    def test_card_ask_answers_from_candidate_without_changing_anything(
        self, client, definition,
    ):
        candidate = self._candidate(client, definition)
        plan = candidate["domainObjects"]["pendingEditPlan"]
        revision_before = candidate["domainObjects"]["reportDefinitionDraft"]["metadata"]["revision"]
        asked = _post(
            client, "这张图会怎么显示？", definition,
            cardAsk=True, pendingPlanId=plan["planId"],
        )
        assert "candidate_answer" in (asked.get("uiActions") or [])
        assert asked["debug"]["cardAskPlanId"] == plan["planId"]
        assert asked["reply"].strip()
        # 草稿、候选、待确认状态保持原样。
        assert asked["domainObjects"]["pendingEditPlan"]["planId"] == plan["planId"]
        assert asked["domainObjects"]["reportDefinitionDraft"]["metadata"]["revision"] == revision_before
        assert session_service.load_pending_plan("conv_test").planId == plan["planId"]

    def test_old_card_ask_is_rejected(self, client, definition):
        self._candidate(client, definition)
        stale = _post(
            client, "这张图会怎么显示？", definition,
            cardAsk=True, pendingPlanId="plan_not_current",
        )
        assert stale["error"]["code"] == "EDIT_PLAN_NOT_CURRENT"

    def test_card_ask_without_active_candidate_is_rejected(self, client, definition):
        stale = _post(
            client, "这张图会怎么显示？", definition,
            cardAsk=True, pendingPlanId="plan_missing",
        )
        assert stale["error"]["code"] == "EDIT_PLAN_NOT_CURRENT"


# ==========================================================================
# 04 统一目录
# ==========================================================================

class TestCatalogGuidance:
    def test_appearance_branch_tells_to_read_leaf_contract(self):
        from app.services.capability_tree import branch_detail

        detail = branch_detail("appearance")
        assert detail is not None
        next_step = str(detail.get("nextStep") or "")
        assert "参数契约" in next_step
        wrapper = detail.get("wrapper") or {}
        assert "SET_PLACEMENT" in str(wrapper.get("nextStep") or "")

    def test_branch_hint_lists_operations_and_next_step(self):
        from app.services.capability_tree import branch_detail

        detail = branch_detail("text_metric")
        assert detail.get("operations")
        assert "browse_edit_capabilities" in str(detail.get("nextStep") or "")


# ==========================================================================
# 05 跨轮方案选项
# ==========================================================================

class TestPlanOptions:
    def test_number_normalization(self):
        assert normalize_plan_number("2") == 2
        assert normalize_plan_number("２") == 2
        assert normalize_plan_number("二") == 2
        assert normalize_plan_number("方案") is None

    def test_extract_from_debug_suggestions(self, definition):
        response = AgentResponse(
            conversationId="c",
            state=AgentState.USER_EDITING_TEMPLATE,
            reply="很长的一段回复" * 60,
            debug={"suggestions": [
                "将地图换成表格，按行或单元格标红。",
                "保留地图，按耗电量使用渐变色阶，高值偏暖色。",
                "保留地图并新增排名表，在表格里标红。",
            ]},
        )
        doc = extract_plan_options(response, definition)
        assert doc is not None
        numbers = [item["number"] for item in doc["options"]]
        assert numbers == [1, 2, 3]
        assert doc["options"][1]["text"].startswith("保留地图，按耗电量")

    def test_extract_from_reply_sections(self, definition):
        reply = (
            "现有地图不支持按固定阈值着色，给三个替代方案。\n"
            "方案1：将地图换成表格，按行或单元格标红。\n"
            "方案2：保留地图，按耗电量使用渐变色阶，高值偏暖色。\n"
            "方案3：保留地图并新增排名表，在表格里标红。"
        )
        response = AgentResponse(
            conversationId="c", state=AgentState.USER_EDITING_TEMPLATE, reply=reply
        )
        doc = extract_plan_options(response, definition)
        assert doc is not None
        assert [item["number"] for item in doc["options"]] == [1, 2, 3]
        assert "渐变色阶" in doc["options"][1]["text"]

    def test_single_mention_is_not_an_option_group(self):
        response = AgentResponse(
            conversationId="c",
            state=AgentState.USER_EDITING_TEMPLATE,
            reply="这个方案2的变体也可以考虑。",
        )
        assert extract_plan_options(response, None) is None

    def test_numbered_selection_keeps_user_words_and_resolves_option(
        self, client, definition,
    ):
        # 上一轮：带建议的查询答复（直接走 record_turn 落库）。
        long_reply = "现有地图不支持按固定阈值着色。给三个替代方案。" * 20
        response = AgentResponse(
            conversationId="conv_test",
            reply=long_reply,
            state=AgentState.USER_EDITING_TEMPLATE,
            debug={"suggestions": [
                "将地图换成表格，按行或单元格标红。",
                "把设备耗电排名改成柱状图。",
                "保留地图并新增排名表，在表格里标红。",
            ]},
            uiActions=["query_answer"],
        )
        session_service.record_turn(
            session_id="conv_test", user_text="能不能把超标的标红？",
            response=response,
        )
        # 「好 用方案2」→ 解析到方案 2 的完整含义，交给编辑链（Fake 模式
        # 下规则路径出候选），候选的原始要求带方案文本。
        selected = _post(client, "好 用方案2", definition)
        pending = selected["domainObjects"]["pendingEditPlan"]
        assert pending is not None
        # 方案 2 的完整含义进了编辑链：候选指向方案文本点名的那张卡。
        assert selected["debug"].get("editingTargetRegionId") == "region_device_ranking"
        assert pending.get("targetRegionId") == "region_device_ranking"

    def test_invalid_number_asks_instead_of_editing(self, client, definition):
        response = AgentResponse(
            conversationId="conv_test",
            reply="方案列表",
            state=AgentState.USER_EDITING_TEMPLATE,
            debug={"suggestions": [
                "将地图换成表格，按行或单元格标红。",
                "保留地图，按耗电量使用渐变色阶。",
                "保留地图并新增排名表。",
            ]},
            uiActions=["query_answer"],
        )
        session_service.record_turn(
            session_id="conv_test", user_text="怎么标红？", response=response,
        )
        followup = _post(client, "好 用方案9", definition)
        assert followup["domainObjects"]["pendingEditPlan"] is None
        assert "方案9" in followup["reply"]
        assert any(
            q.get("id") == "plan_option_clarification"
            for q in followup.get("questions", [])
        )
        # 草稿保持原样。
        assert followup["domainObjects"]["reportDefinitionDraft"]["metadata"]["revision"] == 0

    def test_stale_options_ask_after_draft_changed(self, client, definition):
        from app.services.draft_workspace import draft_workspace

        # 绑定一份真实草稿：选项组的指纹与它对不上 = 选项失效。
        draft_workspace.create_draft(
            "d_stale", session_id="conv_test", name="机房日报",
            definition=definition.model_dump(mode="json"),
        )
        session_service.set_draft_id("conv_test", "d_stale")
        response = AgentResponse(
            conversationId="conv_test",
            reply="方案列表",
            state=AgentState.USER_EDITING_TEMPLATE,
            debug={"suggestions": ["把设备耗电排名改成柱状图。", "换表格。"]},
            uiActions=["query_answer"],
        )
        session_service.record_turn(
            session_id="conv_test", user_text="怎么改？", response=response,
        )
        # 直接把已存的选项组改成「基于别的草稿内容」→ 选项失效。
        doc = session_service.load_plan_options("conv_test")
        doc["basisFingerprint"] = "stale-fingerprint"

        def _mutate(snapshot):
            snapshot[session_service.PLAN_OPTIONS_KEY] = doc
            return snapshot

        session_service.update_snapshot("conv_test", _mutate)
        followup = _post(client, "用方案1", definition)
        assert followup["domainObjects"]["pendingEditPlan"] is None
        assert "失效" in followup["reply"]
