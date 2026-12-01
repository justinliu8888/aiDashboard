"""第六批：打印版式与输出档位的**契约事实**与校验。

**这一层是什么**：纸张、方向、页边距、页码、打印槽位、Excel 单元格定位、
输出档位（HTML / PDF / XLSX / DOCX）这些**取值域与换算**的唯一出处。

**为什么单独一层**：能力总目录（``capability_catalog_service``）、共享契约
（``edit_capabilities/contract.py``）、编辑能力、导出渲染器都要用同一份
数字与同一份取值域 —— 各抄一份就会出现「目录里说合法、后端说非法」。

**协议依据**（``report-definition-v1.md``）：

* ``PageSpec`` = ``{arrangement, webMaxWidth, paperSize, orientation,
  paperWidth, paperHeight, margins, pageNumbering}``
* ``PrintPlacement`` = ``{slot, repeat, breakBefore, breakAfter, keepTogether,
  allowSplit}``
* ``SheetPlacement`` = ``{sheetName, row, column, rowSpan, columnSpan}``
* ``OutputProfile`` = ``{format, pageOverride, unsupportedComponent,
  includeHiddenRegions, fileNameTemplate}``

**单位**：打印尺寸一律**毫米**（``margins`` / ``paperWidth`` /
``paperHeight`` 都是毫米数）。网页宽度仍走协议原有的 ``webMaxWidth``
（``{value, unit}``），两者**不混算** —— 改打印方向不会动网页宽度。

**边界**：这里只做**取值域判定、归一与换算**，不渲染、不写文件、不建任务。
"""
from __future__ import annotations

import re
from typing import Any

# --------------------------------------------------------------------------
# 契约事实（取值域只在这里定义一次）
# --------------------------------------------------------------------------

#: 打印纸张（协议 ``PageSpec.paperSize``）。
PAPER_SIZES: tuple[str, ...] = ("A4", "A3", "LETTER", "CUSTOM")

#: 打印方向（协议 ``PageSpec.orientation``）。
ORIENTATIONS: tuple[str, ...] = ("PORTRAIT", "LANDSCAPE")

#: 标准纸张尺寸（毫米，**纵向**）。``CUSTOM`` 不在这里 —— 它用
#: ``paperWidth`` / ``paperHeight``。
PAPER_SIZE_MM: dict[str, tuple[float, float]] = {
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
    "LETTER": (215.9, 279.4),
}

#: 自定义纸张的合法范围（毫米）。
PAPER_CUSTOM_MIN_MM = 50.0
PAPER_CUSTOM_MAX_MM = 2000.0

#: 页边距的合法范围（毫米）。
MARGIN_MIN_MM = 0.0
MARGIN_MAX_MM = 100.0

#: 打印区域槽位（协议 ``PrintPlacement.slot``）。
PRINT_SLOTS: tuple[str, ...] = ("HEADER", "BODY", "FOOTER")

#: 打印区域重复方式（协议 ``PrintPlacement.repeat``）。
PRINT_REPEAT_MODES: tuple[str, ...] = ("NONE", "EVERY_PAGE", "FIRST_PAGE", "LAST_PAGE")

#: 不支持组件时的处理策略（协议 ``OutputProfile.unsupportedComponent``）。
UNSUPPORTED_COMPONENT_POLICIES: tuple[str, ...] = ("ERROR", "REGISTERED_STATIC_FALLBACK")

#: 输出格式（协议 ``OutputProfile.format``）。
OUTPUT_FORMATS: tuple[str, ...] = ("HTML", "PDF", "XLSX", "DOCX")

#: Excel 单元格锚点的合法范围（**1 基**，协议 ``SheetPlacement``）。
SHEET_ANCHOR_MIN = 1
SHEET_ANCHOR_MAX = 16384
SHEET_SPAN_MIN = 1
SHEET_SPAN_MAX = 16384

#: Excel 工作表名的长度上限（Excel 自身限制）。
SHEET_NAME_MAX_LEN = 31

#: 文件名模板允许的占位符。
FILE_NAME_PLACEHOLDERS: tuple[str, ...] = (
    "reportName",
    "date",
    "time",
    "datetime",
    "format",
    "revision",
)

