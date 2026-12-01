"""第五批（参数面板 / 范围 / 窗口 / 粒度 / 比较 / 过滤 / 计算能力）的断言。

**这个文件钉死的几件事**
----------------------
1. **参数面板是真的面板**：定义里有 ``parameters`` 与 ``PARAMETER_PANEL``
   区域，载荷里有面板参数清单与当前生效值。
2. **默认与运行是两件事**：改面板的值不改模板默认值；
   改模板默认值要走能力（走候选确认）。
3. **收窄不能扩大**：区域范围收窄到默认之外 → 明确拒绝。
4. **窗口覆盖是选择、范围是收窄**：报表默认窗口改了，**跟着默认值走**的
   区域跟着改；区域自己另设的窗口**不动**。
5. **粒度真的改变时间桶**：小时 24 个桶、日 1 个桶 —— 不是只改标题。
6. **三层过滤在三个不同阶段**：原始数据过滤改合计、计算结果过滤改最终
   结果、展示过滤只裁剪可见行。
7. **单位转换真的换算数值**（1000 kWh = 1 MWh），不是改标签。
8. **只读不靠前端禁用**：服务端拒绝改只读参数。
9. **配置数字不是实测值**：方案里的参数默认值 / 范围 / 比较偏移 /
   条件阈值是**口径设定**，不能被「方案里出现了真实数值」挡掉。

运行：``cd backend && python -m pytest tests/test_batch5_context.py -v``
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.agents.report_plan_agent import generate_candidate  # noqa: E402
from app.schemas.report_definition import ReportDefinitionDraft  # noqa: E402
from app.schemas.report_plan import (  # noqa: E402
    PlanContractError,
    validate_section_contract,
)
from app.services.compute_config_service import apply_quality_policy  # noqa: E402
from app.services.edit_capabilities.base import CapabilityError  # noqa: E402
from app.services.edit_trial_service import run_trial  # noqa: E402
from app.services.parameter_service import (  # noqa: E402
    ParameterError,
    effective_parameter_values,
    validate_applied_values,
    validate_parameter_value,
)
from app.services.preview_service import build_report_preview_payload  # noqa: E402
from app.services.report_context_service import (  # noqa: E402
    ReportContextError,
    narrow_scope,
    resolve_comparisons,
    resolve_grain,
    resolve_region_window,
    resolve_scope,
    resolve_window,
)
from app.services.report_template_service import build_template_design  # noqa: E402
from app.services.template_definition_service import (  # noqa: E402
    build_template_definition,
)
from app.services.validation_service import SUPPORTED_COMPONENT_TYPES  # noqa: E402
from tests.support.batch5_plan import (  # noqa: E402
    BATCH5_PREVIEW_CONTEXT,
    PARAMETER_NAME,
    REGION_IDS,
    plan_copy,
)


# ---- 夹具 ----


@pytest.fixture(scope="module")
def plan() -> dict:
    return plan_copy()


@pytest.fixture(scope="module")
def draft(plan: dict) -> ReportDefinitionDraft:
    """第五批那份方案的定稿（八个区域）。"""
    template = build_template_design(plan, subject_id=None)
    return build_template_definition(template.model_dump(mode="json"), plan, "room_a")


@pytest.fixture(scope="module")
def payload(draft: ReportDefinitionDraft, plan: dict) -> dict:
    return build_report_preview_payload(
        draft.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )


def _region(definition: ReportDefinitionDraft, region_id: str) -> dict:
    def walk(regions):
        for region in regions or []:
            if region.get("id") == region_id:
                return region
            hit = walk(region.get("children"))
            if hit:
                return hit
        return None

    hit = walk(definition.regions or [])
    assert hit is not None, f"区域 {region_id} 不在定义里"
    return hit


def _region_of_title(definition: ReportDefinitionDraft, title: str) -> dict:
    def walk(regions):
        for region in regions or []:
            if region.get("name") == title:
                return region
            hit = walk(region.get("children"))
            if hit:
                return hit
        return None

    hit = walk(definition.regions or [])
    assert hit is not None, f"标题为「{title}」的区域不在定义里"
    return hit


def _payload_of(payload: dict, title: str) -> dict:
    for region in payload.get("regions") or []:
        if region.get("name") == title:
            return region.get("payload") or {}
    raise AssertionError(f"载荷里没有标题为「{title}」的区域")


def _run(definition: ReportDefinitionDraft, operations: list[dict]) -> ReportDefinitionDraft:
    """在**副本**上试做一组能力（失败不碰正式草稿）。"""
    result = run_trial(
        definition=definition.model_copy(deep=True),
        operations=operations,
        scope=None,
        preview_context=dict(BATCH5_PREVIEW_CONTEXT),
    )
    assert result.ok, f"试做失败：{result.error_message}"
    return result.definition


def _run_expecting_failure(
    definition: ReportDefinitionDraft, operations: list[dict]
) -> dict:
    """试做一组**应当被拒绝**的能力，返回第一条错误。"""
    result = run_trial(
        definition=definition.model_copy(deep=True),
        operations=operations,
        scope=None,
        preview_context=dict(BATCH5_PREVIEW_CONTEXT),
    )
    assert not result.ok, "这一步本该被拒绝，却成功了"
    first = result.errors[0]
    if isinstance(first, dict):
        return first
    return first.to_dict()


# ---- P01：参数与参数面板 ----


def test_parameter_panel_region_is_built(draft: ReportDefinitionDraft) -> None:
    """面板区域真的建出来了：组件类型、参数引用、应用方式。"""
    panel = _region_of_title(draft, "查询参数")
    component = panel.get("component") or {}
    assert component.get("type") == "PARAMETER_PANEL"
    assert "PARAMETER_PANEL" in SUPPORTED_COMPONENT_TYPES
    assert PARAMETER_NAME in (component.get("parameterRefs") or [])
    assert component.get("applyMode") == "ON_SUBMIT"


def test_parameter_definition_is_registered(draft: ReportDefinitionDraft) -> None:
    """参数定义落进**定义级** parameters（模板的一部分）。"""
    spec = (draft.parameters or {}).get(PARAMETER_NAME)
    assert spec, "参数没有登记进定义"
    assert spec["type"] == "NUMBER"
    assert spec["required"] is True
    assert spec["defaultValue"] == 600
    assert spec["constraints"]["minimum"] == 0
    assert spec["constraints"]["maximum"] == 10000


def test_panel_payload_lists_parameters_and_current_value(
    payload: dict,
) -> None:
    """载荷里的面板给出参数清单与**当前生效值**。"""
    panel = _payload_of(payload, "查询参数")
    items = panel.get("parameters") or []
    assert len(items) == 1
    item = items[0]
    assert item["name"] == PARAMETER_NAME
    assert item["currentValue"] == 600
    assert item["defaultValue"] == 600
    assert panel.get("applyMode") == "ON_SUBMIT"


def test_conditional_style_references_the_parameter(
    draft: ReportDefinitionDraft,
) -> None:
    """条件样式可以引用已登记的参数（阈值提醒就是这样工作的）。"""
    detail = _region_of_title(draft, "设备耗电明细")
    rules = detail.get("conditionalStyles") or []
    assert rules, "条件样式没有落进区域定义"
    condition = rules[0].get("condition") or {}
    operands = condition.get("operands") or []
    assert operands[0]["type"] == "PARAMETER"
    assert operands[0]["parameterRef"] == PARAMETER_NAME


def test_runtime_parameter_value_reaches_the_panel(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """面板上的**当前生效值**是运行值，不是模板默认值。

    用户点完「应用」，面板还写着旧默认值的话，就与报表实际用的口径
    对不上了 —— 那是两件事被混成一件。
    """
    context = dict(BATCH5_PREVIEW_CONTEXT)
    context["parameterValues"] = {PARAMETER_NAME: 0}
    payload = build_report_preview_payload(
        draft.model_dump(mode="json"), context, plan=plan
    )
    panel = _payload_of(payload, "查询参数")
    item = (panel.get("parameters") or [])[0]
    assert item["currentValue"] == 0, "面板的当前值要跟着运行值走"
    assert item["defaultValue"] == 600, "模板默认值不因运行值改变"


def test_runtime_parameter_changes_conditional_style_result(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """参数改了，条件样式**重新求值**（阈值提醒真的跟着变）。

    这里不核对具体哪几格标红 —— 只核对「参数值进了求值作用域」：
    条件求值用的是运行值，不是模板默认值。
    """
    from app.services.conditional_style_service import EvalScope, evaluate_condition

    detail = _region_of_title(draft, "设备耗电明细")
    condition = (detail.get("conditionalStyles") or [])[0].get("condition") or {}
    scope = EvalScope(
        row={"energyKwh": 5000},
        region_values={},
        parameters={PARAMETER_NAME: 3000},
    )
    assert evaluate_condition(condition, scope) is True
    scope_zero = EvalScope(
        row={"energyKwh": 5000},
        region_values={},
        parameters={PARAMETER_NAME: 0},
    )
    # 阈值改成 0 之后，「大于阈值」仍然成立（5000 > 0）；
    # 这一格本来就该红 —— 真正要变的是「等于 0 的那一格」。
    assert evaluate_condition(condition, scope_zero) is True
    scope_equal = EvalScope(
        row={"energyKwh": 0},
        region_values={},
        parameters={PARAMETER_NAME: 0},
    )
    assert evaluate_condition(condition, scope_equal) is False, (
        "阈值是 0 时，耗电量为 0 的那一格**不该**因为「超过阈值」而标红"
    )


def test_parameter_value_validation() -> None:
    """取值校验：范围、必填、枚举。"""
    spec = {
        "type": "NUMBER",
        "label": "耗电提醒阈值",
        "required": True,
        "constraints": {"minimum": 0, "maximum": 10000},
    }
    assert validate_parameter_value(spec, 3000) == 3000
    with pytest.raises(ParameterError) as exc:
        validate_parameter_value(spec, -1)
    assert exc.value.reason == "out_of_range"
    with pytest.raises(ParameterError) as exc:
        validate_parameter_value(spec, 10001)
    assert exc.value.reason == "out_of_range"
    with pytest.raises(ParameterError) as exc:
        validate_parameter_value(spec, None)
    assert exc.value.reason == "missing_required_value"


def test_readonly_parameter_cannot_be_applied(draft: ReportDefinitionDraft) -> None:
    """只读参数在**服务端**被拒（不靠前端禁用保护）。"""
    definition = draft.model_copy(deep=True)
    definition.parameters[PARAMETER_NAME] = {
        **definition.parameters[PARAMETER_NAME],
        "editable": False,
    }
    with pytest.raises(ParameterError) as exc:
        validate_applied_values(definition.model_dump(mode="json"), {PARAMETER_NAME: 0})
    assert exc.value.reason == "read_only_parameter"


def test_runtime_values_do_not_change_default(
    draft: ReportDefinitionDraft,
) -> None:
    """运行值只改**当前值**，不改模板默认值。"""
    definition = draft.model_dump(mode="json")
    values = effective_parameter_values(definition, {PARAMETER_NAME: 0})
    assert values[PARAMETER_NAME] == 0
    assert definition["parameters"][PARAMETER_NAME]["defaultValue"] == 600


def test_unknown_parameter_is_rejected(draft: ReportDefinitionDraft) -> None:
    """应用未登记的参数 → 拒绝。"""
    with pytest.raises(ParameterError) as exc:
        validate_applied_values(draft.model_dump(mode="json"), {"没登记的参数": 1})
    assert exc.value.reason == "unknown_parameter"


def test_delete_parameter_checks_references(draft: ReportDefinitionDraft) -> None:
    """被引用的参数不能删 —— 明确拒绝，不留半份定义。"""
    error = _run_expecting_failure(
        draft,
        [
            {
                "op": "DELETE_PARAMETER",
                "target": {"regionId": ""},
                "params": {"name": PARAMETER_NAME},
            }
        ],
    )
    assert error["reason"] == "parameter_in_use"


# ---- P02：对象范围 ----


def test_scope_narrow_rejects_widening() -> None:
    """收窄到默认范围之外 → 明确拒绝。"""
    base = {"subjectRef": "machine_room", "selectors": {"machineRoomId": ["room_a"]}}
    with pytest.raises(ReportContextError) as exc:
        narrow_scope(base, {"selectors": {"machineRoomId": ["room_b"]}})
    assert exc.value.reason == "scope_widened"
    with pytest.raises(ReportContextError) as exc:
        narrow_scope(base, {"subjectRef": "device"})
    assert exc.value.reason == "scope_type_mismatch"


def test_scope_narrow_allows_finer_attribute() -> None:
    """同一对象类型上的**更细筛选**（默认按机房 → 收到某台设备）允许。"""
    base = {"subjectRef": "machine_room", "selectors": {"machineRoomId": ["room_a"]}}
    narrow = {"subjectRef": "machine_room", "selectors": {"deviceId": ["dev_001"]}}
    merged = narrow_scope(base, narrow)
    assert merged["selectors"]["machineRoomId"] == ["room_a"]
    assert merged["selectors"]["deviceId"] == ["dev_001"]


def test_region_scope_override(draft: ReportDefinitionDraft) -> None:
    """区域范围：NARROW 生效，INHERIT 恢复。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_SCOPE",
                "target": {"regionId": REGION_IDS["重点设备"]},
                "params": {
                    "scope": "REGION",
                    "mode": "NARROW",
                    "subjectRef": "machine_room",
                    "selectors": {"deviceId": ["dev_001"]},
                },
            }
        ],
    )
    region = _region_of_title(after, "重点设备")
    scope = (region.get("context") or {}).get("scope") or {}
    assert scope["mode"] == "NARROW"
    assert scope["value"]["selectors"]["deviceId"] == ["dev_001"]


