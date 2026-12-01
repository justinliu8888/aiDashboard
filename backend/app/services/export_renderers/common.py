"""第六批：导出渲染器的**公共底座**（字体、量高、文本处理）。

**为什么有这一层**：PDF / HTML / DOCX 三个**分页**格式必须给出**同一份**
分页结果 —— 所以「一个块有多高」这件事只能算一次，不能各写各的。

**量高怎么做**：用 reportlab 的排版引擎量（``Paragraph.wrap``），
**不是**按字符数瞎估 —— 中英混排、标点换行、表格列宽都会影响高度。
量出来的毫米数就是 PDF 里真正画上去的高度，所以**预览 = 导出**。

**字体**：macOS 自带的中文字体（STHeiti / Arial Unicode / Songti）。
找不到就**明确报错**，不静默出一份全是方框的 PDF。
"""
from __future__ import annotations

import html as _html
import re
from functools import lru_cache
from typing import Any

# --------------------------------------------------------------------------
# 字体
# --------------------------------------------------------------------------

#: 中文字体候选（按优先级）。``(路径, subfontIndex, reportlab 字体名)``。
_CJK_FONT_CANDIDATES: tuple[tuple[str, int, str], ...] = (
    ("/System/Library/Fonts/STHeiti Light.ttc", 0, "ReportCJK"),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0, "ReportCJK-Bold"),
    ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0, "ReportCJK"),
)

#: matplotlib 用的中文字体名（按优先级）。
_MATPLOTLIB_CJK_FONTS: tuple[str, ...] = (
    "Arial Unicode MS",
    "Hiragino Sans GB",
    "Songti SC",
    "Heiti TC",
)


class FontUnavailableError(RuntimeError):
    """找不到可用的中文字体 —— 明确报错，不出一份乱码文件。"""


@lru_cache(maxsize=1)
def register_fonts() -> dict[str, str]:
    """把中文字体登记进 reportlab（**幂等**）。"""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    registered: dict[str, str] = {}
    for path, index, name in _CJK_FONT_CANDIDATES:
        if not name or name in registered:
            continue
        try:
            pdfmetrics.getFont(name)
            registered[name] = path
            continue
        except Exception:  # noqa: BLE001 — 未登记时走注册分支
            pass
        try:
            pdfmetrics.registerFont(TTFont(name, path, subfontIndex=index))
            registered[name] = path
        except Exception:  # noqa: BLE001 — 试下一个候选
            continue
    if "ReportCJK" not in registered:
        raise FontUnavailableError(
            "系统里找不到可用的中文字体，PDF / DOCX 无法生成中文内容。"
        )
    return registered


def cjk_font_name() -> str:
    """正文用的中文字体名。"""
    register_fonts()
    return "ReportCJK"


def cjk_bold_font_name() -> str:
    """加粗用的中文字体名（没有粗体时退回正文）。"""
    registered = register_fonts()
    return "ReportCJK-Bold" if "ReportCJK-Bold" in registered else "ReportCJK"


@lru_cache(maxsize=1)
def matplotlib_cjk_font() -> str:
    """matplotlib 用的中文字体名（找不到就退回默认，不静默出方框）。"""
    from matplotlib import font_manager as fm

    available = {item.name for item in fm.fontManager.ttflist}
    for name in _MATPLOTLIB_CJK_FONTS:
        if name in available:
            return name
    return "DejaVu Sans"


# --------------------------------------------------------------------------
# 文本
# --------------------------------------------------------------------------

#: 纯空白与不可见字符。
_BLANK_RE = re.compile(r"^[\s\u3000]*$")


def is_blank_text(value: Any) -> bool:
    """这段文字是不是**空的**（只含空白）。"""
    return bool(_BLANK_RE.match(str(value if value is not None else "")))


