"""第六批：XLSX 渲染器 —— **单元格定位** + 原生图表。

**定位语义**（协议 ``SheetPlacement``）：``sheetName`` + **1 基**的
``row`` / ``column``。``B2`` 就是 ``row=2``、``column=2``；``B3`` 是
``row=3``、``column=2``。

**重叠与越界**：同一张表上两个区域占到同一格 → **报错**（不静默覆盖）；
预留范围越界 → **报错**。工作表名非法 → **报错**。

**数值语义**：

* 数值写成**真数值**（不是字符串）；0 保留 0；
* 缺失（``None``）写成**空单元格** —— **不变成 0**；
* 日期按列格式写成日期；
* 以 ``=`` 开头的文本**不当公式执行**（强制写成文本）。

**图表**：用 openpyxl 的**原生图表**（折线 / 柱状 / 饼图），
不是图片 —— Excel 里能改数据、能看源数据。
"""
from __future__ import annotations

import io
import os
import tempfile
from datetime import date, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.drawing.image import Image as XlsxImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from app.services.export_renderers.chart_images import render_chart_png
from app.services.export_renderers.common import text_of
from app.services.page_layout_service import PageLayoutError, normalize_sheet_placement

#: 没有指定 Excel 定位时的**默认工作表**与起始锚点。
DEFAULT_SHEET_NAME = "报表"
DEFAULT_START_ROW = 1
DEFAULT_START_COLUMN = 1

#: 默认工作表里，每往下一个区域，行号往后挪多少（留一行空隙）。
DEFAULT_ROW_STEP_GAP = 1

#: 第七批十种新图型：Excel 里**没有原生等价** —— 走登记过的静态降级
#: （服务端出图 → 贴进工作表）。图型与页面用的是同一份数据。
_STATIC_FALLBACK_CHART_KINDS = frozenset(
    {
        "STACKED_AREA",
        "SCATTER",
        "BUBBLE",
        "HISTOGRAM",
        "BOXPLOT",
        "HEATMAP",
        "RADAR",
        "GAUGE",
        "WATERFALL",
        "COMBO",
    }
)

#: 图表浮动对象压住的格子跨度（18cm × 9cm 换算成默认列宽/行高）。
CHART_COLUMN_SPAN = 11
CHART_ROW_SPAN = 18

#: 表头样式。
_HEAD_FONT = Font(bold=True)
_HEAD_FILL = PatternFill("solid", fgColor="F1F5F9")
_THIN = Side(style="thin", color="CBD5E1")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)


class XlsxRenderError(Exception):
    """XLSX 生成不了（定位冲突 / 越界 / 非法表名）。"""

    def __init__(self, message: str, *, reason: str = "xlsx_render_failed") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


def _write_text(cell, value: Any) -> None:
    """写文本：**以 ``=`` 开头也只当文本**，不执行公式。"""
    text = text_of(value)
    cell.value = text
    if text.startswith("="):
        cell.data_type = "s"


def _write_value(cell, value: Any, number_format: str | None = None) -> None:
    """写一个数据格：数值是数值，缺失是空，文本不执行。"""
    if value is None:
        cell.value = None
        return
    if isinstance(value, bool):
        cell.value = value
        return
    if isinstance(value, (int, float)):
        cell.value = value
        if number_format:
            cell.number_format = number_format
        return
    if isinstance(value, (datetime, date)):
        cell.value = value
        cell.number_format = number_format or ("yyyy-mm-dd hh:mm" if isinstance(value, datetime) else "yyyy-mm-dd")
        return
    text = text_of(value)
    if text == "":
        cell.value = None
        return
    # 显示串里带单位的，先试数值（保 ``12.50`` 这种数字型），失败再写文本。
    try:
        cell.value = float(text)
        if number_format:
            cell.number_format = number_format
        return
    except ValueError:
        pass
    _write_text(cell, text)