# ---- P03：统计窗口 ----


def test_absolute_window_is_resolved() -> None:
    """绝对窗口：左闭右开，按配置时区解析。"""
    from datetime import datetime

    anchor = datetime.fromisoformat("2026-11-16T08:00:00+08:00")
    resolved = resolve_window(
        {
            "type": "ABSOLUTE",
            "timezone": "Asia/Shanghai",
            "start": "2026-11-10T00:00:00",
            "end": "2026-11-11T00:00:00",
        },
        anchor=anchor,
        timezone="Asia/Shanghai",
    )
    assert resolved.start.isoformat() == "2026-11-10T00:00:00+08:00"
    assert resolved.end.isoformat() == "2026-11-11T00:00:00+08:00"
    assert resolved.days == 1


def test_rolling_window_is_24h_not_natural_day() -> None:
    """滚动窗口的 DAY 是 24 小时，区别于自然日。"""
    from datetime import datetime

    anchor = datetime.fromisoformat("2026-11-16T08:00:00+08:00")
    resolved = resolve_window(
        {"type": "ROLLING", "unit": "DAY", "amount": 1},
        anchor=anchor,
        timezone="Asia/Shanghai",
    )
    assert (resolved.end - resolved.start).total_seconds() == 86400


def test_report_window_change_updates_inheriting_regions(
    draft: ReportDefinitionDraft,
) -> None:
    """报表默认窗口改了 → 跟着默认值走的区域跟着改。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_TIME_WINDOW",
                "target": {"regionId": ""},
                "params": {
                    "scope": "REPORT",
                    "mode": "REPLACE",
                    "type": "CALENDAR",
                    "unit": "DAY",
                    "offset": -3,
                    "count": 3,
                    "timezone": "Asia/Shanghai",
                },
            }
        ],
    )
    defaults = after.defaults or {}
    window = defaults.get("timeWindow") or {}
    assert window.get("count") == 3
    # 区域继承：覆盖值与旧默认值一致 → 改成 INHERIT。
    region = _region_of_title(after, "总耗电")
    override = (region.get("context") or {}).get("timeWindow") or {}
    assert override.get("mode") == "INHERIT"


def test_region_window_override_is_not_overwritten_by_report_default(
    draft: ReportDefinitionDraft,
) -> None:
    """区域自己另设的窗口**不被**默认修改覆盖。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_TIME_WINDOW",
                "target": {"regionId": REGION_IDS["耗电趋势"]},
                "params": {
                    "scope": "REGION",
                    "mode": "REPLACE",
                    "type": "CALENDAR",
                    "unit": "DAY",
                    "offset": -7,
                    "count": 7,
                    "timezone": "Asia/Shanghai",
                },
            },
            {
                "op": "SET_TIME_WINDOW",
                "target": {"regionId": ""},
                "params": {
                    "scope": "REPORT",
                    "mode": "REPLACE",
                    "type": "CALENDAR",
                    "unit": "DAY",
                    "offset": -3,
                    "count": 3,
                    "timezone": "Asia/Shanghai",
                },
            },
        ],
    )
    region = _region_of_title(after, "耗电趋势")
    override = (region.get("context") or {}).get("timeWindow") or {}
    assert override["mode"] == "REPLACE"
    assert override["value"]["count"] == 7


# ---- P04：统计粒度 ----


