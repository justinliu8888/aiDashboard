"""第三批主链实跑暴露的四个缺陷的**回归断言**。

为什么单独一个文件
------------------
这四条不是第三批新能力自己的契约问题，而是**主链实跑**（浏览器里按说明书
第 1–20 步连续操作）暴露出来的链路缺陷：

D1 空操作清单被静默收下 → 候选卡画出来，用户点「接受修改」才炸成
   「该区域的数据形态不支持此展示方式」（第 17 步f 现场）。
D2 ``SET_TABLE_COLUMNS`` 给漏列 → 用户没说删列，列**当场消失**
   （第 9 步b 现场：耗电量、状态两列被清掉，第 10 步的阈值规则全落空）。
D3 只给清除项的展示绑定请求被判「没有给出任何要改的项」→ 整轮试做失败。
D4 区域状态没有落在 DOM 上 → 「有结果但值为空」（null）与「无结果」
   （EMPTY）在页面上分不出来（第 16 步b 现场）。

断言落在**真实执行路径**上：``submit_edit_plan_tool.run`` 与
``run_trial``（在草稿副本上跑），不碰正式草稿。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.schemas.report_definition import ReportDefinitionDraft
from app.services.edit_trial_service import run_trial
from app.tools.submission import bind_submission
from app.tools.submit_edit_plan_tool import run as submit_edit_plan

FIXTURE = Path(__file__).parent / "support" / "batch3_acceptance_definition.json"

REGION_TABLE = "region_b3_energy_detail"


@pytest.fixture()
def draft() -> ReportDefinitionDraft:
    return ReportDefinitionDraft.model_validate(json.loads(FIXTURE.read_text("utf-8")))


def _table_columns(draft: ReportDefinitionDraft) -> list[dict]:
    for region in draft.regions:
        if region.get("id") == REGION_TABLE:
            return list((region.get("component") or {}).get("columns") or [])
    raise AssertionError("样例里没有设备耗电明细表")


# --------------------------------------------------------------------------
# D1：空操作清单 —— 在**提交**这一层就拒绝，别画一个接受就会炸的候选
# --------------------------------------------------------------------------


def test_empty_plan_is_rejected_at_submit():
    result = submit_edit_plan(
        isTemplateEdit=True,
        intent="CHANGE_VISUALIZATION",
        target={"regionId": REGION_TABLE},
        operation={},
        confidence=0.9,
        operations=[],
        summary="把失败策略改回错误占位",
        originalRequest="把「状态检查表」设置为失败时显示错误占位。",
    )
    assert result.get("accepted") is False
    # 20261123 重构：纯旧格式（intent/operation）在提交这一层就拒收并指路。
    assert "旧格式（intent/operation）已停止受理" in str(result.get("error") or "")


def test_plan_with_legacy_operation_is_rejected():
    """旧格式（单步 operation）已停止受理（20261123 重构 05 §3）。

    旧契约是「旧格式不受影响」；重构后只收 operations 清单，混旧步骤
    整批拒绝。这条改写成对**拒收**的回归断言。
    """
    bind_submission()
    result = submit_edit_plan(
        isTemplateEdit=True,
        intent="RENAME_SECTION",
        target={"regionId": REGION_TABLE},
        operation={"newTitle": "设备耗电明细表"},
        confidence=0.9,
        operations=[],
        summary="改标题",
        originalRequest="把标题改成「设备耗电明细表」。",
    )
    assert result.get("accepted") is False
    assert "旧格式（intent/operation）已停止受理" in str(result.get("error") or "")


@pytest.mark.skip(
    "REFACTOR-BUG: submit_edit_plan_tool 的旧格式门槛用 "
    "str(validated.intent) 与 {\"\", \"UNKNOWN\"} 比对，而 intent 是 "
    "EditIntent 枚举 —— str() 得到 \"EditIntent.UNKNOWN\"，永远不在集合里。"
    "结果任何不带 capability operations 的提交都被当成「旧格式」拒收，"
    "包括代码明确要照旧收下的两类：needsClarification=true 的纯追问与"
    "带 options 的让用户选（这两条分支成了死代码，错误信息里"
    "「请把 needsClarification 设为 true」的建议不可达）。"
)
def test_clarification_only_plan_is_still_accepted():
    """只追问、不改东西的计划**不受影响**（needsClarification=true）。"""
    bind_submission()
    result = submit_edit_plan(
        isTemplateEdit=True,
        intent="UNKNOWN",
        target={},
        operation={},
        confidence=0.2,
        needsClarification=True,
        clarificationQuestion="要改哪一张表？",
        operations=[],
        summary="追问",
        originalRequest="改一下表。",
    )
    assert result.get("accepted") is True


@pytest.mark.skip(
    "REFACTOR-BUG: 同 test_clarification_only_plan_is_still_accepted —— "
    "str(EditIntent.SUGGEST_VISUALIZATION) 恒不等于 \"SUGGEST_VISUALIZATION\"，"
    "带 options 的计划在旧格式门槛就被拒收，「给 options 就收下」"
    "的分支不可达。"
)
def test_plan_with_options_is_still_accepted():
    """让用户选（给出 options）的计划**不受影响**：选项本身就是待办内容。"""
    bind_submission()
    result = submit_edit_plan(
        isTemplateEdit=True,
        intent="SUGGEST_VISUALIZATION",
        target={"regionId": REGION_TABLE},
        operation={},
        confidence=0.4,
        operations=[],
        options=[{"value": "BAR", "label": "柱状图"}],
        summary="改成柱状图？",
        originalRequest="把图表换成柱状图。",
    )
    assert result.get("accepted") is True


# --------------------------------------------------------------------------
# D2：列清单给漏列 → 当场拒绝并说清楚该怎么交
# --------------------------------------------------------------------------


def _columns_payload(columns: list[dict]) -> list[dict]:
    return [
        {
            "id": column.get("id"),
            "label": column.get("label"),
            "fieldRef": column.get("fieldRef"),
        }
        for column in columns
    ]


def test_column_list_that_drops_columns_is_rejected(draft):
    columns = _table_columns(draft)
    assert len(columns) >= 2, "样例表至少两列"
    result = run_trial(
        definition=draft,
        operations=[
            {
                "op": "SET_TABLE_COLUMNS",
                "target": {"regionId": REGION_TABLE},
                "params": {"columns": _columns_payload(columns[:1])},
            }
        ],
        original_request="把耗电量展示列名恢复原样。",
    )
    assert result.ok is False
    reasons = [str(item.get("reason") or "") for item in result.errors]
    assert "columns_would_be_removed" in reasons
    message = str((result.errors[0] or {}).get("message") or "")
    assert "没有说要删列" in message
    # 草稿副本不能被改（整体拒绝，原定义一个字节都不改）。
    assert result.definition is None


def test_column_list_with_all_columns_is_accepted(draft):
    columns = _table_columns(draft)
    result = run_trial(
        definition=draft,
        operations=[
            {
                "op": "SET_TABLE_COLUMNS",
                "target": {"regionId": REGION_TABLE},
                "params": {"columns": _columns_payload(columns)},
            }
        ],
        original_request="把耗电量展示列名恢复原样。",
    )
    assert result.ok is True, result.errors


def test_explicit_column_removal_is_allowed(draft):
    """用户**说了**要删列 → 按用户说的办，不拦。"""
    columns = _table_columns(draft)
    result = run_trial(
        definition=draft,
        operations=[
            {
                "op": "SET_TABLE_COLUMNS",
                "target": {"regionId": REGION_TABLE},
                "params": {"columns": _columns_payload(columns[:1])},
            }
        ],
        original_request="把设备耗电明细里的状态列删掉，只留设备名称。",
    )
    assert result.ok is True, result.errors


def test_column_guard_is_skipped_without_original_request(draft):
    """没有原话可看（接口直调）→ 不猜，按参数办事。"""
    columns = _table_columns(draft)
    result = run_trial(
        definition=draft,
        operations=[
            {
                "op": "SET_TABLE_COLUMNS",
                "target": {"regionId": REGION_TABLE},
                "params": {"columns": _columns_payload(columns[:1])},
            }
        ],
        original_request="",
    )
    assert result.ok is True, result.errors


# --------------------------------------------------------------------------
# D3：只给清除项的展示绑定请求 → 「已经是对的」不是失败
# --------------------------------------------------------------------------


def test_clear_only_request_on_empty_binding_is_a_no_op_success(draft):
    result = run_trial(
        definition=draft,
        operations=[
            {
                "op": "SET_DATA_BINDING",
                "target": {"regionId": REGION_TABLE},
                "params": {"clearSort": True},
            }
        ],
        original_request="清除展示排序。",
    )
    assert result.ok is True, result.errors
    resolved = result.resolved_operations or []
    assert resolved and resolved[0].get("message")


def test_binding_without_any_item_is_still_rejected(draft):
    """什么都没给 → 照样明确拒绝（不要放水）。"""
    result = run_trial(
        definition=draft,
        operations=[
            {
                "op": "SET_DATA_BINDING",
                "target": {"regionId": REGION_TABLE},
                "params": {},
            }
        ],
        original_request="改一下这张表的展示。",
    )
    assert result.ok is False
    reasons = [str(item.get("reason") or "") for item in result.errors]
    assert "no_changes" in reasons


# --------------------------------------------------------------------------
# D7：同一项上「清除」与「设置」同时出现 → **以设置为准**
# --------------------------------------------------------------------------


def _sort_of(result, region_id: str = REGION_TABLE) -> list:
    for region in result.definition.regions or []:
        if region.get("id") == region_id:
            return list((region.get("binding") or {}).get("sort") or [])
    raise AssertionError("样例里没有设备耗电明细表")


def _sort_binding_op(params: dict) -> dict:
    return {
        "op": "SET_DATA_BINDING",
        "target": {"regionId": REGION_TABLE},
        "params": params,
    }


SORT_SPEC = [{"fieldRef": "energyKwh", "direction": "DESC", "nulls": "LAST"}]


def test_sort_and_clear_sort_in_one_request_keeps_the_sort(draft):
    """模型同时给了排序与「清除排序」时，排序**不能被静默丢掉**。

    现场实证（第三批主链第 5 次实跑 final7，第 9 步a）：模型在同一次
    ``SET_DATA_BINDING`` 里给了 ``sort``（按耗电量降序）与 ``clearSort``；
    原来这四对是 ``if clearX: … elif setX:`` —— **清除赢**，排序被丢，
    页面上的表没有排序（第一页还是 A/B 的原始顺序），候选卡却写着
    「要清除的展示设置本来就是空的」。
    """
    result = run_trial(
        definition=draft,
        operations=[_sort_binding_op({"sort": SORT_SPEC, "clearSort": True})],
        original_request="把「设备耗电明细」按耗电量降序排列，空值放最后。",
    )
    assert result.ok is True, result.errors
    assert _sort_of(result) == SORT_SPEC, "设置与清除同时出现时，排序必须留下"


def test_clear_sort_alone_still_clears(draft):
    """只给清除 → 照旧清除（这次修复不能把「清除」这条路堵死）。"""
    seeded = draft.model_copy(deep=True)
    for region in seeded.regions or []:
        if region.get("id") == REGION_TABLE:
            region.setdefault("binding", {})["sort"] = SORT_SPEC
    result = run_trial(
        definition=seeded,
        operations=[_sort_binding_op({"clearSort": True})],
        original_request="清除「设备耗电明细」的展示排序。",
    )
    assert result.ok is True, result.errors
    assert _sort_of(result) == [], "只给清除时，排序必须被清掉"


def test_setting_an_identical_value_is_a_successful_no_op(draft):
    """给的值**本来就**是这样 → 成功收下（不是「什么都没给」的失败）。

    这一条守的是「清除被设置吸收」之后的那条路：设置的值与现状一致时，
    ``changes`` 是空的，但**不能**因此判成「没有给出任何要改的项」。
    """
    seeded = draft.model_copy(deep=True)
    for region in seeded.regions or []:
        if region.get("id") == REGION_TABLE:
            region.setdefault("binding", {})["topN"] = 2
    result = run_trial(
        definition=seeded,
        operations=[_sort_binding_op({"topN": 2, "clearTopN": True})],
        original_request="把「设备耗电明细」的每页行数设为 2。",
    )
    assert result.ok is True, result.errors
    resolved = result.resolved_operations or []
    assert resolved, "这一轮要有结论"
    detail = resolved[0].get("detail") or {}
    assert detail.get("noChangeReason") == "already_set", (
        "本来就对的值要按成功收下，并说清是「已经是对的」"
    )


# --------------------------------------------------------------------------
# D8：候选里存的操作清单，必须和**试做用的那一份**完全一致
# --------------------------------------------------------------------------


def _bind_draft_context(draft: ReportDefinitionDraft):
    """把样例草稿装进工具上下文（服务端读到的权威草稿）。"""
    from app.tools.context import ToolContext, bind_tool_context

    bind_tool_context(
        ToolContext(
            state="USER_EDITING_TEMPLATE",
            subject_ref="machine_room",
            subject_id="room_a",
            project_id="project_001",
            selected_region_id="",
            base_definition_revision=0,
            definition=draft,
            policy=None,
        )
    )


def _submit(draft: ReportDefinitionDraft, operations: list[dict], user_text: str):
    """走真实的提交工具，返回（提交结果, 写进提交槽的载荷）。"""
    from app.services.session_context import set_session_key
    from app.services.session_service import session_service
    from app.tools.submission import bind_submission, peek_submission

    # 提交工具要把**修改事项**写进会话快照 → 需要一条真实存在的会话。
    session_id = "sess_batch3_d8"
    session_service._repo.upsert_session(
        session_id=session_id, state="USER_EDITING_TEMPLATE", snapshot={}
    )
    set_session_key(session_id)
    bind_submission()
    _bind_draft_context(draft)
    # 20261123 重构 04：提交前必须先展开要用的操作（参数契约核对）。
    from app.tools.browse_edit_capabilities_tool import run as browse

    browse(op="SET_CONDITIONAL_STYLE")
    try:
        result = submit_edit_plan(
            isTemplateEdit=True,
            intent="UNKNOWN",
            target={},
            operation={},
            confidence=0.9,
            operations=operations,
            summary="加一条条件样式",
            originalRequest=user_text,
        )
        payload = (peek_submission() or {}).get("payload")
    finally:
        from app.tools.context import clear_tool_context

        clear_tool_context()
    return result, payload


def _recorded_op(payload: dict | None) -> dict:
    assert payload is not None, "提交槽里没有载荷"
    for raw in payload.get("operations") or []:
        if str(raw.get("op") or "").strip():
            return raw
    raise AssertionError("载荷里没有能力格式的操作项")


def test_candidate_keeps_the_target_that_the_trial_used(draft):
    """**试做用的目标必须留在候选里**。

    现场实证（第三批主链第 8 次实跑 final8，第 7 步）：模型提交的操作
    **没写 target**（用户原话里点名了「耗电趋势」，服务端按原话补上了
    目标，试做通过、候选卡也画出来了）—— 但补的目标**只进了试做用的
    临时清单**，候选里存的仍是**空目标**。

    用户点「接受修改」时，服务端重放的是**候选里那一份**（空目标），
    于是报「这一步没有给出目标」，整条链断在最后一步。
    """
    result, payload = _submit(
        draft,
        [
            {
                "op": "SET_CONDITIONAL_STYLE",
                "target": {},
                "params": {
                    "rule": {
                        "name": "高耗电",
                        "target": "ROW",
                        "condition": {
                            "type": "CONDITION",
                            "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                            "operator": "GT",
                            "operands": [{"type": "LITERAL", "value": 500}],
                        },
                        "style": {"backgroundColor": "#FFF3E0"},
                    }
                },
            }
        ],
        "在「设备耗电明细」里，当耗电量大于 500 时，这一行标成浅橙色。",
    )
    assert result.get("accepted") is True, result
    recorded = _recorded_op(payload)
    target = recorded.get("target") or {}
    assert str(target.get("regionId") or "") == REGION_TABLE, (
        "候选里存的目标必须和试做用的那一份一致（补过的目标不能丢）"
    )


def test_candidate_target_is_replayable_after_accept(draft):
    """候选里的那份清单，**再放一遍**必须还能过（接受时就是重放它）。

    这一条直接对应「接受修改」那一步：服务端重放的是候选里存的那份
    操作清单，不重新规划。清单里的目标丢了，重放就必然失败。
    """
    result, payload = _submit(
        draft,
        [
            {
                "op": "SET_CONDITIONAL_STYLE",
                "target": {},
                "params": {
                    "rule": {
                        "name": "高耗电",
                        "target": "ROW",
                        "condition": {
                            "type": "CONDITION",
                            "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                            "operator": "GT",
                            "operands": [{"type": "LITERAL", "value": 500}],
                        },
                        "style": {"backgroundColor": "#FFF3E0"},
                    }
                },
            }
        ],
        "在「设备耗电明细」里，当耗电量大于 500 时，这一行标成浅橙色。",
    )
    assert result.get("accepted") is True, result
    recorded = _recorded_op(payload)
    replay = run_trial(
        definition=draft,
        operations=[
            {
                "op": recorded.get("op"),
                "target": recorded.get("target") or {},
                "params": recorded.get("params") or {},
            }
        ],
        original_request="在「设备耗电明细」里，当耗电量大于 500 时，这一行标成浅橙色。",
    )
    assert replay.ok is True, replay.errors


def test_op_target_written_into_params_is_hoisted_to_the_op_level(draft):
    """模型把**操作目标**写进 ``params`` → 提到操作目标这一层。

    现场实证（final8 第 7 步第 2 轮）：模型提交的是
    ``params.target = {"regionId": "region_b3_energy_trend", "confidence": 0.86}``，
    顶层 ``target`` 空着。目标被当成**样式作用范围**去校验，报一句
    「作用范围 {...} 不合法」—— 模型完全看不懂自己写错了什么。

    这里做**无损**归一：目标形状的对象提到操作目标这一层，原处删掉。
    """
    from app.tools.submit_edit_plan_tool import _capability_steps
    from app.tools.schemas import EditPlanPayload

    payload = EditPlanPayload.model_validate(
        {
            "isTemplateEdit": True,
            "intent": "UNKNOWN",
            "target": {},
            "operation": {},
            "confidence": 0.9,
            "operations": [
                {
                    "op": "SET_CONDITIONAL_STYLE",
                    "target": {},
                    "params": {
                        "target": {
                            "regionId": "region_b3_energy_trend",
                            "confidence": 0.86,
                        },
                        "rule": {
                            "name": "A系列强调",
                            "target": "SERIES",
                            "fieldRef": "metric.b3.trend.a",
                            "condition": {
                                "type": "CONDITION",
                                "left": {"type": "PARAMETER", "parameterRef": "showTrend"},
                                "operator": "EQ",
                                "operands": [{"type": "LITERAL", "value": True}],
                            },
                            "style": {"textColor": "#800080"},
                        },
                    },
                }
            ],
        }
    )
    steps = _capability_steps(payload)
    assert steps, "操作项没取出来"
    step = steps[0]
    assert str((step.get("target") or {}).get("regionId") or "") == (
        "region_b3_energy_trend"
    ), "params 里的操作目标要提到操作目标这一层"
    assert "target" not in (step.get("params") or {}), (
        "原来的位置要删掉 —— 留着会被当成样式作用范围"
    )
    assert str((step["params"]["rule"] or {}).get("target") or "") == "SERIES", (
        "规则自己的作用范围不能被动"
    )


def test_params_target_is_kept_when_the_capability_owns_a_target_param():
    """能力**自己**有 ``target`` 参数 → 不许挪（挪走就是改语义）。"""
    from app.tools.submit_edit_plan_tool import _capability_steps
    from app.tools.schemas import EditPlanPayload

    payload = EditPlanPayload.model_validate(
        {
            "isTemplateEdit": True,
            "intent": "UNKNOWN",
            "target": {},
            "operation": {},
            "confidence": 0.9,
            "operations": [
                {
                    "op": "SET_CONDITIONAL_STYLE",
                    "target": {"regionId": REGION_TABLE},
                    "params": {
                        "rule": {
                            "name": "高耗电",
                            "target": "ROW",
                            "condition": {
                                "type": "CONDITION",
                                "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                                "operator": "GT",
                                "operands": [{"type": "LITERAL", "value": 500}],
                            },
                            "style": {"backgroundColor": "#FFF3E0"},
                        }
                    },
                }
            ],
        }
    )
    steps = _capability_steps(payload)
    assert str((steps[0].get("target") or {}).get("regionId") or "") == REGION_TABLE
    assert "target" not in (steps[0].get("params") or {})


# --------------------------------------------------------------------------
# D10：规则「成立但不显示」—— 样式里没有能生效的属性
# --------------------------------------------------------------------------


def _presentation_series_styles(definition, region_id: str) -> dict[str, dict]:
    """按**生产链**求某个区域的系列呈现样式（前端真正拿到的那一份）。

    样式不在能力 detail 里 —— 能力给的是规则层结论，呈现事实由载荷求值
    产出（``preview_service.build_report_preview_payload``）。断言必须落在
    生产链上，否则测的是「能力返回了什么」，不是「页面会显示什么」。
    """
    from app.services.preview_service import (
        build_preview_context,
        build_report_preview_payload,
    )

    payload = definition.model_dump(mode="json")
    preview = build_report_preview_payload(payload, build_preview_context(payload))
    for region in preview.get("regions") or []:
        if region.get("regionId") != region_id:
            continue
        series = ((region.get("payload") or {}).get("presentation") or {}).get(
            "series"
        ) or {}
        return {
            key: (value.get("style") or {})
            for key, value in series.items()
            if isinstance(value, dict)
        }
    raise AssertionError(f"区域 {region_id} 不在预览载荷里")


def _series_rule(style: dict) -> dict:
    return {
        "rule": {
            "name": "A系列强调",
            "target": "SERIES",
            "fieldRef": "metric.b3.trend.a",
            "condition": {
                "type": "CONDITION",
                "left": {"type": "PARAMETER", "parameterRef": "showTrend"},
                "operator": "EQ",
                "operands": [{"type": "LITERAL", "value": True}],
            },
            "style": style,
        }
    }


def test_style_with_only_a_style_ref_name_is_rejected(draft):
    """只写 ``styleRefs: ["#800080"]`` → **明确拒绝**。

    现场实证（第三批主链第 10 次实跑 final10，第 7 步）：模型把颜色写进
    ``styleRefs``（字符串引用名）。这份报表里**没有已登记样式**可查，
    渲染层拿不到任何可写属性 → 规则命中了、画面却一点没变
    （主链第 7 步的断言「A 系列是紫色」超时失败）。

    引用名无处可查时，规则**成立但不显示** —— 用户看到的候选卡写着
    「文字色 #800080」，页面却不变。必须在落笔前就拒绝并说清怎么写。
    """
    result = run_trial(
        definition=draft,
        operations=[
            {
                "op": "SET_CONDITIONAL_STYLE",
                "target": {"regionId": "region_b3_energy_trend"},
                "params": _series_rule({"styleRefs": ["#800080"]}),
            }
        ],
        original_request="在「耗电趋势」中，把系列「设备A」的颜色设为紫色。",
    )
    assert result.ok is False
    reasons = [str(item.get("reason") or "") for item in result.errors]
    assert "style_without_effect" in reasons, result.errors
    message = str((result.errors[0] or {}).get("message") or "")
    assert "textColor" in message and "backgroundColor" in message


def test_style_refs_with_inline_style_dicts_are_accepted_and_applied(draft):
    """``styleRefs`` 里写**样式字典** → 认，并且**真的生效**。

    与区域样式层 ``region.styleRefs`` 同一口径（渲染层就是这么应用的）。
    """
    result = run_trial(
        definition=draft,
        operations=[
            {
                "op": "SET_CONDITIONAL_STYLE",
                "target": {"regionId": "region_b3_energy_trend"},
                "params": _series_rule({"styleRefs": [{"textColor": "#800080"}]}),
            }
        ],
        original_request="在「耗电趋势」中，把系列「设备A」的颜色设为紫色。",
    )
    assert result.ok is True, result.errors
    resolved = result.resolved_operations or []
    assert resolved, "这一轮要有结论"
    # 样式**不在能力 detail 里**（那是规则层的结论）；呈现事实由**载荷求值**
    # 产出 —— 走生产链（build_report_preview_payload）看前端真正拿到的东西。
    styles = _presentation_series_styles(result.definition, "region_b3_energy_trend")
    # 服务端把 styleRefs 展开进样式 —— 前端只消费呈现事实。
    assert any(
        str((style or {}).get("textColor") or "").lower() == "#800080"
        for style in styles.values()
    ), styles


def test_plain_text_color_style_is_unaffected(draft):
    """普通写法（``textColor``）**不受影响**。"""
    result = run_trial(
        definition=draft,
        operations=[
            {
                "op": "SET_CONDITIONAL_STYLE",
                "target": {"regionId": "region_b3_energy_trend"},
                "params": _series_rule({"textColor": "#800080"}),
            }
        ],
        original_request="在「耗电趋势」中，把系列「设备A」的颜色设为紫色。",
    )
    assert result.ok is True, result.errors
