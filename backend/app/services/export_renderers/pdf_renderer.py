"""第六批：PDF 渲染器 —— 按**同一份分页结果**逐页画。

**为什么不用 reportlab 的自动分页**：它的自动拆表跟我们要的
「续页重复表头」「区域前分页」「尽量整块」不是一套规则，而且**页码**要
在目录回填后重算。改成**先算好分页、再逐页画**，PDF 与打印预览、
HTML 输出就落在**同一份页码**上。

**绘制方式**：正文区按毫米定位，页眉页脚画在页边距里（不压正文）。

**中文**：用系统嵌入式中文字体（``common.register_fonts``），
找不到就**明确报错**，不出一份方框字。
"""
from __future__ import annotations

import io
from typing import Any

from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import A3, A4, LETTER
from reportlab.pdfgen import canvas as pdfcanvas

from app.services.export_renderers.chart_images import render_chart_png
from app.services.export_renderers.common import (
    BODY_FONT_SIZE,
    CELL_PADDING_MM,
    TABLE_FONT_SIZE,
    cjk_bold_font_name,
    cjk_font_name,
    escape_xml,
    measure_text_height_mm,
    mm_to_pt,
    pt_to_mm,
    text_of,
)
from app.services.page_layout_service import paper_size_mm

#: 页面尺寸表（reportlab 自带）。
_PAGESIZES = {"A4": A4, "A3": A3, "LETTER": LETTER}

#: 配色。
_COLOR_TEXT = HexColor("#1f2937")
_COLOR_MUTED = HexColor("#64748b")
_COLOR_LINE = HexColor("#cbd5e1")
_COLOR_HEAD_BG = HexColor("#f1f5f9")
_COLOR_CARD_LINE = HexColor("#e2e8f0")


def _paragraph_style(font_size: float, *, bold: bool = False, color: Color | None = None):
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle(
        name="body",
        fontName=cjk_bold_font_name() if bold else cjk_font_name(),
        fontSize=font_size,
        leading=font_size * 1.45,
        spaceBefore=0,
        spaceAfter=0,
        textColor=color or _COLOR_TEXT,
    )


def _draw_text(
    canvas: pdfcanvas.Canvas,
    text: str,
    x_pt: float,
    y_top_pt: float,
    width_pt: float,
    *,
    font_size: float = BODY_FONT_SIZE,
    bold: bool = False,
    color: Color | None = None,
) -> float:
    """画一段自动换行的文字，返回**实际占高**（点）。"""
    from reportlab.platypus import Paragraph

    para = Paragraph(escape_xml(text), _paragraph_style(font_size, bold=bold, color=color))
    _, height = para.wrap(width_pt, 20000.0)
    para.drawOn(canvas, x_pt, y_top_pt - height)
    return height


def _draw_table(
    canvas: pdfcanvas.Canvas,
    block: dict[str, Any],
    x_pt: float,
    y_top_pt: float,
    width_pt: float,
) -> float:
    """画一张表（表头 + 数据行），返回占高（点）。"""
    content = block.get("content") or {}
    widths_mm = list(content.get("widths") or [])
    header_rows = list(content.get("headerRows") or [])
    rows = list(content.get("rows") or [])
    row_heights = list(content.get("rowHeights") or [])
    if not widths_mm:
        widths_mm = [max(width_pt / max(len(header_rows[0]) if header_rows else 1, 1) / mm_to_pt(1), 10.0)]
    widths_pt = [mm_to_pt(value) for value in widths_mm]
    scale = width_pt / max(sum(widths_pt), 0.001)
    widths_pt = [value * scale for value in widths_pt]

    y = y_top_pt
    # -- 表头 ---------------------------------------------------------
    for header in header_rows:
        row_height = 0.0
        cells: list[float] = []
        for index, width in enumerate(widths_pt):
            text = text_of(header[index]) if index < len(header) else ""
            height = _measure(text, width, TABLE_FONT_SIZE)
            cells.append(height)
            row_height = max(row_height, height)
        row_height = max(row_height + mm_to_pt(CELL_PADDING_MM * 2), mm_to_pt(6.0))
        canvas.setFillColor(_COLOR_HEAD_BG)
        canvas.setStrokeColor(_COLOR_LINE)
        canvas.setLineWidth(0.5)
        x = x_pt
        for index, width in enumerate(widths_pt):
            canvas.rect(x, y - row_height, width, row_height, stroke=1, fill=1)
            text = text_of(header[index]) if index < len(header) else ""
            _draw_text(
                canvas, text, x + mm_to_pt(CELL_PADDING_MM), y - mm_to_pt(CELL_PADDING_MM),
                width - mm_to_pt(CELL_PADDING_MM * 2), font_size=TABLE_FONT_SIZE, bold=True,
            )
            x += width
        y -= row_height

    # -- 数据行 --------------------------------------------------------
    for row_index, row in enumerate(rows):
        declared = row_heights[row_index] if row_index < len(row_heights) else 6.0
        row_height = max(mm_to_pt(declared), mm_to_pt(5.0))
        x = x_pt
        for index, width in enumerate(widths_pt):
            text = text_of(row[index]) if index < len(row) else ""
            canvas.setStrokeColor(_COLOR_LINE)
            canvas.setLineWidth(0.4)
            canvas.rect(x, y - row_height, width, row_height, stroke=1, fill=0)
            _draw_text(
                canvas, text, x + mm_to_pt(CELL_PADDING_MM), y - mm_to_pt(CELL_PADDING_MM),
                width - mm_to_pt(CELL_PADDING_MM * 2), font_size=TABLE_FONT_SIZE,
            )
            x += width
        y -= row_height
    return y_top_pt - y


