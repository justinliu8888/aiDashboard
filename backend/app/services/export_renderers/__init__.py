"""第六批：导出渲染器包 + **逐格式能力矩阵**（支持与降级都是登记项）。

**能力矩阵是登记项，不是临时判断**：每种组件在每种格式下是
「原生呈现」还是「登记过的静态降级」还是「不支持（报错）」，
都在 ``FORMAT_CAPABILITIES`` 里写明。

**降级不许偷偷做**：

* ``ERROR`` —— 遇到不支持的组件**直接报错**，绝不悄悄省略；
* ``REGISTERED_STATIC_FALLBACK`` —— 只用**登记过的、可解释的**静态降级
  （降级方式写在 ``STATIC_FALLBACKS`` 里，导出会带上说明）。

**组件类型分类**：

* ``NATIVE`` —— 该格式原生呈现；
* ``STATIC_FALLBACK`` —— 有登记过的静态降级；
* ``UNSUPPORTED`` —— 不支持，按 ``unsupportedComponent`` 策略报错；
* ``EXCLUDED`` —— **本来就不该出现在输出里**（网页交互控件、编辑控件），
  不是「不支持」，不报错也不降级。
"""
from __future__ import annotations

from typing import Any

#: 支持等级。
NATIVE = "NATIVE"
STATIC_FALLBACK = "STATIC_FALLBACK"
UNSUPPORTED = "UNSUPPORTED"
EXCLUDED = "EXCLUDED"

#: 网页交互 / 编辑控件 —— 输出里**不出现**（不是不支持，是不适用）。
_WEB_ONLY_COMPONENTS: tuple[str, ...] = ("PARAMETER_PANEL",)