#: 文件名里**不允许**的字符（跨平台安全；同时挡住路径穿越）。
_FILE_NAME_FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

#: 文件名占位符的**中文别名** → 规范键。
#:
#: 用户与模型都按中文说法写占位符（「文件名使用『机房日报』及本次统计日期」
#: → ``{{统计日期}}``）。别名只是**同一个占位符的另一种写法**，
#: 不是新的取值域 —— 规范键的取值域只有上面那一份。
_FILE_NAME_PLACEHOLDER_ALIASES: dict[str, str] = {
    "统计日期": "logicalDate",
    "本次统计日期": "logicalDate",
    "报表名称": "reportName",
    "报表名": "reportName",
    "日期": "date",
    "时间": "time",
    "日期时间": "datetime",
    "格式": "format",
    "输出格式": "format",
    "版本": "revision",
    "版本号": "revision",
}

#: 报表页眉页脚预留的正文高度（毫米）：页眉 / 页脚各占一条。
PRINT_HEADER_RESERVE_MM = 14.0
PRINT_FOOTER_RESERVE_MM = 12.0


class PageLayoutError(Exception):
    """打印版式 / 输出档位不合法。

    ``reason`` 是机器可读原因码，``message`` 是给人看的说明。
    """

    def __init__(self, message: str, *, reason: str = "invalid_page_layout", field: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.field = field


# --------------------------------------------------------------------------
# 归一
# --------------------------------------------------------------------------

def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _as_bool(value: Any, default: bool | None = None) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "yes", "1", "是", "开", "on"}:
            return True
        if text in {"false", "no", "0", "否", "关", "off"}:
            return False
    return default


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and float(value).is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


def default_page_spec() -> dict[str, Any]:
    """默认打印版式：A4 纵向、四边 20 毫米、不打页码。"""
    return {
        "paperSize": "A4",
        "orientation": "PORTRAIT",
        "margins": {"top": 20.0, "right": 20.0, "bottom": 20.0, "left": 20.0},
        "pageNumbering": False,
    }


def default_print_placement() -> dict[str, Any]:
    """默认打印排版：正文槽位、不重复、不强制分页、允许拆分。"""
    return {
        "slot": "BODY",
        "repeat": "NONE",
        "breakBefore": False,
        "breakAfter": False,
        "keepTogether": False,
        "allowSplit": True,
    }


