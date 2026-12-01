"""条件样式 / 条件显示 / 空态失败策略 / 质量项的**求值与接线**。

**协议依据**（``report-definition-v1.md``）：

* ``ReportRegion.conditionalStyles`` = ``List<ConditionalStyle>``
  —— ``{id, target, fieldRef?, condition, priority?, style}``；
* ``ReportRegion.visibility`` = ``VisibilitySpec``
  —— ``{mode, stage?, condition?}``；
* ``ReportRegion.renderPolicy`` = ``RegionRenderPolicy``
  —— ``{onEmpty, onFailure, emptyText, showWindowLabel, showQualityBadge}``；
* ``DataQualityComponent`` = ``{type, fields, showDetails}``；
* ``Condition`` = ``{type, left, operator, operands?}``，
  ``ConditionGroup`` = ``{type, logic, conditions}``；
* 表达式：``LiteralExpr`` / ``FieldExpr`` / ``ParameterExpr`` /
  ``ContextExpr`` / ``CallExpr``。

**这个模块只做两件事**：

1. **求值**：把定义里的条件在**已解析载荷**上算成「命中 / 不命中」，
   并按协议规则产出**最终样式**（高优先级覆盖同属性，同级按声明顺序）；
2. **规范化**：把外部提交的条件 / 样式 / 策略**校验成协议形状** ——
   不合法就明确报错，绝不静默忽略。

**它不改数值、不改分类、不改来源、不改全量合计、不改计算计划。**
样式只影响呈现：求值结果挂在载荷的 ``presentation`` 键下，由前端消费。

**几条硬纪律**（第三批验收判据）：

1. **条件比的是原始类型值**，不是显示串（不是 ``"600 kWh"``，是 ``600``）；
2. **REGION 目标不得隐式聚合多行** —— 多行区域（表格 / 图表）没有单值，
   用区域级条件去比它就是**拿多行当单值**，明确拒绝；
3. **空值语义明确**：``IS_NULL`` / ``IS_NOT_NULL`` 认空；其它比较遇到空值
   一律**不命中**（不报错、不当成 0）；
4. **BEFORE_DATA 阶段不得引用结果** —— 取数前还没有结果，
   条件里出现 ``FIELD`` 明确拒绝；
5. **系列级条件不做隐式聚合** —— ``SERIES`` 目标的条件只能用
   ``PARAMETER`` / ``LITERAL``；要按数据聚合才能决定的话，
   那是**协议没有的表达能力**，明确说明，不发明字段。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

# --------------------------------------------------------------------------
# 契约事实（取值域只在这里定义一次）
# --------------------------------------------------------------------------

#: 条件作用范围（协议 ``ConditionalStyle.target``）。
CONDITIONAL_TARGETS: tuple[str, ...] = ("REGION", "ROW", "CELL", "POINT", "SERIES")

#: 条件运算符（协议 ``Condition.operator``）。
CONDITION_OPERATORS: tuple[str, ...] = (
    "EQ",
    "NE",
    "GT",
    "GE",
    "LT",
    "LE",
    "IN",
    "NOT_IN",
    "BETWEEN",
    "CONTAINS",
    "STARTS_WITH",
    "IS_NULL",
    "IS_NOT_NULL",
)

#: 条件组的逻辑（协议 ``ConditionGroup.logic``）。
CONDITION_GROUP_LOGIC: tuple[str, ...] = ("AND", "OR", "NOT")

#: 表达式类型（协议 §LiteralExpr / FieldExpr / ParameterExpr / ContextExpr / CallExpr）。
EXPRESSION_TYPES: tuple[str, ...] = ("LITERAL", "FIELD", "PARAMETER", "CONTEXT", "CALL")

#: 可见性模式（协议 ``VisibilitySpec.mode``）。
VISIBILITY_MODES: tuple[str, ...] = ("ALWAYS", "CONDITIONAL")

#: 可见性求值阶段（协议 ``VisibilitySpec.stage``）。
VISIBILITY_STAGES: tuple[str, ...] = ("BEFORE_DATA", "AFTER_DATA")

#: 无数据行为（协议 ``RegionRenderPolicy.onEmpty``）。
ON_EMPTY_BEHAVIORS: tuple[str, ...] = ("SHOW_PLACEHOLDER", "SHOW_EMPTY", "HIDE")

#: 失败行为（协议 ``RegionRenderPolicy.onFailure``）。
ON_FAILURE_BEHAVIORS: tuple[str, ...] = ("FAIL_REPORT", "SHOW_ERROR_PLACEHOLDER")

#: 质量展示项（协议 ``DataQualityComponent.fields``）。
DATA_QUALITY_FIELDS: tuple[str, ...] = (
    "COVERAGE",
    "MISSING",
    "DUPLICATES",
    "INVALID",
    "FRESHNESS",
    "SOURCE_STATUS",
)

#: 条件样式可用的样式键（协议 ``StyleSpec``）。
STYLE_SPEC_KEYS: tuple[str, ...] = (
    "styleRefs",
    "fontFamily",
    "fontSize",
    "fontWeight",
    "textColor",
    "backgroundColor",
    "textAlign",
    "verticalAlign",
    "lineHeight",
    "padding",
    "margin",
    "border",
    "borderRadius",
    "opacity",
)

#: 字重取值域（协议 ``StyleSpec.fontWeight``）。
STYLE_FONT_WEIGHTS: tuple[str, ...] = ("NORMAL", "MEDIUM", "BOLD")

#: 水平对齐取值域（协议 ``StyleSpec.textAlign``）。
STYLE_TEXT_ALIGNS: tuple[str, ...] = ("LEFT", "CENTER", "RIGHT", "JUSTIFY")

#: 垂直对齐取值域（协议 ``StyleSpec.verticalAlign``）。
STYLE_VERTICAL_ALIGNS: tuple[str, ...] = ("TOP", "MIDDLE", "BOTTOM")

#: 区域执行状态（载荷级事实；不是协议字段，是**本批的运行事实**）。
REGION_STATUS_OK = "OK"
REGION_STATUS_EMPTY = "EMPTY"
REGION_STATUS_FAILED = "FAILED"

#: 报表级状态。
REPORT_STATUS_COMPLETE = "COMPLETE"
REPORT_STATUS_PARTIAL = "PARTIAL"
REPORT_STATUS_FAILED = "FAILED"

#: 颜色值：允许 ``#rgb`` / ``#rrggbb`` / ``#rrggbbaa`` 或常见颜色关键字。
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")
_COLOR_KEYWORDS: tuple[str, ...] = (
    "red", "green", "blue", "yellow", "orange", "purple", "pink", "gray", "grey",
    "black", "white", "brown", "cyan", "magenta", "teal", "navy", "olive", "lime",
    "aqua", "silver", "maroon", "lightblue", "lightgreen", "lightyellow",
    "lightgray", "lightgrey", "darkred", "darkgreen", "darkblue", "darkgray",
    "darkgrey", "transparent",
)

#: 规则 ID / 名称的合法字符。
_RULE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


# --------------------------------------------------------------------------
# 错误
# --------------------------------------------------------------------------

class ConditionalStyleError(ValueError):
    """条件 / 样式 / 策略不合法。

    ``reason`` 是机器可读的原因码（与能力层的错误反馈同源）。
    """

    def __init__(self, message: str, *, reason: str = "invalid_condition", field_path: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.field_path = field_path


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------

def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def normalize_color(value: Any) -> str:
    """颜色值规范化：``#RGB`` → ``#rrggbb``；关键字原样（转小写）。"""
    text = str(value or "").strip()
    if not text:
        raise ConditionalStyleError("颜色不能为空。", reason="invalid_color", field_path="style")
    if text.startswith("#"):
        body = text[1:]
        if not all(ch in "0123456789abcdefABCDEF" for ch in body):
            raise ConditionalStyleError(
                f"颜色 {text!r} 不是合法的十六进制色值。",
                reason="invalid_color",
                field_path="style",
            )
        if len(body) == 3:
            return "#" + "".join(ch * 2 for ch in body).lower()
        if len(body) in (6, 8):
            return "#" + body.lower()
        raise ConditionalStyleError(
            f"颜色 {text!r} 的长度不对（应为 #RGB / #RRGGBB / #RRGGBBAA）。",
            reason="invalid_color",
            field_path="style",
        )
    lowered = text.lower()
    if lowered in _COLOR_KEYWORDS:
        return lowered
    raise ConditionalStyleError(
        f"颜色 {text!r} 不是可识别的色值（用 #RRGGBB 或常见颜色名）。",
        reason="invalid_color",
        field_path="style",
    )


