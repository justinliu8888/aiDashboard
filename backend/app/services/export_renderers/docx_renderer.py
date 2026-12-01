"""第六批：DOCX 渲染器 —— 纸张 / 页边距 / 页眉页脚 / 显式分页 / 表格。

**诚实说明（必须写进说明书）**：DOCX 的分页由 **Word 自己**重排，
本渲染器按分页结果插入**显式分页符**，但 Word 的字体度量与本服务不同，
**页数可能与 PDF 不完全一致**。目录用**真实的 TOC 域**并预填
本服务算出的页码 —— 在 Word 里「更新域」后页码由 Word 重算，
**未更新域时显示的是本服务算出的页码**（两者都真实，不是占位符）。

**页码域**：页脚里的页码是 ``PAGE`` 域（Word 自己算），不是写死的数字。

**边界**：``LAST_PAGE`` 重复语义在 DOCX 里**没有原生对应**（Word 只有
「首页不同」），这里如实降级为「每页都显示」，并写进诊断。
"""
from __future__ import annotations

import io
from typing import Any

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt

from app.services.export_renderers.chart_images import render_chart_png
from app.services.export_renderers.common import text_of


class DocxRenderError(Exception):
    """DOCX 生成不了。"""

    def __init__(self, message: str, *, reason: str = "docx_render_failed") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


def _add_field(paragraph, instruction: str, cached_text: str = "") -> None:
    """插入一个 Word 域（``PAGE`` / ``NUMPAGES`` / ``TOC``）。"""
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instruction_el = OxmlElement("w:instrText")
    instruction_el.set(qn("xml:space"), "preserve")
    instruction_el.text = instruction
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")

    run._r.append(begin)
    run._r.append(instruction_el)
    run._r.append(separate)
    if cached_text:
        cached = paragraph.add_run(cached_text)
        cached.font.size = Pt(9)
    end_run = paragraph.add_run()
    end_run._r.append(end)


def _set_font(run, size: float = 10.0, bold: bool = False) -> None:
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.name = "PingFang SC"
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), "PingFang SC")


def _configure_section(section, spec: dict[str, Any], box: dict[str, Any]) -> None:
    """把纸张 / 方向 / 页边距写进节。"""
    width_mm = float(box.get("pageWidth") or 210.0)
    height_mm = float(box.get("pageHeight") or 297.0)
    landscape = str(spec.get("orientation") or "PORTRAIT").upper() == "LANDSCAPE"
    if landscape:
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width = Mm(max(width_mm, height_mm))
        section.page_height = Mm(min(width_mm, height_mm))
    else:
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width = Mm(min(width_mm, height_mm))
        section.page_height = Mm(max(width_mm, height_mm))
    margins = spec.get("margins") or {}
    section.top_margin = Mm(float(margins.get("top") or 0.0))
    section.bottom_margin = Mm(float(margins.get("bottom") or 0.0))
    section.left_margin = Mm(float(margins.get("left") or 0.0))
    section.right_margin = Mm(float(margins.get("right") or 0.0))
    # 页眉页脚与正文之间的距离：留出页眉页脚自身的空间。
    section.header_distance = Mm(8)
    section.footer_distance = Mm(8)


def _fill_header(section, items: list[dict[str, Any]], *, first_page: bool) -> None:
    """写页眉（首页不同的语义）。"""
    if not items:
        return
    container = section.first_page_header if first_page else section.header
    paragraph = container.paragraphs[0] if container.paragraphs else container.add_paragraph()
    paragraph.text = ""
    for index, item in enumerate(items):
        if index:
            paragraph.add_run("　")
        run = paragraph.add_run(text_of(item.get("title")))
        _set_font(run, 9.0)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT


def _fill_footer(
    section,
    items: list[dict[str, Any]],
    *,
    numbering: bool,
    first_page: bool,
) -> None:
    """写页脚（含 ``PAGE`` / ``NUMPAGES`` 域）。"""
    container = section.first_page_footer if first_page else section.footer
    paragraph = container.paragraphs[0] if container.paragraphs else container.add_paragraph()
    paragraph.text = ""
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for index, item in enumerate(items):
        if index:
            paragraph.add_run("　")
        run = paragraph.add_run(text_of(item.get("content")))
        _set_font(run, 9.0)
        if item.get("showPageNumber") or numbering:
            spacer = paragraph.add_run(" ")
            _set_font(spacer, 9.0)
            _add_field(paragraph, "PAGE", "1")
            run2 = paragraph.add_run(" / ")
            _set_font(run2, 9.0)
            _add_field(paragraph, "NUMPAGES", "1")
    if not items and numbering:
        _add_field(paragraph, "PAGE", "1")