#: **每个组件类型在每个格式下的支持等级**。
#:
#: 这是「组件 × 格式支持矩阵」的**唯一出处** —— 说明书里的那张表由它生成。
FORMAT_CAPABILITIES: dict[str, dict[str, str]] = {
    "PDF": {
        "TEXT": NATIVE,
        "METRIC_CARD": NATIVE,
        "METRIC_GROUP": NATIVE,
        "CHART": NATIVE,
        "TABLE": NATIVE,
        "MATRIX": NATIVE,
        "PIVOT_TABLE": NATIVE,
        "TIMELINE": NATIVE,
        "IMAGE": NATIVE,
        "LEGEND": NATIVE,
        "DIVIDER": NATIVE,
        "SPACER": NATIVE,
        "REPEATER": NATIVE,
        "TOC": NATIVE,
        "PAGE_HEADER": NATIVE,
        "PAGE_FOOTER": NATIVE,
        "PAGE_BREAK": NATIVE,
        "DATA_QUALITY": NATIVE,
        "ANALYSIS": NATIVE,
        # 第七批：地图 / 甘特 / 关系图 / 插件。
        "MAP": STATIC_FALLBACK,
        "GANTT": STATIC_FALLBACK,
        "DIAGRAM": STATIC_FALLBACK,
        "PLUGIN": STATIC_FALLBACK,
    },
    "HTML": {
        "TEXT": NATIVE,
        "METRIC_CARD": NATIVE,
        "METRIC_GROUP": NATIVE,
        "CHART": NATIVE,
        "TABLE": NATIVE,
        "MATRIX": NATIVE,
        "PIVOT_TABLE": NATIVE,
        "TIMELINE": NATIVE,
        "IMAGE": NATIVE,
        "LEGEND": NATIVE,
        "DIVIDER": NATIVE,
        "SPACER": NATIVE,
        "REPEATER": NATIVE,
        "TOC": NATIVE,
        "PAGE_HEADER": NATIVE,
        "PAGE_FOOTER": NATIVE,
        "PAGE_BREAK": NATIVE,
        "DATA_QUALITY": NATIVE,
        "ANALYSIS": NATIVE,
        # 第七批：网页里原生（可交互），导出走登记过的静态降级。
        "MAP": NATIVE,
        "GANTT": NATIVE,
        "DIAGRAM": NATIVE,
        "PLUGIN": NATIVE,
    },
    "DOCX": {
        "TEXT": NATIVE,
        "METRIC_CARD": NATIVE,
        "METRIC_GROUP": NATIVE,
        "CHART": NATIVE,
        "TABLE": NATIVE,
        "MATRIX": NATIVE,
        "PIVOT_TABLE": NATIVE,
        "TIMELINE": NATIVE,
        "IMAGE": NATIVE,
        "LEGEND": NATIVE,
        "DIVIDER": NATIVE,
        "SPACER": NATIVE,
        "REPEATER": NATIVE,
        "TOC": NATIVE,
        "PAGE_HEADER": NATIVE,
        "PAGE_FOOTER": NATIVE,
        "PAGE_BREAK": NATIVE,
        "DATA_QUALITY": NATIVE,
        "ANALYSIS": NATIVE,
        # 第七批：DOCX 里以登记过的结构化表格呈现。
        "MAP": STATIC_FALLBACK,
        "GANTT": STATIC_FALLBACK,
        "DIAGRAM": STATIC_FALLBACK,
        "PLUGIN": STATIC_FALLBACK,
    },
    "XLSX": {
        "TEXT": NATIVE,
        "METRIC_CARD": NATIVE,
        "METRIC_GROUP": NATIVE,
        # Excel 里是**原生图表**（能改数据、能看源数据），不是图片。
        "CHART": NATIVE,
        "TABLE": NATIVE,
        "MATRIX": NATIVE,
        "PIVOT_TABLE": NATIVE,
        "TIMELINE": NATIVE,
        "IMAGE": NATIVE,
        "LEGEND": STATIC_FALLBACK,
        "DIVIDER": STATIC_FALLBACK,
        "SPACER": STATIC_FALLBACK,
        "REPEATER": NATIVE,
        "TOC": STATIC_FALLBACK,
        "PAGE_HEADER": STATIC_FALLBACK,
        "PAGE_FOOTER": STATIC_FALLBACK,
        "PAGE_BREAK": STATIC_FALLBACK,
        "DATA_QUALITY": NATIVE,
        "ANALYSIS": NATIVE,
        # 第七批：Excel 里以表格（原生）与登记过的静态降级呈现。
        "MAP": STATIC_FALLBACK,
        "GANTT": NATIVE,
        "DIAGRAM": NATIVE,
        "PLUGIN": UNSUPPORTED,
    },
}

#: **登记过的静态降级**：``(格式, 组件类型) → 降级说明``。
#:
#: 只有这里登记过的降级才允许用；没有登记的一律按不支持处理。
STATIC_FALLBACKS: dict[tuple[str, str], str] = {
    ("XLSX", "LEGEND"): "图例在 Excel 里以「颜色 + 名称」的文字行呈现。",
    ("XLSX", "DIVIDER"): "分隔线在 Excel 里以空行分隔呈现。",
    ("XLSX", "SPACER"): "留白在 Excel 里以空行呈现。",
    ("XLSX", "TOC"): "目录在 Excel 里以章节清单呈现（Excel 没有分页，页码不适用）。",
    ("XLSX", "PAGE_HEADER"): "页眉在 Excel 里以表格顶部的「页眉：…」行呈现。",
    ("XLSX", "PAGE_FOOTER"): "页脚在 Excel 里以表格顶部的「页脚：…」行呈现。",
    ("XLSX", "PAGE_BREAK"): "分页在 Excel 里以空行分隔呈现（Excel 没有分页）。",
    # ---- 第七批：地图 / 甘特 / 关系图 / 插件 ----
    ("PDF", "MAP"): "地图在 PDF 里以「区域/点位 + 数值」的表格呈现（底图不参与打印）。",
    ("PDF", "GANTT"): "甘特图在 PDF 里以「任务 / 起止 / 进度 / 依赖」的表格呈现。",
    ("PDF", "DIAGRAM"): "关系图在 PDF 里以「节点 / 连线」的结构化清单呈现。",
    ("PDF", "PLUGIN"): "插件在 PDF 里以它自己渲染出的内容呈现（不含交互）。",
    ("DOCX", "MAP"): "地图在 Word 里以「区域/点位 + 数值」的表格呈现（底图不参与打印）。",
    ("DOCX", "GANTT"): "甘特图在 Word 里以「任务 / 起止 / 进度 / 依赖」的表格呈现。",
    ("DOCX", "DIAGRAM"): "关系图在 Word 里以「节点 / 连线」的结构化清单呈现。",
    ("DOCX", "PLUGIN"): "插件在 Word 里以它自己渲染出的内容呈现（不含交互）。",
    ("XLSX", "MAP"): "地图在 Excel 里以「区域/点位 + 经纬度 + 数值」的表格呈现。",
}


