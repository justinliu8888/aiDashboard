"""第六批：HTML 渲染器 —— **按目标格式的分页结果**逐页输出页面盒。

**为什么 HTML 也按页面盒**：HTML 输出与打印预览、PDF 用的是**同一份分页
结果**（``pagination_service``）—— 同一个页码、同一个续页表头位置。
这不是「网页版报表」，而是**这份报表在这个版式下的逐页呈现**。

**自包含**：图片用 base64 内嵌，字体用系统字体栈，样式全部内联 ——
下载下来的文件**双击就能看**，不依赖外部资源。
"""
from __future__ import annotations

import base64
from typing import Any

from app.services.export_renderers.chart_images import render_chart_png
from app.services.export_renderers.common import escape_html, text_of

#: 页面盒的样式（毫米）。
_PAGE_CSS = """
@page {{ size: {page_width}mm {page_height}mm; margin: 0; }}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  padding: 16px 0;
  background: #eef1f5;
  font-family: "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Heiti SC", sans-serif;
  color: #1f2937;
  -webkit-font-smoothing: antialiased;
}}
.page {{
  position: relative;
  width: {page_width}mm;
  height: {page_height}mm;
  margin: 0 auto 16px;
  padding: {pad_top}mm {pad_right}mm {pad_bottom}mm {pad_left}mm;
  background: #ffffff;
  box-shadow: 0 1px 6px rgba(15, 23, 42, 0.18);
  overflow: hidden;
  page-break-after: always;
}}
.page:last-child {{ page-break-after: auto; }}
.page-header, .page-footer {{
  position: absolute;
  left: {pad_left}mm;
  right: {pad_right}mm;
  color: #475569;
  font-size: 9pt;
}}
.page-header {{ top: {header_top}mm; }}
.page-footer {{ bottom: {footer_bottom}mm; text-align: right; }}
.page-header .rh-title {{ font-weight: 600; color: #334155; }}
.page-body {{ position: relative; }}
.block {{ margin: 0 0 {gap}mm 0; }}
.block:last-child {{ margin-bottom: 0; }}
h1, h2, h3, h4 {{ margin: 0 0 2mm 0; font-weight: 600; line-height: 1.45; }}
h1 {{ font-size: 14pt; }} h2 {{ font-size: 12.5pt; }} h3 {{ font-size: 11.5pt; }}
p {{ margin: 0; font-size: 10pt; line-height: 1.45; }}
.metric {{ border: 1px solid #e2e8f0; border-radius: 2mm; padding: 3mm 4mm; }}
.metric .m-label {{ font-size: 9pt; color: #64748b; }}
.metric .m-value {{ font-size: 18pt; font-weight: 700; color: #0f172a; }}
.metric .m-unit {{ font-size: 9pt; color: #64748b; margin-left: 1mm; }}
.metric .m-row {{ display: flex; justify-content: space-between; font-size: 9pt; color: #475569; }}
table {{ width: 100%; border-collapse: collapse; font-size: 8.5pt; }}
th, td {{ border: 0.2mm solid #cbd5e1; padding: 1.2mm; text-align: left; vertical-align: top; }}
th {{ background: #f1f5f9; font-weight: 600; }}
tr {{ page-break-inside: avoid; }}
.chart img {{ width: 100%; display: block; }}
.caption {{ font-size: 8.5pt; color: #64748b; margin-top: 1mm; }}
.legend {{ display: flex; gap: 4mm; flex-wrap: wrap; font-size: 8.5pt; color: #475569; }}
.legend .swatch {{ display: inline-block; width: 3mm; height: 3mm; margin-right: 1mm; vertical-align: middle; }}
hr.divider {{ border: none; border-top: 0.3mm solid #cbd5e1; margin: 2mm 0; }}
.toc .toc-row {{ display: flex; justify-content: space-between; font-size: 10pt; padding: 0.6mm 0; }}
.toc .toc-row.lv2 {{ padding-left: 5mm; }}
.toc .toc-row.lv3 {{ padding-left: 10mm; }}
.timeline .tl-item {{ font-size: 9pt; padding: 0.6mm 0; border-bottom: 0.2mm dotted #e2e8f0; }}
.repeater .rp-group {{ border: 0.2mm solid #e2e8f0; border-radius: 2mm; padding: 2.5mm 3mm; margin-bottom: 2mm; }}
.repeater .rp-label {{ font-weight: 600; font-size: 9.5pt; margin-bottom: 1mm; }}
.repeater .rp-body {{ font-size: 9pt; color: #475569; white-space: pre-wrap; }}
"""