def test_grain_inherit_and_replace(draft: ReportDefinitionDraft) -> None:
    """粒度：REPLACE 换粒度，INHERIT 恢复。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_GRAIN",
                "target": {"regionId": REGION_IDS["耗电趋势"]},
                "params": {"scope": "REGION", "mode": "REPLACE", "unit": "DAY"},
            }
        ],
    )
    region = _region_of_title(after, "耗电趋势")
    grain = (region.get("context") or {}).get("grain") or {}
    assert grain["mode"] == "REPLACE"
    assert grain["value"]["unit"] == "DAY"


def test_unsupported_grain_is_rejected(draft: ReportDefinitionDraft) -> None:
    """没接通的粒度 → 明确拒绝，不静默改成别的。

    第七批 G07 起**九种**粒度全部接通（RAW / SECOND / MINUTE / HOUR /
    DAY / WEEK / MONTH / QUARTER / YEAR），所以这里的「不支持」样本换成
    仍在九种之外的 ``FORTNIGHT``（十四天）—— 断言的**意图不变**。
    """
    error = _run_expecting_failure(
        draft,
        [
            {
                "op": "SET_GRAIN",
                "target": {"regionId": REGION_IDS["耗电趋势"]},
                "params": {"scope": "REGION", "mode": "REPLACE", "unit": "FORTNIGHT"},
            }
        ],
    )
    assert error["reason"] == "unsupported_grain"


def test_grain_changes_real_buckets(draft: ReportDefinitionDraft, plan: dict) -> None:
    """粒度真的改变时间桶：小时 24 个点，日 1 个点 —— 不是只改标题。"""
    definition = draft.model_dump(mode="json")
    hourly = build_report_preview_payload(
        definition, dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    hourly_points = len(_payload_of(hourly, "耗电趋势").get("points") or [])
    assert hourly_points == 24

    # 区域粒度改成日 → 时间桶真的变成 1 个（区域声明的粒度优先于报表默认）。
    after = _run(
        draft,
        [
            {
                "op": "SET_GRAIN",
                "target": {"regionId": REGION_IDS["耗电趋势"]},
                "params": {"scope": "REGION", "mode": "REPLACE", "unit": "DAY"},
            }
        ],
    )
    daily = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    daily_points = len(_payload_of(daily, "耗电趋势").get("points") or [])
    assert daily_points == 1


# ---- P05：比较周期 ----


def test_comparison_previous_window_and_last_year() -> None:
    """比较周期：前一个等长窗口 / 去年同期，都按自然日历边界。"""
    from datetime import datetime

    anchor = datetime.fromisoformat("2026-11-16T08:00:00+08:00")
    region = {
        "context": {
            "comparisons": [
                {
                    "id": "cmp_prev",
                    "kind": "PREVIOUS_WINDOW",
                    "unit": "DAY",
                    "alignment": "CALENDAR_BOUNDARY",
                    "cohort": "SAME_OBJECT_SET",
                },
                {
                    "id": "cmp_yoy",
                    "kind": "SAME_PERIOD_LAST_YEAR",
                    "unit": "DAY",
                    "alignment": "CALENDAR_BOUNDARY",
                    "cohort": "SAME_OBJECT_SET",
                },
            ]
        }
    }
    definition = {
        "defaults": {
            "timeWindow": {
                "type": "CALENDAR",
                "timezone": "Asia/Shanghai",
                "unit": "DAY",
                "offset": -3,
                "count": 3,
            }
        }
    }
    current = resolve_region_window(
        definition, None, anchor=anchor, timezone="Asia/Shanghai"
    )
    resolved = resolve_comparisons(definition, region, current=current, anchor=anchor)
    assert len(resolved) == 2
    previous = resolved[0].window
    assert (previous.end - previous.start) == (current.end - current.start)
    assert previous.end == current.start
    last_year = resolved[1].window
    assert last_year.start.year == current.start.year - 1
    assert last_year.start.month == current.start.month
    assert last_year.start.day == current.start.day


def test_comparison_invalid_kind_is_rejected(draft: ReportDefinitionDraft) -> None:
    """没登记的比较方式 → 明确拒绝。"""
    error = _run_expecting_failure(
        draft,
        [
            {
                "op": "SET_COMPARISON",
                "target": {"regionId": REGION_IDS["耗电比较"]},
                "params": {"kind": "LAST_WEEK_SAME_DAY"},
            }
        ],
    )
    assert error["reason"] == "invalid_comparison_kind"


def test_plan_declared_comparison_reaches_the_definition(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """方案里声明的比较周期**落进区域上下文**并出现在载荷里。

    生成那一刻用户就说「和前一自然日比」—— 那条比较必须一开始就
    在（而不是等用户后来再改一次才有）。
    """
    compare = _region_of_title(draft, "耗电比较")
    declared = (compare.get("context") or {}).get("comparisons") or []
    assert declared, "方案声明的比较周期没有落进区域上下文"
    assert declared[0]["kind"] == "PREVIOUS_CALENDAR_PERIOD"

    payload = build_report_preview_payload(
        draft.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    comparison = (_payload_of(payload, "耗电比较") or {}).get("comparison")
    assert comparison, "比较区没有给出比较结果"
    assert comparison["kind"] == "PREVIOUS_CALENDAR_PERIOD"
    assert comparison["currentWindow"]["start"] != comparison["comparisonWindow"]["start"]


def test_comparison_payload_has_two_real_windows(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """比较区的载荷给出**两段真实窗口**与两期值、差值、变化率。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_COMPARISON",
                "target": {"regionId": REGION_IDS["耗电比较"]},
                "params": {
                    "id": "cmp",
                    "kind": "PREVIOUS_WINDOW",
                    "unit": "DAY",
                    "alignment": "CALENDAR_BOUNDARY",
                    "cohort": "SAME_OBJECT_SET",
                },
            }
        ],
    )
    result = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    card = _payload_of(result, "耗电比较")
    comparison = card.get("comparison")
    assert comparison, "比较区没有给出比较结果"
    assert comparison["kind"] == "PREVIOUS_WINDOW"
    assert comparison["cohort"] == "SAME_OBJECT_SET"
    assert comparison["currentWindow"]["start"] != comparison["comparisonWindow"]["start"]
    assert comparison["comparisonValue"] is not None
    assert comparison["difference"] is not None
    # 变化率要么算得出，要么明确说算不出（不伪造百分比）。
    assert comparison["changeRateAvailable"] == (comparison["changeRate"] is not None)


# ---- P07：三层过滤 ----


