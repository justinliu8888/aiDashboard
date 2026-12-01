"""第七批 · T1：十种新增图型的**载荷生成**。

第七批新增十种图型（散点、气泡、直方、箱线、热力、雷达、仪表、瀑布、组合、
堆叠面积）。它们的**载荷形状各不相同** —— 散点要 x/y 两个数值坐标，气泡还要
第三个尺寸通道，直方要有**明确的桶边界**，箱线要有**有序的五数**，热力的
**缺失格必须是 null 而不是 0**，瀑布的累计要自洽，组合的两个系列**单位不同**。

所以这里**不用**「xLabels + yValues」那套折线载荷 —— 那正是本批要消灭的
行为。载荷字段的唯一出处是 :mod:`app.services.extended_contract`，本模块
只负责**按契约造数**。

三条纪律：

1. **契约优先**：载荷必须含契约 ``payloadFields`` 里的每一个键；
2. **确定性**：同一份定义 + 同一个 ``seed_scope`` → 同一个载荷。
   伪随机一律由 :func:`_stable_ratio` 派生，不用无种子的 ``random``；
3. **不编数**：通道绑定的字段在模拟数据里取不到时，**如实写诊断**，
   不用别的量的数字冒充那个字段。

本模块**不 import** ``simulated_data_service``（会循环依赖）：需要的公共
算法（稳定比例、轴标签、粒度解析）在这里按最小版本自己实现一份，
输入一律走**鸭子类型**（``base`` / ``buckets`` / ``ctx`` 只按属性取值），
所以它可以被独立测试。
"""
from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from typing import Any

from app.services.extended_contract import EXTENDED_CHART_KINDS


# --------------------------------------------------------------------------
# 一、常量：模拟数据里**真实存在**的字段
# --------------------------------------------------------------------------
#
# 通道字段必须能落到下面这些字段之一，才算数。落到之外的字段 =
# 「模拟数据里没有登记这个字段」→ 写诊断，不编数。

#: 电价（元/kWh）—— 与 ``simulated_data_service`` 同口径。
_ELECTRICITY_PRICE_PER_KWH = 0.7

#: 数值字段 → (显示名, 单位)。
_NUMERIC_FIELDS: dict[str, tuple[str, str]] = {
    "energyKwh": ("耗电量", "kWh"),
    "costYuan": ("电费", "元"),
    "powerKw": ("功率", "kW"),
    "pueValue": ("PUE", ""),
    "temperatureC": ("温度", "°C"),
    "runtimeHours": ("运行时长", "h"),
    "onlineRate": ("在线率", "%"),
    "loadRate": ("负载率", "%"),
    "alarmCount": ("告警数", "条"),
    "metricValue": ("指标值", ""),
}

#: 分类/维度字段（不是数值）。
_DIMENSION_FIELDS: frozenset[str] = frozenset(
    {"deviceName", "deviceType", "roomName", "timestamp", "timeSlot", "date"}
)

#: 比率字段（**不可加**，仪表按百分比显示，组合图的副轴用它）。
_RATIO_FIELDS: frozenset[str] = frozenset({"onlineRate", "loadRate"})

#: 可加字段（合计有意义）。
_ADDITIVE_FIELDS: frozenset[str] = frozenset(
    {"energyKwh", "costYuan", "powerKw", "runtimeHours", "alarmCount"}
)

#: 热力图的时段切分（与登记处 ``timeSlot`` 的口径一致：上午/下午那一类）。
_HEATMAP_SLOTS: tuple[str, ...] = ("00-06", "06-12", "12-18", "18-24")

#: 雷达图的指标维度（第一个由通道绑定的数值字段决定）。
_RADAR_FIELDS: tuple[str, ...] = (
    "energyKwh",
    "powerKw",
    "pueValue",
    "onlineRate",
    "loadRate",
)

#: 雷达图最多画几个系列（再多就读不出来了）。
_RADAR_MAX_SERIES = 4

#: 需要**多个时间点**的图型（时间轴 / 分布样本）。
#:
#: 报表默认窗口是「最近一个完整自然日」，默认粒度 DAY → 区间里只有
#: **1 个桶**：堆叠面积 / 组合图只有 1 个点、箱线每类只有 1 个样本、
#: 直方只有 1 个值、瀑布没有增减步 —— 图型退化成一根柱子，箱线的五数
#: 概括也就不是五数（min=q1=median=q3=max）。
#:
#: 这些图型在**桶数不足**时改用**底座原生分辨率（小时）**出数：区域
#: 声明的粒度不变（统计口径照旧），只是图型自己的时间轴 / 样本用更细
#: 的分辨率，合计与原粒度一致。
TIME_POINT_CHART_KINDS: frozenset[str] = frozenset(
    {"STACKED_AREA", "COMBO", "WATERFALL", "BOXPLOT", "HISTOGRAM"}
)

#: 时间桶少于这个数就**不足以成图**（1 个桶 = 一根柱子）。
MIN_TIME_POINTS = 3

#: 比率字段（0–1）：抖动后必须还在区间内。
_RATIO_CLAMP_FIELDS: frozenset[str] = frozenset({"onlineRate", "loadRate"})

#: 指标语义种类 → 数值字段。
_METRIC_KIND_FIELDS: dict[str, str] = {
    "energy": "energyKwh",
    "cost": "costYuan",
    "power": "powerKw",
    "pue": "pueValue",
    "generic": "metricValue",
}


# --------------------------------------------------------------------------
# 二、通用工具
# --------------------------------------------------------------------------