def _coerce_int(value: Any) -> int | None:
    """把**整数形状**的值收成整数；不是整数形状就返回 ``None``。

    模型经常把 ``20`` 写成 ``"20"``（JSON 里字符串化）。那是**同一件事**，
    不是错 —— 收一下能省掉一整轮重试。收不了（``"高"`` / ``True`` / ``1.5``）
    就返回 ``None``，由调用方明确拒绝。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _coerce_number(value: Any) -> Any:
    """把**数字形状**的字符串收成数字；不是数字形状就原样返回。

    只收**纯数字形状**（``"90"`` / ``" 0.9 "``）—— 文本类字面值
    （状态「异常」、设备名）原样保留，不会被误当成数字。
    """
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return value
        try:
            if any(ch in text for ch in ".eE"):
                number = float(text)
            else:
                number = int(text)
        except ValueError:
            return value
        return number
    return value


#: 样式键的等价写法（同一个意思，只收形状不收口径）。
_STYLE_KEY_ALIASES: dict[str, str] = {
    "background": "backgroundColor",
    "bg": "backgroundColor",
    "backgroundColorHex": "backgroundColor",
    "fontColor": "textColor",
    "color": "textColor",
}


def normalize_style(raw: Any, *, field_path: str = "style") -> dict[str, Any]:
    """把样式校验成协议 ``StyleSpec`` 形状（**只留认得的键**）。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConditionalStyleError(
            "样式必须是一个对象。", reason="invalid_style", field_path=field_path
        )
    out: dict[str, Any] = {}
    for key, value in raw.items():
        # 等价的键名（同一个意思）：模型常写 ``background`` / ``bg``。
        key = _STYLE_KEY_ALIASES.get(key, key)
        if key not in STYLE_SPEC_KEYS:
            raise ConditionalStyleError(
                f"样式键 {key!r} 不在协议允许的取值域里：{'、'.join(STYLE_SPEC_KEYS)}。",
                reason="unknown_style_key",
                field_path=f"{field_path}.{key}",
            )
        if value is None:
            continue
        if key in ("textColor", "backgroundColor"):
            out[key] = normalize_color(value)
        elif key == "fontWeight":
            text = str(value).strip().upper()
            if text not in STYLE_FONT_WEIGHTS:
                raise ConditionalStyleError(
                    f"fontWeight 取值 {value!r} 不合法：{'、'.join(STYLE_FONT_WEIGHTS)}。",
                    reason="invalid_style_value",
                    field_path=f"{field_path}.{key}",
                )
            out[key] = text
        elif key in ("textAlign", "verticalAlign"):
            allowed = STYLE_TEXT_ALIGNS if key == "textAlign" else STYLE_VERTICAL_ALIGNS
            text = str(value).strip().upper()
            if text not in allowed:
                raise ConditionalStyleError(
                    f"{key} 取值 {value!r} 不合法：{'、'.join(allowed)}。",
                    reason="invalid_style_value",
                    field_path=f"{field_path}.{key}",
                )
            out[key] = text
        elif key == "opacity":
            if not _is_number(value) or not (0.0 <= float(value) <= 1.0):
                raise ConditionalStyleError(
                    f"opacity 取值 {value!r} 不合法：必须是 0 到 1 之间的数。",
                    reason="invalid_style_value",
                    field_path=f"{field_path}.{key}",
                )
            out[key] = float(value)
        elif key in ("lineHeight",):
            if not _is_number(value):
                raise ConditionalStyleError(
                    f"{key} 取值 {value!r} 不合法：必须是数。",
                    reason="invalid_style_value",
                    field_path=f"{field_path}.{key}",
                )
            out[key] = float(value)
        elif key == "fontSize" or key == "borderRadius":
            # 长度类：接受 ``{"value": n, "unit": "PX"}`` 或裸数字。
            if isinstance(value, dict):
                unit = str(value.get("unit") or "PX").upper()
                if unit not in ("PX", "PERCENT"):
                    raise ConditionalStyleError(
                        f"{key} 的单位 {value.get('unit')!r} 不合法（只允许 PX / PERCENT）。",
                        reason="invalid_style_value",
                        field_path=f"{field_path}.{key}",
                    )
                number = value.get("value")
                if not _is_number(number):
                    raise ConditionalStyleError(
                        f"{key} 的取值格式不对。",
                        reason="invalid_style_value",
                        field_path=f"{field_path}.{key}",
                    )
                out[key] = {"value": number, "unit": unit}
            elif _is_number(value):
                out[key] = {"value": value, "unit": "PX"}
            else:
                raise ConditionalStyleError(
                    f"{key} 取值 {value!r} 不合法。",
                    reason="invalid_style_value",
                    field_path=f"{field_path}.{key}",
                )
        elif key == "styleRefs":
            if not isinstance(value, list):
                raise ConditionalStyleError(
                    "styleRefs 必须是数组。",
                    reason="invalid_style_value",
                    field_path=f"{field_path}.{key}",
                )
            # 引用项有两种形态：**样式字典**（渲染层能直接用的那一层）
            # 与**字符串引用名**。字典原样留着（别把它 str 掉）。
            refs: list[Any] = []
            for item in value:
                if isinstance(item, dict):
                    refs.append(item)
                else:
                    refs.append(str(item))
            out[key] = refs
        else:
            out[key] = value
    if not _style_applies(out):
        # 规则「成立但不显示」——用户看到的候选卡写着要变色，页面却不变。
        #
        # 现场实证（第三批主链第 10 次实跑 final10，第 7 步）：模型把颜色写进
        # ``styleRefs: ["#800080"]``（字符串引用名）。这份报表里**没有已登记的
        # 样式**可查（styleRefs 的引用名无处可解），渲染层拿不到任何可写属性
        # → 规则命中了、画面却一点没变。
        #
        # 这里在**落笔前**就拒绝，并说清该怎么写 —— 与其让用户对着一个
        # 「什么也没发生」的候选卡发愣，不如让模型在**同一轮**里改对。
        raise ConditionalStyleError(
            "条件样式至少要有一个**能直接生效**的属性"
            "（textColor / backgroundColor / fontWeight / fontSize / "
            "borderRadius / opacity 等）。"
            "styleRefs 里写样式字典（{'textColor': '#800080'}）也可以，"
            "但只写一个字符串引用名时没有已登记样式可查，规则会「成立但不显示」——"
            "要设颜色请直接写 textColor 或 backgroundColor。",
            reason="style_without_effect",
            field_path=field_path,
        )
    return out


def _style_applies(style: dict[str, Any]) -> bool:
    """这份样式**能不能真的生效**（渲染层能拿到可写的属性）。

    判据：样式里**有**一个渲染层认得的属性（``styleRefs`` 里的样式字典
    展开后也算）。只有字符串引用名的 ``styleRefs`` **不算** ——
    引用名在这份报表里查不到东西，展开出来还是空的。
    """
    for key, value in style.items():
        if key == "styleRefs":
            for ref in value or []:
                payload = (
                    ref.get("style")
                    if isinstance(ref, dict) and isinstance(ref.get("style"), dict)
                    else ref
                )
                if not isinstance(payload, dict):
                    continue
                if any(
                    item != "styleRefs" and payload.get(item) is not None
                    for item in STYLE_SPEC_KEYS
                ):
                    return True
            continue
        if value is not None:
            return True
    return False


def resolve_style_refs(style: dict[str, Any]) -> dict[str, Any]:
    """把 ``styleRefs`` 里的**样式字典**展开进样式（按顺序叠加）。

    协议里 ``styleRefs`` 是「引用已登记样式」；这份报表的**渲染口径**是
    「引用项就是一层样式字典」（区域样式层 ``region.styleRefs`` 就是这么
    应用的：``frontend/pages/workbench_presentation.js`` 的
    ``nodeStyleSources()``）。所以这里按同一口径展开：

    * 引用项是字典（``{'textColor': ...}`` 或 ``{'style': {...}}``）→ 展开；
    * 引用项是**字符串** → **无处可查**（这份报表没有样式名注册表），
      不猜、不编，原样留着（展开后仍为空）。

    展开在**服务端**做：前端只消费呈现事实（样式怎么合成是服务端的口径）。
    """
    if not isinstance(style, dict):
        return {}
    refs = style.get("styleRefs")
    if not isinstance(refs, list) or not refs:
        return {k: v for k, v in style.items() if k != "styleRefs"}
    out: dict[str, Any] = {}
    for ref in refs:
        payload = (
            ref.get("style")
            if isinstance(ref, dict) and isinstance(ref.get("style"), dict)
            else ref
        )
        if not isinstance(payload, dict):
            continue
        for key, value in payload.items():
            if key == "styleRefs" or value is None:
                continue
            out[key] = value
    for key, value in style.items():
        if key == "styleRefs" or value is None:
            continue
        out[key] = value
    return out


# --------------------------------------------------------------------------
# 条件表达式
# --------------------------------------------------------------------------

#: 表达式里**能唯一认出类型**的键：缺 ``type`` 时按它推断（不猜）。
#:
#: 三种表达式的判别键互不相同（fieldRef / parameterRef / value），
#: 所以「缺 type」不是歧义 —— 按判别键补回 type 是**无损**的。
_EXPRESSION_TYPE_BY_KEY: tuple[tuple[str, str], ...] = (
    ("fieldRef", "FIELD"),
    ("parameterRef", "PARAMETER"),
    ("value", "LITERAL"),
)

#: 比较值可能被写成这些键（都表示「右边那个字面值」）。
_OPERAND_VALUE_KEYS: tuple[str, ...] = (
    "value",
    "values",
    "operand",
    "operands",
    "threshold",
    "compareValue",
    "right",
    "rightValue",
)

#: 列表被写成对象时的**壳键**（模型 / JSON 序列化常见）。
_LIST_WRAPPER_KEYS: tuple[str, ...] = ("item", "items", "value", "values", "0")


def _infer_expression_type(raw: dict[str, Any]) -> str:
    """缺 ``type`` 时按判别键推断表达式的类型（认不出就返回空串）。"""
    for key, expression_type in _EXPRESSION_TYPE_BY_KEY:
        if key in raw and raw.get(key) not in (None, ""):
            return expression_type
    return ""


def _unwrap_operand_list(raw: Any) -> Any:
    """把「被写成对象」的表达式列表还原成列表。

    模型常把 ``[{'type': 'LITERAL', 'value': 0.9}]`` 写成
    ``{'item': {...}}`` 或 ``{'0': {...}}`` —— **同一个意思**，
    这里只做无损的还原（还原不了就原样交给校验报错，不猜）。
    """
    if not isinstance(raw, dict):
        return raw
    keys = list(raw.keys())
    if len(keys) == 1:
        only = keys[0]
        if only in _LIST_WRAPPER_KEYS and isinstance(raw[only], (dict, list)):
            inner = raw[only]
            if isinstance(inner, list):
                return inner
            return [inner]
    if keys and all(str(key).isdigit() for key in keys):
        return [raw[key] for key in sorted(keys, key=lambda k: int(k))]
    return raw


