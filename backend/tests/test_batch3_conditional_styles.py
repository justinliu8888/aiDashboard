"""第三批能力（CS01–CS04 / VS01 / RP01–RP03 / DQ01）的**契约与试做**断言。

为什么要有这个文件
------------------
第三批的能力（条件样式 / 条件显示 / 展示策略 / 质量项）在落地时**没有**
自己的单测：出问题时只能靠真实模型的一轮往返暴露，现场反馈是
「这次修改的排版参数还不合法」——看不出是契约写错还是模型写错。

这个文件把三件事钉死：

1. **等价写法必须能用**（现场实证的真实模型写法）：
   * 扁平条件 ``{'fieldRef': ..., 'operator': ..., 'value': ...}``；
   * ``operands`` 写成对象 ``{'item': {...}}``（列表被序列化成对象）；
   * 表达式漏写 ``type``（靠判别键 fieldRef / parameterRef / value 认）；
   * ``priority`` 写成字符串 ``"100"``；
   * ``rules`` 复数、规则字段摊在参数顶层、``visibility`` / ``renderPolicy``
     / ``dataQuality`` 包一层。
   这些都是**同一个意思** —— 归一只做无损的还原，认不出照样报错。
2. **该拒的必须明确拒绝**（X04）：未登记字段 / 未登记参数 / 多行结果当单值 /
   取数前引用结果 / 系列级条件引用字段 / 百分比口径写错。
3. **条件样式只影响呈现**：数值、字段绑定、列样式一个字节都不动。

断言全部落在**能力层的真实执行**上（``run_trial`` 在草稿副本上跑），
不碰正式草稿。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.schemas.report_definition import ReportDefinitionDraft
from app.services.conditional_style_service import (
    normalize_conditional_style,
    normalize_visibility,
)
from app.services.edit_capabilities import contract as shared_contract
from app.services.edit_trial_service import run_trial

FIXTURE = Path(__file__).parent / "support" / "batch3_acceptance_definition.json"

REGION_CARD = "region_b3_online_rate"
REGION_TABLE = "region_b3_energy_detail"
REGION_RANK = "region_b3_energy_rank"
REGION_TREND = "region_b3_energy_trend"
REGION_NOTE = "region_b3_anomaly_note"
REGION_STATUS = "region_b3_status_check"
REGION_ZERO = "region_b3_zero_check"
REGION_QUALITY = "region_b3_data_quality"


@pytest.fixture()
def draft() -> ReportDefinitionDraft:
    return ReportDefinitionDraft.model_validate(json.loads(FIXTURE.read_text("utf-8")))


def _run(draft: ReportDefinitionDraft, op: str, region_id: str, params: dict):
    return run_trial(
        definition=draft,
        operations=[{"op": op, "target": {"regionId": region_id}, "params": params}],
    )


def _rule(**overrides) -> dict:
    rule = {
        "name": "在线率提醒",
        "target": "REGION",
        "condition": {
            "type": "CONDITION",
            "left": {"type": "FIELD", "fieldRef": "onlineRate"},
            "operator": "LT",
            "operands": [{"type": "LITERAL", "value": 0.9}],
        },
        "style": {"backgroundColor": "#FFF3E0"},
    }
    rule.update(overrides)
    return rule


def _region(definition, region_id: str) -> dict:
    for region in definition.regions or []:
        if region.get("id") == region_id:
            return region
    raise AssertionError(f"区域 {region_id} 不在定义里")


# --------------------------------------------------------------------------
# 1. 契约形状：文档里写的那份必须能用
# --------------------------------------------------------------------------

def test_documented_rule_shape_is_accepted(draft):
    """说明书里给出的完整示例，原样就能试做通过。"""
    result = _run(draft, "SET_CONDITIONAL_STYLE", REGION_CARD, {"rule": _rule()})
    assert result.ok, result.errors
    rules = _region(result.definition, REGION_CARD).get("conditionalStyles") or []
    assert len(rules) == 1
    assert rules[0]["name"] == "在线率提醒"
    assert rules[0]["target"] == "REGION"
    assert rules[0]["condition"]["operator"] == "LT"


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param(
            {
                "name": "在线率提醒",
                "target": "REGION",
                # 扁平写法（现场实证：模型第一轮就这么写的）
                "condition": {"fieldRef": "onlineRate", "operator": "LT", "value": "0.9"},
                "style": {"backgroundColor": "#FFF3E0"},
            },
            id="扁平条件",
        ),
        pytest.param(
            {
                "name": "在线率提醒",
                "target": "REGION",
                "condition": {
                    "type": "CONDITION",
                    "left": {"type": "FIELD", "fieldRef": "onlineRate"},
                    "operator": "LT",
                    # 列表被写成对象（现场实证：模型第二轮就这么写的）
                    "operands": {"item": {"type": "LITERAL", "value": "0.9"}},
                },
                "style": {"backgroundColor": "#FFF3E0"},
            },
            id="operands写成对象",
        ),
        pytest.param(
            {
                "name": "在线率提醒",
                "target": "REGION",
                "condition": {
                    "left": {"fieldRef": "onlineRate"},
                    "operator": "LT",
                    "operands": [{"value": 0.9}],
                },
                "style": {"backgroundColor": "#FFF3E0"},
            },
            id="表达式漏写type",
        ),
        pytest.param(
            {
                "name": "在线率提醒",
                "target": "REGION",
                "condition": {
                    "left": {"type": "FIELD", "fieldRef": "onlineRate"},
                    "operator": "LT",
                    "operands": [0.9],
                },
                "style": {"backgroundColor": "#FFF3E0"},
            },
            id="裸值操作数",
        ),
    ],
)
def test_equivalent_condition_shapes_are_accepted(draft, rule):
    """同一个意思的几种写法都必须能用（不是放水：是同一个意思）。"""
    result = _run(draft, "SET_CONDITIONAL_STYLE", REGION_CARD, {"rule": rule})
    assert result.ok, result.errors
    rules = _region(result.definition, REGION_CARD).get("conditionalStyles") or []
    assert rules
    condition = rules[0]["condition"]
    assert condition["left"] == {"type": "FIELD", "fieldRef": "onlineRate"}
    assert condition["operands"] == [{"type": "LITERAL", "value": 0.9}]


def test_priority_written_as_string_is_coerced(draft):
    """``priority: "100"`` 与 ``100`` 是同一个意思。"""
    result = _run(
        draft,
        "SET_CONDITIONAL_STYLE",
        REGION_CARD,
        {"rule": _rule(priority="100")},
    )
    assert result.ok, result.errors
    rules = _region(result.definition, REGION_CARD).get("conditionalStyles") or []
    assert rules[0]["priority"] == 100


def test_rules_plural_and_flat_params_are_accepted(draft):
    """``rules`` 复数、以及规则字段摊在参数顶层 —— 都是同一个意思。"""
    result = _run(
        draft,
        "SET_CONDITIONAL_STYLE",
        REGION_CARD,
        {"rules": [_rule()]},
    )
    assert result.ok, result.errors
    rules = _region(result.definition, REGION_CARD).get("conditionalStyles") or []
    assert len(rules) == 1


def test_visibility_params_accept_wrapped_shape(draft):
    """``{'visibility': {...}}`` 包一层也能落地。"""
    result = _run(
        draft,
        "SET_VISIBILITY",
        REGION_NOTE,
        {
            "visibility": {
                "mode": "CONDITIONAL",
                "stage": "AFTER_DATA",
                "condition": {
                    "left": {"type": "FIELD", "fieldRef": "totalAlarmCount"},
                    "operator": "GT",
                    "operands": [{"type": "LITERAL", "value": 0}],
                },
            }
        },
    )
    assert result.ok, result.errors
    visibility = _region(result.definition, REGION_NOTE).get("visibility") or {}
    assert visibility.get("mode") == "CONDITIONAL"
    assert visibility.get("stage") == "AFTER_DATA"


def test_visibility_stage_alias_is_accepted(draft):
    """``stage: "BEFORE"`` 与 ``BEFORE_DATA`` 是同一个意思。"""
    result = _run(
        draft,
        "SET_VISIBILITY",
        REGION_TREND,
        {
            "mode": "CONDITIONAL",
            "stage": "BEFORE",
            "condition": {
                "left": {"type": "PARAMETER", "parameterRef": "showTrend"},
                "operator": "EQ",
                "operands": [{"type": "LITERAL", "value": True}],
            },
        },
    )
    assert result.ok, result.errors
    visibility = _region(result.definition, REGION_TREND).get("visibility") or {}
    assert visibility.get("stage") == "BEFORE_DATA"


def test_render_policy_value_alias_is_accepted(draft):
    """``onEmpty: "PLACEHOLDER"`` 与 ``SHOW_PLACEHOLDER`` 是同一个意思。"""
    result = _run(
        draft,
        "SET_RENDER_POLICY",
        REGION_STATUS,
        {"onEmpty": "PLACEHOLDER", "emptyText": "当前范围暂无数据"},
    )
    assert result.ok, result.errors
    policy = _region(result.definition, REGION_STATUS).get("renderPolicy") or {}
    assert policy.get("onEmpty") == "SHOW_PLACEHOLDER"
    assert policy.get("emptyText") == "当前范围暂无数据"


def test_data_quality_fields_alias_is_accepted(draft):
    """``items`` 与 ``fields`` 是同一个意思。"""
    result = _run(
        draft,
        "SET_DATA_QUALITY_FIELDS",
        REGION_QUALITY,
        {"items": ["COVERAGE", "SOURCE_STATUS"], "showDetails": False},
    )
    assert result.ok, result.errors
    component = _region(result.definition, REGION_QUALITY).get("component") or {}
    assert component.get("fields") == ["COVERAGE", "SOURCE_STATUS"]
    assert component.get("showDetails") is False


# --------------------------------------------------------------------------
# 2. 该拒的必须明确拒绝（X04）
# --------------------------------------------------------------------------

def test_unknown_field_is_rejected(draft):
    """未登记的字段：明确拒绝，原稿不动。"""
    result = _run(
        draft,
        "SET_CONDITIONAL_STYLE",
        REGION_CARD,
        {
            "rule": _rule(
                condition={
                    "left": {"type": "FIELD", "fieldRef": "notRegistered"},
                    "operator": "LT",
                    "operands": [{"type": "LITERAL", "value": 1}],
                }
            )
        },
    )
    assert not result.ok
    reasons = {str(err.get("reason")) for err in result.errors}
    assert reasons & {"unknown_field", "unknown_single_value_field"}


def test_unknown_parameter_is_rejected(draft):
    """未登记的参数：明确拒绝。"""
    result = _run(
        draft,
        "SET_VISIBILITY",
        REGION_TREND,
        {
            "mode": "CONDITIONAL",
            "stage": "BEFORE_DATA",
            "condition": {
                "left": {"type": "PARAMETER", "parameterRef": "notAParameter"},
                "operator": "EQ",
                "operands": [{"type": "LITERAL", "value": True}],
            },
        },
    )
    assert not result.ok


def test_region_condition_on_multi_row_region_is_rejected(draft):
    """多行结果（表格）不能拿来做区域级单值比较。"""
    result = _run(
        draft,
        "SET_CONDITIONAL_STYLE",
        REGION_TABLE,
        {
            "rule": {
                "name": "整表规则",
                "target": "REGION",
                "condition": {
                    "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                    "operator": "GT",
                    "operands": [{"type": "LITERAL", "value": 500}],
                },
                "style": {"backgroundColor": "#FFF3E0"},
            }
        },
    )
    assert not result.ok
    reasons = {str(err.get("reason")) for err in result.errors}
    assert "multi_row_as_single_value" in reasons


def test_series_condition_with_field_is_rejected(draft):
    """系列级条件引用数据字段 = 需要隐式聚合 → 明确拒绝（协议缺口）。"""
    result = _run(
        draft,
        "SET_CONDITIONAL_STYLE",
        REGION_TREND,
        {
            "rule": {
                "name": "系列规则",
                "target": "SERIES",
                "fieldRef": "设备A",
                "condition": {
                    "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                    "operator": "GT",
                    "operands": [{"type": "LITERAL", "value": 500}],
                },
                "style": {"textColor": "#800080"},
            }
        },
    )
    assert not result.ok
    reasons = {str(err.get("reason")) for err in result.errors}
    assert "series_condition_requires_aggregation" in reasons


def test_before_data_condition_with_field_is_rejected(draft):
    """取数前不能引用结果字段。"""
    result = _run(
        draft,
        "SET_VISIBILITY",
        REGION_TREND,
        {
            "mode": "CONDITIONAL",
            "stage": "BEFORE_DATA",
            "condition": {
                "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                "operator": "GT",
                "operands": [{"type": "LITERAL", "value": 500}],
            },
        },
    )
    assert not result.ok


def test_percent_scale_mismatch_is_rejected(draft):
    """百分比字段的阈值必须用原始比率（0.9），写 90 明确拒绝。"""
    result = _run(
        draft,
        "SET_CONDITIONAL_STYLE",
        REGION_CARD,
        {
            "rule": _rule(
                condition={
                    "left": {"type": "FIELD", "fieldRef": "onlineRate"},
                    "operator": "LT",
                    "operands": [{"type": "LITERAL", "value": 90}],
                }
            )
        },
    )
    assert not result.ok
    reasons = {str(err.get("reason")) for err in result.errors}
    assert "percent_scale_mismatch" in reasons


def test_visibility_condition_must_be_present(draft):
    """mode=CONDITIONAL 却没有条件 → 明确拒绝（不许悄悄当 ALWAYS）。"""
    result = _run(draft, "SET_VISIBILITY", REGION_NOTE, {"mode": "CONDITIONAL"})
    assert not result.ok


# --------------------------------------------------------------------------
# 3. 条件样式只影响呈现
# --------------------------------------------------------------------------

def test_conditional_style_does_not_change_values_or_binding(draft):
    """加规则前后：字段绑定、列样式、格式一个字节都不动。"""
    before = _region(draft, REGION_TABLE)
    result = _run(
        draft,
        "SET_CONDITIONAL_STYLE",
        REGION_TABLE,
        {
            "rule": {
                "name": "高耗电",
                "target": "CELL",
                "fieldRef": "energyKwh",
                "condition": {
                    "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                    "operator": "GT",
                    "operands": [{"type": "LITERAL", "value": 500}],
                },
                "style": {"textColor": "#FF0000"},
            }
        },
    )
    assert result.ok, result.errors
    after = _region(result.definition, REGION_TABLE)
    assert after["component"]["columns"] == before["component"]["columns"]
    assert after.get("format") == before.get("format")
    assert after.get("binding") == before.get("binding")
    assert after.get("data") == before.get("data")
    rules = after.get("conditionalStyles") or []
    assert len(rules) == 1 and rules[0]["target"] == "CELL"


def test_clear_conditional_styles_removes_only_rules(draft):
    """清除条件样式：只动规则，列样式 / 字段绑定不动。"""
    first = _run(
        draft,
        "SET_CONDITIONAL_STYLE",
        REGION_TABLE,
        {
            "rule": {
                "name": "高耗电",
                "target": "CELL",
                "fieldRef": "energyKwh",
                "condition": {
                    "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                    "operator": "GT",
                    "operands": [{"type": "LITERAL", "value": 500}],
                },
                "style": {"textColor": "#FF0000"},
            }
        },
    )
    assert first.ok, first.errors
    cleared = _run(
        first.definition,
        "CLEAR_CONDITIONAL_STYLES",
        REGION_TABLE,
        {},
    )
    assert cleared.ok, cleared.errors
    region = _region(cleared.definition, REGION_TABLE)
    assert not (region.get("conditionalStyles") or [])
    assert region["component"]["columns"] == _region(draft, REGION_TABLE)["component"]["columns"]


# --------------------------------------------------------------------------
# 4. 能力目录：自由对象不能渲染成「一个键都不能有」
# --------------------------------------------------------------------------

def test_every_capability_has_params_schema():
    """契约从 pydantic 派生 —— 没有 params_schema 的能力进不了目录。"""
    from app.services.edit_capabilities.base import all_capabilities

    missing = [c.id for c in all_capabilities() if c.params_schema is None]
    assert not missing, f"这些能力没有 params_schema：{missing}"


def test_free_form_object_renders_as_open_object():
    """``rule`` 是自由对象 —— 目录里必须写 additionalProperties: true。

    写成 false 等于告诉模型「这个对象一个键都不能有」：现场实证（第三批
    真实模型）因此把规则写成扁平形状，试做连续失败、预算耗尽。
    """
    from app.services.edit_capabilities.base import all_capabilities

    capability = next(c for c in all_capabilities() if c.id == "SET_CONDITIONAL_STYLE")
    schema = capability.params_schema.model_json_schema()
    assert schema["properties"]["rule"].get("additionalProperties") is True

    contract = shared_contract.build_contract()
    operation = next(item for item in contract.operations if item.op == "SET_CONDITIONAL_STYLE")
    rule_field = next(item for item in operation.fields if item.name == "rule")
    assert rule_field.free_form is True
    assert rule_field.to_json_schema()["additionalProperties"] is True


def test_normalize_visibility_rejects_unknown_mode():
    """不认识的显示方式明确拒绝（不静默当 ALWAYS）。"""
    from app.services.conditional_style_service import ConditionalStyleError

    with pytest.raises(ConditionalStyleError):
        normalize_visibility({"mode": "SOMETIMES"})


def test_normalize_conditional_style_rejects_unknown_target():
    """不认识的作用范围明确拒绝。"""
    from app.services.conditional_style_service import ConditionalStyleError

    with pytest.raises(ConditionalStyleError):
        normalize_conditional_style({"target": "WHOLE_PAGE", "style": {"textColor": "#000000"}})


# --------------------------------------------------------------------------
# 路由层：第三批的说法不能被规则快路接走
# --------------------------------------------------------------------------

#: 说明书第 3–20 步里**逐字**出现的话（真实模型主链的输入）。
BATCH3_PHRASES = (
    "当「在线率」低于90%时，把这张卡片的背景设为浅橙色；其余情况保持原背景。规则命名为「在线率提醒」。",
    "在「设备耗电明细」中，当耗电量严格大于500kWh时，把耗电量单元格的文字设为红色。规则命名为「高耗电」。",
    "在「设备耗电明细」中，当耗电量大于等于500kWh并且状态为异常时，把整行背景设为浅黄色。规则命名为「异常行」。",
    "在「设备耗电明细」中再加一条「极高耗电」规则：耗电量大于550kWh时，耗电量单元格文字设为紫色；优先级20。把已有「高耗电」规则优先级设为10。",
    "把「极高耗电」优先级改成10，并放在「高耗电」之后。",
    "把「极高耗电」移到「高耗电」之前，保持两条优先级都是10。",
    "把「高耗电」的阈值从严格大于500kWh改成严格大于650kWh，并删除「极高耗电」规则，保留「异常行」。",
    "清除「设备耗电明细」的全部条件样式，不改变列样式、数值格式、字段绑定和任何数据。",
    "给「异常说明」设置条件显示：在数据完成后，只有已有单值异常计数大于0时才显示。",
    "给「耗电趋势」设置条件显示：在取数前，只有已有参数「显示趋势」为true时才显示。",
    "清除「异常说明」的条件显示规则，改为始终显示；保留「耗电趋势」的参数条件。",
    "把「状态检查表」的无数据策略设为显示占位，说明为「当前范围暂无数据」。",
    "把「状态检查表」的无数据策略改为保留空表。",
    "把「状态检查表」的无数据策略改为隐藏。",
    "把「零值检查」设置为无数据时显示「暂无读数」。",
    "把「状态检查表」设置为失败时显示错误占位，其他区域继续展示。",
    "把「状态检查表」设置为该区域失败时整份报表失败。",
    "为「耗电趋势」开启实际统计窗口标签和质量标识；把「数据质量」展示项设为覆盖率、缺失、重复、非法值、新鲜度和来源状态，并开启详情。",
    "关闭「耗电趋势」的窗口标签和质量标识，将「数据质量」只保留覆盖率和来源状态并关闭详情。",
    "清除「在线率」的全部条件样式。",
    "恢复「在线率提醒」规则：在线率低于90%时卡片背景浅橙色，其他情况保持白色。",
)


@pytest.mark.parametrize("phrase", BATCH3_PHRASES)
def test_batch3_phrases_are_not_captured_by_rule_fast_path(draft, phrase):
    """第三批的说法**必须**让路给模型支路（能力格式）。

    实测缺陷（第三批说明书第 8 步）：「再加一条「极高耗电」规则……」被
    「再加 → 追加指标」接走，产出「追加 3 个指标：极高耗电、耗电量单元格
    文字设为紫色、高耗电」—— 一条样式规则变成了两列数据。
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
        f"规则快路接走了第三批的说法：{phrase!r} → {plan.intent}"
    )
    assert not plan.needsClarification
    assert plan.confidence == 0.0