def _stable_ratio(seed: str) -> float:
    """稳定的 0–1 比例（同样的种子永远同一个数）。

    与 ``chart_payload_service._stable_ratio`` 同一套算法 ——
    换模块不换算法，两处造出来的数才不会各算各的。
    """
    digest = hashlib.sha256(str(seed).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def _number(value: Any) -> float | None:
    """能当数值用的值（布尔不算）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _round(value: float, ndigits: int = 3) -> float:
    return round(float(value), ndigits)


def _nice_ceiling(value: float) -> float:
    """把上限抬到一个「好看的数」（1/2/5 × 10^k）。"""
    if value <= 0:
        return 1.0
    exponent = math.floor(math.log10(value))
    base = 10.0 ** exponent
    for factor in (1.0, 2.0, 5.0, 10.0):
        candidate = factor * base
        if candidate >= value:
            return candidate
    return 10.0 * base


def _percentile(sorted_values: list[float], ratio: float) -> float:
    """线性插值分位数（``ratio`` 取 0–1）。"""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = ratio * (len(sorted_values) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return float(sorted_values[int(position)])
    weight = position - low
    return float(sorted_values[low]) * (1 - weight) + float(sorted_values[high]) * weight


def _region_grain(region: dict[str, Any]) -> str:
    """区域**自己声明**的统计粒度（``mode=REPLACE`` 才算数）。"""
    context = region.get("context") if isinstance(region.get("context"), dict) else {}
    grain = context.get("grain") if isinstance(context.get("grain"), dict) else None
    if not grain:
        return ""
    mode = str(grain.get("mode") or "INHERIT").upper()
    if mode != "REPLACE":
        return ""
    value = grain.get("value") if isinstance(grain.get("value"), dict) else grain
    return str(value.get("unit") or "").strip().upper()


def _grain_of(region: dict[str, Any], ctx: Any) -> str:
    """生效的粒度：区域声明优先，否则用报表默认。"""
    return _region_grain(region) or str(getattr(ctx, "grain", "") or "").strip().upper() or "HOUR"


def _devices(base: Any) -> list[dict[str, Any]]:
    raw = getattr(base, "devices", None)
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _bucket_list(buckets: Any) -> list[Any]:
    if not isinstance(buckets, list):
        return []
    return [item for item in buckets if item is not None]


def _bucket_key(bucket: Any, index: int) -> str:
    start = getattr(bucket, "start", None)
    if start is None:
        return f"bucket-{index + 1}"
    try:
        return start.isoformat()
    except AttributeError:
        return str(start)


def _bucket_hours(bucket: Any, fallback: float) -> float:
    hours = _number(getattr(bucket, "hours", None))
    if hours:
        return hours
    start = getattr(bucket, "start", None)
    end = getattr(bucket, "end", None)
    if start is not None and end is not None:
        try:
            span = (end - start).total_seconds() / 3600.0
            if span > 0:
                return span
        except (TypeError, AttributeError):
            pass
    return fallback


def _window_hours(bucket_list: list[Any]) -> float:
    """窗口跨度（小时）—— 功率类字段的分母。"""
    if not bucket_list:
        return 1.0
    spans = [
        _bucket_hours(bucket, 0.0)
        for bucket in bucket_list
    ]
    spans = [span for span in spans if span > 0]
    return max(spans) if spans else 1.0


def _time_labels(bucket_list: list[Any], grain: str) -> list[str]:
    """横轴标签：与桶一一对应，且能看出是哪一天。"""
    labels: list[str] = []
    starts = [getattr(bucket, "start", None) for bucket in bucket_list]
    dates = {start.date() for start in starts if start is not None}
    multi_day = len(dates) > 1
    for start in starts:
        if start is None:
            labels.append("")
            continue
        if grain == "DAY":
            labels.append(start.strftime("%m-%d"))
        elif grain == "MINUTE":
            labels.append(
                start.strftime("%m-%d %H:%M") if multi_day else start.strftime("%H:%M")
            )
        else:
            labels.append(
                start.strftime("%m-%d %H:00") if multi_day else start.strftime("%H:%M")
            )
    return labels


# --------------------------------------------------------------------------
# 三、观测记录（三种粒度）
# --------------------------------------------------------------------------
#
# * **对象记录**（一台设备一条）—— 散点 / 气泡 / 箱线 / 雷达用它；
# * **时间记录**（一个时间桶一条）—— 堆叠面积 / 组合 / 瀑布用它；
# * **观测记录**（设备 × 时间桶）—— 直方 / 箱线用它（分布要有样本量）。


def _derived_fields(seed: str) -> dict[str, float]:
    """一个观测点上的派生数值字段（确定性）。"""
    return {
        "pueValue": _round(1.2 + 0.6 * _stable_ratio(f"pue|{seed}"), 3),
        "temperatureC": _round(18.0 + 14.0 * _stable_ratio(f"temp|{seed}"), 2),
        "runtimeHours": _round(1.0 + 23.0 * _stable_ratio(f"run|{seed}"), 2),
        "onlineRate": _round(0.60 + 0.39 * _stable_ratio(f"online|{seed}"), 4),
        "alarmCount": float(int(_stable_ratio(f"alarm|{seed}") * 5)),
        "loadRate": _round(0.30 + 0.60 * _stable_ratio(f"load|{seed}"), 4),
        "metricValue": _round(10.0 + 80.0 * _stable_ratio(f"generic|{seed}"), 2),
    }


def _smoothed_derived_fields(
    window_values: dict[str, float], seed: str
) -> dict[str, float]:
    """时段级派生量：围绕**窗口级**取值小幅波动。

    为什么不用各桶独立取值：独立取值会让「在线率」在每个小时跳一次
    （60% → 99% → 70%），那不是示意数据，是噪声。窗口级取值 + 有界
    抖动才是像样的趋势：**同一条线**、**可比**、**总量口径不变**。
    """
    result: dict[str, float] = {}
    for key, value in window_values.items():
        ratio = 0.94 + 0.12 * _stable_ratio(f"wob|{seed}|{key}")
        wobbled = float(value) * ratio
        if key in _RATIO_CLAMP_FIELDS:
            wobbled = min(1.0, max(0.0, wobbled))
        result[key] = _round(wobbled, 4)
    return result


def _object_records(base: Any, bucket_list: list[Any], seed_scope: str) -> list[dict[str, Any]]:
    """每台设备一条记录（对象级观测）。"""
    devices = _devices(base)
    hours = _window_hours(bucket_list)
    records: list[dict[str, Any]] = []
    for index, device in enumerate(devices):
        device_id = str(device.get("deviceId") or f"device-{index + 1}")
        name = str(device.get("deviceName") or f"设备{index + 1}")
        energy = _number(device.get("energyKwh")) or 0.0
        seed = f"{seed_scope}|obj|{device_id}"
        record: dict[str, Any] = {
            "objectId": device_id,
            "label": name,
            "deviceType": str(device.get("deviceType") or ""),
            "energyKwh": _round(energy, 3),
            "powerKw": _round(energy / max(hours, 1e-6), 3),
            "costYuan": _round(energy * _ELECTRICITY_PRICE_PER_KWH, 2),
        }
        record.update(_derived_fields(seed))
        records.append(record)
    return records


def _time_records(
    bucket_list: list[Any], seed_scope: str, grain: str
) -> list[dict[str, Any]]:
    """每个时间桶一条记录（时段级观测）。"""
    labels = _time_labels(bucket_list, grain)
    fallback_hours = _window_hours(bucket_list)
    # 窗口级派生量：各时段围绕它小幅波动（不是各时段独立乱跳）。
    window_values = _derived_fields(f"{seed_scope}|window")
    records: list[dict[str, Any]] = []
    for index, bucket in enumerate(bucket_list):
        key = _bucket_key(bucket, index)
        energy = _number(getattr(bucket, "energy", None)) or 0.0
        hours = _bucket_hours(bucket, fallback_hours)
        seed = f"{seed_scope}|time|{key}"
        record: dict[str, Any] = {
            "objectId": f"bucket:{key}",
            "label": labels[index] if index < len(labels) else key,
            "bucketKey": key,
            "hours": hours,
            "energyKwh": _round(energy, 3),
            "powerKw": _round(energy / max(hours, 1e-6), 3),
            "costYuan": _round(energy * _ELECTRICITY_PRICE_PER_KWH, 2),
        }
        record.update(_smoothed_derived_fields(window_values, seed))
        records.append(record)
    return records


def _observation_records(
    objects: list[dict[str, Any]], times: list[dict[str, Any]], seed_scope: str
) -> list[dict[str, Any]]:
    """设备 × 时段的观测（分布图要样本量）。

    能耗**按设备占比分摊到时段**：同一时段里所有设备的值加起来正好是
    那个时段的能耗，同一台设备跨时段加起来正好是它的能耗 —— 口径与
    ``base`` / ``buckets`` 一致，不是凭空捏的数。
    """
    records: list[dict[str, Any]] = []
    if not objects or not times:
        return records
    total = sum(float(item.get("energyKwh") or 0.0) for item in objects)
    for obj in objects:
        obj_energy = float(obj.get("energyKwh") or 0.0)
        share = obj_energy / total if total > 0 else 1.0 / len(objects)
        for time_row in times:
            key = f"{obj['objectId']}|{time_row.get('bucketKey')}"
            seed = f"{seed_scope}|obs|{key}"
            energy = float(time_row.get("energyKwh") or 0.0) * share
            hours = float(time_row.get("hours") or 1.0)
            record: dict[str, Any] = {
                "objectId": str(obj.get("objectId") or ""),
                "label": str(obj.get("label") or ""),
                "category": str(obj.get("label") or ""),
                "bucketKey": str(time_row.get("bucketKey") or ""),
                "energyKwh": _round(energy, 4),
                "powerKw": _round(energy / max(hours, 1e-6), 4),
                "costYuan": _round(energy * _ELECTRICITY_PRICE_PER_KWH, 4),
            }
            for key_name, value in _derived_fields(seed).items():
                # 派生量在对象级已经有值，这里按观测点做一次确定性抖动。
                record[key_name] = _round(
                    float(obj.get(key_name) or value) * (0.9 + 0.2 * _stable_ratio(f"jit|{seed}|{key_name}")),
                    4,
                )
            records.append(record)
    return records


# --------------------------------------------------------------------------
# 四、通道解析
# --------------------------------------------------------------------------


class _Binding:
    """一个通道的绑定结果。"""

    __slots__ = ("channel", "declared", "effective", "source")

    def __init__(self, channel: str, declared: str, effective: str, source: str) -> None:
        self.channel = channel
        self.declared = declared
        self.effective = effective
        self.source = source


def _resolve_channels(
    chart_kind: str, component: dict[str, Any]
) -> tuple[dict[str, _Binding], list[dict[str, str]]]:
    """按契约解析通道 → 字段，并如实记录「取不到」的情况。

    规则（契约 ``channelRoles`` / ``defaultChannels``）：

    * 声明了字段且该字段在模拟数据里**有登记** → 用它（``source=declared``）；
    * 声明了字段但取不到 / 没声明 / 声明为空 → 用契约的默认字段
      （``source=default``），并写一条诊断 —— **不用别的量冒充那个字段**。
    """
    entry = EXTENDED_CHART_KINDS[chart_kind]
    roles: dict[str, str] = dict(entry.get("channelRoles") or {})
    defaults: dict[str, str] = dict(entry.get("defaultChannels") or {})

    declared_map: dict[str, str] = {}
    for item in component.get("encodings") or []:
        if not isinstance(item, dict):
            continue
        channel = str(item.get("channel") or "").strip().upper()
        if channel:
            declared_map[channel] = str(item.get("fieldRef") or "").strip()

    bindings: dict[str, _Binding] = {}
    diagnostics: list[dict[str, str]] = []
    for channel, role in roles.items():
        default_field = str(defaults.get(channel) or "").strip()
        declared_field = declared_map.get(channel, "")
        if declared_field and _field_available(declared_field, role):
            bindings[channel] = _Binding(channel, declared_field, declared_field, "declared")
            continue
        if declared_field:
            diagnostics.append(
                {
                    "level": "warning",
                    "message": (
                        f"通道 {channel} 绑定的字段「{declared_field}」在当前模拟数据里没有登记，"
                        f"已改用登记处默认字段「{default_field or '（无）'}」出数。"
                    ),
                }
            )
        elif channel in declared_map:
            diagnostics.append(
                {
                    "level": "warning",
                    "message": (
                        f"通道 {channel} 声明了字段但字段为空，"
                        f"已改用登记处默认字段「{default_field or '（无）'}」出数。"
                    ),
                }
            )
        else:
            diagnostics.append(
                {
                    "level": "info",
                    "message": (
                        f"通道 {channel} 未声明字段，"
                        f"已按登记处默认字段「{default_field or '（无）'}」出数。"
                    ),
                }
            )
        bindings[channel] = _Binding(channel, declared_field, default_field, "default")
    return bindings, diagnostics


def _field_available(field: str, role: str) -> bool:
    """这个字段在模拟数据里**有没有**可用的取值。"""
    field = str(field or "").strip()
    if not field:
        return False
    if role == "numeric":
        return field in _NUMERIC_FIELDS
    # dimension / category：只认分类字段（数值通道不冒充分类）。
    return field in _DIMENSION_FIELDS


def _field_value(record: dict[str, Any], field: str) -> float | None:
    """记录上某个数值字段的取值（取不到就是 ``None``，不填 0）。"""
    if field not in _NUMERIC_FIELDS:
        return None
    return _number(record.get(field))


def _axis_title(field: str) -> str:
    label, unit = _NUMERIC_FIELDS.get(field, (field, ""))
    return f"{label}（{unit}）" if unit else label


def _unit_of(field: str) -> str:
    return _NUMERIC_FIELDS.get(field, ("", ""))[1]


# --------------------------------------------------------------------------
# 五、载荷构造
# --------------------------------------------------------------------------


class _Build:
    """一次造数的上下文（载荷构造器之间的共享输入）。"""

    __slots__ = (
        "region",
        "component",
        "chart_kind",
        "bindings",
        "diagnostics",
        "metrics",
        "objects",
        "times",
        "observations",
        "seed_scope",
        "grain",
    )

    def __init__(self, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)

    def field(self, channel: str) -> str:
        binding = self.bindings.get(channel)
        return binding.effective if binding else ""

    def visible_metrics(self) -> list[dict[str, Any]]:
        """占位模式的指标**不产生数据**。"""
        result: list[dict[str, Any]] = []
        for item in self.metrics or []:
            if not isinstance(item, dict):
                continue
            if item.get("placeholderOnly"):
                continue
            result.append(item)
        return result


def _series_field_for_metric(metric_kind: str, declared: str) -> str:
    """一条指标系列用哪个数值字段出数。"""
    if declared in _NUMERIC_FIELDS:
        return declared
    return _METRIC_KIND_FIELDS.get(str(metric_kind or "").lower(), "metricValue")


def _build_stacked_area(b: _Build) -> dict[str, Any]:
    """堆叠面积：与 AREA 同构，只是各系列**堆在一起**。"""
    x_field = b.field("X")
    y_field = b.field("Y")
    use_objects = x_field in ("deviceName", "deviceType", "roomName")
    rows = b.objects if use_objects else b.times
    labels = [str(row.get("label") or "") for row in rows]

    metrics = b.visible_metrics()
    if not metrics:
        metrics = [{"kind": "energy", "metricKey": "energyKwh", "label": "耗电量"}]

    series: list[dict[str, Any]] = []
    for metric in metrics:
        field = _series_field_for_metric(str(metric.get("kind") or ""), y_field)
        values: list[float | None] = []
        for row in rows:
            value = _field_value(row, field)
            values.append(None if value is None else _round(value, 3))
        series.append(
            {
                "metricKey": str(metric.get("metricKey") or field),
                "label": str(metric.get("label") or _NUMERIC_FIELDS.get(field, (field, ""))[0]),
                "kind": str(metric.get("kind") or ""),
                "unit": _unit_of(field),
                "yField": field,
                "yValues": values,
            }
        )

    # 多条系列落在**同一个数值字段**上时（模型给同一指标配了两条系列），
    # 堆叠合计会变成该字段合计的 N 倍 —— 那就不是这个字段的耗电量了。
    # 这里按系列数**等分**该字段的值：合计回到该字段的合计，图例仍可区分
    # 每条系列，不编新数（分摊规则写进诊断，出数可核对）。
    shared_fields: dict[str, int] = {}
    for item in series:
        shared_fields[str(item["yField"])] = shared_fields.get(str(item["yField"]), 0) + 1
    for item in series:
        count = shared_fields.get(str(item["yField"]), 1)
        if count <= 1:
            continue
        item["yValues"] = [
            None if value is None else _round(float(value) / count, 3)
            for value in item["yValues"]
        ]
    duplicated = sorted(field for field, count in shared_fields.items() if count > 1)
    if duplicated:
        b.diagnostics.append(
            {
                "level": "info",
                "message": (
                    f"多条系列绑定了同一数值字段（{'、'.join(duplicated)}），"
                    "已按系列数等分摊，保证堆叠合计等于该字段合计。"
                ),
            }
        )

    totals: list[float] = []
    for index in range(len(rows)):
        total = 0.0
        for item in series:
            value = item["yValues"][index] if index < len(item["yValues"]) else None
            if value is not None:
                total += value
        totals.append(_round(total, 3))

    unit = series[0]["unit"] if series else ""
    return {
        "chartKind": "STACKED_AREA",
        "grain": b.grain,
        "xLabels": labels,
        "yValues": totals,
        "series": series,
        "unit": unit,
        "axes": {
            "x": {"title": "时间" if not use_objects else "对象", "type": "category"},
            "y": {"title": _axis_title(y_field or "energyKwh"), "type": "value"},
        },
        "legend": True,
        "seriesColors": {},
        "tooltipFields": [],
        "dataSource": "simulated",
        "simulated": True,
    }


def _build_scatter(b: _Build) -> dict[str, Any]:
    """散点：x/y **都是数值**。"""
    x_field = b.field("X")
    y_field = b.field("Y")
    points: list[dict[str, Any]] = []
    for row in b.objects:
        x_value = _field_value(row, x_field)
        y_value = _field_value(row, y_field)
        if x_value is None or y_value is None:
            continue
        points.append(
            {
                "x": _round(x_value, 4),
                "y": _round(y_value, 4),
                "label": str(row.get("label") or ""),
                "objectId": str(row.get("objectId") or ""),
            }
        )
    return {
        "chartKind": "SCATTER",
        "points": points,
        "xField": x_field,
        "yField": y_field,
        "xAxisTitle": _axis_title(x_field),
        "yAxisTitle": _axis_title(y_field),
        "unit": _unit_of(y_field),
        "dataSource": "simulated",
        "simulated": True,
    }


def _build_bubble(b: _Build) -> dict[str, Any]:
    """气泡：x/y 之外还有**第三个数值通道**（大小）。"""
    x_field = b.field("X")
    y_field = b.field("Y")
    size_field = b.field("SIZE")
    points: list[dict[str, Any]] = []
    for row in b.objects:
        x_value = _field_value(row, x_field)
        y_value = _field_value(row, y_field)
        size_value = _field_value(row, size_field)
        if x_value is None or y_value is None or size_value is None:
            continue
        points.append(
            {
                "x": _round(x_value, 4),
                "y": _round(y_value, 4),
                "size": _round(size_value, 4),
                "label": str(row.get("label") or ""),
                "objectId": str(row.get("objectId") or ""),
            }
        )
    return {
        "chartKind": "BUBBLE",
        "points": points,
        "xField": x_field,
        "yField": y_field,
        "sizeField": size_field,
        "xAxisTitle": _axis_title(x_field),
        "yAxisTitle": _axis_title(y_field),
        "sizeAxisTitle": _axis_title(size_field),
        "unit": _unit_of(y_field),
        "dataSource": "simulated",
        "simulated": True,
    }


def _build_histogram(b: _Build) -> dict[str, Any]:
    """直方：桶边界**明确给出**、桶宽一致、``total == sum(count)``。"""
    field = b.field("Y")
    values: list[float] = []
    for row in b.observations:
        value = _field_value(row, field)
        if value is not None:
            values.append(value)
    if not values:
        for row in b.times:
            value = _field_value(row, field)
            if value is not None:
                values.append(value)

    buckets = _histogram_buckets(values)
    return {
        "chartKind": "HISTOGRAM",
        "buckets": buckets,
        "total": len(values),
        "unit": _unit_of(field),
        "valueField": field,
        "dataSource": "simulated",
        "simulated": True,
    }


def _histogram_buckets(values: list[float]) -> list[dict[str, Any]]:
    """等宽分桶（桶边界写清楚，宽度一致）。"""
    if not values:
        return []
    low = min(values)
    high = max(values)
    if high <= low:
        high = low + 1.0
    count = max(3, min(10, int(round(math.sqrt(len(values))))))
    # 边界按**同一个**低边与同一个桶宽推出来 —— 桶宽严格一致，首尾相接。
    base = round(low, 4)
    width = round((high - low) / count, 4)
    buckets = [
        {
            "index": index,
            "lower": round(base + index * width, 4),
            "upper": round(base + (index + 1) * width, 4),
            "label": f"{round(base + index * width, 2)}–{round(base + (index + 1) * width, 2)}",
            "count": 0,
        }
        for index in range(count)
    ]
    for value in values:
        position = int((value - base) / width) if width > 0 else 0
        if position >= count:
            position = count - 1
        if position < 0:
            position = 0
        buckets[position]["count"] += 1
    return buckets


def _box_stats(values: list[float]) -> dict[str, Any]:
    """一组数的五数概括（有序）+ 须 + 离群点。

    契约要求 ``lowerWhisker <= min`` 且 ``upperWhisker >= max`` ——
    所以须**盖住极值**；1.5×IQR 的离群点仍按经典口径单独列出来，
    经典须（fence）另存 ``lowerFence`` / ``upperFence``。
    """
    if not values:
        return {
            "min": 0.0, "q1": 0.0, "median": 0.0, "q3": 0.0, "max": 0.0,
            "lowerWhisker": 0.0, "upperWhisker": 0.0, "outliers": [], "count": 0,
        }
    ordered = sorted(values)
    q1 = _percentile(ordered, 0.25)
    median = _percentile(ordered, 0.5)
    q3 = _percentile(ordered, 0.75)
    iqr = q3 - q1
    lower_fence = q1 - 1.5 * iqr
    upper_fence = q3 + 1.5 * iqr
    outliers = [value for value in ordered if value < lower_fence or value > upper_fence]
    return {
        "min": _round(ordered[0], 4),
        "q1": _round(q1, 4),
        "median": _round(median, 4),
        "q3": _round(q3, 4),
        "max": _round(ordered[-1], 4),
        "lowerWhisker": _round(ordered[0], 4),
        "upperWhisker": _round(ordered[-1], 4),
        "lowerFence": _round(lower_fence, 4),
        "upperFence": _round(upper_fence, 4),
        "outliers": [_round(value, 4) for value in outliers],
        "count": len(ordered),
    }


def _build_boxplot(b: _Build) -> dict[str, Any]:
    """箱线：每个分类一箱，五数**有序**。"""
    field = b.field("Y")
    x_field = b.field("X") or "deviceName"

    groups: list[tuple[str, list[float]]] = []
    if x_field in ("deviceName", "deviceType"):
        for row in b.objects:
            values = []
            for observation in b.observations:
                if observation.get("objectId") != row.get("objectId"):
                    continue
                value = _field_value(observation, field)
                if value is not None:
                    values.append(value)
            if values:
                groups.append((str(row.get("label") or ""), values))
    if not groups:
        values = []
        for observation in b.observations:
            value = _field_value(observation, field)
            if value is not None:
                values.append(value)
        if not values:
            for row in b.times:
                value = _field_value(row, field)
                if value is not None:
                    values.append(value)
        groups = [("全部对象", values)] if values else []

    boxes: list[dict[str, Any]] = []
    for category, values in groups:
        stats = _box_stats(values)
        boxes.append(
            {
                "category": category,
                "label": category,
                "min": stats["min"],
                "q1": stats["q1"],
                "median": stats["median"],
                "q3": stats["q3"],
                "max": stats["max"],
                "lowerWhisker": stats["lowerWhisker"],
                "upperWhisker": stats["upperWhisker"],
                "lowerFence": stats["lowerFence"],
                "upperFence": stats["upperFence"],
                "outliers": stats["outliers"],
                "count": stats["count"],
            }
        )
    return {
        "chartKind": "BOXPLOT",
        "boxes": boxes,
        "categories": [item["category"] for item in boxes],
        "unit": _unit_of(field),
        "valueField": field,
        "dataSource": "simulated",
        "simulated": True,
    }


def _build_heatmap(b: _Build) -> dict[str, Any]:
    """热力：设备 × 时段；**缺失组合是 null，不是 0**。"""
    field = b.field("COLOR")
    x_field = b.field("X")
    y_field = b.field("Y")

    if x_field not in ("timeSlot", "timestamp"):
        b.diagnostics.append(
            {
                "level": "warning",
                "message": (
                    f"热力图的横轴分类字段「{x_field or '（空）'}」在模拟数据里没有登记，"
                    "已改用登记处默认的「timeSlot」时段切分。"
                ),
            }
        )
        x_field = "timeSlot"
    if y_field not in ("deviceName", "deviceType"):
        b.diagnostics.append(
            {
                "level": "warning",
                "message": (
                    f"热力图的纵轴分类字段「{y_field or '（空）'}」在模拟数据里没有登记，"
                    "已改用登记处默认的「deviceName」设备维度。"
                ),
            }
        )
        y_field = "deviceName"

    x_labels = list(_HEATMAP_SLOTS)
    y_labels = [str(row.get("label") or "") for row in b.objects]

    slot_weights = {
        slot: _round(0.6 + 0.8 * _stable_ratio(f"slot|{b.seed_scope}|{slot}"), 4)
        for slot in x_labels
    }
    weight_total = sum(slot_weights.values()) or 1.0

    cells: list[dict[str, Any]] = []
    missing_count = 0
    for row_index, row in enumerate(b.objects):
        energy = float(row.get("energyKwh") or 0.0)
        for slot_index, slot in enumerate(x_labels):
            seed = f"{b.seed_scope}|cell|{row.get('objectId')}|{slot}"
            missing = _stable_ratio(f"missing|{seed}") < 0.12
            value: float | None = None
            if not missing:
                value = _round(energy * slot_weights[slot] / weight_total, 4)
            if missing:
                missing_count += 1
            cells.append(
                {
                    "x": slot_index,
                    "y": row_index,
                    "value": value,
                    "xLabel": slot,
                    "yLabel": str(row.get("label") or ""),
                }
            )
    if missing_count == 0 and cells:
        # 保证「缺失」这个状态**真的出现过**（否则图上看不出缺失长什么样）。
        cells[-1]["value"] = None
        missing_count = 1

    present = [cell["value"] for cell in cells if cell["value"] is not None]
    return {
        "chartKind": "HEATMAP",
        "cells": cells,
        "xLabels": x_labels,
        "yLabels": y_labels,
        "minimum": _round(min(present), 4) if present else 0.0,
        "maximum": _round(max(present), 4) if present else 0.0,
        "unit": _unit_of(field),
        "valueField": field,
        "missingCells": missing_count,
        "dataSource": "simulated",
        "simulated": True,
    }


def _build_radar(b: _Build) -> dict[str, Any]:
    """雷达：每个系列的取值长度**必须等于指标数**（不串维度）。"""
    field = b.field("Y")
    order = [field] if field in _RADAR_FIELDS else []
    order += [item for item in _RADAR_FIELDS if item not in order]

    rows = b.objects[:_RADAR_MAX_SERIES]
    if len(b.objects) > _RADAR_MAX_SERIES:
        b.diagnostics.append(
            {
                "level": "info",
                "message": (
                    f"雷达图最多画 {_RADAR_MAX_SERIES} 个系列，"
                    f"本区域共 {len(b.objects)} 台设备，超出的未画。"
                ),
            }
        )
    if not rows:
        rows = [{"label": "本期", "objectId": "period"}]
        for key, value in _derived_fields(f"{b.seed_scope}|radar|period").items():
            rows[0][key] = value
        rows[0]["energyKwh"] = _round(sum(float(r.get("energyKwh") or 0.0) for r in b.times), 3)
        rows[0]["powerKw"] = _round(
            sum(float(r.get("powerKw") or 0.0) for r in b.times), 3
        )

    indicators: list[dict[str, Any]] = []
    scaled_by_field: dict[str, list[float | None]] = {}
    for name in order:
        values = [
            _field_value(row, name)
            for row in rows
        ]
        present = [value for value in values if value is not None]
        if name in _RATIO_FIELDS:
            # 比率维度按**百分比**出数（0.63 → 63.0，轴 0–100）：
            # 轴名带「%」而值是 0–1 的话，轴上读出来是 0.6%，那是错的。
            scaled = [
                None if value is None else _round(float(value) * 100.0, 4)
                for value in values
            ]
            maximum = 100.0
        else:
            scaled = [None if value is None else _round(float(value), 4) for value in values]
            maximum = _nice_ceiling(max(present)) if present else 1.0
        scaled_by_field[name] = scaled
        indicators.append(
            {
                "name": _axis_title(name),
                "min": 0.0,
                "max": _round(maximum, 4),
                "field": name,
            }
        )

    series: list[dict[str, Any]] = []
    for row_index, row in enumerate(rows):
        values = []
        for name in order:
            column = scaled_by_field.get(name) or []
            value = column[row_index] if row_index < len(column) else None
            values.append(value if value is not None else 0.0)
        series.append(
            {
                "name": str(row.get("label") or ""),
                "values": values,
                "objectId": str(row.get("objectId") or ""),
            }
        )

    return {
        "chartKind": "RADAR",
        "indicators": indicators,
        "series": series,
        "unit": _unit_of(field),
        "dataSource": "simulated",
        "simulated": True,
    }


def _build_gauge(b: _Build) -> dict[str, Any]:
    """仪表：比率按**百分比**显示（0.85 → 85%），上下界写清楚。

    取数**只用一个来源**：时段级记录（= 窗口口径）优先，没有时段
    （横轴是对象）才用对象级。两边一起算会把同一个窗口的量算两遍
    —— 对象是窗口合计，时段也是窗口合计。
    """
    field = b.field("Y")
    source_rows = b.times or b.objects
    values = [
        value
        for value in (_field_value(row, field) for row in source_rows)
        if value is not None
    ]
    percent_display = field in _RATIO_FIELDS
    if percent_display:
        value = sum(values) / len(values) if values else 0.0
        minimum, maximum = 0.0, 1.0
    else:
        if field in _ADDITIVE_FIELDS:
            value = sum(values)
        else:
            value = sum(values) / len(values) if values else 0.0
        minimum = 0.0
        maximum = _nice_ceiling(value) if value > 0 else 1.0
    if maximum <= minimum:
        maximum = minimum + 1.0
    return {
        "chartKind": "GAUGE",
        "value": _round(value, 4),
        "minimum": _round(minimum, 4),
        "maximum": _round(maximum, 4),
        "unit": "%" if percent_display else _unit_of(field),
        "percentDisplay": percent_display,
        "label": _axis_title(field),
        "dataSource": "simulated",
        "simulated": True,
    }


def _build_waterfall(b: _Build) -> dict[str, Any]:
    """瀑布：累计自洽，``TOTAL`` 项**不参与**累计。"""
    field = b.field("Y")
    rows = b.times or b.objects
    values: list[tuple[str, float]] = []
    for row in rows:
        value = _field_value(row, field)
        if value is not None:
            values.append((str(row.get("label") or ""), value))

    steps: list[dict[str, Any]] = []
    start_value = 0.0
    end_value = 0.0
    if values:
        start_value = _round(values[0][1], 4)
        cumulative = start_value
        steps.append(
            {
                "label": values[0][0] or "期初",
                "role": "START",
                "value": start_value,
                "cumulative": cumulative,
            }
        )
        for label, value in values[1:]:
            cumulative = _round(cumulative + value, 4)
            steps.append(
                {
                    "label": label,
                    "role": "CHANGE",
                    "value": _round(value, 4),
                    "cumulative": cumulative,
                }
            )
        end_value = cumulative
        steps.append(
            {
                "label": "合计",
                "role": "TOTAL",
                "value": end_value,
                "cumulative": end_value,
            }
        )
    return {
        "chartKind": "WATERFALL",
        "steps": steps,
        "startValue": start_value,
        "endValue": end_value,
        "unit": _unit_of(field),
        "dataSource": "simulated",
        "simulated": True,
    }


def _build_combo(b: _Build) -> dict[str, Any]:
    """组合：柱系列（kWh）与线系列（%）**单位不同、轴不同**。"""
    field = b.field("Y")
    x_field = b.field("X")
    use_objects = x_field in ("deviceName", "deviceType", "roomName")
    rows = b.objects if use_objects else b.times
    categories = [str(row.get("label") or "") for row in rows]

    # 柱系列：绝对量（kWh / 元 / kW）；线系列：比率（%）。
    if field in _RATIO_FIELDS:
        bar_field = "energyKwh"
        line_field = field
    elif field in _NUMERIC_FIELDS:
        bar_field = field
        line_field = "onlineRate"
    else:
        bar_field = "energyKwh"
        line_field = "onlineRate"

    bar_values = [
        _round(value, 4) if (value := _field_value(row, bar_field)) is not None else None
        for row in rows
    ]
    line_values = [
        _round(value, 4) if (value := _field_value(row, line_field)) is not None else None
        for row in rows
    ]

    bar_unit = _unit_of(bar_field) or "kWh"
    line_unit = "%" if line_field in _RATIO_FIELDS else _unit_of(line_field)
    if line_field in _RATIO_FIELDS:
        # 副轴是**百分比**：0.63 要显示成 63（单位写着 %，值却是 0.63
        # 的话轴上读出来是 0.63%，那不是百分比轴）。
        # 这里只做**单位换算**（比率 → 百分数），不换口径、不改来源。
        line_values = [
            None if value is None else _round(float(value) * 100.0, 4)
            for value in line_values
        ]
    return {
        "chartKind": "COMBO",
        "categories": categories,
        "barSeries": [
            {
                "name": _axis_title(bar_field),
                "values": bar_values,
                "unit": bar_unit,
                "axisIndex": 0,
                "field": bar_field,
            }
        ],
        "lineSeries": [
            {
                "name": _axis_title(line_field),
                "values": line_values,
                "unit": line_unit,
                "axisIndex": 1,
                "field": line_field,
            }
        ],
        "axes": {
            "x": {"title": "时间" if not use_objects else "对象", "type": "category"},
            "y0": {"title": _axis_title(bar_field), "type": "value", "unit": bar_unit},
            "y1": {"title": _axis_title(line_field), "type": "value", "unit": line_unit},
        },
        "unit": bar_unit,
        "dataSource": "simulated",
        "simulated": True,
    }


#: 图型 → 载荷构造器。
_BUILDERS = {
    "STACKED_AREA": _build_stacked_area,
    "SCATTER": _build_scatter,
    "BUBBLE": _build_bubble,
    "HISTOGRAM": _build_histogram,
    "BOXPLOT": _build_boxplot,
    "HEATMAP": _build_heatmap,
    "RADAR": _build_radar,
    "GAUGE": _build_gauge,
    "WATERFALL": _build_waterfall,
    "COMBO": _build_combo,
}


# --------------------------------------------------------------------------
# 六、主入口
# --------------------------------------------------------------------------


def build_extended_chart_payload(
    region: dict[str, Any],
    *,
    metrics: list[dict[str, Any]],
    base: Any,
    buckets: list[Any],
    ctx: Any,
    seed_scope: str,
    fine_buckets: list[Any] | None = None,
) -> dict[str, Any]:
    """按契约生成第七批新图型的载荷。

    调用方：``simulated_data_service._chart_payload``（发现是新增图型就交给
    本函数，不再拿折线载荷冒充）。

    参数与 ``_chart_payload`` 对齐：``base`` / ``buckets`` / ``ctx`` 是模拟
    数据底座（鸭子类型），``seed_scope`` 是**区域级种子材料** ——
    同一份定义 + 同一个种子 → 同一个载荷。

    ``fine_buckets``：**底座原生分辨率（小时）**的桶。只有需要多个时间
    点的图型（堆叠面积 / 组合 / 瀑布 / 箱线 / 直方）用它，且只在声明粒度
    在本窗口里**不足 3 个桶**时才用 —— 那样图型才成图（时间轴有多个点、
    箱线每类有多个样本），而不是一根柱子。生效粒度随之写进载荷，
    **载荷与画面必须一致**。
    """
    region = region if isinstance(region, dict) else {}
    component = region.get("component") if isinstance(region.get("component"), dict) else {}
    chart_kind = str(component.get("chartKind") or "").strip().upper()
    entry = EXTENDED_CHART_KINDS.get(chart_kind)
    if not entry:
        raise ValueError(f"不是第七批的图型：{chart_kind!r}")

    bindings, diagnostics = _resolve_channels(chart_kind, component)
    bucket_list = _bucket_list(buckets)
    grain = _grain_of(region, ctx)
    fine_list = _bucket_list(fine_buckets)
    if (
        fine_list
        and chart_kind in TIME_POINT_CHART_KINDS
        and len(bucket_list) < MIN_TIME_POINTS
    ):
        bucket_list = fine_list
        grain = "HOUR"
        diagnostics.append(
            {
                "level": "info",
                "message": (
                    f"声明粒度在本窗口只有 {len(buckets)} 个桶，不足以成图；"
                    "已改用底座原生小时分辨率出数，合计与声明粒度一致。"
                ),
            }
        )
    objects = _object_records(base, bucket_list, seed_scope)
    times = _time_records(bucket_list, seed_scope, grain)
    observations = _observation_records(objects, times, seed_scope)

    build = _Build(
        region=region,
        component=component,
        chart_kind=chart_kind,
        bindings=bindings,
        diagnostics=diagnostics,
        metrics=list(metrics or []),
        objects=objects,
        times=times,
        observations=observations,
        seed_scope=str(seed_scope or ""),
        grain=grain,
    )
    payload = _BUILDERS[chart_kind](build)

    # 契约字段**一个都不能少**（少一个就是违约）。
    missing = [
        field for field in entry["payloadFields"] if field not in payload
    ]
    if missing:
        raise ValueError(
            f"{chart_kind} 的载荷缺少契约字段：{'、'.join(missing)}"
        )

    payload["channelBindings"] = {
        channel: {
            "declared": binding.declared,
            "effective": binding.effective,
            "source": binding.source,
        }
        for channel, binding in bindings.items()
    }
    payload["diagnostics"] = list(build.diagnostics)
    # 生效粒度随载荷带出去（**载荷与画面必须一致**）：用了底座小时
    # 分辨率就写 HOUR —— 统计口径行显示的粒度就是图上真实的分辨率。
    if grain != _grain_of(region, ctx):
        payload["grain"] = grain
    # 定义里的系列配色（``component.seriesColors``，按**指标稳定键**存）随载荷
    # 下发 —— 同时把**显示名**也映射成键，前端按系列名/指标键都能取到。
    # 不带这一层的话，定义里的配色到不了画布（combo 会一直用默认蓝橙）。
    payload["seriesColors"] = _component_series_colors(region, component, metrics)
    return payload


def _component_series_colors(
    region: Mapping[str, Any],
    component: Mapping[str, Any],
    metrics: list[dict[str, Any]],
) -> dict[str, str]:
    """把 ``component.seriesColors``（指标稳定键 → 颜色）展开成双键颜色表。

    输出的键同时含**指标稳定键**与**系列显示名**（``label``）—— 前端
    系列有 ``metricKey`` 的按键取，只有名字的（combo 的柱/线）按显示名取。
    指标键 → 显示名的映射优先读 **templateBinding.previewSpec.metrics**
    （方案定稿时留在区域上的权威清单），调用方传入的 ``metrics`` 作补充。
    颜色值非法（空串）就跳过，不猜。
    """
    raw = component.get("seriesColors")
    if not isinstance(raw, Mapping):
        return {}
    label_of: dict[str, str] = {}
    sources: list[Any] = [
        ((region.get("templateBinding") or {}).get("previewSpec") or {}).get("metrics")
        if isinstance(region.get("templateBinding"), Mapping) else None,
        metrics,
        component.get("metrics"),
    ]
    for source in sources:
        for item in source or []:
            if isinstance(item, Mapping):
                key = str(item.get("metricKey") or "").strip()
                label = str(item.get("label") or "").strip()
                if key and label:
                    label_of.setdefault(key, label)
    out: dict[str, str] = {}
    for key, value in raw.items():
        key_text = str(key or "").strip()
        color = str(value or "").strip()
        if not key_text or not color:
            continue
        out[key_text] = color
        label = label_of.get(key_text)
        if label:
            out[label] = color
    return out


__all__ = [
    "build_extended_chart_payload",
]