def normalize_page_spec(raw: Any) -> dict[str, Any]:
    """把任意写法的打印版式归一成**协议形状**（非法值明确拒绝）。

    **不静默改写非法值**：``paperSize`` 写错就报
    ``invalid_paper_size``，不落一个「差不多」的默认上去。
    """
    spec = dict(default_page_spec())
    if raw is None:
        return spec
    if not isinstance(raw, dict):
        raise PageLayoutError(
            "打印版式必须是一个对象（paperSize / orientation / margins / pageNumbering）。",
            reason="invalid_page_spec",
            field="page",
        )

    if "paperSize" in raw and raw["paperSize"] is not None:
        paper = str(raw["paperSize"]).strip().upper()
        if paper not in PAPER_SIZES:
            raise PageLayoutError(
                f"纸张 {paper!r} 不支持；可用：{'、'.join(PAPER_SIZES)}。",
                reason="invalid_paper_size",
                field="page.paperSize",
            )
        spec["paperSize"] = paper

    if "orientation" in raw and raw["orientation"] is not None:
        orientation = str(raw["orientation"]).strip().upper()
        if orientation not in ORIENTATIONS:
            raise PageLayoutError(
                f"打印方向 {orientation!r} 不支持；可用：{'、'.join(ORIENTATIONS)}。",
                reason="invalid_orientation",
                field="page.orientation",
            )
        spec["orientation"] = orientation

    if raw.get("margins") is not None:
        margins = raw.get("margins")
        if not isinstance(margins, dict):
            raise PageLayoutError(
                "页边距必须是一个对象（top / right / bottom / left，单位毫米）。",
                reason="invalid_margins",
                field="page.margins",
            )
        resolved: dict[str, float] = dict(spec["margins"])
        for side in ("top", "right", "bottom", "left"):
            if side not in margins or margins.get(side) is None:
                continue
            raw_value = margins.get(side)
            # **量纲对象**（``{value: 10, unit: "MM"}``）与纯数字两种写法都认：
            # 模型/前端生成的定义常把数值包成量纲对象 —— 只吃纯数字的话
            # 合法定义会报「不是数字」（run10 导出实测）。
            if isinstance(raw_value, dict):
                raw_value = raw_value.get("value")
            value = _as_float(raw_value)
            if value is None:
                raise PageLayoutError(
                    f"页边距 {side} 不是数字（单位毫米）。",
                    reason="invalid_margins",
                    field=f"page.margins.{side}",
                )
            if value < MARGIN_MIN_MM or value > MARGIN_MAX_MM:
                raise PageLayoutError(
                    f"页边距 {side} = {value} 超出允许范围"
                    f"（{MARGIN_MIN_MM:g}～{MARGIN_MAX_MM:g} 毫米）。",
                    reason="margins_out_of_range",
                    field=f"page.margins.{side}",
                )
            resolved[side] = round(value, 3)
        spec["margins"] = resolved

    if "pageNumbering" in raw and raw["pageNumbering"] is not None:
        numbering = _as_bool(raw.get("pageNumbering"))
        if numbering is None:
            raise PageLayoutError(
                "pageNumbering 只能是 true / false。",
                reason="invalid_page_numbering",
                field="page.pageNumbering",
            )
        spec["pageNumbering"] = numbering

    if spec["paperSize"] == "CUSTOM":
        width = _as_float(raw.get("paperWidth"))
        height = _as_float(raw.get("paperHeight"))
        if width is None or height is None:
            raise PageLayoutError(
                "自定义纸张必须同时给出 paperWidth 与 paperHeight（毫米）。",
                reason="custom_paper_size_required",
                field="page.paperWidth",
            )
        for name, value in (("paperWidth", width), ("paperHeight", height)):
            if value < PAPER_CUSTOM_MIN_MM or value > PAPER_CUSTOM_MAX_MM:
                raise PageLayoutError(
                    f"自定义纸张 {name} = {value} 超出允许范围"
                    f"（{PAPER_CUSTOM_MIN_MM:g}～{PAPER_CUSTOM_MAX_MM:g} 毫米）。",
                    reason="custom_paper_size_out_of_range",
                    field=f"page.{name}",
                )
        spec["paperWidth"] = round(width, 3)
        spec["paperHeight"] = round(height, 3)

    # 网页宽度与打印尺寸**各管各的**：这里只原样保留，不换算。
    if raw.get("webMaxWidth") is not None:
        spec["webMaxWidth"] = raw["webMaxWidth"]
    if raw.get("arrangement") is not None:
        spec["arrangement"] = raw["arrangement"]

    return spec


def normalize_print_placement(raw: Any) -> dict[str, Any]:
    """把打印排版归一成协议形状（非法值明确拒绝）。"""
    placement = dict(default_print_placement())
    if raw is None:
        return placement
    if not isinstance(raw, dict):
        raise PageLayoutError(
            "打印排版必须是一个对象（slot / repeat / breakBefore / breakAfter / "
            "keepTogether / allowSplit）。",
            reason="invalid_print_placement",
            field="print",
        )
    if raw.get("slot") is not None:
        slot = str(raw["slot"]).strip().upper()
        if slot not in PRINT_SLOTS:
            raise PageLayoutError(
                f"打印槽位 {slot!r} 不支持；可用：{'、'.join(PRINT_SLOTS)}。",
                reason="invalid_print_slot",
                field="print.slot",
            )
        placement["slot"] = slot
    if raw.get("repeat") is not None:
        repeat = str(raw["repeat"]).strip().upper()
        if repeat not in PRINT_REPEAT_MODES:
            raise PageLayoutError(
                f"重复方式 {repeat!r} 不支持；可用：{'、'.join(PRINT_REPEAT_MODES)}。",
                reason="invalid_print_repeat",
                field="print.repeat",
            )
        placement["repeat"] = repeat
    for name in ("breakBefore", "breakAfter", "keepTogether", "allowSplit"):
        if name not in raw or raw.get(name) is None:
            continue
        value = _as_bool(raw.get(name))
        if value is None:
            raise PageLayoutError(
                f"{name} 只能是 true / false。",
                reason="invalid_print_placement",
                field=f"print.{name}",
            )
        placement[name] = value
    return placement