def _column_widths(sheet: Worksheet, columns: list[dict[str, Any]], start_column: int) -> None:
    for index, column in enumerate(columns):
        label = text_of(column.get("label")) or f"列{index + 1}"
        sheet.column_dimensions[get_column_letter(start_column + index)].width = min(
            max(len(label) * 2 + 4, 10), 40
        )


def _find_sheet(workbook: Workbook, name: str) -> Worksheet:
    if name in workbook.sheetnames:
        return workbook[name]
    return workbook.create_sheet(title=name)


def _check_anchor(
    occupied: dict[str, set[tuple[int, int]]],
    sheet_name: str,
    row: int,
    column: int,
    row_span: int,
    column_span: int,
    region_name: str,
) -> None:
    """占位检查：同一张表的同一格不能被两个区域占用。"""
    cells = occupied.setdefault(sheet_name, set())
    for r in range(row, row + max(row_span, 1)):
        for c in range(column, column + max(column_span, 1)):
            if (r, c) in cells:
                raise XlsxRenderError(
                    f"「{region_name}」要放到工作表「{sheet_name}」的 "
                    f"{get_column_letter(column)}{row}，和另一块内容重叠了。"
                    "请调整锚点或预留范围。",
                    reason="xlsx_anchor_overlap",
                )
            cells.add((r, c))


def _extent(
    rows: int,
    cols: int,
    floats: list[tuple[int, int, int, int]] | None = None,
) -> dict[str, Any]:
    """一个区域**实际**占的范围。

    ``rows`` / ``cols`` = 真实写进单元格的行列数；
    ``floats`` = 浮动对象（图表、图片）压住的格子框 —— 它们没有单元格，
    但会把下面的内容盖住，所以也要算进占位。
    """
    return {
        "rows": max(int(rows), 1),
        "cols": max(int(cols), 1),
        "floats": list(floats or []),
    }


def _mark_occupied(
    occupied: dict[str, set[tuple[int, int]]],
    sheet_name: str,
    row: int,
    column: int,
    rows: int,
    cols: int,
) -> None:
    """把**实际写入**的范围也记成已占位。

    只按「声明的预留框」判重叠是不够的：内容写出来可能比预留大（图表的
    源数据表就可能比预留的行数长），这时后放的区域会落进已经写好的内容里
    悄悄盖掉 —— 正是说明书第 10 步「导出位置不要重叠」要防的事。
    """
    cells = occupied.setdefault(sheet_name, set())
    for r in range(row, row + max(rows, 1)):
        for c in range(column, column + max(cols, 1)):
            cells.add((r, c))


def _table_payload_rows(payload: dict[str, Any], columns: list[dict[str, Any]]) -> list[list[Any]]:
    """表格的**原始值**行（不是显示串）：数值保持数值、缺失保持 None。"""
    visible = payload.get("visibleRows")
    if not isinstance(visible, list):
        visible = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    rows: list[list[Any]] = []
    for row in visible:
        if not isinstance(row, dict):
            continue
        cells: list[Any] = []
        for column in columns:
            field = str(column.get("fieldRef") or "")
            cells.append(row.get(field))
        rows.append(cells)
    return rows


def _column_number_format(column: dict[str, Any]) -> str | None:
    fmt = column.get("format")
    if not isinstance(fmt, dict):
        return None
    precision = fmt.get("precision")
    kind = str(fmt.get("kind") or "").upper()
    if kind in {"NUMBER", "DECIMAL"} or isinstance(precision, int):
        try:
            return f"0.{int(precision)}f" if isinstance(precision, int) else "0.##"
        except (TypeError, ValueError):
            return None
    if kind in {"PERCENT", "PERCENTAGE"}:
        return "0.00%"
    if kind in {"DATETIME", "DATE"}:
        return "yyyy-mm-dd hh:mm" if kind == "DATETIME" else "yyyy-mm-dd"
    return None