# --------------------------------------------------------------------------
# 样式合并：优先级方向（协议 §样式合并）
# --------------------------------------------------------------------------

def test_higher_priority_wins_on_the_same_property():
    """优先级**高**的赢同属性。

    早期实现把遍历倒过来做（``setdefault``），结果低优先级先占住键 ——
    方向反了。实测（第三批说明书第 8 步）：「极高耗电」优先级 20（紫字）
    与「高耗电」优先级 10（红字）命中同一单元格时，红字赢。
    """
    from app.services.conditional_style_service import merge_styles

    merged = merge_styles([
        ({"textColor": "#800080"}, 20),
        ({"textColor": "#ff0000"}, 10),
    ])
    assert merged["textColor"] == "#800080"


def test_same_priority_later_declaration_wins():
    """同优先级时**后声明的赢**（说明书第 8 步：同级后声明者获胜）。"""
    from app.services.conditional_style_service import merge_styles

    merged = merge_styles([
        ({"textColor": "#800080"}, 10),
        ({"textColor": "#ff0000"}, 10),
    ])
    assert merged["textColor"] == "#ff0000"


def test_different_properties_are_merged_not_replaced():
    """不同属性**各自保留**：行底色与单元格字色互不覆盖（第 5 步）。"""
    from app.services.conditional_style_service import merge_styles

    merged = merge_styles([
        ({"backgroundColor": "#FFF9C4"}, 200),
        ({"textColor": "#ff0000"}, 100),
    ])
    assert merged == {"backgroundColor": "#FFF9C4", "textColor": "#ff0000"}