def normalize_expression(raw: Any, *, field_path: str = "condition") -> dict[str, Any]:
    """把一个表达式校验成协议形状。"""
    if not isinstance(raw, dict):
        raise ConditionalStyleError(
            "表达式必须是一个对象。",
            reason="invalid_expression",
            field_path=field_path,
        )
    expr_type = str(raw.get("type") or "").strip().upper()
    if not expr_type:
        # **缺 type 就按判别键补**（fieldRef / parameterRef / value 各对应
        # 一种类型，不会歧义）—— 现场实证：模型把表达式写成
        # ``{'fieldRef': 'onlineRate'}``（漏了 type），试做整轮失败。
        expr_type = _infer_expression_type(raw)
        if not expr_type:
            raise ConditionalStyleError(
                "表达式缺少 type：收到的键是 "
                f"{sorted(raw.keys())}。"
                "每种表达式都靠一个判别键认出来 —— "
                "字面值 {'type': 'LITERAL', 'value': 0.9}、"
                "字段 {'type': 'FIELD', 'fieldRef': 'energyKwh'}、"
                "参数 {'type': 'PARAMETER', 'parameterRef': 'showTrend'}。",
                reason="invalid_expression",
                field_path=f"{field_path}.type",
            )
    if expr_type not in EXPRESSION_TYPES:
        raise ConditionalStyleError(
            f"表达式类型 {raw.get('type')!r} 不合法：{'、'.join(EXPRESSION_TYPES)}。"
            "每个表达式都要写 type —— "
            "字面值 {'type': 'LITERAL', 'value': 0.9}、"
            "字段 {'type': 'FIELD', 'fieldRef': 'energyKwh'}、"
            "参数 {'type': 'PARAMETER', 'parameterRef': 'showTrend'}。",
            reason="invalid_expression",
            field_path=f"{field_path}.type",
        )
    if expr_type == "LITERAL":
        if "value" not in raw:
            raise ConditionalStyleError(
                "字面值表达式必须有 value。",
                reason="invalid_expression",
                field_path=f"{field_path}.value",
            )
        # 数字形状的字符串收成数字（模型常把 90 写成 "90"）——
        # 收的是**同一件事**，不是改口径；文本字面值原样保留。
        return {"type": "LITERAL", "value": _coerce_number(raw.get("value"))}
    if expr_type == "FIELD":
        field_ref = str(raw.get("fieldRef") or "").strip()
        if not field_ref:
            raise ConditionalStyleError(
                "字段表达式必须写 fieldRef。",
                reason="invalid_expression",
                field_path=f"{field_path}.fieldRef",
            )
        return {"type": "FIELD", "fieldRef": field_ref}
    if expr_type == "PARAMETER":
        parameter_ref = str(raw.get("parameterRef") or "").strip()
        if not parameter_ref:
            raise ConditionalStyleError(
                "参数表达式必须写 parameterRef。",
                reason="invalid_expression",
                field_path=f"{field_path}.parameterRef",
            )
        return {"type": "PARAMETER", "parameterRef": parameter_ref}
    if expr_type == "CONTEXT":
        path = str(raw.get("path") or "").strip()
        if not path:
            raise ConditionalStyleError(
                "上下文表达式必须写 path。",
                reason="invalid_expression",
                field_path=f"{field_path}.path",
            )
        return {"type": "CONTEXT", "path": path}
    arguments = raw.get("arguments")
    if not isinstance(arguments, list) or not arguments:
        raise ConditionalStyleError(
            "函数表达式必须写非空的 arguments。",
            reason="invalid_expression",
            field_path=f"{field_path}.arguments",
        )
    function_ref = str(raw.get("functionRef") or "").strip()
    if not function_ref:
        raise ConditionalStyleError(
            "函数表达式必须写 functionRef。",
            reason="invalid_expression",
            field_path=f"{field_path}.functionRef",
        )
    return {
        "type": "CALL",
        "functionRef": function_ref,
        "arguments": [
            normalize_expression(item, field_path=f"{field_path}.arguments[{index}]")
            for index, item in enumerate(arguments)
        ],
    }


def _infer_left_expression(raw: dict[str, Any]) -> Any:
    """扁平写法的条件（没有 ``left``）→ 左边那个表达式。

    扁平写法长这样（现场实证，模型常这么写）::

        {'fieldRef': 'onlineRate', 'operator': 'LT', 'value': '0.9'}

    它和协议写法是**同一个意思**：左边是字段、右边是字面值。
    这里按判别键把左边还原出来；认不出就返回 ``None``（交给校验报错，
    不猜、不放水）。
    """
    for key, expression_type in _EXPRESSION_TYPE_BY_KEY:
        if key in raw and raw.get(key) not in (None, ""):
            # ``value`` 既是「左边的字面值」也是「右边的字面值」：
            # 扁平写法里它只能是右边（左边是字段 / 参数）。
            if expression_type == "LITERAL":
                continue
            return {key: raw.get(key), "type": expression_type}
    return None


def normalize_condition(raw: Any, *, field_path: str = "condition") -> dict[str, Any]:
    """把一个条件（单个 / 条件组）校验成协议形状。"""
    if isinstance(raw, list):
        # 多个条件写成裸列表 —— 按 AND 条件组收（同一个意思）。
        if not raw:
            raise ConditionalStyleError(
                "条件不能是空列表。",
                reason="invalid_condition",
                field_path=field_path,
            )
        return {
            "type": "GROUP",
            "logic": "AND",
            "conditions": [
                normalize_condition(item, field_path=f"{field_path}[{index}]")
                for index, item in enumerate(raw)
            ],
        }
    if not isinstance(raw, dict):
        raise ConditionalStyleError(
            "条件必须是一个对象。",
            reason="invalid_condition",
            field_path=field_path,
        )
    raw_type = str(raw.get("type") or "CONDITION").strip().upper()
    if raw_type == "GROUP" or isinstance(raw.get("conditions"), list):
        logic = str(raw.get("logic") or "AND").strip().upper()
        if logic not in CONDITION_GROUP_LOGIC:
            raise ConditionalStyleError(
                f"条件组逻辑 {raw.get('logic')!r} 不合法：{'、'.join(CONDITION_GROUP_LOGIC)}。",
                reason="invalid_condition",
                field_path=f"{field_path}.logic",
            )
        conditions = raw.get("conditions")
        if not isinstance(conditions, list) or not conditions:
            raise ConditionalStyleError(
                "条件组必须有非空的 conditions。",
                reason="invalid_condition",
                field_path=f"{field_path}.conditions",
            )
        return {
            "type": "GROUP",
            "logic": logic,
            "conditions": [
                normalize_condition(item, field_path=f"{field_path}.conditions[{index}]")
                for index, item in enumerate(conditions)
            ],
        }
    operator = str(raw.get("operator") or "").strip().upper()
    if operator not in CONDITION_OPERATORS:
        raise ConditionalStyleError(
            f"运算符 {raw.get('operator')!r} 不合法：{'、'.join(CONDITION_OPERATORS)}。",
            reason="invalid_condition",
            field_path=f"{field_path}.operator",
        )
    # 左边：写 ``left`` 就用 ``left``；没写就按**判别键**从扁平写法里取
    # （现场实证：模型写成 ``{'fieldRef': ..., 'operator': ..., 'value': ...}``）。
    left_raw = raw.get("left")
    if left_raw is None:
        left_raw = _infer_left_expression(raw)
    left = normalize_expression(left_raw, field_path=f"{field_path}.left")
    operands_raw = raw.get("operands")
    if operands_raw is None:
        # 右边：没写 ``operands`` 就找等价的键（``value`` / ``threshold`` …）。
        for key in _OPERAND_VALUE_KEYS:
            if key in raw and raw.get(key) is not None:
                operands_raw = raw.get(key)
                break
    operands: list[dict[str, Any]] = []
    if operands_raw is not None:
        operands_raw = _unwrap_operand_list(operands_raw)
        if isinstance(operands_raw, (str, int, float)) and not isinstance(
            operands_raw, bool
        ):
            # 右边直接写成一个裸值 —— 就是**一个字面值**（同一个意思）。
            operands_raw = [{"type": "LITERAL", "value": operands_raw}]
        if isinstance(operands_raw, dict):
            # 单个表达式写成对象而不是数组 —— **同一个意思**，收成一个元素的数组。
            operands_raw = [operands_raw]
        if not isinstance(operands_raw, list):
            raise ConditionalStyleError(
                "operands 必须是表达式数组，例如 "
                "[{'type': 'LITERAL', 'value': 0.9}]（单个也要写成数组）。"
                f"收到的是 {type(operands_raw).__name__}。",
                reason="invalid_condition",
                field_path=f"{field_path}.operands",
            )
        operands = [
            normalize_expression(
                # 列表里直接写裸值（0.9）—— 就是**一个字面值**（同一个意思）。
                {"type": "LITERAL", "value": item}
                if isinstance(item, (str, int, float)) and not isinstance(item, bool)
                else item,
                field_path=f"{field_path}.operands[{index}]",
            )
            for index, item in enumerate(operands_raw)
        ]
    if operator in ("BETWEEN", "IN", "NOT_IN") and len(operands) < 2:
        raise ConditionalStyleError(
            f"运算符 {operator} 至少需要 2 个 operands。",
            reason="invalid_condition",
            field_path=f"{field_path}.operands",
        )
    if operator not in ("BETWEEN", "IN", "NOT_IN", "IS_NULL", "IS_NOT_NULL") and not operands:
        raise ConditionalStyleError(
            f"运算符 {operator} 需要至少 1 个 operands。",
            reason="invalid_condition",
            field_path=f"{field_path}.operands",
        )
    if operator in ("IS_NULL", "IS_NOT_NULL") and operands:
        raise ConditionalStyleError(
            f"运算符 {operator} 不接受 operands。",
            reason="invalid_condition",
            field_path=f"{field_path}.operands",
        )
    # 布尔形状的字符串收成布尔（**只对参数比较**）：
    # 现场实证（第三批说明书第 7 步）—— 模型把参数条件写成
    # ``{'type': 'LITERAL', 'value': 'true'}``，而参数的真值是布尔
    # ``True``，字符串比不相等 → 规则永不命中，系列没有变紫。
    # 「true」/「false」在这里就是**同一个意思**的两种写法。
    # 字段比较不做这件事：字段值本身可能是文本「true」。
    if left.get("type") == "PARAMETER":
        for operand in operands:
            if operand.get("type") != "LITERAL":
                continue
            value = operand.get("value")
            if isinstance(value, str) and value.strip().lower() in ("true", "false"):
                operand["value"] = value.strip().lower() == "true"
    return {
        "type": "CONDITION",
        "left": left,
        "operator": operator,
        "operands": operands,
    }