def render_xlsx(
    snapshot: dict[str, Any],
    *,
    title: str = "报表",
    regions: list[dict[str, Any]] | None = None,
    toc_entries: list[dict[str, Any]] | None = None,
) -> bytes:
    """把这份快照渲染成 XLSX 字节。

    ``toc_entries`` 是**分页引擎算出的目录条目**（章节名 + 页码）。
    XLSX 本身不分页，所以只列章节名、不写页码；但**章节名不能丢** ——
    目录块在表里只剩一行标题、收录的章节全没了，就是静默缺失。
    """
    all_regions = regions if regions is not None else list(snapshot.get("regions") or [])
    workbook = Workbook()
    # 默认工作表先建好（Excel 至少要有一个表）。
    default_sheet = workbook.active
    default_sheet.title = DEFAULT_SHEET_NAME

    occupied: dict[str, set[tuple[int, int]]] = {}
    default_row = DEFAULT_START_ROW
    placed_sheets: set[str] = set()

    for region in all_regions:
        if not isinstance(region, dict):
            continue
        component_type = str(region.get("componentType") or "").upper()
        if component_type in {"PAGE_HEADER", "PAGE_FOOTER", "PAGE_BREAK"}:
            # 打印概念在表格里没有对应物 —— 按登记的静态降级处理。
            continue
        placement = region.get("sheet") if isinstance(region.get("sheet"), dict) else None
        if placement:
            # **先按协议校验**：非法表名 / 越界锚点在这里明确报错，
            # 不静默当成"没定位"。
            try:
                checked = normalize_sheet_placement(placement)
            except PageLayoutError as exc:
                raise XlsxRenderError(
                    f"「{region.get('name') or region.get('regionId')}」的 Excel 定位不合法：{exc.message}",
                    reason=exc.reason,
                ) from exc
            sheet_name = str(checked["sheetName"])
            row = int(checked["row"])
            column = int(checked["column"])
            row_span = int(checked.get("rowSpan") or 0)
            column_span = int(checked.get("columnSpan") or 0)
        else:
            sheet_name = DEFAULT_SHEET_NAME
            row = default_row
            column = DEFAULT_START_COLUMN
            row_span = 0
            column_span = 0

        if sheet_name != DEFAULT_SHEET_NAME:
            placed_sheets.add(sheet_name)
        sheet = _find_sheet(workbook, sheet_name)
        _check_anchor(
            occupied,
            sheet_name,
            row,
            column,
            row_span,
            column_span,
            str(region.get("name") or region.get("regionId") or ""),
        )

        extent = _write_region(
            sheet,
            region,
            row=row,
            column=column,
            row_span=row_span,
            column_span=column_span,
            toc_entries=toc_entries,
        )
        consumed = int(extent["rows"])
        # **实际写入的范围也要占位**：声明的预留框可能小于真实内容，
        # 只按预留框判重叠会漏掉「后来者压在已有内容上」的情况。
        _mark_occupied(
            occupied, sheet_name, row, column, consumed, int(extent["cols"])
        )
        for box in extent.get("floats") or []:
            r1, c1, r2, c2 = box
            _mark_occupied(occupied, sheet_name, r1, c1, r2 - r1 + 1, c2 - c1 + 1)
        if not placement:
            next_row = row + consumed + DEFAULT_ROW_STEP_GAP
            for box in extent.get("floats") or []:
                # 浮动对象下面不能压内容：默认流要跨过它。
                next_row = max(next_row, box[2] + 1 + DEFAULT_ROW_STEP_GAP)
            default_row = next_row

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _write_region(
    sheet: Worksheet,
    region: dict[str, Any],
    *,
    row: int,
    column: int,
    row_span: int,
    column_span: int,
    toc_entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """把一个区域写进表里，返回**实际占用**（行数 / 列数 / 浮动对象框）。"""
    component_type = str(region.get("componentType") or "").upper()
    payload = region.get("payload") if isinstance(region.get("payload"), dict) else {}
    name = text_of(region.get("name"))

    if component_type == "TEXT":
        cell = sheet.cell(row=row, column=column)
        _write_text(cell, payload.get("rendered") or region.get("component", {}).get("content") or "")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        return _extent(rows=1, cols=1)

    if component_type in {"METRIC_CARD", "METRIC_GROUP"}:
        cell = sheet.cell(row=row, column=column)
        _write_text(cell, text_of(payload.get("label") or name))
        value_cell = sheet.cell(row=row, column=column + 1)
        _write_value(value_cell, payload.get("value"), payload.get("unit") and None)
        if payload.get("unit"):
            unit_cell = sheet.cell(row=row, column=column + 2)
            _write_text(unit_cell, payload.get("unit"))
        row_cursor = row + 1
        for item in payload.get("metrics") or []:
            if not isinstance(item, dict):
                continue
            _write_text(sheet.cell(row=row_cursor, column=column), text_of(item.get("label")))
            _write_value(sheet.cell(row=row_cursor, column=column + 1), item.get("value"))
            _write_text(sheet.cell(row=row_cursor, column=column + 2), item.get("unit"))
            row_cursor += 1
        return _extent(rows=max(row_cursor - row, 1), cols=3)

    if component_type == "TABLE":
        columns = [item for item in (payload.get("columns") or []) if isinstance(item, dict)]
        rows = _table_payload_rows(payload, columns)
        header_cursor = row
        for index, table_column in enumerate(columns):
            cell = sheet.cell(row=header_cursor, column=column + index)
            _write_text(cell, table_column.get("label"))
            cell.font = _HEAD_FONT
            cell.fill = _HEAD_FILL
            cell.border = _BORDER
        _column_widths(sheet, columns, column)
        row_cursor = header_cursor + 1
        for row_values in rows:
            for index, value in enumerate(row_values):
                number_format = _column_number_format(columns[index]) if index < len(columns) else None
                cell = sheet.cell(row=row_cursor, column=column + index)
                _write_value(cell, value, number_format)
                cell.border = _BORDER
            row_cursor += 1
        return _extent(rows=max(row_cursor - row, 1), cols=max(len(columns), 1))

    if component_type in {"MATRIX", "PIVOT_TABLE"}:
        columns = [text_of(item) for item in (payload.get("columns") or [])]
        row_cursor = row
        for index, label in enumerate(columns):
            cell = sheet.cell(row=row_cursor, column=column + index)
            _write_text(cell, label)
            cell.font = _HEAD_FONT
            cell.fill = _HEAD_FILL
            cell.border = _BORDER
        row_cursor += 1
        source_rows = payload.get("rows") or []
        for source in source_rows:
            if not isinstance(source, dict):
                continue
            cells = source.get("cells") if isinstance(source.get("cells"), list) else []
            for index, cell_payload in enumerate(cells):
                if not isinstance(cell_payload, dict):
                    continue
                value = cell_payload.get("value")
                if value is None:
                    display = cell_payload.get("display")
                    value = display if display not in (None, "") else None
                cell = sheet.cell(row=row_cursor, column=column + index)
                _write_value(cell, value)
                cell.border = _BORDER
            row_cursor += 1
        return _extent(rows=max(row_cursor - row, 1), cols=max(len(columns), 1))

    if component_type == "CHART":
        # 第七批：十种新图型在 Excel 里**没有原生等价** —— 走登记过的
        # 静态降级（服务端出图 → 贴进工作表）。图型与页面用的是同一份数据。
        chart_kind = str(payload.get("chartKind") or "LINE").strip().upper()
        if chart_kind in _STATIC_FALLBACK_CHART_KINDS:
            png = render_chart_png(payload, width_px=1200, title=name)
            if png:
                try:
                    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
                        handle.write(png)
                        temp_path = handle.name
                    image = XlsxImage(temp_path)
                    image.width = 520
                    image.height = 300
                    sheet.add_image(image, f"{get_column_letter(column)}{row}")
                    return _extent(
                        rows=16,
                        cols=8,
                        floats=[(row, column, row + 15, column + 7)],
                    )
                except Exception:  # noqa: BLE001 — 贴不进去就写登记过的说明
                    _write_text(
                        sheet.cell(row=row, column=column),
                        f"[图表] {title}（静态降级：{chart_kind} 在 Excel 里以图片呈现，写入失败）",
                    )
                    return _extent(rows=1, cols=1)
            _write_text(
                sheet.cell(row=row, column=column),
                f"[图表] {title}（{chart_kind} 没有可绘制的数值数据）",
            )
            return _extent(rows=1, cols=1)
        return _write_chart(sheet, region, payload, row=row, column=column, title=name)

    if component_type in ("MAP", "GANTT", "DIAGRAM"):
        # 第七批：地图 / 甘特 / 关系图在 Excel 里以**结构化表格**呈现
        # （登记过的静态降级）：数据在、看得见，不静默丢块。
        return _write_extended_table(sheet, region, payload, row=row, column=column, title=name)

    if component_type == "PLUGIN":
        _write_text(sheet.cell(row=row, column=column), f"[插件] {title}（Excel 不支持插件输出）")
        return _extent(rows=1, cols=1)

    if component_type == "TIMELINE":
        row_cursor = row
        for item in payload.get("events") or []:
            if not isinstance(item, dict):
                continue
            _write_text(sheet.cell(row=row_cursor, column=column), item.get("time") or item.get("timestamp"))
            _write_text(sheet.cell(row=row_cursor, column=column + 1), item.get("label"))
            _write_text(sheet.cell(row=row_cursor, column=column + 2), item.get("category"))
            row_cursor += 1
        return _extent(rows=max(row_cursor - row, 1), cols=3)

    if component_type == "REPEATER":
        row_cursor = row
        for group in payload.get("groups") or []:
            if not isinstance(group, dict):
                continue
            _write_text(sheet.cell(row=row_cursor, column=column), group.get("label") or group.get("key"))
            row_cursor += 1
            children = group.get("children") if isinstance(group.get("children"), dict) else {}
            for child_id, child in children.items():
                if not isinstance(child, dict):
                    continue
                _write_text(sheet.cell(row=row_cursor, column=column + 1), child.get("name") or child_id)
                _write_text(sheet.cell(row=row_cursor, column=column + 2), child.get("rendered"))
                row_cursor += 1
        return _extent(rows=max(row_cursor - row, 1), cols=3)

    if component_type == "TOC":
        # 表格里没有分页 —— 登记的静态降级：只列章节名，不写页码。
        # 条目来自**分页引擎算出的目录**（传进来），不来自区域载荷 ——
        # 区域载荷里根本没有 entries，只写标题行等于把目录丢了。
        entries = toc_entries if toc_entries is not None else (payload.get("entries") or [])
        row_cursor = row
        _write_text(sheet.cell(row=row_cursor, column=column), "目录（Excel 无分页，页码不适用）")
        row_cursor += 1
        for entry in entries:
            if isinstance(entry, dict):
                _write_text(sheet.cell(row=row_cursor, column=column), entry.get("title"))
                row_cursor += 1
        return _extent(rows=max(row_cursor - row, 1), cols=1)

    if component_type == "IMAGE":
        png = render_chart_png({}, width_px=10)  # 占位：图片资源走 assetRef
        src = text_of(payload.get("src"))
        if src and os.path.exists(src):
            try:
                image = XlsxImage(src)
                image.width = int(payload.get("width") or 320)
                image.height = int(payload.get("height") or 180)
                sheet.add_image(image, f"{get_column_letter(column)}{row}")
                return _extent(
                    rows=max(row_span or 12, 1),
                    cols=max(column_span or 6, 1),
                    floats=[(row, column, row + max(row_span or 12, 1) - 1, column + max(column_span or 6, 1) - 1)],
                )
            except Exception:  # noqa: BLE001 — 图片放不进去就写占位说明
                pass
        _write_text(sheet.cell(row=row, column=column), f"[图片] {name}")
        return _extent(rows=1, cols=1)

    if component_type in {"DIVIDER", "SPACER", "LEGEND"}:
        if component_type == "LEGEND":
            row_cursor = row
            for item in payload.get("items") or []:
                if not isinstance(item, dict):
                    continue
                _write_text(sheet.cell(row=row_cursor, column=column), item.get("label"))
                row_cursor += 1
            return _extent(rows=max(row_cursor - row, 1), cols=1)
        return _extent(rows=1, cols=1)

    # 不认识的组件：登记的静态降级 —— 写明「该组件在 Excel 中没有对应呈现」。
    _write_text(sheet.cell(row=row, column=column), f"[{component_type}] {name}")
    return _extent(rows=1, cols=1)


def _write_extended_table(
    sheet: Worksheet,
    region: dict[str, Any],
    payload: dict[str, Any],
    *,
    row: int,
    column: int,
    title: str,
) -> dict[str, Any]:
    """第七批组件在 Excel 里的**结构化表格**（登记过的静态降级）。

    地图 / 甘特 / 关系图在 Excel 里没有等价物 —— 这里把它们的
    **真实数据**写成表：数据在、看得见，不静默丢块。
    """
    component_type = str(region.get("componentType") or "").upper()
    header: list[str] = []
    rows: list[list[str]] = []
    if component_type == "MAP":
        map_payload = payload.get("map") if isinstance(payload.get("map"), dict) else {}
        if str(map_payload.get("mode") or "").upper() == "CHOROPLETH":
            header = ["区域", "地区代码", "数值"]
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
            header = ["点位", "经度", "纬度", "数值"]
            rows = [
                [
                    text_of(item.get("name")),
                    text_of(item.get("longitude")),
                    text_of(item.get("latitude")),
                    "—" if item.get("value") is None else text_of(item.get("value")),
                ]
                for item in (map_payload.get("points") or [])
                if isinstance(item, dict)
            ]
    elif component_type == "GANTT":
        gantt = payload.get("gantt") if isinstance(payload.get("gantt"), dict) else {}
        header = ["任务", "开始", "结束", "进度", "依赖"]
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
    elif component_type == "DIAGRAM":
        diagram = payload.get("diagram") if isinstance(payload.get("diagram"), dict) else {}
        header = ["类型", "标识", "名称", "关系"]
        for node in diagram.get("nodes") or []:
            if isinstance(node, dict):
                rows.append(["节点", text_of(node.get("id")), text_of(node.get("label")), ""])
        for edge in diagram.get("edges") or []:
            if isinstance(edge, dict):
                rows.append(
                    [
                        "连线",
                        f"{text_of(edge.get('from'))} → {text_of(edge.get('to'))}",
                        text_of(edge.get("label")),
                        text_of(edge.get("direction")),
                    ]
                )
    if not header:
        _write_text(sheet.cell(row=row, column=column), f"[{component_type}] {title}")
        return _extent(rows=1, cols=1)
    for index, label in enumerate(header):
        _write_text(sheet.cell(row=row, column=column + index), label)
    for row_index, values in enumerate(rows):
        for col_index, value in enumerate(values):
            _write_text(sheet.cell(row=row + 1 + row_index, column=column + col_index), value)
    return _extent(rows=max(len(rows) + 1, 1), cols=len(header))


def _write_chart(
    sheet: Worksheet,
    region: dict[str, Any],
    payload: dict[str, Any],
    *,
    row: int,
    column: int,
    title: str,
) -> dict[str, Any]:
    """写一个**原生 Excel 图表**（折线 / 柱状 / 饼图）。

    **两种载荷形状都要支持**：

    * 多系列 —— ``series: [{name, values[]}]``；
    * 单系列 —— ``xLabels[]`` + ``yValues[]``（页面上的图表默认就是这个形状）。

    两种形状先归一成 ``series_values`` / ``series_names``，后面只按归一后的
    结构写 —— 少了归一这一步，单系列分支会读到根本没绑定的变量。
    """
    labels = [text_of(item) for item in (payload.get("xLabels") or [])]
    series_list = payload.get("series") if isinstance(payload.get("series"), list) else []
    series_values: list[list[Any]] = []
    series_names: list[str] = []
    if series_list:
        for item in series_list:
            if not isinstance(item, dict):
                continue
            raw = item.get("values") if isinstance(item.get("values"), list) else item.get("data")
            series_values.append(list(raw or []))
            series_names.append(text_of(item.get("name") or item.get("label") or ""))
    else:
        flat = list(payload.get("yValues") or [])
        if flat:
            series_values.append(flat)
            series_names.append(text_of(payload.get("yField") or payload.get("yLabel") or "数值"))
    if not labels or not series_values:
        _write_text(sheet.cell(row=row, column=column), f"[图表] {title}（没有可绘制的数值数据）")
        return _extent(rows=1, cols=1)

    kind = str(payload.get("chartKind") or "LINE").strip().upper()
    # 数据区：表头 + 数据行，写在图表左侧，图表锚在指定位置。
    data_start_row = row
    data_col = column
    header_row = data_start_row
    _write_text(sheet.cell(row=header_row, column=data_col), "类别")
    if len(series_values) == 1:
        _write_text(sheet.cell(row=header_row, column=data_col + 1), series_names[0] if series_names else "数值")
        for index, label in enumerate(labels):
            _write_text(sheet.cell(row=header_row + 1 + index, column=data_col), label)
            _write_value(sheet.cell(row=header_row + 1 + index, column=data_col + 1), series_values[0][index])
        last_row = header_row + len(labels)
        categories = Reference(sheet, min_col=data_col, min_row=header_row + 1, max_row=last_row)
        data_ref = Reference(sheet, min_col=data_col + 1, min_row=header_row, max_row=last_row)
    else:
        for index, name in enumerate(series_names):
            _write_text(sheet.cell(row=header_row, column=data_col + 1 + index), name or f"系列{index + 1}")
        for row_index, label in enumerate(labels):
            _write_text(sheet.cell(row=header_row + 1 + row_index, column=data_col), label)
            for series_index, row_values in enumerate(series_values):
                value = row_values[row_index] if row_index < len(row_values) else None
                _write_value(sheet.cell(row=header_row + 1 + row_index, column=data_col + 1 + series_index), value)
        last_row = header_row + len(labels)
        categories = Reference(sheet, min_col=data_col, min_row=header_row + 1, max_row=last_row)
        data_ref = Reference(
            sheet, min_col=data_col + 1, max_col=data_col + len(series_values), min_row=header_row, max_row=last_row
        )

    if kind == "PIE":
        # 饼图**只吃一个系列** —— 多系列时取第一条，别让 Excel 侧报错。
        chart = PieChart()
        chart.title = title
        pie_ref = Reference(
            sheet, min_col=data_col + 1, max_col=data_col + 1, min_row=header_row, max_row=last_row
        )
        chart.add_data(pie_ref, titles_from_data=True)
        chart.set_categories(categories)
    elif kind == "BAR":
        chart = BarChart()
        chart.type = "col"
        chart.title = title
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(categories)
    else:
        chart = LineChart()
        chart.title = title
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(categories)
    unit = text_of(payload.get("unit"))
    if unit:
        chart.y_axis.title = unit
    chart.width = 18
    chart.height = 9

    anchor_row = max(row + max(len(labels) + 2, 10), row + 1)
    anchor_column = column + len(series_values) + 2
    anchor = f"{get_column_letter(anchor_column)}{anchor_row}"
    sheet.add_chart(chart, anchor)
    # 图表是浮动对象：它压住的格子也算占位，后面的区域不能落在它下面。
    # 尺寸换算：默认列宽 8.43 字 ≈ 1.69cm，默认行高 15pt ≈ 0.53cm。
    float_box = (
        anchor_row,
        anchor_column,
        anchor_row + CHART_ROW_SPAN - 1,
        anchor_column + CHART_COLUMN_SPAN - 1,
    )
    return _extent(
        rows=max(len(labels) + 2, 10),
        cols=len(series_values) + 1,
        floats=[float_box],
    )
