"""第七批 G07：**统计配置**（九种粒度 / 步长 / 对齐 / 事件相对窗口 / 两期对象集合）。

**这个文件钉死的几件事**
----------------------
1. **九种粒度真的接通**：RAW / SECOND / MINUTE / HOUR / DAY / WEEK / MONTH /
   QUARTER / YEAR 都能解析，并产出**对应的桶**；RAW **不造时间桶**，
   走「设备级原始记录」路径。
2. **步长是口径**：``step = 0`` 与 ``step = -1`` **明确报错**；
   ``step = 2 / 15`` 让桶数真的变。
3. **对齐是口径**：``CALENDAR`` 与 ``WINDOW_START`` 的**首桶起点不同**。
4. **历法正确**：WEEK 按自然周（周一为首）；MONTH 覆盖正确
   （闰年 2 月 29 日落在 2 月桶里）；QUARTER 一年 4 个；YEAR 跨年正确；
   桶是**左闭右开**且不越过窗口右端。
5. **时区真的影响分桶**：同一窗口在 ``Asia/Shanghai`` 与 ``UTC`` 下
   桶边界不同。
6. **事件相对窗口**：锚点存在 → 窗口长度 = 前 + 后，起止正确；
   锚点**缺失** → 明确报错（``missing_event_anchor``）；
   未知表达式类型 → 明确报错（``unsupported_anchor_expression``）。
7. **两期对象集合真的不同**（``PER_PERIOD_OBJECT_SET``），
   且各自有说明；``SAME_OBJECT_SET`` 时两期相同。
8. **确定性**：同样输入两次结果一致。

运行：``cd backend && python -m pytest tests/test_batch7_statistics.py -q``
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.extended_contract import (  # noqa: E402
    GRAIN_ALIGNMENTS,
    STATISTICS_GRAINS,
)
from app.services.preview_service import (  # noqa: E402
    PREVIEW_CONTEXT_GRAINS,
    build_report_preview_payload,
)
from app.services.report_context_service import (  # noqa: E402
    ReportContextError,
    resolve_comparisons,
    resolve_grain,
    resolve_grain_spec,
    resolve_window,
)
from app.services.simulated_data_service import (  # noqa: E402
    CURRENT_PERIOD_NEW_DEVICE_ID,
    PREVIOUS_PERIOD_EXITED_DEVICE_ID,
    SIMULATED_EVENT_TIME,
    _build_base,
    _build_context,
    _buckets_for_grain,
    _current_period_object_set,
    _previous_period_object_set,
    generate_simulated_data,
)


# ---------------------------------------------------------------- 夹具与工具


SHANGHAI = "Asia/Shanghai"


def _definition(
    regions: list[dict[str, Any]],
    *,
    grain: dict[str, Any] | None = None,
    time_window: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """一份最小可用的报表定义（造数器只认这几个字段）。"""
    defaults: dict[str, Any] = {
        "scope": {"selectors": {"machineRoomId": ["room_a"]}},
        "timeWindow": time_window
        or {
            "type": "CALENDAR",
            "timezone": SHANGHAI,
            "unit": "DAY",
            "offset": -1,
            "count": 1,
        },
        "grain": grain or {"unit": "HOUR"},
    }
    return {
        "metadata": {"name": "统计口径验收", "definitionId": "def_batch7_stats"},
        "defaults": defaults,
        "regions": regions,
    }


def _chart_region(
    region_id: str = "r_trend",
    name: str = "耗电趋势",
    *,
    role: str = "TREND",
) -> dict[str, Any]:
    return {
        "id": region_id,
        "name": name,
        "role": role,
        "component": {"type": "CHART", "chartKind": "LINE", "encodings": []},
        "templateBinding": {
            "previewSpec": {"kind": "energy", "unit": "kWh", "metrics": []}
        },
    }


def _card_region(
    region_id: str = "r_card",
    name: str = "总耗电",
    *,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    region: dict[str, Any] = {
        "id": region_id,
        "name": name,
        "role": "SUMMARY",
        "component": {
            "type": "METRIC_CARD",
            "metric": {"label": "总耗电", "format": {"kind": "NUMBER", "precision": 1}},
        },
        "templateBinding": {
            "previewSpec": {
                "kind": "energy",
                "unit": "kWh",
                "metrics": [
                    {
                        "metricKey": "metric.machine_room.energy",
                        "label": "总耗电",
                        "kind": "energy",
                        "unit": "kWh",
                        "capabilityPending": False,
                    }
                ],
            }
        },
    }
    if context is not None:
        region["context"] = context
    return region


def _context(
    start: str,
    end: str,
    *,
    timezone: str = SHANGHAI,
    grain_unit: str = "HOUR",
    **extra: Any,
) -> dict[str, Any]:
    context = {
        "definitionId": "def_batch7_stats",
        "definitionVersion": 1,
        "timezone": timezone,
        "anchorTime": end,
        "windowStart": start,
        "windowEnd": end,
        "grainUnit": grain_unit,
        "generatorVersion": "simulated-data/1",
    }
    context.update(extra)
    return context


def _buckets(
    start: str,
    end: str,
    grain: str,
    *,
    step: int = 1,
    alignment: str = "CALENDAR",
    timezone: str = SHANGHAI,
    week_start: str = "MONDAY",
) -> list[Any]:
    """造一份上下文 + 基础数据，直接调**分桶**这一层。"""
    definition = _definition([_chart_region()])
    ctx = _build_context(definition, _context(start, end, timezone=timezone))
    base = _build_base(definition, ctx)
    return _buckets_for_grain(
        ctx,
        base,
        grain,
        step=step,
        alignment=alignment,
        week_start=week_start,
    )


# ---------------------------------------------------------------- 1 · 九粒度


def test_contract_declares_nine_grains() -> None:
    """契约里就是九种粒度 —— 取值域只有那一份出处。"""
    assert list(STATISTICS_GRAINS) == [
        "RAW",
        "SECOND",
        "MINUTE",
        "HOUR",
        "DAY",
        "WEEK",
        "MONTH",
        "QUARTER",
        "YEAR",
    ]
    assert set(PREVIEW_CONTEXT_GRAINS) == set(STATISTICS_GRAINS)


@pytest.mark.parametrize("grain", list(STATISTICS_GRAINS))
def test_every_grain_resolves(grain: str) -> None:
    """九种粒度都能解析出**单位 / 步长 / 对齐**。"""
    definition = _definition([_chart_region()], grain={"unit": grain})
    resolved = resolve_grain_spec(definition)
    assert resolved.unit == grain
    assert resolved.step >= 1
    assert resolved.alignment in GRAIN_ALIGNMENTS
    # 老接口（只要单位）依然可用。
    assert resolve_grain(definition) == grain


@pytest.mark.parametrize(
    "grain,window,expected_min",
    [
        ("SECOND", ("2026-11-15T10:00:00+08:00", "2026-11-15T10:02:00+08:00"), 100),
        ("MINUTE", ("2026-11-15T10:00:00+08:00", "2026-11-15T11:00:00+08:00"), 60),
        ("HOUR", ("2026-11-15T00:00:00+08:00", "2026-11-15T06:00:00+08:00"), 6),
        ("DAY", ("2026-11-15T00:00:00+08:00", "2026-11-18T00:00:00+08:00"), 3),
        ("WEEK", ("2026-11-02T00:00:00+08:00", "2026-11-23T00:00:00+08:00"), 3),
        ("MONTH", ("2026-01-01T00:00:00+08:00", "2026-04-01T00:00:00+08:00"), 3),
        ("QUARTER", ("2026-01-01T00:00:00+08:00", "2027-01-01T00:00:00+08:00"), 4),
        ("YEAR", ("2025-01-01T00:00:00+08:00", "2027-01-01T00:00:00+08:00"), 2),
    ],
)
def test_calendar_and_fixed_grains_produce_buckets(
    grain: str, window: tuple[str, str], expected_min: int
) -> None:
    """每种粒度都产出**对应的桶**（不是只存进定义）。"""
    buckets = _buckets(window[0], window[1], grain)
    assert len(buckets) >= expected_min
    # 桶不得越过窗口右端（左闭右开）。
    window_end = datetime.fromisoformat(window[1])
    for bucket in buckets:
        assert bucket.start < bucket.end
        assert bucket.end <= window_end


def test_raw_grain_makes_no_time_buckets() -> None:
    """RAW **不造时间桶** —— 返回空列表。"""
    buckets = _buckets(
        "2026-11-15T00:00:00+08:00", "2026-11-16T00:00:00+08:00", "RAW"
    )
    assert buckets == []


def test_raw_grain_uses_raw_record_path() -> None:
    """RAW 走**设备级原始记录**路径 —— 不是把日汇总换个标签。"""
    definition = _definition([_chart_region()], grain={"unit": "RAW"})
    payloads = generate_simulated_data(
        definition,
        _context(
            "2026-11-15T00:00:00+08:00",
            "2026-11-16T00:00:00+08:00",
            grain_unit="RAW",
        ),
    )
    payload = payloads["r_trend"]
    assert payload["grain"] == "RAW"
    assert payload["rawRecords"] is True
    assert payload["xField"] == "deviceName"
    # 一台设备一条原始记录（设备全集 10 台）。
    assert len(payload["points"]) == 10
    assert all("deviceName" in point for point in payload["points"])


# ---------------------------------------------------------------- 2 · 步长


def test_step_zero_is_rejected() -> None:
    """步长 0 → 明确报错。"""
    definition = _definition([_chart_region()], grain={"unit": "MINUTE", "step": 0})
    with pytest.raises(ReportContextError) as info:
        resolve_grain_spec(definition)
    assert info.value.reason == "invalid_grain_step"


def test_negative_step_is_rejected() -> None:
    """步长 -1 → 明确报错。"""
    definition = _definition([_chart_region()], grain={"unit": "MINUTE", "step": -1})
    with pytest.raises(ReportContextError) as info:
        resolve_grain_spec(definition)
    assert info.value.reason == "invalid_grain_step"


def test_raw_rejects_step_greater_than_one() -> None:
    """RAW 不分桶 → step > 1 明确报错。"""
    definition = _definition([_chart_region()], grain={"unit": "RAW", "step": 2})
    with pytest.raises(ReportContextError) as info:
        resolve_grain_spec(definition)
    assert info.value.reason == "invalid_grain_step"


def test_step_two_changes_bucket_count() -> None:
    """step = 2 → 桶数真的变（不是只存进定义）。"""
    start, end = "2026-11-15T10:00:00+08:00", "2026-11-15T12:00:00+08:00"
    one = _buckets(start, end, "MINUTE", step=1)
    two = _buckets(start, end, "MINUTE", step=2)
    assert len(one) == 120
    assert len(two) == 60
    assert two[0].end - two[0].start == timedelta(minutes=2)


def test_step_fifteen_changes_bucket_count() -> None:
    """step = 15 → 桶数真的变。"""
    start, end = "2026-11-15T10:00:00+08:00", "2026-11-15T12:00:00+08:00"
    buckets = _buckets(start, end, "MINUTE", step=15)
    assert len(buckets) == 8
    assert buckets[0].start == datetime.fromisoformat("2026-11-15T10:00:00+08:00")
    assert buckets[0].end == datetime.fromisoformat("2026-11-15T10:15:00+08:00")


def test_step_reaches_payload() -> None:
    """实际生效的步长随载荷带出去。"""
    definition = _definition(
        [_chart_region()], grain={"unit": "MINUTE", "step": 15}
    )
    payloads = generate_simulated_data(
        definition,
        _context(
            "2026-11-15T10:00:00+08:00",
            "2026-11-15T12:00:00+08:00",
            grain_unit="MINUTE",
        ),
    )
    payload = payloads["r_trend"]
    assert payload["grain"] == "MINUTE"
    assert payload["grainStep"] == 15
    assert payload["grainAlignment"] == "CALENDAR"
    assert len(payload["points"]) == 8


# ---------------------------------------------------------------- 3 · 对齐


def test_alignment_changes_first_bucket_start() -> None:
    """同一窗口同一 step：两种对齐的**首桶起点不同**。"""
    start, end = "2026-11-15T10:07:00+08:00", "2026-11-15T11:07:00+08:00"
    calendar = _buckets(start, end, "MINUTE", step=15, alignment="CALENDAR")
    window_start = _buckets(start, end, "MINUTE", step=15, alignment="WINDOW_START")
    assert calendar[0].start != window_start[0].start
    # 历法对齐落在 15 分钟的历法边界上；窗口对齐从窗口起点开始。
    assert calendar[0].start == datetime.fromisoformat("2026-11-15T10:00:00+08:00")
    assert window_start[0].start == datetime.fromisoformat(start)


def test_invalid_alignment_is_rejected() -> None:
    """对齐方式越界 → 明确报错。"""
    definition = _definition(
        [_chart_region()], grain={"unit": "HOUR", "alignment": "WHATEVER"}
    )
    with pytest.raises(ReportContextError) as info:
        resolve_grain_spec(definition)
    assert info.value.reason == "invalid_grain_alignment"


# ---------------------------------------------------------------- 4 · 历法


def test_week_buckets_start_on_monday() -> None:
    """自然周：周一为首。"""
    buckets = _buckets(
        "2026-11-02T00:00:00+08:00", "2026-11-23T00:00:00+08:00", "WEEK"
    )
    assert len(buckets) == 3
    for bucket in buckets:
        assert bucket.start.weekday() == 0
        assert bucket.start.hour == 0
    assert buckets[0].start == datetime.fromisoformat("2026-11-02T00:00:00+08:00")
    assert buckets[0].end == datetime.fromisoformat("2026-11-09T00:00:00+08:00")


def test_week_buckets_honour_week_start() -> None:
    """周首日与 ``weekStart`` 一致（默认周一）。"""
    buckets = _buckets(
        "2026-11-02T00:00:00+08:00",
        "2026-11-23T00:00:00+08:00",
        "WEEK",
        week_start="SUNDAY",
    )
    assert all(bucket.start.weekday() == 6 for bucket in buckets)


def test_leap_day_falls_into_february_bucket() -> None:
    """闰年 2 月 29 日落在 **2 月桶**里（桶覆盖正确）。"""
    start, end = "2024-02-01T00:00:00+08:00", "2024-03-01T00:00:00+08:00"
    month_buckets = _buckets(start, end, "MONTH")
    assert len(month_buckets) == 1
    assert month_buckets[0].start == datetime.fromisoformat(start)
    assert month_buckets[0].end == datetime.fromisoformat(end)
    # 2 月有 29 天（闰年）→ 日桶 29 个，2 月 29 日在窗口里。
    day_buckets = _buckets(start, end, "DAY")
    assert len(day_buckets) == 29
    assert day_buckets[-1].start == datetime.fromisoformat(
        "2024-02-29T00:00:00+08:00"
    )


def test_quarter_buckets_are_four_per_year() -> None:
    """自然季度：一年 4 个。"""
    buckets = _buckets(
        "2026-01-01T00:00:00+08:00", "2027-01-01T00:00:00+08:00", "QUARTER"
    )
    assert len(buckets) == 4
    assert [bucket.start.month for bucket in buckets] == [1, 4, 7, 10]
    assert all(bucket.start.day == 1 for bucket in buckets)


def test_year_buckets_cross_year_correctly() -> None:
    """自然年：跨年正确。"""
    buckets = _buckets(
        "2025-06-01T00:00:00+08:00", "2027-01-01T00:00:00+08:00", "YEAR"
    )
    assert len(buckets) == 2
    assert buckets[0].start == datetime.fromisoformat("2025-01-01T00:00:00+08:00")
    assert buckets[0].end == datetime.fromisoformat("2026-01-01T00:00:00+08:00")
    assert buckets[1].start == datetime.fromisoformat("2026-01-01T00:00:00+08:00")
    assert buckets[1].end == datetime.fromisoformat("2027-01-01T00:00:00+08:00")


def test_buckets_are_half_open_and_inside_window() -> None:
    """桶是**左闭右开**的，且不越过窗口右端。"""
    start, end = "2026-11-15T00:00:00+08:00", "2026-11-16T00:00:00+08:00"
    window_end = datetime.fromisoformat(end)
    for grain in ("HOUR", "MINUTE", "DAY"):
        for bucket in _buckets(start, end, grain):
            assert bucket.start < bucket.end
            assert bucket.end <= window_end


# ---------------------------------------------------------------- 5 · 时区


def test_timezone_changes_bucket_boundaries() -> None:
    """同一窗口在两个时区下**桶边界不同**。"""
    start = "2026-11-15T00:00:00+08:00"
    end = "2026-11-16T00:00:00+08:00"
    shanghai = _buckets(start, end, "DAY", timezone=SHANGHAI)
    utc = _buckets(start, end, "DAY", timezone="UTC")
    assert shanghai[0].start != utc[0].start
    assert shanghai[0].start == datetime.fromisoformat(start)
    assert utc[0].start == datetime.fromisoformat("2026-11-14T00:00:00+00:00")


# ---------------------------------------------------------------- 6 · 事件窗口


def _event_spec(anchor_expression: Any, **extra: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "type": "EVENT_RELATIVE",
        "timezone": SHANGHAI,
        "anchor": anchor_expression,
        "beforeSeconds": 1800,
        "afterSeconds": 1800,
    }
    spec.update(extra)
    return spec


_ANCHOR = datetime.fromisoformat("2026-11-01T10:00:00+08:00")


def test_event_relative_window_uses_anchor() -> None:
    """锚点存在 → 窗口长度 = 前 + 后，起止正确。"""
    resolved = resolve_window(
        _event_spec({"type": "LITERAL", "value": SIMULATED_EVENT_TIME}),
        anchor=_ANCHOR,
        timezone=SHANGHAI,
    )
    assert resolved.type == "EVENT_RELATIVE"
    assert resolved.start == datetime.fromisoformat("2026-11-01T09:30:00+08:00")
    assert resolved.end == datetime.fromisoformat("2026-11-01T10:30:00+08:00")
    assert (resolved.end - resolved.start).total_seconds() == 3600
    assert resolved.event_anchor == "2026-11-01T10:00:00+08:00"
    assert resolved.event_anchor_source == "LITERAL"
    # 人话说明要写出锚点与实际起止。
    assert "事件锚点" in resolved.label
    assert "2026-11-01" in resolved.label


def test_event_relative_window_supports_bare_iso_anchor() -> None:
    """裸 ISO 串也算字面量锚点。"""
    resolved = resolve_window(
        _event_spec(SIMULATED_EVENT_TIME), anchor=_ANCHOR, timezone=SHANGHAI
    )
    assert resolved.event_anchor_source == "LITERAL"
    assert resolved.start == datetime.fromisoformat("2026-11-01T09:30:00+08:00")


def test_event_relative_window_supports_context_anchor() -> None:
    """CONTEXT 表达式：从运行时上下文取值。"""
    resolved = resolve_window(
        _event_spec({"type": "CONTEXT", "path": "runtime.eventTime"}),
        anchor=_ANCHOR,
        timezone=SHANGHAI,
        context={"runtime": {"eventTime": SIMULATED_EVENT_TIME}},
    )
    assert resolved.event_anchor_source == "CONTEXT"
    assert resolved.start == datetime.fromisoformat("2026-11-01T09:30:00+08:00")


def test_event_relative_window_supports_parameter_anchor() -> None:
    """PARAMETER 表达式：从运行参数取值。"""
    resolved = resolve_window(
        _event_spec({"type": "PARAMETER", "parameterRef": "事件时间"}),
        anchor=_ANCHOR,
        timezone=SHANGHAI,
        parameters={"事件时间": SIMULATED_EVENT_TIME},
    )
    assert resolved.event_anchor_source == "PARAMETER"


def test_event_relative_window_supports_field_anchor() -> None:
    """FIELD 表达式：从事件字段取值。"""
    resolved = resolve_window(
        _event_spec({"type": "FIELD", "fieldRef": "eventTime"}),
        anchor=_ANCHOR,
        timezone=SHANGHAI,
        event_fields={"eventTime": SIMULATED_EVENT_TIME},
    )
    assert resolved.event_anchor_source == "FIELD"


def test_missing_event_anchor_is_rejected() -> None:
    """锚点**解析不出来** → 明确报错（不退回「现在」）。"""
    with pytest.raises(ReportContextError) as info:
        resolve_window(
            _event_spec({"type": "CONTEXT", "path": "runtime.eventTime"}),
            anchor=_ANCHOR,
            timezone=SHANGHAI,
            context={},
        )
    assert info.value.reason == "missing_event_anchor"
    assert "事件时间锚点" in str(info.value)


def test_absent_event_anchor_is_rejected() -> None:
    """锚点**缺失** → 明确报错。"""
    with pytest.raises(ReportContextError) as info:
        resolve_window(
            _event_spec(None),
            anchor=_ANCHOR,
            timezone=SHANGHAI,
        )
    assert info.value.reason == "missing_event_anchor"


def test_unknown_anchor_expression_is_rejected() -> None:
    """未知表达式类型 → 明确报错（不静默忽略）。"""
    with pytest.raises(ReportContextError) as info:
        resolve_window(
            _event_spec({"type": "CALL", "fn": "now"}),
            anchor=_ANCHOR,
            timezone=SHANGHAI,
        )
    assert info.value.reason == "unsupported_anchor_expression"


def test_negative_event_window_is_rejected() -> None:
    """前后时长必须是非负整数。"""
    with pytest.raises(ReportContextError) as info:
        resolve_window(
            _event_spec({"type": "LITERAL", "value": SIMULATED_EVENT_TIME},
                        beforeSeconds=-1),
            anchor=_ANCHOR,
            timezone=SHANGHAI,
        )
    assert info.value.reason == "invalid_event_window"


def test_event_window_reaches_region_payload() -> None:
    """事件相对窗口真的**接通**：区域窗口按事件锚点推导，锚点随载荷带出去。"""
    definition = _definition(
        [
            _chart_region(),
        ],
        time_window={
            "type": "CALENDAR",
            "timezone": SHANGHAI,
            "unit": "DAY",
            "offset": -1,
            "count": 1,
        },
    )
    definition["regions"][0]["context"] = {
        "timeWindow": {
            "mode": "REPLACE",
            "value": {
                "type": "EVENT_RELATIVE",
                "timezone": SHANGHAI,
                "anchor": {"type": "LITERAL", "value": SIMULATED_EVENT_TIME},
                "beforeSeconds": 1800,
                "afterSeconds": 1800,
            },
        }
    }
    payloads = generate_simulated_data(
        definition,
        _context(
            "2026-11-01T09:30:00+08:00",
            "2026-11-01T10:30:00+08:00",
        ),
    )
    window = payloads["r_trend"]["window"]
    assert window["type"] == "EVENT_RELATIVE"
    assert window["eventAnchor"] == "2026-11-01T10:00:00+08:00"
    assert window["eventAnchorSource"] == "LITERAL"
    assert window["start"] == "2026-11-01T09:30:00+08:00"
    assert window["end"] == "2026-11-01T10:30:00+08:00"


# ---------------------------------------------------------------- 7 · 两期集合


def _comparison_definition(cohort: str) -> dict[str, Any]:
    return _definition(
        [
            _card_region(
                context={
                    "comparisons": [
                        {
                            "id": "cmp_prev",
                            "kind": "PREVIOUS_WINDOW",
                            "unit": "DAY",
                            "alignment": "CALENDAR_BOUNDARY",
                            "cohort": cohort,
                        }
                    ]
                }
            )
        ]
    )


def _comparison_payload(cohort: str) -> dict[str, Any]:
    definition = _comparison_definition(cohort)
    payloads = generate_simulated_data(
        definition,
        _context(
            "2026-11-15T00:00:00+08:00",
            "2026-11-16T00:00:00+08:00",
            grain_unit="DAY",
        ),
    )
    comparison = payloads["r_card"]["comparison"]
    assert comparison, "比较区没有给出比较结果"
    return comparison


def test_per_period_object_set_really_differs() -> None:
    """``PER_PERIOD_OBJECT_SET``：两期对象集合**确实不同**。"""
    comparison = _comparison_payload("PER_PERIOD_OBJECT_SET")
    assert comparison["objectSetMode"] == "PER_PERIOD_OBJECT_SET"
    assert comparison["objectSet"] != comparison["currentObjectSet"]
    # 上期没有「本期新增」的那台；本期没有「上期退出」的那台。
    assert CURRENT_PERIOD_NEW_DEVICE_ID not in comparison["objectSet"]
    assert PREVIOUS_PERIOD_EXITED_DEVICE_ID not in comparison["currentObjectSet"]
    assert CURRENT_PERIOD_NEW_DEVICE_ID in comparison["currentObjectSet"]
    assert PREVIOUS_PERIOD_EXITED_DEVICE_ID in comparison["objectSet"]


def test_per_period_object_set_has_human_note() -> None:
    """两期集合各有人话说明（能核对是哪几台设备）。"""
    comparison = _comparison_payload("PER_PERIOD_OBJECT_SET")
    note = comparison["objectSetNote"]
    assert "上期" in note and "本期" in note
    assert "UPS-01" in note  # 上期不含
    assert "CRAC-02" in note  # 本期不含


def test_same_object_set_is_identical() -> None:
    """``SAME_OBJECT_SET``：两期用同一批对象。"""
    comparison = _comparison_payload("SAME_OBJECT_SET")
    assert comparison["objectSetMode"] == "SAME_OBJECT_SET"
    assert comparison["objectSet"] == comparison["currentObjectSet"]
    assert "同一批对象" in comparison["objectSetNote"]


def test_object_set_helpers_are_fixed_and_checkable() -> None:
    """两个集合是**固定**的（不随机），且确实不同。"""
    current = _current_period_object_set()
    previous = _previous_period_object_set()
    assert current != previous
    assert PREVIOUS_PERIOD_EXITED_DEVICE_ID not in current
    assert CURRENT_PERIOD_NEW_DEVICE_ID not in previous
    assert set(current) | set(previous) == set(
        _current_period_object_set() + _previous_period_object_set()
    )


def test_resolved_comparison_carries_object_set_mode() -> None:
    """口径层也带两期对象口径（供载荷与界面读）。"""
    definition = _comparison_definition("PER_PERIOD_OBJECT_SET")
    window = resolve_window(
        {
            "type": "ABSOLUTE",
            "timezone": SHANGHAI,
            "start": "2026-11-15T00:00:00+08:00",
            "end": "2026-11-16T00:00:00+08:00",
        },
        anchor=_ANCHOR,
        timezone=SHANGHAI,
    )
    comparisons = resolve_comparisons(
        definition, definition["regions"][0], current=window, anchor=_ANCHOR
    )
    assert comparisons
    assert comparisons[0].object_set_mode == "PER_PERIOD_OBJECT_SET"
    assert comparisons[0].to_dict()["objectSetMode"] == "PER_PERIOD_OBJECT_SET"
    assert comparisons[0].to_dict()["objectSetNote"]


# ---------------------------------------------------------------- 8 · 确定性


def test_same_input_gives_same_result() -> None:
    """同样输入两次 → 结果一致。"""
    definition = _definition([_chart_region()], grain={"unit": "MINUTE", "step": 15})
    context = _context(
        "2026-11-15T10:00:00+08:00",
        "2026-11-15T12:00:00+08:00",
        grain_unit="MINUTE",
    )
    first = generate_simulated_data(definition, context)
    second = generate_simulated_data(definition, context)
    assert first == second


def test_preview_context_reports_actual_grain_and_window() -> None:
    """预览上下文回填**实际解析出来**的粒度与窗口口径。"""
    definition = _definition(
        [_chart_region()],
        grain={"unit": "MINUTE", "step": 15, "alignment": "WINDOW_START"},
    )
    payload = build_report_preview_payload(
        definition,
        _context(
            "2026-11-15T10:00:00+08:00",
            "2026-11-15T12:00:00+08:00",
            grain_unit="MINUTE",
        ),
    )
    preview_context = payload["previewContext"]
    assert preview_context["grain"] == "MINUTE"
    assert preview_context["grainStep"] == 15
    assert preview_context["grainAlignment"] == "WINDOW_START"
    assert preview_context["windowType"]
