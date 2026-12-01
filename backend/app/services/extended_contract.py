"""第七批**共享契约**：新增图型 / 新组件 / 交互动作 / 统计粒度的唯一出处。

第七批要同时落地十种新图型（散点、气泡、直方、箱线、热力、雷达、仪表、
瀑布、组合、堆叠面积）、四类新组件（地图、甘特、关系图、插件）、三类交互
动作（筛选参数、钻取、已注册链接）与九种统计粒度。

这些东西**横跨前后端**：后端要生成载荷、要校验通道，前端要照着同一份字段
画图。本模块就是那一份 —— 前端镜像 ``frontend/pages/workbench_extended_contract.js``
由本模块**生成**（``backend/scripts/gen_extended_contract_js.py``），
并由 ``backend/tests/test_batch7_contract_sync.py`` 保证两边不漂移。

**纪律**：

* 载荷字段名只在这里定义一次。``payloadFields`` 就是后端生成载荷时**必须**
  写出的键，也是前端渲染时**可以读**的键。
* 通道要求（``requiredChannels``）只在这里定义一次，后端校验与能力目录都读它。
* 导出支持（``exportSupport``）只在这里定义一次，导出能力矩阵读它。
* 粒度与对齐规则只在这里定义一次，口径解析与能力目录都读它。
"""
from __future__ import annotations

from typing import Any


#: 契约版本。改动契约内容时同步改这里（前端镜像会带上它）。
CONTRACT_VERSION = "batch7-2026-11-23"


# --------------------------------------------------------------------------
# 一、新增图型（十种）
# --------------------------------------------------------------------------
#
# ``shape`` 决定载荷长什么样 —— 前端按 shape 选渲染器，后端按 shape 造数。
# ``requiredChannels`` 是**字段通道校验**的依据：缺通道就是非法定义。
# ``payloadFields`` 是这一图型载荷里**必须存在**的键。

_TIME_SERIES_FIELDS = (
    "chartKind",
    "grain",
    "xLabels",
    "yValues",
    "series",
    "unit",
    "axes",
    "legend",
    "seriesColors",
    "tooltipFields",
    "dataSource",
)