def support_level(fmt: str, component_type: str) -> str:
    """这个组件在这个格式下的支持等级。"""
    if str(component_type or "").upper() in _WEB_ONLY_COMPONENTS:
        return EXCLUDED
    matrix = FORMAT_CAPABILITIES.get(str(fmt or "").upper())
    if matrix is None:
        return UNSUPPORTED
    return matrix.get(str(component_type or "").upper(), UNSUPPORTED)


def chart_support_level(fmt: str, chart_kind: str) -> str:
    """**某个图型**在某格式下的支持等级（第七批新图型逐图型登记）。

    图表区域在页面里是同一个组件类型，但**图型不同，能出的东西不同**：
    散点 / 气泡 / 热力 / 雷达 / 仪表在 Excel 里没有等价原生图表，
    只能走登记过的静态降级（图型契约 ``exportSupport`` 里写明）。
    """
    from app.services.extended_contract import EXTENDED_CHART_KINDS

    kind = str(chart_kind or "").strip().upper()
    entry = EXTENDED_CHART_KINDS.get(kind)
    if not entry:
        return support_level(fmt, "CHART")
    return str(entry["exportSupport"].get(str(fmt or "").upper(), UNSUPPORTED))


def fallback_note(fmt: str, component_type: str) -> str:
    """登记过的静态降级说明（没登记就返回空串）。"""
    return STATIC_FALLBACKS.get(
        (str(fmt or "").upper(), str(component_type or "").upper()), ""
    )


#: **新图型**在 Excel 里的登记降级说明（Excel 没有这些图型的原生等价）。
#:
#: 键是 ``(格式, 图型)``。图型契约里的 ``exportSupport`` 说「能不能」，
#: 这里说「降级成什么样」—— 两处都要有，缺一处就不许放行。
_CHART_FALLBACK_NOTES: dict[tuple[str, str], str] = {
    ("XLSX", "STACKED_AREA"): "堆叠面积图在 Excel 里以静态图片呈现（堆叠关系以图片为准）。",
    ("XLSX", "SCATTER"): "散点图在 Excel 里以静态图片呈现（点的分布以图片为准）。",
    ("XLSX", "BUBBLE"): "气泡图在 Excel 里以静态图片呈现（气泡大小以图片为准）。",
    ("XLSX", "HISTOGRAM"): "直方图在 Excel 里以静态图片呈现（分桶边界以图片为准）。",
    ("XLSX", "BOXPLOT"): "箱线图在 Excel 里以静态图片呈现（五数概括以图片为准）。",
    ("XLSX", "HEATMAP"): "热力图在 Excel 里以静态图片呈现（色阶与缺失格以图片为准）。",
    ("XLSX", "RADAR"): "雷达图在 Excel 里以静态图片呈现（各维度范围以图片为准）。",
    ("XLSX", "GAUGE"): "仪表盘在 Excel 里以静态图片呈现（比率与量程以图片为准）。",
    ("XLSX", "WATERFALL"): "瀑布图在 Excel 里以静态图片呈现（累计关系以图片为准）。",
    ("XLSX", "COMBO"): "组合图在 Excel 里以静态图片呈现（双轴归属以图片为准）。",
}