def condition_expression_types(condition: Any) -> set[str]:
    """条件里用到的表达式类型集合（判断「有没有引用结果」）。"""
    found: set[str] = set()
    if not isinstance(condition, dict):
        return found
    if str(condition.get("type") or "CONDITION").strip().upper() == "GROUP":
        for item in condition.get("conditions") or []:
            found |= condition_expression_types(item)
        return found
    left = condition.get("left")
    if isinstance(left, dict):
        found.add(str(left.get("type") or "").upper())
        found |= condition_expression_types(left)
    for operand in condition.get("operands") or []:
        if isinstance(operand, dict):
            found.add(str(operand.get("type") or "").upper())
            found |= condition_expression_types(operand)
    return found


def condition_field_refs(condition: Any) -> set[str]:
    """条件里引用到的字段名（FIELD 表达式）。"""
    refs: set[str] = set()
    if not isinstance(condition, dict):
        return refs
    if str(condition.get("type") or "CONDITION").strip().upper() == "GROUP":
        for item in condition.get("conditions") or []:
            refs |= condition_field_refs(item)
        return refs
    for expr in [condition.get("left"), *(condition.get("operands") or [])]:
        if isinstance(expr, dict) and str(expr.get("type") or "").upper() == "FIELD":
            ref = str(expr.get("fieldRef") or "").strip()
            if ref:
                refs.add(ref)
        elif isinstance(expr, dict):
            refs |= condition_field_refs(expr)
    return refs


def condition_parameter_refs(condition: Any) -> set[str]:
    """条件里引用到的参数名（PARAMETER 表达式）。"""
    refs: set[str] = set()
    if not isinstance(condition, dict):
        return refs
    if str(condition.get("type") or "CONDITION").strip().upper() == "GROUP":
        for item in condition.get("conditions") or []:
            refs |= condition_parameter_refs(item)
        return refs
    for expr in [condition.get("left"), *(condition.get("operands") or [])]:
        if isinstance(expr, dict) and str(expr.get("type") or "").upper() == "PARAMETER":
            ref = str(expr.get("parameterRef") or "").strip()
            if ref:
                refs.add(ref)
        elif isinstance(expr, dict):
            refs |= condition_parameter_refs(expr)
    return refs


# --------------------------------------------------------------------------
# 字段引用解析：模型写的字段名 → 这一列真正的取值键
# --------------------------------------------------------------------------
#
# 表格的行是**按列的取值键**拼出来的（形如 ``section_4.col_2``）：
# 条件样式要作用到哪一格、要比哪个值，说的一定是**这个键**。
#
# 但模型通常写的是「这一列**是什么**」—— 显示名（「设备耗电」）或
# 产品口径名（``energyKwh``）。服务端把这两种写法都解析成列的取值键：
# 解析不出来就**明确失败**，不静默留一条永远不命中的规则。

#: 产品词表的反向索引（口径名 → 产品措辞集合）。按需算一次。
_VOCABULARY_LABELS: dict[str, set[str]] | None = None


def _vocabulary_labels() -> dict[str, set[str]]:
    """产品词表的反向索引。

    词表本身是产品登记的「措辞 → 口径」对照（``PRODUCT_COLUMN_VOCABULARY``），
    这里只是**反着看**：某个口径名对应哪些产品措辞。
    """
    global _VOCABULARY_LABELS
    if _VOCABULARY_LABELS is None:
        from app.services.simulated_field_semantics import PRODUCT_COLUMN_VOCABULARY

        index: dict[str, set[str]] = {}
        for label, canonical in PRODUCT_COLUMN_VOCABULARY.items():
            index.setdefault(str(canonical).strip(), set()).add(str(label).strip())
        _VOCABULARY_LABELS = index
    return _VOCABULARY_LABELS


def resolve_column_field_ref(
    columns: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...] | None,
    field_ref: str,
) -> str | None:
    """把「字段名」解析成**这一列真正的取值键**。

    解析顺序（先准后宽）：

    1. 就是某一列的取值键 → 原样返回；
    2. 某一列的**显示名** → 该列的取值键；
    3. **产品口径名**（``energyKwh`` 这类）→ 显示名对得上这个口径的列，
       **唯一**才认（对不上或不唯一都不认）。

    认不出来 → ``None``：调用方按契约硬失败 —— 静默留着等于
    「规则还在、就是永远不命中」，那比报错更坏。
    """
    ref = str(field_ref or "").strip()
    if not ref:
        return None
    column_list = [column for column in (columns or []) if isinstance(column, Mapping)]
    for column in column_list:
        if str(column.get("fieldRef") or "").strip() == ref:
            return ref
    for column in column_list:
        if str(column.get("label") or "").strip() == ref:
            key = str(column.get("fieldRef") or "").strip()
            if key:
                return key
    labels = _vocabulary_labels().get(ref)
    if labels:
        hits = {
            str(column.get("fieldRef") or "").strip()
            for column in column_list
            if str(column.get("label") or "").strip() in labels
            and str(column.get("fieldRef") or "").strip()
        }
        if len(hits) == 1:
            return next(iter(hits))
    return None


def _rewrite_expr_field_ref(
    expr: Any, columns: list[Mapping[str, Any]]
) -> tuple[Any, set[str]]:
    """改写一个表达式里的 ``FIELD`` 引用。返回 ``(新表达式, 没解析出来的字段)``。"""
    if not isinstance(expr, Mapping):
        return expr, set()
    if str(expr.get("type") or "").strip().upper() != "FIELD":
        return expr, set()
    ref = str(expr.get("fieldRef") or "").strip()
    if not ref:
        return expr, set()
    resolved = resolve_column_field_ref(columns, ref)
    if not resolved:
        return expr, {ref}
    return {**expr, "fieldRef": resolved}, set()


def _rewrite_condition_field_refs(
    condition: Any, columns: list[Mapping[str, Any]]
) -> tuple[Any, set[str]]:
    """改写条件里所有 ``FIELD`` 表达式。返回 ``(新条件, 没解析出来的字段)``。"""
    if not isinstance(condition, Mapping):
        return condition, set()
    raw_type = str(condition.get("type") or "CONDITION").strip().upper()
    if raw_type == "GROUP":
        items: list[Any] = []
        unresolved: set[str] = set()
        for item in condition.get("conditions") or []:
            new_item, missed = _rewrite_condition_field_refs(item, columns)
            items.append(new_item)
            unresolved |= missed
        return {**condition, "conditions": items}, unresolved
    result = dict(condition)
    unresolved: set[str] = set()
    left = condition.get("left")
    if isinstance(left, Mapping):
        new_left, missed = _rewrite_expr_field_ref(left, columns)
        result["left"] = new_left
        unresolved |= missed
    operands: list[Any] = []
    for operand in condition.get("operands") or []:
        if isinstance(operand, Mapping):
            new_operand, missed = _rewrite_expr_field_ref(operand, columns)
            operands.append(new_operand)
            unresolved |= missed
        else:
            operands.append(operand)
    result["operands"] = operands
    return result, unresolved


