"""第四批新增组件的**载荷构造**。

后台模拟数据服务把定义里的区域变成页面消费的载荷；这一模块只管
第四批那八类组件的载荷。

**共同约定**

* 载荷里的数值来自 ``report_component_registry`` 里**固定的结构化样例**
  （模拟供数），带「示意数据」标识，不冒充真实业务结果。
* **0、null、缺失是三件事**：0 是有值的 0；null 是这一格没有结果；
  缺失的组合**不画 0**，画明确的空值标识。
* **诊断**：认不出来的交叉键、重复的交叉键、无效的时间，都进
  ``diagnostics``（结构化），**不静默求和、不按字符串排序**。
* **总计来自已绑定的汇总结果**，不是把明细再求一遍。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.services.report_component_registry import (
    MATRIX_FIELDS,
    PIVOT_FIELDS,
    REPEATER_FIELDS,
    SAMPLE_MARKER,
    TIMELINE_FIELDS,
    field_of,
    image_asset,
    legend_symbol,
    matrix_sample,
    pivot_sample,
    repeater_sample,
    sample_profile,
    timeline_sample,
)
from app.services.report_presentation_service import (
    format_display_value,
    region_authoritative_format,
)


#: 交叉键的分隔符（内部用；显示时换成可读文本）。
#:
#: **与登记处的样例一致** —— 样例里的行键与汇总键都用它拼，
#: 这里换了分隔符就会找不到已绑定的汇总结果。
_KEY_SEP = "|"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _length_px(length: Any, default: int) -> int:
    """``{"value": n, "unit": "PX"}`` → 像素数；认不出用默认值。"""
    if isinstance(length, Mapping):
        value = length.get("value")
        unit = _text(length.get("unit")).upper() or "PX"
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default
        if unit == "PERCENT":
            return default
        return int(value)
    if isinstance(length, bool):
        return default
    if isinstance(length, (int, float)):
        return int(length)
    return default


#: 缺失值的默认显示文本（协议 ``FormatSpec.nullText``）。
#:
#: 缺失**不是 0** —— 没有这一份结果时画一个明确的空值标识，
#: 不能让 0 冒充「没测到」。
DEFAULT_NULL_TEXT = "—"


def _with_null_text(fmt: Mapping[str, Any] | None) -> dict[str, Any]:
    """显示格式补上缺失值文本（没声明就用默认的「—」）。"""
    out = dict(fmt or {})
    if not str(out.get("nullText") or ""):
        out["nullText"] = DEFAULT_NULL_TEXT
    return out


# --------------------------------------------------------------------------
# 图片
# --------------------------------------------------------------------------

def build_image_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """图片载荷。

    **加载失败显示 alt / 明确提示**，不崩整份报表：前端拿
    ``assetValid`` 与 ``alt`` 画占位。
    """
    component = region.get("component") or {}
    asset_ref = _text(component.get("assetRef"))
    asset = image_asset(asset_ref)
    caption = component.get("caption") or {}
    caption_text = _text(caption.get("template")) if isinstance(caption, Mapping) else ""
    placement = ((region.get("layout") or {}).get("placement") or {})
    width = _length_px(placement.get("width"), 400)
    height = _length_px(placement.get("minHeight"), 160)
    payload: dict[str, Any] = {
        "assetRef": asset_ref,
        "assetValid": asset is not None,
        "src": _text((asset or {}).get("src")),
        "alt": _text(component.get("alt")) or _text((asset or {}).get("alt")),
        "fit": _text(component.get("fit")).upper() or "CONTAIN",
        "caption": caption_text,
        "width": width,
        "height": height,
        "marker": SAMPLE_MARKER,
    }
    if asset is None:
        payload["notes"] = [
            f"图片资产「{asset_ref}」没有登记，页面显示替代文本，不影响其它板块。"
        ]
    return payload


# --------------------------------------------------------------------------
# 独立图例
# --------------------------------------------------------------------------

def build_legend_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """独立图例载荷。

    只按**注册符号契约**使用 symbolRef —— 不承诺与图表联动。
    """
    component = region.get("component") or {}
    items: list[dict[str, Any]] = []
    for raw in component.get("items") or []:
        if not isinstance(raw, Mapping):
            continue
        label = _text(raw.get("label"))
        color = _text(raw.get("color"))
        if not label or not color:
            continue
        item: dict[str, Any] = {"label": label, "color": color}
        symbol_ref = _text(raw.get("symbolRef"))
        if symbol_ref:
            symbol = legend_symbol(symbol_ref)
            if symbol is not None:
                item["symbolRef"] = symbol_ref
                item["shape"] = _text(symbol.get("shape")) or "square"
        items.append(item)
    return {"items": items, "marker": SAMPLE_MARKER}


# --------------------------------------------------------------------------
# 分隔线 / 留白
# --------------------------------------------------------------------------


def build_page_header_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """页眉载荷：标题 + 企业标识（**没有数据**）。"""
    component = region.get("component") or {}
    logo = _text(component.get("logoAssetRef"))
    payload: dict[str, Any] = {
        "title": _text(component.get("title")),
        "marker": SAMPLE_MARKER,
    }
    if logo:
        payload["logoAssetRef"] = logo
    return payload


def build_page_footer_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """页脚载荷：内容 + 是否显示页码（**没有数据**）。"""
    component = region.get("component") or {}
    return {
        "content": _text(component.get("content")),
        "showPageNumber": bool(component.get("showPageNumber")),
        "marker": SAMPLE_MARKER,
    }


def build_toc_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """目录载荷：收录范围 + 是否显示页码。

    **页码不在这里算** —— 它由分页结果算出（``pagination_service``），
    这里只带「收录哪些章节」的声明。
    """
    component = region.get("component") or {}
    return {
        "includedRegionIds": list(component.get("includedRegionIds") or []),
        "includedRoles": list(component.get("includedRoles") or []),
        "excludedRegionIds": list(component.get("excludedRegionIds") or []),
        "showPageNumbers": component.get("showPageNumbers") is not False,
        "entries": [],
        "marker": SAMPLE_MARKER,
    }


def build_page_break_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """分页组件载荷：没有内容，只表示「这里断页」。"""
    return {"marker": SAMPLE_MARKER}


def build_divider_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """分隔线载荷：只有方向，没有数据。"""
    component = region.get("component") or {}
    return {
        "orientation": _text(component.get("orientation")).upper() or "HORIZONTAL",
        "marker": SAMPLE_MARKER,
    }


def build_spacer_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """留白载荷：只有尺寸，没有数据。"""
    component = region.get("component") or {}
    size = component.get("size") or {}
    value = size.get("value") if isinstance(size, Mapping) else size
    unit = _text(size.get("unit")).upper() or "PX" if isinstance(size, Mapping) else "PX"
    pixels = _length_px(size, 24)
    return {
        "size": {"value": pixels, "unit": unit},
        "pixels": pixels,
        "marker": SAMPLE_MARKER,
    }


# --------------------------------------------------------------------------
# 重复区
# --------------------------------------------------------------------------

def build_repeater_payload(
    region: Mapping[str, Any],
    *,
    child_regions: list[Mapping[str, Any]],
    room_name: str = "",
    logical_date: str = "",
) -> dict[str, Any]:
    """重复区载荷：按分组字段分组，每组带**自己的**子模板载荷。

    子模板的载荷在**组内上下文**里解析（每组只给自己的数据）：
    文字里的 ``{{字段}}`` 按组内取值替换，指标卡取组内该字段的值。
    """
    component = region.get("component") or {}
    group_fields = [
        _text(item) for item in (component.get("groupFields") or []) if _text(item)
    ]
    sample = repeater_sample(sample_profile(component))
    groups: list[dict[str, Any]] = []
    for raw_group in sample.get("groups") or []:
        values = dict(raw_group.get("values") or {})
        key = _text(raw_group.get("key"))
        children_payload: dict[str, Any] = {}
        for child in child_regions:
            child_id = _text(child.get("id"))
            if not child_id:
                continue
            children_payload[child_id] = _repeater_child_payload(
                child,
                values=values,
                room_name=room_name,
                logical_date=logical_date,
            )
        groups.append({
            "key": key,
            "values": values,
            "children": children_payload,
        })
    return {
        "groupFields": group_fields,
        "groups": groups,
        "arrangement": component.get("arrangement") or {},
        "templateRegionIds": [_text(child.get("id")) for child in child_regions],
        "marker": SAMPLE_MARKER,
    }


def _repeater_child_payload(
    child: Mapping[str, Any],
    *,
    values: Mapping[str, Any],
    room_name: str,
    logical_date: str,
) -> dict[str, Any]:
    """组内一个子模板的载荷。"""
    component = child.get("component") or {}
    ctype = _text(component.get("type")).upper()
    if ctype == "TEXT":
        from app.services.text_metric_payload_service import build_text_payload

        payload = build_text_payload(
            dict(child),
            {
                "roomName": room_name,
                "logicalDate": logical_date,
                "fieldValues": dict(values),
            },
        )
        payload["status"] = "OK"
        payload["dataSource"] = "simulated"
        return payload
    if ctype == "METRIC_CARD":
        metric = component.get("metric") or {}
        field_ref = _text(metric.get("fieldRef"))
        value = values.get(field_ref)
        fmt = _with_null_text(metric.get("format"))
        unit = _text(fmt.get("unitLabel"))
        label = _text(metric.get("label")) or field_ref
        precision = fmt.get("precision")
        precision = int(precision) if isinstance(precision, int) else 1
        item = {
            "metricKey": field_ref,
            "label": label,
            "kind": "energy",
            "unit": unit,
            "value": value,
            "precision": precision,
            "format": fmt,
            "capabilityPending": False,
        }
        item["displayValue"] = format_display_value(value, fmt, unit=unit)
        return {
            "label": label,
            "value": value,
            "unit": unit,
            "precision": precision,
            "format": fmt,
            "displayValue": item["displayValue"],
            "metrics": [item],
            "status": "OK",
            "dataSource": "simulated",
            "marker": SAMPLE_MARKER,
        }
    return {"status": "OK", "dataSource": "simulated", "marker": SAMPLE_MARKER}


# --------------------------------------------------------------------------
# 时间线
# --------------------------------------------------------------------------

def _parse_event_time(value: Any, timezone: str) -> tuple[datetime | None, str]:
    """事件时间 → ``(带时区的 datetime, 说明)``。

    **认不出来就说认不出来** —— 不按字符串排序（那是另一回事）。
    """
    text = _text(value)
    if not text:
        return None, "事件时间缺失"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None, f"事件时间「{text}」不是可解析的时间"
    if parsed.tzinfo is None:
        try:
            zone = ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("Asia/Shanghai")
        parsed = parsed.replace(tzinfo=zone)
    return parsed, ""


def build_timeline_payload(
    region: Mapping[str, Any], *, timezone: str = "Asia/Shanghai",
) -> dict[str, Any]:
    """时间线载荷：按**时间**排序的事件序列。

    * 同一时刻的事件**都保留**，顺序按输入顺序（稳定）。
    * 时间认不出来的 → 进 ``diagnostics``，**不混进按时间排好的序列**，
      也不按字符串排序。
    """
    component = region.get("component") or {}
    time_field = _text(component.get("timeFieldRef")) or "eventTime"
    label_field = _text(component.get("labelFieldRef")) or "eventName"
    category_field = _text(component.get("categoryFieldRef"))
    sample = timeline_sample(sample_profile(component))
    events: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    for index, record in enumerate(sample.get("events") or []):
        raw_time = record.get(time_field)
        parsed, problem = _parse_event_time(raw_time, timezone)
        event: dict[str, Any] = {
            "label": _text(record.get(label_field)),
            "category": _text(record.get(category_field)) if category_field else "",
            "time": _text(raw_time),
            "index": index,
        }
        if parsed is None:
            event["timeValid"] = False
            event["problem"] = problem
            invalid.append(event)
            diagnostics.append({
                "code": "TIMELINE_INVALID_TIME",
                "message": problem,
                "eventIndex": index,
            })
            continue
        event["timeValid"] = True
        event["timeDisplay"] = parsed.astimezone(
            ZoneInfo(timezone) if _zone_ok(timezone) else ZoneInfo("Asia/Shanghai")
        ).strftime("%m-%d %H:%M")
        event["sortKey"] = parsed.timestamp()
        events.append(event)
    events.sort(key=lambda item: (item.get("sortKey", 0), item.get("index", 0)))
    for position, event in enumerate(events):
        event["position"] = position
    return {
        "events": events,
        "invalidEvents": invalid,
        "diagnostics": diagnostics,
        "timeFieldRef": time_field,
        "labelFieldRef": label_field,
        "categoryFieldRef": category_field,
        "timezone": timezone,
        "marker": SAMPLE_MARKER,
    }


def _zone_ok(timezone: str) -> bool:
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


# --------------------------------------------------------------------------
# 矩阵
# --------------------------------------------------------------------------

def build_matrix_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """矩阵载荷：两个维度交叉的结果。

    * **行列对调**是真的对调：值跟着位置走，0 与缺失也跟着走。
    * **重复的交叉键** → 明确诊断，那一格**不画值**（不静默求和、
      不取第一行）。
    """
    component = region.get("component") or {}
    row_field = _text(component.get("rowFieldRef")) or "deviceName"
    column_field = _text(component.get("columnFieldRef")) or "timeSlot"
    value_field = _text(component.get("valueFieldRef")) or "energyKwh"
    fmt = _with_null_text(component.get("format"))
    sample = matrix_sample(sample_profile(component))
    canonical_row = _text(sample.get("rowField"))
    canonical_column = _text(sample.get("columnField"))
    canonical_value = _text(sample.get("valueField"))

    # 结果按**记录**处理：先查交叉键有没有重复。
    cells: dict[tuple[str, str], Any] = {}
    duplicates: list[dict[str, Any]] = []
    for index, record in enumerate(sample.get("records") or []):
        row_value = _text(record.get(canonical_row))
        column_value = _text(record.get(canonical_column))
        key = (row_value, column_value)
        if key in cells:
            duplicates.append({
                "code": "MATRIX_DUPLICATE_KEY",
                "message": (
                    f"交叉键重复：{row_value} × {column_value} 出现多次，"
                    "这一格没有取数。"
                ),
                "row": row_value,
                "column": column_value,
                "recordIndex": index,
            })
            continue
        cells[key] = record.get(canonical_value)

    swapped = row_field == canonical_column and column_field == canonical_row
    # 行值与列值从**记录**里按出现顺序取（结果里没有单独的行列清单）。
    canonical_rows: list[str] = []
    canonical_columns: list[str] = []
    for record in sample.get("records") or []:
        row_value = _text(record.get(canonical_row))
        column_value = _text(record.get(canonical_column))
        if row_value and row_value not in canonical_rows:
            canonical_rows.append(row_value)
        if column_value and column_value not in canonical_columns:
            canonical_columns.append(column_value)
    if swapped:
        row_values = list(canonical_columns)
        column_values = list(canonical_rows)
    else:
        row_values = list(canonical_rows)
        column_values = list(canonical_columns)

    def _key(row_value: str, column_value: str) -> tuple[str, str]:
        if swapped:
            return (column_value, row_value)
        return (row_value, column_value)

    duplicate_keys = {
        (str(item.get("row")), str(item.get("column"))) for item in duplicates
    }
    matrix_rows: list[dict[str, Any]] = []
    for row_value in row_values:
        row_cells: list[dict[str, Any]] = []
        for column_value in column_values:
            canonical_key = _key(row_value, column_value)
            if canonical_key in duplicate_keys:
                row_cells.append({
                    "row": row_value,
                    "column": column_value,
                    "value": None,
                    "display": None,
                    "state": "DUPLICATE",
                })
                continue
            value = cells.get(canonical_key)
            row_cells.append({
                "row": row_value,
                "column": column_value,
                "value": value,
                "display": format_display_value(value, fmt),
                "state": "MISSING" if value is None else "OK",
            })
        matrix_rows.append({"row": row_value, "cells": row_cells})
    return {
        "rowFieldRef": row_field,
        "columnFieldRef": column_field,
        "valueFieldRef": value_field,
        "rows": matrix_rows,
        "columns": list(column_values),
        "format": fmt,
        "diagnostics": duplicates,
        "unit": _text(fmt.get("unitLabel")) or _text(sample.get("unit")),
        "marker": SAMPLE_MARKER,
    }


# --------------------------------------------------------------------------
# 透视表
# --------------------------------------------------------------------------

def build_pivot_payload(region: Mapping[str, Any]) -> dict[str, Any]:
    """透视表载荷：多级行维度、列维度、多个指标值。

    * 总计来自**已绑定的汇总结果**（``rowTotals`` / ``columnTotals``），
      不是把明细再求一遍 —— 比率这类**不可加**的字段不进总计。
    * 缺失的组合**不画 0**，画明确的空值标识。
    """
    component = region.get("component") or {}
    row_dimensions = [
        _text(item) for item in (component.get("rowDimensions") or []) if _text(item)
    ]
    column_dimensions = [
        _text(item) for item in (component.get("columnDimensions") or []) if _text(item)
    ]
    value_fields = [
        _text(item) for item in (component.get("valueFields") or []) if _text(item)
    ]
    formats = {
        _text(key): _with_null_text(value)
        for key, value in (component.get("formats") or {}).items()
        if isinstance(value, Mapping)
    }
    show_row_totals = component.get("showRowTotals") is True
    show_column_totals = component.get("showColumnTotals") is True
    sample = pivot_sample(sample_profile(component))

    canonical_rows = sample.get("rows") or []
    canonical_columns = [str(item) for item in (sample.get("columns") or [])]

    def _row_key(values: Mapping[str, Any]) -> str:
        return _KEY_SEP.join(_text(values.get(dim)) for dim in row_dimensions)

    def _column_key(values: Mapping[str, Any]) -> str:
        return _KEY_SEP.join(_text(values.get(dim)) for dim in column_dimensions)

    cell_index: dict[tuple[str, str], Mapping[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for index, record in enumerate(sample.get("records") or []):
        key = (_row_key(record), _column_key(record))
        if key in cell_index:
            duplicates.append({
                "code": "PIVOT_DUPLICATE_KEY",
                "message": (
                    f"交叉键重复：{' × '.join(key)} 出现多次，这一格没有取数。"
                ),
                "recordIndex": index,
            })
            continue
        cell_index[key] = record
    duplicate_keys = {
        (str(item.get("message")),) for item in duplicates
    }

    rows_payload: list[dict[str, Any]] = []
    for raw_row in canonical_rows:
        values = dict(raw_row.get("values") or {})
        key = _row_key(values)
        cells: list[dict[str, Any]] = []
        for column_value in canonical_columns:
            cell_key = (key, column_value)
            record = cell_index.get(cell_key)
            values_out: dict[str, Any] = {}
            displays: dict[str, Any] = {}
            states: dict[str, Any] = {}
            for field in value_fields:
                raw_value = None if record is None else record.get(field)
                values_out[field] = raw_value
                displays[field] = format_display_value(
                    raw_value, formats.get(field) or {},
                )
                states[field] = "MISSING" if raw_value is None else "OK"
            cells.append({
                "column": column_value,
                "values": values_out,
                "displayValues": displays,
                "states": states,
            })
        row_entry: dict[str, Any] = {
            "key": key,
            "values": values,
            "cells": cells,
        }
        if show_row_totals:
            row_entry["totals"] = _pivot_totals(
                sample.get("rowTotals"), key, value_fields, formats,
            )
        rows_payload.append(row_entry)

    columns_payload: list[dict[str, Any]] = []
    for column_value in canonical_columns:
        entry: dict[str, Any] = {"column": column_value}
        if show_column_totals:
            entry["totals"] = _pivot_totals(
                sample.get("columnTotals"), column_value, value_fields, formats,
            )
        columns_payload.append(entry)

    notes: list[str] = []
    if duplicates:
        notes.append("有交叉键重复，相关格子没有取数（详见诊断）。")
    if show_row_totals or show_column_totals:
        notes.append(_text(sample.get("totalsNote")))

    return {
        "rowDimensions": row_dimensions,
        "columnDimensions": column_dimensions,
        "valueFields": value_fields,
        "formats": formats,
        "rows": rows_payload,
        "columns": columns_payload,
        "showRowTotals": show_row_totals,
        "showColumnTotals": show_column_totals,
        "totalsBasis": _text(sample.get("totalsBasis")) or "FULL_RESULT",
        "diagnostics": duplicates,
        "notes": notes,
        "marker": SAMPLE_MARKER,
    }


def _pivot_totals(
    totals_source: Any,
    key: str,
    value_fields: list[str],
    formats: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """一组总计：取**已绑定**的汇总值；不可加的字段没有总计。"""
    source = totals_source if isinstance(totals_source, Mapping) else {}
    entry = source.get(key)
    values = entry if isinstance(entry, Mapping) else {}
    out_values: dict[str, Any] = {}
    out_display: dict[str, Any] = {}
    skipped: list[str] = []
    for field in value_fields:
        catalog_entry = field_of(PIVOT_FIELDS, field) or {}
        if catalog_entry.get("additive", True) is False:
            skipped.append(field)
            continue
        raw = values.get(field)
        out_values[field] = raw
        out_display[field] = format_display_value(raw, formats.get(field) or {})
    return {
        "values": out_values,
        "displayValues": out_display,
        "skippedNonAdditive": skipped,
    }


__all__ = [
    "build_divider_payload",
    "build_image_payload",
    "build_legend_payload",
    "build_matrix_payload",
    "build_pivot_payload",
    "build_repeater_payload",
    "build_spacer_payload",
    "build_timeline_payload",
]