def text_of(value: Any) -> str:
    """任何值 → 显示字符串（``None`` → 空串，不写 ``None``）。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        # 浮点尾巴的 0 是显示层的事：整数值的浮点写成整数，其余交给 repr。
        if value == int(value) and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "、".join(text_of(item) for item in value)
    if isinstance(value, dict):
        return ""
    return str(value)


def escape_xml(value: Any) -> str:
    """转义成 reportlab Paragraph 能吃的 XML 片段。"""
    text = text_of(value)
    text = _html.escape(text, quote=False)
    return text.replace("\n", "<br/>")


def escape_html(value: Any) -> str:
    """转义成 HTML 文本。"""
    return _html.escape(text_of(value), quote=True)


# --------------------------------------------------------------------------
# 量高
# --------------------------------------------------------------------------

#: 毫米 → 点。
PT_PER_MM = 72.0 / 25.4
#: 点 → 毫米。
MM_PER_PT = 25.4 / 72.0

#: 正文默认字号（点）。
BODY_FONT_SIZE = 10.0
#: 表格默认字号（点）。
TABLE_FONT_SIZE = 8.5
#: 行距倍数。
BODY_LEADING_FACTOR = 1.45
#: 单元格内边距（毫米）。
CELL_PADDING_MM = 1.2
#: 表格行最小高度（毫米）。
ROW_MIN_HEIGHT_MM = 6.0


def mm_to_pt(value: float) -> float:
    return float(value) * PT_PER_MM


def pt_to_mm(value: float) -> float:
    return float(value) * MM_PER_PT


def _paragraph(text: str, *, font_size: float, leading_factor: float, bold: bool = False):
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph

    style = ParagraphStyle(
        name="measure",
        fontName=cjk_bold_font_name() if bold else cjk_font_name(),
        fontSize=font_size,
        leading=font_size * leading_factor,
        spaceBefore=0,
        spaceAfter=0,
    )
    return Paragraph(escape_xml(text), style)


def measure_text_height_mm(
    text: str, width_mm: float, *, font_size: float = BODY_FONT_SIZE, bold: bool = False
) -> float:
    """一段文字在给定宽度下占多高（毫米）。

    空文本占 **0**（不是一行）—— 空的说明块不该在纸上留一行空白。
    """
    if is_blank_text(text):
        return 0.0
    para = _paragraph(text_of(text), font_size=font_size, leading_factor=BODY_LEADING_FACTOR, bold=bold)
    _, height = para.wrap(mm_to_pt(max(width_mm, 1.0)), 20000.0)
    return round(pt_to_mm(height), 3)


def measure_cell_height_mm(
    text: str, column_width_mm: float, *, font_size: float = TABLE_FONT_SIZE
) -> float:
    """单元格内容高度（含内边距）。"""
    inner = max(column_width_mm - CELL_PADDING_MM * 2, 1.0)
    body = measure_text_height_mm(text, inner, font_size=font_size)
    return round(max(body, font_size * MM_PER_PT * 1.2) + CELL_PADDING_MM * 2, 3)


def measure_rows_height_mm(
    columns: list[dict[str, Any]],
    rows: list[list[str]],
    width_mm: float,
    *,
    font_size: float = TABLE_FONT_SIZE,
) -> tuple[float, list[float]]:
    """表格高度（毫米）与**逐行**高度。

    返回 ``(总高, 每行高)`` —— 逐行高是分页时**切行**的依据。
    """
    widths = distribute_column_widths(columns, width_mm)
    heights: list[float] = []
    for row in rows:
        cells = list(row) + [""] * max(0, len(widths) - len(row))
        row_height = ROW_MIN_HEIGHT_MM
        for index, width in enumerate(widths):
            cell_height = measure_cell_height_mm(cells[index], width, font_size=font_size)
            row_height = max(row_height, cell_height)
        heights.append(round(row_height, 3))
    return round(sum(heights), 3), heights


def distribute_column_widths(columns: list[dict[str, Any]], width_mm: float) -> list[float]:
    """把可用宽度分给各列。

    优先用列自己声明的宽度（毫米数）；没声明的**平分剩余**。
    声明得太宽导致超界时，按比例**压回**可用宽度（不裁内容）。
    """
    count = max(len(columns), 1)
    declared: list[float | None] = []
    for column in columns:
        raw = column.get("widthMm")
        if raw is None:
            raw = column.get("width")
        try:
            value = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            value = None
        declared.append(value if value and value > 0 else None)
    total_declared = sum(item for item in declared if item)
    if total_declared and total_declared >= width_mm:
        # 声明宽度超界：按比例压回可用宽度。
        factor = width_mm / total_declared
        return [round((item or (width_mm / count)) * factor, 3) for item in declared]
    remaining = max(width_mm - total_declared, 0.0)
    missing = [index for index, item in enumerate(declared) if item is None]
    each = remaining / len(missing) if missing else 0.0
    return [
        round(item if item is not None else each, 3) for item in declared
    ]


def column_labels(columns: list[dict[str, Any]]) -> list[str]:
    """列标题列表（表头用）。"""
    return [text_of(column.get("label")) for column in columns]


def table_display_rows(
    columns: list[dict[str, Any]], payload: dict[str, Any]
) -> list[list[str]]:
    """表格的**显示行**（用显示串，保留 0 / 缺失的区别）。

    * ``displayRows`` 与 ``visibleRows`` 平行 —— 优先用它；
    * 没有就退回 ``visibleRows`` 的原值。

    **``displayRows`` 有两种形状**，都要认：

    * ``{"字段键": 显示串}`` —— 产品实际的形状（按 ``fieldRef`` 对位）；
    * ``["显示串", …]`` —— 位置对位的旧形状。

    认错形状的后果很实在：产品的 ``displayRows`` 是**字典**，代码却按
    「位置对位的列表」去取，取不到就退回原值 —— 于是列上声明的
    「保留2位小数、带单位 kWh」全丢了，PDF 里只剩裸数字。
    """
    visible = payload.get("visibleRows")
    if not isinstance(visible, list):
        visible = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    display = payload.get("displayRows")
    rows: list[list[str]] = []
    for index, row in enumerate(visible):
        if not isinstance(row, dict):
            continue
        cells: list[str] = []
        entry = display[index] if isinstance(display, list) and index < len(display) else None
        if isinstance(entry, dict):
            # 按字段键对位（产品实际的形状）。
            for column in columns:
                field = str(column.get("fieldRef") or "")
                cells.append(text_of(entry.get(field)))
        elif isinstance(entry, list):
            for cell_index in range(len(columns)):
                value = entry[cell_index] if cell_index < len(entry) else ""
                cells.append(text_of(value))
        else:
            for column in columns:
                field = str(column.get("fieldRef") or "")
                cells.append(text_of(row.get(field)))
        rows.append(cells)
    return rows