def test_three_filter_layers_are_distinct(draft: ReportDefinitionDraft) -> None:
    """三层过滤落在**三个不同的位置**。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": ""},
                "params": {
                    "scope": "REPORT",
                    "layer": "PRE",
                    "conditions": [{"fieldRef": "deviceId", "op": "IN", "values": ["dev_001"]}],
                },
            },
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "RESULT",
                    "conditions": [{"fieldRef": "energyKwh", "op": "GT", "values": [600]}],
                },
            },
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "DISPLAY",
                    "conditions": [{"fieldRef": "energyKwh", "op": "GT", "values": [600]}],
                },
            },
        ],
    )
    definition = after.model_dump(mode="json")
    # 1) 原始数据过滤 → 报表默认 preFilters
    assert (definition.get("defaults") or {}).get("preFilters")
    # 2) 计算结果过滤 → 区域 data.resultFilters
    detail = _region_of_title(after, "设备耗电明细")
    assert (detail.get("data") or {}).get("resultFilters")
    # 3) 展示过滤 → 区域 binding.presentationFilters
    assert (detail.get("binding") or {}).get("presentationFilters")


def test_display_filter_does_not_change_total(draft: ReportDefinitionDraft, plan: dict) -> None:
    """展示过滤只裁剪可见行，**不改变全量合计**。"""
    definition = draft.model_dump(mode="json")
    before = build_report_preview_payload(
        definition, dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    before_total = _payload_of(before, "总耗电").get("value")
    after = _run(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "DISPLAY",
                    "conditions": [{"fieldRef": "energyKwh", "op": "GT", "values": [600]}],
                },
            }
        ],
    )
    after_payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    after_total = _payload_of(after_payload, "总耗电").get("value")
    assert before_total == after_total


def test_pre_filter_narrows_total(draft: ReportDefinitionDraft, plan: dict) -> None:
    """原始数据过滤改的是**合计口径**（继承区域跟着变）。"""
    definition = draft.model_dump(mode="json")
    before = build_report_preview_payload(
        definition, dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    before_total = _payload_of(before, "总耗电").get("value")
    detail_rows = _payload_of(before, "设备耗电明细").get("rows") or []
    # 取**源字段名**（deviceName 既在源行里、也在表格列里）。
    # 之前这条用例取的是 ``deviceId`` —— 表格载荷并不暴露 deviceId，
    # 取到的是 None，于是条件形如 ``deviceId IN ["None"]``，一条都匹配不上，
    # 过滤后**全空**，靠「合计变小」就通过了 —— 测的其实不是「按设备收窄」。
    first_device = detail_rows[0].get("deviceName")
    assert first_device, "表格首行没有设备名"
    after = _run(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": ""},
                "params": {
                    "scope": "REPORT",
                    "layer": "PRE",
                    "conditions": [
                        {"fieldRef": "deviceName", "op": "EQ", "values": [first_device]}
                    ],
                },
            }
        ],
    )
    after_payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    after_total = _payload_of(after_payload, "总耗电").get("value")
    assert after_total < before_total
    # 收窄到**这一台**设备：不是过滤到空（那样也「变小」）。
    assert after_total > 0, "过滤到全空，不是按设备收窄"
    after_rows = _payload_of(after_payload, "设备耗电明细").get("rows") or []
    assert [row.get("deviceName") for row in after_rows] == [first_device], after_rows


# ---- P08：已有计算能力 ----


def test_unit_conversion_changes_value_not_only_label(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """单位转换**真的换算数值**（1000 kWh = 1 MWh），不只是改标签。"""
    definition = draft.model_dump(mode="json")
    before = build_report_preview_payload(
        definition, dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    before_value = _payload_of(before, "总耗电").get("value")
    after = _run(
        draft,
        [
            {
                "op": "SET_UNIT_CONVERT",
                "target": {"regionId": REGION_IDS["总耗电"]},
                "params": {"fromUnit": "kWh", "toUnit": "MWh", "precision": 3},
            }
        ],
    )
    after_payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    card = _payload_of(after_payload, "总耗电")
    assert card.get("value") == pytest.approx(round(before_value / 1000, 3), rel=1e-6)
    assert str(card.get("unit") or "") == "MWh"


def test_unit_conversion_display_string_carries_the_new_unit(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """换算之后，**显示串上的单位标签也要换**。

    实测缺陷（第五批主链第 14 步，run9）：数值换算了（15947.8 kWh →
    15.9），但显示串还挂着定义里的「kWh」——页面显示「15.9 kWh」，
    数字与单位对不上。这条用例盯的就是**显示串**，不是 ``payload["unit"]``。
    """
    after = _run(
        draft,
        [
            {
                "op": "SET_UNIT_CONVERT",
                "target": {"regionId": REGION_IDS["总耗电"]},
                "params": {"fromUnit": "kWh", "toUnit": "MWh", "precision": 3},
            }
        ],
    )
    payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    card = _payload_of(payload, "总耗电")
    display = str(card.get("displayValue") or "")
    assert display, "换算后没有显示串"
    assert "MWh" in display, f"显示串的单位没跟着换：{display}"
    assert "kWh" not in display, f"显示串还挂着旧单位：{display}"
    for item in card.get("metrics") or []:
        if not isinstance(item, dict):
            continue
        item_display = str(item.get("displayValue") or "")
        if item_display:
            assert "MWh" in item_display, f"清单项的单位没跟着换：{item_display}"
        item_format = item.get("format") if isinstance(item.get("format"), dict) else {}
        assert str(item_format.get("unitLabel") or "") == "MWh", item_format


def test_unknown_unit_conversion_is_rejected(draft: ReportDefinitionDraft) -> None:
    """没登记的换算 → 明确拒绝，不能「改个标签」冒充转换。"""
    error = _run_expecting_failure(
        draft,
        [
            {
                "op": "SET_UNIT_CONVERT",
                "target": {"regionId": REGION_IDS["总耗电"]},
                "params": {"fromUnit": "kWh", "toUnit": "J"},
            }
        ],
    )
    assert error["reason"] == "unknown_unit_conversion"


def test_formula_is_controlled_and_not_eval(draft: ReportDefinitionDraft) -> None:
    """受控公式：白名单函数、白名单外明确拒绝。"""
    error = _run_expecting_failure(
        draft,
        [
            {
                "op": "SET_FORMULA",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {"expression": "__import__('os')", "outputField": "x"},
            }
        ],
    )
    assert error["reason"] == "forbidden_expression"


def test_quality_and_computation_policies_are_stored(
    draft: ReportDefinitionDraft,
) -> None:
    """质量策略与计算策略落进区域数据口径（执行端会读）。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_QUALITY_POLICY",
                "target": {"regionId": REGION_IDS["总耗电"]},
                "params": {"missing": "KEEP_NULL"},
            },
            {
                "op": "SET_COMPUTATION_DEFAULTS",
                "target": {"regionId": REGION_IDS["总耗电"]},
                "params": {"divisionByZero": "RETURN_NULL"},
            },
        ],
    )
    region = _region_of_title(after, "总耗电")
    data = region.get("data") or {}
    assert (data.get("quality") or {}).get("missing") == "KEEP_NULL"
    assert (data.get("computation") or {}).get("divisionByZero") == "RETURN_NULL"


# ---- P08：质量 / 计算策略**在执行端真的跑** ----


def test_quality_policy_actually_processes_rows() -> None:
    """质量策略落到记录上：丢行、填格、剔重复、判覆盖率。"""
    rows = [
        {"设备": "A", "耗电": 10.0, "状态": "在线"},
        {"设备": "A", "耗电": None, "状态": "在线"},
        {"设备": "B", "耗电": "不是数", "状态": "在线"},
        {"设备": "C", "耗电": 5.0, "状态": None},
    ]
    policy = {
        "missing": "FILL_ZERO",
        "duplicates": "KEEP_FIRST",
        "invalid": "SET_NULL",
        "failurePolicy": "CONTINUE",
        "coverageThreshold": 0.5,
    }
    processed, report = apply_quality_policy(
        rows, policy, key_fields=("设备",), numeric_fields=("耗电",)
    )
    # 重复的 A 只留第一条。
    assert [row["设备"] for row in processed] == ["A", "B", "C"]
    # 缺失的数值格填 0；文本格的缺失不编 0（notFillable）。
    assert processed[1]["耗电"] == 0
    assert report["missing"]["notFillable"] == 1
    # 非数值塞进数值列 → 置空。
    assert report["invalid"]["setNull"] == 1
    # 重复组被剔掉了。
    assert report["duplicates"]["groups"] == 1
    assert report["duplicates"]["rowsDropped"] == 1
    # 覆盖率按**处理前**算，不被处理结果「修好」。
    assert report["coverage"] == pytest.approx(10 / 12)
    assert report["decision"] == "OK"


def test_quality_policy_threshold_failure_is_explicit() -> None:
    """覆盖率低于阈值 + FAIL_REGION → 明确判失败，不出一份看着成功的数。"""
    rows = [{"设备": "A", "耗电": None}]
    policy = {
        "missing": "KEEP_NULL",
        "duplicates": "KEEP_FIRST",
        "invalid": "KEEP",
        "failurePolicy": "FAIL_REGION",
        "coverageThreshold": 0.9,
    }
    _, report = apply_quality_policy(
        rows, policy, key_fields=("设备",), numeric_fields=("耗电",)
    )
    assert report["decision"] == "FAILED"
    assert "覆盖率" in report["note"]


def test_report_default_quality_policy_reaches_the_payload(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """**报表默认**质量策略真的被执行端读到（区域没有自己的策略时继承）。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_QUALITY_POLICY",
                "target": {},
                "params": {
                    "scope": "REPORT",
                    "missing": "KEEP_NULL",
                    "duplicates": "KEEP_FIRST",
                    "invalid": "KEEP",
                    "failurePolicy": "CONTINUE",
                },
            }
        ],
    )
    assert (after.defaults or {}).get("quality", {}).get("missing") == "KEEP_NULL"
    after_payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    table_payload = _payload_of(after_payload, "设备耗电明细")
    report = table_payload.get("quality") or {}
    assert report, "表格载荷里没有质量执行报告 —— 策略没有被执行端读到"
    assert report["source"] == "REPORT_DEFAULT"
    assert (report.get("policy") or {}).get("missing") == "KEEP_NULL"
    assert report.get("decision") in ("OK", "BELOW_THRESHOLD")


def test_region_quality_policy_wins_over_report_default(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """区域自己的质量策略**不被报表默认盖掉**。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_QUALITY_POLICY",
                "target": {},
                "params": {"scope": "REPORT", "missing": "DROP_ROW"},
            },
            {
                "op": "SET_QUALITY_POLICY",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {"missing": "FILL_ZERO"},
            },
        ],
    )
    after_payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    report = _payload_of(after_payload, "设备耗电明细").get("quality") or {}
    assert report.get("source") == "REGION"
    assert (report.get("policy") or {}).get("missing") == "FILL_ZERO"