EXTENDED_CHART_KINDS: dict[str, dict[str, Any]] = {
    "STACKED_AREA": {
        "chartKind": "STACKED_AREA",
        "label": "堆叠面积图",
        "planComponentType": "stacked_area_chart",
        "shape": "TIME_SERIES",
        "requiredChannels": ("X",),
        "optionalChannels": ("Y", "COLOR", "LABEL"),
        "payloadFields": _TIME_SERIES_FIELDS,
        "xAxisKind": "category",
        "yAxisKind": "value",
        "stacked": True,
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "SCATTER": {
        "chartKind": "SCATTER",
        "label": "散点图",
        "planComponentType": "scatter_chart",
        "shape": "SCATTER",
        "requiredChannels": ("X", "Y"),
        "optionalChannels": ("COLOR", "LABEL"),
        "payloadFields": (
            "chartKind",
            "points",
            "xField",
            "yField",
            "xAxisTitle",
            "yAxisTitle",
            "unit",
            "dataSource",
        ),
        "xAxisKind": "value",
        "yAxisKind": "value",
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "BUBBLE": {
        "chartKind": "BUBBLE",
        "label": "气泡图",
        "planComponentType": "bubble_chart",
        "shape": "BUBBLE",
        "requiredChannels": ("X", "Y", "SIZE"),
        "optionalChannels": ("COLOR", "LABEL"),
        "payloadFields": (
            "chartKind",
            "points",
            "xField",
            "yField",
            "sizeField",
            "xAxisTitle",
            "yAxisTitle",
            "sizeAxisTitle",
            "unit",
            "dataSource",
        ),
        "xAxisKind": "value",
        "yAxisKind": "value",
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "HISTOGRAM": {
        "chartKind": "HISTOGRAM",
        "label": "直方图",
        "planComponentType": "histogram_chart",
        "shape": "HISTOGRAM",
        "requiredChannels": ("Y",),
        "optionalChannels": ("LABEL",),
        "payloadFields": (
            "chartKind",
            "buckets",
            "total",
            "unit",
            "valueField",
            "dataSource",
        ),
        "xAxisKind": "category",
        "yAxisKind": "value",
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "BOXPLOT": {
        "chartKind": "BOXPLOT",
        "label": "箱线图",
        "planComponentType": "boxplot_chart",
        "shape": "BOXPLOT",
        "requiredChannels": ("Y",),
        "optionalChannels": ("X", "LABEL"),
        "payloadFields": (
            "chartKind",
            "boxes",
            "categories",
            "unit",
            "valueField",
            "dataSource",
        ),
        "xAxisKind": "category",
        "yAxisKind": "value",
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "HEATMAP": {
        "chartKind": "HEATMAP",
        "label": "热力图",
        "planComponentType": "heatmap_chart",
        "shape": "HEATMAP",
        "requiredChannels": ("X", "Y", "COLOR"),
        "optionalChannels": ("LABEL",),
        "payloadFields": (
            "chartKind",
            "cells",
            "xLabels",
            "yLabels",
            "minimum",
            "maximum",
            "unit",
            "dataSource",
        ),
        "xAxisKind": "category",
        "yAxisKind": "category",
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "RADAR": {
        "chartKind": "RADAR",
        "label": "雷达图",
        "planComponentType": "radar_chart",
        "shape": "RADAR",
        "requiredChannels": ("Y",),
        "optionalChannels": ("LABEL",),
        "payloadFields": (
            "chartKind",
            "indicators",
            "series",
            "unit",
            "dataSource",
        ),
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "GAUGE": {
        "chartKind": "GAUGE",
        "label": "仪表盘",
        "planComponentType": "gauge_chart",
        "shape": "GAUGE",
        "requiredChannels": ("Y",),
        "optionalChannels": ("LABEL",),
        "payloadFields": (
            "chartKind",
            "value",
            "minimum",
            "maximum",
            "unit",
            "percentDisplay",
            "label",
            "dataSource",
        ),
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "WATERFALL": {
        "chartKind": "WATERFALL",
        "label": "瀑布图",
        "planComponentType": "waterfall_chart",
        "shape": "WATERFALL",
        "requiredChannels": ("Y",),
        "optionalChannels": ("LABEL",),
        "payloadFields": (
            "chartKind",
            "steps",
            "startValue",
            "endValue",
            "unit",
            "dataSource",
        ),
        "xAxisKind": "category",
        "yAxisKind": "value",
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "COMBO": {
        "chartKind": "COMBO",
        "label": "组合图",
        "planComponentType": "combo_chart",
        "shape": "COMBO",
        "requiredChannels": ("X", "Y"),
        "optionalChannels": ("Y", "COLOR", "LABEL"),
        "payloadFields": (
            "chartKind",
            "categories",
            "barSeries",
            "lineSeries",
            "axes",
            "dataSource",
        ),
        "xAxisKind": "category",
        "yAxisKind": "value",
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
}


#: 新增图型的**通道**取值域（第七批新开 SIZE 通道；气泡图要用）。
EXTENDED_CHANNELS: tuple[str, ...] = ("X", "Y", "SERIES", "COLOR", "LABEL", "SIZE")


# --------------------------------------------------------------------------
# 二、通道角色与默认字段
# --------------------------------------------------------------------------
#
# 通道要绑**哪种**字段？散点的 X 是数值（温度），不是分类（设备名）；
# 热力的 X/Y 是两个分类维度，COLOR 才是值。角色说清这件事，
# 方案转换层照着填字段，校验层照着查，**不各猜一套**。
#
# 角色取值：
# * ``numeric`` —— 数值通道（取方案里的数值字段）
# * ``dimension`` —— 分类/维度通道（取方案里的维度字段）
# * ``category`` —— 固定分类维度（取登记处的默认字段）

_CHANNEL_ROLES: dict[str, dict[str, str]] = {
    "STACKED_AREA": {"X": "dimension", "Y": "numeric"},
    "SCATTER": {"X": "numeric", "Y": "numeric"},
    "BUBBLE": {"X": "numeric", "Y": "numeric", "SIZE": "numeric"},
    "HISTOGRAM": {"Y": "numeric"},
    "BOXPLOT": {"Y": "numeric"},
    "HEATMAP": {"X": "category", "Y": "category", "COLOR": "numeric"},
    "RADAR": {"Y": "numeric"},
    "GAUGE": {"Y": "numeric"},
    "WATERFALL": {"Y": "numeric"},
    "COMBO": {"X": "dimension", "Y": "numeric"},
}

#: 方案没给对应字段时的**默认字段引用**（登记处里的真实字段名）。
_DEFAULT_CHANNELS: dict[str, dict[str, str]] = {
    "STACKED_AREA": {"X": "timestamp", "Y": "energyKwh"},
    "SCATTER": {"X": "temperatureC", "Y": "energyKwh"},
    "BUBBLE": {"X": "temperatureC", "Y": "energyKwh", "SIZE": "runtimeHours"},
    "HISTOGRAM": {"Y": "energyKwh"},
    "BOXPLOT": {"Y": "energyKwh"},
    "HEATMAP": {"X": "timeSlot", "Y": "deviceName", "COLOR": "energyKwh"},
    "RADAR": {"Y": "energyKwh"},
    "GAUGE": {"Y": "onlineRate"},
    "WATERFALL": {"Y": "energyKwh"},
    "COMBO": {"X": "timestamp", "Y": "energyKwh"},
}

for _kind, _entry in EXTENDED_CHART_KINDS.items():
    _entry["channelRoles"] = dict(_CHANNEL_ROLES.get(_kind, {}))
    _entry["defaultChannels"] = dict(_DEFAULT_CHANNELS.get(_kind, {}))
del _kind, _entry


# --------------------------------------------------------------------------
# 二、新增组件类型（四类）
# --------------------------------------------------------------------------
#
# ``payloadShape`` 决定前端渲染器；``requiredBindings`` 是方案侧
# ``fieldBindings`` 的必填键；``payloadFields`` 是载荷里必须有的键。

EXTENDED_COMPONENT_TYPES: dict[str, dict[str, Any]] = {
    "MAP": {
        "componentType": "MAP",
        "label": "地图",
        "planComponentType": "map",
        "payloadShape": "MAP",
        "requiredBindings": ("mapMode",),
        "optionalBindings": ("mapAssetRef", "mapProjection", "mapTitle", "mapValueField"),
        "payloadFields": ("map", "dataSource"),
        "exportSupport": {"HTML": "NATIVE", "PDF": "STATIC_FALLBACK", "XLSX": "STATIC_FALLBACK", "DOCX": "STATIC_FALLBACK"},
    },
    "GANTT": {
        "componentType": "GANTT",
        "label": "甘特图",
        "planComponentType": "gantt",
        "payloadShape": "GANTT",
        "requiredBindings": (),
        "optionalBindings": ("ganttTimezone", "ganttTaskField", "ganttProgressField"),
        "payloadFields": ("gantt", "dataSource"),
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "DIAGRAM": {
        "componentType": "DIAGRAM",
        "label": "关系图",
        "planComponentType": "diagram",
        "payloadShape": "DIAGRAM",
        "requiredBindings": (),
        "optionalBindings": ("diagramForm", "diagramLayout"),
        "payloadFields": ("diagram", "dataSource"),
        "exportSupport": {"HTML": "NATIVE", "PDF": "NATIVE", "XLSX": "STATIC_FALLBACK", "DOCX": "NATIVE"},
    },
    "PLUGIN": {
        "componentType": "PLUGIN",
        "label": "注册插件",
        "planComponentType": "plugin",
        "payloadShape": "PLUGIN",
        "requiredBindings": ("pluginRef",),
        "optionalBindings": ("pluginVersion", "pluginConfig"),
        "payloadFields": ("plugin", "dataSource"),
        "exportSupport": {"HTML": "NATIVE", "PDF": "STATIC_FALLBACK", "XLSX": "UNSUPPORTED", "DOCX": "STATIC_FALLBACK"},
    },
}


# --------------------------------------------------------------------------
# 三、交互动作（三类）
# --------------------------------------------------------------------------
#
# 协议 ``InteractionAction``：``type`` / ``targetRef`` / ``bindings``；
# 协议 ``InteractionSpec``：``enabled`` / ``actions``。

INTERACTION_ACTION_TYPES: dict[str, dict[str, Any]] = {
    "FILTER_PARAMETER": {
        "type": "FILTER_PARAMETER",
        "label": "筛选参数",
        "targetKind": "PARAMETER",
        "requiredTarget": True,
        "requiredBindings": (),
        "optionalBindings": ("value",),
        "note": "点选后更新已登记的业务参数，后台重新解析受影响区域。",
    },
    "DRILL_DOWN": {
        "type": "DRILL_DOWN",
        "label": "钻取详情",
        "targetKind": "REGISTERED_DETAIL",
        "requiredTarget": True,
        "requiredBindings": (),
        "optionalBindings": ("objectId",),
        "note": "点选后在本工作台内查看只读对象详情，可返回。",
    },
    "REGISTERED_LINK": {
        "type": "REGISTERED_LINK",
        "label": "已登记链接",
        "targetKind": "REGISTERED_ROUTE",
        "requiredTarget": True,
        "requiredBindings": (),
        "optionalBindings": ("objectId",),
        "note": "点选后打开系统已登记的只读目标，不跳任意地址。",
    },
}


# --------------------------------------------------------------------------
# 四、统计粒度（九种）
# --------------------------------------------------------------------------
#
# 协议 ``StatisticsGrain``：``unit`` / ``step`` / ``alignment``。
# ``calendar`` 表示该粒度按**自然历法**分桶；``False`` 表示按固定步长
# （RAW 不分桶）。

STATISTICS_GRAINS: dict[str, dict[str, Any]] = {
    "RAW": {"unit": "RAW", "label": "原始记录", "calendar": False, "stepDefault": 1, "stepAllowed": False},
    "SECOND": {"unit": "SECOND", "label": "秒", "calendar": False, "stepDefault": 1, "stepAllowed": True},
    "MINUTE": {"unit": "MINUTE", "label": "分钟", "calendar": False, "stepDefault": 1, "stepAllowed": True},
    "HOUR": {"unit": "HOUR", "label": "小时", "calendar": False, "stepDefault": 1, "stepAllowed": True},
    "DAY": {"unit": "DAY", "label": "日", "calendar": True, "stepDefault": 1, "stepAllowed": True},
    "WEEK": {"unit": "WEEK", "label": "自然周", "calendar": True, "stepDefault": 1, "stepAllowed": True},
    "MONTH": {"unit": "MONTH", "label": "自然月", "calendar": True, "stepDefault": 1, "stepAllowed": True},
    "QUARTER": {"unit": "QUARTER", "label": "自然季度", "calendar": True, "stepDefault": 1, "stepAllowed": True},
    "YEAR": {"unit": "YEAR", "label": "自然年", "calendar": True, "stepDefault": 1, "stepAllowed": True},
}

#: ``StatisticsGrain.alignment`` 的取值域。
GRAIN_ALIGNMENTS: tuple[str, ...] = ("CALENDAR", "WINDOW_START")

#: 跨期比较的两期对象集合口径（协议 ``ComparisonSpec.cohort``）。
COMPARISON_COHORTS: tuple[str, ...] = ("SAME_OBJECT_SET", "PER_PERIOD_OBJECT_SET")


# --------------------------------------------------------------------------
# 五、查询辅助
# --------------------------------------------------------------------------

def chart_kinds() -> list[str]:
    """第七批新增的图型名（有序）。"""
    return list(EXTENDED_CHART_KINDS)


def component_types() -> list[str]:
    """第七批新增的组件类型（有序）。"""
    return list(EXTENDED_COMPONENT_TYPES)


def plan_component_type_map() -> dict[str, str]:
    """方案侧 ``componentType`` → 定义侧类型（图型取 chartKind，组件取类型名）。"""
    mapping: dict[str, str] = {}
    for entry in EXTENDED_CHART_KINDS.values():
        mapping[entry["planComponentType"]] = entry["chartKind"]
    for entry in EXTENDED_COMPONENT_TYPES.values():
        mapping[entry["planComponentType"]] = entry["componentType"]
    return mapping


def chart_kind_of_plan_type(plan_type: Any) -> str | None:
    """方案侧组件类型 → 图型名（不是图型就返回 ``None``）。"""
    key = str(plan_type or "").strip().lower()
    for entry in EXTENDED_CHART_KINDS.values():
        if entry["planComponentType"] == key:
            return entry["chartKind"]
    return None


def component_type_of_plan_type(plan_type: Any) -> str | None:
    """方案侧组件类型 → 新组件类型（不是本批组件就返回 ``None``）。"""
    key = str(plan_type or "").strip().lower()
    for entry in EXTENDED_COMPONENT_TYPES.values():
        if entry["planComponentType"] == key:
            return entry["componentType"]
    return None


def required_channels(chart_kind: Any) -> tuple[str, ...]:
    """图型要求的字段通道（不在本批图型里就是空 —— 由既有规则管）。"""
    entry = EXTENDED_CHART_KINDS.get(str(chart_kind or "").strip().upper())
    return tuple(entry["requiredChannels"]) if entry else ()


def payload_fields(chart_kind: Any) -> tuple[str, ...]:
    """图型载荷里必须有的键。"""
    entry = EXTENDED_CHART_KINDS.get(str(chart_kind or "").strip().upper())
    return tuple(entry["payloadFields"]) if entry else ()


def is_extended_chart_kind(chart_kind: Any) -> bool:
    return str(chart_kind or "").strip().upper() in EXTENDED_CHART_KINDS


def is_extended_component_type(component_type: Any) -> bool:
    return str(component_type or "").strip().upper() in EXTENDED_COMPONENT_TYPES


def grain_entry(grain: Any) -> dict[str, Any] | None:
    """粒度登记（没有就是 ``None``）。"""
    return STATISTICS_GRAINS.get(str(grain or "").strip().upper())


def grain_units() -> list[str]:
    """全部粒度单位（协议枚举全集）。"""
    return list(STATISTICS_GRAINS)


def resolve_chart_encodings(
    chart_kind: Any,
    *,
    dimension_field: str = "",
    numeric_fields: Any = (),
) -> list[dict[str, str]]:
    """图型 → 通道声明（``[{"channel": ..., "fieldRef": ...}]``）。

    **通道角色**决定每个通道取哪种字段：

    * ``numeric`` —— 依次取方案里的数值字段（用完就取登记处默认值）；
    * ``dimension`` —— 取方案里的维度字段，取不到用登记处默认值；
    * ``category`` —— 直接用登记处默认字段。

    不是第七批的图型（LINE / BAR / PIE …）返回**老口径**：
    X + Y 两个通道，行为与第七批之前完全一致。
    """
    entry = EXTENDED_CHART_KINDS.get(str(chart_kind or "").strip().upper())
    if not entry:
        return [
            {"channel": "X", "fieldRef": str(dimension_field or "")},
            {"channel": "Y", "fieldRef": str(list(numeric_fields)[:1] or [""])[0]},
        ]
    roles = entry.get("channelRoles") or {}
    defaults = entry.get("defaultChannels") or {}
    numeric = [str(item) for item in numeric_fields if str(item)]
    encodings: list[dict[str, str]] = []
    numeric_used = 0
    for channel in entry["requiredChannels"]:
        role = str(roles.get(channel, "numeric"))
        default = str(defaults.get(channel, ""))
        if role == "numeric":
            field = numeric[numeric_used] if numeric_used < len(numeric) else default
            numeric_used += 1
        elif role == "dimension":
            field = str(dimension_field or "") or default
        else:
            field = default
        encodings.append({"channel": channel, "fieldRef": field})
    return encodings


def export_support(component_type: Any, fmt: Any) -> str:
    """某个组件类型在某格式下的支持等级。

    新图型走 ``CHART`` 的登记（它们都渲染在图表区域里）；
    新组件走各自登记。**没登记就是不支持** —— 不静默按原生处理。
    """
    fmt_key = str(fmt or "").strip().upper()
    ctype = str(component_type or "").strip().upper()
    if is_extended_component_type(ctype):
        entry = EXTENDED_COMPONENT_TYPES[ctype]
        return entry["exportSupport"].get(fmt_key, "UNSUPPORTED")
    if ctype == "CHART":
        # 图型的支持等级按「最严的那个新图型」取 —— 同一区域里图型会变，
        # 导出时按当前图型查；这里给的是图型族的保守下限。
        levels = {entry["exportSupport"].get(fmt_key, "UNSUPPORTED") for entry in EXTENDED_CHART_KINDS.values()}
        if "UNSUPPORTED" in levels:
            return "UNSUPPORTED"
        if "STATIC_FALLBACK" in levels:
            return "STATIC_FALLBACK"
        return "NATIVE"
    return "UNSUPPORTED"


def _json_safe(value: Any) -> Any:
    """把元组换成列表 —— 快照要能被 JSON 序列化（前端镜像就是 JSON）。"""
    if isinstance(value, tuple):
        return [_json_safe(item) for item in value]
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    return value


def contract_snapshot() -> dict[str, Any]:
    """给前端镜像与测试用的**完整快照**（JSON 可序列化）。"""
    return _json_safe(
        {
            "version": CONTRACT_VERSION,
            "chartKinds": EXTENDED_CHART_KINDS,
            "componentTypes": EXTENDED_COMPONENT_TYPES,
            "interactionActions": INTERACTION_ACTION_TYPES,
            "grains": STATISTICS_GRAINS,
            "grainAlignments": GRAIN_ALIGNMENTS,
            "comparisonCohorts": COMPARISON_COHORTS,
            "channels": EXTENDED_CHANNELS,
        }
    )


__all__ = [
    "COMPARISON_COHORTS",
    "CONTRACT_VERSION",
    "EXTENDED_CHANNELS",
    "EXTENDED_CHART_KINDS",
    "EXTENDED_COMPONENT_TYPES",
    "GRAIN_ALIGNMENTS",
    "INTERACTION_ACTION_TYPES",
    "STATISTICS_GRAINS",
    "chart_kind_of_plan_type",
    "chart_kinds",
    "component_type_of_plan_type",
    "component_types",
    "contract_snapshot",
    "export_support",
    "grain_entry",
    "grain_units",
    "is_extended_chart_kind",
    "is_extended_component_type",
    "payload_fields",
    "plan_component_type_map",
    "resolve_chart_encodings",
    "required_channels",
]