def normalize_sheet_placement(raw: Any) -> dict[str, Any]:
    """Excel 单元格定位归一（**1 基**行号 / 列号，非法表名明确拒绝）。"""
    if not isinstance(raw, dict):
        raise PageLayoutError(
            "Excel 定位必须是一个对象（sheetName / row / column，可选 rowSpan / columnSpan）。",
            reason="invalid_sheet_placement",
            field="sheet",
        )
    sheet_name = str(raw.get("sheetName") or "").strip()
    if not sheet_name:
        raise PageLayoutError(
            "Excel 定位必须给出 sheetName（工作表名）。",
            reason="sheet_name_required",
            field="sheet.sheetName",
        )
    validate_sheet_name(sheet_name)
    row = _as_int(raw.get("row"))
    column = _as_int(raw.get("column"))
    if row is None or column is None:
        raise PageLayoutError(
            "Excel 定位必须给出 row 与 column（**1 基**：B2 就是 row=2、column=2）。",
            reason="sheet_anchor_required",
            field="sheet.row",
        )
    for name, value in (("row", row), ("column", column)):
        if value < SHEET_ANCHOR_MIN or value > SHEET_ANCHOR_MAX:
            raise PageLayoutError(
                f"Excel 定位 {name} = {value} 超出允许范围"
                f"（{SHEET_ANCHOR_MIN}～{SHEET_ANCHOR_MAX}，1 基）。",
                reason="sheet_anchor_out_of_range",
                field=f"sheet.{name}",
            )
    placement: dict[str, Any] = {"sheetName": sheet_name, "row": row, "column": column}
    for name, limit in (("rowSpan", SHEET_SPAN_MAX), ("columnSpan", SHEET_SPAN_MAX)):
        if raw.get(name) is None:
            continue
        value = _as_int(raw.get(name))
        if value is None or value < SHEET_SPAN_MIN or value > limit:
            raise PageLayoutError(
                f"Excel 预留 {name} 非法（允许 {SHEET_SPAN_MIN}～{limit}）。",
                reason="invalid_sheet_span",
                field=f"sheet.{name}",
            )
        placement[name] = value
    return placement


def validate_sheet_name(name: str) -> str:
    """工作表名合法性：非空、长度、禁用字符、不能以单引号开头/结尾。"""
    text = str(name or "").strip()
    if not text:
        raise PageLayoutError(
            "工作表名不能为空。", reason="sheet_name_required", field="sheet.sheetName"
        )
    if len(text) > SHEET_NAME_MAX_LEN:
        raise PageLayoutError(
            f"工作表名超过 {SHEET_NAME_MAX_LEN} 个字符。",
            reason="sheet_name_too_long",
            field="sheet.sheetName",
        )
    if any(ch in text for ch in "[]:*?/\\"):
        raise PageLayoutError(
            "工作表名不能包含 [ ] : * ? / \\ 这些字符。",
            reason="sheet_name_invalid_char",
            field="sheet.sheetName",
        )
    if text.startswith("'") or text.endswith("'"):
        raise PageLayoutError(
            "工作表名不能以单引号开头或结尾。",
            reason="sheet_name_invalid_quote",
            field="sheet.sheetName",
        )
    return text