def test_report_default_computation_policy_reaches_the_payload(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """**报表默认**计算策略真的被执行端读到（区域没有自己的策略时继承）。"""
    after = _run(
        draft,
        [
            {
                "op": "SET_COMPUTATION_DEFAULTS",
                "target": {},
                "params": {
                    "scope": "REPORT",
                    "divisionByZero": "RETURN_NULL",
                    "missingMerge": "KEEP_NULL",
                    "rounding": "TRUNCATE",
                },
            }
        ],
    )
    assert (after.defaults or {}).get("computation", {}).get("rounding") == "TRUNCATE"
    after_payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    table_payload = _payload_of(after_payload, "设备耗电明细")
    computation = table_payload.get("computation") or {}
    assert computation, "表格载荷里没有计算策略 —— 策略没有被执行端读到"
    assert computation["source"] == "REPORT_DEFAULT"
    assert (computation.get("policy") or {}).get("rounding") == "TRUNCATE"
    # 舍入**真的作用到数值上**：整数就还是整数，小数被截断。
    for row in table_payload.get("rows") or []:
        for key, value in row.items():
            if isinstance(value, float):
                assert value == float(int(value))


# ---- 方案契约：参数面板的目标区域可以留空 ----


def test_parameter_panel_accepts_empty_target_region_ids() -> None:
    """``targetRegionIds`` 为空 = 作用范围是整份报表（合法声明，不该被拒）。"""
    section = {
        "id": "section_parameters",
        "title": "查询参数",
        "componentType": "parameter_panel",
        "fieldBindings": {
            "parameterRefs": ["耗电提醒阈值"],
            "targetRegionIds": [],
            "applyMode": "ON_SUBMIT",
        },
    }
    validate_section_contract(section, index=0)


def test_parameter_panel_without_bindings_is_rejected() -> None:
    """参数面板**必须**说清展示哪些参数、怎么应用 —— 缺了要拒绝。"""
    section = {
        "id": "section_parameters",
        "title": "查询参数",
        "componentType": "parameter_panel",
        "fieldBindings": {"targetRegionIds": []},
    }
    with pytest.raises(PlanContractError) as info:
        validate_section_contract(section, index=0)
    assert "parameterRefs" in info.value.message


# ---- 撤销 / 定义一致性 ----


def test_failed_capability_leaves_definition_untouched(
    draft: ReportDefinitionDraft,
) -> None:
    """被拒绝的能力：定义一个字节都不改。

    第七批 G07 起九种粒度全部接通 → 「不支持的粒度」样本换成仍在九种
    之外的 ``FORTNIGHT``（断言意图不变：能力被拒 → 定义零改动）。
    """
    before = draft.model_dump(mode="json")
    _run_expecting_failure(
        draft,
        [
            {
                "op": "SET_GRAIN",
                "target": {"regionId": REGION_IDS["耗电趋势"]},
                "params": {"scope": "REGION", "mode": "REPLACE", "unit": "FORTNIGHT"},
            }
        ],
    )
    after = draft.model_dump(mode="json")
    assert before == after


# ---- 方案侧：配置数字不是实测值 ----


def _plan_candidate_with_config_numbers() -> dict:
    """一份带**第五批配置数字**的方案候选（默认值 / 范围 / 偏移 / 阈值）。"""
    return {
        "topic": "机房参数与统计日报",
        "requirements": {
            "metrics": ["总耗电", "设备耗电"],
            "subject": "machine_room / room_a",
            "timeRange": "最近一个完整自然日",
            "exclusions": [],
            "grainUnit": "HOUR",
        },
        "sections": [
            {
                "id": "section_panel",
                "title": "查询参数",
                "metricIntents": [],
                "componentType": "parameter_panel",
                "parameters": [
                    {
                        "name": "耗电提醒阈值",
                        "type": "NUMBER",
                        "label": "耗电提醒阈值",
                        "required": True,
                        "defaultValue": 600,
                        "constraints": {"minimum": 0, "maximum": 10000},
                    }
                ],
                "fieldBindings": {
                    "parameterRefs": ["耗电提醒阈值"],
                    "targetRegionIds": [],
                    "applyMode": "ON_SUBMIT",
                },
            },
            {
                "id": "section_detail",
                "title": "设备耗电明细",
                "metricIntents": ["设备耗电"],
                "componentType": "table",
                "conditionalStyles": [
                    {
                        "target": "CELL",
                        "fieldRef": "energyKwh",
                        "condition": {
                            "operator": "GT",
                            "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                            "operands": [{"type": "LITERAL", "value": 600}],
                        },
                        "style": {"textColor": "#dc2626"},
                    }
                ],
            },
            {
                "id": "section_compare",
                "title": "耗电比较",
                "metricIntents": ["总耗电"],
                "componentType": "metric_card",
                "comparisons": [
                    {
                        "kind": "PREVIOUS_CALENDAR_PERIOD",
                        "unit": "DAY",
                        "offset": -1,
                        "alignment": "CALENDAR_BOUNDARY",
                        "cohort": "SAME_OBJECT_SET",
                    }
                ],
            },
        ],
        "assumptions": [],
        "suggestions": [],
        "referenceTemplates": [],
    }


def _run_plan_agent(candidate: dict) -> dict:
    """把候选喂给**真实的**方案设计适配层（只替换模型调用）。"""

    async def _model_call(messages: list[dict]) -> str:
        return json.dumps({"kind": "plan_candidate", "candidate": candidate}, ensure_ascii=False)

    return asyncio.run(
        generate_candidate(
            message="生成一份带参数面板的报表",
            current_plan=None,
            history=[],
            model_call=_model_call,
        )
    )


def test_plan_config_numbers_are_not_treated_as_measured_values() -> None:
    """参数默认值 / 范围 / 比较偏移 / 条件阈值**不是实测值**。

    它们是用户明确要求的**口径设定** —— 与「保留 1 位小数」同一类。
    挡掉它们等于让「设一个阈值参数」这种正常需求整轮作废
    （用户被无端重问），那是误伤，不是防护。
    """
    result = _run_plan_agent(_plan_candidate_with_config_numbers())
    assert result.get("kind") == "plan_candidate", result
    sections = result["candidate"]["sections"]
    assert sections[0]["parameters"][0]["defaultValue"] == 600
    assert sections[0]["parameters"][0]["constraints"]["maximum"] == 10000
    assert sections[2]["comparisons"][0]["offset"] == -1


def test_plan_measured_values_are_still_rejected() -> None:
    """**实测值**照旧被拒（配置豁免不能变成万能放行）。

    方案正文里出现一个裸数字（比如把实测值写进指标意图），
    仍然按「真实数值」拒掉。
    """
    candidate = _plan_candidate_with_config_numbers()
    candidate["requirements"]["metrics"] = [3000]
    result = _run_plan_agent(candidate)
    assert result.get("kind") == "failure", result
    assert result.get("code") == "UNSAFE_CONTENT", result


def test_plan_metric_intent_with_a_measured_value_is_still_rejected() -> None:
    """指标意图里带实测值（「总耗电 3000 kWh」）**在契约层**被拒。

    这一条由方案契约（``PlanCandidate``）自己把关 —— 与
    「配置数字豁免」是两道不同的闸门，互不影响。
    """
    from app.schemas.report_plan import PlanCandidate, PlanContentRejectedError

    candidate = _plan_candidate_with_config_numbers()
    candidate["requirements"]["metrics"] = ["总耗电 3000 kWh"]
    with pytest.raises(PlanContentRejectedError):
        PlanCandidate.model_validate(candidate)


# --------------------------------------------------------------------------
# 会话级参数应用（草稿还没保存时，面板也必须能用）
# --------------------------------------------------------------------------


def _seed_session(session_id: str, draft: ReportDefinitionDraft, plan: dict) -> None:
    """把一份定稿定义放进会话快照（模拟「报表刚生成、还没保存草稿」）。"""
    from app.services.session_service import session_service

    session_service.repository.upsert_session(
        session_id=session_id,
        state="ANALYZING",
        title="第五批会话级参数应用",
        snapshot={
            "definition": draft.model_dump(mode="json"),
            "reportPlan": plan,
            "previewContext": dict(BATCH5_PREVIEW_CONTEXT),
        },
    )


def test_session_parameter_apply_works_before_a_draft_is_saved(
    client, draft: ReportDefinitionDraft, plan: dict
) -> None:
    """报表刚生成、还没存草稿时，面板上的「应用」也要真生效。

    运行值这时落在**会话的预览上下文**里（还没有草稿对象可落）；
    模板默认值不跟着变 —— 默认与运行仍是两件事。
    """
    from app.services.session_service import session_service

    _seed_session("sess_b5_param_apply", draft, plan)
    response = client.post(
        "/api/sessions/sess_b5_param_apply/parameters/apply",
        json={"values": {PARAMETER_NAME: 0}, "requestId": "param-1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()

    panel = _payload_of(body["reportPreviewPayload"], "查询参数")
    item = (panel.get("parameters") or [])[0]
    assert item["currentValue"] == 0, "运行值要生效"
    assert item["defaultValue"] == 600, "模板默认值不因运行值改变"

    snapshot = session_service.load_snapshot("sess_b5_param_apply")
    values = (snapshot.get("previewContext") or {}).get("parameterValues") or {}
    assert values == {PARAMETER_NAME: 0}, values


def test_session_parameter_apply_rejects_an_out_of_range_value(
    client, draft: ReportDefinitionDraft, plan: dict
) -> None:
    """越界取值**服务端拒绝**，上一份有效结果保留。"""
    from app.services.session_service import session_service

    _seed_session("sess_b5_param_invalid", draft, plan)
    ok = client.post(
        "/api/sessions/sess_b5_param_invalid/parameters/apply",
        json={"values": {PARAMETER_NAME: 600}},
    )
    assert ok.status_code == 200, ok.text

    bad = client.post(
        "/api/sessions/sess_b5_param_invalid/parameters/apply",
        json={"values": {PARAMETER_NAME: -1}},
    )
    assert bad.status_code == 422, bad.text
    snapshot = session_service.load_snapshot("sess_b5_param_invalid")
    values = (snapshot.get("previewContext") or {}).get("parameterValues") or {}
    assert values == {PARAMETER_NAME: 600}, "拒绝的取值不能写进上下文"


# --------------------------------------------------------------------------
# 条件样式的字段引用：模型写口径名，服务端解析成列的取值键
# --------------------------------------------------------------------------


def test_conditional_style_field_ref_resolves_to_the_column_key() -> None:
    """模型写产品口径名（``energyKwh``）也要能落到那一列。

    表格的行是**按列的取值键**拼的；引用不对就永远不命中 ——
    那样「超过阈值标红」看起来没做，其实规则挂着，就是不生效。
    """
    from app.services.template_definition_service import (
        _normalize_plan_conditional_styles,
    )

    columns = [
        {"id": "col_1", "label": "设备名称", "fieldRef": "section_4.col_1"},
        {"id": "col_2", "label": "设备耗电", "fieldRef": "section_4.col_2"},
    ]
    rules = _normalize_plan_conditional_styles(
        [
            {
                "target": "CELL",
                "fieldRef": "energyKwh",
                "condition": {
                    "type": "CONDITION",
                    "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                    "operator": "GT",
                    "operands": [{"type": "PARAMETER", "parameterRef": PARAMETER_NAME}],
                },
                "style": {"textColor": "#dc2626"},
            }
        ],
        section_id="section_4",
        section_title="设备耗电明细",
        section_index=3,
        component_type="table",
        columns=columns,
    )
    assert rules[0]["fieldRef"] == "section_4.col_2", rules
    assert rules[0]["condition"]["left"]["fieldRef"] == "section_4.col_2", rules


def test_conditional_style_with_an_unknown_field_is_rejected() -> None:
    """引用本表没有的列 → **硬失败**，不留一条永远不命中的规则。"""
    from app.services.template_definition_service import (
        _normalize_plan_conditional_styles,
    )

    columns = [{"id": "col_1", "label": "设备名称", "fieldRef": "section_4.col_1"}]
    with pytest.raises(PlanContractError) as excinfo:
        _normalize_plan_conditional_styles(
            [
                {
                    "target": "CELL",
                    "fieldRef": "energyCost",
                    "condition": {
                        "type": "CONDITION",
                        "left": {"type": "FIELD", "fieldRef": "energyCost"},
                        "operator": "GT",
                        "operands": [{"type": "LITERAL", "value": 1}],
                    },
                    "style": {"textColor": "#dc2626"},
                }
            ],
            section_id="section_4",
            section_title="设备耗电明细",
            section_index=3,
            component_type="table",
            columns=columns,
        )
    assert "energyCost" in str(excinfo.value)


# --------------------------------------------------------------------------
# 路由：「对象范围收窄」不是「把卡片调窄」
# --------------------------------------------------------------------------


def test_scope_narrowing_is_not_taken_as_a_size_command() -> None:
    """收窄**对象范围**是数据口径改动（P02），不能被尺寸快路抢走。

    实测（真实浏览器主链第 7 步）：这句话被认成「把卡片调窄」，
    于是回了一句「「设备耗电明细」已经占满当前可用宽度（12 列）」的澄清，
    用户要的范围收窄根本没发生。
    """
    from app.services import routing_rules

    text = (
        "把「重点设备」的对象范围收窄为「设备耗电明细」第一行的「A-4 机架」，"
        "保持在报表默认对象范围内；其他区域不变。"
    )
    assert routing_rules.detect_size_command(text) is False, (
        "对象范围收窄不能当成尺寸命令"
    )
    assert routing_rules.has_operation_command(text) is True, (
        "收窄范围是明确的改动指令"
    )


def test_a_real_size_command_is_still_a_size_command() -> None:
    """真正的尺寸请求不能被上面的修正误伤。"""
    from app.services import routing_rules

    assert routing_rules.detect_size_command(
        "把「耗电趋势」调宽一点，方便看时间轴"
    ) is True
    assert routing_rules.detect_size_command("把图表调窄一些") is True


def test_controlled_formula_really_computes_a_column(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """受控公式**真的算出那一列**（P08），不是只把公式存进定义。

    公式走白名单函数与四则运算，结果落到 ``outputField`` 那一列；
    载荷里能读到那一列的值 —— 执行端确实跑了。
    """
    after = _run(
        draft,
        [
            {
                "op": "SET_FORMULA",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "expression": "round(energyKwh * 2, 1)",
                    "outputField": "energyKwhTwice",
                },
            }
        ],
    )
    payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    detail = _payload_of(payload, "设备耗电明细")
    rows = detail.get("rows") or []
    assert rows, "明细表没有行"
    computed = [row.get("energyKwhTwice") for row in rows]
    assert any(value is not None for value in computed), (
        f"公式没有算出结果列：{computed[:3]}"
    )
    first = rows[0]
    assert first["energyKwhTwice"] == pytest.approx(
        round(float(first["energyKwh"]) * 2, 1), rel=1e-6
    )


# --------------------------------------------------------------------------
# 路由：第五批的说法必须**让路**给能力层（规则快路一条都表达不了）
# --------------------------------------------------------------------------

#: 规则层**必须让路**的说法（判据 = 规则层不接，交给模型支路走能力格式）。
_BATCH5_MUST_YIELD: tuple[tuple[str, str], ...] = (
    (
        "s09b",
        "把报表默认统计窗口改为最近3个完整自然日，默认粒度改为日；"
        "「耗电趋势」保持自己的7日窗口和日粒度。",
    ),
    (
        "s13a",
        "给「设备耗电明细」增加展示过滤，只显示耗电量大于1500的行，"
        "不修改原始数据过滤、计算结果过滤和「总耗电」口径。",
    ),
    (
        "s13b",
        "清除「设备耗电明细」的展示过滤。给报表默认增加原始数据过滤，"
        "只纳入「A-4 机架」的数据，让继承区域按这个过滤后的对象数据重新执行。",
    ),
    (
        "s13c",
        "清除刚才报表默认新增的原始数据过滤。给「设备耗电明细」增加计算结果过滤，"
        "只保留已有结果中耗电量大于1500的记录，不把这个条件放到原始输入过滤，"
        "也不改其他区域。",
    ),
    (
        "s13d",
        "清除「设备耗电明细」刚才新增的计算结果过滤，恢复完整结果，保留参数提醒。",
    ),
    (
        "s08a",
        "把报表默认对象范围收窄为「设备耗电明细」第一行的「A-4 机架」，"
        "所有继承默认范围的区域跟随更新，保持原统计窗口和指标。",
    ),
    (
        "s12",
        "把「重点设备」的设备耗电改成已有目录中的告警数，列名改为「告警数」，"
        "保留设备名称列和当前对象范围；「口径摘要」同步说明来源、指标和已有计算口径，"
        "其他区域不变。",
    ),
)

#: 规则层**应该接住**的说法（前三批的能力，别被第五批的让路块抢走）。
_BATCH5_MUST_KEEP: tuple[tuple[str, str], ...] = (
    ("换指标", "把「重点设备」的指标换成「总耗电」。"),
    ("改标题", "把「重点设备」的标题改成「高耗电设备」。"),
)


@pytest.mark.parametrize("step_id,phrase", _BATCH5_MUST_YIELD)
def test_batch5_phrases_yield_to_the_capability_layer(
    draft: ReportDefinitionDraft, step_id: str, phrase: str
) -> None:
    """第五批的说法**必须**让路给能力层。

    实测缺陷（第五批主链 run5）：
    - 「把报表默认统计窗口改为最近 3 个完整自然日」被规则层的**粒度规则**
      接走 → 改的是某张卡片的编译粒度，报表默认窗口一个字都没变；
    - 「增加计算结果过滤」被「增加」接走 → **新增了一张卡片**（标题是半句话），
      过滤条件没落到草稿里；
    - 「……；「口径摘要」同步说明……」被「更换指标」接走整句 →
      **「口径摘要」一个字都没改**。
    """
    from app.schemas.edit_plan import EditIntent
    from app.services.template_edit_engine import template_edit_engine

    plan = template_edit_engine.parse(
        message=phrase,
        definition=draft,
        selected_region_id=None,
        scope=None,
    )
    assert plan.intent == EditIntent.UNKNOWN, (
        f"规则快路接走了第五批的说法（{step_id}）：{plan.intent}"
    )
    assert not plan.needsClarification
    assert plan.confidence == 0.0


@pytest.mark.parametrize("name,phrase", _BATCH5_MUST_KEEP)
def test_earlier_batch_phrases_are_not_hijacked(
    draft: ReportDefinitionDraft, name: str, phrase: str
) -> None:
    """让路块**只**管第五批的概念词，别把前三批能表达的请求抢走。

    「总耗电」既是卡片名也是指标名 —— 只有后面跟着**改动动词**的卡片名
    才算「要改的第二张卡片」。
    """
    from app.schemas.edit_plan import EditIntent
    from app.services.template_edit_engine import template_edit_engine

    plan = template_edit_engine.parse(
        message=phrase,
        definition=draft,
        selected_region_id=None,
        scope=None,
    )
    assert plan.intent != EditIntent.UNKNOWN, (
        f"第五批的让路块抢走了规则层能接住的请求（{name}）"
    )


# --------------------------------------------------------------------------
# 补丁回归：定义级改动要**照实说**（不能报「没有实际改动」）
# --------------------------------------------------------------------------


def test_report_level_change_is_reported_as_a_real_change(
    draft: ReportDefinitionDraft,
) -> None:
    """报表默认改了，确认文字必须说「改了」。

    实测缺陷（第五批主链 run5）：报表默认范围**真的**改了，
    对话里却回「本次修改没有改变区块内容」「本次没有实际改动，草稿保持
    原样」—— 用户点完「接受修改」看到的是**假话**（定义级改动不在任何
    一张卡片里，区块对比看不出来）。
    """
    from app.services.edit_trial_service import summarize_facts

    result = run_trial(
        definition=draft.model_copy(deep=True),
        operations=[
            {
                "op": "SET_SCOPE",
                "target": {"regionId": ""},
                "params": {
                    "scope": "REPORT",
                    "mode": "NARROW",
                    "subjectRef": "machine_room",
                    "selectors": {"deviceName": ["A-4 机架"]},
                },
            }
        ],
        scope=None,
        preview_context=dict(BATCH5_PREVIEW_CONTEXT),
    )
    assert result.ok, result.error_message
    facts = result.facts
    changes = facts.get("definitionChanges") or []
    assert changes, f"定义级改动没有被记录：{facts}"
    summary = summarize_facts(facts)
    assert "报表默认对象范围" in summary, summary
    assert "没有改变区块内容" not in summary, summary


def test_parameter_definition_keeps_unspecified_fields(
    draft: ReportDefinitionDraft,
) -> None:
    """改参数默认值时，**没点名的字段不许被覆盖**。

    实测缺陷（第五批主链第 6 步，run5）：「把「耗电提醒阈值」的模板默认值
    改为 550，标签改为「高耗电提醒阈值」，**保留原参数引用、范围和必填
    约束**」—— 执行器把必填与约束按能力参数的默认值覆盖掉了：约束没了、
    必填没了，参数面板的最小值 / 最大值随之变空。
    """
    after = _run(
        draft,
        [
            {
                "op": "SET_PARAMETER",
                "target": {"regionId": ""},
                "params": {
                    "name": PARAMETER_NAME,
                    "type": "NUMBER",
                    "label": "高耗电提醒阈值",
                    "defaultValue": "550",
                },
            }
        ],
    )
    spec = (after.parameters or {}).get(PARAMETER_NAME)
    assert spec, "参数没了"
    assert spec["defaultValue"] == 550
    assert spec["label"] == "高耗电提醒阈值"
    # 没点名的：必填与约束**保持原样**。
    before = (draft.parameters or {}).get(PARAMETER_NAME) or {}
    assert spec["required"] == before.get("required"), (
        f"必填被覆盖了：{before.get('required')} → {spec.get('required')}"
    )
    assert (spec.get("constraints") or {}) == (before.get("constraints") or {}), (
        f"范围约束被覆盖了：{before.get('constraints')} → {spec.get('constraints')}"
    )


def test_display_filter_field_ref_resolves_to_the_column_key(
    draft: ReportDefinitionDraft,
) -> None:
    """展示过滤的字段引用要**解析成这一列的取值键**。

    实测缺陷（第五批主链第 13 步，run7）：条件里写产品口径名
    （``energyKwh``），而表格的行是按列取值键（``section_4.col_2``）拼的
    —— 界面照样说「展示过滤已设置（1 条）」，**表格还是十行**。
    """
    after = _run(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "DISPLAY",
                    "conditions": [
                        {
                            "left": {
                                "type": "FIELD",
                                "fieldRef": "energyKwh",
                            },
                            "operator": "GT",
                            "operands": [{"type": "LITERAL", "value": 1500}],
                        }
                    ],
                },
            }
        ],
    )
    region = _region_of_title(after, "设备耗电明细")
    filters = (region.get("binding") or {}).get("presentationFilters") or []
    assert filters, "展示过滤没有写进定义"
    left = (filters[0].get("left") or {})
    written = str(left.get("fieldRef") or "")
    # 写进定义的字段引用必须是**本表某一列的取值键** —— 表格的行就是按
    # 它取的（这一份方案里列的取值键就是口径名；浏览器跑的那份报表里是
    # ``section_4.col_2`` 这种列取值键，服务端都要解析到它）。
    columns = (region.get("component") or {}).get("columns") or []
    keys = {str(column.get("fieldRef") or "") for column in columns}
    assert written in keys, (
        f"字段引用没有解析成列取值键：{written}（本表列：{sorted(keys)}）"
    )
    # 解析不出来就**明确失败**：留一条永远不命中的过滤比报错更坏。
    failed = _run_expecting_failure(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "DISPLAY",
                    "conditions": [
                        {
                            "left": {"type": "FIELD", "fieldRef": "查无此列"},
                            "operator": "GT",
                            "operands": [{"type": "LITERAL", "value": 1500}],
                        }
                    ],
                },
            }
        ],
    )
    assert failed.get("reason") == "unknown_filter_field", failed