def resolve_rule_field_refs(
    rule: Mapping[str, Any], columns: list[Mapping[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    """把一条规则里的**字段引用**都解析成列的取值键。

    解析的是两处：

    * ``rule.fieldRef`` —— 单元格级规则作用在哪一列；
    * 条件里所有 ``FIELD`` 表达式 —— 跟哪个值比。

    返回 ``(新规则, 没解析出来的字段名)``。**只给表格用**：
    图表的字段是编码里的口径名，指标卡的字段是区域单值，都不是列的取值键。
    """
    result = dict(rule)
    unresolved: set[str] = set()
    field_ref = str(rule.get("fieldRef") or "").strip()
    if field_ref:
        resolved = resolve_column_field_ref(columns, field_ref)
        if resolved:
            result["fieldRef"] = resolved
        else:
            unresolved.add(field_ref)
    condition, missed = _rewrite_condition_field_refs(rule.get("condition"), columns)
    if isinstance(condition, Mapping):
        result["condition"] = condition
    unresolved |= missed
    return result, sorted(unresolved)


# --------------------------------------------------------------------------
# 求值
# --------------------------------------------------------------------------

@dataclass
class EvalScope:
    """一次求值能看到的全部事实。

    * ``row`` —— 当前行 / 当前点的**原始字段值**（表格行、图表点）；
    * ``regionValues`` —— 区域级**单值**（指标卡的指标值）；
    * ``parameters`` —— 报表已登记参数的**当前值**。
    """

    row: dict[str, Any] = field(default_factory=dict)
    region_values: dict[str, Any] = field(default_factory=dict)
    parameters: dict[str, Any] = field(default_factory=dict)

    def resolve(self, expr: Any) -> Any:
        expr_type = str(expr.get("type") or "").upper()
        if expr_type == "LITERAL":
            return expr.get("value")
        if expr_type == "FIELD":
            field_ref = str(expr.get("fieldRef") or "")
            if field_ref in self.row:
                return self.row[field_ref]
            return self.region_values.get(field_ref)
        if expr_type == "PARAMETER":
            return self.parameters.get(str(expr.get("parameterRef") or ""))
        raise ConditionalStyleError(
            f"表达式类型 {expr_type!r} 在条件求值里不支持。",
            reason="unsupported_expression",
        )


def _compare(left: Any, right: Any, operator: str) -> bool:
    """一次比较（**原始类型值**）。

    空值语义：除 ``IS_NULL`` / ``IS_NOT_NULL`` 外，
    任何一侧为空 → **不命中**（不报错、不当成 0）。
    类型不同（数 vs 字符串）→ 不命中（不静默转类型）。
    """
    if operator == "IS_NULL":
        return left is None
    if operator == "IS_NOT_NULL":
        return left is not None
    if left is None or right is None:
        return False
    if operator == "EQ":
        return _equal(left, right)
    if operator == "NE":
        return not _equal(left, right)
    if operator in ("GT", "GE", "LT", "LE"):
        if _is_number(left) and _is_number(right):
            pass
        elif isinstance(left, str) and isinstance(right, str):
            pass
        else:
            # 类型不可比 —— 不猜、不转换。
            return False
        if operator == "GT":
            return left > right
        if operator == "GE":
            return left >= right
        if operator == "LT":
            return left < right
        return left <= right
    if operator == "CONTAINS":
        if isinstance(left, str) and isinstance(right, str):
            return right in left
        if isinstance(left, (list, tuple)):
            return any(_equal(item, right) for item in left)
        return False
    if operator == "STARTS_WITH":
        if isinstance(left, str) and isinstance(right, str):
            return left.startswith(right)
        return False
    return False


def _equal(left: Any, right: Any) -> bool:
    if _is_bool(left) or _is_bool(right):
        return _is_bool(left) and _is_bool(right) and left == right
    if _is_number(left) and _is_number(right):
        return float(left) == float(right)
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    if left is None and right is None:
        return True
    return False


def evaluate_condition(condition: Any, scope: EvalScope) -> bool:
    """求值一个条件（单个 / 条件组）。

    求不出来（表达式类型不支持）→ **抛错**，不静默当成不命中。
    """
    if not isinstance(condition, dict):
        raise ConditionalStyleError(
            "条件必须是一个对象。", reason="invalid_condition"
        )
    raw_type = str(condition.get("type") or "CONDITION").strip().upper()
    if raw_type == "GROUP":
        logic = str(condition.get("logic") or "AND").strip().upper()
        results = [
            evaluate_condition(item, scope)
            for item in (condition.get("conditions") or [])
        ]
        if logic == "AND":
            return all(results)
        if logic == "OR":
            return any(results)
        # NOT：一组条件取反（组内全部成立才不命中）。
        return not all(results)
    operator = str(condition.get("operator") or "").strip().upper()
    left = scope.resolve(condition.get("left") or {})
    operands = [
        scope.resolve(operand) for operand in (condition.get("operands") or [])
    ]
    if operator == "IN":
        return any(_equal(left, item) for item in operands)
    if operator == "NOT_IN":
        return not any(_equal(left, item) for item in operands)
    if operator == "BETWEEN":
        if len(operands) < 2:
            return False
        low, high = operands[0], operands[1]
        if low is None or high is None:
            return False
        return _compare(left, low, "GE") and _compare(left, high, "LE")
    if not operands:
        return False
    return _compare(left, operands[0], operator)


# --------------------------------------------------------------------------
# 规则排序与样式合并
# --------------------------------------------------------------------------

def sort_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按协议排规则：**优先级高的在前；同优先级按声明顺序**。

    声明顺序 = 规则在 ``conditionalStyles`` 列表里的下标（稳定排序，
    同优先级的先后关系保持不变）。
    """
    indexed = list(enumerate(rules))
    indexed.sort(key=lambda pair: (-int(pair[1].get("priority") or 0), pair[0]))
    return [rule for _, rule in indexed]


def merge_styles(styles: list[Any]) -> dict[str, Any]:
    """合并命中规则的样式。

    ``styles`` 已按「**优先级降序**；同优先级按**声明顺序**」排好
    （``sort_rules`` 的输出）。每一项可以是：

    * 样式字典 ``{属性: 值}``（优先级按 0 算）；
    * ``(样式字典, 优先级)`` 二元组。

    **谁赢**：优先级**高**的赢；**同优先级时后声明的赢**（协议 §样式合并）。

    实现：从前往后遍历，属性第一次被写下后就不再被**低优先级**覆盖；
    同优先级的后声明者**可以**覆盖先声明者（这就是「同级后声明的赢」）。

    早期实现把遍历**倒过来**做（``setdefault``），结果**低优先级先占住键**
    —— 方向反了：优先级 10 的规则会赢过优先级 20 的规则。
    实测（第三批说明书第 8 步）：「极高耗电」优先级 20（紫字）与「高耗电」
    优先级 10（红字）命中同一单元格时，低优先级的红字赢 —— 与协议相反。
    """
    merged: dict[str, Any] = {}
    holder: dict[str, int] = {}
    for index, entry in enumerate(styles):
        if isinstance(entry, tuple):
            style, priority = entry
        else:
            style, priority = entry, 0
        if not isinstance(style, dict):
            continue
        try:
            priority_value = int(priority)
        except (TypeError, ValueError):
            priority_value = 0
        for key, value in style.items():
            current = holder.get(key)
            if current is None or priority_value >= current:
                merged[key] = value
                holder[key] = priority_value
    return merged


# --------------------------------------------------------------------------
# 区域级事实：字段、参数、单值
# --------------------------------------------------------------------------

def _component(region: dict[str, Any]) -> dict[str, Any]:
    component = region.get("component") if isinstance(region, dict) else None
    return component if isinstance(component, dict) else {}


def region_component_type(region: dict[str, Any]) -> str:
    return str(_component(region).get("type") or "").strip().upper()


def region_declared_fields(region: dict[str, Any]) -> set[str]:
    """区域**已登记**的字段名（列 / 编码 / 指标项 / 文本绑定）。"""
    component = _component(region)
    fields: set[str] = set()
    for column in component.get("columns") or []:
        if isinstance(column, dict):
            ref = str(column.get("fieldRef") or "").strip()
            if ref:
                fields.add(ref)
    for encoding in component.get("encodings") or []:
        if isinstance(encoding, dict):
            ref = str(encoding.get("fieldRef") or "").strip()
            if ref:
                fields.add(ref)
    metric = component.get("metric")
    if isinstance(metric, dict):
        ref = str(metric.get("fieldRef") or "").strip()
        if ref:
            fields.add(ref)
    for item in component.get("metrics") or []:
        if isinstance(item, dict):
            ref = str(item.get("fieldRef") or "").strip()
            if ref:
                fields.add(ref)
    content = component.get("content")
    if isinstance(content, dict):
        for binding in (content.get("bindings") or {}).values():
            if isinstance(binding, dict):
                ref = str(binding.get("fieldRef") or "").strip()
                if ref:
                    fields.add(ref)
    return fields


def region_single_value_fields(region: dict[str, Any]) -> set[str]:
    """区域**单值**字段名（区域级条件可以比的字段）。

    只有「这个区域出的是**一个**值」时才有单值：指标卡 / 指标组的一项，
    或文字区里**已绑定**的那个单值字段。
    表格 / 图表是**多行** → 没有单值。
    """
    component = _component(region)
    component_type = str(component.get("type") or "").strip().upper()
    fields: set[str] = set()
    if component_type == "METRIC_CARD":
        metric = component.get("metric")
        if isinstance(metric, dict):
            ref = str(metric.get("fieldRef") or "").strip()
            if ref:
                fields.add(ref)
    elif component_type == "METRIC_GROUP":
        for item in component.get("metrics") or []:
            if isinstance(item, dict):
                ref = str(item.get("fieldRef") or "").strip()
                if ref:
                    fields.add(ref)
    elif component_type == "TEXT":
        content = component.get("content")
        if isinstance(content, dict):
            for binding in (content.get("bindings") or {}).values():
                if isinstance(binding, dict):
                    ref = str(binding.get("fieldRef") or "").strip()
                    if ref:
                        fields.add(ref)
    return fields


def region_is_multi_row(region: dict[str, Any]) -> bool:
    """这个区域是不是**多行**结果（表格 / 图表）。"""
    return region_component_type(region) in ("TABLE", "CHART")


def definition_parameters(definition: Any) -> dict[str, Any]:
    """报表已登记的参数（``definition.parameters``）。"""
    if isinstance(definition, dict):
        params = definition.get("parameters")
    else:
        params = getattr(definition, "parameters", None)
    return params if isinstance(params, dict) else {}


def parameter_default_value(definition: Any, name: str) -> Any:
    """参数的当前值 = 已登记参数的 ``defaultValue``。

    **没有登记就是没有值** —— 不编一个默认值。
    """
    spec = definition_parameters(definition).get(name)
    if not isinstance(spec, dict):
        return None
    return spec.get("defaultValue")


# --------------------------------------------------------------------------
# 校验：把外部提交变成协议形状
# --------------------------------------------------------------------------

def normalize_conditional_style(
    raw: Any,
    *,
    existing_rules: list[dict[str, Any]] | None = None,
    field_path: str = "rule",
) -> dict[str, Any]:
    """校验一条条件样式规则（协议 ``ConditionalStyle``）。

    ``existing_rules`` 用来区分「改已有规则」（给了 id 且 id 已存在）
    与「新增规则」。
    """
    if not isinstance(raw, dict):
        raise ConditionalStyleError(
            "条件样式规则必须是一个对象。",
            reason="invalid_rule",
            field_path=field_path,
        )
    rule_id = str(raw.get("id") or "").strip()
    if rule_id and not _RULE_ID_RE.match(rule_id):
        raise ConditionalStyleError(
            f"规则 id {rule_id!r} 不合法（只允许字母、数字、下划线与短横线，1~64 位）。",
            reason="invalid_rule_id",
            field_path=f"{field_path}.id",
        )
    target = str(
        raw.get("target") or raw.get("scope") or raw.get("applyTo") or ""
    ).strip().upper()
    if target not in CONDITIONAL_TARGETS:
        if not target:
            # **没写**和**写错**要分开说：没写的话，模型多半是把**操作目标**
            # （哪个区块）写到了这一层 —— 直接告诉它这一层要写什么。
            raise ConditionalStyleError(
                "样式作用范围没写：请写 rule.target = "
                f"{'、'.join(CONDITIONAL_TARGETS)}；"
                "CELL / POINT / SERIES 还要写 rule.fieldRef（作用于哪个字段 / "
                "哪个系列）。**操作目标**（改哪张卡片）写在 operations 那一项的 "
                "target.regionId，不要写在这里。",
                reason="missing_target",
                field_path=f"{field_path}.target",
            )
        raise ConditionalStyleError(
            f"样式作用范围 {raw.get('target')!r} 不合法：{'、'.join(CONDITIONAL_TARGETS)}。",
            reason="invalid_target",
            field_path=f"{field_path}.target",
        )
    field_ref = str(raw.get("fieldRef") or raw.get("field") or "").strip()
    if target in ("CELL", "POINT", "SERIES") and not field_ref:
        raise ConditionalStyleError(
            f"作用范围 {target} 必须写 fieldRef（说明作用于哪个字段 / 哪个系列）。",
            reason="missing_field_ref",
            field_path=f"{field_path}.fieldRef",
        )
    if target in ("REGION", "ROW") and field_ref:
        raise ConditionalStyleError(
            f"作用范围 {target} 作用于整个区域 / 整行，所以**不写** fieldRef"
            "（要比较的字段写在 condition.left 里："
            "{'type': 'FIELD', 'fieldRef': 'onlineRate'}）。"
            f"收到的是 fieldRef={field_ref!r}。",
            reason="unexpected_field_ref",
            field_path=f"{field_path}.fieldRef",
        )
    condition = normalize_condition(raw.get("condition"), field_path=f"{field_path}.condition")
    style = normalize_style(raw.get("style"), field_path=f"{field_path}.style")
    if not style:
        raise ConditionalStyleError(
            "条件样式必须声明至少一个样式属性（文字色 / 背景色 / 字号 …）。",
            reason="empty_style",
            field_path=f"{field_path}.style",
        )
    priority = raw.get("priority")
    if priority is not None:
        priority = _coerce_int(priority)
        if priority is None:
            raise ConditionalStyleError(
                f"priority 取值 {raw.get('priority')!r} 不合法：必须是整数。",
                reason="invalid_priority",
                field_path=f"{field_path}.priority",
            )
        if not (0 <= priority <= 1000):
            raise ConditionalStyleError(
                "priority 取值范围：0 到 1000。",
                reason="invalid_priority",
                field_path=f"{field_path}.priority",
            )
    name = str(raw.get("name") or raw.get("ruleName") or raw.get("title") or "").strip()
    return {
        "id": rule_id,
        "name": name,
        "target": target,
        "fieldRef": field_ref,
        "condition": condition,
        "priority": int(priority) if priority is not None else 0,
        "style": style,
    }

def normalize_visibility(raw: Any, *, field_path: str = "visibility") -> dict[str, Any]:
    """校验可见性规格（协议 ``VisibilitySpec``）。"""
    if not isinstance(raw, dict):
        raise ConditionalStyleError(
            "条件显示规格必须是一个对象。",
            reason="invalid_visibility",
            field_path=field_path,
        )
    mode = str(raw.get("mode") or "ALWAYS").strip().upper()
    if mode not in VISIBILITY_MODES:
        raise ConditionalStyleError(
            f"显示方式 {raw.get('mode')!r} 不合法：{'、'.join(VISIBILITY_MODES)}。",
            reason="invalid_visibility",
            field_path=f"{field_path}.mode",
        )
    if mode == "ALWAYS":
        return {"mode": "ALWAYS"}
    stage = str(raw.get("stage") or "AFTER_DATA").strip().upper()
    if stage not in VISIBILITY_STAGES:
        raise ConditionalStyleError(
            f"求值阶段 {raw.get('stage')!r} 不合法：{'、'.join(VISIBILITY_STAGES)}。",
            reason="invalid_visibility",
            field_path=f"{field_path}.stage",
        )
    condition = normalize_condition(
        raw.get("condition"), field_path=f"{field_path}.condition"
    )
    return {"mode": "CONDITIONAL", "stage": stage, "condition": condition}


def normalize_render_policy(raw: Any, *, field_path: str = "renderPolicy") -> dict[str, Any]:
    """校验展示策略（协议 ``RegionRenderPolicy``）。"""
    if not isinstance(raw, dict):
        raise ConditionalStyleError(
            "展示策略必须是一个对象。",
            reason="invalid_render_policy",
            field_path=field_path,
        )
    out: dict[str, Any] = {}
    # **空串 = 没给这一项**（不是「非法取值」）。
    # 现场实证（第三批验收）：能力只改一项时，别的项传空串进来，
    # 旧逻辑把空串当成取值校验 → 「无数据行为 '' 不合法」→ 整轮试做失败。
    on_empty = raw.get("onEmpty")
    if on_empty not in (None, ""):
        text = str(on_empty).strip().upper()
        if text not in ON_EMPTY_BEHAVIORS:
            raise ConditionalStyleError(
                f"无数据行为 {on_empty!r} 不合法：{'、'.join(ON_EMPTY_BEHAVIORS)}。",
                reason="invalid_render_policy",
                field_path=f"{field_path}.onEmpty",
            )
        out["onEmpty"] = text
    on_failure = raw.get("onFailure")
    if on_failure not in (None, ""):
        text = str(on_failure).strip().upper()
        if text not in ON_FAILURE_BEHAVIORS:
            raise ConditionalStyleError(
                f"失败行为 {on_failure!r} 不合法：{'、'.join(ON_FAILURE_BEHAVIORS)}。",
                reason="invalid_render_policy",
                field_path=f"{field_path}.onFailure",
            )
        out["onFailure"] = text
    empty_text = raw.get("emptyText")
    if empty_text not in (None, ""):
        text = str(empty_text).strip()
        if len(text) > 200:
            raise ConditionalStyleError(
                "无数据说明不能超过 200 个字。",
                reason="invalid_render_policy",
                field_path=f"{field_path}.emptyText",
            )
        out["emptyText"] = text
    for key in ("showWindowLabel", "showQualityBadge"):
        if raw.get(key) is not None:
            value = raw.get(key)
            if not isinstance(value, bool):
                raise ConditionalStyleError(
                    f"{key} 必须是布尔值。",
                    reason="invalid_render_policy",
                    field_path=f"{field_path}.{key}",
                )
            out[key] = value
    return out


# --------------------------------------------------------------------------
# 求值：把定义 + 载荷算成「最终呈现」
# --------------------------------------------------------------------------

def _payload_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """区域载荷的**可见行**（展示处理之后真正显示的那批）。"""
    visible = payload.get("visibleRows")
    if isinstance(visible, list):
        return [row for row in visible if isinstance(row, dict)]
    rows = payload.get("rows")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    return []


def _region_values(region: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """区域的**单值**（指标卡的指标值 / 指标组的各项值 / 文字区绑定的单值）。

    **多行区域（表格 / 图表）没有单值** —— 这里返回空字典，
    区域级条件因此不会去聚合多行。
    """
    component = _component(region)
    component_type = str(component.get("type") or "").strip().upper()
    values: dict[str, Any] = {}
    items = [item for item in (payload.get("metrics") or []) if isinstance(item, dict)]
    if component_type == "METRIC_CARD":
        metric = component.get("metric")
        ref = str(metric.get("fieldRef") or "").strip() if isinstance(metric, dict) else ""
        if items:
            first = items[0]
            if ref:
                values[ref] = first.get("value")
            key = str(first.get("metricKey") or "")
            if key:
                values[key] = first.get("value")
        elif payload.get("value") is not None:
            if ref:
                values[ref] = payload.get("value")
    elif component_type == "METRIC_GROUP":
        for item in items:
            ref = str(item.get("fieldRef") or "").strip()
            if ref:
                values[ref] = item.get("value")
            key = str(item.get("metricKey") or "")
            if key:
                values[key] = item.get("value")
    elif component_type == "TEXT":
        # 文字区**已绑定的单值**（载荷的 bindings 列表里带 fieldRef 与 value）。
        for binding in payload.get("bindings") or []:
            if not isinstance(binding, dict):
                continue
            ref = str(binding.get("fieldRef") or "").strip()
            if ref:
                values[ref] = binding.get("value")
            name = str(binding.get("name") or "").strip()
            if name:
                values[name] = binding.get("value")
    return values


def _series_entries(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """图表载荷里的系列（协议：系列的展示身份是它的指标键 / 名称）。"""
    series = payload.get("series")
    if isinstance(series, list):
        return [item for item in series if isinstance(item, dict)]
    metrics = payload.get("metrics")
    if isinstance(metrics, list) and metrics:
        first = metrics[0]
        if isinstance(first, dict):
            return [
                {
                    "metricKey": str(first.get("metricKey") or ""),
                    "label": str(first.get("label") or ""),
                    "yValues": payload.get("yValues") or [],
                }
            ]
    return []


def _series_key(item: dict[str, Any], index: int) -> str:
    key = str(item.get("metricKey") or "").strip()
    if key:
        return key
    label = str(item.get("label") or "").strip()
    return label or f"series_{index}"


def effective_parameters(
    definition: Any, override: dict[str, Any] | None = None
) -> dict[str, Any]:
    """报表参数的**当前值** = 已登记参数的默认值 + 运行状态里的覆盖值。

    **没有登记就是没有值** —— 不编一个默认值。
    覆盖只改**当前值**（不改默认值、不建参数面板）。
    """
    values = {
        name: spec.get("defaultValue")
        for name, spec in definition_parameters(definition).items()
        if isinstance(spec, dict)
    }
    if isinstance(override, dict):
        for name, value in override.items():
            if str(name) in values:
                values[str(name)] = value
    return values


def resolve_presentation(
    region: dict[str, Any],
    payload: dict[str, Any],
    *,
    definition: Any = None,
    parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把区域的「条件样式 + 条件显示 + 展示策略」求值成**最终呈现事实**。

    返回值结构（挂在载荷的 ``presentation`` 键下）::

        {
          "region": {"style": {...}},                 # REGION 目标命中的合并样式
          "rows":  [{"row": {...}, "cells": {...}}],  # 与可见行平行
          "series": {"<系列键>": {"style": {...}}},
          "points": {"<系列键>": [{...}, ...]},       # 与该系列的点平行
          "rules":  [{"id","name","target","priority","matched"}],
          "visibility": {"visible": bool, "stage": str, "reason": str},
          "status": "OK" | "EMPTY" | "FAILED",
          "policy": {...}
        }

    **不改数值**：这里只读载荷、只写呈现事实。
    """
    result: dict[str, Any] = {
        "region": {},
        "rows": [],
        "series": {},
        "points": {},
        "rules": [],
    }
    rules = [
        rule
        for rule in (region.get("conditionalStyles") or [])
        if isinstance(rule, dict)
    ]
    if not rules:
        return result

    component_type = region_component_type(region)
    parameters = effective_parameters(definition, parameters)
    region_values = _region_values(region, payload)
    ordered = sort_rules(rules)

    # 每项都带**优先级**（``(样式, 优先级)``）：合并时才知道谁赢。
    region_styles: list[tuple[dict[str, Any], int]] = []
    rows = _payload_rows(payload)
    row_styles: list[list[tuple[dict[str, Any], int]]] = [[] for _ in rows]
    cell_styles: list[dict[str, list[tuple[dict[str, Any], int]]]] = [{} for _ in rows]
    series_styles: dict[str, list[tuple[dict[str, Any], int]]] = {}
    point_styles: dict[str, list[list[tuple[dict[str, Any], int]]]] = {}

    for rule in ordered:
        target = str(rule.get("target") or "").upper()
        condition = rule.get("condition")
        style = (
            resolve_style_refs(rule.get("style"))
            if isinstance(rule.get("style"), dict)
            else {}
        )
        rule_priority = int(rule.get("priority") or 0)
        field_ref = str(rule.get("fieldRef") or "").strip()
        matched = 0
        if target == "REGION":
            scope = EvalScope(row=region_values, region_values=region_values, parameters=parameters)
            if evaluate_condition(condition, scope):
                matched = 1
                region_styles.append((style, rule_priority))
        elif target == "ROW":
            for index, row in enumerate(rows):
                scope = EvalScope(row=row, region_values=region_values, parameters=parameters)
                if evaluate_condition(condition, scope):
                    matched += 1
                    row_styles[index].append((style, rule_priority))
        elif target == "CELL":
            for index, row in enumerate(rows):
                scope = EvalScope(row=row, region_values=region_values, parameters=parameters)
                if evaluate_condition(condition, scope):
                    matched += 1
                    cell_styles[index].setdefault(field_ref, []).append((style, rule_priority))
        elif target == "POINT":
            entries = _series_entries(payload)
            labels = payload.get("xLabels") or []
            for series_index, item in enumerate(entries):
                key = _series_key(item, series_index)
                y_values = item.get("yValues") if isinstance(item.get("yValues"), list) else []
                bucket = point_styles.setdefault(key, [[] for _ in y_values])
                for point_index, value in enumerate(y_values):
                    scope = EvalScope(
                        row={field_ref: value},
                        region_values=region_values,
                        parameters=parameters,
                    )
                    if evaluate_condition(condition, scope):
                        matched += 1
                        if point_index < len(bucket):
                            bucket[point_index].append((style, rule_priority))
        elif target == "SERIES":
            entries = _series_entries(payload)
            for series_index, item in enumerate(entries):
                key = _series_key(item, series_index)
                label = str(item.get("label") or "")
                if field_ref and field_ref not in (key, label):
                    continue
                scope = EvalScope(row={}, region_values=region_values, parameters=parameters)
                if evaluate_condition(condition, scope):
                    matched += 1
                    series_styles.setdefault(key, []).append((style, rule_priority))
        result["rules"].append(
            {
                "id": str(rule.get("id") or ""),
                "name": str(rule.get("name") or ""),
                "target": target,
                "fieldRef": field_ref,
                "priority": rule_priority,
                "matched": matched,
            }
        )

    if region_styles:
        result["region"] = {"style": merge_styles(region_styles)}
    result["rows"] = [
        {
            "row": merge_styles(row_styles[index]) if row_styles[index] else {},
            "cells": {
                field: merge_styles(styles)
                for field, styles in cell_styles[index].items()
            },
        }
        for index in range(len(rows))
    ]
    result["series"] = {
        key: {"style": merge_styles(styles)}
        for key, styles in series_styles.items()
    }
    result["points"] = {
        key: [merge_styles(styles) if styles else {} for styles in bucket]
        for key, bucket in point_styles.items()
    }
    return result


# --------------------------------------------------------------------------
# 区域状态（空 / 失败）与报表状态
# --------------------------------------------------------------------------

def _chart_payload_has_data(payload: dict[str, Any]) -> bool:
    """图表载荷**有没有数据**（按各图型自己的载荷形状判断）。

    图型的载荷形状**不一样**：老六图型是 ``yValues`` / ``points``，
    新十图型各有各的字段（``points`` / ``buckets`` / ``boxes`` /
    ``cells`` / ``steps`` / ``barSeries`` / ``lineSeries`` / ``value``）。
    只认 ``series[].yValues`` 的话 —— 老图型（载荷里没有 ``series``）
    和新图型都会被误判成「空」：**有数据却报 EMPTY，是假的**。
    """
    for item in _series_entries(payload):
        for key in ("yValues", "values"):
            values = item.get(key)
            if isinstance(values, list) and values:
                return True
    for key in (
        "yValues",       # 老六图型（BAR / LINE / AREA / PIE / DONUT / STACKED_BAR）
        "points",        # 散点 / 气泡，以及老图型的点列
        "buckets",       # 直方
        "boxes",         # 箱线
        "cells",         # 热力
        "steps",         # 瀑布
        "barSeries",     # 组合（柱）
        "lineSeries",    # 组合（线）
    ):
        values = payload.get(key)
        if isinstance(values, list) and values:
            return True
    # 仪表：单值（0 也是有效值，不是空）。
    if payload.get("value") is not None:
        return True
    return False


def region_status(payload: dict[str, Any], component_type: str = "") -> str:
    """区域的**执行状态**。

    * 有失败标记 → ``FAILED``；
    * 没有可显示的记录 → ``EMPTY``；
    * 其余 → ``OK``。

    **0 不是空**：值为 0 的区域仍然是 ``OK``。
    """
    if not isinstance(payload, dict):
        return REGION_STATUS_EMPTY
    if payload.get("failed") is True or payload.get("status") == REGION_STATUS_FAILED:
        return REGION_STATUS_FAILED
    component_type = str(component_type or "").strip().upper()
    if component_type == "TABLE":
        rows = _payload_rows(payload)
        if not rows:
            return REGION_STATUS_EMPTY
        return REGION_STATUS_OK
    if component_type == "CHART":
        return (
            REGION_STATUS_OK
            if _chart_payload_has_data(payload)
            else REGION_STATUS_EMPTY
        )
    if component_type in ("METRIC_CARD", "METRIC_GROUP"):
        items = [item for item in (payload.get("metrics") or []) if isinstance(item, dict)]
        if items:
            return REGION_STATUS_OK
        if payload.get("value") is not None:
            return REGION_STATUS_OK
        if payload.get("placeholderOnly") is True:
            return REGION_STATUS_EMPTY
        return REGION_STATUS_OK
    if component_type == "DATA_QUALITY":
        return REGION_STATUS_OK
    # ---- 第四批的新组件 ------------------------------------------------
    #
    # * **分隔线 / 留白是布局元素**：没有数据，也**没有「无数据」这一说**
    #   —— 画成空数据卡是错的（第四批 X01）。
    # * 图片：有没有登记的资产决定状态；**加载失败由前端显示 alt**，
    #   不算区域失败（整份报表照常出）。
    # * 图例：图例项为空才是空。
    # * 重复区 / 时间线 / 矩阵 / 透视表：没有记录才算空。
    if component_type in ("DIVIDER", "SPACER"):
        return REGION_STATUS_OK
    if component_type == "IMAGE":
        return REGION_STATUS_OK
    if component_type == "LEGEND":
        items = payload.get("items")
        if isinstance(items, list) and items:
            return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    if component_type == "REPEATER":
        groups = payload.get("groups")
        if isinstance(groups, list) and groups:
            return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    if component_type == "TIMELINE":
        events = payload.get("events")
        if isinstance(events, list) and events:
            return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    if component_type == "MATRIX":
        rows = payload.get("rows")
        if isinstance(rows, list) and rows:
            return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    if component_type == "PIVOT_TABLE":
        rows = payload.get("rows")
        if isinstance(rows, list) and rows:
            return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    # 第七批的四个新组件：载荷装在**同名子对象**里（``map`` / ``gantt``
    # / ``diagram`` / ``plugin``），各按自己的记录集合判空。
    if component_type == "MAP":
        map_payload = payload.get("map")
        if isinstance(map_payload, dict):
            for key in ("points", "regions"):
                values = map_payload.get(key)
                if isinstance(values, list) and values:
                    return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    if component_type == "GANTT":
        gantt_payload = payload.get("gantt")
        if isinstance(gantt_payload, dict):
            tasks = gantt_payload.get("tasks")
            if isinstance(tasks, list) and tasks:
                return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    if component_type == "DIAGRAM":
        diagram_payload = payload.get("diagram")
        if isinstance(diagram_payload, dict):
            nodes = diagram_payload.get("nodes")
            if isinstance(nodes, list) and nodes:
                return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    if component_type == "PLUGIN":
        plugin_payload = payload.get("plugin")
        if isinstance(plugin_payload, dict):
            body = plugin_payload.get("body")
            if isinstance(body, dict):
                metrics = body.get("metrics")
                if isinstance(metrics, list) and metrics:
                    return REGION_STATUS_OK
            if plugin_payload.get("valid") is True:
                return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    if component_type == "PARAMETER_PANEL":
        parameters = payload.get("parameters")
        if isinstance(parameters, list) and parameters:
            return REGION_STATUS_OK
        return REGION_STATUS_EMPTY
    # 文字块等：有正文就是 OK，没有正文算空。
    if str(payload.get("rendered") or "").strip():
        return REGION_STATUS_OK
    return REGION_STATUS_EMPTY


def report_status(region_statuses: list[str]) -> str:
    """报表级状态：任一区域失败 → 部分完成或失败。

    * 全部成功 → ``COMPLETE``；
    * 有成功也有失败 → ``PARTIAL``（部分完成）；
    * 全部失败 → ``FAILED``。
    """
    if not region_statuses:
        return REPORT_STATUS_COMPLETE
    failures = sum(1 for status in region_statuses if status == REGION_STATUS_FAILED)
    if failures == 0:
        return REPORT_STATUS_COMPLETE
    if failures == len(region_statuses):
        return REPORT_STATUS_FAILED
    return REPORT_STATUS_PARTIAL


# --------------------------------------------------------------------------
# 可见性 / 展示策略 / 窗口 / 质量
# --------------------------------------------------------------------------

#: 可见性判定结果。
VISIBILITY_VISIBLE = True
VISIBILITY_HIDDEN = False


def effective_render_policy(region: dict[str, Any]) -> dict[str, Any]:
    """区域**生效**的展示策略（协议默认值 + 区域声明）。

    协议没有给默认值 —— 这里给**保守**默认：
    无数据 → 保留空表（不凭空多一句说明）；失败 → 该区域显示错误占位
    （不把一份报表整体判死）。
    """
    raw = region.get("renderPolicy")
    policy = dict(raw) if isinstance(raw, dict) else {}
    policy.setdefault("onEmpty", "SHOW_EMPTY")
    policy.setdefault("onFailure", "SHOW_ERROR_PLACEHOLDER")
    return policy


def resolve_visibility(
    region: dict[str, Any],
    payload: dict[str, Any],
    *,
    definition: Any = None,
    parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """条件显示的求值结果。

    返回 ``{"visible": bool, "mode", "stage", "reason"}``。

    * ``BEFORE_DATA`` —— 只用参数求值（取数前没有结果）；
    * ``AFTER_DATA`` —— 用区域的**单值**与参数求值。

    **求不出来（条件引用了本区域没有的单值）→ 未知** → 按**显示**处理，
    并在 ``reason`` 里说明 —— 不悄悄把区域藏起来。
    """
    spec = region.get("visibility")
    if not isinstance(spec, dict) or str(spec.get("mode") or "ALWAYS").upper() != "CONDITIONAL":
        return {
            "visible": VISIBILITY_VISIBLE,
            "mode": "ALWAYS",
            "stage": "",
            "reason": "",
        }
    stage = str(spec.get("stage") or "AFTER_DATA").upper()
    condition = spec.get("condition")
    parameters = effective_parameters(definition, parameters)
    region_values = _region_values(region, payload)
    if stage == "BEFORE_DATA":
        scope = EvalScope(parameters=parameters)
    else:
        scope = EvalScope(
            row=region_values, region_values=region_values, parameters=parameters
        )
    # 条件引用了本区域**没有**的单值 → 求不出来（未知）。
    needed = condition_field_refs(condition)
    if stage == "AFTER_DATA" and needed:
        resolvable = {ref for ref in needed if ref in region_values}
        if not resolvable:
            return {
                "visible": VISIBILITY_VISIBLE,
                "mode": "CONDITIONAL",
                "stage": stage,
                "reason": (
                    "条件引用的字段不在本区域的单值里（"
                    + "、".join(sorted(needed))
                    + "），无法求值，按显示处理。"
                ),
            }
    visible = evaluate_condition(condition, scope)
    return {
        "visible": VISIBILITY_VISIBLE if visible else VISIBILITY_HIDDEN,
        "mode": "CONDITIONAL",
        "stage": stage,
        "reason": "" if visible else "条件不满足，已隐藏（定义保留）。",
    }


def resolve_window(payload: dict[str, Any]) -> dict[str, Any]:
    """区域的**实际统计窗口**（来自已解析的模拟载荷）。

    取不到就是 ``known=False``（**未知**）—— 不拿报表默认窗口冒充，
    也不显示一个编出来的窗口。
    """
    window = payload.get("window")
    if not isinstance(window, dict):
        return {"known": False, "label": "", "start": "", "end": "", "timezone": ""}
    start = str(window.get("start") or "")
    end = str(window.get("end") or "")
    known = bool(start and end and window.get("known") is not False)
    return {
        "known": known,
        "label": str(window.get("label") or ""),
        "start": start if known else "",
        "end": end if known else "",
        "timezone": str(window.get("timezone") or "") if known else "",
    }


def resolve_quality(payload: dict[str, Any]) -> dict[str, Any]:
    """区域载荷里的**质量事实**（取值不到就是 ``None`` = 未知）。"""
    if not isinstance(payload, dict):
        return {}
    keys = (
        "coverage",
        "missing",
        "duplicates",
        "invalid",
        "freshnessSeconds",
        "sourceStatus",
        "sourceStatusCode",
    )
    return {key: payload.get(key) for key in keys}


# --------------------------------------------------------------------------
# 区域级总入口：把定义 + 载荷算成「最终呈现事实」
# --------------------------------------------------------------------------

def evaluate_region(
    region: dict[str, Any],
    payload: dict[str, Any],
    *,
    definition: Any = None,
    parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """区域级呈现事实（挂在载荷的 ``presentation`` / ``visibility`` 等键下）。

    **只读不改**：不改数值、分类、来源、全量合计与计算计划。
    """
    component_type = region_component_type(region)
    presentation = resolve_presentation(
        region, payload, definition=definition, parameters=parameters
    )
    visibility = resolve_visibility(
        region, payload, definition=definition, parameters=parameters
    )
    status = region_status(payload, component_type)
    policy = effective_render_policy(region)
    return {
        "presentation": presentation,
        "visibility": visibility,
        "status": status,
        "renderPolicy": policy,
        "window": resolve_window(payload),
        "quality": resolve_quality(payload),
    }


__all__ = [
    "CONDITION_GROUP_LOGIC",
    "CONDITION_OPERATORS",
    "CONDITIONAL_TARGETS",
    "DATA_QUALITY_FIELDS",
    "EvalScope",
    "EXPRESSION_TYPES",
    "ON_EMPTY_BEHAVIORS",
    "ON_FAILURE_BEHAVIORS",
    "REGION_STATUS_EMPTY",
    "REGION_STATUS_FAILED",
    "REGION_STATUS_OK",
    "REPORT_STATUS_COMPLETE",
    "REPORT_STATUS_FAILED",
    "REPORT_STATUS_PARTIAL",
    "STYLE_FONT_WEIGHTS",
    "STYLE_SPEC_KEYS",
    "VISIBILITY_MODES",
    "VISIBILITY_STAGES",
    "ConditionalStyleError",
    "condition_expression_types",
    "condition_field_refs",
    "condition_parameter_refs",
    "definition_parameters",
    "evaluate_condition",
    "evaluate_region",
    "effective_render_policy",
    "merge_styles",
    "normalize_color",
    "normalize_condition",
    "normalize_conditional_style",
    "normalize_expression",
    "normalize_render_policy",
    "normalize_style",
    "normalize_visibility",
    "parameter_default_value",
    "region_component_type",
    "region_declared_fields",
    "region_is_multi_row",
    "region_single_value_fields",
    "region_status",
    "report_status",
    "resolve_presentation",
    "resolve_quality",
    "resolve_visibility",
    "resolve_window",
    "sort_rules",
]