def normalize_output_profile(raw: Any, *, fmt: str | None = None) -> dict[str, Any]:
    """输出档位归一（协议 ``OutputProfile``）。

    ``fmt`` 给了就以它为准（键名与格式必须一致），没给就从 ``format`` 取。
    """
    if not isinstance(raw, dict):
        raise PageLayoutError(
            "输出配置必须是一个对象（format / pageOverride / unsupportedComponent / "
            "includeHiddenRegions / fileNameTemplate）。",
            reason="invalid_output_profile",
            field="outputs",
        )
    profile_format = str(raw.get("format") or fmt or "").strip().upper()
    if not profile_format:
        raise PageLayoutError(
            "输出配置必须给出 format（HTML / PDF / XLSX / DOCX）。",
            reason="output_format_required",
            field="outputs.format",
        )
    if profile_format not in OUTPUT_FORMATS:
        raise PageLayoutError(
            f"输出格式 {profile_format!r} 不支持；可用：{'、'.join(OUTPUT_FORMATS)}。",
            reason="unsupported_output_format",
            field="outputs.format",
        )
    if fmt and profile_format != str(fmt).strip().upper():
        raise PageLayoutError(
            f"输出档位键 {fmt} 与 format={profile_format} 不一致。",
            reason="output_format_mismatch",
            field="outputs.format",
        )
    profile: dict[str, Any] = {
        "format": profile_format,
        "unsupportedComponent": "ERROR",
        "includeHiddenRegions": False,
        "fileNameTemplate": "",
    }
    if raw.get("unsupportedComponent") is not None:
        policy = str(raw["unsupportedComponent"]).strip().upper()
        if policy not in UNSUPPORTED_COMPONENT_POLICIES:
            raise PageLayoutError(
                f"不支持组件的处理方式 {policy!r} 不支持；"
                f"可用：{'、'.join(UNSUPPORTED_COMPONENT_POLICIES)}。",
                reason="invalid_unsupported_component_policy",
                field="outputs.unsupportedComponent",
            )
        profile["unsupportedComponent"] = policy
    if raw.get("includeHiddenRegions") is not None:
        include = _as_bool(raw.get("includeHiddenRegions"))
        if include is None:
            raise PageLayoutError(
                "includeHiddenRegions 只能是 true / false。",
                reason="invalid_include_hidden_regions",
                field="outputs.includeHiddenRegions",
            )
        profile["includeHiddenRegions"] = include
    template = str(raw.get("fileNameTemplate") or "").strip()
    if template:
        profile["fileNameTemplate"] = template
    if raw.get("pageOverride") is not None:
        profile["pageOverride"] = normalize_page_spec(raw.get("pageOverride"))
    return profile


# --------------------------------------------------------------------------
# 生效版式（报表默认 + 输出覆盖）
# --------------------------------------------------------------------------

def effective_page_spec(
    definition_page: Any, output_profile: Any = None
) -> dict[str, Any]:
    """报表默认打印版式 + 该输出的页面覆盖 = **这次输出实际用的版式**。

    覆盖只覆盖**给出来的键**；没给的键沿用报表默认（协议
    ``OutputProfile.pageOverride`` 是 ``PageSpec`` 覆盖，不是整份替换）。
    """
    spec = normalize_page_spec(definition_page)
    if isinstance(output_profile, dict):
        override = output_profile.get("pageOverride")
        if isinstance(override, dict) and override:
            merged = dict(spec)
            for key in ("paperSize", "orientation", "pageNumbering"):
                if override.get(key) is not None:
                    merged[key] = override[key]
            if isinstance(override.get("margins"), dict):
                margins = dict(merged.get("margins") or {})
                for side, value in (override.get("margins") or {}).items():
                    if value is not None:
                        margins[side] = value
                merged["margins"] = margins
            if override.get("paperWidth") is not None:
                merged["paperWidth"] = override["paperWidth"]
            if override.get("paperHeight") is not None:
                merged["paperHeight"] = override["paperHeight"]
            spec = normalize_page_spec(merged)
    return spec


def paper_size_mm(page_spec: dict[str, Any]) -> tuple[float, float]:
    """这张纸**实际**多少毫米（已经算上方向）。"""
    spec = page_spec or {}
    paper = str(spec.get("paperSize") or "A4").strip().upper()
    if paper == "CUSTOM":
        width = _as_float(spec.get("paperWidth")) or 210.0
        height = _as_float(spec.get("paperHeight")) or 297.0
    else:
        width, height = PAPER_SIZE_MM.get(paper, PAPER_SIZE_MM["A4"])
    if str(spec.get("orientation") or "PORTRAIT").strip().upper() == "LANDSCAPE":
        width, height = height, width
    return round(width, 3), round(height, 3)