def _measure(text: str, width_pt: float, font_size: float) -> float:
    """一段文字在给定宽度下占多高（点）。"""
    from reportlab.platypus import Paragraph

    if not str(text or "").strip():
        return font_size * 1.2
    para = Paragraph(escape_xml(text), _paragraph_style(font_size))
    _, height = para.wrap(width_pt, 20000.0)
    return height


def _draw_block(
    canvas: pdfcanvas.Canvas,
    block: dict[str, Any],
    x_pt: float,
    y_top_pt: float,
    width_pt: float,
    width_mm: float,
) -> float:
    """画一个块，返回**消耗掉的高度**（点）。"""
    kind = str(block.get("kind") or "")
    content = block.get("content") or {}
    name = text_of(block.get("name"))

    if kind == "text":
        text = text_of(content.get("text"))
        if not text.strip():
            return 0.0
        size = 12.0 if content.get("heading") else BODY_FONT_SIZE
        return _draw_text(
            canvas, text, x_pt, y_top_pt, width_pt, font_size=size, bold=bool(content.get("heading"))
        )

    if kind == "metric":
        pad = mm_to_pt(3.0)
        height = mm_to_pt(float(block.get("height") or 26.0))
        canvas.setStrokeColor(_COLOR_CARD_LINE)
        canvas.setLineWidth(0.6)
        canvas.roundRect(x_pt, y_top_pt - height, width_pt, height, mm_to_pt(1.5), stroke=1, fill=0)
        y = y_top_pt - pad
        y -= _draw_text(
            canvas, text_of(content.get("label") or name), x_pt + pad, y, width_pt - pad * 2,
            font_size=9.0, color=_COLOR_MUTED,
        )
        y -= 1.0
        value_text = f"{text_of(content.get('value'))} {text_of(content.get('unit'))}".strip()
        y -= _draw_text(
            canvas, value_text, x_pt + pad, y, width_pt - pad * 2, font_size=16.0, bold=True,
        )
        for item in content.get("metrics") or []:
            if not isinstance(item, dict):
                continue
            line = f"{text_of(item.get('label'))}：{text_of(item.get('value'))} {text_of(item.get('unit'))}".strip()
            y -= _draw_text(canvas, line, x_pt + pad, y, width_pt - pad * 2, font_size=8.5, color=_COLOR_MUTED)
        return y_top_pt - y

    if kind == "chart":
        # 第七批：新图型的数据在载荷的**别的键**里 —— 整份载荷交给出图器。
        chart_content = content
        payload = content.get("payload")
        if isinstance(payload, dict) and payload:
            chart_content = dict(payload)
            chart_content.setdefault("chartKind", content.get("chartKind"))
            chart_content.setdefault("unit", content.get("unit"))
            chart_content.setdefault("title", content.get("title"))
            if not chart_content.get("xLabels"):
                chart_content["xLabels"] = content.get("xLabels") or []
            if not chart_content.get("yValues"):
                chart_content["yValues"] = content.get("yValues") or []
            if not chart_content.get("series"):
                chart_content["series"] = content.get("series") or []
        png = render_chart_png(chart_content, width_px=1600, title=content.get("title") or "")
        if not png:
            _draw_text(
                canvas, f"图表「{name}」在 PDF 中无法呈现（没有可绘制的数值数据）。",
                x_pt, y_top_pt, width_pt, font_size=9.0, color=_COLOR_MUTED,
            )
            return mm_to_pt(8.0)
        from reportlab.lib.utils import ImageReader

        height_pt = mm_to_pt(float(block.get("height") or 60.0))
        reader = ImageReader(io.BytesIO(png))
        canvas.drawImage(reader, x_pt, y_top_pt - height_pt, width=width_pt, height=height_pt)
        return height_pt

    if kind in {"table", "matrix", "pivot"}:
        caption = name
        y = y_top_pt
        if caption:
            y -= _draw_text(canvas, caption, x_pt, y, width_pt, font_size=9.0, color=_COLOR_MUTED)
            y -= 2.0
        return (y_top_pt - y) + _draw_table(canvas, block, x_pt, y, width_pt)

    if kind == "timeline":
        y = y_top_pt
        for item in content.get("events") or []:
            if not isinstance(item, dict):
                continue
            line = f"{text_of(item.get('time'))}　{text_of(item.get('label'))}　{text_of(item.get('category'))}".strip()
            y -= _draw_text(canvas, line, x_pt, y, width_pt, font_size=9.0)
            y -= 1.5
        return y_top_pt - y

    if kind == "image":
        src = text_of(content.get("src"))
        if not src:
            return 0.0
        height_pt = mm_to_pt(float(block.get("height") or 40.0))
        try:
            from reportlab.lib.utils import ImageReader

            reader = ImageReader(src)
            canvas.drawImage(reader, x_pt, y_top_pt - height_pt, width=width_pt, height=height_pt)
        except Exception:  # noqa: BLE001 — 图片取不到就不画，不留半张坏图
            _draw_text(canvas, f"图片「{name}」无法载入。", x_pt, y_top_pt, width_pt, font_size=9.0, color=_COLOR_MUTED)
        caption = text_of(content.get("caption"))
        if caption:
            _draw_text(canvas, caption, x_pt, y_top_pt - height_pt, width_pt, font_size=8.5, color=_COLOR_MUTED)
        return height_pt + (mm_to_pt(5.0) if caption else 0.0)

    if kind == "legend":
        y = y_top_pt
        for item in content.get("items") or []:
            if not isinstance(item, dict):
                continue
            color = text_of(item.get("color")) or "#94a3b8"
            canvas.setFillColor(Color(color)) if _is_color(color) else canvas.setFillColor(_COLOR_MUTED)
            canvas.rect(x_pt, y - mm_to_pt(2.4), mm_to_pt(3.0), mm_to_pt(2.4), stroke=0, fill=1)
            y -= _draw_text(
                canvas, text_of(item.get("label")), x_pt + mm_to_pt(4.5), y, width_pt - mm_to_pt(4.5),
                font_size=8.5, color=_COLOR_MUTED,
            )
        return y_top_pt - y

    if kind == "divider":
        height = mm_to_pt(float(block.get("height") or 3.0))
        canvas.setStrokeColor(_COLOR_LINE)
        canvas.setLineWidth(0.6)
        canvas.line(x_pt, y_top_pt - height / 2, x_pt + width_pt, y_top_pt - height / 2)
        return height

    if kind == "spacer":
        return mm_to_pt(float(block.get("height") or 0.0))

    if kind == "toc":
        y = y_top_pt
        title = text_of(content.get("title") or "目录")
        y -= _draw_text(canvas, title, x_pt, y, width_pt, font_size=13.0, bold=True)
        y -= 2.0
        show_numbers = content.get("showPageNumbers", True) is not False
        for entry in content.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            indent = max(int(entry.get("level") or 1) - 1, 0) * mm_to_pt(5.0)
            page_text = str(entry.get("page") or "") if show_numbers else ""
            y -= _draw_text(
                canvas, text_of(entry.get("title")), x_pt + indent, y, width_pt - indent - mm_to_pt(12.0),
                font_size=10.0,
            )
            if page_text:
                _draw_text(
                    canvas, page_text, x_pt + width_pt - mm_to_pt(10.0), y + mm_to_pt(10.0),
                    mm_to_pt(10.0), font_size=10.0,
                )
            y -= 1.5
        return y_top_pt - y

    if kind == "repeater_group":
        label = text_of(content.get("label"))
        body = text_of(content.get("body"))
        y = y_top_pt
        if label:
            y -= _draw_text(canvas, label, x_pt, y, width_pt, font_size=9.5, bold=True)
        if body:
            y -= _draw_text(canvas, body, x_pt, y, width_pt, font_size=9.0, color=_COLOR_MUTED)
        return y_top_pt - y

    return 0.0