def test_sort_rules_keeps_declaration_order_within_same_priority():
    """同一优先级内按**声明顺序**排（协议：同级按声明顺序）。"""
    from app.services.conditional_style_service import sort_rules

    ordered = sort_rules([
        {"id": "a", "priority": 10},
        {"id": "b", "priority": 20},
        {"id": "c", "priority": 10},
    ])
    assert [rule["id"] for rule in ordered] == ["b", "a", "c"]


# --------------------------------------------------------------------------
# 参数比较：布尔形状的字符串
# --------------------------------------------------------------------------

def test_boolean_shaped_string_literal_for_parameter_is_coerced():
    """参数条件的 ``'true'`` 收成布尔 ``True``。

    实测（第三批说明书第 7 步）：模型写
    ``{'type': 'LITERAL', 'value': 'true'}``，参数真值是布尔 → 字符串比
    不相等 → 规则永不命中，系列没有变紫。
    """
    condition = normalize_conditional_style({
        "name": "A系列强调",
        "target": "SERIES",
        "fieldRef": "metric.b3.trend.a",
        "condition": {
            "type": "CONDITION",
            "left": {"type": "PARAMETER", "parameterRef": "showTrend"},
            "operator": "EQ",
            "operands": [{"type": "LITERAL", "value": "true"}],
        },
        "style": {"color": "#800080"},
    })
    operand = condition["condition"]["operands"][0]
    assert operand["value"] is True


def test_text_literal_for_field_is_kept_as_string():
    """字段比较**不**收布尔：字段值本身可能就是文本「true」。"""
    condition = normalize_conditional_style({
        "name": "文本真值",
        "target": "CELL",
        "fieldRef": "status",
        "condition": {
            "type": "CONDITION",
            "left": {"type": "FIELD", "fieldRef": "status"},
            "operator": "EQ",
            "operands": [{"type": "LITERAL", "value": "true"}],
        },
        "style": {"textColor": "#ff0000"},
    })
    operand = condition["condition"]["operands"][0]
    assert operand["value"] == "true"
