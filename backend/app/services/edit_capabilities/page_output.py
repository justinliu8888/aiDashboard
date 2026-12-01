"""第六批：打印排版与输出档位的**编辑能力包**。

**这一层解决什么**：用户在工作台里说「把打印版式设成 A4 纵向、页边距 20 毫米、
开页码」「加一个页眉」「加目录」「长表续页重复表头」「把明细放到 Excel 的
「设备明细」B3」「PDF 输出改成横向、文件名用某某」—— 这些话必须能落到
**定义**上，而不是只在页面上说说。

**协议依据**（``report-definition-v1.md``）：

* ``PageSpec`` —— 纸张 / 方向 / 页边距 / 页码；
* ``PrintPlacement`` —— 槽位 / 重复 / 区域前后分页 / 保持整块 / 允许拆分；
* ``SheetPlacement`` —— 工作表 + **1 基**行列锚点 + 预留范围；
* ``OutputProfile`` —— 逐格式的页面覆盖 / 不支持组件策略 / 隐藏区域 / 文件名模板；
* ``TableComponent.repeatHeadersOnExport`` —— 续页重复表头；
* ``RepeaterComponent.pageBreakBetweenGroups`` —— 组间分页。

**几条硬纪律**：

1. **取值域只定义一次**：纸张、方向、槽位、重复方式这些来自
   ``page_layout_service`` —— 能力目录、共享契约、后端校验读的是同一份。
2. **先校验、后落笔**：非法值整体拒绝，原定义一个字节都不改。
3. **不猜**：目标区块必须给 regionId 或本次新增的 ref；表格名、锚点这类
   有明确规则的，照规则判，不替用户挑一个「差不多的」。
4. **打印与网页正交**：打印排版写 ``layout.print``，**不碰** ``layout.placement``
   —— 改打印方向不会打乱网页排版。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.services.edit_capabilities.base import (
    CapabilityError,
    CapabilityOutcome,
    EditCapability,
    FAMILY_LAYOUT,
    OperationContext,
    business_facts,
    register,
)
from app.services.page_layout_service import (
    MARGIN_MAX_MM,
    MARGIN_MIN_MM,
    OUTPUT_FORMATS,
    ORIENTATIONS,
    PAPER_CUSTOM_MAX_MM,
    PAPER_CUSTOM_MIN_MM,
    PAPER_SIZES,
    PRINT_REPEAT_MODES,
    PRINT_SLOTS,
    UNSUPPORTED_COMPONENT_POLICIES,
    PageLayoutError,
    normalize_output_profile,
    normalize_page_spec,
    normalize_print_placement,
    normalize_sheet_placement,
)

# --------------------------------------------------------------------------
# 组件类型（协议 §4 的打印专属组件）
# --------------------------------------------------------------------------

PAGE_HEADER_COMPONENT_TYPE = "PAGE_HEADER"
PAGE_FOOTER_COMPONENT_TYPE = "PAGE_FOOTER"
TOC_COMPONENT_TYPE = "TOC"
PAGE_BREAK_COMPONENT_TYPE = "PAGE_BREAK"


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------

def _fail(message: str, *, reason: str, constraint: str, op: str, region_id: str = "") -> CapabilityError:
    return CapabilityError(
        message,
        op=op,
        target=region_id,
        constraint=constraint,
        reason=reason,
    )


def _component(region: dict[str, Any]) -> dict[str, Any]:
    component = region.get("component") if isinstance(region, dict) else None
    return dict(component) if isinstance(component, dict) else {}


def _layout(region: dict[str, Any]) -> dict[str, Any]:
    layout = region.get("layout") if isinstance(region, dict) else None
    return dict(layout) if isinstance(layout, dict) else {}


def _write_layout(region: dict[str, Any], layout: dict[str, Any]) -> None:
    region["layout"] = layout


def _require_region(ctx: OperationContext, op: str) -> tuple[str, dict[str, Any]]:
    """解析目标区块（**不按标题猜**）。"""
    region_id = ctx.resolve_target(ctx.current_target)
    region = ctx.find_region(region_id)
    if region is None:
        raise _fail(
            f"目标区块 {region_id!r} 不存在。",
            reason="unknown_region",
            constraint="目标必须存在",
            op=op,
            region_id=region_id,
        )
    return region_id, region


def _require_component_type(
    region: dict[str, Any],
    region_id: str,
    *,
    op: str,
    allowed: tuple[str, ...],
    what: str,
) -> None:
    component_type = str(_component(region).get("type") or "").upper()
    if component_type not in allowed:
        raise _fail(
            f"「{region.get('name') or region_id}」不是{what}（当前是 {component_type or '未知'}）。",
            reason="incompatible_component_type",
            constraint=f"目标必须是 {what}",
            op=op,
            region_id=region_id,
        )


def _page_of(ctx: OperationContext) -> dict[str, Any]:
    """当前定义里的打印版式（**报表默认**，与输出覆盖分开）。"""
    definition = ctx.definition
    if isinstance(definition, dict):
        return dict(definition.get("page") or {})
    return dict(getattr(definition, "page", None) or {})


def _write_page(ctx: OperationContext, page: dict[str, Any]) -> None:
    definition = ctx.definition
    if isinstance(definition, dict):
        definition["page"] = page
        return
    try:
        definition.page = page  # type: ignore[attr-defined]
    except (AttributeError, ValueError) as exc:  # pragma: no cover - 防御
        raise CapabilityError(
            "写回打印版式失败。",
            op=ctx.op,
            reason="definition_write_failed",
            constraint="定义必须接受 page",
        ) from exc


def _outputs_of(ctx: OperationContext) -> dict[str, Any]:
    definition = ctx.definition
    if isinstance(definition, dict):
        return dict(definition.get("outputs") or {})
    return dict(getattr(definition, "outputs", None) or {})


def _write_outputs(ctx: OperationContext, outputs: dict[str, Any]) -> None:
    definition = ctx.definition
    if isinstance(definition, dict):
        definition["outputs"] = outputs
        return
    try:
        definition.outputs = outputs  # type: ignore[attr-defined]
    except (AttributeError, ValueError) as exc:  # pragma: no cover - 防御
        raise CapabilityError(
            "写回输出配置失败。",
            op=ctx.op,
            reason="definition_write_failed",
            constraint="定义必须接受 outputs",
        ) from exc


def _normalize_or_fail(raw: Any, *, op: str, field: str, region_id: str = ""):
    try:
        return normalize_page_spec(raw)
    except PageLayoutError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint=f"{field} 必须合法",
            op=op,
            region_id=region_id,
        ) from exc


# --------------------------------------------------------------------------
# 1. 打印版式（报表默认）
# --------------------------------------------------------------------------

class SetPageLayoutParams(BaseModel):
    """报表默认打印版式（协议 ``PageSpec``）。

    **没给的键不动** —— 「只改方向」不会把页边距清回默认。
    """

    paperSize: str = Field(
        default="",
        description="纸张：A4 / A3 / LETTER / CUSTOM；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(PAPER_SIZES)},
    )
    orientation: str = Field(
        default="",
        description="方向：PORTRAIT（纵向）/ LANDSCAPE（横向）；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(ORIENTATIONS)},
    )
    marginTop: float | None = Field(default=None, description="上页边距（毫米）；不给 = 不改")
    marginRight: float | None = Field(default=None, description="右页边距（毫米）；不给 = 不改")
    marginBottom: float | None = Field(default=None, description="下页边距（毫米）；不给 = 不改")
    marginLeft: float | None = Field(default=None, description="左页边距（毫米）；不给 = 不改")
    paperWidth: float | None = Field(default=None, description="自定义纸张宽（毫米）；CUSTOM 时必填")
    paperHeight: float | None = Field(default=None, description="自定义纸张高（毫米）；CUSTOM 时必填")
    pageNumbering: bool | None = Field(default=None, description="是否输出页码；不给 = 不改")

    @field_validator("paperSize", mode="before")
    @classmethod
    def _paper_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()

    @field_validator("orientation", mode="before")
    @classmethod
    def _orientation_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()


def _set_page_layout(ctx: OperationContext, params: SetPageLayoutParams) -> CapabilityOutcome:
    """设置**报表默认**打印版式。"""
    op = "SET_PAGE_LAYOUT"
    current = _page_of(ctx)
    margins = dict(current.get("margins") or {})
    changed: list[str] = []

    if params.paperSize:
        current["paperSize"] = params.paperSize
        changed.append("纸张")
    if params.orientation:
        current["orientation"] = params.orientation
        changed.append("方向")
    for name, value in (
        ("top", params.marginTop),
        ("right", params.marginRight),
        ("bottom", params.marginBottom),
        ("left", params.marginLeft),
    ):
        if value is None:
            continue
        if value < MARGIN_MIN_MM or value > MARGIN_MAX_MM:
            raise _fail(
                f"{name} 页边距 {value} 超出允许范围"
                f"（{MARGIN_MIN_MM:g}～{MARGIN_MAX_MM:g} 毫米）。",
                reason="margins_out_of_range",
                constraint="页边距必须在允许范围内",
                op=op,
            )
        margins[name] = round(float(value), 3)
        changed.append(f"{name} 页边距")
    if margins:
        current["margins"] = margins
    if params.paperWidth is not None:
        current["paperWidth"] = params.paperWidth
    if params.paperHeight is not None:
        current["paperHeight"] = params.paperHeight
    if params.pageNumbering is not None:
        current["pageNumbering"] = bool(params.pageNumbering)
        changed.append("页码")

    if str(current.get("paperSize") or "").upper() == "CUSTOM":
        width = current.get("paperWidth")
        height = current.get("paperHeight")
        if width is None or height is None:
            raise _fail(
                "自定义纸张必须同时给出 paperWidth 与 paperHeight（毫米）。",
                reason="custom_paper_size_required",
                constraint="CUSTOM 纸张需要宽和高",
                op=op,
            )
        for name, value in (("paperWidth", width), ("paperHeight", height)):
            if value < PAPER_CUSTOM_MIN_MM or value > PAPER_CUSTOM_MAX_MM:
                raise _fail(
                    f"自定义纸张 {name} = {value} 超出允许范围"
                    f"（{PAPER_CUSTOM_MIN_MM:g}～{PAPER_CUSTOM_MAX_MM:g} 毫米）。",
                    reason="custom_paper_size_out_of_range",
                    constraint="自定义纸张尺寸必须在允许范围内",
                    op=op,
                )

    try:
        normalized = normalize_page_spec(current)
    except PageLayoutError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint="打印版式必须合法",
            op=op,
        ) from exc
    _write_page(ctx, normalized)

    message = "报表打印版式已更新（" + "、".join(changed or ["版式"]) + "）。"
    detail = {
        "paperSize": normalized.get("paperSize"),
        "orientation": normalized.get("orientation"),
        "margins": normalized.get("margins"),
        "pageNumbering": normalized.get("pageNumbering"),
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


# --------------------------------------------------------------------------
# 2. 打印排版（区域级）
# --------------------------------------------------------------------------

class SetPrintPlacementParams(BaseModel):
    """区域的打印排版（协议 ``PrintPlacement``）。"""

    slot: str = Field(
        default="",
        description="打印槽位：HEADER / BODY / FOOTER；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(PRINT_SLOTS)},
    )
    repeat: str = Field(
        default="",
        description="重复方式：NONE / EVERY_PAGE / FIRST_PAGE / LAST_PAGE；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(PRINT_REPEAT_MODES)},
    )
    breakBefore: bool | None = Field(default=None, description="区域前分页；不给 = 不改")
    breakAfter: bool | None = Field(default=None, description="区域后分页；不给 = 不改")
    keepTogether: bool | None = Field(default=None, description="尽量整块留在同一页；不给 = 不改")
    allowSplit: bool | None = Field(default=None, description="允许跨页拆分；不给 = 不改")

    @field_validator("slot", mode="before")
    @classmethod
    def _slot_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()

    @field_validator("repeat", mode="before")
    @classmethod
    def _repeat_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()


def _set_print_placement(
    ctx: OperationContext, params: SetPrintPlacementParams
) -> CapabilityOutcome:
    """设置区域的打印排版（**不动网页栅格**）。"""
    op = "SET_PRINT_PLACEMENT"
    region_id, region = _require_region(ctx, op)
    layout = _layout(region)
    raw = layout.get("print")
    try:
        placement = normalize_print_placement(raw)
    except PageLayoutError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint="现有打印排版必须合法",
            op=op,
            region_id=region_id,
        ) from exc

    if params.slot:
        placement["slot"] = params.slot
    if params.repeat:
        placement["repeat"] = params.repeat
    for name in ("breakBefore", "breakAfter", "keepTogether", "allowSplit"):
        value = getattr(params, name)
        if value is None:
            continue
        placement[name] = bool(value)

    layout["print"] = placement
    _write_layout(region, layout)

    title = str(region.get("name") or region_id)
    message = f"「{title}」的打印排版已更新。"
    detail = {"regionId": region_id, "title": title, **placement}
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


# --------------------------------------------------------------------------
# 3. 页眉
# --------------------------------------------------------------------------

class SetPageHeaderParams(BaseModel):
    """页眉内容（协议 ``PageHeaderComponent``）。"""

    title: str = Field(default="", description="页眉标题；留空 = 不改")
    logoAssetRef: str = Field(default="", description="已登记的企业标识资产；留空 = 不改")
    repeat: str = Field(
        default="",
        description="重复方式；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(PRINT_REPEAT_MODES)},
    )

    @field_validator("repeat", mode="before")
    @classmethod
    def _repeat_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()


def _set_page_header(ctx: OperationContext, params: SetPageHeaderParams) -> CapabilityOutcome:
    """设置页眉。"""
    op = "SET_PAGE_HEADER"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(PAGE_HEADER_COMPONENT_TYPE,), what="页眉区块"
    )
    component = _component(region)
    if params.title:
        component["title"] = str(params.title).strip()
    if params.logoAssetRef:
        component["logoAssetRef"] = str(params.logoAssetRef).strip()

    layout = _layout(region)
    placement = dict(layout.get("print") or {})
    placement.setdefault("slot", "HEADER")
    placement.setdefault("repeat", "EVERY_PAGE")
    if params.repeat:
        if params.repeat not in PRINT_REPEAT_MODES:
            raise _fail(
                f"重复方式 {params.repeat!r} 不支持；可用：{'、'.join(PRINT_REPEAT_MODES)}。",
                reason="invalid_print_repeat",
                constraint="repeat 必须在允许范围内",
                op=op,
                region_id=region_id,
            )
        placement["repeat"] = params.repeat
    layout["print"] = placement
    _write_layout(region, layout)
    region["component"] = component

    title = str(region.get("name") or region_id)
    message = f"「{title}」的页眉已更新。"
    detail = {"regionId": region_id, "title": title, **component, "repeat": placement["repeat"]}
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


# --------------------------------------------------------------------------
# 4. 页脚
# --------------------------------------------------------------------------

class SetPageFooterParams(BaseModel):
    """页脚内容（协议 ``PageFooterComponent``）。"""

    content: str = Field(default="", description="页脚内容；留空 = 不改")
    showPageNumber: bool | None = Field(default=None, description="是否显示页码；不给 = 不改")
    repeat: str = Field(
        default="",
        description="重复方式；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(PRINT_REPEAT_MODES)},
    )

    @field_validator("repeat", mode="before")
    @classmethod
    def _repeat_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()


def _set_page_footer(ctx: OperationContext, params: SetPageFooterParams) -> CapabilityOutcome:
    """设置页脚。"""
    op = "SET_PAGE_FOOTER"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(PAGE_FOOTER_COMPONENT_TYPE,), what="页脚区块"
    )
    component = _component(region)
    if params.content:
        component["content"] = str(params.content)
    if params.showPageNumber is not None:
        component["showPageNumber"] = bool(params.showPageNumber)

    layout = _layout(region)
    placement = dict(layout.get("print") or {})
    placement.setdefault("slot", "FOOTER")
    placement.setdefault("repeat", "EVERY_PAGE")
    if params.repeat:
        if params.repeat not in PRINT_REPEAT_MODES:
            raise _fail(
                f"重复方式 {params.repeat!r} 不支持；可用：{'、'.join(PRINT_REPEAT_MODES)}。",
                reason="invalid_print_repeat",
                constraint="repeat 必须在允许范围内",
                op=op,
                region_id=region_id,
            )
        placement["repeat"] = params.repeat
    layout["print"] = placement
    _write_layout(region, layout)
    region["component"] = component

    title = str(region.get("name") or region_id)
    message = f"「{title}」的页脚已更新。"
    detail = {
        "regionId": region_id,
        "title": title,
        "content": component.get("content"),
        "showPageNumber": bool(component.get("showPageNumber")),
        "repeat": placement["repeat"],
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


# --------------------------------------------------------------------------
# 5. 目录
# --------------------------------------------------------------------------

class SetTocParams(BaseModel):
    """目录收录范围（协议 ``TocComponent``）。"""

    includedRegionIds: list[str] = Field(
        default_factory=list, description="显式登记为章节的区域 id；留空 = 不改"
    )
    includedRoles: list[str] = Field(
        default_factory=list, description="按区域角色收录（DESCRIPTION / DETAIL …）；留空 = 不改"
    )
    excludedRegionIds: list[str] = Field(
        default_factory=list, description="排除的区域 id；留空 = 不改"
    )
    showPageNumbers: bool | None = Field(default=None, description="是否显示页码；不给 = 不改")

    @field_validator("includedRegionIds", "excludedRegionIds", mode="before")
    @classmethod
    def _id_list(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    @field_validator("includedRoles", mode="before")
    @classmethod
    def _role_list(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            return []
        return [str(item).strip().upper() for item in value if str(item).strip()]


def _set_toc(ctx: OperationContext, params: SetTocParams) -> CapabilityOutcome:
    """设置目录的收录范围。**页码由分页结果算出**，这里不写页码。"""
    op = "SET_TOC"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(TOC_COMPONENT_TYPE,), what="目录区块"
    )
    component = _component(region)
    if params.includedRegionIds:
        unknown = [
            item
            for item in params.includedRegionIds
            if ctx.find_region(item) is None
            and str(ctx.refs.get(item) or "").strip() == ""
        ]
        if unknown:
            raise _fail(
                f"要收录的区域 {unknown[0]!r} 在当前草稿里不存在。",
                reason="unknown_region",
                constraint="目录收录的区域必须存在",
                op=op,
                region_id=region_id,
            )
        component["includedRegionIds"] = list(params.includedRegionIds)
    if params.includedRoles:
        component["includedRoles"] = list(params.includedRoles)
    if params.excludedRegionIds:
        component["excludedRegionIds"] = list(params.excludedRegionIds)
    if params.showPageNumbers is not None:
        component["showPageNumbers"] = bool(params.showPageNumbers)
    region["component"] = component

    title = str(region.get("name") or region_id)
    message = f"「{title}」的目录收录范围已更新。"
    detail = {
        "regionId": region_id,
        "title": title,
        "includedRegionIds": list(component.get("includedRegionIds") or []),
        "includedRoles": list(component.get("includedRoles") or []),
        "showPageNumbers": component.get("showPageNumbers", True),
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


# --------------------------------------------------------------------------
# 6. 表格导出（续页重复表头）
# --------------------------------------------------------------------------

class SetTableExportParams(BaseModel):
    """表格的导出行为（协议 ``TableComponent.repeatHeadersOnExport``）。"""

    repeatHeadersOnExport: bool | None = Field(
        default=None, description="导出时续页是否重复表头；不给 = 不改"
    )


def _set_table_export(
    ctx: OperationContext, params: SetTableExportParams
) -> CapabilityOutcome:
    """设置表格的导出行为。"""
    op = "SET_TABLE_EXPORT"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=("TABLE",), what="表格区块"
    )
    component = _component(region)
    if params.repeatHeadersOnExport is None:
        raise _fail(
            "没有给出 repeatHeadersOnExport（导出时续页是否重复表头）。",
            reason="missing_parameter",
            constraint="必须明确说明是否重复表头",
            op=op,
            region_id=region_id,
        )
    component["repeatHeadersOnExport"] = bool(params.repeatHeadersOnExport)
    region["component"] = component

    title = str(region.get("name") or region_id)
    message = (
        f"「{title}」导出时"
        + ("会在续页重复表头。" if component["repeatHeadersOnExport"] else "不会重复表头。")
    )
    detail = {
        "regionId": region_id,
        "title": title,
        "repeatHeadersOnExport": component["repeatHeadersOnExport"],
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


# --------------------------------------------------------------------------
# 7. Excel 单元格定位
# --------------------------------------------------------------------------

class SetSheetPlacementParams(BaseModel):
    """Excel 单元格定位（协议 ``SheetPlacement``，**1 基**）。"""

    sheetName: str = Field(default="", description="工作表名；留空 = 不改")
    row: int | None = Field(default=None, description="起始行（**1 基**：B3 是 3）；不给 = 不改")
    column: int | None = Field(default=None, description="起始列（**1 基**：B3 是 2）；不给 = 不改")
    rowSpan: int | None = Field(default=None, description="预留行数；不给 = 不改")
    columnSpan: int | None = Field(default=None, description="预留列数；不给 = 不改")
    clear: bool = Field(default=False, description="是否清除该区域的 Excel 定位")


def _set_sheet_placement(
    ctx: OperationContext, params: SetSheetPlacementParams
) -> CapabilityOutcome:
    """设置某个区域在 Excel 里的位置。"""
    op = "SET_SHEET_PLACEMENT"
    region_id, region = _require_region(ctx, op)
    layout = _layout(region)

    if params.clear:
        layout.pop("sheet", None)
        _write_layout(region, layout)
        title = str(region.get("name") or region_id)
        message = f"「{title}」的 Excel 定位已清除。"
        detail = {"regionId": region_id, "title": title, "sheet": None}
        return CapabilityOutcome(
            ok=True,
            message=message,
            region_id=region_id,
            title=title,
            detail={**detail, **business_facts(message=message, detail=detail)},
        )

    current = dict(layout.get("sheet") or {})
    if params.sheetName:
        current["sheetName"] = str(params.sheetName).strip()
    if params.row is not None:
        current["row"] = params.row
    if params.column is not None:
        current["column"] = params.column
    if params.rowSpan is not None:
        current["rowSpan"] = params.rowSpan
    if params.columnSpan is not None:
        current["columnSpan"] = params.columnSpan

    try:
        placement = normalize_sheet_placement(current)
    except PageLayoutError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint="Excel 定位必须合法（工作表名、1 基行列锚点）",
            op=op,
            region_id=region_id,
        ) from exc
    layout["sheet"] = placement
    _write_layout(region, layout)

    title = str(region.get("name") or region_id)
    message = (
        f"「{title}」已定位到工作表「{placement['sheetName']}」的 "
        f"{_column_letter(placement['column'])}{placement['row']}。"
    )
    detail = {"regionId": region_id, "title": title, **placement}
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _column_letter(column: int) -> str:
    """1 → A，2 → B，26 → Z，27 → AA。"""
    index = max(int(column), 1)
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


# --------------------------------------------------------------------------
# 8. 输出档位
# --------------------------------------------------------------------------

class SetOutputProfileParams(BaseModel):
    """某个格式的输出配置（协议 ``OutputProfile``）。"""

    format: str = Field(
        default="",
        description="输出格式：HTML / PDF / XLSX / DOCX；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(OUTPUT_FORMATS)},
    )
    pageOverridePaperSize: str = Field(
        default="",
        description="该输出的纸张覆盖；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(PAPER_SIZES)},
    )
    pageOverrideOrientation: str = Field(
        default="",
        description="该输出的方向覆盖；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(ORIENTATIONS)},
    )
    pageOverrideMargin: float | None = Field(
        default=None, description="该输出的四边页边距覆盖（毫米）；不给 = 不改"
    )
    pageOverridePageNumbering: bool | None = Field(
        default=None, description="该输出是否打页码；不给 = 不改"
    )
    unsupportedComponent: str = Field(
        default="",
        description="遇到不支持的组件时：ERROR（报错）/ REGISTERED_STATIC_FALLBACK（登记过的静态降级）",
        json_schema_extra={"x-allowedValues": list(UNSUPPORTED_COMPONENT_POLICIES)},
    )
    includeHiddenRegions: bool | None = Field(
        default=None, description="是否显式包含隐藏区域；不给 = 不改"
    )
    fileNameTemplate: str = Field(default="", description="文件名模板；留空 = 不改")

    @field_validator("format", mode="before")
    @classmethod
    def _format_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()

    @field_validator("pageOverridePaperSize", mode="before")
    @classmethod
    def _paper_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()

    @field_validator("pageOverrideOrientation", mode="before")
    @classmethod
    def _orientation_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()

    @field_validator("unsupportedComponent", mode="before")
    @classmethod
    def _policy_upper(cls, value: Any) -> str:
        return str(value or "").strip().upper()


def _set_output_profile(
    ctx: OperationContext, params: SetOutputProfileParams
) -> CapabilityOutcome:
    """设置某个格式的输出配置。"""
    op = "SET_OUTPUT_PROFILE"
    fmt = str(params.format or "").strip().upper()
    if not fmt:
        raise _fail(
            "没有给出 format（要配置哪个格式的输出）。",
            reason="missing_parameter",
            constraint="必须明确输出格式",
            op=op,
        )
    if fmt not in OUTPUT_FORMATS:
        raise _fail(
            f"输出格式 {fmt!r} 不支持；可用：{'、'.join(OUTPUT_FORMATS)}。",
            reason="unsupported_output_format",
            constraint="format 必须在允许范围内",
            op=op,
        )

    outputs = _outputs_of(ctx)
    current = dict(outputs.get(fmt) or {})
    current.setdefault("format", fmt)
    current.setdefault("unsupportedComponent", "ERROR")
    current.setdefault("includeHiddenRegions", False)
    current.setdefault("fileNameTemplate", "")

    if params.unsupportedComponent:
        if params.unsupportedComponent not in UNSUPPORTED_COMPONENT_POLICIES:
            raise _fail(
                f"不支持组件的处理方式 {params.unsupportedComponent!r} 不支持；"
                f"可用：{'、'.join(UNSUPPORTED_COMPONENT_POLICIES)}。",
                reason="invalid_unsupported_component_policy",
                constraint="unsupportedComponent 必须在允许范围内",
                op=op,
            )
        current["unsupportedComponent"] = params.unsupportedComponent
    if params.includeHiddenRegions is not None:
        current["includeHiddenRegions"] = bool(params.includeHiddenRegions)
    if params.fileNameTemplate:
        current["fileNameTemplate"] = str(params.fileNameTemplate).strip()

    override = dict(current.get("pageOverride") or {})
    if params.pageOverridePaperSize:
        override["paperSize"] = params.pageOverridePaperSize
    if params.pageOverrideOrientation:
        override["orientation"] = params.pageOverrideOrientation
    if params.pageOverrideMargin is not None:
        value = params.pageOverrideMargin
        if value < MARGIN_MIN_MM or value > MARGIN_MAX_MM:
            raise _fail(
                f"输出覆盖的页边距 {value} 超出允许范围"
                f"（{MARGIN_MIN_MM:g}～{MARGIN_MAX_MM:g} 毫米）。",
                reason="margins_out_of_range",
                constraint="页边距必须在允许范围内",
                op=op,
            )
        override["margins"] = {
            "top": value,
            "right": value,
            "bottom": value,
            "left": value,
        }
    if params.pageOverridePageNumbering is not None:
        override["pageNumbering"] = bool(params.pageOverridePageNumbering)
    if override:
        current["pageOverride"] = override

    try:
        profile = normalize_output_profile(current, fmt=fmt)
    except PageLayoutError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint="输出配置必须合法",
            op=op,
        ) from exc

    outputs[fmt] = profile
    _write_outputs(ctx, outputs)

    message = f"{fmt} 输出配置已更新。"
    detail = {"format": fmt, **profile}
    return CapabilityOutcome(
        ok=True,
        message=message,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


# --------------------------------------------------------------------------
# 9. 重复区组间分页
# --------------------------------------------------------------------------

class SetRepeaterPageBreakParams(BaseModel):
    """重复区的组间分页（协议 ``RepeaterComponent.pageBreakBetweenGroups``）。"""

    pageBreakBetweenGroups: bool = Field(
        default=False, description="每组之间是否分页"
    )


def _set_repeater_page_break(
    ctx: OperationContext, params: SetRepeaterPageBreakParams
) -> CapabilityOutcome:
    """设置重复区是否组间分页。"""
    op = "SET_REPEATER_PAGE_BREAK"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=("REPEATER",), what="重复区区块"
    )
    component = _component(region)
    component["pageBreakBetweenGroups"] = bool(params.pageBreakBetweenGroups)
    region["component"] = component

    title = str(region.get("name") or region_id)
    message = (
        f"「{title}」的重复区已设置为"
        + ("组间分页。" if component["pageBreakBetweenGroups"] else "组间不分页。")
    )
    detail = {
        "regionId": region_id,
        "title": title,
        "pageBreakBetweenGroups": component["pageBreakBetweenGroups"],
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


# --------------------------------------------------------------------------
# 注册
# --------------------------------------------------------------------------

register(
    EditCapability(
        id="SET_PAGE_LAYOUT",
        family=FAMILY_LAYOUT,
        title="设置打印版式",
        description=(
            "设置**整份报表的默认打印版式**：纸张（A4 / A3 / LETTER / CUSTOM）、"
            "方向（纵向 / 横向）、四边页边距（毫米）、是否输出页码。"
            "用户说「打印用 A4」「改成横向」「页边距 20 毫米」「加页码」时用这一项。"
            "**没给的项不动**；它只改默认打印版式，不影响网页显示，"
            "某个格式单独要另一套版式时用 SET_OUTPUT_PROFILE。"
        ),
        params_schema=SetPageLayoutParams,
        executor=_set_page_layout,
        needs_target=False,
    )
)

register(
    EditCapability(
        id="SET_PRINT_PLACEMENT",
        family=FAMILY_LAYOUT,
        title="设置打印排版",
        description=(
            "设置**某个区块的打印排版**：打印槽位（页眉 / 正文 / 页脚）、"
            "重复方式（不重复 / 每页 / 首页 / 末页）、区域前分页、区域后分页、"
            "尽量整块留在同一页、允许跨页拆分。"
            "用户说「这一块前面分页」「这块别拆开」「这一块每页都出现」时用这一项。"
        ),
        params_schema=SetPrintPlacementParams,
        executor=_set_print_placement,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_PAGE_HEADER",
        family=FAMILY_LAYOUT,
        title="设置页眉",
        description=(
            "设置**页眉区块（PAGE_HEADER）**：页眉标题、已登记的企业标识、"
            "重复方式。用户说「页眉改成…」「页眉加 logo」「页眉只在第一页」时用这一项。"
        ),
        params_schema=SetPageHeaderParams,
        executor=_set_page_header,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_PAGE_FOOTER",
        family=FAMILY_LAYOUT,
        title="设置页脚",
        description=(
            "设置**页脚区块（PAGE_FOOTER）**：页脚内容、是否显示页码、重复方式。"
            "用户说「页脚改成…」「页脚带页码」「页脚只在最后一页」时用这一项。"
        ),
        params_schema=SetPageFooterParams,
        executor=_set_page_footer,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_TOC",
        family=FAMILY_LAYOUT,
        title="设置目录",
        description=(
            "设置**目录区块（TOC）**：收录哪些章节（显式列区域 id，或按区域角色收）、"
            "排除哪些章节、是否显示页码。"
            "用户说「目录收录…」「目录不要列指标卡」时用这一项。"
            "**页码由分页结果算出，不需要（也不该）手写页码。**"
        ),
        params_schema=SetTocParams,
        executor=_set_toc,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_TABLE_EXPORT",
        family=FAMILY_LAYOUT,
        title="设置表格导出行为",
        description=(
            "设置**表格区块（TABLE）**的导出行为：导出时续页是否重复表头。"
            "用户说「长表跨页要重复表头」「导出不要重复表头」时用这一项。"
        ),
        params_schema=SetTableExportParams,
        executor=_set_table_export,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_SHEET_PLACEMENT",
        family=FAMILY_LAYOUT,
        title="设置 Excel 单元格定位",
        description=(
            "设置**某个区块在 Excel 里的位置**：工作表名、起始行、起始列、"
            "预留行数与列数。**行列都是 1 基** —— 「B3」是 row=3、column=2。"
            "用户说「把明细放到『设备明细』的 B3」「概览表预留 12 行 8 列」时用这一项。"
            "定位**不改变网页顺序与打印版式**。"
        ),
        params_schema=SetSheetPlacementParams,
        executor=_set_sheet_placement,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_OUTPUT_PROFILE",
        family=FAMILY_LAYOUT,
        title="设置输出配置",
        description=(
            "设置**某个格式的输出配置**（HTML / PDF / XLSX / DOCX）："
            "该输出自己的纸张与方向覆盖、页边距覆盖、是否打页码、"
            "遇到不支持的组件时是报错还是用登记过的静态降级、"
            "是否显式包含隐藏区域、文件名模板。"
            "用户说「PDF 改成横向」「这个输出不要隐藏区域」「文件名用某某」时用这一项。"
            "**输出覆盖不污染默认打印版式** —— 两套版式各算各的页码。"
        ),
        params_schema=SetOutputProfileParams,
        executor=_set_output_profile,
        needs_target=False,
    )
)

register(
    EditCapability(
        id="SET_REPEATER_PAGE_BREAK",
        family=FAMILY_LAYOUT,
        title="设置重复区组间分页",
        description=(
            "设置**重复区（REPEATER）**是否组间分页：每组从新的一页开始。"
            "用户说「每组单独一页」「组间不要分页」时用这一项。"
        ),
        params_schema=SetRepeaterPageBreakParams,
        executor=_set_repeater_page_break,
        needs_target=True,
    )
)