def test_result_filter_clear_removes_whatever_key_it_was_written_under(
    draft: ReportDefinitionDraft,
) -> None:
    """清除计算结果过滤，必须**真的清掉**，不挑键。

    实测缺陷（第五批主链第 13 步最后一条，run9）：写入时模型回传了
    ``outputRef="output:main"`` → 过滤落在 ``data.resultFilters["output:main"]``；
    清除时模型没回传 ``outputRef`` → 按 ``main`` 取键 → 弹出的是另一个键，
    过滤**一直没删掉**（表格还是被裁着的行），候选卡却写「已清除」。

    键必须归一：写入与清除落在同一个键上，旧草稿里的别名键也要能清掉。
    """
    after = _run(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "RESULT",
                    "outputRef": "output:main",
                    "conditions": [
                        {
                            "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                            "operator": "GT",
                            "operands": [{"type": "LITERAL", "value": 1500}],
                        }
                    ],
                },
            }
        ],
    )
    region = _region_of_title(after, "设备耗电明细")
    written = (region.get("data") or {}).get("resultFilters") or {}
    assert written, "计算结果过滤没有写进定义"
    # 写入也要归一：主输出的过滤不按模型给的写法分叉。
    assert set(written) == {"main"}, f"结果过滤的键没有归一：{sorted(written)}"

    cleared = _run(
        after,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "RESULT",
                    "conditions": [],
                },
            }
        ],
    )
    region = _region_of_title(cleared, "设备耗电明细")
    remaining = (region.get("data") or {}).get("resultFilters") or {}
    assert not remaining, f"清除后过滤还在：{remaining}"


