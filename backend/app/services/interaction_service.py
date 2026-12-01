"""第七批：三类**交互动作**的执行服务（协议 ``InteractionSpec``）。

协议定义（``report-definition-v1.md`` §区域模型）::

    InteractionSpec   enabled: bool, actions: List<InteractionAction]
    InteractionAction type: FILTER_PARAMETER | DRILL_DOWN | REGISTERED_LINK
                        targetRef: string
                        bindings: Map<string, Expr>

**三条硬纪律**：

1. **点选关联原始记录**。前端只送来「点了哪个对象的稳定身份」
   （``objectId``）与「点的哪个区域」；字段与数值**由服务端从自己生成的
   载荷里取**，不采信前端传来的任意字段值。
2. **只读目标必须已登记**。``REGISTERED_LINK`` 只允许打开登记过的目标；
   ``DRILL_DOWN`` 只允许打开登记过的只读详情。不接受任意 URL、
   ``javascript:`` / ``data:``，更不接受本地文件路径。
3. **失败不改变现场**。动作不合法、目标没登记、对象找不到 —— 一律
   明确报错，**不改参数、不改定义、不推进版本**。

**与参数面板的关系**：``FILTER_PARAMETER`` 走的是**运行参数**通道
（和参数面板「应用」同一条），它**不是模板修改**：不改默认值、不进撤销
历史、不推进版本号。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.extended_contract import INTERACTION_ACTION_TYPES


class InteractionError(ValueError):
    """交互动作执行失败（给用户看的原因 + 机器可读原因码）。"""

    def __init__(self, message: str, *, reason: str = "interaction_failed") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


# --------------------------------------------------------------------------
# 已登记的只读目标
# --------------------------------------------------------------------------
#
# ``REGISTERED_LINK`` 与 ``DRILL_DOWN`` 的目标**只能**从这里取。
# 每个目标说清：它是只读的吗、能带哪些参数、在工作台的哪个位置打开。

REGISTERED_TARGETS: dict[str, dict[str, Any]] = {
    "workbench.device_detail": {
        "targetRef": "workbench.device_detail",
        "kind": "REGISTERED_DETAIL",
        "label": "设备详情（本工作台内）",
        "description": "在本工作台内查看所点设备的只读详情，可返回原报表。",
        "readonly": True,
        "scope": "WORKBENCH",
        "paramKeys": ("objectId",),
        "requiredParamKeys": ("objectId",),
    },
    "workbench.device_detail_table": {
        "targetRef": "workbench.device_detail_table",
        "kind": "REGISTERED_DETAIL",
        "label": "设备明细表（本工作台内）",
        "description": "在本工作台内查看所点设备所在明细表区域的只读内容。",
        "readonly": True,
        "scope": "WORKBENCH",
        "paramKeys": ("objectId", "regionId"),
        "requiredParamKeys": ("objectId",),
    },
}


def registered_target(target_ref: Any) -> dict[str, Any] | None:
    """按 ``targetRef`` 取已登记的目标；没登记返回 ``None``。"""
    key = str(target_ref or "").strip()
    if not key:
        return None
    entry = REGISTERED_TARGETS.get(key)
    return dict(entry) if entry else None


def registered_target_refs() -> list[str]:
    """已登记目标清单（给能力目录与提示词用）。"""
    return sorted(REGISTERED_TARGETS)


# --------------------------------------------------------------------------
# 交互规格的归一与校验
# --------------------------------------------------------------------------

def normalize_interaction(raw: Any) -> dict[str, Any]:
    """把区域上的 ``interaction`` 归一成 ``{enabled, actions[]}``。

    **没声明就是没开**：返回 ``{"enabled": False, "actions": []}``。
    """
    mapping = raw if isinstance(raw, Mapping) else {}
    enabled = mapping.get("enabled")
    actions_raw = mapping.get("actions")
    actions: list[dict[str, Any]] = []
    if isinstance(actions_raw, list):
        for item in actions_raw:
            if not isinstance(item, Mapping):
                continue
            action_type = str(item.get("type") or "").strip().upper()
            if not action_type:
                continue
            bindings = item.get("bindings")
            actions.append(
                {
                    "type": action_type,
                    "targetRef": str(item.get("targetRef") or "").strip(),
                    "bindings": dict(bindings) if isinstance(bindings, Mapping) else {},
                }
            )
    return {
        "enabled": bool(enabled) if enabled is not None else bool(actions),
        "actions": actions,
    }


def interaction_of(region: Any) -> dict[str, Any]:
    """区域上的交互规格（归一后）。"""
    mapping = region if isinstance(region, Mapping) else {}
    return normalize_interaction(mapping.get("interaction"))


def interaction_enabled(region: Any) -> bool:
    """这个区域的交互**是不是开着**。

    ``enabled=false`` 时**连监听都不该挂**（前端要照这个判断）。
    """
    spec = interaction_of(region)
    return bool(spec.get("enabled")) and bool(spec.get("actions"))


def validate_interaction(region: Any, *, region_id: str = "") -> list[dict[str, str]]:
    """校验区域上的交互规格，返回问题列表（空列表 = 合法）。

    判据：

    * ``enabled`` 必须是布尔；
    * 每个动作的 ``type`` 必须是已登记的三种之一；
    * ``FILTER_PARAMETER`` 的 ``targetRef`` 必须是**已定义的参数名**；
    * ``DRILL_DOWN`` / ``REGISTERED_LINK`` 的 ``targetRef`` 必须是
      **已登记的只读目标**；
    * ``bindings`` 的键必须是已登记目标声明的 ``paramKeys``（FILTER_PARAMETER
      用 ``value``）。
    """
    issues: list[dict[str, str]] = []
    mapping = region if isinstance(region, Mapping) else {}
    raw = mapping.get("interaction")
    if raw is None:
        return issues
    if not isinstance(raw, Mapping):
        return [
            {
                "layer": "STRUCTURE",
                "code": "INTERACTION_INVALID",
                "message": f"区域 {region_id or '（未命名）'} 的 interaction 不是对象。",
            }
        ]
    enabled = raw.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        issues.append(
            {
                "layer": "STRUCTURE",
                "code": "INTERACTION_ENABLED_INVALID",
                "message": f"区域 {region_id or '（未命名）'} 的 interaction.enabled 必须是布尔。",
            }
        )
    actions = raw.get("actions")
    if actions is None:
        return issues
    if not isinstance(actions, list):
        issues.append(
            {
                "layer": "STRUCTURE",
                "code": "INTERACTION_ACTIONS_INVALID",
                "message": f"区域 {region_id or '（未命名）'} 的 interaction.actions 必须是数组。",
            }
        )
        return issues

    parameters = _defined_parameter_names(mapping)
    for index, item in enumerate(actions):
        if not isinstance(item, Mapping):
            issues.append(
                {
                    "layer": "STRUCTURE",
                    "code": "INTERACTION_ACTION_INVALID",
                    "message": (
                        f"区域 {region_id or '（未命名）'} 的第 {index + 1} 个交互动作不是对象。"
                    ),
                }
            )
            continue
        action_type = str(item.get("type") or "").strip().upper()
        target_ref = str(item.get("targetRef") or "").strip()
        if action_type not in INTERACTION_ACTION_TYPES:
            issues.append(
                {
                    "layer": "CAPABILITY",
                    "code": "INTERACTION_ACTION_TYPE_UNSUPPORTED",
                    "message": (
                        f"区域 {region_id or '（未命名）'} 的交互动作类型 {action_type or '（缺失）'!r} "
                        f"不支持；合法取值为 "
                        f"{' / '.join(sorted(INTERACTION_ACTION_TYPES))}。"
                    ),
                }
            )
            continue
        if not target_ref:
            issues.append(
                {
                    "layer": "STRUCTURE",
                    "code": "INTERACTION_TARGET_MISSING",
                    "message": (
                        f"区域 {region_id or '（未命名）'} 的 {action_type} 动作没有声明 targetRef。"
                    ),
                }
            )
            continue
        if action_type == "FILTER_PARAMETER":
            if parameters and target_ref not in parameters:
                issues.append(
                    {
                        "layer": "FIELD",
                        "code": "INTERACTION_PARAMETER_UNKNOWN",
                        "message": (
                            f"区域 {region_id or '（未命名）'} 的筛选动作指向参数 "
                            f"{target_ref!r}，但这份报表没有定义这个参数。"
                        ),
                    }
                )
        else:
            target = registered_target(target_ref)
            if target is None:
                issues.append(
                    {
                        "layer": "CAPABILITY",
                        "code": "INTERACTION_TARGET_UNKNOWN",
                        "message": (
                            f"区域 {region_id or '（未命名）'} 的 {action_type} 动作指向目标 "
                            f"{target_ref!r}，它没有登记；"
                            f"已登记的目标是 {' / '.join(registered_target_refs())}。"
                        ),
                    }
                )
            elif not target.get("readonly"):
                issues.append(
                    {
                        "layer": "PERMISSION",
                        "code": "INTERACTION_TARGET_NOT_READONLY",
                        "message": (
                            f"区域 {region_id or '（未命名）'} 的 {action_type} 动作指向的目标 "
                            f"{target_ref!r} 不是只读目标。"
                        ),
                    }
                )
        bindings = item.get("bindings")
        if bindings is not None and not isinstance(bindings, Mapping):
            issues.append(
                {
                    "layer": "STRUCTURE",
                    "code": "INTERACTION_BINDINGS_INVALID",
                    "message": (
                        f"区域 {region_id or '（未命名）'} 的 {action_type} 动作的 bindings 不是对象。"
                    ),
                }
            )
    return issues


def _defined_parameter_names(region: Mapping[str, Any]) -> list[str]:
    """区域所在的定义里**已定义**的参数名。

    区域本身没有定义表，参数定义在**定义级** ``parameters``；这里从
    区域能拿到的上下文里找（拿不到就返回空列表 = 不校验参数名）。
    """
    for key in ("parameters", "definitionParameters"):
        value = region.get(key)
        if isinstance(value, Mapping):
            return [str(name) for name in value]
        if isinstance(value, list):
            names: list[str] = []
            for item in value:
                if isinstance(item, Mapping):
                    name = str(item.get("name") or "").strip()
                    if name:
                        names.append(name)
            if names:
                return names
    return []


def resolve_action(region: Any, action_type: Any) -> dict[str, Any] | None:
    """在区域上找某个类型的动作（找不到返回 ``None``）。"""
    spec = interaction_of(region)
    wanted = str(action_type or "").strip().upper()
    for action in spec.get("actions") or []:
        if str(action.get("type") or "").upper() == wanted:
            return dict(action)
    return None


# --------------------------------------------------------------------------
# 对象解析：从**服务端自己的载荷**里取权威记录
# --------------------------------------------------------------------------

#: 载荷里可能承载「对象记录」的容器键。
_RECORD_CONTAINERS = ("points", "rows", "records", "items", "cells")


def _region_payload(preview_payload: Any, region_id: str) -> dict[str, Any]:
    """从预览载荷里取某个区域的载荷。"""
    if not isinstance(preview_payload, Mapping):
        return {}
    regions = preview_payload.get("regions")
    if isinstance(regions, list):
        for region in regions:
            if not isinstance(region, Mapping):
                continue
            # 区域标识在定义里是 ``id``、载荷包装里是 ``regionId`` ——
            # 只认 regionId 的话定义形状的区域永远查不到（两个键都认）。
            rid = str(region.get("regionId") or region.get("id") or "")
            if rid == str(region_id):
                payload = region.get("payload")
                return dict(payload) if isinstance(payload, Mapping) else {}
    return {}


def _iter_records(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """载荷里所有可能是「对象记录」的条目。"""
    out: list[dict[str, Any]] = []
    for key in _RECORD_CONTAINERS:
        value = payload.get(key)
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, Mapping):
                out.append(dict(item))
    for key in ("series",):
        value = payload.get(key)
        if not isinstance(value, list):
            continue
        for item in value:
            if not isinstance(item, Mapping):
                continue
            for row in item.get("points") or []:
                if isinstance(row, Mapping):
                    out.append(dict(row))
    return out


def _identity_keys(record: Mapping[str, Any]) -> list[str]:
    """一条记录可作为「对象身份」的键值。"""
    keys: list[str] = []
    for key in ("objectId", "deviceId", "id"):
        value = record.get(key)
        if value not in (None, ""):
            keys.append(str(value))
    for key in ("deviceName", "label", "name", "xLabel"):
        value = record.get(key)
        if value not in (None, ""):
            keys.append(str(value))
    return keys


def find_object_record(
    preview_payload: Any, region_id: str, object_id: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """在**服务端生成的载荷**里找这个对象的权威记录。

    返回 ``(区域载荷, 记录)``；找不到返回 ``None``。

    **只认稳定身份**（``objectId`` / ``deviceId`` / 设备名），不认行号、
    不认图例别名。
    """
    wanted = str(object_id or "").strip()
    if not wanted:
        return None
    payload = _region_payload(preview_payload, region_id)
    for record in _iter_records(payload):
        if wanted in _identity_keys(record):
            return payload, record
    return None


def find_object_detail(
    preview_payload: Any, object_id: str, *, exclude_region_id: str = ""
) -> dict[str, Any] | None:
    """在整份预览载荷里找这个对象的**更完整**记录（表格行等）。

    图表点通常只有「名称 + 数值」；设备明细表里才有耗电量、状态这类
    字段。钻取详情优先用更完整的那份 —— 仍然是服务端自己生成的。

    ``exclude_region_id`` 是**来源区域**：优先去别的区域找（明细表
    通常在另一个区域），实在找不到再回来源区域。
    """
    wanted = str(object_id or "").strip()
    if not wanted:
        return None
    if not isinstance(preview_payload, Mapping):
        return None
    regions = preview_payload.get("regions")
    if not isinstance(regions, list):
        return None
    fallback: dict[str, Any] | None = None
    best: dict[str, Any] | None = None
    for region in regions:
        if not isinstance(region, Mapping):
            continue
        payload = region.get("payload")
        if not isinstance(payload, Mapping):
            continue
        same_region = (
            str(region.get("regionId") or region.get("id") or "")
            == str(exclude_region_id or "")
        )
        for record in _iter_records(payload):
            if wanted not in _identity_keys(record):
                continue
            if same_region:
                # 来源区域的那份留作兜底 —— 但**优先**用别的区域的更完整记录。
                if fallback is None or len(record) > len(fallback):
                    fallback = record
                continue
            if best is None or len(record) >= len(best):
                # 字段更多 → 更完整；一样多 → **后出现的**（明细表通常排在
                # 图表之后）。两条都确定，不靠随机。
                best = record
    return best or fallback


# --------------------------------------------------------------------------
# 执行
# --------------------------------------------------------------------------

def _object_value(record: Mapping[str, Any]) -> str:
    """对象身份的**值**（优先 objectId / deviceId，再退到名称）。"""
    for key in ("objectId", "deviceId", "id"):
        value = record.get(key)
        if value not in (None, ""):
            return str(value)
    for key in ("deviceName", "label", "name"):
        value = record.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def build_filter_value(
    parameter_spec: Mapping[str, Any], record: Mapping[str, Any]
) -> Any:
    """按参数类型，把点中的对象变成**合法的参数取值**。

    * ``OBJECT_SET`` / ``MULTI_ENUM`` → 单元素集合；
    * 其余 → 标量。
    """
    value = _object_value(record)
    param_type = str(parameter_spec.get("type") or "STRING").strip().upper()
    if param_type in ("OBJECT_SET", "MULTI_ENUM"):
        return [value]
    return value


def object_detail_fields(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """对象记录 → 详情字段列表（标签 + 值 + 单位）。"""
    label_map = {
        "deviceName": "设备名称",
        "deviceId": "设备编号",
        "deviceType": "设备类型",
        "energyKwh": "耗电量",
        "status": "状态",
        "loadRate": "负载率",
        "alarmCount": "告警数",
        "temperatureC": "温度",
        "runtimeHours": "运行时长",
        "value": "数值",
        "label": "名称",
    }
    unit_map = {
        "energyKwh": "kWh",
        "temperatureC": "°C",
        "runtimeHours": "h",
        "alarmCount": "条",
    }
    fields: list[dict[str, Any]] = []
    for key, value in record.items():
        if key in ("objectId", "x", "y", "index"):
            continue
        if value is None:
            continue
        fields.append(
            {
                "fieldRef": str(key),
                "label": label_map.get(str(key), str(key)),
                "value": value,
                "unit": unit_map.get(str(key), ""),
            }
        )
    return fields


def execute_interaction(
    *,
    definition: Mapping[str, Any],
    preview_payload: Any,
    region: Mapping[str, Any],
    action_type: str,
    object_id: str,
    parameter_specs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """执行一次交互动作，返回**权威结果**。

    三类动作各自返回：

    * ``FILTER_PARAMETER`` → ``{"kind": "FILTER_PARAMETER", "parameter": ...,
      "value": ..., "objectId": ...}``（**不直接改定义**；调用方拿这个值
      去走运行参数应用通道）。
    * ``DRILL_DOWN`` → ``{"kind": "DRILL_DOWN", "detail": {...}}``。
    * ``REGISTERED_LINK`` → ``{"kind": "REGISTERED_LINK", "target": {...},
      "params": {...}}``。

    任何一步不合法都抛 :class:`InteractionError` —— **现场不变**。
    """
    spec = interaction_of(region)
    if not spec.get("enabled"):
        raise InteractionError(
            "这个区域的点击交互没有开启。",
            reason="interaction_disabled",
        )
    action = resolve_action(region, action_type)
    if action is None:
        raise InteractionError(
            f"这个区域没有配置 {action_type} 动作。",
            reason="interaction_action_missing",
        )
    kind = str(action.get("type") or "").strip().upper()
    target_ref = str(action.get("targetRef") or "").strip()

    if kind == "FILTER_PARAMETER":
        specs = parameter_specs or {}
        param_spec = specs.get(target_ref)
        if not isinstance(param_spec, Mapping):
            raise InteractionError(
                f"筛选动作指向的参数 {target_ref!r} 没有定义。",
                reason="interaction_parameter_unknown",
            )
        found = find_object_record(
            preview_payload,
            str(region.get("regionId") or region.get("id") or ""),
            object_id,
        )
        if found is None:
            raise InteractionError(
                f"没有找到对象 {object_id!r}，没有应用筛选。",
                reason="interaction_object_not_found",
            )
        _payload, record = found
        value = build_filter_value(param_spec, record)
        return {
            "kind": "FILTER_PARAMETER",
            "parameter": target_ref,
            "parameterLabel": str(param_spec.get("label") or target_ref),
            "value": value,
            "objectId": _object_value(record),
            "objectLabel": str(record.get("deviceName") or record.get("label") or ""),
        }

    if kind == "DRILL_DOWN":
        target = registered_target(target_ref)
        if target is None:
            raise InteractionError(
                f"钻取目标 {target_ref!r} 没有登记。",
                reason="interaction_target_unknown",
            )
        found = find_object_record(
            preview_payload,
            str(region.get("regionId") or region.get("id") or ""),
            object_id,
        )
        if found is None:
            raise InteractionError(
                f"没有找到对象 {object_id!r}，没有可展示的详情。",
                reason="interaction_object_not_found",
            )
        _payload, record = found
        detail_record = (
                find_object_detail(
                    preview_payload,
                object_id,
                exclude_region_id=str(region.get("regionId") or region.get("id") or ""),
                )
                or record
            )
        fields = object_detail_fields(detail_record)
        if not fields:
            fields = object_detail_fields(record)
        return {
            "kind": "DRILL_DOWN",
            "target": target,
            "detail": {
                "objectId": _object_value(record),
                "title": str(
                    detail_record.get("deviceName")
                    or detail_record.get("label")
                    or detail_record.get("name")
                    or _object_value(record)
                ),
                "fields": fields,
                "sourceRegionId": str(region.get("regionId") or ""),
            },
        }

    if kind == "REGISTERED_LINK":
        target = registered_target(target_ref)
        if target is None:
            raise InteractionError(
                f"链接目标 {target_ref!r} 没有登记。",
                reason="interaction_target_unknown",
            )
        params: dict[str, Any] = {}
        for key in target.get("paramKeys") or ():
            if key == "objectId":
                params[key] = str(object_id or "")
            elif key == "regionId":
                params[key] = str(region.get("regionId") or "")
        missing = [
            key
            for key in (target.get("requiredParamKeys") or ())
            if not str(params.get(key) or "")
        ]
        if missing:
            raise InteractionError(
                f"链接目标 {target_ref!r} 缺少必需参数：{'、'.join(missing)}。",
                reason="interaction_target_params_missing",
            )
        # 目标在**工作台内**时，一并把只读详情带出去 ——
        # 打开的是一个真实的只读视图，不是一个空壳链接。
        detail: dict[str, Any] | None = None
        found = find_object_record(
            preview_payload, str(region.get("regionId") or ""), object_id
        )
        if found is not None:
            _payload, record = found
            detail_record = (
                find_object_detail(
                    preview_payload,
                object_id,
                exclude_region_id=str(region.get("regionId") or region.get("id") or ""),
                )
                or record
            )
            detail = {
                "objectId": _object_value(record),
                "title": str(
                    detail_record.get("deviceName")
                    or detail_record.get("label")
                    or detail_record.get("name")
                    or _object_value(record)
                ),
                "fields": object_detail_fields(detail_record) or object_detail_fields(record),
                "sourceRegionId": str(region.get("regionId") or ""),
            }
        return {
            "kind": "REGISTERED_LINK",
            "target": target,
            "params": params,
            "detail": detail,
        }

    raise InteractionError(
        f"交互动作类型 {kind or '（缺失）'!r} 不支持。",
        reason="interaction_action_type_unsupported",
    )


__all__ = [
    "InteractionError",
    "REGISTERED_TARGETS",
    "build_filter_value",
    "execute_interaction",
    "find_object_detail",
    "find_object_record",
    "interaction_enabled",
    "interaction_of",
    "normalize_interaction",
    "object_detail_fields",
    "registered_target",
    "registered_target_refs",
    "resolve_action",
    "validate_interaction",
]