def _block_html(block: dict[str, Any], width_mm: float) -> str:
    """一个块 → HTML 片段。"""
    kind = str(block.get("kind") or "")
    content = block.get("content") if isinstance(block.get("content"), dict) else {}
    name = escape_html(block.get("name") or "")

    if kind == "text":
        text = escape_html(content.get("text") or "")
        if not text:
            return ""
        if content.get("heading"):
            level = max(1, min(int(content.get("headingLevel") or 1), 4))
            return f'<div class="block"><h{level}>{text}</h{level}></div>'
        return f'<div class="block"><p>{text}</p></div>'

    if kind == "metric":
        rows = []
        for item in content.get("metrics") or []:
            if not isinstance(item, dict):
                continue
            rows.append(
                f'<div class="m-row"><span>{escape_html(item.get("label"))}</span>'
                f'<span>{escape_html(item.get("value"))} {escape_html(item.get("unit"))}</span></div>'
            )
        return (
            '<div class="block metric">'
            f'<div class="m-label">{escape_html(content.get("label") or name)}</div>'
            f'<div class="m-value">{escape_html(content.get("value"))}'
            f'<span class="m-unit">{escape_html(content.get("unit"))}</span></div>'
            + ("".join(rows) if rows else "")
            + "</div>"
        )

    if kind == "chart":
        # 第七批：新图型的数据在载荷的**别的键**里（``points`` / ``buckets`` /
        # ``cells`` …）—— 整份载荷交给出图器，页面与导出用的是同一份数据。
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
        png = render_chart_png(chart_content, width_px=1400, title=content.get("title") or "")
        if not png:
            return (
                '<div class="block"><p class="caption">'
                f"图表「{escape_html(name)}」在当前格式无法呈现（没有可绘制的数值数据）。</p></div>"
            )
        data = base64.b64encode(png).decode("ascii")
        return f'<div class="block chart"><img alt="{name}" src="data:image/png;base64,{data}"></div>'

    if kind in {"table", "matrix", "pivot"}:
        header_rows = content.get("headerRows") or []
        rows = content.get("rows") or []
        head_html = ""
        if header_rows:
            head_html = "<thead>" + "".join(
                "<tr>" + "".join(f"<th>{escape_html(cell)}</th>" for cell in row) + "</tr>"
                for row in header_rows
            ) + "</thead>"
        body_html = "".join(
            "<tr>" + "".join(f"<td>{escape_html(cell)}</td>" for cell in row) + "</tr>"
            for row in rows
        )
        caption = f'<div class="caption">{name}</div>' if name else ""
        return f'<div class="block">{caption}<table>{head_html}<tbody>{body_html}</tbody></table></div>'

    if kind == "timeline":
        items = "".join(
            f'<div class="tl-item"><b>{escape_html(item.get("label"))}</b> '
            f'{escape_html(item.get("time"))} {escape_html(item.get("category"))}</div>'
            for item in content.get("events") or []
            if isinstance(item, dict)
        )
        return f'<div class="block timeline">{items}</div>'

    if kind == "image":
        src = text_of(content.get("src"))
        if not src:
            return ""
        caption = content.get("caption")
        caption_html = f'<div class="caption">{escape_html(caption)}</div>' if caption else ""
        return (
            f'<div class="block chart"><img alt="{escape_html(content.get("alt") or name)}" '
            f'src="{escape_html(src)}">{caption_html}</div>'
        )

    if kind == "legend":
        items = "".join(
            f'<span><i class="swatch" style="background:{escape_html(item.get("color") or "#94a3b8")}"></i>'
            f'{escape_html(item.get("label"))}</span>'
            for item in content.get("items") or []
            if isinstance(item, dict)
        )
        return f'<div class="block legend">{items}</div>'

    if kind == "divider":
        return '<div class="block"><hr class="divider"></div>'

    if kind == "spacer":
        return f'<div class="block" style="height:{block.get("height", 0)}mm"></div>'

    if kind == "toc":
        rows = []
        for entry in content.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            level = max(1, min(int(entry.get("level") or 1), 3))
            page = entry.get("page")
            page_text = str(page) if page else "-"
            rows.append(
                f'<div class="toc-row lv{level}"><span>{escape_html(entry.get("title"))}</span>'
                f"<span>{escape_html(page_text)}</span></div>"
            )
        show_numbers = content.get("showPageNumbers", True) is not False
        if not show_numbers:
            rows = [
                row.replace(f"<span>{escape_html(str(entry.get('page')))}</span>", "")
                for row, entry in zip(rows, [e for e in content.get("entries") or [] if isinstance(e, dict)])
            ]
        return (
            '<div class="block toc">'
            f'<h1>{escape_html(content.get("title") or "目录")}</h1>' + "".join(rows) + "</div>"
        )

    if kind == "repeater_group":
        label = content.get("label")
        label_html = f'<div class="rp-label">{escape_html(label)}</div>' if label else ""
        return (
            '<div class="block repeater"><div class="rp-group">'
            f"{label_html}<div class=\"rp-body\">{escape_html(content.get('body'))}</div></div></div>"
        )

    if kind == "page_break":
        return ""

    return f'<div class="block"><p class="caption">{name}</p></div>'