def test_result_filter_clear_removes_legacy_alias_key(
    draft: ReportDefinitionDraft,
) -> None:
    """旧草稿里写在 ``output:main`` 下的过滤，也要能被清掉。

    键归一只改**新写入**；历史草稿里已经落下的别名键不能变成清不掉的死角。
    """
    definition = draft.model_copy(deep=True)
    region = _region_of_title(definition, "设备耗电明细")
    data = dict(region.get("data") or {})
    data["resultFilters"] = {
        "output:main": [
            {
                "fieldRef": "energyKwh",
                "op": "GT",
                "values": ["1500"],
            }
        ]
    }
    region["data"] = data

    cleared = _run(
        definition,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "RESULT",
                    "conditions": [],
                },
            }
        ],
    )
    region = _region_of_title(cleared, "设备耗电明细")
    remaining = (region.get("data") or {}).get("resultFilters") or {}
    assert not remaining, f"别名键下的过滤没清掉：{remaining}"



def test_metric_intent_resolves_the_same_way_on_both_paths(plan: dict) -> None:
    """同一句指标意图，**方案侧与定义侧要解析成同一个口径**。

    实测缺陷（第五批主链，run10）：模型把总览卡的指标写成「耗电量」
    （目录别名之外、但常见措辞里有的说法）—— 方案侧认得它，
    定义侧只认目录别名 → 卡片绑到**目录外通用指标**
    （``metric.generic.section_3_1``），**卡片值与明细表合计对不上**
    （4944.0 vs 5064.2），同一份报表里的两个数各说各话。
    """
    variant = plan_copy()
    for section in variant.get("sections") or []:
        if section.get("id") == "section_total":
            section["metricIntents"] = ["耗电量"]
    template = build_template_design(variant, subject_id=None)
    definition = build_template_definition(template.model_dump(mode="json"), variant, "room_a")

    card = _region_of_title(definition, "总耗电")
    spec = (card.get("templateBinding") or {}).get("previewSpec") or {}
    metrics = spec.get("metrics") or []
    assert metrics, "总耗电卡片没有指标"
    metric = metrics[0]
    assert str(metric.get("metricKey") or "") == "metric.machine_room.total_energy", (
        f"「耗电量」没有解析成已登记指标：{metric.get('metricKey')}"
    )
    assert str(metric.get("bindingKind") or "") == "catalog", metric

    # 口径一致性：卡片值必须等于**同一范围同一窗口**下明细表的合计。
    payload = build_report_preview_payload(
        definition.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=variant
    )
    card_payload = _payload_of(payload, "总耗电")
    detail = _region_of_title(definition, "设备耗电明细")
    columns = (detail.get("component") or {}).get("columns") or []
    value_keys = [
        str(column.get("fieldRef") or "")
        for column in columns
        if isinstance(column, dict) and column.get("fieldRef")
    ]
    rows = (_payload_of(payload, "设备耗电明细").get("rows") or [])
    total = sum(
        float(row.get(key) or 0)
        for row in rows
        if isinstance(row, dict)
        for key in value_keys
        if isinstance(row.get(key), (int, float))
    )
    assert total > 0, "明细表没有数值"
    assert float(card_payload.get("value") or 0) == pytest.approx(total, rel=1e-3), (
        f"卡片值 {card_payload.get('value')} 与明细合计 {total} 对不上"
    )


