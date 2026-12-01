"""第六批：分页引擎 —— 目标格式的**真实分页结果**。

**为什么要有这一层**：页码、目录、续页表头、区域前分页、「尽量整块」
都必须落在**同一份分页结果**上。网页上是 12 列栅格，纸上是另一套 ——
这里算的是**纸**。

**怎么算**：按毫米量高（``export_renderers.common`` 用 reportlab 量），
把区域拆成**块**（block），逐块填页：

* ``breakBefore`` / ``breakAfter`` —— 强制分页；
* ``keepTogether`` —— 尽量整块留在同一页；**放不下时受控拆分**并记诊断，
  绝不裁内容、绝不空转；
* ``allowSplit`` —— 长表按行切分，续页**重复表头**；
* 重复区（REPEATER）按组切分，``pageBreakBetweenGroups`` 组间分页。

**目录（TOC）**：先收集章节，再分页，拿到章节所在页码后**回填**目录，
页数变化就**重排**，最多收敛 5 轮 —— 页码是**算出来的**，不是手写的。

**边界**：这一层只算「哪一块在哪一页」，不画、不写文件。
"""
from __future__ import annotations

from typing import Any

from app.services.export_renderers.common import (
    BODY_FONT_SIZE,
    TABLE_FONT_SIZE,
    column_labels,
    distribute_column_widths,
    is_blank_text,
    measure_cell_height_mm,
    measure_rows_height_mm,
    measure_text_height_mm,
    mm_to_pt,
    text_of,
)
from app.services.page_layout_service import content_box_mm

#: 目录收敛上限（轮）。超了就不收敛 —— 并把实情写进诊断。
TOC_MAX_PASSES = 5

#: 分页块之间的间距（毫米）。
BLOCK_GAP_MM = 3.0

#: 图表块的默认高度比例（相对内容宽度）。
CHART_HEIGHT_RATIO = 9.0 / 16.0

#: 指标卡的高度（毫米）。
METRIC_CARD_HEIGHT_MM = 26.0

#: 分隔线 / 图例 / 留白的高度（毫米）。
DIVIDER_HEIGHT_MM = 3.0
LEGEND_HEIGHT_MM = 8.0
SPACER_DEFAULT_MM = 12.0

#: 时间线每个事件的高度（毫米）。
TIMELINE_EVENT_HEIGHT_MM = 7.0


class PaginationError(Exception):
    """分页算不出来（定义非法 / 组件内容缺失）。"""

    def __init__(self, message: str, *, reason: str = "pagination_failed") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


# --------------------------------------------------------------------------
# 块
# --------------------------------------------------------------------------

def _block(
    kind: str,
    region: dict[str, Any],
    *,
    height: float,
    content: dict[str, Any] | None = None,
    splittable: bool = False,
) -> dict[str, Any]:
    placement = region.get("print") if isinstance(region.get("print"), dict) else {}
    return {
        "kind": kind,
        "regionId": str(region.get("regionId") or ""),
        "name": str(region.get("name") or ""),
        "role": str(region.get("role") or ""),
        "componentType": str(region.get("componentType") or ""),
        "height": round(float(height), 3),
        "content": content or {},
        "splittable": splittable,
        "keepTogether": bool(placement.get("keepTogether")),
        "allowSplit": bool(placement.get("allowSplit", True)),
        "breakBefore": bool(placement.get("breakBefore")),
        "breakAfter": bool(placement.get("breakAfter")),
    }


# --------------------------------------------------------------------------
# 各组件 → 块
# --------------------------------------------------------------------------