def content_box_mm(page_spec: dict[str, Any]) -> dict[str, float]:
    """正文可用区（毫米）—— **已经扣掉页边距与页眉页脚预留**。

    页眉页脚各预留一条高度，正文不会压在页眉页脚下。
    """
    width, height = paper_size_mm(page_spec)
    margins = (page_spec or {}).get("margins") or {}
    top = _as_float(margins.get("top")) or 0.0
    right = _as_float(margins.get("right")) or 0.0
    bottom = _as_float(margins.get("bottom")) or 0.0
    left = _as_float(margins.get("left")) or 0.0
    has_header = bool((page_spec or {}).get("hasHeader"))
    has_footer = bool((page_spec or {}).get("hasFooter"))
    header_reserve = PRINT_HEADER_RESERVE_MM if has_header else 0.0
    footer_reserve = PRINT_FOOTER_RESERVE_MM if has_footer else 0.0
    return {
        "pageWidth": width,
        "pageHeight": height,
        "left": round(left, 3),
        "top": round(top + header_reserve, 3),
        "right": round(right, 3),
        "bottom": round(bottom + footer_reserve, 3),
        "contentWidth": round(width - left - right, 3),
        "contentHeight": round(height - top - bottom - header_reserve - footer_reserve, 3),
        "headerReserve": header_reserve,
        "footerReserve": footer_reserve,
    }


# --------------------------------------------------------------------------
# 文件名模板
# --------------------------------------------------------------------------

def render_file_name(
    template: str,
    *,
    report_name: str = "",
    moment: Any = None,
    fmt: str = "PDF",
    revision: Any = None,
    logical_date: str = "",
) -> str:
    """按模板算文件名（**受控**：占位符白名单 + 路径穿越一律拒绝）。

    **两种占位符写法都认**：``{date}`` 与 ``{{date}}`` —— 定义里的默认
    文件名模板写的是 ``{{logicalDate}}``，只认单花括号会让占位符原样
    留在文件名里（用户看到的是「机房日报_{{logicalDate}}.pdf」）。

    可用占位符：

    * ``reportName`` —— 报表名；
    * ``date`` / ``time`` / ``datetime`` —— **导出时刻**的墙上时间；
    * ``logicalDate`` —— **本次统计日期**（取数窗口的那一天，不是导出那天）；
    * ``format`` —— 导出格式；
    * ``revision`` —— 草稿版本号。
    """
    from datetime import datetime

    text = str(template or "").strip()
    if not text:
        text = report_name or "报表"
    when = moment if isinstance(moment, datetime) else datetime.now()
    values = {
        "reportName": report_name or "报表",
        "date": when.strftime("%Y%m%d"),
        "time": when.strftime("%H%M%S"),
        "datetime": when.strftime("%Y%m%d-%H%M%S"),
        "logicalDate": str(logical_date or when.strftime("%Y%m%d")),
        "format": str(fmt or "").upper(),
        "revision": "" if revision is None else str(revision),
    }
    # 未登记的占位符原样留着由调用方处理 —— 这里**不猜**。
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        # 中文别名：用户与模型都习惯写「{{统计日期}}」，这是**同一个**占位符的
        # 另一种写法，不是新取值域 —— 别名表是唯一来源。
        key = _FILE_NAME_PLACEHOLDER_ALIASES.get(key, key)
        return values.get(key, match.group(0))

    # 单花括号 {key} 与双花括号 {{key}} 都要替换：双花括号先替换，
    # 剩下的单花括号再替换（顺序不能反，否则 {{key}} 会被切成 {key}）。
    # 占位符名允许中文：模型按用户的中文说法写「{{统计日期}}」是常事。
    rendered = re.sub(r"\{\{([A-Za-z一-鿿][A-Za-z0-9_一-鿿]*)\}\}", _replace, text)
    rendered = re.sub(r"\{([A-Za-z一-鿿][A-Za-z0-9_一-鿿]*)\}", _replace, rendered)
    rendered = _FILE_NAME_FORBIDDEN.sub("_", rendered).strip()
    # 路径穿越：任何残留的目录分隔符或 .. 都被压平。
    rendered = rendered.replace("..", "_").strip(". ")
    if not rendered:
        rendered = "报表"
    return rendered[:120]
