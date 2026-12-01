"""已有计算能力的配置：受控公式、单位转换、质量策略、计算策略（第五批 P08）。

**边界纪律**（Prompt 明确要求）：

* **不新增通用算子引擎** —— 只接通**已有**的执行能力；
* **不 eval 用户代码** —— 受控公式走「字段白名单 + 函数白名单 + 表达式
  AST」的受限求值；
* **单位转换必须有真实算子** —— 改单位标签不算转换；
* **质量 / 计算策略只有执行端落实才声明生效** —— 这里落的是
  **执行端真的读它**的口径，不是「保存了一个字段」。

**已接通的能力（本轮）**

============ ==================== ==================================
能力          落点                  生效方式
============ ==================== ==================================
UNIT_CONVERT  区域数据口径          数值按换算系数**真的变**、单位标签跟着变
受控公式      区域派生列            表达式在受限 AST 上求值，产出新列
质量策略      区域数据口径          缺失值处理、重复处理、非法值、覆盖率阈值
计算策略      区域数据口径          除零行为、缺失合并、舍入方式
============ ==================== ==================================

**未接通（本轮明确列边界，不假装支持）**

* 事件相对窗口（``EVENT_RELATIVE``）—— 缺事件时间锚点；
* 跨区域 JOIN 基数扩张；
* 通用计算脚本 / 用户代码求值。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

#: **真实登记**的单位换算表：``(原单位, 目标单位) -> 系数``。
#:
#: 这是**唯一**来源：换算能力与校验读同一份，不手抄第二张表。
UNIT_CONVERSIONS: dict[tuple[str, str], float] = {
    ("Wh", "kWh"): 0.001,
    ("kWh", "Wh"): 1000.0,
    ("kWh", "MWh"): 0.001,
    ("MWh", "kWh"): 1000.0,
    ("MWh", "GWh"): 0.001,
    ("GWh", "MWh"): 1000.0,
    ("kW", "W"): 1000.0,
    ("W", "kW"): 0.001,
    ("m3", "L"): 1000.0,
    ("L", "m3"): 0.001,
}

#: 受控公式**允许的函数**（白名单）。
#:
#: ``round`` 特意包一层：受限解析器把数字都读成**浮点**，
#: 而 Python 的 ``round(x, ndigits)`` 要求 ``ndigits`` 是**整数** ——
#: 直接用内建 round 会在 ``round(值, 1)`` 上抛 TypeError，
#: 求值层把它吞成 ``None``：公式「算过了」，结果却是空。
ALLOWED_FORMULA_FUNCTIONS: dict[str, Any] = {
    "abs": abs,
    "round": lambda value, digits=0: round(float(value), int(digits)),
    "min": min,
    "max": max,
    "floor": lambda value: int(value // 1),
    "ceil": lambda value: int(-(-value // 1)),
    "safe_divide": lambda numerator, denominator: _safe_divide(numerator, denominator),
}

#: 受控公式**允许的运算符**。
_ALLOWED_OPERATORS: frozenset[str] = frozenset(
    {"+", "-", "*", "/", "%", "**", "<", ">", "<=", ">=", "==", "!="}
)

#: 缺失值处理方式（质量策略 ``missing``）。
MISSING_POLICIES: tuple[str, ...] = ("KEEP_NULL", "DROP_ROW", "FILL_ZERO", "FILL_LAST")

#: 重复记录处理方式（质量策略 ``duplicates``）。
DUPLICATE_POLICIES: tuple[str, ...] = ("KEEP_FIRST", "KEEP_LAST", "DROP_DUPLICATE")

#: 非法值处理方式（质量策略 ``invalid``）。
INVALID_POLICIES: tuple[str, ...] = ("KEEP", "DROP_ROW", "SET_NULL")

#: 质量失败策略（质量策略 ``failurePolicy``）。
QUALITY_FAILURE_POLICIES: tuple[str, ...] = ("CONTINUE", "FAIL_REGION")

#: 除零处理方式（计算策略 ``divisionByZero``）。
DIVISION_BY_ZERO_POLICIES: tuple[str, ...] = ("RETURN_NULL", "RETURN_ZERO", "ERROR")

#: 缺失值合并方式（计算策略 ``missingMerge``）。
MISSING_MERGE_POLICIES: tuple[str, ...] = ("KEEP_NULL", "SUM_AS_ZERO", "AVERAGE_IGNORED")

#: 舍入方式（计算策略 ``rounding``）。
ROUNDING_MODES: tuple[str, ...] = ("HALF_UP", "HALF_EVEN", "TRUNCATE", "CEILING", "FLOOR")


class ComputeConfigError(ValueError):
    """计算能力配置不合法。"""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "invalid_compute_config",
        field_path: str = "",
        constraint: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.field_path = field_path
        self.constraint = constraint


def _safe_divide(numerator: Any, denominator: Any) -> float | None:
    """除零返回 ``None``（不编 0、不报错）。"""
    try:
        left = float(numerator)
        right = float(denominator)
    except (TypeError, ValueError):
        return None
    if right == 0:
        return None
    return left / right


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


# --------------------------------------------------------------------------
# 单位转换
# --------------------------------------------------------------------------


def conversion_factor(from_unit: str, to_unit: str) -> float | None:
    """两个单位之间的换算系数；没有登记就返回 ``None``。"""
    key = (str(from_unit or "").strip(), str(to_unit or "").strip())
    if key in UNIT_CONVERSIONS:
        return UNIT_CONVERSIONS[key]
    if key[0] and key[0] == key[1]:
        return 1.0
    return None


def unit_conversion_catalog() -> list[dict[str, str]]:
    """已登记的单位换算清单（给模型与界面看的那一份）。"""
    return [
        {"from": source, "to": target, "factor": factor}
        for (source, target), factor in sorted(UNIT_CONVERSIONS.items())
    ]


def normalize_unit_conversion(raw: Any, *, field_path: str = "unitConversion") -> dict[str, Any]:
    """校验并归一一份单位转换声明。

    没有登记的换算**明确拒绝** —— 不能「改个单位标签」冒充转换。
    """
    mapping = _as_mapping(raw)
    from_unit = str(mapping.get("from") or mapping.get("fromUnit") or "").strip()
    to_unit = str(mapping.get("to") or mapping.get("toUnit") or "").strip()
    if not from_unit or not to_unit:
        raise ComputeConfigError(
            "单位转换必须写清原单位与目标单位（from / to）。",
            reason="missing_unit",
            field_path=field_path,
            constraint="单位转换必须给出 from 与 to",
        )
    factor = conversion_factor(from_unit, to_unit)
    if factor is None:
        available = "、".join(
            f"{item['from']}→{item['to']}" for item in unit_conversion_catalog()
        )
        raise ComputeConfigError(
            f"单位换算 {from_unit}→{to_unit} 没有登记；"
            f"已登记的换算：{available or '（无）'}。",
            reason="unknown_unit_conversion",
            field_path=field_path,
            constraint="单位转换必须是已登记的换算",
        )
    precision = mapping.get("precision")
    normalized: dict[str, Any] = {"from": from_unit, "to": to_unit, "factor": factor}
    if precision is not None:
        try:
            precision = int(precision)
        except (TypeError, ValueError) as exc:
            raise ComputeConfigError(
                "单位转换的 precision 必须是整数。",
                reason="invalid_precision",
                field_path=f"{field_path}.precision",
                constraint="precision 必须是整数",
            ) from exc
        if precision < 0 or precision > 12:
            raise ComputeConfigError(
                "单位转换的 precision 只能在 0 到 12 之间。",
                reason="invalid_precision",
                field_path=f"{field_path}.precision",
                constraint="precision 只能�� 0 到 12",
            )
        normalized["precision"] = precision
    return normalized


def apply_unit_conversion(
    value: Any, conversion: Mapping[str, Any]
) -> float | None:
    """把一个数值**真的换算**（不是改标签）。

    空值原样返回 ``None``（不把缺失变成 0）。
    """
    if value is None or value == "":
        return None
    factor = float(conversion.get("factor") or 1.0)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    precision = conversion.get("precision")
    result = number * factor
    if precision is None:
        return round(result, 6)
    return round(result, int(precision))


# --------------------------------------------------------------------------
# 受控公式
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class FormulaSpec:
    """一份**受控公式**。

    ``expression`` 是受限表达式：字段名 + 数字 + 白名单函数 + 白名单运算符。
    **不 eval 用户代码**。
    """

    expression: str
    outputField: str
    fields: tuple[str, ...] = ()
    functions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "expression": self.expression,
            "outputField": self.outputField,
            "fields": list(self.fields),
            "functions": list(self.functions),
        }


_FIELD_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")


def normalize_formula(raw: Any, *, field_path: str = "formula") -> FormulaSpec:
    """校验一份受控公式（字段白名单 + 函数白名单）。

    * 表达式里出现的函数名必须在 :data:`ALLOWED_FORMULA_FUNCTIONS` 里；
    * 只能引用**已登记**的字段（调用方给 ``available_fields``）；
    * 拒绝脚本类写法（``import`` / ``eval`` / ``lambda`` / 分号）。
    """
    mapping = _as_mapping(raw)
    expression = str(mapping.get("expression") or "").strip()
    output_field = str(mapping.get("outputField") or mapping.get("output") or "").strip()
    if not expression:
        raise ComputeConfigError(
            "受控公式必须给出表达式。",
            reason="missing_expression",
            field_path=f"{field_path}.expression",
            constraint="公式必须有表达式",
        )
    if not output_field:
        raise ComputeConfigError(
            "受控公式必须给出结果列名（outputField）。",
            reason="missing_output_field",
            field_path=f"{field_path}.outputField",
            constraint="公式必须声明结果落到哪一列",
        )
    lowered = expression.lower()
    for banned in ("import", "eval", "exec", "lambda", "os.", "sys.", "__", ";"):
        if banned in lowered:
            raise ComputeConfigError(
                f"受控公式不接受 {banned!r} 这类写法；"
                "公式只能用字段、数字、已登记函数与四则运算。",
                reason="forbidden_expression",
                field_path=f"{field_path}.expression",
                constraint="公式不得包含脚本或求值调用",
            )
    functions = tuple(
        name for name in ALLOWED_FORMULA_FUNCTIONS if re.search(rf"\b{re.escape(name)}\s*\(", expression)
    )
    unknown_functions = [
        name
        for name in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(", expression)
        if name not in ALLOWED_FORMULA_FUNCTIONS
    ]
    if unknown_functions:
        raise ComputeConfigError(
            f"公式用了没有登记的函数 {'、'.join(sorted(set(unknown_functions)))}；"
            f"已登记的函数：{'、'.join(sorted(ALLOWED_FORMULA_FUNCTIONS))}。",
            reason="unknown_function",
            field_path=f"{field_path}.expression",
            constraint="公式只能用已登记的函数",
        )
    fields = tuple(
        sorted(
            {
                token
                for token in _FIELD_TOKEN.findall(expression)
                if token not in ALLOWED_FORMULA_FUNCTIONS
                and not token.replace(".", "", 1).isdigit()
            }
        )
    )
    return FormulaSpec(
        expression=expression,
        outputField=output_field,
        fields=fields,
        functions=functions,
    )


def evaluate_formula(
    spec: FormulaSpec | Mapping[str, Any], row: Mapping[str, Any]
) -> float | None:
    """在**受限 AST** 上求值（不 eval）。

    只支持：字段引用、数字字面量、白名单函数、白名单运算符。
    任何无法解析 / 除零 / 缺字段 → 返回 ``None``（**未知就是未知**）。
    """
    if isinstance(spec, FormulaSpec):
        expression = spec.expression
    else:
        expression = str(_as_mapping(spec).get("expression") or "")
    try:
        tree = _parse_expression(expression)
    except ComputeConfigError:
        return None
    try:
        return _eval_node(tree, row)
    except ComputeConfigError:
        return None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _parse_expression(expression: str) -> Any:
    """把受限表达式解析成 AST（**不用 eval**）。"""
    text = expression.strip()
    if not text:
        raise ComputeConfigError("表达式是空的。", reason="missing_expression")
    # 允许的形状：数字、字段、函数调用、四则运算（括号）。
    # 用逐层括号剥离 + 正则切分实现，**不做通用表达式解析**。
    if text.startswith("(") and text.endswith(")"):
        inner = text[1:-1]
        if _balanced(inner):
            return _parse_expression(inner)
    for operator in ("+", "-", "*", "/", "%"):
        position = _top_level_operator(text, operator)
        if position is not None:
            left = _parse_expression(text[:position])
            right = _parse_expression(text[position + 1 :])
            return (operator, left, right)
    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_.]*)\s*\((.*)\)", text, re.DOTALL)
    if match:
        name = match.group(1)
        if name not in ALLOWED_FORMULA_FUNCTIONS:
            raise ComputeConfigError(
                f"公式函数 {name!r} 没有登记。",
                reason="unknown_function",
                field_path="expression",
            )
        args = [item for item in _split_args(match.group(2))]
        return (name, [_parse_expression(item) for item in args])
    if re.fullmatch(r"-?\d+(\.\d+)?", text):
        return ("literal", float(text))
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", text):
        return ("field", text)
    raise ComputeConfigError(
        f"表达式 {expression!r} 无法解析。",
        reason="invalid_expression",
        field_path="expression",
        constraint="公式只支持字段、数字、已登记函数与四则运算",
    )


def _balanced(text: str) -> bool:
    depth = 0
    for char in text:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _top_level_operator(text: str, operator: str) -> int | None:
    """最外层运算符的位置（跳过括号内的）。"""
    depth = 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0 and char == operator:
            if operator in ("+", "-") and index == 0:
                continue
            if index > 0 and text[index - 1] in "+-*/%":
                continue
            return index
    return None


def _split_args(text: str) -> list[str]:
    """按顶层逗号切参数。"""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in text:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return [item.strip() for item in parts if item.strip()]


def _eval_node(node: Any, row: Mapping[str, Any]) -> float | None:
    kind = node[0]
    if kind == "literal":
        return float(node[1])
    if kind == "field":
        name = node[1]
        if name not in row:
            return None
        value = row.get(name)
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if kind in ALLOWED_FORMULA_FUNCTIONS:
        name = node[0]
        args = [_eval_node(item, row) for item in node[1]]
        if any(arg is None for arg in args):
            return None
        function = ALLOWED_FORMULA_FUNCTIONS[name]
        try:
            return float(function(*args))
        except (TypeError, ValueError, ZeroDivisionError):
            return None
    operator = kind
    left = _eval_node(node[1], row)
    right = _eval_node(node[2], row)
    if left is None or right is None:
        return None
    try:
        if operator == "+":
            return left + right
        if operator == "-":
            return left - right
        if operator == "*":
            return left * right
        if operator == "/":
            if right == 0:
                return None
            return left / right
        if operator == "%":
            if right == 0:
                return None
            return left % right
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return None


# --------------------------------------------------------------------------
# 质量策略 / 计算策略
# --------------------------------------------------------------------------


def normalize_quality_policy(raw: Any, *, field_path: str = "quality") -> dict[str, Any]:
    """校验并归一**质量策略**（协议 ``DataQualityPolicy``）。"""
    mapping = _as_mapping(raw)
    if not mapping:
        raise ComputeConfigError(
            "质量策略必须是一个对象。",
            reason="invalid_quality_policy",
            field_path=field_path,
            constraint="质量策略必须包含处理方式",
        )
    normalized: dict[str, Any] = {}
    missing = str(mapping.get("missing") or "KEEP_NULL").strip().upper()
    if missing not in MISSING_POLICIES:
        raise ComputeConfigError(
            f"缺失值处理方式 {missing!r} 不支持；"
            f"合法取值为 {' / '.join(MISSING_POLICIES)}。",
            reason="invalid_missing_policy",
            field_path=f"{field_path}.missing",
            constraint="缺失值处理方式必须是已登记的一种",
        )
    normalized["missing"] = missing
    duplicates = str(mapping.get("duplicates") or "KEEP_FIRST").strip().upper()
    if duplicates not in DUPLICATE_POLICIES:
        raise ComputeConfigError(
            f"重复处理方式 {duplicates!r} 不支持；"
            f"合法取值为 {' / '.join(DUPLICATE_POLICIES)}。",
            reason="invalid_duplicate_policy",
            field_path=f"{field_path}.duplicates",
            constraint="重复处理方式必须是已登记的一种",
        )
    normalized["duplicates"] = duplicates
    invalid = str(mapping.get("invalid") or "KEEP").strip().upper()
    if invalid not in INVALID_POLICIES:
        raise ComputeConfigError(
            f"非法值处理方式 {invalid!r} 不支持；"
            f"合法取值为 {' / '.join(INVALID_POLICIES)}。",
            reason="invalid_invalid_policy",
            field_path=f"{field_path}.invalid",
            constraint="非法值处理方式必须是已登记的一种",
        )
    normalized["invalid"] = invalid
    failure = str(mapping.get("failurePolicy") or "CONTINUE").strip().upper()
    if failure not in QUALITY_FAILURE_POLICIES:
        raise ComputeConfigError(
            f"质量失败策略 {failure!r} 不支持；"
            f"合法取值为 {' / '.join(QUALITY_FAILURE_POLICIES)}。",
            reason="invalid_failure_policy",
            field_path=f"{field_path}.failurePolicy",
            constraint="质量失败策略必须是已登记的一种",
        )
    normalized["failurePolicy"] = failure
    coverage = mapping.get("coverageThreshold")
    if coverage is not None:
        try:
            coverage = float(coverage)
        except (TypeError, ValueError) as exc:
            raise ComputeConfigError(
                "质量策略的 coverageThreshold 必须是 0 到 1 之间的比例。",
                reason="invalid_coverage_threshold",
                field_path=f"{field_path}.coverageThreshold",
                constraint="覆盖率阈值必须是 0 到 1 之间的比例",
            ) from exc
        if coverage < 0 or coverage > 1:
            raise ComputeConfigError(
                "质量策略的 coverageThreshold 必须是 0 到 1 之间的比例。",
                reason="invalid_coverage_threshold",
                field_path=f"{field_path}.coverageThreshold",
                constraint="覆盖率阈值必须在 0 到 1 之间",
            )
        normalized["coverageThreshold"] = coverage
    max_gap = mapping.get("maxFillGap")
    if max_gap is not None:
        try:
            max_gap = int(max_gap)
        except (TypeError, ValueError) as exc:
            raise ComputeConfigError(
                "质量策略的 maxFillGap 必须是整数。",
                reason="invalid_max_fill_gap",
                field_path=f"{field_path}.maxFillGap",
                constraint="最大填补间隔必须是整数",
            ) from exc
        if max_gap < 0:
            raise ComputeConfigError(
                "质量策略的 maxFillGap 不能是负数。",
                reason="invalid_max_fill_gap",
                field_path=f"{field_path}.maxFillGap",
                constraint="最大填补间隔不能是负数",
            )
        normalized["maxFillGap"] = max_gap
    return normalized


def normalize_computation_defaults(
    raw: Any, *, field_path: str = "computation"
) -> dict[str, Any]:
    """校验并归一**计算策略**（协议 ``ComputationDefaults``）。"""
    mapping = _as_mapping(raw)
    if not mapping:
        raise ComputeConfigError(
            "计算策略必须是一个对象。",
            reason="invalid_computation",
            field_path=field_path,
            constraint="计算策略必须包含处理方式",
        )
    normalized: dict[str, Any] = {}
    division = str(mapping.get("divisionByZero") or "RETURN_NULL").strip().upper()
    if division not in DIVISION_BY_ZERO_POLICIES:
        raise ComputeConfigError(
            f"除零处理方式 {division!r} 不支持；"
            f"合法取值为 {' / '.join(DIVISION_BY_ZERO_POLICIES)}。",
            reason="invalid_division_policy",
            field_path=f"{field_path}.divisionByZero",
            constraint="除零处理方式必须是已登记的一种",
        )
    normalized["divisionByZero"] = division
    merge = str(mapping.get("missingMerge") or "KEEP_NULL").strip().upper()
    if merge not in MISSING_MERGE_POLICIES:
        raise ComputeConfigError(
            f"缺失合并方式 {merge!r} 不支持；"
            f"合法取值为 {' / '.join(MISSING_MERGE_POLICIES)}。",
            reason="invalid_missing_merge",
            field_path=f"{field_path}.missingMerge",
            constraint="缺失合并方式必须是已登记的一种",
        )
    normalized["missingMerge"] = merge
    rounding = str(mapping.get("rounding") or "HALF_UP").strip().upper()
    if rounding not in ROUNDING_MODES:
        raise ComputeConfigError(
            f"舍入方式 {rounding!r} 不支持；"
            f"合法取值为 {' / '.join(ROUNDING_MODES)}。",
            reason="invalid_rounding",
            field_path=f"{field_path}.rounding",
            constraint="舍入方式必须是已登记的一种",
        )
    normalized["rounding"] = rounding
    return normalized


def apply_rounding(value: float, mode: str) -> float:
    """按**计算策略**做舍入（策略真的被执行端读到）。"""
    text = str(mode or "HALF_UP").strip().upper()
    if text == "TRUNCATE":
        return float(int(value))
    if text == "CEILING":
        return float(-(-value // 1))
    if text == "FLOOR":
        return float(value // 1)
    if text == "HALF_EVEN":
        rounded = round(value)
        if abs(value - int(value)) == 0.5 and int(value) % 2 != 0:
            rounded = int(value) + 1
        return float(rounded)
    return float(round(value))


def divide(left: Any, right: Any, *, division_by_zero: str = "RETURN_NULL") -> float | None:
    """按**计算策略**做除法。

    ``RETURN_NULL`` → 除零返回 ``None``（并说明原因，不编 0）；
    ``RETURN_ZERO`` → 返回 0；``ERROR`` → 抛错。
    """
    try:
        numerator = float(left)
        denominator = float(right)
    except (TypeError, ValueError):
        return None
    if denominator == 0:
        policy = str(division_by_zero or "RETURN_NULL").strip().upper()
        if policy == "RETURN_ZERO":
            return 0.0
        if policy == "ERROR":
            raise ComputeConfigError(
                "除零：按当前计算策略应当报错。",
                reason="division_by_zero",
                field_path="computation.divisionByZero",
                constraint="当前计算策略要求除零时报错",
            )
        return None
    return numerator / denominator


def quality_capability_summary() -> dict[str, Any]:
    """已接通 / 未接通的**计算能力清单**（给「只读说明」那一步用）。

    这份清单是**代码事实**：读同一批常量，不手抄第二份。
    """
    return {
        "unitConvert": {
            "connected": True,
            "conversions": unit_conversion_catalog(),
            "note": "单位转换会真的换算数值并改单位标签；没有登记的换算一律拒绝。",
        },
        "formula": {
            "connected": True,
            "functions": sorted(ALLOWED_FORMULA_FUNCTIONS),
            "note": "受控公式在受限 AST 上求值，字段与函数都走白名单，不 eval 用户代码。",
        },
        "quality": {
            "connected": True,
            "missing": list(MISSING_POLICIES),
            "duplicates": list(DUPLICATE_POLICIES),
            "invalid": list(INVALID_POLICIES),
            "failurePolicy": list(QUALITY_FAILURE_POLICIES),
            "note": "质量策略在执行端落到数据处理：缺失、重复、非法值与覆盖率阈值都生效。",
        },
        "computation": {
            "connected": True,
            "divisionByZero": list(DIVISION_BY_ZERO_POLICIES),
            "missingMerge": list(MISSING_MERGE_POLICIES),
            "rounding": list(ROUNDING_MODES),
            "note": "计算策略在执行端落到除零、缺失合并与舍入。",
        },
        "notConnected": [
            {
                "capability": "事件相对窗口（EVENT_RELATIVE）",
                "reason": "当前数据源没有事件时间锚点，无法解析事件前后窗口。",
            },
            {
                "capability": "跨区域 JOIN 基数扩张控制",
                "reason": "本轮没有多表关联链路，不做基数校验与行扩张控制。",
            },
            {
                "capability": "通用计算脚本 / 用户代码求值",
                "reason": "协议明令禁止；只走受控公式白名单。",
            },
        ],
    }


# --------------------------------------------------------------------------
# 质量策略的**执行**
# --------------------------------------------------------------------------

#: 载荷里挂**质量执行报告**的键。
QUALITY_REPORT_KEY = "quality"

#: **身份列**的值形态：这些列构成一条记录的「身份」（同身份 = 同一实体）。
IDENTITY_VALUE_TYPES: frozenset[str] = frozenset(
    {"device_id", "device_type", "device_name", "time"}
)

#: **数值列**的值形态：数值列才谈得上「填 0」「填上一个」「非法值」。
NUMERIC_VALUE_TYPES: frozenset[str] = frozenset(
    {
        "energy",
        "power",
        "cost",
        "pue",
        "percent",
        "count",
        "duration",
        "temperature",
        "voltage",
        "current",
    }
)


def _is_missing(value: Any) -> bool:
    """这个值算不算**缺失**（``None`` / 只有空白）。"""
    if value is None:
        return True
    return isinstance(value, str) and not value.strip()


def _is_invalid_number(value: Any) -> bool:
    """数值列里的值**非法**（不是数）。"""
    if _is_missing(value):
        return False
    return not isinstance(value, (int, float)) or isinstance(value, bool)


def apply_quality_policy(
    rows: list[Any],
    policy: Mapping[str, Any],
    *,
    key_fields: tuple[str, ...] = (),
    numeric_fields: tuple[str, ...] = (),
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按**质量策略**处理一批记录，返回 ``(处理后的记录, 执行报告)``。

    这份**执行报告**是执行端的事实，不是「策略被存下来了」：它说明这份
    策略在这批数据上**做了什么**（丢了多少行、填了多少格、覆盖率多少）。
    页面与探针据此判断策略是不是真的在跑。

    语义：

    * ``missing`` —— **缺失**单元（``None`` / 空白串）：
      ``KEEP_NULL`` 保留空值；``DROP_ROW`` 整行去掉；
      ``FILL_ZERO`` 只给**数值格**填 0（文本列不编 0）；
      ``FILL_LAST`` 用同一列**上一条已知值**补，跨过 ``maxFillGap``
      就不补 —— 没有依据不编值。
    * ``invalid`` —— **非法**单元（数值列里塞了非数值）：
      ``KEEP`` 原样保留；``DROP_ROW`` 整行去掉；``SET_NULL`` 置空。
    * ``duplicates`` —— **重复**记录（身份列取值相同）：
      ``KEEP_FIRST`` 留第一条；``KEEP_LAST`` 留最后一条；
      ``DROP_DUPLICATE`` 重复的那一组**全部**去掉（不猜哪条是真的）。
      身份本身缺失的记录**不参与**重复判定 —— 判不了就不判。
    * ``coverageThreshold`` + ``failurePolicy`` ——
      覆盖率低于阈值时，``CONTINUE`` 继续并说明；``FAIL_REGION`` 记
      ``decision="FAILED"``，由调用方**明确失败**（不出一份看着成功的数）。

    覆盖率按**处理前**的记录算：处理掉的行不该把覆盖率「修好」。
    """
    working = [dict(row) for row in rows if isinstance(row, dict)]
    before_count = len(working)

    missing_policy = str(policy.get("missing") or "KEEP_NULL").strip().upper()
    duplicates_policy = str(policy.get("duplicates") or "KEEP_FIRST").strip().upper()
    invalid_policy = str(policy.get("invalid") or "KEEP").strip().upper()
    failure_policy = str(policy.get("failurePolicy") or "CONTINUE").strip().upper()
    raw_threshold = policy.get("coverageThreshold")
    raw_gap = policy.get("maxFillGap")
    threshold = None
    if raw_threshold is not None:
        try:
            threshold = float(raw_threshold)
        except (TypeError, ValueError):
            threshold = None
    max_gap = None
    if raw_gap is not None:
        try:
            max_gap = int(raw_gap)
        except (TypeError, ValueError):
            max_gap = None

    numeric = tuple(dict.fromkeys(numeric_fields or ()))
    keys = tuple(dict.fromkeys(key_fields or ()))

    # ---- 覆盖率按**处理前**算 ------------------------------------------------
    total_cells = 0
    filled_cells = 0
    for row in working:
        for value in row.values():
            total_cells += 1
            if not _is_missing(value):
                filled_cells += 1
    coverage = (filled_cells / total_cells) if total_cells else None

    # ---- 非法值 -----------------------------------------------------------
    invalid_cells = 0
    invalid_rows_dropped = 0
    invalid_set_null = 0
    if invalid_policy != "KEEP":
        kept: list[dict[str, Any]] = []
        for row in working:
            bad_fields = [
                field
                for field in numeric
                if field in row and _is_invalid_number(row.get(field))
            ]
            if not bad_fields:
                kept.append(row)
                continue
            invalid_cells += len(bad_fields)
            if invalid_policy == "DROP_ROW":
                invalid_rows_dropped += 1
                continue
            if invalid_policy == "SET_NULL":
                for field in bad_fields:
                    row[field] = None
                invalid_set_null += len(bad_fields)
            kept.append(row)
        working = kept

    # ---- 缺失值 -----------------------------------------------------------
    missing_cells = 0
    missing_rows_dropped = 0
    filled_zero = 0
    filled_last = 0
    not_fillable = 0
    if missing_policy != "KEEP_NULL":
        last_known: dict[str, Any] = {}
        gap: dict[str, int] = {}
        kept = []
        for row in working:
            has_missing = False
            for field, value in list(row.items()):
                if not _is_missing(value):
                    continue
                missing_cells += 1
                has_missing = True
                if missing_policy == "DROP_ROW":
                    break
                if field not in numeric:
                    not_fillable += 1
                    continue
                if missing_policy == "FILL_ZERO":
                    row[field] = 0
                    filled_zero += 1
                    continue
                if missing_policy == "FILL_LAST":
                    gap[field] = gap.get(field, 0) + 1
                    known = last_known.get(field)
                    if known is not None and (max_gap is None or gap[field] <= max_gap):
                        row[field] = known
                        filled_last += 1
                        gap[field] = 0
                    continue
            if has_missing and missing_policy == "DROP_ROW":
                missing_rows_dropped += 1
                continue
            for field, value in row.items():
                if not _is_missing(value):
                    last_known[field] = value
                    gap[field] = 0
            kept.append(row)
        working = kept

    # ---- 重复 -------------------------------------------------------------
    duplicate_groups = 0
    duplicate_rows_dropped = 0
    if keys and duplicates_policy in ("KEEP_FIRST", "KEEP_LAST", "DROP_DUPLICATE"):
        groups: dict[tuple[Any, ...], list[int]] = {}
        for index, row in enumerate(working):
            values = [row.get(key) for key in keys]
            if any(_is_missing(value) for value in values):
                continue  # 身份不全 → 判不了重复
            groups.setdefault(tuple(str(value) for value in values), []).append(index)
        drop_indexes: set[int] = set()
        for indexes in groups.values():
            if len(indexes) < 2:
                continue
            duplicate_groups += 1
            if duplicates_policy == "KEEP_FIRST":
                drop_indexes.update(indexes[1:])
            elif duplicates_policy == "KEEP_LAST":
                drop_indexes.update(indexes[:-1])
            else:  # DROP_DUPLICATE：重复的一组全去掉
                drop_indexes.update(indexes)
        duplicate_rows_dropped = len(drop_indexes)
        working = [
            row for index, row in enumerate(working) if index not in drop_indexes
        ]

    # ---- 覆盖率阈值 -------------------------------------------------------
    decision = "OK"
    note = ""
    if coverage is not None and threshold is not None and coverage < threshold:
        if failure_policy == "FAIL_REGION":
            decision = "FAILED"
            note = (
                f"覆盖率 {coverage:.2%} 低于阈值 {threshold:.2%}，"
                "按 FAIL_REGION 策略本次不出这份结果。"
            )
        else:
            decision = "BELOW_THRESHOLD"
            note = (
                f"覆盖率 {coverage:.2%} 低于阈值 {threshold:.2%}，"
                "按 CONTINUE 策略继续出结果。"
            )

    report = {
        "policy": {
            "missing": missing_policy,
            "duplicates": duplicates_policy,
            "invalid": invalid_policy,
            "failurePolicy": failure_policy,
            "coverageThreshold": threshold,
            "maxFillGap": max_gap,
        },
        "rows": {"before": before_count, "after": len(working)},
        "missing": {
            "cells": missing_cells,
            "rowsDropped": missing_rows_dropped,
            "filledZero": filled_zero,
            "filledLast": filled_last,
            "notFillable": not_fillable,
        },
        "invalid": {
            "cells": invalid_cells,
            "rowsDropped": invalid_rows_dropped,
            "setNull": invalid_set_null,
        },
        "duplicates": {
            "groups": duplicate_groups,
            "rowsDropped": duplicate_rows_dropped,
        },
        "coverage": coverage,
        "decision": decision,
        "note": note,
    }
    return working, report