def _text_blocks(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    """文字区 → 一个或多个块（超页高按行受控切开）。"""
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    component = region.get("component") if isinstance(region.get("component"), dict) else {}
    content_text = text_of(payload.get("rendered") or component.get("content") or "")
    if is_blank_text(content_text):
        return []
    heading = bool(component.get("headingLevel"))
    size = 12.0 if heading else BODY_FONT_SIZE
    height = measure_text_height_mm(content_text, width_mm, font_size=size, bold=heading)
    return [_block("text", region, height=height, content={"text": content_text, "heading": heading, "headingLevel": component.get("headingLevel")})]


def _metric_block(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    label = text_of(payload.get("label") or region.get("name"))
    value = text_of(payload.get("value"))
    unit = text_of(payload.get("unit"))
    height = METRIC_CARD_HEIGHT_MM
    if payload.get("metrics"):
        # 指标组：一行一个指标。
        metrics = [item for item in payload.get("metrics") or [] if isinstance(item, dict)]
        height = 8.0 + len(metrics) * 9.0
    return [
        _block(
            "metric",
            region,
            height=height,
            content={
                "label": label,
                "value": value,
                "unit": unit,
                "precision": payload.get("precision"),
                "windowLabel": text_of(payload.get("windowLabel")),
                "metrics": [
                    {
                        "label": text_of(item.get("label")),
                        "value": text_of(item.get("value")),
                        "unit": text_of(item.get("unit")),
                    }
                    for item in (payload.get("metrics") or [])
                    if isinstance(item, dict)
                ],
            },
        )
    ]


def _chart_block(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    height = round(width_mm * CHART_HEIGHT_RATIO, 3)
    return [
        _block(
            "chart",
            region,
            height=height,
            content={
                "chartKind": text_of(payload.get("chartKind") or "LINE"),
                "unit": text_of(payload.get("unit")),
                "xLabels": [text_of(item) for item in (payload.get("xLabels") or [])],
                "yValues": list(payload.get("yValues") or []),
                "series": payload.get("series") if isinstance(payload.get("series"), list) else [],
                "title": str(region.get("name") or ""),
                # 第七批：十种新图型的数据在**别的键**里（``points`` /
                # ``buckets`` / ``boxes`` / ``cells`` / ``indicators`` /
                # ``steps`` / ``categories`` …）。整份载荷带过去 ——
                # 服务端出图与页面用的是**同一份数据**。
                "payload": payload,
            },
        )
    ]


def _extended_component_block(
    region: dict[str, Any], width_mm: float
) -> list[dict[str, Any]]:
    """第七批四类组件的**结构化降级**（PDF / DOCX / XLSX 里看得见的表格）。

    地图 / 甘特 / 关系图 / 插件在网页里是可交互的；打印与表格输出里
    没有等价物 —— 这里给**登记过的结构化表示**，不是空白。

    「插件」没有登记过的结构化表示时 → 明确说明（不静默丢掉这块）。
    """
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    component_type = str(region.get("componentType") or "").upper()

    if component_type == "MAP":
        map_payload = payload.get("map") if isinstance(payload.get("map"), dict) else {}
        mode = str(map_payload.get("mode") or "").upper()
        if mode == "CHOROPLETH":
            columns = [
                {"fieldRef": "name", "label": "区域"},
                {"fieldRef": "code", "label": "地区代码"},
                {"fieldRef": "value", "label": "数值"},
            ]
            rows = [
                [
                    text_of(item.get("name")),
                    text_of(item.get("code")),
                    "—" if item.get("value") is None else text_of(item.get("value")),
                ]
                for item in (map_payload.get("regions") or [])
                if isinstance(item, dict)
            ]
        else:
            columns = [
                {"fieldRef": "name", "label": "点位"},
                {"fieldRef": "position", "label": "经纬度"},
                {"fieldRef": "value", "label": "数值"},
            ]
            rows = [
                [
                    text_of(item.get("name")),
                    f"{text_of(item.get('longitude'))}, {text_of(item.get('latitude'))}",
                    "—" if item.get("value") is None else text_of(item.get("value")),
                ]
                for item in (map_payload.get("points") or [])
                if isinstance(item, dict)
            ]
        return _table_block(region, width_mm, kind="map_table", columns=columns, rows=rows)

    if component_type == "GANTT":
        gantt = payload.get("gantt") if isinstance(payload.get("gantt"), dict) else {}
        columns = [
            {"fieldRef": "name", "label": "任务"},
            {"fieldRef": "start", "label": "开始"},
            {"fieldRef": "end", "label": "结束"},
            {"fieldRef": "progress", "label": "进度"},
            {"fieldRef": "dependencies", "label": "依赖"},
        ]
        rows = [
            [
                text_of(item.get("name")),
                text_of(item.get("start")),
                text_of(item.get("end")),
                f"{float(item.get('progress') or 0) * 100:.0f}%",
                "、".join(text_of(dep) for dep in (item.get("dependencies") or [])),
            ]
            for item in (gantt.get("tasks") or [])
            if isinstance(item, dict)
        ]
        return _table_block(
            region, width_mm, kind="gantt_table", columns=columns, rows=rows
        )

    if component_type == "DIAGRAM":
        diagram = payload.get("diagram") if isinstance(payload.get("diagram"), dict) else {}
        columns = [
            {"fieldRef": "kind", "label": "类型"},
            {"fieldRef": "id", "label": "标识"},
            {"fieldRef": "label", "label": "名称"},
            {"fieldRef": "relation", "label": "关系"},
        ]
        rows: list[list[str]] = []
        for node in diagram.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            rows.append(
                [
                    "节点",
                    text_of(node.get("id")),
                    text_of(node.get("label")),
                    "",
                ]
            )
        for edge in diagram.get("edges") or []:
            if not isinstance(edge, dict):
                continue
            rows.append(
                [
                    "连线",
                    f"{text_of(edge.get('from'))} → {text_of(edge.get('to'))}",
                    text_of(edge.get("label")),
                    text_of(edge.get("direction")),
                ]
            )
        return _table_block(
            region, width_mm, kind="diagram_table", columns=columns, rows=rows
        )

    if component_type == "PLUGIN":
        plugin = payload.get("plugin") if isinstance(payload.get("plugin"), dict) else {}
        body = plugin.get("body")
        lines: list[str] = []
        if isinstance(body, dict):
            for key in ("title", "subtitle", "value", "unit", "description"):
                value = body.get(key)
                if value not in (None, ""):
                    lines.append(f"{key}: {text_of(value)}")
        elif body not in (None, ""):
            lines.append(text_of(body))
        if not lines:
            lines.append("（插件没有可呈现的结构化内容）")
        return _table_block(
            region,
            width_mm,
            kind="plugin_table",
            columns=[{"fieldRef": "content", "label": "插件内容"}],
            rows=[[line] for line in lines],
        )

    return [_block("unknown", region, height=0.0, content={"raw": region.get("payload")})]


def _table_block(
    region: dict[str, Any],
    width_mm: float,
    *,
    kind: str = "table",
    columns: list[dict[str, Any]] | None = None,
    rows: list[list[str]] | None = None,
    header_rows: list[list[str]] | None = None,
    repeat_header: bool = False,
) -> list[dict[str, Any]]:
    """表格类 → 一个**可拆分**块（分页时按行切开，续页重复表头）。"""
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    component = region.get("component") if isinstance(region.get("component"), dict) else {}
    if columns is None:
        raw_columns = payload.get("columns")
        columns = [item for item in (raw_columns or []) if isinstance(item, dict)]
    if rows is None:
        from app.services.export_renderers.common import table_display_rows

        rows = table_display_rows(columns, payload)
    if header_rows is None:
        header_rows = [column_labels(columns)]
    widths = distribute_column_widths(columns, width_mm)
    header_height = 0.0
    for row in header_rows:
        header_height += max(
            (
                measure_cell_height_mm(row[index] if index < len(row) else "", widths[index])
                for index in range(len(widths))
            ),
            default=0.0,
        )
    body_height, row_heights = measure_rows_height_mm(columns, rows, width_mm)
    return [
        _block(
            kind,
            region,
            height=round(header_height + body_height, 3),
            content={
                "columns": [
                    {"label": text_of(column.get("label")), "fieldRef": text_of(column.get("fieldRef"))}
                    for column in columns
                ],
                "headerRows": header_rows,
                "rows": rows,
                "rowHeights": row_heights,
                "headerHeight": round(header_height, 3),
                "widths": widths,
                "repeatHeader": bool(
                    repeat_header or component.get("repeatHeadersOnExport") is True
                ),
            },
            splittable=True,
        )
    ]


def _matrix_block(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    columns = [{"label": text_of(item), "fieldRef": text_of(item)} for item in (payload.get("columns") or [])]
    rows: list[list[str]] = []
    for row in payload.get("rows") or []:
        if not isinstance(row, dict):
            continue
        cells = row.get("cells") if isinstance(row.get("cells"), list) else []
        rows.append([text_of(cell.get("display")) for cell in cells if isinstance(cell, dict)])
    return _table_block(region, width_mm, kind="matrix", columns=columns, rows=rows)


def _pivot_block(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    columns = [{"label": text_of(item), "fieldRef": text_of(item)} for item in (payload.get("columns") or [])]
    rows: list[list[str]] = []
    for row in payload.get("rows") or []:
        if not isinstance(row, dict):
            continue
        cells = row.get("cells") if isinstance(row.get("cells"), list) else []
        values: list[str] = []
        for cell in cells:
            if not isinstance(cell, dict):
                continue
            display = cell.get("displayValues")
            if isinstance(display, list) and display:
                values.append(text_of(display[0]))
            else:
                values.append(text_of(cell.get("value")))
        rows.append(values)
    return _table_block(region, width_mm, kind="pivot", columns=columns, rows=rows)


def _timeline_block(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    events = [item for item in (payload.get("events") or []) if isinstance(item, dict)]
    if not events:
        return []
    height = TIMELINE_EVENT_HEIGHT_MM * len(events) + 4.0
    return [
        _block(
            "timeline",
            region,
            height=height,
            content={
                "events": [
                    {
                        "label": text_of(item.get("label")),
                        "time": text_of(item.get("time") or item.get("timestamp")),
                        "category": text_of(item.get("category")),
                    }
                    for item in events
                ]
            },
        )
    ]


def _image_block(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    width = payload.get("width")
    height = payload.get("height")
    try:
        box_w = float(width) if width else width_mm
        box_h = float(height) if height else round(width_mm * CHART_HEIGHT_RATIO, 3)
    except (TypeError, ValueError):
        box_w, box_h = width_mm, round(width_mm * CHART_HEIGHT_RATIO, 3)
    caption = text_of(payload.get("caption"))
    return [
        _block(
            "image",
            region,
            height=round(box_h + (6.0 if caption else 0.0), 3),
            content={
                "src": text_of(payload.get("src")),
                "alt": text_of(payload.get("alt")),
                "caption": caption,
                "width": round(box_w, 3),
                "height": round(box_h, 3),
            },
        )
    ]


def _legend_block(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    items = [item for item in (payload.get("items") or []) if isinstance(item, dict)]
    if not items:
        return []
    return [
        _block(
            "legend",
            region,
            height=LEGEND_HEIGHT_MM,
            content={
                "items": [
                    {
                        "label": text_of(item.get("label")),
                        "color": text_of(item.get("color")),
                        "symbolRef": text_of(item.get("symbolRef")),
                    }
                    for item in items
                ]
            },
        )
    ]


def _repeater_blocks(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    """重复区 → **每组一个块**（组间分页就是块之间插分页）。"""
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    component = region.get("component") if isinstance(region.get("component"), dict) else {}
    groups = [item for item in (payload.get("groups") or []) if isinstance(item, dict)]
    if not groups:
        return []
    blocks: list[dict[str, Any]] = []
    for index, group in enumerate(groups):
        label = text_of(group.get("label") or group.get("key"))
        children = group.get("children") if isinstance(group.get("children"), dict) else {}
        lines: list[str] = []
        for child_id, child_payload in children.items():
            if not isinstance(child_payload, dict):
                continue
            name = text_of(child_payload.get("name") or child_id)
            rendered = text_of(child_payload.get("rendered"))
            if rendered:
                lines.append(f"{name}：{rendered}" if name else rendered)
            value = text_of(child_payload.get("value"))
            if value:
                lines.append(f"{name}：{value}" if name else value)
        body = "\n".join(lines)
        height = measure_text_height_mm(body, width_mm) + (8.0 if label else 0.0)
        blocks.append(
            _block(
                "repeater_group",
                region,
                height=height,
                content={
                    "label": label,
                    "body": body,
                    "groupIndex": index,
                    "groupKey": text_of(group.get("key")),
                    "pageBreakBetweenGroups": bool(component.get("pageBreakBetweenGroups")),
                },
            )
        )
    return blocks


def _blocks_for_region(region: dict[str, Any], width_mm: float) -> list[dict[str, Any]]:
    """一个区域 → 一个或多个块。"""
    component_type = str(region.get("componentType") or "").upper()
    component = region.get("component") if isinstance(region.get("component"), dict) else {}
    if component_type == "PAGE_BREAK":
        return [_block("page_break", region, height=0.0)]
    if component_type == "PAGE_HEADER" or component_type == "PAGE_FOOTER":
        return []
    if component_type == "TOC":
        return []  # 目录块由分页器自己生成（它要知道页码）
    if component_type == "TEXT":
        return _text_blocks(region, width_mm)
    if component_type in {"METRIC_CARD", "METRIC_GROUP"}:
        return _metric_block(region, width_mm)
    if component_type == "CHART":
        return _chart_block(region, width_mm)
    if component_type == "TABLE":
        return _table_block(region, width_mm)
    if component_type == "MATRIX":
        return _matrix_block(region, width_mm)
    if component_type == "PIVOT_TABLE":
        return _pivot_block(region, width_mm)
    if component_type == "TIMELINE":
        return _timeline_block(region, width_mm)
    if component_type == "IMAGE":
        return _image_block(region, width_mm)
    if component_type == "LEGEND":
        return _legend_block(region, width_mm)
    if component_type == "DIVIDER":
        return [_block("divider", region, height=DIVIDER_HEIGHT_MM)]
    if component_type == "SPACER":
        size = component.get("size")
        pixels = size.get("value") if isinstance(size, dict) else None
        try:
            height = float(pixels) * 0.2646 if pixels else SPACER_DEFAULT_MM
        except (TypeError, ValueError):
            height = SPACER_DEFAULT_MM
        return [_block("spacer", region, height=round(height, 3))]
    if component_type == "REPEATER":
        return _repeater_blocks(region, width_mm)
    if component_type in {"MAP", "GANTT", "DIAGRAM", "PLUGIN"}:
        # 第七批：四类新组件在打印/表格输出里走**登记过的结构化降级**。
        return _extended_component_block(region, width_mm)
    return [_block("unknown", region, height=0.0, content={"raw": region.get("payload")})]


# --------------------------------------------------------------------------
# 目录
# --------------------------------------------------------------------------

def _toc_entries(
    regions: list[dict[str, Any]], toc_component: dict[str, Any]
) -> list[dict[str, Any]]:
    """这次输出要列哪些章节。

    三条路都认（取并集）：

    * ``includedRegionIds`` —— **显式登记**的章节（说明书里的用法）；
    * ``component.headingLevel`` —— 声明了目录层级的文字区；
    * ``includedRoles`` —— 按区域角色收（协议字段）。
    """
    component = toc_component or {}
    included_ids = {
        str(item) for item in (component.get("includedRegionIds") or []) if str(item).strip()
    }
    excluded_ids = {
        str(item) for item in (component.get("excludedRegionIds") or []) if str(item).strip()
    }
    included_roles = {
        str(item).strip().upper()
        for item in (component.get("includedRoles") or [])
        if str(item).strip()
    }
    entries: list[dict[str, Any]] = []
    for region in regions:
        region_id = str(region.get("regionId") or "")
        if region_id in excluded_ids:
            continue
        component_type = str(region.get("componentType") or "").upper()
        if component_type in {"PAGE_HEADER", "PAGE_FOOTER", "PAGE_BREAK", "TOC"}:
            continue
        role = str(region.get("role") or "").upper()
        region_component = region.get("component") if isinstance(region.get("component"), dict) else {}
        heading_level = region_component.get("headingLevel")
        selected = region_id in included_ids
        if not selected and heading_level not in (None, "", 0):
            selected = True
        if not selected and role in included_roles:
            selected = True
        if not selected:
            continue
        try:
            level = int(heading_level) if heading_level not in (None, "") else 1
        except (TypeError, ValueError):
            level = 1
        entries.append(
            {
                "regionId": region_id,
                "title": str(region.get("name") or region_id),
                "level": max(1, min(level, 6)),
                "page": 0,
            }
        )
    entries.sort(key=lambda item: (item["level"], item["title"]))
    return entries


def _toc_block(
    region: dict[str, Any], entries: list[dict[str, Any]], width_mm: float
) -> dict[str, Any]:
    """目录块（高度由条目数决定）。"""
    title = str(region.get("name") or "目录")
    height = measure_text_height_mm(title, width_mm, font_size=13.0, bold=True) + 2.0
    for entry in entries:
        height += 7.0
    return _block(
        "toc",
        region,
        height=round(height, 3),
        content={
            "title": title,
            "entries": [dict(entry) for entry in entries],
            "showPageNumbers": region.get("component", {}).get("showPageNumbers", True)
            is not False,
        },
    )


# --------------------------------------------------------------------------
# 切分
# --------------------------------------------------------------------------

def _split_table_block(block: dict[str, Any], avail_height: float) -> list[dict[str, Any]]:
    """长表按行切成两半（第一半塞进当前页，剩下的留给下一页）。

    续页**重复表头**（``repeatHeader``）。
    """
    content = block["content"]
    header_height = float(content.get("headerHeight") or 0.0)
    row_heights = list(content.get("rowHeights") or [])
    rows = list(content.get("rows") or [])
    if not rows:
        return [block]
    repeat = bool(content.get("repeatHeader"))
    head_cost = header_height if repeat else 0.0
    used = 0.0
    count = 0
    for index, height in enumerate(row_heights):
        if used + height > avail_height - head_cost:
            break
        used += height
        count += 1
    if count <= 0:
        # 一行都放不下 → 让这一页只放表头（或空），下一页再放这一行。
        count = 0
    if count >= len(rows):
        return [block]
    first = dict(block)
    first["content"] = {**content, "rows": rows[:count], "rowHeights": row_heights[:count]}
    first["height"] = round(head_cost + used, 3)
    rest = dict(block)
    rest["content"] = {**content, "rows": rows[count:], "rowHeights": row_heights[count:]}
    rest["height"] = round(
        (header_height if repeat else 0.0) + sum(row_heights[count:]), 3
    )
    return [first, rest]


def _split_text_block(block: dict[str, Any], avail_height: float, width_mm: float) -> list[dict[str, Any]]:
    """超页高的文字 → 按行受控切开（不裁内容）。"""
    content = block["content"]
    text = text_of(content.get("text"))
    size = 12.0 if content.get("heading") else BODY_FONT_SIZE
    if measure_text_height_mm(text, width_mm, font_size=size) <= avail_height:
        return [block]
    # 二分找能塞下的最长前缀（中文可以在任意字符处断行）。
    low, high = 1, len(text)
    best = 0
    while low <= high:
        middle = (low + high) // 2
        candidate = text[:middle]
        height = measure_text_height_mm(candidate, width_mm, font_size=size)
        if height <= avail_height:
            best = middle
            low = middle + 1
        else:
            high = middle - 1
    if best <= 0:
        return [block]
    head = dict(block)
    head["content"] = {**content, "text": text[:best]}
    head["height"] = round(measure_text_height_mm(text[:best], width_mm, font_size=size), 3)
    tail = dict(block)
    tail["content"] = {**content, "text": text[best:]}
    tail["height"] = round(measure_text_height_mm(text[best:], width_mm, font_size=size), 3)
    return [head, tail]


def _split_block(block: dict[str, Any], avail_height: float, width_mm: float) -> list[dict[str, Any]]:
    """把一个放不下的块切成「这一页能放的部分」和「剩下的」。

    **受控**：切不出来（原子块）时**不裁** —— 交给调用方按「放不下就整块
    移到下一页、再不行就按可容纳高度缩放」处理。
    """
    kind = block.get("kind")
    if kind in {"table", "matrix", "pivot"}:
        return _split_table_block(block, avail_height)
    if kind == "text":
        return _split_text_block(block, avail_height, width_mm)
    return [block]


# --------------------------------------------------------------------------
# 分页
# --------------------------------------------------------------------------

def _fill_pages(
    blocks: list[dict[str, Any]],
    *,
    avail_height: float,
    width_mm: float,
    diagnostics: list[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """把块填进页（返回每一页的块列表）。

    **不空转**：任何情况下都不会因为放不下就多出一个空白页 —— 放不下就
    受控拆分，拆不动就换页或缩放，**内容不裁**。

    **拆分的去向**：切出来的**第一片留在当前页**，剩下的排到**下一页**。
    """
    pages: list[list[dict[str, Any]]] = [[]]
    force_new_page = False

    def used_height() -> float:
        items = pages[-1]
        if not items:
            return 0.0
        return sum(item["height"] for item in items) + BLOCK_GAP_MM * (len(items) - 1)

    def new_page() -> None:
        pages.append([])

    index = 0
    guard = 0
    max_iterations = len(blocks) * 60 + 400
    while index < len(blocks):
        guard += 1
        if guard > max_iterations:  # noqa: PLR2004 — 防死循环的硬上限
            diagnostics.append(
                {
                    "code": "PAGINATION_GUARD",
                    "message": "分页达到迭代上限，剩余内容已放到最后一页。",
                }
            )
            break

        block = blocks[index]
        index += 1

        if force_new_page and pages[-1]:
            new_page()
        force_new_page = False

        if block.get("breakBefore") and pages[-1]:
            new_page()

        if block["kind"] == "page_break":
            if pages[-1]:
                new_page()
            continue

        gap = BLOCK_GAP_MM if pages[-1] else 0.0
        remaining = avail_height - used_height() - gap

        # -- 放得下 ------------------------------------------------------
        if block["height"] <= remaining:
            pages[-1].append(block)
            if block.get("breakAfter") and index < len(blocks):
                new_page()
            continue

        # -- 整块放得下，只是当前页放不下 → 换页 ------------------------
        if block["height"] <= avail_height:
            if pages[-1]:
                new_page()
                # **这块还没排**（``index`` 上面已经自增过）：
                # 放回队列，下一轮在空页上重新排它。
                # 不放回的话这一块会被**静默丢掉** —— 内容丢失，
                # 而且页面上看不出任何痕迹（实测：A4 横向时折线图整块消失）。
                index -= 1
                continue
            pages[-1].append(block)
            if block.get("breakAfter") and index < len(blocks):
                new_page()
            continue

        # -- 比一整页还高 → 受控拆分 ------------------------------------
        budget = remaining if pages[-1] else avail_height
        pieces = _split_block(block, max(budget, 1.0), width_mm)
        if len(pieces) > 1 and pieces[0]["height"] > 0:
            pages[-1].append(pieces[0])
            blocks[index - 1 : index] = pieces[1:]
            index -= 1
            force_new_page = True
            continue

        # -- 拆不动（图表 / 图片）→ 等比缩放到一页内 ---------------------
        scaled = _scale_to_fit(block, avail_height, diagnostics)
        if scaled is not None:
            if pages[-1]:
                new_page()
            pages[-1].append(scaled)
            if block.get("breakAfter") and index < len(blocks):
                new_page()
            continue

        # -- 兜底：整块放到当前页（内容不裁） ---------------------------
        pages[-1].append(block)
        if block.get("breakAfter") and index < len(blocks):
            new_page()

    # 去掉末尾的空页（分页不该多出无内容的空白页）。
    while len(pages) > 1 and not pages[-1]:
        pages.pop()
    return pages


def _scale_to_fit(
    block: dict[str, Any], avail_height: float, diagnostics: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """图表 / 图片这类**不可拆**的块：等比缩放到一页内（内容不丢）。"""
    if block.get("kind") not in {"chart", "image"}:
        return None
    if block["height"] <= avail_height:
        return None
    scaled = dict(block)
    content = dict(block["content"])
    content["scale"] = round(avail_height / block["height"], 4)
    scaled["content"] = content
    scaled["height"] = round(avail_height, 3)
    diagnostics.append(
        {
            "code": "BLOCK_SCALED_TO_FIT",
            "regionId": block.get("regionId"),
            "message": (
                f"「{block.get('name')}」高度 {block['height']:.1f} 毫米超过单页可用高度，"
                "已等比缩放到一页内，内容没有丢。"
            ),
        }
    )
    return scaled


def paginate(
    snapshot: dict[str, Any],
    page_spec: dict[str, Any],
    *,
    regions: list[dict[str, Any]] | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """算出这份快照在**这套版式**下的分页结果。

    返回::

        {
          "pageSpec": {...},
          "box": {...毫米...},
          "pages": [{"index": 1, "items": [块...], "header": [...], "footer": [...]}],
          "toc": [{"level":1,"title":"...","regionId":"...","page":2}],
          "diagnostics": [...],
        }
    """
    diag: list[dict[str, Any]] = list(diagnostics or [])
    spec = dict(page_spec or {})
    box = content_box_mm(spec)
    avail = float(box["contentHeight"])
    width = float(box["contentWidth"])
    if avail <= 5.0:
        raise PaginationError(
            "页边距过大，正文没有可用高度了（请减小页边距或换更大的纸张）。",
            reason="no_content_height",
        )

    all_regions = regions if regions is not None else list(snapshot.get("regions") or [])
    flow_regions = [
        region
        for region in all_regions
        if isinstance(region, dict)
        and str(region.get("componentType") or "").upper()
        not in {"PAGE_HEADER", "PAGE_FOOTER"}
    ]

    # -- 页眉 / 页脚区域（按 repeat 语义） --------------------------------
    header_regions = [
        region
        for region in all_regions
        if isinstance(region, dict)
        and str(region.get("componentType") or "").upper() == "PAGE_HEADER"
    ]
    footer_regions = [
        region
        for region in all_regions
        if isinstance(region, dict)
        and str(region.get("componentType") or "").upper() == "PAGE_FOOTER"
    ]
    spec["hasHeader"] = bool(header_regions)
    spec["hasFooter"] = bool(footer_regions)
    box = content_box_mm(spec)
    avail = float(box["contentHeight"])
    width = float(box["contentWidth"])

    # -- 目录块 -----------------------------------------------------------
    toc_regions = [
        region
        for region in flow_regions
        if str(region.get("componentType") or "").upper() == "TOC"
    ]
    toc_region = toc_regions[0] if toc_regions else None
    toc_component = (
        (toc_region.get("component") if isinstance(toc_region.get("component"), dict) else {})
        if toc_region
        else {}
    )
    entries = _toc_entries(flow_regions, toc_component) if toc_region else []

    # -- 组块 -------------------------------------------------------------
    blocks: list[dict[str, Any]] = []
    toc_insert_at: int | None = None
    for region in flow_regions:
        component_type = str(region.get("componentType") or "").upper()
        if component_type == "TOC":
            # 目录块插到**它自己的区域位置**上（说明书：目录在正文最前面）。
            # 目录区域自己不产块，所以位置要在这里**记下来** ——
            # 事后按 regionId 去找块是找不到的（找不到就会退化成插到末尾）。
            if toc_insert_at is None:
                toc_insert_at = len(blocks)
            continue
        region_blocks = _blocks_for_region(region, width)
        if component_type == "REPEATER":
            break_between = bool(
                region.get("component", {}).get("pageBreakBetweenGroups")
                if isinstance(region.get("component"), dict)
                else False
            )
            for index, item in enumerate(region_blocks):
                if break_between and index > 0:
                    marker = _block("page_break", region, height=0.0)
                    blocks.append(marker)
                blocks.append(item)
            continue
        blocks.extend(region_blocks)

    # 目录块插到它自己的位置（区域顺序里的位置）
    if toc_region is not None:
        toc_placeholder = _toc_block(toc_region, entries, width)
        insert_at = toc_insert_at if toc_insert_at is not None else len(blocks)
        blocks.insert(insert_at, toc_placeholder)

    # -- 分页 + 目录页码回填（收敛有上限） --------------------------------
    pages: list[list[dict[str, Any]]] = []
    final_entries: list[dict[str, Any]] = []
    previous_state: tuple[Any, ...] | None = None
    for _ in range(TOC_MAX_PASSES):
        pages = _fill_pages(list(blocks), avail_height=avail, width_mm=width, diagnostics=diag)
        final_entries = [dict(entry) for entry in entries]
        for entry in final_entries:
            entry["page"] = _page_of_region(pages, entry["regionId"])
        if toc_region is not None:
            new_toc = _toc_block(toc_region, final_entries, width)
            for index, block in enumerate(blocks):
                if block.get("kind") == "toc":
                    blocks[index] = new_toc
                    break
        state = (
            len(pages),
            tuple((entry["regionId"], entry["page"]) for entry in final_entries),
            tuple(round(block.get("height", 0), 3) for block in blocks),
        )
        if state == previous_state:
            break
        previous_state = state
    else:
        diag.append(
            {
                "code": "TOC_NOT_CONVERGED",
                "regionId": str((toc_region or {}).get("regionId") or ""),
                "message": f"目录页码在 {TOC_MAX_PASSES} 轮内没有收敛，页码按最后一轮结果给出。",
            }
        )

    # -- 组装页（带页眉页脚） ---------------------------------------------
    total = len(pages)
    result_pages: list[dict[str, Any]] = []
    for index, items in enumerate(pages):
        page_number = index + 1
        result_pages.append(
            {
                "index": page_number,
                "items": items,
                "header": _slots_for(header_regions, page_number, total),
                "footer": _slots_for(footer_regions, page_number, total),
            }
        )

    return {
        "pageSpec": spec,
        "box": box,
        "pages": result_pages,
        "toc": final_entries,
        "diagnostics": diag,
    }


def _page_of_region(pages: list[list[dict[str, Any]]], region_id: str) -> int:
    """这个区域出现在第几页（1 基；没找到 = 0）。"""
    if not region_id:
        return 0
    for index, items in enumerate(pages):
        for block in items:
            if str(block.get("regionId") or "") == region_id:
                return index + 1
    return 0


def _slots_for(
    regions: list[dict[str, Any]], page_number: int, total: int
) -> list[dict[str, Any]]:
    """这一页的页眉 / 页脚内容（按 repeat 语义）。"""
    out: list[dict[str, Any]] = []
    for region in regions:
        placement = region.get("print") if isinstance(region.get("print"), dict) else {}
        repeat = str(placement.get("repeat") or "EVERY_PAGE").upper()
        show = True
        if repeat == "NONE":
            show = False
        elif repeat == "FIRST_PAGE":
            show = page_number == 1
        elif repeat == "LAST_PAGE":
            show = page_number == total
        if not show:
            continue
        payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
        component = region.get("component") if isinstance(region.get("component"), dict) else {}
        if str(region.get("componentType") or "").upper() == "PAGE_HEADER":
            out.append(
                {
                    "regionId": str(region.get("regionId") or ""),
                    "name": str(region.get("name") or ""),
                    "title": text_of(component.get("title") or payload.get("title") or region.get("name")),
                    "logoAssetRef": text_of(component.get("logoAssetRef") or payload.get("logoAssetRef")),
                    "repeat": repeat,
                }
            )
        else:
            out.append(
                {
                    "regionId": str(region.get("regionId") or ""),
                    "name": str(region.get("name") or ""),
                    "content": text_of(component.get("content") or payload.get("content")),
                    "showPageNumber": bool(
                        component.get("showPageNumber", payload.get("showPageNumber", False))
                    ),
                    "repeat": repeat,
                }
            )
    return out