def _write_blocks(document, page: dict[str, Any], width_mm: float) -> None:
    """把一页的块写进文档。"""
    for block in page.get("items") or []:
        kind = str(block.get("kind") or "")
        content = block.get("content") or {}
        name = text_of(block.get("name"))

        if kind == "text":
            text = text_of(content.get("text"))
            if not text.strip():
                continue
            paragraph = document.add_paragraph()
            if content.get("heading"):
                try:
                    level = max(1, min(int(content.get("headingLevel") or 1), 4))
                except (TypeError, ValueError):
                    level = 1
                paragraph.style = document.styles[f"Heading {min(level, 4)}"]
                run = paragraph.add_run(text)
                _set_font(run, 14.0 if level == 1 else 12.0, bold=True)
            else:
                run = paragraph.add_run(text)
                _set_font(run, 10.0)
            continue

        if kind == "metric":
            paragraph = document.add_paragraph()
            label = paragraph.add_run(f"{text_of(content.get('label') or name)}：")
            _set_font(label, 10.0, bold=True)
            value = paragraph.add_run(
                f"{text_of(content.get('value'))} {text_of(content.get('unit'))}".strip()
            )
            _set_font(value, 14.0, bold=True)
            for item in content.get("metrics") or []:
                if not isinstance(item, dict):
                    continue
                sub = document.add_paragraph()
                run = sub.add_run(
                    f"{text_of(item.get('label'))}：{text_of(item.get('value'))} {text_of(item.get('unit'))}".strip()
                )
                _set_font(run, 9.0)
            continue

        if kind == "chart":
            png = render_chart_png(content, width_px=1600, title=content.get("title") or "")
            if not png:
                paragraph = document.add_paragraph()
                run = paragraph.add_run(f"图表「{name}」在 DOCX 中无法呈现（没有可绘制的数值数据）。")
                _set_font(run, 9.0)
                continue
            document.add_picture(io.BytesIO(png), width=Mm(max(width_mm, 40.0)))
            continue

        if kind in {"table", "matrix", "pivot"}:
            header_rows = list(content.get("headerRows") or [])
            rows = list(content.get("rows") or [])
            column_count = max(
                [len(row) for row in header_rows] + [len(row) for row in rows] + [1]
            )
            table = document.add_table(rows=0, cols=column_count)
            table.style = "Table Grid"
            for header in header_rows:
                cells = table.add_row().cells
                for index, cell in enumerate(cells):
                    text = text_of(header[index]) if index < len(header) else ""
                    cell.text = ""
                    run = cell.paragraphs[0].add_run(text)
                    _set_font(run, 9.0, bold=True)
            for row in rows:
                cells = table.add_row().cells
                for index, cell in enumerate(cells):
                    text = text_of(row[index]) if index < len(row) else ""
                    cell.text = ""
                    run = cell.paragraphs[0].add_run(text)
                    _set_font(run, 9.0)
            continue

        if kind == "toc":
            paragraph = document.add_paragraph()
            run = paragraph.add_run(text_of(content.get("title") or "目录"))
            _set_font(run, 13.0, bold=True)
            # 真域 + 预填页码：Word 更新域后重算；未更新时显示本服务算出的页码。
            toc_paragraph = document.add_paragraph()
            cached = "　".join(
                f"{text_of(entry.get('title'))}　{entry.get('page')}"
                for entry in content.get("entries") or []
                if isinstance(entry, dict)
            )
            _add_field(toc_paragraph, 'TOC \\o "1-3" \\h \\z \\u', cached)
            continue

        if kind == "timeline":
            for item in content.get("events") or []:
                if not isinstance(item, dict):
                    continue
                paragraph = document.add_paragraph()
                line = f"{text_of(item.get('time'))}　{text_of(item.get('label'))}　{text_of(item.get('category'))}".strip()
                run = paragraph.add_run(line)
                _set_font(run, 9.0)
            continue

        if kind == "repeater_group":
            paragraph = document.add_paragraph()
            label = paragraph.add_run(f"{text_of(content.get('label'))}")
            _set_font(label, 10.0, bold=True)
            body = document.add_paragraph()
            run = body.add_run(text_of(content.get("body")))
            _set_font(run, 9.0)
            continue

        if kind == "legend":
            for item in content.get("items") or []:
                if not isinstance(item, dict):
                    continue
                paragraph = document.add_paragraph()
                run = paragraph.add_run(text_of(item.get("label")))
                _set_font(run, 9.0)
            continue

        if kind == "divider":
            paragraph = document.add_paragraph()
            run = paragraph.add_run("─" * 30)
            _set_font(run, 9.0)
            continue


def render_docx(
    page_plan: dict[str, Any],
    *,
    title: str = "报表",
    diagnostics: list[dict[str, Any]] | None = None,
) -> bytes:
    """把分页结果渲染成 DOCX 字节。"""
    diag = diagnostics if diagnostics is not None else []
    spec = page_plan.get("pageSpec") or {}
    box = page_plan.get("box") or {}
    document = Document()
    _configure_section(document.sections[0], spec, box)

    pages = page_plan.get("pages") or []
    numbering = bool(spec.get("pageNumbering"))
    first_page_header = any(
        str(item.get("repeat") or "").upper() == "FIRST_PAGE"
        for page in pages[:1]
        for item in (page.get("header") or [])
    )
    last_page_only = any(
        str(item.get("repeat") or "").upper() == "LAST_PAGE"
        for page in pages
        for item in (page.get("header") or []) + (page.get("footer") or [])
    )
    if last_page_only:
        diag.append(
            {
                "code": "DOCX_LAST_PAGE_REPEAT_UNSUPPORTED",
                "message": "DOCX 没有「仅最后一页」的页眉页脚原生语义，本次按每页显示处理。",
            }
        )

    for index, page in enumerate(pages):
        if index > 0:
            # 显式分页符：Word 里按本服务的分页结果断页。
            paragraph = document.add_paragraph()
            run = paragraph.add_run()
            run.add_break(WD_BREAK.PAGE)
        _write_blocks(document, page, float(box.get("contentWidth") or 170.0))

    section = document.sections[0]
    if first_page_header:
        section.different_first_page_header_footer = True
    _fill_header(section, pages[0].get("header") or [] if pages else [], first_page=False)
    _fill_footer(section, pages[0].get("footer") or [] if pages else [], numbering=numbering, first_page=False)
    if first_page_header:
        _fill_header(section, pages[0].get("header") or [], first_page=True)
        _fill_footer(
            section, pages[0].get("footer") or [] if pages else [], numbering=numbering, first_page=True
        )

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
