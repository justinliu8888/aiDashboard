"""第七批 · T1：十种新增图型的**载荷契约**。

测的是 ``app.services.extended_chart_payload_service.build_extended_chart_payload``
生成的载荷 —— 与前端渲染同一份契约（``extended_contract``）。

断言口径（和实现里的口径一一对应）：

* **载荷契约**：每种图型的载荷必须含契约 ``payloadFields`` 里的**每一个**键
  —— 少一个就是违约（前端按这些键读，缺了就画不出来）；
* **直方图**：桶边界递增、等宽，``sum(count) == total``；
* **箱线图**：五数**有序**（``min<=q1<=median<=q3<=max``），须不越界
  （``lowerWhisker<=min``、``upperWhisker>=max``）；
* **热力图**：存在 ``value: null`` 的缺失格 —— 缺失**不是 0**；
* **雷达图**：``series[].values`` 长度 == ``indicators`` 长度（不串维度）；
* **仪表图**``value`` 在 ``[minimum, maximum]`` 内；
* **瀑布图**：``cumulative`` 自洽（累计 = 之前累计 + 本项 value），
  ``TOTAL`` 项**不重复累计**，``endValue`` 与最后累计一致；
* **组合图**：``barSeries`` 与 ``lineSeries`` **单位不同、轴归属不同**；
* **确定性**：同输入两次调用载荷相同；
* **通道缺失**：有 ``diagnostics``，**不编造数值**。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.services.extended_chart_payload_service import (  # noqa: E402
    build_extended_chart_payload,
)
from app.services.extended_contract import EXTENDED_CHART_KINDS  # noqa: E402


# --------------------------------------------------------------------------
# 夹具（模拟数据底座的最小替身）
# --------------------------------------------------------------------------


@dataclass
class _Bucket:
    start: datetime
    end: datetime
    hours: float
    energy: float


@dataclass
class _Base:
    total_kwh: float
    devices: list[dict[str, Any]]
    window_label: str
    scale: float = 1.0


@dataclass
class _Ctx:
    timezone: str = "Asia/Shanghai"
    grain: str = "HOUR"
    days: list[Any] = field(default_factory=list)


_TZ = timezone(timedelta(hours=8))
_START = datetime(2026, 11, 10, 0, 0, tzinfo=_TZ)


def _base() -> _Base:
    return _Base(
        total_kwh=642.6,
        window_label="2026-11-10",
        devices=[
            {"deviceId": "crac_01", "deviceName": "CRAC-01 空调", "energyKwh": 320.4, "deviceType": "CRAC"},
            {"deviceId": "crac_02", "deviceName": "CRAC-02 空调", "energyKwh": 210.8, "deviceType": "CRAC"},
            {"deviceId": "ups_01", "deviceName": "UPS-01 不间断", "energyKwh": 111.4, "deviceType": "UPS"},
        ],
    )


def _buckets(count: int = 8) -> list[_Bucket]:
    buckets: list[_Bucket] = []
    for index in range(count):
        start = _START + timedelta(hours=index)
        buckets.append(
            _Bucket(
                start=start,
                end=start + timedelta(hours=1),
                hours=1.0,
                energy=round(60.0 + 12.5 * index, 2),
            )
        )
    return buckets


def _metrics() -> list[dict[str, Any]]:
    return [
        {"kind": "energy", "metricKey": "energyKwh", "label": "耗电量"},
        {"kind": "power", "metricKey": "powerKw", "label": "功率"},
    ]


def _region(chart_kind: str, encodings: list[dict[str, str]] | None = None) -> dict[str, Any]:
    component: dict[str, Any] = {"chartKind": chart_kind}
    if encodings is not None:
        component["encodings"] = encodings
    return {
        "id": f"region-{chart_kind.lower()}",
        "name": f"{chart_kind} 区域",
        "role": "TREND",
        "component": component,
    }


def _payload(
    chart_kind: str,
    encodings: list[dict[str, str]] | None = None,
    *,
    seed_scope: str = "seed-A",
) -> dict[str, Any]:
    return build_extended_chart_payload(
        _region(chart_kind, encodings),
        metrics=_metrics(),
        base=_base(),
        buckets=_buckets(),
        ctx=_Ctx(),
        seed_scope=seed_scope,
    )


_ALL_KINDS = list(EXTENDED_CHART_KINDS)


# --------------------------------------------------------------------------
# 一、载荷契约
# --------------------------------------------------------------------------


@pytest.mark.parametrize("chart_kind", _ALL_KINDS)
def test_payload_contains_every_contract_field(chart_kind: str) -> None:
    """每种图型的载荷必须含契约 ``payloadFields`` 里的每一个键。"""
    payload = _payload(chart_kind)
    missing = [
        field
        for field in EXTENDED_CHART_KINDS[chart_kind]["payloadFields"]
        if field not in payload
    ]
    assert not missing, f"{chart_kind} 缺字段：{missing}"


@pytest.mark.parametrize("chart_kind", _ALL_KINDS)
def test_payload_is_marked_as_simulated(chart_kind: str) -> None:
    """载荷必须自带 ``dataSource: simulated``。"""
    assert _payload(chart_kind)["dataSource"] == "simulated"


@pytest.mark.parametrize("chart_kind", _ALL_KINDS)
def test_payload_is_not_a_line_payload(chart_kind: str) -> None:
    """新图型**不许**退回「xLabels + yValues」那套折线载荷。

    折线载荷的特征是「有 xLabels + yValues，没有该图型自己的形状字段」。
    这里逐个图型断言它自己的形状字段确实在载荷里。
    """
    payload = _payload(chart_kind)
    shape_field = {
        "STACKED_AREA": "series",
        "SCATTER": "points",
        "BUBBLE": "points",
        "HISTOGRAM": "buckets",
        "BOXPLOT": "boxes",
        "HEATMAP": "cells",
        "RADAR": "indicators",
        "GAUGE": "value",
        "WATERFALL": "steps",
        "COMBO": "barSeries",
    }[chart_kind]
    assert shape_field in payload
    if chart_kind in ("SCATTER", "BUBBLE"):
        assert payload["points"] and "x" in payload["points"][0] and "y" in payload["points"][0]
    if chart_kind == "BUBBLE":
        assert "size" in payload["points"][0]
    if chart_kind in ("HISTOGRAM", "BOXPLOT", "HEATMAP", "WATERFALL", "RADAR"):
        assert payload[shape_field], f"{chart_kind} 的形状字段不能是空的"


# --------------------------------------------------------------------------
# 二、直方图
# --------------------------------------------------------------------------


def test_histogram_buckets_are_ordered_and_equal_width() -> None:
    """桶边界递增、桶宽一致。"""
    payload = _payload("HISTOGRAM")
    buckets = payload["buckets"]
    assert buckets, "直方图必须有桶"
    widths = []
    for index, bucket in enumerate(buckets):
        assert bucket["upper"] > bucket["lower"], f"第 {index} 桶的边界必须递增"
        assert "lower" in bucket and "upper" in bucket and "count" in bucket
        widths.append(round(bucket["upper"] - bucket["lower"], 6))
        if index:
            assert round(buckets[index - 1]["upper"], 6) == round(bucket["lower"], 6), (
                "桶必须首尾相接"
            )
    assert len(set(widths)) == 1, f"桶宽必须一致，实际 {widths}"


def test_histogram_total_equals_sum_of_counts() -> None:
    """``total == sum(count)``。"""
    payload = _payload("HISTOGRAM")
    counts = sum(int(bucket["count"]) for bucket in payload["buckets"])
    assert payload["total"] == counts


def test_histogram_counts_are_not_empty() -> None:
    """直方图要有样本（不是空图）。"""
    payload = _payload("HISTOGRAM")
    assert payload["total"] > 0


# --------------------------------------------------------------------------
# 三、箱线图
# --------------------------------------------------------------------------


def test_boxplot_five_numbers_are_ordered() -> None:
    """五数必须有序：``min<=q1<=median<=q3<=max``。"""
    payload = _payload("BOXPLOT")
    assert payload["boxes"], "箱线图必须有箱体"
    for box in payload["boxes"]:
        assert box["min"] <= box["q1"] <= box["median"] <= box["q3"] <= box["max"], (
            f"五数无序：{box}"
        )


def test_boxplot_whiskers_do_not_cross_extremes() -> None:
    """须不越界：``lowerWhisker<=min``、``upperWhisker>=max``。"""
    payload = _payload("BOXPLOT")
    for box in payload["boxes"]:
        assert box["lowerWhisker"] <= box["min"], f"下须越界：{box}"
        assert box["upperWhisker"] >= box["max"], f"上须越界：{box}"
        assert isinstance(box["outliers"], list)
        for value in box["outliers"]:
            assert isinstance(value, (int, float))


def test_boxplot_categories_match_boxes() -> None:
    """``categories`` 与箱体一一对应。"""
    payload = _payload("BOXPLOT")
    assert payload["categories"] == [box["category"] for box in payload["boxes"]]


# --------------------------------------------------------------------------
# 四、热力图
# --------------------------------------------------------------------------


def test_heatmap_has_missing_cells_as_null() -> None:
    """缺失组合是 ``null``，**不是 0**。"""
    payload = _payload("HEATMAP")
    cells = payload["cells"]
    assert cells, "热力图必须有格子"
    missing = [cell for cell in cells if cell["value"] is None]
    assert missing, "热力图必须能画出「缺失」这个状态"
    for cell in missing:
        assert cell["value"] is None
        assert not isinstance(cell["value"], (int, float))
    # 缺失格的数量与登记的一致（不是碰巧）。
    assert payload["missingCells"] == len(missing)


def test_heatmap_axes_are_consistent() -> None:
    """格子坐标在 ``xLabels`` / ``yLabels`` 范围内，且有值的不为零冒充。"""
    payload = _payload("HEATMAP")
    for cell in payload["cells"]:
        assert 0 <= cell["x"] < len(payload["xLabels"])
        assert 0 <= cell["y"] < len(payload["yLabels"])
        assert cell["xLabel"] == payload["xLabels"][cell["x"]]
        assert cell["yLabel"] == payload["yLabels"][cell["y"]]
    present = [cell["value"] for cell in payload["cells"] if cell["value"] is not None]
    assert present
    assert payload["minimum"] == pytest.approx(min(present))
    assert payload["maximum"] == pytest.approx(max(present))


# --------------------------------------------------------------------------
# 五、雷达图
# --------------------------------------------------------------------------


def test_radar_series_length_matches_indicators() -> None:
    """每个系列的取值长度 == 指标数（不串维度）。"""
    payload = _payload("RADAR")
    indicators = payload["indicators"]
    assert indicators, "雷达图必须有指标"
    for indicator in indicators:
        assert indicator["min"] < indicator["max"]
    for series in payload["series"]:
        assert len(series["values"]) == len(indicators), (
            f"系列 {series['name']} 的取值长度与指标数不一致"
        )


def test_radar_indicator_names_are_unique() -> None:
    """指标不能重名（重名就是串维度）。"""
    payload = _payload("RADAR")
    names = [indicator["name"] for indicator in payload["indicators"]]
    assert len(set(names)) == len(names)


# --------------------------------------------------------------------------
# 六、仪表盘
# --------------------------------------------------------------------------


def test_gauge_value_within_bounds() -> None:
    """``value`` 必须落在 ``[minimum, maximum]`` 内。"""
    payload = _payload("GAUGE")
    assert payload["minimum"] < payload["maximum"]
    assert payload["minimum"] <= payload["value"] <= payload["maximum"]


def test_gauge_ratio_field_displays_as_percent() -> None:
    """比率字段按百分比显示（``percentDisplay=true`` 且上下界是 0–1）。"""
    payload = _payload("GAUGE")
    assert payload["percentDisplay"] is True
    assert payload["minimum"] == 0.0
    assert payload["maximum"] == 1.0
    assert payload["unit"] == "%"
    assert 0.0 <= payload["value"] <= 1.0


# --------------------------------------------------------------------------
# 七、瀑布图
# --------------------------------------------------------------------------


def test_waterfall_cumulative_is_consistent() -> None:
    """累计自洽：累计 = 之前累计 + 本项 value（START 与 CHANGE）。"""
    payload = _payload("WATERFALL")
    steps = payload["steps"]
    assert steps, "瀑布图必须有步骤"
    cumulative = 0.0
    for step in steps:
        if step["role"] == "TOTAL":
            continue
        cumulative = cumulative + step["value"]
        assert step["cumulative"] == pytest.approx(cumulative), (
            f"累计不自洽：{step}"
        )


def test_waterfall_total_step_is_not_counted_twice() -> None:
    """``TOTAL`` 项是**总计**，不参与累计；它的 cumulative 等于 endValue。"""
    payload = _payload("WATERFALL")
    steps = payload["steps"]
    totals = [step for step in steps if step["role"] == "TOTAL"]
    assert len(totals) == 1, "瀑布图必须且只能有一个 TOTAL 项"
    total = totals[0]
    changes = [step for step in steps if step["role"] in ("START", "CHANGE")]
    assert total["value"] == pytest.approx(payload["endValue"])
    assert total["cumulative"] == pytest.approx(payload["endValue"])
    # 最后一个 CHANGE 的累计 == endValue（TOTAL 没有把它再加一次）。
    assert changes[-1]["cumulative"] == pytest.approx(payload["endValue"])


def test_waterfall_roles_are_declared() -> None:
    """每一项都要有角色（START / CHANGE / TOTAL）。"""
    payload = _payload("WATERFALL")
    roles = [step["role"] for step in payload["steps"]]
    assert roles[0] == "START"
    assert roles[-1] == "TOTAL"
    assert set(roles) <= {"START", "CHANGE", "TOTAL"}


# --------------------------------------------------------------------------
# 八、组合图
# --------------------------------------------------------------------------


def test_combo_series_units_and_axes_differ() -> None:
    """两个系列**单位不同**、**轴归属不同**。"""
    payload = _payload("COMBO")
    bar = payload["barSeries"][0]
    line = payload["lineSeries"][0]
    assert bar["unit"] != line["unit"], f"单位不能相同：{bar['unit']} / {line['unit']}"
    assert bar["axisIndex"] != line["axisIndex"]
    assert bar["axisIndex"] == 0 and line["axisIndex"] == 1
    assert len(bar["values"]) == len(payload["categories"])
    assert len(line["values"]) == len(payload["categories"])


def test_combo_axes_have_two_titles() -> None:
    """两个纵轴各有标题（kWh 与 %）。"""
    payload = _payload("COMBO")
    axes = payload["axes"]
    assert "y0" in axes and "y1" in axes
    assert axes["y0"]["title"] != axes["y1"]["title"]
    assert "kWh" in axes["y0"]["title"]
    assert "%" in axes["y1"]["title"]


# --------------------------------------------------------------------------
# 九、散点 / 气泡
# --------------------------------------------------------------------------


def test_scatter_points_are_numeric() -> None:
    """散点的 x/y **必须都是数值**。"""
    payload = _payload("SCATTER")
    assert payload["points"]
    for point in payload["points"]:
        assert isinstance(point["x"], (int, float))
        assert isinstance(point["y"], (int, float))
        assert point["label"]
        assert point["objectId"]


def test_bubble_size_tracks_a_third_channel() -> None:
    """气泡的 size 来自**第三个**数值通道，且**真的随它变化**。"""
    payload = _payload("BUBBLE")
    assert payload["sizeField"] not in ("", payload["xField"], payload["yField"])
    sizes = [point["size"] for point in payload["points"]]
    assert len(set(sizes)) > 1, "气泡大小必须随尺寸通道变化"


# --------------------------------------------------------------------------
# 十、确定性与诊断
# --------------------------------------------------------------------------


@pytest.mark.parametrize("chart_kind", _ALL_KINDS)
def test_payload_is_deterministic(chart_kind: str) -> None:
    """同一份定义 + 同一个 seed_scope → 同一个载荷。"""
    first = _payload(chart_kind)
    second = _payload(chart_kind)
    assert first == second


#: 这些图型的取值里有**种子派生**的量（温度、在线率、时段权重…）——
#: 换种子就得跟着变。其余图型用的是底座里的耗电量（桶本身在上游就按种子
#: 算过了），载荷层自然不随种子变化。
_SEED_SENSITIVE_KINDS = ("SCATTER", "BUBBLE", "RADAR", "GAUGE", "HEATMAP", "COMBO")


@pytest.mark.parametrize("chart_kind", _SEED_SENSITIVE_KINDS)
def test_different_seed_scope_changes_payload(chart_kind: str) -> None:
    """换一个种子 → 种子派生的数据跟着变（不是写死的常量）。"""
    first = _payload(chart_kind, seed_scope="seed-A")
    second = _payload(chart_kind, seed_scope="seed-B")
    assert first != second


def test_missing_channel_produces_diagnostics_not_fabricated_values() -> None:
    """通道缺字段 → 有诊断，且**不编造数值**。

    契约口径：通道取不到字段就改用登记处默认字段，但**必须写诊断**，
    而且载荷里的字段名要是**真的那个字段**（不能拿别的量冒充它）。
    """
    payload = _payload(
        "SCATTER",
        encodings=[
            {"channel": "X", "fieldRef": "temperatureC"},
            {"channel": "Y", "fieldRef": ""},
        ],
    )
    assert payload["diagnostics"], "通道缺字段必须有诊断"
    messages = " ".join(item["message"] for item in payload["diagnostics"])
    assert "Y" in messages
    # 生效字段是登记处默认字段（数值照实标着那个字段名，不冒充）。
    default_y = EXTENDED_CHART_KINDS["SCATTER"]["defaultChannels"]["Y"]
    assert payload["yField"] == default_y
    assert payload["channelBindings"]["Y"]["source"] == "default"
    # 点上的 y 就是模拟底座里的耗电量本身 —— 不是编出来的数。
    real_values = {320.4, 210.8, 111.4}
    assert payload["points"]
    for point in payload["points"]:
        assert point["y"] in real_values


def test_unknown_field_produces_diagnostics_and_falls_back_to_default() -> None:
    """声明了模拟数据里没有的字段 → 诊断 + 改用登记处默认字段。"""
    payload = _payload(
        "SCATTER",
        encodings=[
            {"channel": "X", "fieldRef": "notARealField"},
            {"channel": "Y", "fieldRef": "energyKwh"},
        ],
    )
    assert payload["diagnostics"]
    messages = " ".join(item["message"] for item in payload["diagnostics"])
    assert "notARealField" in messages
    # 生效字段是登记处默认字段（数值照实标着那个字段名，不冒充）。
    assert payload["xField"] == EXTENDED_CHART_KINDS["SCATTER"]["defaultChannels"]["X"]
    assert payload["channelBindings"]["X"]["declared"] == "notARealField"
    assert payload["channelBindings"]["X"]["source"] == "default"


def test_declared_channel_is_used_verbatim() -> None:
    """声明了可用字段就**逐字**用它。"""
    payload = _payload(
        "SCATTER",
        encodings=[
            {"channel": "X", "fieldRef": "runtimeHours"},
            {"channel": "Y", "fieldRef": "energyKwh"},
        ],
    )
    assert payload["xField"] == "runtimeHours"
    assert payload["yField"] == "energyKwh"
    assert payload["channelBindings"]["X"]["source"] == "declared"


def test_unknown_chart_kind_is_rejected() -> None:
    """不是第七批的图型 → 明确报错（不静默按折线处理）。"""
    with pytest.raises(ValueError):
        build_extended_chart_payload(
            _region("LINE"),
            metrics=_metrics(),
            base=_base(),
            buckets=_buckets(),
            ctx=_Ctx(),
            seed_scope="seed-A",
        )