def _is_color(value: str) -> bool:
    text = str(value or "").strip()
    if text.startswith("#") and len(text) in {4, 7}:
        try:
            HexColor(text)
            return True
        except Exception:  # noqa: BLE001
            return False
    return False


def render_pdf(
    page_plan: dict[str, Any],
    *,
    title: str = "报表",
    metadata: dict[str, Any] | None = None,
) -> bytes:
    """把分页结果渲染成 PDF 字节。"""
    from reportlab.pdfbase import pdfmetrics

    pdfmetrics  # 触发字体登记在 import 期已完成（common.register_fonts 由调用方保证）

    spec = page_plan.get("pageSpec") or {}
    box = page_plan.get("box") or {}
    page_width_mm = float(box.get("pageWidth") or 210.0)
    page_height_mm = float(box.get("pageHeight") or 297.0)
    margins = spec.get("margins") or {}
    left_mm = float(margins.get("left") or 0.0)
    right_mm = float(margins.get("right") or 0.0)
    top_mm = float(margins.get("top") or 0.0)
    bottom_mm = float(margins.get("bottom") or 0.0)
    numbering = bool(spec.get("pageNumbering"))

    buffer = io.BytesIO()
    canvas = pdfcanvas.Canvas(
        buffer,
        pagesize=(mm_to_pt(page_width_mm), mm_to_pt(page_height_mm)),
        invariant=1,
        pageCompression=1,
    )
    canvas.setTitle(text_of(title) or "报表")
    canvas.setAuthor("智能报表工作台")
    canvas.setSubject("报表导出")
    if metadata:
        canvas.setKeywords(str(metadata.get("snapshotId") or ""))

    pages = page_plan.get("pages") or []
    total = len(pages)
    left_pt = mm_to_pt(left_mm)
    right_pt = mm_to_pt(right_mm)
    width_pt = mm_to_pt(page_width_mm) - left_pt - right_pt
    width_mm = float(box.get("contentWidth") or 170.0)
    top_pt = mm_to_pt(page_height_mm) - mm_to_pt(top_mm)
    bottom_pt = mm_to_pt(bottom_mm)

    for page in pages:
        page_number = int(page.get("index") or 1)
        # -- 页眉 ---------------------------------------------------------
        header_items = page.get("header") or []
        y = mm_to_pt(page_height_mm) - mm_to_pt(max(top_mm - 13.0, 4.0))
        for item in header_items:
            y -= _draw_text(
                canvas, text_of(item.get("title")), left_pt, y, width_pt, font_size=9.0, color=_COLOR_MUTED
            )
        # -- 页脚 ---------------------------------------------------------
        footer_items = page.get("footer") or []
        y = mm_to_pt(max(bottom_mm - 11.0, 4.0))
        for item in footer_items:
            text = text_of(item.get("content"))
            if item.get("showPageNumber") or numbering:
                page_text = f"第 {page_number} 页 / 共 {total} 页"
                text = f"{text} {page_text}".strip() if text else page_text
            y -= _draw_text(canvas, text, left_pt, y, width_pt, font_size=9.0, color=_COLOR_MUTED)
        # -- 正文 ---------------------------------------------------------
        y = top_pt
        for block in page.get("items") or []:
            used = _draw_block(canvas, block, left_pt, y, width_pt, width_mm)
            y -= used
            y -= mm_to_pt(3.0)
        canvas.showPage()

    canvas.save()
    return buffer.getvalue()
