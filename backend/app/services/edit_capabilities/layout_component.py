"""第四批新增组件的编辑能力包（图片 / 图例 / 分隔线 / 留白 / 重复区 /
时间线 / 矩阵 / 透视表）。

**为什么有这一层**：第四批引入了八类新组件，但只有「造数」没有「改」的口径
—— 模型说「图片改成填满」「图例把关注改名并换颜色」「留白从 24 改成 48」
「重复区每组内部横排」「时间线标签换成事件分类」「矩阵行列对调」
「透视表打开已有总计」，都落不到定义上。

这里把**一项能力 = 一条记录**收在一起：参数说明、取值域、校验与执行实现
只写一次，模型工具与规则快路共用同一份。

**协议是唯一依据**（``report-definition-v1.md``）：

* ``ImageComponent`` = ``{assetRef, alt, fit, caption}``；
* ``LegendComponent`` = ``{items[{label, color, symbolRef}]}``；
* ``DividerComponent`` = ``{orientation}``；
* ``SpacerComponent`` = ``{size: Length}``；
* ``RepeaterComponent`` = ``{groupFields, pageBreakBetweenGroups, arrangement}``；
* ``TimelineComponent`` = ``{timeFieldRef, labelFieldRef, categoryFieldRef}``；
* ``MatrixComponent`` = ``{rowFieldRef, columnFieldRef, valueFieldRef, format}``；
* ``PivotTableComponent`` = ``{rowDimensions, columnDimensions, valueFields,
  formats, showRowTotals, showColumnTotals}``。

**图片的显示框宽高**走区域定位 ``layout.placement``（FLOW 的 ``width`` 与
``minHeight``）—— **不是**组件上的新字段。

**几条硬纪律**：

1. **先校验、后落笔**：任何一项不合法就**整体拒绝**，原定义一个字节都不改；
2. **只改该改的**：改图片适配**不碰**图片资产与图注；改图例**不碰**别处；
   改矩阵格式**不碰**行列绑定；改透视表格式**不碰**总计开关；
3. **不造数、不猜值**：字段只能取登记过的；资产只能取登记过的；
   符号只能取登记过的；
4. **总计必须有合法绑定**：打开透视表的总计前，先确认后台**已绑定的汇总
   结果**还在 —— 不许把明细重新求和当作总计（协议 §8）。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.services.edit_capabilities.base import (
    CapabilityError,
    CapabilityOutcome,
    EditCapability,
    FAMILY_STAT,
    OperationContext,
    as_number,
    business_facts,
    register,
)
from app.services.report_component_registry import (
    MATRIX_FIELDS,
    PIVOT_FIELDS,
    REPEATER_FIELDS,
    TIMELINE_FIELDS,
    field_of,
    image_asset,
    image_asset_refs,
    legend_symbol,
    legend_symbol_refs,
)
from app.services.report_presentation_service import (
    ALLOWED_FORMAT_KEYS,
    ALLOWED_FORMAT_KIND,
    ALLOWED_ROUNDING_MODE,
    FORMAT_PRECISION_MAX,
    FORMAT_PRECISION_MIN,
    LENGTH_MAX,
    LENGTH_MIN,
    LENGTH_UNITS,
)


# --------------------------------------------------------------------------
# 契约事实（取值域只在这里定义一次）
# --------------------------------------------------------------------------

#: 组件类型（协议 §4）。
IMAGE_COMPONENT_TYPE = "IMAGE"
LEGEND_COMPONENT_TYPE = "LEGEND"
DIVIDER_COMPONENT_TYPE = "DIVIDER"
SPACER_COMPONENT_TYPE = "SPACER"
REPEATER_COMPONENT_TYPE = "REPEATER"
TIMELINE_COMPONENT_TYPE = "TIMELINE"
MATRIX_COMPONENT_TYPE = "MATRIX"
PIVOT_COMPONENT_TYPE = "PIVOT_TABLE"

#: 图片适配方式（协议 ``ImageComponent.fit``）。
IMAGE_FITS: tuple[str, ...] = ("CONTAIN", "COVER")

#: 分隔线方向（协议 ``DividerComponent.orientation``）。
DIVIDER_ORIENTATIONS: tuple[str, ...] = ("HORIZONTAL", "VERTICAL")

#: 重复区每组内部的排列模式（协议 ``ContainerArrangement``）。
ARRANGEMENT_MODES: tuple[str, ...] = ("GRID", "FLOW")
ARRANGEMENT_DIRECTIONS: tuple[str, ...] = ("HORIZONTAL", "VERTICAL")
ARRANGEMENT_KEYS: tuple[str, ...] = ("mode", "columns", "direction", "gap")
ARRANGEMENT_COLUMNS_MIN = 1
ARRANGEMENT_COLUMNS_MAX = 12
ARRANGEMENT_GAP_MIN = 0
ARRANGEMENT_GAP_MAX = 96

#: 重复区子模板的类型（协议里只有 TEXT 与 METRIC_CARD 这两种能放进子模板）。
REPEATER_CHILD_TYPES: tuple[str, ...] = ("text", "metric_card")


# --------------------------------------------------------------------------
# 通用小工具
# --------------------------------------------------------------------------

def _component(region: dict[str, Any]) -> dict[str, Any]:
    component = region.get("component") if isinstance(region, dict) else None
    return component if isinstance(component, dict) else {}


def _region_title(region: dict[str, Any], region_id: str) -> str:
    return str(region.get("name") or region_id or "区块")


def _require_region(ctx: OperationContext, op: str) -> tuple[str, dict[str, Any]]:
    region_id = ctx.resolve_target(ctx.current_target)
    region = ctx.find_region(region_id)
    if region is None:
        raise CapabilityError(
            f"目标区块 {region_id!r} 不存在。",
            op=op,
            target=region_id,
            constraint="目标必须存在",
            reason="unknown_region",
        )
    return region_id, region


def _require_component_type(
    region: dict[str, Any],
    region_id: str,
    *,
    op: str,
    allowed: tuple[str, ...],
    what: str,
) -> str:
    """目标组件类型必须对得上（类型明确写成别的就拒绝）。"""
    component_type = str(_component(region).get("type") or "").strip().upper()
    if component_type not in allowed:
        raise CapabilityError(
            f"「{_region_title(region, region_id)}」是 "
            f"{component_type or '未声明类型'} 区块，不是{what}；"
            f"这项能力只能作用在 {' / '.join(allowed)} 区块上。",
            op=op,
            target=region_id,
            constraint=f"目标组件类型必须是 {' / '.join(allowed)}",
            reason="incompatible_component_type",
        )
    return component_type


def _received_type(value: Any) -> str:
    """收到的值是什么类型（错误反馈里的 ``received_type``）。

    **模型要能看出自己错在哪**：只说「必须是整数」而不说「你给的是字符串」，
    模型会把同一个错反复改数字值 —— 现场实证（第四批主链 run12 第 10 步）：
    模型连续 8 轮把 ``precision`` 从 ``"0"`` 改成 ``"1"`` 再改回来。
    """
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    if value is None:
        return "null"
    return "unknown"


def _normalize_format(
    value: Any, *, op: str, target: str, where: str
) -> dict[str, Any]:
    """显示格式：只认项目**现有**的那套键（不另造键名）。"""
    if not isinstance(value, dict):
        raise CapabilityError(
            f"{where} 的显示格式必须是对象。",
            op=op,
            target=target,
            constraint="显示格式必须是对象",
            reason="invalid_format",
        )
    for key in value:
        if key not in ALLOWED_FORMAT_KEYS:
            raise CapabilityError(
                f"{where} 的显示格式不支持 {key!r}；可用键：{'、'.join(ALLOWED_FORMAT_KEYS)}。",
                op=op,
                target=target,
                constraint="显示格式只能用项目现有的一套键",
                reason="invalid_format",
            )
    fmt: dict[str, Any] = {}
    kind = value.get("kind")
    if kind is not None:
        text = str(kind).strip().upper()
        if text not in ALLOWED_FORMAT_KIND:
            raise CapabilityError(
                f"{where} 的显示格式类型 {text!r} 不支持；可用：{'、'.join(ALLOWED_FORMAT_KIND)}。",
                op=op,
                target=target,
                constraint="显示格式类型必须在项目取值域内",
                reason="invalid_format",
            )
        fmt["kind"] = text
    precision = value.get("precision")
    if precision is not None:
        # **数字的等价写法收成数字**（``"2"`` / ``2.0`` → ``2``）：那是同一个值
        # 的另一种写法，不是别的值 —— 别因为一个引号把整轮修改判死。
        # （第三批的图表 / 表格 / 指标卡早就是这个口径，这里跟它们一致。）
        precision = as_number(precision)
        if isinstance(precision, float) and precision.is_integer():
            precision = int(precision)
        if isinstance(precision, bool) or not isinstance(precision, int):
            raise CapabilityError(
                f"{where} 的小数位必须是整数"
                f"（写成整数，例如 2；不要加引号、不要写小数）。",
                op=op,
                target=target,
                constraint="小数位必须是整数",
                reason="invalid_format",
                received_type=_received_type(value.get("precision")),
                required_type="integer",
                example={"kind": "NUMBER", "precision": 2},
            )
        if not (FORMAT_PRECISION_MIN <= precision <= FORMAT_PRECISION_MAX):
            raise CapabilityError(
                f"{where} 的小数位 {precision} 超出范围"
                f"（{FORMAT_PRECISION_MIN}–{FORMAT_PRECISION_MAX}）。",
                op=op,
                target=target,
                constraint="小数位必须在允许范围内",
                reason="invalid_format",
            )
        fmt["precision"] = precision
    unit_label = value.get("unitLabel")
    if unit_label is not None:
        fmt["unitLabel"] = str(unit_label)
    for key in ("thousandSeparator", "nullText"):
        if key in value:
            fmt[key] = value[key]
    pattern = value.get("dateTimePattern")
    if pattern is not None:
        fmt["dateTimePattern"] = str(pattern)
    rounding = value.get("roundingMode")
    if rounding is not None:
        text = str(rounding).strip().upper()
        if text not in ALLOWED_ROUNDING_MODE:
            raise CapabilityError(
                f"{where} 的舍入方式 {text!r} 不支持；可用：{'、'.join(ALLOWED_ROUNDING_MODE)}。",
                op=op,
                target=target,
                constraint="舍入方式必须在项目取值域内",
                reason="invalid_format",
            )
        fmt["roundingMode"] = text
    return fmt


def _field_ref(
    value: Any, catalog: dict[str, dict[str, Any]], *, op: str, target: str, where: str
) -> str:
    """字段引用只能取登记过的（按引用或中文名）。"""
    text = str(value or "").strip()
    if not text:
        raise CapabilityError(
            f"{where} 不能为空。",
            op=op,
            target=target,
            constraint=f"{where}必须给出",
            reason="missing_field_ref",
        )
    if field_of(catalog, text) is not None:
        return text
    for ref, entry in catalog.items():
        if str(entry.get("label") or "") == text:
            return ref
    raise CapabilityError(
        f"{where}「{text}」不在可用字段里；可用："
        + "、".join(sorted(catalog)) + "。",
        op=op,
        target=target,
        constraint=f"{where}必须是已登记的字段",
        reason="unknown_field_ref",
    )


# --------------------------------------------------------------------------
# 参数契约
# --------------------------------------------------------------------------

class SetImageParams(BaseModel):
    """图片设置：资产、替代文本、适配方式、图注、显示框宽高。"""

    assetRef: str = Field(
        default="",
        description="已登记的图片资产标识；留空 = 不改",
    )
    alt: str = Field(
        default="",
        description="替代文本（图片加载失败时显示它）；留空 = 不改",
    )
    fit: str = Field(
        default="",
        description="图片适配：CONTAIN（完整显示，可留边）或 COVER（填满，边缘裁切）；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(IMAGE_FITS)},
    )
    caption: str = Field(
        default="",
        description="图注文本；留空 = 不改",
    )
    clearCaption: bool = Field(
        default=False,
        description="是否清空图注（true = 清掉 caption 后再应用 caption）",
    )
    width: int | None = Field(
        default=None,
        description=(
            f"显示框宽度（像素）；不填 = 不改。范围 {LENGTH_MIN}–{LENGTH_MAX}"
        ),
    )
    height: int | None = Field(
        default=None,
        description=(
            f"显示框高度（像素）；不填 = 不改。范围 {LENGTH_MIN}–{LENGTH_MAX}"
        ),
    )

    @field_validator("fit", mode="before")
    @classmethod
    def _fit_text(cls, value: Any) -> str:
        return str(value or "").strip().upper()


class LegendItemParam(BaseModel):
    """一个图例项：名称 + 颜色（+ 可选符号）。"""

    label: str = Field(min_length=1, description="图例名称")
    color: str = Field(min_length=1, description="色值（例如 #16a34a）")
    symbolRef: str = Field(
        default="",
        description="已登记的符号标识；留空 = 不带符号",
    )

    @field_validator("symbolRef", mode="before")
    @classmethod
    def _symbol_text(cls, value: Any) -> str:
        return str(value or "").strip()


class SetLegendParams(BaseModel):
    """独立图例设置：整组替换 / 单项改名 / 单项换色 / 调整顺序。"""

    items: list[LegendItemParam] = Field(
        default_factory=list,
        description="整组图例项（按给出的顺序落位）；留空 = 不改",
    )
    rename: dict[str, str] = Field(
        default_factory=dict,
        description='单项改名：{"原名称": "新名称"}',
    )
    recolor: dict[str, str] = Field(
        default_factory=dict,
        description='单项换色：{"图例名称": "色值"}',
    )
    reorder: list[str] = Field(
        default_factory=list,
        description="新的顺序（按图例名称列出全部项）；留空 = 不改",
    )


class SetDividerParams(BaseModel):
    """分隔线方向。"""

    orientation: str = Field(
        default="",
        description="方向：HORIZONTAL（水平）或 VERTICAL（垂直）；留空 = 不改",
        json_schema_extra={"x-allowedValues": list(DIVIDER_ORIENTATIONS)},
    )

    @field_validator("orientation", mode="before")
    @classmethod
    def _orientation_text(cls, value: Any) -> str:
        return str(value or "").strip().upper()


class SetSpacerParams(BaseModel):
    """留白尺寸。"""

    size: int | None = Field(
        default=None,
        description=f"留白尺寸（像素）；不填 = 不改。范围 {LENGTH_MIN}–{LENGTH_MAX}",
    )
    unit: str = Field(
        default="PX",
        description="尺寸单位",
        json_schema_extra={"x-allowedValues": list(LENGTH_UNITS)},
    )

    @field_validator("unit", mode="before")
    @classmethod
    def _unit_text(cls, value: Any) -> str:
        return str(value or "PX").strip().upper()


class RepeaterChildParam(BaseModel):
    """重复区里一个子模板的改法。"""

    index: int | None = Field(
        default=None,
        description="子模板序号（0 起）；不填 = 改所有同类型的子模板",
    )
    type: str = Field(
        default="",
        description="子模板类型：text（文字）或 metric_card（指标卡）",
        json_schema_extra={"x-allowedValues": list(REPEATER_CHILD_TYPES)},
    )
    title: str = Field(default="", description="子模板标题（区域名）；留空 = 不改")
    text: str = Field(default="", description="文字子模板的完整正文；留空 = 不改")
    prefix: str = Field(
        default="",
        description="文字子模板正文的前缀（加在现有正文前面）",
    )
    label: str = Field(default="", description="指标卡的指标名称；留空 = 不改")
    fieldRef: str = Field(default="", description="指标卡绑定的字段；留空 = 不改")
    unit: str = Field(default="", description="指标卡的单位；留空 = 不改")
    precision: int | None = Field(
        default=None, description="指标卡的小数位；不填 = 不改",
    )

    @field_validator("type", mode="before")
    @classmethod
    def _type_text(cls, value: Any) -> str:
        return str(value or "").strip().lower()


class SetRepeaterParams(BaseModel):
    """重复区设置：分组字段、组内排列、子模板。"""

    groupFields: list[str] = Field(
        default_factory=list,
        description="分组字段（例如 [\"deviceName\"]）；留空 = 不改",
    )
    arrangement: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "组内排列。横向（左右并排，名称在左、指标在右）= "
            "{\"mode\": \"FLOW\", \"direction\": \"HORIZONTAL\"}"
            "（或 {\"mode\": \"GRID\", \"columns\": 2}）；"
            "竖向（上下叠放）= {\"mode\": \"FLOW\", \"direction\": \"VERTICAL\"}；"
            "columns 1-12（GRID 时的列数）、gap 0-96 像素。留空 = 不改"
        ),
    )
    children: list[RepeaterChildParam] = Field(
        default_factory=list,
        description="子模板的改法（可多项）；留空 = 不改",
    )


class SetTimelineParams(BaseModel):
    """时间线字段绑定。"""

    timeFieldRef: str = Field(default="", description="事件时间字段；留空 = 不改")
    labelFieldRef: str = Field(default="", description="事件标签字段；留空 = 不改")
    categoryFieldRef: str = Field(default="", description="事件分类字段；留空 = 不改")
    clearCategory: bool = Field(
        default=False, description="是否清空事件分类字段",
    )


class SetMatrixParams(BaseModel):
    """矩阵设置：行列绑定、值字段、格式、行列对调。"""

    rowFieldRef: str = Field(default="", description="行维度字段；留空 = 不改")
    columnFieldRef: str = Field(default="", description="列维度字段；留空 = 不改")
    valueFieldRef: str = Field(default="", description="值字段；留空 = 不改")
    format: dict[str, Any] = Field(
        default_factory=dict,
        description='值格式：{"kind": "NUMBER", "precision": 1, "unitLabel": "kWh"}',
    )
    swapAxes: bool = Field(
        default=False,
        description="是否把行列对调（行与列互换，数值跟着位置走）",
    )


class SetPivotTableParams(BaseModel):
    """透视表设置：维度、值字段、格式、总计开关。"""

    rowDimensions: list[str] = Field(
        default_factory=list, description="行维度字段；留空 = 不改",
    )
    columnDimensions: list[str] = Field(
        default_factory=list, description="列维度字段；留空 = 不改",
    )
    valueFields: list[str] = Field(
        default_factory=list, description="值字段；留空 = 不改",
    )
    formats: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description='每个值字段一份格式：{"字段名": {"kind", "precision", "unitLabel"}}',
    )
    showRowTotals: bool | None = Field(
        default=None, description="是否显示行总计；不填 = 不改",
    )
    showColumnTotals: bool | None = Field(
        default=None, description="是否显示列总计；不填 = 不改",
    )


# --------------------------------------------------------------------------
# 执行实现
# --------------------------------------------------------------------------

def _set_image(ctx: OperationContext, params: SetImageParams) -> CapabilityOutcome:
    """设置图片：资产 / 替代文本 / 适配方式 / 图注 / 显示框宽高。"""
    op = "SET_IMAGE"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(IMAGE_COMPONENT_TYPE,), what="图片区块",
    )
    component = dict(_component(region))

    asset_ref = str(params.assetRef or "").strip()
    if asset_ref:
        if image_asset(asset_ref) is None:
            raise CapabilityError(
                f"图片资产 {asset_ref!r} 没有登记；可用："
                + "、".join(image_asset_refs()) + "。",
                op=op,
                target=region_id,
                constraint="assetRef 必须是已登记的本地图片资产",
                reason="unknown_image_asset",
            )
        component["assetRef"] = asset_ref

    fit = str(params.fit or "").strip().upper()
    if fit and fit not in IMAGE_FITS:
        raise CapabilityError(
            f"图片适配方式 {fit!r} 不支持；可用：{'、'.join(IMAGE_FITS)}。",
            op=op,
            target=region_id,
            constraint="fit 必须在协议取值域内",
            reason="invalid_image_fit",
        )

    if str(params.alt or "").strip():
        component["alt"] = str(params.alt).strip()

    caption_text = str(params.caption or "")
    if params.clearCaption:
        component.pop("caption", None)
    elif caption_text:
        component["caption"] = {"format": "PLAIN", "template": caption_text}

    if fit:
        component["fit"] = fit

    region["component"] = component

    # 显示框宽高：走区域定位（FLOW 的 width / minHeight）。
    placement_note = ""
    if params.width is not None or params.height is not None:
        layout = dict(region.get("layout") or {})
        placement = dict(layout.get("placement") or {})
        if placement.get("type") != "FLOW":
            placement = {
                "type": "FLOW",
                "align": placement.get("align") or "START",
            }
        if params.width is not None:
            _check_pixels(params.width, op=op, target=region_id, where="显示框宽度")
            placement["width"] = {"value": params.width, "unit": "PX"}
        if params.height is not None:
            _check_pixels(params.height, op=op, target=region_id, where="显示框高度")
            placement["minHeight"] = {"value": params.height, "unit": "PX"}
        layout["placement"] = placement
        region["layout"] = layout
        placement_note = (
            f"显示框 {placement.get('width', {}).get('value', '—')}×"
            f"{placement.get('minHeight', {}).get('value', '—')} 像素"
        )

    title = _region_title(region, region_id)
    message = f"「{title}」的图片设置已更新"
    if placement_note:
        message += f"（{placement_note}）"
    message += "。"
    detail = {
        "regionId": region_id,
        "title": title,
        "assetRef": component.get("assetRef"),
        "alt": component.get("alt"),
        "fit": component.get("fit"),
        "caption": (component.get("caption") or {}).get("template")
        if isinstance(component.get("caption"), dict) else "",
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _check_pixels(value: int, *, op: str, target: str, where: str) -> None:
    if value < LENGTH_MIN or value > LENGTH_MAX:
        raise CapabilityError(
            f"{where} {value} 超出范围（{LENGTH_MIN}–{LENGTH_MAX} 像素）。",
            op=op,
            target=target,
            constraint=f"{where}必须在允许范围内",
            reason="out_of_range",
        )


def _set_legend(ctx: OperationContext, params: SetLegendParams) -> CapabilityOutcome:
    """设置独立图例：整组替换 / 单项改名 / 单项换色 / 调整顺序。"""
    op = "SET_LEGEND"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(LEGEND_COMPONENT_TYPE,), what="独立图例区块",
    )
    component = dict(_component(region))
    items = [
        dict(item) for item in (component.get("items") or []) if isinstance(item, dict)
    ]
    if not items:
        raise CapabilityError(
            f"「{_region_title(region, region_id)}」当前没有图例项，无法改。",
            op=op,
            target=region_id,
            constraint="目标必须有图例项",
            reason="empty_legend",
        )

    # 1) 整组替换
    if params.items:
        replaced: list[dict[str, Any]] = []
        for raw in params.items:
            symbol_ref = str(raw.symbolRef or "").strip()
            if symbol_ref and legend_symbol(symbol_ref) is None:
                raise CapabilityError(
                    f"图例符号 {symbol_ref!r} 没有登记；可用："
                    + "、".join(legend_symbol_refs()) + "。",
                    op=op,
                    target=region_id,
                    constraint="symbolRef 必须是已登记的符号",
                    reason="unknown_legend_symbol",
                )
            entry: dict[str, Any] = {
                "label": str(raw.label).strip(),
                "color": str(raw.color).strip(),
            }
            if symbol_ref:
                entry["symbolRef"] = symbol_ref
            replaced.append(entry)
        items = replaced

    # 2) 单项改名
    renamed_from: dict[str, str] = {}
    renamed_to: dict[str, str] = {}
    for old_label, new_label in params.rename.items():
        found = False
        for item in items:
            if str(item.get("label") or "") == str(old_label).strip():
                item["label"] = str(new_label).strip()
                renamed_from[str(new_label).strip()] = str(old_label).strip()
                renamed_to[str(old_label).strip()] = str(new_label).strip()
                found = True
        if not found:
            raise CapabilityError(
                f"图例里没有叫「{old_label}」这一项。",
                op=op,
                target=region_id,
                constraint="改名要指向现有图例项",
                reason="unknown_legend_item",
            )

    # 3) 单项换色
    for label, color in params.recolor.items():
        found = False
        for item in items:
            if str(item.get("label") or "") == str(label).strip():
                item["color"] = str(color).strip()
                found = True
        if not found:
            # 换色也可以按**改名前的旧名**写（用户嘴里说的往往是旧名）：
            # 旧名已经改名了，就落到它现在的名字上。
            new_label = renamed_to.get(str(label).strip())
            for item in items:
                if new_label and str(item.get("label") or "") == new_label:
                    item["color"] = str(color).strip()
                    found = True
        if not found:
            raise CapabilityError(
                f"图例里没有叫「{label}」这一项。",
                op=op,
                target=region_id,
                constraint="换色要指向现有图例项",
                reason="unknown_legend_item",
            )

    # 4) 调整顺序
    if params.reorder:
        order = [str(label).strip() for label in params.reorder]
        by_label = {str(item.get("label") or ""): item for item in items}
        # 顺序也可以按**改名前的旧名**写（模型常这么写）：旧名换成新名。
        order = [
            label if label in by_label else renamed_to.get(label, label)
            for label in order
        ]
        if set(order) != set(by_label):
            raise CapabilityError(
                "调整顺序要列出全部图例名称（当前是 "
                + "、".join(by_label) + "）。",
                op=op,
                target=region_id,
                constraint="reorder 必须覆盖全部图例项",
                reason="incomplete_legend_reorder",
            )
        items = [by_label[label] for label in order]

    component["items"] = items
    region["component"] = component

    title = _region_title(region, region_id)
    order_text = "、".join(str(item.get("label") or "") for item in items)
    message = f"「{title}」的图例已更新（{order_text}）。"
    detail = {
        "regionId": region_id,
        "title": title,
        "items": items,
        "order": order_text,
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _set_divider(ctx: OperationContext, params: SetDividerParams) -> CapabilityOutcome:
    """设置分隔线方向。"""
    op = "SET_DIVIDER"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(DIVIDER_COMPONENT_TYPE,), what="分隔线区块",
    )
    orientation = str(params.orientation or "").strip().upper()
    if not orientation:
        raise CapabilityError(
            "没有给出分隔线方向。",
            op=op,
            target=region_id,
            constraint="orientation 必须给出",
            reason="missing_orientation",
        )
    if orientation not in DIVIDER_ORIENTATIONS:
        raise CapabilityError(
            f"分隔线方向 {orientation!r} 不支持；可用：{'、'.join(DIVIDER_ORIENTATIONS)}。",
            op=op,
            target=region_id,
            constraint="orientation 必须在协议取值域内",
            reason="invalid_divider_orientation",
        )
    component = dict(_component(region))
    component["orientation"] = orientation
    region["component"] = component
    title = _region_title(region, region_id)
    message = f"「{title}」的分隔线已改为{'水平' if orientation == 'HORIZONTAL' else '垂直'}。"
    detail = {"regionId": region_id, "title": title, "orientation": orientation}
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _set_spacer(ctx: OperationContext, params: SetSpacerParams) -> CapabilityOutcome:
    """设置留白尺寸。"""
    op = "SET_SPACER"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(SPACER_COMPONENT_TYPE,), what="留白区块",
    )
    if params.size is None:
        raise CapabilityError(
            "没有给出留白尺寸。",
            op=op,
            target=region_id,
            constraint="size 必须给出",
            reason="missing_spacer_size",
        )
    unit = str(params.unit or "PX").strip().upper()
    if unit not in LENGTH_UNITS:
        raise CapabilityError(
            f"留白单位 {unit!r} 不支持；可用：{'、'.join(LENGTH_UNITS)}。",
            op=op,
            target=region_id,
            constraint="unit 必须在协议取值域内",
            reason="invalid_length_unit",
        )
    if unit == "PERCENT":
        raise CapabilityError(
            "留白尺寸要用像素（PX），不支持百分比。",
            op=op,
            target=region_id,
            constraint="留白单位只能是像素",
            reason="invalid_length_unit",
        )
    _check_pixels(params.size, op=op, target=region_id, where="留白尺寸")
    component = dict(_component(region))
    component["size"] = {"value": params.size, "unit": unit}
    region["component"] = component
    title = _region_title(region, region_id)
    message = f"「{title}」的留白已改为 {params.size} 像素。"
    detail = {"regionId": region_id, "title": title, "size": component["size"]}
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _set_repeater(ctx: OperationContext, params: SetRepeaterParams) -> CapabilityOutcome:
    """设置重复区：分组字段、组内排列、子模板。"""
    op = "SET_REPEATER"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(REPEATER_COMPONENT_TYPE,), what="重复区",
    )
    component = dict(_component(region))

    group_fields: list[str] = []
    for raw in params.groupFields:
        group_fields.append(
            _field_ref(
                raw, REPEATER_FIELDS, op=op, target=region_id, where="分组字段",
            )
        )

    arrangement: dict[str, Any] = {}
    if params.arrangement:
        raw = params.arrangement
        for key in raw:
            if key not in ARRANGEMENT_KEYS:
                raise CapabilityError(
                    f"组内排列不支持 {key!r}；可用键：{'、'.join(ARRANGEMENT_KEYS)}。",
                    op=op,
                    target=region_id,
                    constraint="排列参数只能用协议里的那几个键",
                    reason="invalid_arrangement",
                )
        arrangement = dict(raw)
        mode = str(arrangement.get("mode") or "").strip().upper()
        if mode and mode not in ARRANGEMENT_MODES:
            raise CapabilityError(
                f"排列方式 {mode!r} 不支持；可用：{'、'.join(ARRANGEMENT_MODES)}。",
                op=op,
                target=region_id,
                constraint="排列方式必须在协议取值域内",
                reason="invalid_arrangement",
            )
        direction = str(arrangement.get("direction") or "").strip().upper()
        if direction and direction not in ARRANGEMENT_DIRECTIONS:
            raise CapabilityError(
                f"排列方向 {direction!r} 不支持；可用：{'、'.join(ARRANGEMENT_DIRECTIONS)}。",
                op=op,
                target=region_id,
                constraint="排列方向必须在协议取值域内",
                reason="invalid_arrangement",
            )
        columns = arrangement.get("columns")
        if columns is not None:
            columns = as_number(columns)
            if isinstance(columns, float) and columns.is_integer():
                columns = int(columns)
            if isinstance(columns, bool) or not isinstance(columns, int):
                raise CapabilityError(
                    "排列列数必须是整数（写成整数，例如 2；不要加引号）。",
                    op=op,
                    target=region_id,
                    constraint="排列列数必须是整数",
                    reason="invalid_arrangement",
                    received_type=_received_type(arrangement.get("columns")),
                    required_type="integer",
                    example={"mode": "GRID", "columns": 2},
                )
            if not (ARRANGEMENT_COLUMNS_MIN <= columns <= ARRANGEMENT_COLUMNS_MAX):
                raise CapabilityError(
                    f"排列列数 {columns} 超出范围"
                    f"（{ARRANGEMENT_COLUMNS_MIN}–{ARRANGEMENT_COLUMNS_MAX}）。",
                    op=op,
                    target=region_id,
                    constraint="排列列数必须在允许范围内",
                    reason="out_of_range",
                )
        gap = arrangement.get("gap")
        if gap is not None:
            if isinstance(gap, bool):
                raise CapabilityError(
                    "排列间距必须是整数。",
                    op=op,
                    target=region_id,
                    constraint="排列间距必须是整数",
                    reason="invalid_arrangement",
                )
            if isinstance(gap, dict):
                # 协议 ``Length``（``{value, unit}``）：模型可能直接写这一种。
                gap_value = gap.get("value")
                unit = str(gap.get("unit") or "PX").upper()
                if unit not in LENGTH_UNITS:
                    raise CapabilityError(
                        f"排列间距的单位 {unit!r} 不支持；可用：{'、'.join(LENGTH_UNITS)}。",
                        op=op,
                        target=region_id,
                        constraint="排列间距的单位必须在协议取值域内",
                        reason="invalid_arrangement",
                    )
            else:
                # 数字的等价写法（``"8"`` / ``8.0``）收成数字。
                gap_value = as_number(gap)
                if isinstance(gap_value, float) and gap_value.is_integer():
                    gap_value = int(gap_value)
            if isinstance(gap_value, bool) or not isinstance(gap_value, int):
                raise CapabilityError(
                    "排列间距必须是整数（写成整数，例如 8；不要加引号）"
                    "或协议长度（{value, unit}）。",
                    op=op,
                    target=region_id,
                    constraint="排列间距必须是整数",
                    reason="invalid_arrangement",
                    received_type=_received_type(arrangement.get("gap")),
                    required_type="integer",
                    example={"mode": "GRID", "gap": 8},
                )
            if not (ARRANGEMENT_GAP_MIN <= gap_value <= ARRANGEMENT_GAP_MAX):
                raise CapabilityError(
                    f"排列间距 {gap_value} 超出范围"
                    f"（{ARRANGEMENT_GAP_MIN}–{ARRANGEMENT_GAP_MAX}）。",
                    op=op,
                    target=region_id,
                    constraint="排列间距必须在允许范围内",
                    reason="out_of_range",
                )
            # 落笔统一成协议 ``Length`` —— 与容器排列同一套写法。
            arrangement["gap"] = {"value": gap_value, "unit": "PX"}

    # 子模板改法：先**全部校验**，再落笔。
    children = [
        dict(child)
        for child in (region.get("children") or [])
        if isinstance(child, dict)
    ]
    if params.children:
        if not children:
            raise CapabilityError(
                f"「{_region_title(region, region_id)}」的重复区里没有子模板。",
                op=op,
                target=region_id,
                constraint="重复区必须有子模板",
                reason="empty_repeater_template",
            )
        for change in params.children:
            child_type = str(change.type or "").strip().lower()
            if child_type and child_type not in REPEATER_CHILD_TYPES:
                raise CapabilityError(
                    f"子模板类型 {change.type!r} 不支持；可用："
                    + "、".join(REPEATER_CHILD_TYPES) + "。",
                    op=op,
                    target=region_id,
                    constraint="子模板类型必须在协议取值域内",
                    reason="invalid_repeater_child_type",
                )
            targets = _repeater_child_targets(
                children, change, op=op, target=region_id,
            )
            for child in targets:
                _apply_repeater_child_change(
                    child, change, child_type=child_type, op=op, target=region_id,
                )

    if group_fields:
        component["groupFields"] = group_fields
    if arrangement:
        merged = dict(component.get("arrangement") or {})
        merged.update(arrangement)
        component["arrangement"] = merged
    region["component"] = component
    if params.children:
        region["children"] = children

    title = _region_title(region, region_id)
    message = f"「{title}」的重复区设置已更新"
    if group_fields:
        message += f"（按 {'、'.join(group_fields)} 分组）"
    if arrangement:
        message += f"（组内排列 {arrangement.get('mode', '保持原样')}）"
    message += "。"
    detail = {
        "regionId": region_id,
        "title": title,
        "groupFields": component.get("groupFields") or [],
        "arrangement": component.get("arrangement") or {},
        "childCount": len(children),
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _repeater_child_targets(
    children: list[dict[str, Any]],
    change: RepeaterChildParam,
    *,
    op: str,
    target: str,
) -> list[dict[str, Any]]:
    """这次改法落在哪些子模板上。"""
    wanted_type = str(change.type or "").strip().lower()
    matched: list[dict[str, Any]] = []
    for child in children:
        child_component = child.get("component") or {}
        child_type = str(child_component.get("type") or "").strip().upper()
        normalized = "metric_card" if child_type == "METRIC_CARD" else (
            "text" if child_type == "TEXT" else child_type.lower()
        )
        if wanted_type and normalized != wanted_type:
            continue
        matched.append(child)
    if change.index is not None:
        if change.index < 0 or change.index >= len(children):
            raise CapabilityError(
                f"子模板序号 {change.index} 超出范围"
                f"（0–{max(len(children) - 1, 0)}）。",
                op=op,
                target=target,
                constraint="子模板序号必须在范围内",
                reason="out_of_range",
            )
        picked = [children[change.index]]
        if wanted_type:
            child_component = picked[0].get("component") or {}
            child_type = str(child_component.get("type") or "").strip().upper()
            normalized = "metric_card" if child_type == "METRIC_CARD" else (
                "text" if child_type == "TEXT" else child_type.lower()
            )
            if normalized != wanted_type:
                raise CapabilityError(
                    f"第 {change.index + 1} 个子模板是 {normalized}，不是 {wanted_type}。",
                    op=op,
                    target=target,
                    constraint="子模板序号与类型要对得上",
                    reason="repeater_child_type_mismatch",
                )
        return picked
    if not matched:
        raise CapabilityError(
            f"重复区里没有类型是「{wanted_type}」的子模板。",
            op=op,
            target=target,
            constraint="子模板类型必须存在",
            reason="repeater_child_not_found",
        )
    return matched


def _apply_repeater_child_change(
    child: dict[str, Any],
    change: RepeaterChildParam,
    *,
    child_type: str,
    op: str,
    target: str,
) -> None:
    """把一次子模板改法落到一个子模板上（只改该改的）。"""
    component = dict(child.get("component") or {})
    if change.title:
        child["name"] = str(change.title).strip()
    if child_type == "text":
        content = dict(component.get("content") or {})
        template = str(content.get("template") or "")
        if change.text:
            content["template"] = str(change.text)
        elif change.prefix:
            content["template"] = f"{str(change.prefix)}{template}"
        if content:
            component["content"] = content
    elif child_type == "metric_card":
        metric = dict(component.get("metric") or {})
        if change.label:
            metric["label"] = str(change.label).strip()
        if change.fieldRef:
            metric["fieldRef"] = _field_ref(
                change.fieldRef, REPEATER_FIELDS,
                op=op, target=target, where="指标卡字段",
            )
        fmt = dict(metric.get("format") or {})
        if change.unit:
            fmt["unitLabel"] = str(change.unit).strip()
        if change.precision is not None:
            if not (FORMAT_PRECISION_MIN <= change.precision <= FORMAT_PRECISION_MAX):
                raise CapabilityError(
                    f"指标卡小数位 {change.precision} 超出范围"
                    f"（{FORMAT_PRECISION_MIN}–{FORMAT_PRECISION_MAX}）。",
                    op=op,
                    target=target,
                    constraint="小数位必须在允许范围内",
                    reason="out_of_range",
                )
            fmt["precision"] = change.precision
        if fmt:
            fmt.setdefault("kind", "NUMBER")
            metric["format"] = fmt
        component["metric"] = metric
    child["component"] = component


def _set_timeline(ctx: OperationContext, params: SetTimelineParams) -> CapabilityOutcome:
    """设置时间线字段绑定。"""
    op = "SET_TIMELINE"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(TIMELINE_COMPONENT_TYPE,), what="时间线区块",
    )
    component = dict(_component(region))
    if params.timeFieldRef:
        component["timeFieldRef"] = _field_ref(
            params.timeFieldRef, TIMELINE_FIELDS,
            op=op, target=region_id, where="事件时间字段",
        )
    if params.labelFieldRef:
        component["labelFieldRef"] = _field_ref(
            params.labelFieldRef, TIMELINE_FIELDS,
            op=op, target=region_id, where="事件标签字段",
        )
    if params.clearCategory:
        component.pop("categoryFieldRef", None)
    elif params.categoryFieldRef:
        component["categoryFieldRef"] = _field_ref(
            params.categoryFieldRef, TIMELINE_FIELDS,
            op=op, target=region_id, where="事件分类字段",
        )
    region["component"] = component
    title = _region_title(region, region_id)
    message = (
        f"「{title}」的时间线字段已更新"
        f"（时间 {component.get('timeFieldRef')}、"
        f"标签 {component.get('labelFieldRef')}、"
        f"分类 {component.get('categoryFieldRef') or '无'}）。"
    )
    detail = {
        "regionId": region_id,
        "title": title,
        "timeFieldRef": component.get("timeFieldRef"),
        "labelFieldRef": component.get("labelFieldRef"),
        "categoryFieldRef": component.get("categoryFieldRef") or "",
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _set_matrix(ctx: OperationContext, params: SetMatrixParams) -> CapabilityOutcome:
    """设置矩阵：行列绑定、值字段、格式、行列对调。"""
    op = "SET_MATRIX"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(MATRIX_COMPONENT_TYPE,), what="矩阵区块",
    )
    component = dict(_component(region))
    # 对调前的行列绑定（用来判断模型是不是**已经**用交换后的字段表达了同一次对调）。
    original_row = str(component.get("rowFieldRef") or "")
    original_column = str(component.get("columnFieldRef") or "")
    if params.rowFieldRef:
        component["rowFieldRef"] = _field_ref(
            params.rowFieldRef, MATRIX_FIELDS,
            op=op, target=region_id, where="行维度字段",
        )
    if params.columnFieldRef:
        component["columnFieldRef"] = _field_ref(
            params.columnFieldRef, MATRIX_FIELDS,
            op=op, target=region_id, where="列维度字段",
        )
    if params.valueFieldRef:
        component["valueFieldRef"] = _field_ref(
            params.valueFieldRef, MATRIX_FIELDS,
            op=op, target=region_id, where="值字段",
        )
    if params.format:
        component["format"] = _normalize_format(
            params.format, op=op, target=region_id, where="矩阵值格式",
        )
    if params.swapAxes:
        row_field = str(component.get("rowFieldRef") or "")
        column_field = str(component.get("columnFieldRef") or "")
        if not row_field or not column_field:
            raise CapabilityError(
                "行列对调前必须先有行维度与列维度。",
                op=op,
                target=region_id,
                constraint="行列对调需要完整的行列绑定",
                reason="missing_matrix_axes",
            )
        # **同一次对调只做一次**：模型可能既把行列字段互换、又把
        # ``swapAxes`` 置 true —— 那是同一次意图说了两遍。对调两次
        # 等于没对调（页面看着毫无变化），所以这里认「字段已经互换
        # 过了」，不再动一次。
        already_swapped = bool(
            original_row
            and original_column
            and row_field == original_column
            and column_field == original_row
        )
        if not already_swapped:
            component["rowFieldRef"] = column_field
            component["columnFieldRef"] = row_field
    region["component"] = component
    title = _region_title(region, region_id)
    message = (
        f"「{title}」的矩阵已更新"
        f"（行 {component.get('rowFieldRef')}、列 {component.get('columnFieldRef')}、"
        f"值 {component.get('valueFieldRef')}）。"
    )
    detail = {
        "regionId": region_id,
        "title": title,
        "rowFieldRef": component.get("rowFieldRef"),
        "columnFieldRef": component.get("columnFieldRef"),
        "valueFieldRef": component.get("valueFieldRef"),
        "format": component.get("format") or {},
        "swapped": params.swapAxes,
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


def _set_pivot_table(
    ctx: OperationContext, params: SetPivotTableParams
) -> CapabilityOutcome:
    """设置透视表：维度、值字段、格式、总计开关。"""
    op = "SET_PIVOT_TABLE"
    region_id, region = _require_region(ctx, op)
    _require_component_type(
        region, region_id, op=op, allowed=(PIVOT_COMPONENT_TYPE,), what="透视表区块",
    )
    component = dict(_component(region))

    def _dims(raw: list[str], where: str) -> list[str]:
        out: list[str] = []
        for item in raw:
            ref = _field_ref(item, PIVOT_FIELDS, op=op, target=region_id, where=where)
            if ref not in out:
                out.append(ref)
        return out

    if params.rowDimensions:
        component["rowDimensions"] = _dims(params.rowDimensions, "行维度字段")
    if params.columnDimensions:
        component["columnDimensions"] = _dims(params.columnDimensions, "列维度字段")
    if params.valueFields:
        component["valueFields"] = _dims(params.valueFields, "值字段")

    formats = dict(component.get("formats") or {})
    for key, raw in params.formats.items():
        ref = _field_ref(key, PIVOT_FIELDS, op=op, target=region_id, where="值字段")
        formats[ref] = _normalize_format(
            raw, op=op, target=region_id, where=f"值字段 {ref} 的格式",
        )
    if params.formats:
        component["formats"] = formats

    # 总计：**必须有合法的汇总绑定**（协议 §8）。
    binding = dict(region.get("binding") or {})
    summaries = [
        dict(item) for item in (binding.get("summaries") or []) if isinstance(item, dict)
    ]
    bound_fields = {
        str(item.get("fieldRef") or "") for item in summaries
    }
    for flag_name, summary_field, label in (
        ("showRowTotals", "rowTotals", "行总计"),
        ("showColumnTotals", "columnTotals", "列总计"),
    ):
        flag = getattr(params, flag_name)
        if flag is None:
            continue
        if flag and summary_field not in bound_fields:
            raise CapabilityError(
                f"不能打开{label}：这一块没有绑定后台已算好的{label}结果"
                "（binding.summaries 里没有它）。",
                op=op,
                target=region_id,
                constraint="打开总计前必须有合法的汇总绑定",
                reason="totals_binding_missing",
            )
        component[flag_name] = flag

    region["component"] = component
    title = _region_title(region, region_id)
    message = (
        f"「{title}」的透视表已更新"
        f"（行 {'、'.join(component.get('rowDimensions') or [])}、"
        f"列 {'、'.join(component.get('columnDimensions') or [])}、"
        f"值 {'、'.join(component.get('valueFields') or [])}）。"
    )
    detail = {
        "regionId": region_id,
        "title": title,
        "rowDimensions": component.get("rowDimensions") or [],
        "columnDimensions": component.get("columnDimensions") or [],
        "valueFields": component.get("valueFields") or [],
        "formats": component.get("formats") or {},
        "showRowTotals": component.get("showRowTotals") is True,
        "showColumnTotals": component.get("showColumnTotals") is True,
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
        id="SET_IMAGE",
        family=FAMILY_STAT,
        title="设置图片",
        description=(
            "设置**图片区块（IMAGE）**：已登记的本地图片资产、替代文本、"
            "适配方式（CONTAIN 完整显示 / COVER 填满裁切）、图注与显示框宽高。"
            "用户说「图片改成填满」「图片改回完整显示」「图注改成…」"
            "「图片宽多少」时用这一项。"
        ),
        params_schema=SetImageParams,
        executor=_set_image,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_LEGEND",
        family=FAMILY_STAT,
        title="设置独立图例",
        description=(
            "设置**独立图例（LEGEND）**：整组替换、单项改名、单项换色、调整顺序。"
            "独立图例只解释颜色与符号，不联动其它图表。"
            "用户说「图例」「图例改名」「换成蓝色」「图例顺序」时用这一项。"
        ),
        params_schema=SetLegendParams,
        executor=_set_legend,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_DIVIDER",
        family=FAMILY_STAT,
        title="设置分隔线",
        description=(
            "设置**分隔线区块（DIVIDER）**的方向（水平 / 垂直）。"
            "用户说「分隔线」「改成竖线」「保留水平线」时用这一项。"
        ),
        params_schema=SetDividerParams,
        executor=_set_divider,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_SPACER",
        family=FAMILY_STAT,
        title="设置留白",
        description=(
            "设置**留白区块（SPACER）**的尺寸（像素）。"
            "用户说「留白」「间距」「留白改成多少像素」时用这一项。"
        ),
        params_schema=SetSpacerParams,
        executor=_set_spacer,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_REPEATER",
        family=FAMILY_STAT,
        title="设置重复区",
        description=(
            "设置**重复区（REPEATER）**：分组字段、**每组内部**的排列"
            "（横向并排 / 竖向叠放），"
            "以及**子模板**（文字正文 / 指标卡名称、单位、小数位）。"
            "用户说「每组」「组内」「逐设备的…」「重复区的指标」"
            "「组内横向排列」「左右并排」时用这一项 —— "
            "区域级的 SET_FORMAT / SET_METRIC_ITEM 改不到组里的子模板。"
        ),
        params_schema=SetRepeaterParams,
        executor=_set_repeater,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_TIMELINE",
        family=FAMILY_STAT,
        title="设置时间线字段",
        description=(
            "设置**时间线区块（TIMELINE）**绑定的字段：事件时间、事件标签、事件分类。"
            "时间按类型与时区排序，标签与分类可切换。"
            "用户说「时间线」「事件标签换成…」「事件分类」时用这一项。"
        ),
        params_schema=SetTimelineParams,
        executor=_set_timeline,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_MATRIX",
        family=FAMILY_STAT,
        title="设置矩阵",
        description=(
            "设置**矩阵区块（MATRIX）**：行维度字段、列维度字段、值字段、"
            "值的显示格式，以及行列对调。"
            "用户说「矩阵」「行列对调」「行显示什么列显示什么」"
            "「矩阵保留几位小数」时用这一项 —— 区域级的 SET_FORMAT "
            "改不到矩阵的值格式（矩阵的格式在组件上）。"
            "**行列对调只说一次**：要么把 rowFieldRef 与 columnFieldRef 互换，"
            "要么把 swapAxes 置 true；两个同时用等于对调两次（页面看着没变化）。"
        ),
        params_schema=SetMatrixParams,
        executor=_set_matrix,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_PIVOT_TABLE",
        family=FAMILY_STAT,
        title="设置透视表",
        description=(
            "设置**透视表区块（PIVOT_TABLE）**：行维度、列维度、值字段、"
            "每个值字段各自的显示格式，以及行/列总计开关"
            "（总计来自后台已绑定的汇总结果，不是把明细重新求和）。"
            "用户说「透视表」「打开行总计」「关闭列总计」"
            "「透视表保留几位小数」时用这一项 —— 区域级的 SET_FORMAT "
            "改不到透视表各值字段的格式（格式在组件上）。"
        ),
        params_schema=SetPivotTableParams,
        executor=_set_pivot_table,
        needs_target=True,
    )
)


__all__ = [
    "SetDividerParams",
    "SetImageParams",
    "SetLegendParams",
    "SetMatrixParams",
    "SetPivotTableParams",
    "SetRepeaterParams",
    "SetSpacerParams",
    "SetTimelineParams",
]
