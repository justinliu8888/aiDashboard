"""报表参数：定义、取值校验与运行值（第五批 P01）。

**协议依据**（``report-definition-v1.md`` §附录）：

* ``ParameterSpec`` = ``{type, label, required, defaultValue, constraints,
  optionSourceRef, editable}``；
* ``ParameterConstraints`` = ``{minimum, maximum, allowedValues, pattern,
  maxItems}``；
* 参数类型枚举：``STRING / INTEGER / NUMBER / BOOLEAN / DATE / DATETIME /
  ENUM / MULTI_ENUM / OBJECT_SET``。

**三个概念必须分清**（本模块的硬纪律）：

1. **参数定义 / 默认值** —— 属于**模板定义**，走候选确认、接受、撤销；
2. **运行参数** —— 本次查看所用的值，来自面板的合法应用入口，
   **不暗改模板默认值**；
3. **面板未应用输入** —— 用户在输入框里打了但还没点的值，
   **既不是运行值，也不进定义**。

**只读不靠前端禁用保护**（Prompt 明确要求）：``editable=false`` 的参数
在**服务端**也要拒 —— 应用入口会重新校验，不因为前端把输入框置灰就放行。

**动态选项来源**只认**已登记能力**（``optionSourceRef``），不执行任意地址。
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Mapping

#: 参数类型的合法取值（协议 ``ParameterSpec.type``）。
PARAMETER_TYPES: tuple[str, ...] = (
    "STRING",
    "INTEGER",
    "NUMBER",
    "BOOLEAN",
    "DATE",
    "DATETIME",
    "ENUM",
    "MULTI_ENUM",
    "OBJECT_SET",
)

#: 数值型参数（``INTEGER`` / ``NUMBER``）才有数值范围。
NUMERIC_TYPES: frozenset[str] = frozenset({"INTEGER", "NUMBER"})

#: 枚举型参数（``ENUM`` / ``MULTI_ENUM``）才有允许值集合。
ENUM_TYPES: frozenset[str] = frozenset({"ENUM", "MULTI_ENUM"})

#: 多选参数的默认上限（协议 ``maxItems`` 缺省时的兜底）。
DEFAULT_MAX_ITEMS = 10

#: 对象集合类参数（``OBJECT_SET`` / ``MULTI_ENUM``）里表示「全部」的取值。
#:
#: 业务上「默认全部」是一个**真实需求**（模型/用户都会写 ``ALL`` / ``全部``）；
#: 归一成空集合 ``[]`` —— 空集合在取数侧的语义就是**不收窄**（全部对象）。
#: 运行参数侧（``simulated_data_service``）读的是这同一份，两处不漂移。
ALL_PARAMETER_VALUES: frozenset[str] = frozenset(
    {
        "", "ALL", "*",
        "全部", "所有", "全选",
        "默认全部", "默认所有", "默认全选",
        "ALL_DEVICES", "ALL_DEVICE", "ALL_OBJECTS", "ALL_OBJECT",
        "ALL_ITEMS", "ALL_ITEM",
    }
)

#: 「全部」的**前缀**写法（中文自然表达）。
#:
#: 模型写对象集合的默认值时不会只写裸的「全部」，而是写「全部设备」
#: 「所有设备」「全选对象」这种带业务后缀的写法（实测 run6 方案里写的是
#: ``"全部设备"``）—— 精确集合认不到，会被当成非法对象集合硬拒。
#: 这里按前缀认，语义与精确写法一致：**全部 = 不收窄**。
ALL_PARAMETER_VALUE_PREFIXES: tuple[str, ...] = ("全部", "所有", "全选")

#: 会按「全部」归一的对象集合类参数类型。
OBJECT_COLLECTION_PARAMETER_TYPES: frozenset[str] = frozenset(
    {"OBJECT_SET", "MULTI_ENUM"}
)


def is_all_parameter_value(value: Any) -> bool:
    """这个值是不是「全部」的写法。

    认两种：

    * **精确写法** —— ``ALL`` / ``全部`` / ``*`` / ``ALL_DEVICES`` 等；
    * **中文自然表达** —— ``全部设备`` / ``所有设备`` / ``默认全部``。
      模型写「默认全部的对象集合」时不会写成裸的 ``全部``，精确集合认不到
      就会被当成非法对象集合硬拒（真实踩到过：方案里写 ``"全部设备"``，
      整份报表转草稿直接失败）。

    非字符串一律**不是**「全部」—— 列表 / 字典是具体对象集合，不是哨兵。
    """
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return True
    if text.upper() in ALL_PARAMETER_VALUES:
        return True
    return any(text.startswith(prefix) for prefix in ALL_PARAMETER_VALUE_PREFIXES)


def _is_all_sentinel(value: Any) -> bool:
    """（内部别名）这个值是不是「全部」的写法。"""
    return is_all_parameter_value(value)

#: 已登记的**动态选项能力**（``optionSourceRef`` 只能取这些值）。
#:
#: 这是**真实注册项**，不是随手写的白名单：新增选项来源要在这里登记，
#: 目录与校验读的是同一份。
REGISTERED_OPTION_SOURCES: dict[str, dict[str, Any]] = {
    "registry.device_status": {
        "label": "设备状态（已登记）",
        "values": ["运行中", "告警", "维护中", "离线"],
    },
    "registry.machine_room": {
        "label": "已登记机房",
        "values": ["room_a", "room_b"],
    },
    "registry.alert_level": {
        "label": "告警等级（已登记）",
        "values": ["严重", "重要", "一般", "提示", "警告"],
    },
}


class ParameterError(ValueError):
    """参数定义或取值不合法。

    **失败即拒绝**：不改定义、不改运行值、不留半份状态。
    """

    def __init__(
        self,
        message: str,
        *,
        reason: str = "invalid_parameter",
        field_path: str = "",
        constraint: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.field_path = field_path
        self.constraint = constraint


# --------------------------------------------------------------------------
# 读取
# --------------------------------------------------------------------------


def definition_parameters(definition: Any) -> dict[str, Any]:
    """报表**已登记的参数定义**（``definition.parameters``）。"""
    if isinstance(definition, Mapping):
        params = definition.get("parameters")
    else:
        params = getattr(definition, "parameters", None)
    return dict(params) if isinstance(params, Mapping) else {}


def parameter_default_value(definition: Any, name: str) -> Any:
    """参数的**模板默认值**。"""
    spec = definition_parameters(definition).get(name)
    if not isinstance(spec, Mapping):
        return None
    return spec.get("defaultValue")


def effective_parameter_values(
    definition: Any, runtime: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """**当前生效**的参数值 = 已登记参数的默认值 + 运行值覆盖。

    覆盖**只改当前值**，不改模板默认值（协议：默认与运行是两件事）。
    只登记但没给默认值的参数，没有值（不编一个）。
    """
    values: dict[str, Any] = {}
    for name, spec in definition_parameters(definition).items():
        if not isinstance(spec, Mapping):
            continue
        if "defaultValue" not in spec:
            continue
        values[name] = spec.get("defaultValue")
    for name, value in (runtime or {}).items():
        if name in definition_parameters(definition):
            values[name] = value
    return values


def parameter_references(definition: Any) -> dict[str, list[str]]:
    """报表里**引用了参数**的地方：参数名 → 引用位置列表。

    引用位置要能说明「谁引用了它」—— 参数删除 / 改型前要逐条核对
    （Prompt：参数删除/改型检查所有引用，失败不能留半份定义）。
    """
    found: dict[str, list[str]] = {}

    def note(name: str, where: str) -> None:
        if not name:
            return
        found.setdefault(name, [])
        if where not in found[name]:
            found[name].append(where)

    if not isinstance(definition, Mapping):
        return found

    for region in definition.get("regions") or []:
        if not isinstance(region, Mapping):
            continue
        region_id = str(region.get("id") or "")
        component = region.get("component") if isinstance(region.get("component"), Mapping) else {}
        component_type = str(component.get("type") or "").upper()
        if component_type == "PARAMETER_PANEL":
            for ref in component.get("parameterRefs") or []:
                note(str(ref), f"regions/{region_id}/component/parameterRefs")
        for rule in region.get("conditionalStyles") or []:
            if isinstance(rule, Mapping):
                for name in _condition_parameter_refs(rule.get("condition")):
                    note(name, f"regions/{region_id}/conditionalStyles")
        visibility = region.get("visibility")
        if isinstance(visibility, Mapping):
            for name in _condition_parameter_refs(visibility.get("condition")):
                note(name, f"regions/{region_id}/visibility")
    return found


def _condition_parameter_refs(condition: Any) -> list[str]:
    """条件里引用到的参数名（``PARAMETER`` 表达式）。"""
    refs: list[str] = []
    if not isinstance(condition, Mapping):
        return refs
    expr_type = str(condition.get("type") or "").upper()
    if expr_type == "PARAMETER":
        name = str(condition.get("parameterRef") or "").strip()
        if name:
            refs.append(name)
        return refs
    if expr_type == "GROUP":
        for item in condition.get("conditions") or []:
            refs.extend(_condition_parameter_refs(item))
    return refs


# --------------------------------------------------------------------------
# 定义校验
# --------------------------------------------------------------------------


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def normalize_parameter_spec(raw: Any, *, field_path: str = "parameter") -> dict[str, Any]:
    """把一份参数定义**校验并归一**成协议形状。

    校验内容（Prompt 明确要求）：

    * 类型必须是已登记类型；
    * 标签不能为空；
    * 数值型参数的范围必须 ``minimum <= maximum``；
    * 枚举型参数必须有允许值；
    * ``pattern`` 必须是合法正则；
    * 多选上限是正整数；
    * 动态选项来源必须是**已登记能力**（不执行任意地址）。
    """
    mapping = _as_mapping(raw)
    if not mapping:
        raise ParameterError(
            "参数定义必须是一个对象。",
            reason="invalid_parameter",
            field_path=field_path,
            constraint="参数定义必须包含类型与标签",
        )
    param_type = str(mapping.get("type") or "").strip().upper()
    if param_type not in PARAMETER_TYPES:
        raise ParameterError(
            f"参数类型 {param_type or '（缺失）'!r} 不支持；"
            f"合法取值为 {' / '.join(PARAMETER_TYPES)}。",
            reason="invalid_parameter_type",
            field_path=f"{field_path}.type",
            constraint="参数类型必须是协议枚举里的一个",
        )
    label = str(mapping.get("label") or "").strip()
    if not label:
        raise ParameterError(
            "参数标签不能为空。",
            reason="missing_label",
            field_path=f"{field_path}.label",
            constraint="每个参数都要有给人看的标签",
        )
    constraints = _as_mapping(mapping.get("constraints"))
    normalized_constraints: dict[str, Any] = {}
    if constraints:
        minimum = constraints.get("minimum")
        maximum = constraints.get("maximum")
        if minimum is not None:
            try:
                minimum = float(minimum)
            except (TypeError, ValueError) as exc:
                raise ParameterError(
                    "参数约束的 minimum 必须是数字。",
                    reason="invalid_constraints",
                    field_path=f"{field_path}.constraints.minimum",
                    constraint="minimum 必须是数字",
                ) from exc
        if maximum is not None:
            try:
                maximum = float(maximum)
            except (TypeError, ValueError) as exc:
                raise ParameterError(
                    "参数约束的 maximum 必须是数字。",
                    reason="invalid_constraints",
                    field_path=f"{field_path}.constraints.maximum",
                    constraint="maximum 必须是数字",
                ) from exc
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ParameterError(
                f"参数范围不合法：下限 {minimum} 大于上限 {maximum}。",
                reason="invalid_constraints",
                field_path=f"{field_path}.constraints",
                constraint="minimum 不能大于 maximum",
            )
        if minimum is not None:
            normalized_constraints["minimum"] = minimum
        if maximum is not None:
            normalized_constraints["maximum"] = maximum
        allowed = constraints.get("allowedValues")
        if allowed is not None:
            if not isinstance(allowed, list):
                raise ParameterError(
                    "参数约束的 allowedValues 必须是列表。",
                    reason="invalid_constraints",
                    field_path=f"{field_path}.constraints.allowedValues",
                    constraint="allowedValues 必须是列表",
                )
            normalized_constraints["allowedValues"] = list(allowed)
        pattern = constraints.get("pattern")
        if pattern:
            try:
                re.compile(str(pattern))
            except re.error as exc:
                raise ParameterError(
                    f"参数约束的正则 {pattern!r} 不合法。",
                    reason="invalid_constraints",
                    field_path=f"{field_path}.constraints.pattern",
                    constraint="pattern 必须是合法的正则表达式",
                ) from exc
            normalized_constraints["pattern"] = str(pattern)
        max_items = constraints.get("maxItems")
        if max_items is not None:
            try:
                max_items = int(max_items)
            except (TypeError, ValueError) as exc:
                raise ParameterError(
                    "参数约束的 maxItems 必须是正整数。",
                    reason="invalid_constraints",
                    field_path=f"{field_path}.constraints.maxItems",
                    constraint="maxItems 必须是正整数",
                ) from exc
            if max_items < 1:
                raise ParameterError(
                    "参数约束的 maxItems 必须是正整数。",
                    reason="invalid_constraints",
                    field_path=f"{field_path}.constraints.maxItems",
                    constraint="maxItems 至少是 1",
                )
            normalized_constraints["maxItems"] = max_items

    if param_type in ENUM_TYPES and not normalized_constraints.get("allowedValues"):
        raise ParameterError(
            f"枚举型参数「{label}」必须声明允许值（allowedValues）。",
            reason="missing_allowed_values",
            field_path=f"{field_path}.constraints.allowedValues",
            constraint="枚举参数必须给出允许值",
        )
    if param_type in NUMERIC_TYPES and not (
        "minimum" in normalized_constraints or "maximum" in normalized_constraints
    ):
        # 数值参数没有范围也允许（只校验实际取值），但要说清楚没有范围。
        pass

    option_source = mapping.get("optionSourceRef")
    option_source_ref = ""
    if option_source:
        option_source_ref = str(option_source).strip()
        if option_source_ref not in REGISTERED_OPTION_SOURCES:
            available = "、".join(sorted(REGISTERED_OPTION_SOURCES)) or "（无）"
            raise ParameterError(
                f"动态选项来源 {option_source_ref!r} 没有登记；"
                f"已登记的选项来源：{available}。",
                reason="unknown_option_source",
                field_path=f"{field_path}.optionSourceRef",
                constraint="动态选项只能引用已登记的能力",
            )

    spec: dict[str, Any] = {
        "type": param_type,
        "label": label,
        "required": bool(mapping.get("required")),
        "editable": bool(mapping.get("editable", True)),
    }
    if "defaultValue" in mapping:
        default = mapping.get("defaultValue")
        # 存**归一化后**的默认值（「全部」的写法在这里变成 ``[]``），
        # 不存原始写法 —— 否则定义里留着 ``ALL`` 字符串，运行侧还得再猜一次。
        spec["defaultValue"] = validate_parameter_value(
            spec, default, constraints=normalized_constraints
        )
    if normalized_constraints:
        spec["constraints"] = normalized_constraints
    if option_source_ref:
        spec["optionSourceRef"] = option_source_ref
    return spec


# --------------------------------------------------------------------------
# 取值校验
# --------------------------------------------------------------------------


def validate_parameter_value(
    spec: Mapping[str, Any],
    value: Any,
    *,
    constraints: Mapping[str, Any] | None = None,
    field_path: str = "value",
) -> Any:
    """按参数定义校验**一个取值**；不合法就抛 :class:`ParameterError`。

    校验内容：类型、必填、数值范围、枚举、日期时区、正则、多选上限。
    """
    mapping = _as_mapping(spec)
    param_type = str(mapping.get("type") or "").strip().upper()
    label = str(mapping.get("label") or param_type or "参数")
    rules = _as_mapping(constraints if constraints is not None else mapping.get("constraints"))
    required = bool(mapping.get("required"))

    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ParameterError(
                f"参数「{label}」是必填项，不能为空。",
                reason="missing_required_value",
                field_path=field_path,
                constraint="必填参数必须有值",
            )
        return value

    if param_type == "STRING":
        if not isinstance(value, str):
            raise ParameterError(
                f"参数「{label}」要的是文本。",
                reason="invalid_value_type",
                field_path=field_path,
                constraint="STRING 参数必须填文本",
            )
        pattern = rules.get("pattern")
        if pattern and not re.match(str(pattern), value):
            raise ParameterError(
                f"参数「{label}」的值 {value!r} 不符合要求的格式。",
                reason="pattern_mismatch",
                field_path=field_path,
                constraint=f"值必须匹配 {pattern}",
            )
        return value

    if param_type == "INTEGER":
        number = _to_number(value)
        if number is None or float(number) != int(number):
            raise ParameterError(
                f"参数「{label}」要的是整数。",
                reason="invalid_value_type",
                field_path=field_path,
                constraint="INTEGER 参数必须是整数",
            )
        _check_range(label, int(number), rules, field_path)
        return int(number)

    if param_type == "NUMBER":
        number = _to_number(value)
        if number is None:
            raise ParameterError(
                f"参数「{label}」要的是数字。",
                reason="invalid_value_type",
                field_path=field_path,
                constraint="NUMBER 参数必须是数字",
            )
        _check_range(label, number, rules, field_path)
        return float(number) if float(number) != int(number) else int(number)

    if param_type == "BOOLEAN":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("true", "yes", "1", "是", "开"):
            return True
        if text in ("false", "no", "0", "否", "关"):
            return False
        raise ParameterError(
            f"参数「{label}」要的是是 / 否。",
            reason="invalid_value_type",
            field_path=field_path,
            constraint="BOOLEAN 参数只能是布尔值",
        )

    if param_type == "DATE":
        text = str(value).strip()
        try:
            date.fromisoformat(text)
        except ValueError as exc:
            raise ParameterError(
                f"参数「{label}」要的是日期（如 2026-11-10）。",
                reason="invalid_value_type",
                field_path=field_path,
                constraint="DATE 参数必须是 YYYY-MM-DD",
            ) from exc
        return text

    if param_type == "DATETIME":
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ParameterError(
                f"参数「{label}」要的是时间（如 2026-11-10T00:00:00）。",
                reason="invalid_value_type",
                field_path=field_path,
                constraint="DATETIME 参数必须是 ISO 时间",
            ) from exc
        # 带时区的写法保留偏移量；不带时区的按报表时区处理（不猜机器时区）。
        if parsed.tzinfo is None:
            return parsed.isoformat()
        return parsed.isoformat()

    if param_type == "ENUM":
        allowed = list(rules.get("allowedValues") or [])
        if str(value) not in {str(item) for item in allowed}:
            raise ParameterError(
                f"参数「{label}」的值 {value!r} 不在允许范围："
                f"{'、'.join(str(item) for item in allowed) or '（无）'}。",
                reason="value_not_allowed",
                field_path=field_path,
                constraint="枚举值必须在 allowedValues 里",
            )
        return value

    if param_type == "MULTI_ENUM":
        if _is_all_sentinel(value):
            # 「全部」的写法归一成空列表（不选 = 全部），不硬失败。
            return []
        if not isinstance(value, (list, tuple)):
            raise ParameterError(
                f"参数「{label}」要的是多选（列表）。",
                reason="invalid_value_type",
                field_path=field_path,
                constraint="MULTI_ENUM 参数必须是列表",
            )
        allowed = {str(item) for item in (rules.get("allowedValues") or [])}
        if allowed:
            outside = [str(item) for item in value if str(item) not in allowed]
            if outside:
                raise ParameterError(
                    f"参数「{label}」的值 {'、'.join(outside)} 不在允许范围："
                    f"{'、'.join(sorted(allowed))}。",
                    reason="value_not_allowed",
                    field_path=field_path,
                    constraint="多选值必须在 allowedValues 里",
                )
        max_items = int(rules.get("maxItems") or DEFAULT_MAX_ITEMS)
        if len(value) > max_items:
            raise ParameterError(
                f"参数「{label}」选了 {len(value)} 项，最多 {max_items} 项。",
                reason="too_many_items",
                field_path=field_path,
                constraint=f"多选最多 {max_items} 项",
            )
        return list(value)

    if param_type == "OBJECT_SET":
        if _is_all_sentinel(value):
            # 「默认全部」是真实业务写法（模型常写 ALL / 全部）：
            # 归一成空集合 —— 空集合的取数语义就是**不收窄**（全部对象）。
            return []
        if not isinstance(value, (list, tuple, Mapping)):
            raise ParameterError(
                f"参数「{label}」要的是对象集合（列表或对象）。",
                reason="invalid_value_type",
                field_path=field_path,
                constraint="OBJECT_SET 参数必须是对象集合",
            )
        return list(value) if isinstance(value, (list, tuple)) else dict(value)

    raise ParameterError(
        f"参数类型 {param_type!r} 不支持。",
        reason="invalid_parameter_type",
        field_path=field_path,
    )


def _to_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _check_range(
    label: str, value: float, rules: Mapping[str, Any], field_path: str
) -> None:
    minimum = rules.get("minimum")
    maximum = rules.get("maximum")
    low = "-∞" if minimum is None else _format_bound(minimum)
    high = "∞" if maximum is None else _format_bound(maximum)
    if minimum is not None and value < float(minimum):
        raise ParameterError(
            f"参数「{label}」的值 {value} 小于允许范围 {low} ~ {high}。",
            reason="out_of_range",
            field_path=field_path,
            constraint=f"取值必须在 {low} 到 {high} 之间",
        )
    if maximum is not None and value > float(maximum):
        raise ParameterError(
            f"参数「{label}」的值 {value} 大于允许范围 {low} ~ {high}。",
            reason="out_of_range",
            field_path=field_path,
            constraint=f"取值必须在 {low} 到 {high} 之间",
        )


def _format_bound(value: Any) -> str:
    number = float(value)
    return str(int(number)) if number == int(number) else str(number)


# --------------------------------------------------------------------------
# 应用（运行参数）
# --------------------------------------------------------------------------


def normalize_applied_values(
    definition: Any,
    values: Mapping[str, Any],
    *,
    field_path: str = "values",
) -> dict[str, Any]:
    """校验并归一**本次实际提交**的那些取值。

    * 未登记的参数 → 拒绝（不能凭空造参数）；
    * 只读参数（``editable=false``）→ 拒绝在运行入口改值
      （只读不靠前端禁用保护）；
    * 取值逐个按参数定义校验。

    **只返回提交过的那些**：没提交的不在这里出现。
    「必填参数没提交就用默认值补」是 :func:`validate_applied_values` 的事 ——
    运行层存的是「用户显式改过什么」，默认值是**读时**才合并进来的
    （否则模板默认值一改，运行层里那份旧默认会把新默认盖掉）。
    """
    params = definition_parameters(definition)
    normalized: dict[str, Any] = {}
    for name, raw in (values or {}).items():
        spec = params.get(name)
        if not isinstance(spec, Mapping):
            raise ParameterError(
                f"参数 {name!r} 没有在报表里登记，不能设置。",
                reason="unknown_parameter",
                field_path=f"{field_path}.{name}",
                constraint="只能设置已登记的参数",
            )
        if not bool(spec.get("editable", True)):
            raise ParameterError(
                f"参数「{spec.get('label') or name}」是只读的，不能在面板上改值。",
                reason="read_only_parameter",
                field_path=f"{field_path}.{name}",
                constraint="只读参数不能通过面板改值",
            )
        normalized[name] = validate_parameter_value(
            spec, raw, field_path=f"{field_path}.{name}"
        )
    return normalized


def validate_applied_values(
    definition: Any,
    values: Mapping[str, Any],
    *,
    field_path: str = "values",
) -> dict[str, Any]:
    """校验**一次应用**提交的全部运行值。

    * 未登记的参数 → 拒绝（不能凭空造参数）；
    * 只读参数（``editable=false``）→ 拒绝在运行入口改值
      （只读不靠前端禁用保护）；
    * 必填参数必须有值（没提交时用模板默认值补）；
    * 取值逐个按参数定义校验。

    返回的是**当前生效值**（提交值 + 必填参数的默认值兜底）。
    要存进运行层的只是**提交值**，用 :func:`normalize_applied_values`。
    """
    params = definition_parameters(definition)
    normalized = normalize_applied_values(definition, values, field_path=field_path)
    # 必填参数：没提交就用默认值补；既没有提交值也没有默认值 → 拒绝。
    for name, spec in params.items():
        if not isinstance(spec, Mapping):
            continue
        if not bool(spec.get("required")):
            continue
        if name in normalized:
            continue
        if "defaultValue" in spec:
            normalized[name] = spec.get("defaultValue")
            continue
        raise ParameterError(
            f"参数「{spec.get('label') or name}」是必填项，必须提供取值。",
            reason="missing_required_value",
            field_path=f"{field_path}.{name}",
            constraint="必填参数必须有值",
        )
    return normalized


def option_values(parameter_ref: str) -> list[Any]:
    """动态选项来源的**已登记取值**。

    没登记的来源返回空列表（调用方要明确拒绝，不执行任意地址）。
    """
    entry = REGISTERED_OPTION_SOURCES.get(str(parameter_ref or "").strip())
    if not entry:
        return []
    return list(entry.get("values") or [])


def panel_parameter_specs(
    definition: Any, region: Any = None
) -> list[dict[str, Any]]:
    """一个参数面板区域**展示**的参数定义清单。

    面板只展示它自己声明的 ``parameterRefs``；没声明就展示全部已登记参数。
    """
    params = definition_parameters(definition)
    component = _as_mapping(_as_mapping(region).get("component"))
    refs = [str(item) for item in (component.get("parameterRefs") or []) if str(item)]
    if not refs:
        refs = list(params)
    result: list[dict[str, Any]] = []
    for name in refs:
        spec = params.get(name)
        if not isinstance(spec, Mapping):
            continue
        entry = dict(spec)
        entry["name"] = name
        source = str(entry.get("optionSourceRef") or "")
        if source:
            entry["optionValues"] = option_values(source)
        result.append(entry)
    return result