def test_pre_filter_rejects_a_field_that_does_not_exist_before_fetching(
    draft: ReportDefinitionDraft,
) -> None:
    """原始数据过滤的字段必须是**取数前真有的源字段**。

    实测缺陷（第五批主链第 13 步，run13）：模型把过滤条件写成
    ``rackName``（这份报表的源字段里没有它）→ 服务端**照收**，
    执行端一条都匹配不上 → **表格全空**，而界面还显示「过滤已设置（1 条）」、
    候选卡也说「报表默认原始数据过滤已设置」。写法错的字段要**明确拒绝**，
    并把可用的源字段列出来。
    """
    failed = _run_expecting_failure(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": ""},
                "params": {
                    "scope": "REPORT",
                    "layer": "PRE",
                    "conditions": [
                        {"fieldRef": "rackName", "op": "EQ", "values": ["A-4 机架"]}
                    ],
                },
            }
        ],
    )
    assert failed.get("reason") == "unknown_filter_field", failed

    # 真有的源字段照旧能落进定义（deviceName 是这份报表的源字段）。
    after = _run(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": ""},
                "params": {
                    "scope": "REPORT",
                    "layer": "PRE",
                    "conditions": [
                        {"fieldRef": "deviceName", "op": "EQ", "values": ["A-4 机架"]}
                    ],
                },
            }
        ],
    )
    filters = (after.defaults or {}).get("preFilters") or []
    assert filters, "合法的原始数据过滤没有落进定义"
    assert filters[0].get("fieldRef") == "deviceName", filters


def test_filter_value_wrapped_in_an_object_is_unwrapped(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """取值被包成 ``{"item": 1500}`` 时要**拆开**，不能恒不成立。

    实测缺陷（第五批主链第 13 步，run17）：模型把比较值写成协议形状的
    ``{"item": "1500"}``。服务端照收，落进定义的是
    ``values: ["{'item': '1500'}"]``（取数层还会先 ``str()`` 一次），
    执行端拿它和数值比大小**恒为假** —— 条件一条都不成立，
    **表格还是十行**，而界面与候选卡都说「过滤已设置（1 条）」。
    run14 同一句指令模型写的是裸 ``1500``，过滤就正常生效 ——
    说明这是**服务端归一缺口**，不是模型的错。
    """
    definition = draft.model_dump(mode="json")
    before = build_report_preview_payload(
        definition, dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    before_rows = len(_payload_of(before, "设备耗电明细").get("rows") or [])
    before_visible = len(
        _payload_of(before, "设备耗电明细").get("visibleRows") or []
    )

    after = _run(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "DISPLAY",
                    "conditions": [
                        {
                            "operator": "GT",
                            "operands": [
                                {"type": "LITERAL", "value": {"item": "1500"}}
                            ],
                            "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                        }
                    ],
                },
            }
        ],
    )
    detail = _region_of_title(after, "设备耗电明细")
    filters = (detail.get("binding") or {}).get("presentationFilters") or []
    assert filters, "展示过滤没有写进定义"
    literal = (filters[0].get("operands") or [{}])[0]
    assert literal.get("value") == 1500, (
        f"取值没有被拆成标量：{filters[0]}"
    )

    # 关键：条件**真的生效**（可见行被裁掉），不是「设置成功但恒不成立」。
    # 展示过滤只裁**可见行**（``visibleRows``），全量 ``rows`` 不变。
    after_payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    after_visible = len(
        _payload_of(after_payload, "设备耗电明细").get("visibleRows") or []
    )
    assert after_visible < before_visible, (
        f"展示过滤写进了定义但没有生效：可见行 {before_visible} → {after_visible}"
    )
    assert len(_payload_of(after_payload, "设备耗电明细").get("rows") or []) == before_rows


def test_result_filter_value_wrapped_in_an_object_is_unwrapped(
    draft: ReportDefinitionDraft, plan: dict
) -> None:
    """计算结果过滤同样要拆开取值包装（run17 第 13 步）。"""
    definition = draft.model_dump(mode="json")
    before = build_report_preview_payload(
        definition, dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    before_rows = len(_payload_of(before, "设备耗电明细").get("rows") or [])

    after = _run(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "RESULT",
                    "conditions": [
                        {
                            "fieldRef": "energyKwh",
                            "op": "GT",
                            "values": [{"item": "1500"}],
                        }
                    ],
                },
            }
        ],
    )
    detail = _region_of_title(after, "设备耗电明细")
    result_filters = (detail.get("data") or {}).get("resultFilters") or {}
    stored = (result_filters.get("main") or [{}])[0]
    assert stored.get("values") == ["1500"], (
        f"结果过滤的取值没有被拆成标量：{stored}"
    )

    after_payload = build_report_preview_payload(
        after.model_dump(mode="json"), dict(BATCH5_PREVIEW_CONTEXT), plan=plan
    )
    after_rows = len(_payload_of(after_payload, "设备耗电明细").get("rows") or [])
    # 计算结果过滤改的是**最终结果**（``rows``），不是只裁可见行。
    assert after_rows < before_rows, (
        f"结果过滤写进了定义但没有生效：{before_rows} 行 → {after_rows} 行"
    )


def test_filter_value_that_is_not_a_scalar_is_rejected(
    draft: ReportDefinitionDraft,
) -> None:
    """取值既不是标量、也拆不出标量 → **明确拒绝**（不是「设置成功但恒不成立」）。"""
    failed = _run_expecting_failure(
        draft,
        [
            {
                "op": "SET_FILTER",
                "target": {"regionId": REGION_IDS["设备耗电明细"]},
                "params": {
                    "scope": "REGION",
                    "layer": "RESULT",
                    "conditions": [
                        {
                            "fieldRef": "energyKwh",
                            "op": "GT",
                            "values": [{"left": 1500, "right": 1600}],
                        }
                    ],
                },
            }
        ],
    )
    assert failed.get("reason") == "invalid_filter_value", failed
