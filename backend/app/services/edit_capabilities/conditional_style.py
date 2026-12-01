"""条件样式 / 条件显示 / 展示策略 / 质量项的能力包（第三批：CS01–CS04、VS01、RP01–RP03、DQ01）。

**为什么有这一层**：条件样式、条件显示、空态与失败策略、窗口与质量标识
在协议里是**区域级属性**（``conditionalStyles`` / ``visibility`` /
``renderPolicy`` / ``DataQualityComponent.fields``），但原先**没有任何能力**
能改它们 —— 模型与规则都落不到定义上。

这里把**一项能力 = 一条记录**收在一起：参数说明、取值域、校验与执行实现
只写一次，模型工具与规则快路共用同一份。

**协议是唯一依据**（``report-definition-v1.md``）：

* ``ConditionalStyle`` = ``{id, target, fieldRef?, condition, priority?, style}``；
* ``VisibilitySpec`` = ``{mode, stage?, condition?}``；
* ``RegionRenderPolicy`` = ``{onEmpty, onFailure, emptyText, showWindowLabel, showQualityBadge}``；
* ``DataQualityComponent`` = ``{type, fields, showDetails}``。

**几条硬纪律**：

1. **先校验、后落笔**：任何一项不合法就**整体拒绝**，原定义一个字节都不改；
2. **不改数据**：条件样式、条件显示、策略与质量项都**只影响呈现** ——
   不动数值、分类、来源、全量合计、计算计划；
3. **不发明字段**：条件里引用的字段与参数**必须已登记**；
   未登记的参数、缺失的字段、**单位不兼容**的比较一律明确拒绝；
4. **不隐式聚合**：区域级（``REGION``）条件**不得拿多行结果当单值**；
5. **取数前不能引用结果**：``BEFORE_DATA`` 阶段的条件里出现 ``FIELD``
   明确拒绝（取数前还没有结果）；
6. **系列级条件不聚合**：``SERIES`` 目标的条件只能用参数或字面值 ——
   要按数据聚合才能决定的话，那是协议没有的表达能力，明确说明。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.services.conditional_style_service import (
    CONDITIONAL_TARGETS,
    DATA_QUALITY_FIELDS,
    ON_EMPTY_BEHAVIORS,
    ON_FAILURE_BEHAVIORS,
    VISIBILITY_MODES,
    VISIBILITY_STAGES,
    ConditionalStyleError,
    condition_expression_types,
    condition_field_refs,
    condition_parameter_refs,
    definition_parameters,
    normalize_conditional_style,
    resolve_rule_field_refs,
    resolve_style_refs,
    normalize_render_policy,
    normalize_visibility,
    region_component_type,
    region_declared_fields,
    region_is_multi_row,
    region_single_value_fields,
)
from app.services.edit_capabilities.base import (
    CapabilityError,
    CapabilityOutcome,
    EditCapability,
    FAMILY_STAT,
    OperationContext,
    business_facts,
    register,
)


# --------------------------------------------------------------------------
# 区域工具
# --------------------------------------------------------------------------

def _component(region: dict[str, Any]) -> dict[str, Any]:
    component = region.get("component") if isinstance(region, dict) else None
    return component if isinstance(component, dict) else {}


def _region_title(region: dict[str, Any], region_id: str) -> str:
    return str(region.get("name") or region_id or "区块")


def _require_region(ctx: OperationContext, op: str) -> tuple[str, dict[str, Any]]:
    region_id = ctx.resolve_target(ctx.current_target)
    region = ctx.find_region(region_id)
    if region is None:
        raise CapabilityError(
            f"目标区块 {region_id!r} 不存在。",
            op=op,
            target=region_id,
            constraint="目标必须存在",
            reason="unknown_region",
        )
    return region_id, region


def _declared_unit(
    definition: Any, region: dict[str, Any], field_ref: str
) -> str:
    """字段的**已声明单位**（取不到就是空 —— 不知道就说不知道）。

    出处：区域列/指标的显示格式里的单位标签，或数据集字段契约里的物理单位。
    """
    if not field_ref:
        return ""
    component = _component(region)
    for column in component.get("columns") or []:
        if isinstance(column, dict) and str(column.get("fieldRef") or "") == field_ref:
            fmt = column.get("format")
            if isinstance(fmt, dict) and fmt.get("unitLabel"):
                return str(fmt["unitLabel"]).strip()
    metric = component.get("metric")
    if isinstance(metric, dict) and str(metric.get("fieldRef") or "") == field_ref:
        fmt = metric.get("format")
        if isinstance(fmt, dict) and fmt.get("unitLabel"):
            return str(fmt["unitLabel"]).strip()
    fmt = region.get("format")
    if isinstance(fmt, dict) and fmt.get("unitLabel"):
        return str(fmt["unitLabel"]).strip()
    datasets = definition.get("datasets") if isinstance(definition, dict) else None
    if isinstance(datasets, dict):
        for dataset in datasets.values():
            fields = dataset.get("fields") if isinstance(dataset, dict) else None
            if not isinstance(fields, dict):
                continue
            spec = fields.get(field_ref)
            if isinstance(spec, dict) and spec.get("unit"):
                return str(spec["unit"]).strip()
    return ""


def _chart_series_keys(region: dict[str, Any]) -> set[str]:
    """图表区域**已登记**的系列身份（指标键 / 名称）。

    来源：区域声明的 ``templateBinding.previewSpec.metrics`` ——
    那是这份定义里**已经登记**的系列清单。
    """
    spec = ((region.get("templateBinding") or {}).get("previewSpec")) or {}
    keys: set[str] = set()
    for item in spec.get("metrics") or []:
        if not isinstance(item, dict):
            continue
        metric_key = str(item.get("metricKey") or "").strip()
        label = str(item.get("label") or "").strip()
        if metric_key:
            keys.add(metric_key)
        if label:
            keys.add(label)
    for item in _component(region).get("metrics") or []:
        if isinstance(item, dict):
            metric_key = str(item.get("metricKey") or "").strip()
            label = str(item.get("label") or "").strip()
            if metric_key:
                keys.add(metric_key)
            if label:
                keys.add(label)
    return keys


def _field_format_kind(region: dict[str, Any], field_ref: str) -> str:
    """这个字段的**已声明格式种类**（``NUMBER`` / ``PERCENT`` / ``TEXT`` …）。

    来源：区域列的 ``format`` / 指标的 ``format`` / 区域的 ``format``。
    取不到就是空串（不知道就说不知道）。
    """
    if not field_ref:
        return ""
    component = _component(region)
    for column in component.get("columns") or []:
        if isinstance(column, dict) and str(column.get("fieldRef") or "") == field_ref:
            fmt = column.get("format")
            if isinstance(fmt, dict) and fmt.get("kind"):
                return str(fmt.get("kind")).upper()
    metric = component.get("metric")
    if isinstance(metric, dict) and str(metric.get("fieldRef") or "") == field_ref:
        fmt = metric.get("format")
        if isinstance(fmt, dict) and fmt.get("kind"):
            return str(fmt.get("kind")).upper()
    fmt = region.get("format")
    if isinstance(fmt, dict) and fmt.get("kind"):
        return str(fmt.get("kind")).upper()
    return ""


def _validate_percent_scale(
    *,
    op: str,
    region: dict[str, Any],
    region_id: str,
    condition: dict[str, Any],
) -> None:
    """百分比字段的阈值必须写在**原始比率**上。

    协议 ``FormatSpec.kind = PERCENT`` 的语义是「无量纲比率」：
    原始值 0.2 显示成 20%。所以比较时写的是原始值（0.9），不是
    显示值（90）。

    **这不是猜**：显示值恰好等于原始值 × 100 时，说明阈值写成了显示口径；
    明确拒绝并说清楚该写多少，比让一条永远不命中的规则静悄悄生效要好。
    """
    if not isinstance(condition, dict):
        return
    if str(condition.get("type") or "CONDITION").upper() == "GROUP":
        for item in condition.get("conditions") or []:
            _validate_percent_scale(
                op=op, region=region, region_id=region_id, condition=item
            )
        return
    left = condition.get("left")
    if not isinstance(left, dict):
        return
    if str(left.get("type") or "").upper() != "FIELD":
        return
    field_ref = str(left.get("fieldRef") or "")
    if _field_format_kind(region, field_ref) != "PERCENT":
        return
    for operand in condition.get("operands") or []:
        if not isinstance(operand, dict):
            continue
        if str(operand.get("type") or "").upper() != "LITERAL":
            continue
        value = operand.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        # 原始比率通常在 0~1；显示口径是 0~100。
        # 只有「原始比率不像比率、显示口径才像」时才判定为写错口径。
        if not (0.0 <= float(value) <= 1.0):
            ratio = float(value) / 100.0
            if 0.0 <= ratio <= 1.0:
                raise CapabilityError(
                    f"字段「{field_ref}」是百分比格式，条件要跟**原始比率**比"
                    f"（原始值是 0~1 的比率，显示时才乘 100）。"
                    f"你写的 {value} 是显示口径；请改成 {ratio}。",
                    op=op,
                    target=region_id,
                    constraint="百分比字段的阈值必须用原始比率",
                    reason="percent_scale_mismatch",
                )


# --------------------------------------------------------------------------
# 条件语义校验
# --------------------------------------------------------------------------

def _validate_condition_semantics(
    *,
    op: str,
    target: str,
    region: dict[str, Any],
    definition: Any,
    condition: dict[str, Any],
    stage: str = "AFTER_DATA",
    style_field_ref: str = "",
) -> None:
    """条件语义校验：字段 / 参数 / 单位 / 阶段 / 单值 —— 不合法就明确拒绝。"""
    component_type = region_component_type(region)

    # 1) 参数必须已登记。
    registered = definition_parameters(definition)
    for name in sorted(condition_parameter_refs(condition)):
        if name not in registered:
            raise CapabilityError(
                f"参数「{name}」没有在当前报表里登记；已登记的参数："
                + ("、".join(sorted(registered)) or "（一个都没有）")
                + "。",
                op=op,
                target=str(region.get("id") or ""),
                constraint="条件只能引用已登记的参数",
                reason="unknown_parameter",
            )

    # 2) 取数前不能引用结果。
    if stage == "BEFORE_DATA" and "FIELD" in condition_expression_types(condition):
        raise CapabilityError(
            "取数前（BEFORE_DATA）不能引用结果字段：那时还没有结果。"
            "请改用参数条件，或把求值阶段改成取数后（AFTER_DATA）。",
            op=op,
            target=str(region.get("id") or ""),
            constraint="取数前的条件不能引用结果",
            reason="before_data_references_result",
        )

    # 3) 系列级条件不做隐式聚合。
    if target == "SERIES" and "FIELD" in condition_expression_types(condition):
        raise CapabilityError(
            "系列级条件不能引用数据字段：那样就得先把系列聚合成一个值，"
            "而协议没有这个表达（也不允许悄悄求和）。"
            "请改用参数条件或字面值。",
            op=op,
            target=str(region.get("id") or ""),
            constraint="系列级条件只能用参数或字面值",
            reason="series_condition_requires_aggregation",
        )

    # 4) 区域级条件不得拿多行结果当单值。
    if target == "REGION" and "FIELD" in condition_expression_types(condition):
        if region_is_multi_row(region):
            raise CapabilityError(
                f"「{_region_title(region, str(region.get('id') or ''))}」是多行结果"
                "（表格 / 图表），没有单一值可比；"
                "区域级条件不能对它做隐式聚合。"
                "请改成行级 / 单元格级 / 数据点级规则，或改用参数条件。",
                op=op,
                target=str(region.get("id") or ""),
                constraint="区域级条件不能引用多行结果",
                reason="multi_row_as_single_value",
            )
        single_fields = region_single_value_fields(region)
        for field_ref in sorted(condition_field_refs(condition)):
            if field_ref not in single_fields:
                raise CapabilityError(
                    f"字段「{field_ref}」不是「{_region_title(region, str(region.get('id') or ''))}」"
                    "的单值字段；区域级条件只能比较该区域自己的单值"
                    f"（已登记：{'、'.join(sorted(single_fields)) or '（无）'}）。",
                    op=op,
                    target=str(region.get("id") or ""),
                    constraint="区域级条件只能比较本区域的单值字段",
                    reason="unknown_single_value_field",
                )

    # 5) 字段必须已登记。
    declared = region_declared_fields(region)
    for field_ref in sorted(condition_field_refs(condition)):
        if target == "ROW" and component_type == "TABLE":
            allowed = declared
        elif target == "CELL" and component_type == "TABLE":
            allowed = declared
        elif target == "POINT" and component_type == "CHART":
            allowed = declared
        elif target == "REGION":
            allowed = region_single_value_fields(region)
        else:
            allowed = declared
        if field_ref not in allowed:
            raise CapabilityError(
                f"字段「{field_ref}」没有在「{_region_title(region, str(region.get('id') or ''))}」"
                f"里登记；已登记：{'、'.join(sorted(allowed)) or '（无）'}。",
                op=op,
                target=str(region.get("id") or ""),
                constraint="条件只能引用本区域已登记的字段",
                reason="unknown_field",
            )

    # 6) 单位必须一致。
    if style_field_ref:
        style_unit = _declared_unit(definition, region, style_field_ref)
        for field_ref in sorted(condition_field_refs(condition)):
            unit = _declared_unit(definition, region, field_ref)
            if unit and style_unit and unit != style_unit:
                raise CapabilityError(
                    f"单位不兼容：条件引用字段「{field_ref}」的单位是 {unit}，"
                    f"作用目标字段「{style_field_ref}」的单位是 {style_unit}。",
                    op=op,
                    target=str(region.get("id") or ""),
                    constraint="比较双方必须是同一个单位",
                    reason="unit_mismatch",
                )


# --------------------------------------------------------------------------
# 参数契约
# --------------------------------------------------------------------------

class SetConditionalStyleParams(BaseModel):
    """条件样式规则（新增或改已有的一条）。"""

    rule: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "一条条件样式规则："
            "{'id': '可选（改已有规则时给，给了但已存在=就地改）', "
            "'name': '规则名（如「高耗电」）', "
            "'target': 'REGION|ROW|CELL|POINT|SERIES', "
            "'fieldRef': 'CELL/POINT/SERIES 必填（字段名或系列名）', "
            "'condition': 条件表达式, "
            "'priority': 0..1000, "
            "'style': {'textColor': '#RRGGBB', 'backgroundColor': '#RRGGBB', ...}}。"
            "表格里的字段写**列的显示名或产品口径名**"
            "（如「设备耗电」或 'energyKwh'），服务端会解析成这一列的取值键。"
            "condition 形如 "
            "{'type': 'CONDITION', 'left': {'type': 'FIELD', 'fieldRef': 'energyKwh'}, "
            "'operator': 'GT', 'operands': [{'type': 'LITERAL', 'value': 500}]}；"
            "多条件用 "
            "{'type': 'GROUP', 'logic': 'AND', 'conditions': [ ... ]}。"
            "比较的是**原始类型值**（不是显示串）："
            "百分比字段的原始值是 0~1 的比率，「低于90%」要写 0.9。"
            "阈值先用 get_current_region 的 currentValues（raw）核对。"
        ),
    )
    position: str = Field(
        default="",
        description=(
            "规则位置（可选）：''（默认追加到最后）、"
            "'BEFORE:<规则 id 或规则名>'（放到某条规则之前）、"
            "'AFTER:<规则 id 或规则名>'（放到某条规则之后）。"
            "同优先级时**后声明的赢**，所以位置会决定同属性冲突的结果。"
        ),
    )

    @field_validator("rule", mode="before")
    @classmethod
    def _rule_object(cls, value: Any) -> Any:
        return {} if value is None else value

    @model_validator(mode="before")
    @classmethod
    def _unwrap_rule(cls, data: Any) -> Any:
        """把「等价的写法」收成 ``rule`` 一个字段。

        现场实证（第三批真实模型）：同一件事有三种写法 ——
        ``{'rule': {...}}``、``{'rules': [{...}]}``、
        或者把规则字段直接摊在参数顶层（``{'name':..., 'target':...}``）。
        三者是**同一个意思**，这里只做无损的归一（认不出就原样交给校验报错）。
        """
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("rule"):
            rules = out.get("rules")
            if isinstance(rules, list) and rules:
                out["rule"] = rules[0]
            elif isinstance(rules, dict) and rules:
                out["rule"] = rules
            elif any(
                key in out for key in ("condition", "style", "target", "name")
            ):
                out["rule"] = {
                    key: out.pop(key)
                    for key in list(out)
                    if key in ("id", "name", "target", "fieldRef", "condition",
                               "priority", "style")
                }
        return out


class RemoveConditionalStyleParams(BaseModel):
    """删除一条条件样式规则。"""

    ruleId: str = Field(
        default="",
        description="要删除的规则 id（与 ruleName 二选一）",
    )
    ruleName: str = Field(
        default="",
        description="要删除的规则名（与 ruleId 二选一）",
    )

    @field_validator("ruleId", "ruleName", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return "" if value is None else str(value).strip()

    @model_validator(mode="before")
    @classmethod
    def _unwrap_name(cls, data: Any) -> Any:
        """``{'name': '高耗电'}`` 与 ``{'ruleName': '高耗电'}`` 是同一个意思。"""
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("ruleName"):
            for key in ("name", "rule", "label"):
                if out.get(key):
                    out["ruleName"] = out.pop(key)
                    break
        if not out.get("ruleId"):
            for key in ("id", "rule_id"):
                if out.get(key):
                    out["ruleId"] = out.pop(key)
                    break
        return out


class SetVisibilityParams(BaseModel):
    """条件显示（按参数或按结果显示 / 隐藏区域）。"""

    mode: str = Field(
        default="ALWAYS",
        description="显示方式：ALWAYS（始终显示）/ CONDITIONAL（按条件显示）",
    )
    stage: str = Field(
        default="AFTER_DATA",
        description=(
            "条件求值阶段：BEFORE_DATA（取数前，只能用参数）/ "
            "AFTER_DATA（取数后，可以用结果字段）"
        ),
    )
    condition: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "条件（mode=CONDITIONAL 时必填）："
            "{'type': 'CONDITION', 'left': <表达式>, 'operator': <运算符>, 'operands': [...]}"
            "或 {'type': 'GROUP', 'logic': 'AND', 'conditions': [...]}。"
            "表达式类型：LITERAL / FIELD / PARAMETER。"
        ),
    )

    @field_validator("mode", mode="before")
    @classmethod
    def _mode_upper(cls, value: Any) -> str:
        text = "" if value is None else str(value).strip().upper()
        return {
            "SHOW": "ALWAYS",
            "ALWAYS_SHOW": "ALWAYS",
            "VISIBLE": "ALWAYS",
            "CONDITIONAL_SHOW": "CONDITIONAL",
            "BY_CONDITION": "CONDITIONAL",
        }.get(text, text)

    @field_validator("stage", mode="before")
    @classmethod
    def _stage_upper(cls, value: Any) -> str:
        text = "" if value is None else str(value).strip().upper()
        return {
            "BEFORE": "BEFORE_DATA",
            "AFTER": "AFTER_DATA",
            "BEFORE_FETCH": "BEFORE_DATA",
            "AFTER_FETCH": "AFTER_DATA",
        }.get(text, text)

    @field_validator("condition", mode="before")
    @classmethod
    def _condition_object(cls, value: Any) -> Any:
        return {} if value is None else value

    @model_validator(mode="before")
    @classmethod
    def _unwrap_visibility(cls, data: Any) -> Any:
        """把 ``{'visibility': {...}}`` 这种包一层的写法拆开。

        同一个意思的两种写法（模型两种都写过）；认不出就原样交给校验报错。
        """
        if not isinstance(data, dict):
            return data
        out = dict(data)
        inner = out.get("visibility")
        if isinstance(inner, dict) and inner:
            merged = dict(inner)
            merged.update({k: v for k, v in out.items() if k != "visibility"})
            return merged
        return out


#: 展示策略取值的等价写法（同一个意思，只收形状不收口径）。
_RENDER_POLICY_VALUE_ALIASES: dict[str, str] = {
    "PLACEHOLDER": "SHOW_PLACEHOLDER",
    "EMPTY_PLACEHOLDER": "SHOW_PLACEHOLDER",
    "SHOW_EMPTY_PLACEHOLDER": "SHOW_PLACEHOLDER",
    "EMPTY": "SHOW_EMPTY",
    "KEEP_EMPTY": "SHOW_EMPTY",
    "SHOW_EMPTY_TABLE": "SHOW_EMPTY",
    "HIDE_EMPTY": "HIDE",
    "HIDE_REGION": "HIDE",
    "ERROR_PLACEHOLDER": "SHOW_ERROR_PLACEHOLDER",
    "SHOW_ERROR": "SHOW_ERROR_PLACEHOLDER",
    "PLACEHOLDER_ERROR": "SHOW_ERROR_PLACEHOLDER",
    "FAIL": "FAIL_REPORT",
    "FAIL_ALL": "FAIL_REPORT",
    "FAIL_REPORT_ALL": "FAIL_REPORT",
}


class SetRenderPolicyParams(BaseModel):
    """区域展示策略（无数据 / 失败 / 窗口标签 / 质量标识）。"""

    onEmpty: str = Field(
        default="",
        description=(
            "无数据行为：SHOW_PLACEHOLDER（显示自定义说明）/ "
            "SHOW_EMPTY（保留空表）/ HIDE（隐藏）。"
            "**值为 0 不是无数据**，只有没有记录才算。"
        ),
    )
    onFailure: str = Field(
        default="",
        description=(
            "失败行为：SHOW_ERROR_PLACEHOLDER（该区域显示错误占位，其余区域照常）/ "
            "FAIL_REPORT（整份报表失败）"
        ),
    )
    emptyText: str = Field(
        default="",
        description="无数据说明（onEmpty=SHOW_PLACEHOLDER 时显示的文案）",
    )
    showWindowLabel: bool | None = Field(
        default=None,
        description="是否显示实际统计窗口标签（取不到就显示未知，不编一个窗口）",
    )
    showQualityBadge: bool | None = Field(
        default=None,
        description="是否显示质量标识",
    )

    @field_validator("onEmpty", "onFailure", mode="before")
    @classmethod
    def _upper(cls, value: Any) -> str:
        text = "" if value is None else str(value).strip().upper()
        return _RENDER_POLICY_VALUE_ALIASES.get(text, text)

    @model_validator(mode="before")
    @classmethod
    def _unwrap_policy(cls, data: Any) -> Any:
        """把 ``{'renderPolicy': {...}}`` 包一层的写法拆开（同一个意思）。"""
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for key in ("renderPolicy", "policy"):
            inner = out.get(key)
            if isinstance(inner, dict) and inner:
                merged = dict(inner)
                merged.update({k: v for k, v in out.items() if k != key})
                return merged
        if "emptyText" not in out:
            for key in ("emptyMessage", "placeholderText", "message", "text"):
                if key in out:
                    out["emptyText"] = out.pop(key)
                    break
        return out


class ClearConditionalStylesParams(BaseModel):
    """清空一个区域的条件样式。没有额外参数。"""


#: 质量展示项的等价写法（同一个意思）。
_DATA_QUALITY_FIELD_ALIASES: dict[str, str] = {
    "覆盖率": "COVERAGE",
    "完整率": "COVERAGE",
    "缺失": "MISSING",
    "缺失点": "MISSING",
    "缺失数": "MISSING",
    "重复": "DUPLICATES",
    "重复点": "DUPLICATES",
    "非法": "INVALID",
    "非法值": "INVALID",
    "无效": "INVALID",
    "无效点": "INVALID",
    "新鲜度": "FRESHNESS",
    "新鲜度(S)": "FRESHNESS",
    "来源": "SOURCE_STATUS",
    "来源状态": "SOURCE_STATUS",
    "数据来源": "SOURCE_STATUS",
}


class SetDataQualityFieldsParams(BaseModel):
    """数据质量区域的展示项与详情开关。"""

    fields: list[str] | None = Field(
        default=None,
        description=(
            "要展示的质量项清单：COVERAGE（覆盖率）/ MISSING（缺失）/ "
            "DUPLICATES（重复）/ INVALID（非法值）/ FRESHNESS（新鲜度）/ "
            "SOURCE_STATUS（来源状态）。**不传 = 不改**；"
            "传空数组 = 清空展示项。"
        ),
    )
    showDetails: bool | None = Field(
        default=None,
        description="是否显示质量详情（不传 = 不改）",
    )

    @field_validator("fields", mode="before")
    @classmethod
    def _field_list(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            return value
        out: list[str] = []
        for item in value:
            text = str(item).strip().upper()
            # 中文名与英文名是**同一个意思**（模型两种都写过）。
            text = _DATA_QUALITY_FIELD_ALIASES.get(text, text)
            out.append(text)
        return out

    @model_validator(mode="before")
    @classmethod
    def _unwrap_quality(cls, data: Any) -> Any:
        """把 ``{'dataQuality': {...}}`` 包一层的写法拆开（同一个意思）。"""
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for key in ("dataQuality", "quality", "dataQualityFields"):
            inner = out.get(key)
            if isinstance(inner, dict) and inner:
                merged = dict(inner)
                merged.update({k: v for k, v in out.items() if k != key})
                return merged
        if "fields" not in out:
            for key in ("items", "displayFields", "qualityFields"):
                if key in out:
                    out["fields"] = out.pop(key)
                    break
        if "showDetails" not in out:
            for key in ("showDetail", "details", "withDetails"):
                if key in out:
                    out["showDetails"] = out.pop(key)
                    break
        return out


# --------------------------------------------------------------------------
# 执行实现
# --------------------------------------------------------------------------

def _existing_rules(region: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        dict(rule)
        for rule in (region.get("conditionalStyles") or [])
        if isinstance(rule, dict)
    ]


def _describe_condition(condition: dict[str, Any]) -> str:
    """条件的人话说明（写进候选摘要）。"""

    def expr_text(expr: Any) -> str:
        if not isinstance(expr, dict):
            return ""
        kind = str(expr.get("type") or "").upper()
        if kind == "LITERAL":
            return str(expr.get("value"))
        if kind == "FIELD":
            return str(expr.get("fieldRef") or "")
        if kind == "PARAMETER":
            return f"参数「{expr.get('parameterRef')}」"
        return ""

    if not isinstance(condition, dict):
        return ""
    if str(condition.get("type") or "CONDITION").upper() == "GROUP":
        logic = str(condition.get("logic") or "AND").upper()
        parts = [_describe_condition(item) for item in condition.get("conditions") or []]
        joiner = "并且" if logic == "AND" else "或者"
        if logic == "NOT":
            return "非（" + joiner.join(parts) + "）"
        return joiner.join(parts)
    operator = str(condition.get("operator") or "").upper()
    left = expr_text(condition.get("left"))
    operands = [expr_text(item) for item in condition.get("operands") or []]
    names = {
        "EQ": "等于", "NE": "不等于", "GT": "大于", "GE": "大于等于",
        "LT": "小于", "LE": "小于等于", "IN": "属于", "NOT_IN": "不属于",
        "BETWEEN": "介于", "CONTAINS": "包含", "STARTS_WITH": "开头是",
        "IS_NULL": "为空", "IS_NOT_NULL": "不为空",
    }
    verb = names.get(operator, operator)
    if operator in ("IS_NULL", "IS_NOT_NULL"):
        return f"{left}{verb}"
    if operator == "BETWEEN" and len(operands) >= 2:
        return f"{left}{verb}{operands[0]}与{operands[1]}之间"
    if operator in ("IN", "NOT_IN"):
        return f"{left}{verb}（{'、'.join(operands)}）"
    return f"{left}{verb}{operands[0] if operands else ''}"


def _describe_style(style: dict[str, Any]) -> str:
    # styleRefs 里的样式字典按**服务端同一口径**展开 —— 候选卡说的
    # 就是真正会生效的那几项。
    style = resolve_style_refs(style if isinstance(style, dict) else {})
    parts: list[str] = []
    if style.get("textColor"):
        parts.append(f"文字色 {style['textColor']}")
    if style.get("backgroundColor"):
        parts.append(f"背景色 {style['backgroundColor']}")
    if style.get("fontWeight"):
        parts.append(f"字重 {style['fontWeight']}")
    if style.get("fontSize"):
        size = style["fontSize"]
        parts.append(
            f"字号 {size.get('value')}{size.get('unit', 'PX')}"
            if isinstance(size, dict)
            else f"字号 {size}"
        )
    if style.get("borderRadius"):
        radius = style["borderRadius"]
        parts.append(
            f"圆角 {radius.get('value')}{radius.get('unit', 'PX')}"
            if isinstance(radius, dict)
            else f"圆角 {radius}"
        )
    if style.get("opacity") is not None:
        parts.append(f"透明度 {style['opacity']}")
    return "、".join(parts)


def _set_conditional_style(
    ctx: OperationContext, params: SetConditionalStyleParams
) -> CapabilityOutcome:
    """设置条件样式规则（新增或改已有的一条）。"""
    op = "SET_CONDITIONAL_STYLE"
    region_id, region = _require_region(ctx, op)
    component_type = region_component_type(region)

    existing = _existing_rules(region)
    try:
        rule = normalize_conditional_style(params.rule)
    except ConditionalStyleError as exc:
        raise CapabilityError(
            exc.message,
            op=op,
            target=region_id,
            constraint="条件样式规则必须符合协议形状",
            reason=exc.reason,
            field_path=exc.field_path,
        ) from exc

    target = rule["target"]
    if target in ("ROW", "CELL") and component_type != "TABLE":
        raise CapabilityError(
            f"「{_region_title(region, region_id)}」是 {component_type or '未知'} 组件，"
            "没有行与单元格；行级 / 单元格级规则只能用在表格上。",
            op=op,
            target=region_id,
            constraint="行级 / 单元格级规则只能用于表格",
            reason="target_not_applicable",
        )
    if target in ("POINT", "SERIES") and component_type != "CHART":
        raise CapabilityError(
            f"「{_region_title(region, region_id)}」是 {component_type or '未知'} 组件，"
            "没有数据点与系列；数据点级 / 系列级规则只能用在图表上。",
            op=op,
            target=region_id,
            constraint="数据点级 / 系列级规则只能用于图表",
            reason="target_not_applicable",
        )
    if component_type == "TABLE" and target in ("ROW", "CELL"):
        # 表格的行是**按列的取值键**拼的。模型写显示名（「设备耗电」）
        # 或产品口径名（``energyKwh``）都能认 —— 服务端解析成这一列的取值键；
        # 解析不出来就是「引用了不存在的列」，明确拒绝。
        component_columns = [
            column
            for column in (_component(region).get("columns") or [])
            if isinstance(column, dict)
        ]
        rule, unresolved = resolve_rule_field_refs(rule, component_columns)
        if unresolved:
            declared = "、".join(
                str(column.get("fieldRef") or "")
                for column in component_columns
                if str(column.get("fieldRef") or "")
            )
            raise CapabilityError(
                f"字段「{'、'.join(unresolved)}」没有在「{_region_title(region, region_id)}」"
                f"里登记；已登记：{declared or '（无）'}。",
                op=op,
                target=region_id,
                constraint="条件样式只能指向本表已登记的列",
                reason="unknown_field",
            )
    if target == "CELL":
        columns = {
            str(column.get("fieldRef") or "")
            for column in (_component(region).get("columns") or [])
            if isinstance(column, dict)
        }
        if rule["fieldRef"] not in columns:
            raise CapabilityError(
                f"列「{rule['fieldRef']}」不在「{_region_title(region, region_id)}」里；"
                f"已登记的列：{'、'.join(sorted(c for c in columns if c)) or '（无）'}。",
                op=op,
                target=region_id,
                constraint="单元格级规则必须指向本表已登记的列",
                reason="unknown_field",
            )
    if target == "POINT":
        declared = region_declared_fields(region)
        if rule["fieldRef"] not in declared:
            raise CapabilityError(
                f"字段「{rule['fieldRef']}」没有在「{_region_title(region, region_id)}」"
                f"里登记；已登记：{'、'.join(sorted(declared)) or '（无）'}。",
                op=op,
                target=region_id,
                constraint="数据点级规则必须指向本图已登记的字段",
                reason="unknown_field",
            )
    if target == "SERIES":
        series_keys = _chart_series_keys(region)
        if rule["fieldRef"] not in series_keys:
            raise CapabilityError(
                f"系列「{rule['fieldRef']}」不在「{_region_title(region, region_id)}」里；"
                f"已登记的系列：{'、'.join(sorted(series_keys)) or '（无）'}。",
                op=op,
                target=region_id,
                constraint="系列级规则必须指向本图已登记的系列",
                reason="unknown_series",
            )

    _validate_condition_semantics(
        op=op,
        target=target,
        region=region,
        definition=ctx.definition,
        condition=rule["condition"],
        style_field_ref=rule["fieldRef"] if target in ("CELL", "POINT") else "",
    )
    _validate_percent_scale(
        op=op, region=region, region_id=region_id, condition=rule["condition"]
    )

    # ---- 落笔：新增或就地改 -------------------------------------------------
    rules = existing
    index = -1
    if rule["id"]:
        index = next(
            (i for i, item in enumerate(rules) if str(item.get("id") or "") == rule["id"]),
            -1,
        )
    if index < 0 and rule["name"]:
        index = next(
            (
                i
                for i, item in enumerate(rules)
                if str(item.get("name") or "") == rule["name"]
            ),
            -1,
        )
    if index >= 0:
        merged = {**rules[index], **rule}
        merged["id"] = str(rules[index].get("id") or rule["id"] or f"cstyle_{index + 1}")
        if not rule["name"]:
            merged["name"] = str(rules[index].get("name") or "")
        rules[index] = merged
        action = "更新"
    else:
        new_rule = dict(rule)
        if not new_rule["id"]:
            new_rule["id"] = f"cstyle_{len(rules) + 1}_{target.lower()}"
        rules.append(new_rule)
        index = len(rules) - 1
        action = "新增"

    # ---- 位置：放到某条规则之前 / 之后 ------------------------------------
    position = str(params.position or "").strip()
    if position and index >= 0:
        anchor = position.split(":", 1)[-1].strip()
        # 锚点可以写**规则 id**，也可以写**规则名**（同一个意思）：
        # 模型手上通常只有名字（用户说的就是名字），id 要先查才有。
        anchor_index = next(
            (i for i, item in enumerate(rules) if str(item.get("id") or "") == anchor),
            -1,
        )
        if anchor_index < 0:
            anchor_index = next(
                (
                    i
                    for i, item in enumerate(rules)
                    if str(item.get("name") or "") == anchor
                ),
                -1,
            )
        if anchor_index < 0:
            raise CapabilityError(
                f"要相对定位的规则 {anchor!r} 不存在；"
                f"当前规则："
                f"{'、'.join(str(item.get('name') or item.get('id') or '') for item in rules) or '（无）'}。",
                op=op,
                target=region_id,
                constraint="相对定位必须指向本区域已存在的规则",
                reason="unknown_rule",
            )
        moved = rules.pop(index)
        if position.upper().startswith("BEFORE"):
            rules.insert(anchor_index, moved)
        else:
            rules.insert(anchor_index + 1, moved)

    region["conditionalStyles"] = rules

    title = _region_title(region, region_id)
    style_text = _describe_style(rule["style"])
    condition_text = _describe_condition(rule["condition"])
    scope_text = {
        "REGION": "整张卡片",
        "ROW": "整行",
        "CELL": f"「{rule['fieldRef']}」单元格",
        "POINT": "数据点",
        "SERIES": f"系列「{rule['fieldRef']}」",
    }[target]
    message = (
        f"「{title}」{action}条件样式规则"
        + (f"「{rule['name']}」" if rule["name"] else "")
        + f"：当{condition_text}时，{scope_text}的{style_text or '样式'}生效"
        + (f"（优先级 {rule['priority']}）" if rule.get("priority") else "")
        + "。"
    )
    detail = {
        "regionId": region_id,
        "title": title,
        "ruleId": str(rules[index].get("id") or "") if 0 <= index < len(rules) else "",
        "ruleName": rule["name"],
        "target": target,
        "fieldRef": rule["fieldRef"],
        "condition": rule["condition"],
        "conditionText": condition_text,
        "priority": rule["priority"],
        "style": rule["style"],
        "ruleCount": len(rules),
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _remove_conditional_style(
    ctx: OperationContext, params: RemoveConditionalStyleParams
) -> CapabilityOutcome:
    """删除一条条件样式规则。"""
    op = "REMOVE_CONDITIONAL_STYLE"
    region_id, region = _require_region(ctx, op)
    rules = _existing_rules(region)
    rule_id = str(params.ruleId or "").strip()
    rule_name = str(params.ruleName or "").strip()
    if not rule_id and not rule_name:
        raise CapabilityError(
            "要删除哪条规则？请给出 ruleId 或 ruleName。",
            op=op,
            target=region_id,
            constraint="删除规则必须指明规则",
            reason="missing_rule_reference",
        )
    index = -1
    if rule_id:
        index = next(
            (i for i, item in enumerate(rules) if str(item.get("id") or "") == rule_id),
            -1,
        )
    if index < 0 and rule_name:
        index = next(
            (
                i
                for i, item in enumerate(rules)
                if str(item.get("name") or "") == rule_name
            ),
            -1,
        )
    if index < 0:
        raise CapabilityError(
            f"规则 {rule_id or rule_name!r} 不在「{_region_title(region, region_id)}」里；"
            f"当前规则：{'、'.join(str(item.get('name') or item.get('id') or '') for item in rules) or '（无）'}。",
            op=op,
            target=region_id,
            constraint="删除的规则必须存在",
            reason="unknown_rule",
        )
    removed = rules.pop(index)
    region["conditionalStyles"] = rules
    title = _region_title(region, region_id)
    message = (
        f"「{title}」已删除条件样式规则"
        f"「{removed.get('name') or removed.get('id')}」，"
        f"还剩 {len(rules)} 条。"
    )
    detail = {
        "regionId": region_id,
        "title": title,
        "removedRuleId": str(removed.get("id") or ""),
        "removedRuleName": str(removed.get("name") or ""),
        "ruleCount": len(rules),
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _clear_conditional_styles(
    ctx: OperationContext, params: ClearConditionalStylesParams
) -> CapabilityOutcome:
    """清空一个区域的全部条件样式。"""
    op = "CLEAR_CONDITIONAL_STYLES"
    region_id, region = _require_region(ctx, op)
    rules = _existing_rules(region)
    region["conditionalStyles"] = []
    title = _region_title(region, region_id)
    message = (
        f"「{title}」已清除全部 {len(rules)} 条条件样式规则"
        "（数值、分类、来源、字段绑定和其它区域都不受影响）。"
    )
    detail = {
        "regionId": region_id,
        "title": title,
        "clearedCount": len(rules),
        "ruleCount": 0,
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _set_visibility(
    ctx: OperationContext, params: SetVisibilityParams
) -> CapabilityOutcome:
    """设置区域的条件显示。"""
    op = "SET_VISIBILITY"
    region_id, region = _require_region(ctx, op)
    mode = str(params.mode or "ALWAYS").strip().upper()
    if mode not in VISIBILITY_MODES:
        raise CapabilityError(
            f"显示方式 {params.mode!r} 不合法；可用：{'、'.join(VISIBILITY_MODES)}。",
            op=op,
            target=region_id,
            constraint="显示方式必须在协议取值域内",
            reason="invalid_visibility",
        )
    stage = str(params.stage or "AFTER_DATA").strip().upper()
    if stage not in VISIBILITY_STAGES:
        raise CapabilityError(
            f"求值阶段 {params.stage!r} 不合法；可用：{'、'.join(VISIBILITY_STAGES)}。",
            op=op,
            target=region_id,
            constraint="求值阶段必须在协议取值域内",
            reason="invalid_visibility",
        )
    if mode == "ALWAYS":
        region["visibility"] = {"mode": "ALWAYS"}
        title = _region_title(region, region_id)
        message = f"「{title}」改为始终显示（不再受条件显示控制）。"
        detail = {"regionId": region_id, "title": title, "mode": "ALWAYS"}
        return CapabilityOutcome(
            ok=True,
            message=message,
            region_id=region_id,
            title=title,
            detail={**detail, **business_facts(message=message, detail=detail)},
        )

    try:
        visibility = normalize_visibility(
            {
                "mode": mode,
                "stage": stage,
                "condition": params.condition,
            }
        )
    except ConditionalStyleError as exc:
        raise CapabilityError(
            exc.message,
            op=op,
            target=region_id,
            constraint="条件显示必须符合协议形状",
            reason=exc.reason,
            field_path=exc.field_path,
        ) from exc

    _validate_condition_semantics(
        op=op,
        target="REGION" if "FIELD" in condition_expression_types(visibility["condition"]) else "PARAMETER",
        region=region,
        definition=ctx.definition,
        condition=visibility["condition"],
        stage=stage,
    )
    _validate_percent_scale(
        op=op, region=region, region_id=region_id, condition=visibility["condition"]
    )
    region["visibility"] = visibility
    title = _region_title(region, region_id)
    condition_text = _describe_condition(visibility["condition"])
    stage_text = "取数后" if stage == "AFTER_DATA" else "取数前"
    message = (
        f"「{title}」设置条件显示：{stage_text}只有当{condition_text}时才显示"
        "（不满足时是隐藏，不是删除）。"
    )
    detail = {
        "regionId": region_id,
        "title": title,
        "mode": mode,
        "stage": stage,
        "condition": visibility["condition"],
        "conditionText": condition_text,
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _set_render_policy(
    ctx: OperationContext, params: SetRenderPolicyParams
) -> CapabilityOutcome:
    """设置区域的展示策略（无数据 / 失败 / 窗口标签 / 质量标识）。"""
    op = "SET_RENDER_POLICY"
    region_id, region = _require_region(ctx, op)
    current = region.get("renderPolicy")
    current = dict(current) if isinstance(current, dict) else {}
    try:
        patch = normalize_render_policy(
            {
                "onEmpty": params.onEmpty,
                "onFailure": params.onFailure,
                "emptyText": params.emptyText,
                "showWindowLabel": params.showWindowLabel,
                "showQualityBadge": params.showQualityBadge,
            }
        )
    except ConditionalStyleError as exc:
        raise CapabilityError(
            exc.message,
            op=op,
            target=region_id,
            constraint="展示策略必须符合协议形状",
            reason=exc.reason,
            field_path=exc.field_path,
        ) from exc
    if not patch:
        raise CapabilityError(
            "没有给出任何要改的策略项（无数据行为 / 失败行为 / 无数据说明 / "
            "窗口标签 / 质量标识）。",
            op=op,
            target=region_id,
            constraint="至少要给出一项策略",
            reason="empty_policy",
        )
    current.update(patch)
    region["renderPolicy"] = current
    title = _region_title(region, region_id)
    parts: list[str] = []
    if "onEmpty" in patch:
        parts.append(
            f"无数据时按 {patch['onEmpty']} 处理"
            + (f"（说明「{patch.get('emptyText')}」）" if patch.get("emptyText") else "")
        )
    if "onFailure" in patch:
        parts.append(
            "失败时整份报表失败"
            if patch["onFailure"] == "FAIL_REPORT"
            else "失败时该区域显示错误占位，其它区域照常"
        )
    if "showWindowLabel" in patch:
        parts.append("显示统计窗口标签" if patch["showWindowLabel"] else "关闭统计窗口标签")
    if "showQualityBadge" in patch:
        parts.append("显示质量标识" if patch["showQualityBadge"] else "关闭质量标识")
    message = f"「{title}」的展示策略已更新：" + "；".join(parts) + "。"
    detail = {"regionId": region_id, "title": title, "renderPolicy": current}
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _set_data_quality_fields(
    ctx: OperationContext, params: SetDataQualityFieldsParams
) -> CapabilityOutcome:
    """设置数据质量区域展示哪些质量项、是否显示详情。"""
    op = "SET_DATA_QUALITY_FIELDS"
    region_id, region = _require_region(ctx, op)
    component_type = region_component_type(region)
    if component_type != "DATA_QUALITY":
        raise CapabilityError(
            f"「{_region_title(region, region_id)}」是 {component_type or '未知'} 组件，"
            "不是数据质量区；质量展示项只能设在数据质量区上。",
            op=op,
            target=region_id,
            constraint="质量展示项只能用于数据质量区",
            reason="target_not_applicable",
        )
    fields = params.fields
    if fields is not None:
        unknown = [item for item in fields if item not in DATA_QUALITY_FIELDS]
        if unknown:
            raise CapabilityError(
                f"质量项 {unknown[0]!r} 不在协议取值域里；"
                f"可用：{'、'.join(DATA_QUALITY_FIELDS)}。",
                op=op,
                target=region_id,
                constraint="质量项必须在协议取值域内",
                reason="unknown_quality_field",
            )
    component = dict(_component(region))
    if fields is not None:
        component["fields"] = list(fields)
    if params.showDetails is not None:
        component["showDetails"] = bool(params.showDetails)
    region["component"] = component
    title = _region_title(region, region_id)
    effective = component.get("fields") or []
    parts = []
    if fields is not None:
        parts.append(
            "展示项设为 " + ("、".join(effective) if effective else "（空）")
        )
    if params.showDetails is not None:
        parts.append("开启详情" if params.showDetails else "关闭详情")
    message = f"「{title}」的数据质量展示已更新：" + "；".join(parts) + "。"
    detail = {
        "regionId": region_id,
        "title": title,
        "fields": effective,
        "showDetails": bool(component.get("showDetails")),
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


# --------------------------------------------------------------------------
# 注册
# --------------------------------------------------------------------------

register(
    EditCapability(
        id="SET_CONDITIONAL_STYLE",
        family=FAMILY_STAT,
        title="设置条件样式",
        description=(
            "给区域设置**条件样式规则**：当条件成立时，"
            "按 target 作用到整张卡片（REGION）/ 整行（ROW）/ 某一列的单元格（CELL）/ "
            "图表数据点（POINT）/ 图表系列（SERIES）。"
            "rule 形如 {'id': '可选（改已有规则时给）', 'name': '规则名', "
            "'target': 'REGION|ROW|CELL|POINT|SERIES', "
            "'fieldRef': 'CELL/POINT/SERIES 必填', "
            "'condition': <条件>, 'priority': 0..1000, 'style': {...}}；"
            "condition 用 {'type':'CONDITION','left':<表达式>,'operator':<运算符>,"
            "'operands':[...]}，多条件用 {'type':'GROUP','logic':'AND','conditions':[...]}；"
            "表达式类型 LITERAL / FIELD / PARAMETER。"
            "**比较的是原始类型值**（比 0.9 而不是 90%）："
            "百分比字段的原始值是 0~1 的比率（显示时才乘 100），"
            "所以「低于90%」要写 0.9。"
            "阈值先用 get_current_region 的 currentValues（raw）核对。"
            "**完整示例**（照这个形状写）："
            "{'name': '在线率提醒', 'target': 'REGION', "
            "'condition': {'type': 'CONDITION', "
            "'left': {'type': 'FIELD', 'fieldRef': 'onlineRate'}, "
            "'operator': 'LT', "
            "'operands': [{'type': 'LITERAL', 'value': 0.9}]}, "
            "'style': {'backgroundColor': '#FFF3E0'}}。"
            "**什么时候用本能力**：用户说到「规则」「条件」「当…时」「优先级」"
            "「命中就变色」「超过阈值标红」「按参数决定显不显示」这类**按数据值决定样式**"
            "的要求 —— 全部走本能力。"
            "**不要用 SET_TABLE_COLUMNS**：那个是列的**固定**样式与列清单"
            "（不看数据、每列都一样）；「当耗电量大于500时这一格标红」是条件样式。"
            "**规则名与列名是两回事**：规则名是本区域 conditionalStyles 里的 name，"
            "列名是表格 component.columns 里的 label。"
            "用户说「已有规则X」「把X的优先级改成N」时，X 指的是**规则名**；"
            "先看 get_current_region 的 region.conditionalStyles，"
            "那里有每条规则的 id / name / target / fieldRef / condition / priority / style，"
            "**照抄它的内容**再改要改的那一项。"
            "**改已有规则**：把该规则的完整内容（name/target/fieldRef/condition/style）"
            "连同新的 priority 一起给，name 与已有规则**同名即就地改**。"
            "**一次要改多条规则时，在 operations 里给多项**"
            "（每项一个 op + target + params；先改的那条先写）。"
            "**改声明顺序**：params.position 写 'BEFORE:<规则 id 或规则名>' / "
            "'AFTER:<规则 id 或规则名>'。"
            "**优先级高的覆盖同属性，同优先级后声明的赢**；"
            "**条件样式只影响呈现**：不改数值、分类、来源、全量合计与计算口径。"
        ),
        params_schema=SetConditionalStyleParams,
        executor=_set_conditional_style,
    )
)


register(
    EditCapability(
        id="REMOVE_CONDITIONAL_STYLE",
        family=FAMILY_STAT,
        title="删除条件样式规则",
        description=(
            "删除一条条件样式规则：给出 ruleId 或 ruleName（两者二选一）。"
            "只删这一条；同区域的其它规则、列样式、数值格式与字段绑定都不动。"
        ),
        params_schema=RemoveConditionalStyleParams,
        executor=_remove_conditional_style,
    )
)


register(
    EditCapability(
        id="CLEAR_CONDITIONAL_STYLES",
        family=FAMILY_STAT,
        title="清空条件样式",
        description=(
            "清空目标区域的**全部**条件样式规则。"
            "**只清条件样式**：列样式、数值格式、字段绑定、数据与其它区域都不受影响。"
        ),
        params_schema=ClearConditionalStylesParams,
        executor=_clear_conditional_styles,
    )
)


register(
    EditCapability(
        id="SET_VISIBILITY",
        family=FAMILY_STAT,
        title="设置条件显示",
        description=(
            "设置区域的条件显示：mode='CONDITIONAL' 时按 condition 决定显示 / 隐藏；"
            "mode='ALWAYS' 表示始终显示（清除条件显示）。"
            "stage='BEFORE_DATA' 表示取数前求值（**只能用参数条件**，不能引用结果）；"
            "stage='AFTER_DATA' 表示取数后求值（可以用结果字段）。"
            "**隐藏是隐藏，不是删除**：定义保留，被其它区域引用的依赖计算照常执行。"
            "**完整示例**（照这个形状写）："
            "{'mode': 'CONDITIONAL', 'stage': 'AFTER_DATA', "
            "'condition': {'type': 'CONDITION', "
            "'left': {'type': 'FIELD', 'fieldRef': 'totalAlarmCount'}, "
            "'operator': 'GT', "
            "'operands': [{'type': 'LITERAL', 'value': 0}]}}。"
            "按参数显示：left 写 {'type': 'PARAMETER', 'parameterRef': 'showTrend'}，"
            "operator 用 EQ，operands 写 [{'type': 'LITERAL', 'value': true}]。"
            "**什么时候用本能力**：用户说到「满足条件才显示」「不满足就隐藏」"
            "「按参数决定显不显示」「取数前还是取数后判断」「清除条件显示、"
            "改为始终显示」这类**按数据或参数决定这个区域出不出现**的要求 —— "
            "全部走本能力。"
            "**不要用条件样式**：条件样式只管样式（颜色、字体），管不了"
            "「这个区域出不出现」。**隐藏不是删除**：区域与它的定义都保留，"
            "被下游引用的计算照常执行。"
        ),
        params_schema=SetVisibilityParams,
        executor=_set_visibility,
    )
)


register(
    EditCapability(
        id="SET_RENDER_POLICY",
        family=FAMILY_STAT,
        title="设置展示策略",
        description=(
            "设置区域的展示策略：onEmpty（SHOW_PLACEHOLDER 显示自定义说明 / "
            "SHOW_EMPTY 保留空表 / HIDE 隐藏）、onFailure（SHOW_ERROR_PLACEHOLDER "
            "该区域显示错误占位、其它区域照常 / FAIL_REPORT 整份报表失败）、"
            "emptyText（无数据说明）、showWindowLabel（显示实际统计窗口标签）、"
            "showQualityBadge（显示质量标识）。"
            "**值为 0 不是无数据**；窗口与质量取不到就显示未知，不编一个。"
            "**什么时候用本能力**：用户说到「没有数据时显示什么」「无数据说明」"
            "「空结果保留还是隐藏」「失败时显示错误占位 / 整份报表失败」"
            "「打开窗口标签 / 质量标识」「关掉窗口标签 / 质量标识」这类"
            "**没有数据、失败与呈现口径**的要求 —— 全部走本能力。"
            "**四件事不能混**：无结果（没有记录）、值为 0、值为空（null）、"
            "**失败**。用户说「值为空」不是失败；用户说「取不到数据」不是"
            "值为 0。**质量展示项**用 SET_DATA_QUALITY_FIELDS。"
        ),
        params_schema=SetRenderPolicyParams,
        executor=_set_render_policy,
    )
)


register(
    EditCapability(
        id="SET_DATA_QUALITY_FIELDS",
        family=FAMILY_STAT,
        title="设置数据质量展示项",
        description=(
            "设置数据质量区域展示哪些质量项与是否显示详情："
            "fields 取 COVERAGE / MISSING / DUPLICATES / INVALID / FRESHNESS / SOURCE_STATUS；"
            "showDetails 控制详情。"
            "**不传 fields = 不改**；传空数组 = 清空展示项。"
            "质量数值来自已有载荷，前端不自己算覆盖率、不填补缺失。"
            "**什么时候用本能力**：用户说到「质量展示哪几项」「保留覆盖率和"
            "来源状态」「质量要不要详情」「关掉详情」这类**数据质量区域"
            "展示哪些指标**的要求 —— 全部走本能力。"
            "**窗口标签 / 质量标识开关**用 SET_RENDER_POLICY 的 "
            "showWindowLabel / showQualityBadge，不要用本能力。"
        ),
        params_schema=SetDataQualityFieldsParams,
        executor=_set_data_quality_fields,
    )
)


__all__ = [
    "CONDITIONAL_TARGETS",
    "DATA_QUALITY_FIELDS",
    "ON_EMPTY_BEHAVIORS",
    "ON_FAILURE_BEHAVIORS",
    "RemoveConditionalStyleParams",
    "SetConditionalStyleParams",
    "SetDataQualityFieldsParams",
    "SetRenderPolicyParams",
    "SetVisibilityParams",
]