def _header_html(items: list[dict[str, Any]]) -> str:
    if not items:
        return ""
    parts = []
    for item in items:
        parts.append(
            f'<div class="rh-title">{escape_html(item.get("title"))}</div>'
        )
    return '<div class="page-header">' + "".join(parts) + "</div>"


def _footer_html(items: list[dict[str, Any]], page_number: int, total: int, numbering: bool) -> str:
    parts = []
    for item in items:
        text = text_of(item.get("content"))
        if item.get("showPageNumber") or numbering:
            page_text = f"第 {page_number} 页 / 共 {total} 页"
            text = f"{text} {page_text}".strip() if text else page_text
        parts.append(f"<div>{escape_html(text)}</div>")
    if not parts and numbering:
        parts.append(f"<div>第 {page_number} 页 / 共 {total} 页</div>")
    if not parts:
        return ""
    return '<div class="page-footer">' + "".join(parts) + "</div>"


def render_html_document(
    page_plan: dict[str, Any],
    *,
    title: str = "报表",
    include_hidden: bool = False,
) -> str:
    """把分页结果渲染成**一份自包含的 HTML 文档**。"""
    box = page_plan.get("box") or {}
    spec = page_plan.get("pageSpec") or {}
    page_width = float(box.get("pageWidth") or 210.0)
    page_height = float(box.get("pageHeight") or 297.0)
    margins = spec.get("margins") or {}
    pad_top = float(margins.get("top") or 0.0)
    pad_right = float(margins.get("right") or 0.0)
    pad_bottom = float(margins.get("bottom") or 0.0)
    pad_left = float(margins.get("left") or 0.0)
    header_top = max(pad_top - 13.0, 2.0)
    footer_bottom = max(pad_bottom - 11.0, 2.0)
    numbering = bool(spec.get("pageNumbering"))
    width_mm = float(box.get("contentWidth") or 170.0)

    css = _PAGE_CSS.format(
        page_width=page_width,
        page_height=page_height,
        pad_top=pad_top,
        pad_right=pad_right,
        pad_bottom=pad_bottom,
        pad_left=pad_left,
        header_top=header_top,
        footer_bottom=footer_bottom,
        gap=3.0,
    )

    pages = page_plan.get("pages") or []
    total = len(pages)
    body_parts: list[str] = []
    for page in pages:
        items = page.get("items") or []
        blocks = "".join(_block_html(block, width_mm) for block in items)
        body_parts.append(
            '<div class="page">'
            + _header_html(page.get("header") or [])
            + f'<div class="page-body">{blocks}</div>'
            + _footer_html(page.get("footer") or [], int(page.get("index") or 1), total, numbering)
            + "</div>"
        )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{escape_html(title)}</title>\n"
        f"<style>{css}</style>\n</head>\n<body>\n"
        + "\n".join(body_parts)
        + "\n</body>\n</html>\n"
    )