def chart_fallback_note(fmt: str, chart_kind: str) -> str:
    """某个图型在某格式下的**登记降级说明**（没登记返回空串）。"""
    return _CHART_FALLBACK_NOTES.get(
        (str(fmt or "").upper(), str(chart_kind or "").strip().upper()), ""
    )


def matrix_rows() -> list[dict[str, Any]]:
    """组件 × 格式支持矩阵（给前端与说明书用）。"""
    component_types: list[str] = []
    for matrix in FORMAT_CAPABILITIES.values():
        for component_type in matrix:
            if component_type not in component_types:
                component_types.append(component_type)
    rows: list[dict[str, Any]] = []
    for component_type in sorted(component_types):
        row: dict[str, Any] = {"componentType": component_type}
        for fmt in ("HTML", "PDF", "XLSX", "DOCX"):
            level = support_level(fmt, component_type)
            row[fmt] = level
            note = fallback_note(fmt, component_type)
            if note:
                row[f"{fmt}Note"] = note
        rows.append(row)
    return rows


def check_components(
    regions: list[dict[str, Any]], fmt: str, policy: str
) -> dict[str, Any]:
    """按支持矩阵检查这份报表在目标格式下能不能出。

    返回::

        {
          "ok": bool,
          "errors": [{"componentType","regionId","name","message"}],
          "fallbacks": [{"componentType","regionId","name","message"}],
        }

    ``policy == "ERROR"`` 遇到不支持的组件 → ``ok=False``；
    ``policy == "REGISTERED_STATIC_FALLBACK"`` → 只有**登记过**降级的才放行，
    没登记的仍然报错。
    """
    errors: list[dict[str, Any]] = []
    fallbacks: list[dict[str, Any]] = []
    for region in regions or []:
        if not isinstance(region, dict):
            continue
        component_type = str(region.get("componentType") or "").upper()
        # 图表区域：**按图型**查支持等级（新图型在 Excel 里没有原生等价）。
        if component_type == "CHART":
            chart_kind = str(
                (region.get("payload") or {}).get("chartKind")
                or (region.get("component") or {}).get("chartKind")
                or ""
            ).upper()
            level = chart_support_level(fmt, chart_kind)
            note = chart_fallback_note(fmt, chart_kind)
        else:
            level = support_level(fmt, component_type)
            note = fallback_note(fmt, component_type)
        if level in {NATIVE, EXCLUDED}:
            continue
        if level == STATIC_FALLBACK and note:
            fallbacks.append(
                {
                    "componentType": component_type,
                    "regionId": str(region.get("regionId") or ""),
                    "name": str(region.get("name") or ""),
                    "message": note,
                }
            )
            continue
        if policy == "REGISTERED_STATIC_FALLBACK":
            errors.append(
                {
                    "componentType": component_type,
                    "regionId": str(region.get("regionId") or ""),
                    "name": str(region.get("name") or ""),
                    "message": (
                        f"组件 {component_type}（{region.get('name') or region.get('regionId')}）"
                        f"在 {fmt} 里没有登记过的静态降级方式。"
                    ),
                }
            )
            continue
        errors.append(
            {
                "componentType": component_type,
                "regionId": str(region.get("regionId") or ""),
                "name": str(region.get("name") or ""),
                "message": (
                    f"组件 {component_type}（{region.get('name') or region.get('regionId')}）"
                    f"在 {fmt} 里不支持。"
                ),
            }
        )
    return {"ok": not errors, "errors": errors, "fallbacks": fallbacks}


__all__ = [
    "EXCLUDED",
    "FORMAT_CAPABILITIES",
    "NATIVE",
    "STATIC_FALLBACK",
    "STATIC_FALLBACKS",
    "UNSUPPORTED",
    "check_components",
    "fallback_note",
    "matrix_rows",
    "support_level",
]
