"""第四批新增组件的**定义区构造**。

输入：方案板块（``componentType`` + ``fieldBindings``）。
输出：定义里的区域字典（``component`` / ``children`` / ``data`` /
``binding`` / ``layout``）。

**取值域只来自登记处**（``report_component_registry``）：

* 图片资产 → ``image_asset``；没登记的一律换成登记过的默认资产并**记下来**
  （不接受任意文件路径 —— 那等于把文件系统暴露给定义）。
* 图例符号 → ``legend_symbol``；没登记的不给 symbolRef。
* 字段 → ``field_of``；认不出的字段退回该槽位的默认字段并**记下来**。

**记下来的那些**（``notes``）会写进区域的 ``templateBinding.notes``，
页面与载荷能说清「这一处用了默认值」—— 不静默改写用户的原话。
"""
from __future__ import annotations

from typing import Any, Mapping

from app.services.report_component_registry import (
    DEFAULT_IMAGE_ASSET_REF,
    MATRIX_FIELDS,
    PIVOT_FIELDS,
    REPEATER_FIELDS,
    TIMELINE_FIELDS,
    field_of,
    image_asset,
    legend_symbol,
)

#: 第四批的组件类型（方案侧的**小写**取值）。
BATCH4_PLAN_TYPES = (
    "image",
    "legend",
    "divider",
    "spacer",
    "repeater",
    "timeline",
    "matrix",
    "pivot_table",
    # 第六批：打印专属组件（页眉 / 页脚 / 目录 / 分页）。
    "page_header",
    "page_footer",
    "toc",
    "page_break",
)

#: 分隔线 / 留白是**布局元素**：没有数据、没有统计口径，
#: 也**没有「无数据」这一说**（画成空数据卡是错的）。
STATIC_PLAN_TYPES = ("divider", "spacer")

#: 图片显示框的默认尺寸（协议：走区域定位的 FLOW width / minHeight）。
DEFAULT_IMAGE_WIDTH = 400
DEFAULT_IMAGE_HEIGHT = 160

#: 留白的默认尺寸（像素）。
DEFAULT_SPACER_SIZE = 24

#: 重复区组内排列的默认间距（像素）。
DEFAULT_REPEATER_GAP = 8

#: 独立图例的默认项（用户没指定时用这一组）。
DEFAULT_LEGEND_ITEMS: tuple[dict[str, str], ...] = (
    {"label": "正常", "color": "#16a34a"},
    {"label": "关注", "color": "#d97706"},
    {"label": "异常", "color": "#dc2626"},
)


def is_batch4_type(kind: str) -> bool:
    """这个组件类型是不是第四批新增的那八个。"""
    return str(kind or "").strip().lower() in BATCH4_PLAN_TYPES


#: 第七批新增的组件类型（方案侧的**小写**取值）。
#:
#: 地图 / 甘特 / 关系图 / 注册插件 —— 组件形状与绑定由
#: ``extended_component_service`` 按登记处定稿，这里只做**类型分派**。
BATCH7_PLAN_TYPES = (
    "map",
    "gantt",
    "diagram",
    "plugin",
)


def is_extended_type(kind: str) -> bool:
    """这个组件类型是不是第七批新增的那四类。"""
    return str(kind or "").strip().lower() in BATCH7_PLAN_TYPES


#: 第七批定义层的**大写**组件类型 → 方案层的小写类型。
BATCH7_DEFINITION_TYPES: dict[str, str] = {
    "MAP": "map",
    "GANTT": "gantt",
    "DIAGRAM": "diagram",
    "PLUGIN": "plugin",
}


#: 定义层的**大写**组件类型 → 方案层的**小写**类型。
#:
#: 两套取值域不一样（方案侧是小写，定义侧是大写）—— 这一张表是它们之间
#: **唯一**的换算处，别处各抄一份。
BATCH4_DEFINITION_TYPES: dict[str, str] = {
    "IMAGE": "image",
    "LEGEND": "legend",
    "DIVIDER": "divider",
    "SPACER": "spacer",
    "REPEATER": "repeater",
    "TIMELINE": "timeline",
    "MATRIX": "matrix",
    "PIVOT_TABLE": "pivot_table",
    # 第六批：打印专属组件。
    "PAGE_HEADER": "page_header",
    "PAGE_FOOTER": "page_footer",
    "TOC": "toc",
    "PAGE_BREAK": "page_break",
}


def plan_type_of(component_type: str) -> str:
    """定义层的大写组件类型 → 方案层的小写类型（认不出来就原样返回）。"""
    key = str(component_type or "").strip().upper()
    if key in BATCH7_DEFINITION_TYPES:
        return BATCH7_DEFINITION_TYPES[key]
    return BATCH4_DEFINITION_TYPES.get(key, str(component_type or "").strip().lower())


def _text(value: Any) -> str:
    return str(value or "").strip()


def _as_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [_text(item) for item in value if _text(item)]
    text = _text(value)
    return [text] if text else []


def resolve_field_ref(
    value: Any, catalog: Mapping[str, dict[str, Any]], default: str,
) -> tuple[str, str | None]:
    """把方案里写的字段名解析成**登记过的字段引用**。

    认得两种写法：登记里的 ``fieldRef`` 本身，或者它的中文名
    （``设备名称`` → ``deviceName``）。都认不出时退回该槽位的默认字段，
    并返回一句说明（调用方把它记进 notes，不静默改写）。
    """
    text = _text(value)
    if text:
        if field_of(dict(catalog), text) is not None:
            return text, None
        for ref, entry in catalog.items():
            if _text(entry.get("label")) == text:
                return ref, None
        return default, (
            f"字段「{text}」不在可用字段里，已改用「{default}」。"
        )
    return default, None


def _length(value: int, unit: str = "PX") -> dict[str, Any]:
    """协议 ``Length``：``{"value": n, "unit": "PX"}``。"""
    return {"value": int(value), "unit": unit}


def _generic_binding() -> tuple[dict[str, Any], dict[str, Any]]:
    """数据型新组件通用的 ``data`` / ``binding``。

    数值来自后台**固定的结构化样例**（模拟数据服务），不临时在浏览器算。
    这里的管道节点只是声明「这块有一个已绑定的结果」。
    """
    data = {
        "inputs": {"main": {"type": "SIMULATED", "periodRef": "CURRENT"}},
        "pipeline": {
            "nodes": [
                {"id": "n_main", "type": "TEXT", "inputs": ["input:main"]},
            ],
            "outputs": {"main": {"nodeRef": "node:n_main"}},
        },
    }
    binding = {"outputRef": "output:main"}
    return data, binding


def _image_component(bindings: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    notes: list[str] = []
    asset_ref = _text(bindings.get("assetRef"))
    asset = image_asset(asset_ref)
    if asset is None:
        if asset_ref:
            notes.append(
                f"图片资产「{asset_ref}」没有登记，已改用登记过的默认资产。"
            )
        asset = image_asset(DEFAULT_IMAGE_ASSET_REF) or {}
    fit = _text(bindings.get("fit")).upper() or "CONTAIN"
    if fit not in ("CONTAIN", "COVER"):
        notes.append(f"图片适配方式「{fit}」不合法，已按 CONTAIN（完整显示）处理。")
        fit = "CONTAIN"
    alt = _text(bindings.get("alt")) or _text(asset.get("alt")) or "示意图"
    caption = _text(bindings.get("caption"))
    component: dict[str, Any] = {
        "type": "IMAGE",
        "assetRef": _text(asset.get("assetRef")) or DEFAULT_IMAGE_ASSET_REF,
        "alt": alt,
        "fit": fit,
    }
    if caption:
        component["caption"] = {"format": "PLAIN", "template": caption}
    return component, notes


def _legend_component(bindings: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    notes: list[str] = []
    raw_items = bindings.get("legendItems")
    items: list[dict[str, Any]] = []
    if isinstance(raw_items, (list, tuple)) and raw_items:
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            label = _text(item.get("label"))
            color = _text(item.get("color"))
            if not label or not color:
                continue
            entry: dict[str, Any] = {"label": label, "color": color}
            symbol_ref = _text(item.get("symbolRef"))
            if symbol_ref:
                if legend_symbol(symbol_ref) is None:
                    notes.append(
                        f"图例符号「{symbol_ref}」没有登记，已按无符号处理。"
                    )
                else:
                    entry["symbolRef"] = symbol_ref
            items.append(entry)
    if not items:
        items = [dict(item) for item in DEFAULT_LEGEND_ITEMS]
        notes.append("没有给出图例项，已按默认的三色图例定稿。")
    return {"type": "LEGEND", "items": items}, notes


def _divider_component(bindings: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    notes: list[str] = []
    orientation = _text(bindings.get("dividerOrientation")).upper() or "HORIZONTAL"
    if orientation not in ("HORIZONTAL", "VERTICAL"):
        notes.append(
            f"分隔线方向「{orientation}」不合法，已按水平处理。"
        )
        orientation = "HORIZONTAL"
    return {"type": "DIVIDER", "orientation": orientation}, notes


def _spacer_component(bindings: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    notes: list[str] = []
    raw = bindings.get("spacerSize")
    size = 0
    if isinstance(raw, bool):
        raw = None
    if isinstance(raw, (int, float)):
        size = int(raw)
    elif isinstance(raw, str) and raw.strip().isdigit():
        size = int(raw.strip())
    if size <= 0:
        notes.append(
            f"留白尺寸「{raw}」不合法，已按默认的 {DEFAULT_SPACER_SIZE} 像素处理。"
        )
        size = DEFAULT_SPACER_SIZE
    return {"type": "SPACER", "size": _length(size)}, notes



# --------------------------------------------------------------------------
# 第六批：打印专属组件（页眉 / 页脚 / 目录 / 分页）
# --------------------------------------------------------------------------

#: 打印专属组件在**网页栅格**里的默认占位宽度（像素）。
DEFAULT_PRINT_WIDTH = 640


def _page_header_component(
    bindings: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """页眉：标题 + 可选的企业标识（协议 ``PageHeaderComponent``）。"""
    notes: list[str] = []
    title = _text(bindings.get("title")) or _text(bindings.get("pageHeaderTitle"))
    if not title:
        title = "页眉"
        notes.append("页眉没有给标题，已按「页眉」处理。")
    component: dict[str, Any] = {"type": "PAGE_HEADER", "title": title}
    logo = _text(bindings.get("logoAssetRef")) or _text(bindings.get("logo"))
    if logo:
        component["logoAssetRef"] = logo
    return component, notes


def _page_footer_component(
    bindings: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """页脚：内容 + 是否显示页码（协议 ``PageFooterComponent``）。"""
    notes: list[str] = []
    content = _text(bindings.get("content")) or _text(bindings.get("pageFooterContent"))
    if not content:
        content = "页脚"
        notes.append("页脚没有给内容，已按「页脚」处理。")
    show_page_number = bindings.get("showPageNumber")
    if isinstance(show_page_number, str):
        show_page_number = show_page_number.strip().lower() in {"true", "yes", "1", "是", "开"}
    component: dict[str, Any] = {
        "type": "PAGE_FOOTER",
        "content": content,
        "showPageNumber": bool(show_page_number),
    }
    return component, notes


def _toc_component(
    bindings: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """目录：收录哪些章节 + 是否显示页码（协议 ``TocComponent``）。

    ``includedRegionIds`` 是**显式登记**的章节；``includedRoles`` 按区域
    角色收；``excludedRegionIds`` 排除。页码由分页结果算出，不手写。
    """
    notes: list[str] = []

    def _string_list(value: Any) -> list[str]:
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            return []
        out: list[str] = []
        for item in value:
            text = _text(item)
            if text:
                out.append(text)
        return out

    component: dict[str, Any] = {
        "type": "TOC",
        "showPageNumbers": True,
    }
    region_ids = _string_list(bindings.get("includedRegionIds"))
    if region_ids:
        component["includedRegionIds"] = region_ids
    roles = _string_list(bindings.get("includedRoles"))
    if roles:
        component["includedRoles"] = [role.upper() for role in roles]
    excluded = _string_list(bindings.get("excludedRegionIds"))
    if excluded:
        component["excludedRegionIds"] = excluded
    show = bindings.get("showPageNumbers")
    if isinstance(show, str):
        show = show.strip().lower() in {"true", "yes", "1", "是", "开"}
    if show is not None:
        component["showPageNumbers"] = bool(show)
    if not region_ids and not roles:
        notes.append(
            "目录没有登记章节：收录范围由「章节标题层级」与区域角色自动判定，"
            "也可以显式给出 includedRegionIds。"
        )
    return component, notes


def _page_break_component(
    bindings: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """独立分页组件（协议 ``PageBreakComponent``）：后面从新页开始。"""
    return {"type": "PAGE_BREAK"}, []


def _repeater_component(
    bindings: Mapping[str, Any], *, region_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """重复区：分组字段 + 子模板。

    子模板**按字段引用**取组内的值：每组只给自己的数据，组间不串值。
    """
    notes: list[str] = []
    group_fields: list[str] = []
    for item in _as_list(bindings.get("groupFields")):
        ref, note = resolve_field_ref(item, REPEATER_FIELDS, "deviceName")
        if note:
            notes.append(note)
        if ref not in group_fields:
            group_fields.append(ref)
    if not group_fields:
        group_fields = ["deviceName"]
        notes.append("没有给出分组字段，已按「设备名称」分组。")

    children: list[dict[str, Any]] = []
    raw_children = bindings.get("repeaterChildren")
    specs = raw_children if isinstance(raw_children, (list, tuple)) else []
    for index, spec in enumerate(specs):
        if not isinstance(spec, Mapping):
            continue
        child_type = _text(spec.get("type")).lower() or "text"
        # 子模板的标题：模型给了就用它；没给就按**类型**给个说得清的名字。
        #
        # 「第 1 项」这种序号式默认名在页面上是句废话 —— 用户看到的是
        # 「分组名称」和「耗电量」，才知道那一块是什么。
        if child_type == "metric_card":
            default_title = _text(spec.get("label")) or "指标"
        else:
            default_title = "分组名称"
        child_title = _text(spec.get("title")) or default_title
        child_id = f"{region_id}_child_{index + 1}"
        if child_type == "metric_card":
            field_ref, note = resolve_field_ref(
                spec.get("fieldRef"), REPEATER_FIELDS, "energyKwh",
            )
            if note:
                notes.append(note)
            unit = _text(spec.get("unit")) or _text(
                (field_of(REPEATER_FIELDS, field_ref) or {}).get("unit")
            )
            precision = spec.get("precision")
            precision = int(precision) if isinstance(precision, int) else 1
            label = _text(spec.get("label")) or child_title
            children.append({
                "id": child_id,
                "name": child_title,
                "role": "SUMMARY",
                "component": {
                    "type": "METRIC_CARD",
                    "metric": {
                        "id": f"{child_id}_metric",
                        "label": label,
                        "fieldRef": field_ref,
                        "format": {
                            "kind": "NUMBER",
                            "precision": precision,
                            "unitLabel": unit,
                        },
                    },
                },
                "templateBinding": {
                    "previewSpec": {
                        "role": "SUMMARY",
                        "kind": "energy",
                        "unit": unit,
                        "metrics": [
                            {
                                "metricKey": field_ref,
                                "label": label,
                                "kind": "energy",
                                "unit": unit,
                                "capabilityPending": False,
                            },
                        ],
                        "columns": [],
                    },
                },
            })
            continue
        # 文字块：模板里的 ``{{字段}}`` 占位符按组内字段绑定。
        template = _text(spec.get("text")) or child_title
        bindings_map = _placeholder_bindings(template, REPEATER_FIELDS, notes)
        children.append({
            "id": child_id,
            "name": child_title,
            "role": "DESCRIPTION",
            "component": {
                "type": "TEXT",
                "content": {
                    "format": "PLAIN",
                    "template": template,
                    "bindings": bindings_map,
                },
            },
            "templateBinding": {
                "previewSpec": {
                    "role": "DESCRIPTION",
                    "kind": "generic",
                    "unit": None,
                    "metrics": [],
                    "columns": [],
                },
            },
        })
    if not children:
        notes.append("重复区没有子模板，已放一块只显示分组名的文字。")
        children.append({
            "id": f"{region_id}_child_1",
            "name": "分组名称",
            "role": "DESCRIPTION",
            "component": {
                "type": "TEXT",
                "content": {
                    "format": "PLAIN",
                    "template": "{{deviceName}}",
                    "bindings": {
                        "deviceName": {"type": "FIELD", "fieldRef": "deviceName"},
                    },
                },
            },
            "templateBinding": {
                "previewSpec": {
                    "role": "DESCRIPTION", "kind": "generic", "unit": None,
                    "metrics": [], "columns": [],
                },
            },
        })
    component = {
        "type": "REPEATER",
        "groupFields": group_fields,
        "pageBreakBetweenGroups": False,
        "arrangement": {
            "mode": "GRID",
            "columns": 1,
            "direction": "HORIZONTAL",
            # 间距走协议 ``Length``（``{value, unit}``）——
            # 与容器排列同一套写法，前端不用再猜「这是像素还是对象」。
            "gap": _length(DEFAULT_REPEATER_GAP),
        },
    }
    return component, children, notes


def _placeholder_bindings(
    template: str, catalog: Mapping[str, dict[str, Any]], notes: list[str],
) -> dict[str, Any]:
    """把模板里的 ``{{名字}}`` 占位符绑到登记过的字段上。"""
    import re

    bindings: dict[str, Any] = {}
    for match in re.finditer(r"\{\{\s*([^{}]+?)\s*\}\}", template or ""):
        name = str(match.group(1)).strip()
        if not name or name in bindings:
            continue
        ref, note = resolve_field_ref(name, catalog, name)
        if note:
            notes.append(note)
            continue
        bindings[name] = {"type": "FIELD", "fieldRef": ref}
    return bindings


def _timeline_component(bindings: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    notes: list[str] = []
    time_ref, note = resolve_field_ref(
        bindings.get("timeFieldRef"), TIMELINE_FIELDS, "eventTime",
    )
    if note:
        notes.append(note)
    label_ref, note = resolve_field_ref(
        bindings.get("labelFieldRef"), TIMELINE_FIELDS, "eventName",
    )
    if note:
        notes.append(note)
    component: dict[str, Any] = {
        "type": "TIMELINE",
        "timeFieldRef": time_ref,
        "labelFieldRef": label_ref,
    }
    category_raw = _text(bindings.get("categoryFieldRef"))
    if category_raw:
        category_ref, note = resolve_field_ref(
            category_raw, TIMELINE_FIELDS, "eventCategory",
        )
        if note:
            notes.append(note)
        else:
            component["categoryFieldRef"] = category_ref
    return component, notes


def _matrix_component(bindings: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    notes: list[str] = []
    row_ref, note = resolve_field_ref(
        bindings.get("rowFieldRef"), MATRIX_FIELDS, "deviceName",
    )
    if note:
        notes.append(note)
    column_ref, note = resolve_field_ref(
        bindings.get("columnFieldRef"), MATRIX_FIELDS, "timeSlot",
    )
    if note:
        notes.append(note)
    value_ref, note = resolve_field_ref(
        bindings.get("valueFieldRef"), MATRIX_FIELDS, "energyKwh",
    )
    if note:
        notes.append(note)
    raw_format = bindings.get("format")
    fmt = dict(raw_format) if isinstance(raw_format, Mapping) else {}
    field_entry = field_of(MATRIX_FIELDS, value_ref) or {}
    unit = _text(fmt.get("unitLabel")) or _text(field_entry.get("unit"))
    precision = fmt.get("precision")
    precision = int(precision) if isinstance(precision, int) and not isinstance(
        precision, bool
    ) else 1
    component = {
        "type": "MATRIX",
        "rowFieldRef": row_ref,
        "columnFieldRef": column_ref,
        "valueFieldRef": value_ref,
        "format": {
            "kind": _text(fmt.get("kind")).upper() or "NUMBER",
            "precision": precision,
            "unitLabel": unit,
        },
    }
    return component, notes


def _pivot_component(bindings: Mapping[str, Any]) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    notes: list[str] = []
    summaries: list[dict[str, Any]] = []

    def _dims(key: str, defaults: tuple[str, ...]) -> list[str]:
        out: list[str] = []
        for item in _as_list(bindings.get(key)):
            ref, note = resolve_field_ref(item, PIVOT_FIELDS, defaults[0])
            if note:
                notes.append(note)
            if ref not in out:
                out.append(ref)
        return out or list(defaults)

    row_dims = _dims("rowDimensions", ("roomName", "deviceName"))
    column_dims = _dims("columnDimensions", ("date",))
    value_fields: list[str] = []
    for item in _as_list(bindings.get("valueFields")):
        ref, note = resolve_field_ref(item, PIVOT_FIELDS, "energyKwh")
        if note:
            notes.append(note)
        if ref not in value_fields:
            value_fields.append(ref)
    if not value_fields:
        value_fields = ["energyKwh"]
        notes.append("没有给出透视值字段，已按「耗电量」定稿。")

    raw_formats = bindings.get("formats")
    formats: dict[str, Any] = {}
    if isinstance(raw_formats, Mapping):
        for key, raw in raw_formats.items():
            entry = field_of(PIVOT_FIELDS, _text(key))
            if entry is None:
                continue
            if not isinstance(raw, Mapping):
                continue
            precision = raw.get("precision")
            precision = (
                int(precision)
                if isinstance(precision, int) and not isinstance(precision, bool)
                else (1 if entry.get("dataType") == "DECIMAL" else 0)
            )
            unit = _text(raw.get("unitLabel")) or _text(entry.get("unit"))
            formats[entry["fieldRef"]] = {
                "kind": _text(raw.get("kind")).upper() or "NUMBER",
                "precision": precision,
                "unitLabel": unit,
            }
    for ref in value_fields:
        if ref in formats:
            continue
        entry = field_of(PIVOT_FIELDS, ref) or {}
        formats[ref] = {
            "kind": "NUMBER",
            "precision": 1 if entry.get("dataType") == "DECIMAL" else 0,
            "unitLabel": _text(entry.get("unit")),
        }

    component = {
        "type": "PIVOT_TABLE",
        "rowDimensions": row_dims,
        "columnDimensions": column_dims,
        "valueFields": value_fields,
        "formats": formats,
        "showRowTotals": False,
        "showColumnTotals": False,
    }
    # **总计的合法绑定**：协议 §8 说总计要来自引擎生成的汇总输出。
    # 这里把后台已算好的两套汇总绑上去；开关默认关闭，
    # 打开与否由编辑能力核对绑定是否还在。
    summaries = [
        {
            "label": "行总计",
            "outputRef": "output:totals",
            "fieldRef": "rowTotals",
            "basis": "FULL_RESULT",
        },
        {
            "label": "列总计",
            "outputRef": "output:totals",
            "fieldRef": "columnTotals",
            "basis": "FULL_RESULT",
        },
    ]
    return component, notes, summaries


def build_batch4_region(
    kind: str,
    *,
    title: str,
    region_id: str,
    bindings: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str]] | None:
    """构造第四批组件的定义区域；不是第四批的类型返回 ``None``。

    返回 ``(region, notes)``：``region`` 里有 ``component`` /
    ``children`` / ``data`` / ``binding``，**不含** ``id`` / ``name`` /
    ``layout`` / ``templateBinding`` —— 那几样由转换层统一补。
    """
    kind_text = _text(kind).lower()
    if kind_text in BATCH7_PLAN_TYPES:
        # 第七批：地图 / 甘特 / 关系图 / 插件。组件形状、绑定与载荷契约
        # 由 ``extended_component_service`` 按登记处定稿 —— 本模块只分派。
        from app.services.extended_component_service import build_extended_region

        return build_extended_region(
            kind_text,
            title=title,
            region_id=region_id,
            bindings=bindings,
        )
    if kind_text not in BATCH4_PLAN_TYPES:
        return None
    bindings = bindings if isinstance(bindings, Mapping) else {}

    if kind_text == "image":
        component, notes = _image_component(bindings)
        data: dict[str, Any] = {}
        binding: dict[str, Any] = {}
        children: list[dict[str, Any]] = []
        # 图片的**显示框宽高**走区域定位（协议 §5.1 FLOW 的 width /
        # minHeight），不是组件上的新字段。
        width = bindings.get("width")
        height = bindings.get("height")
        width_px = int(width) if isinstance(width, int) and not isinstance(width, bool) else DEFAULT_IMAGE_WIDTH
        height_px = int(height) if isinstance(height, int) and not isinstance(height, bool) else DEFAULT_IMAGE_HEIGHT
        placement = {
            "type": "FLOW",
            "width": _length(width_px),
            "minHeight": _length(height_px),
        }
        return {
            "role": "DESCRIPTION",
            "component": component,
            "children": children,
            "data": data,
            "binding": binding,
            "placement": placement,
            "notes": notes,
        }, notes

    if kind_text == "legend":
        component, notes = _legend_component(bindings)
        return {
            "role": "DESCRIPTION",
            "component": component,
            "children": [],
            "data": {},
            "binding": {},
            "notes": notes,
        }, notes

    if kind_text == "divider":
        component, notes = _divider_component(bindings)
        return {
            "role": "DECORATION",
            "component": component,
            "children": [],
            "data": {},
            "binding": {},
            "notes": notes,
        }, notes

    if kind_text == "spacer":
        component, notes = _spacer_component(bindings)
        return {
            "role": "DECORATION",
            "component": component,
            "children": [],
            "data": {},
            "binding": {},
            "notes": notes,
        }, notes

    if kind_text == "repeater":
        component, children, notes = _repeater_component(
            bindings, region_id=region_id,
        )
        data, binding = _generic_binding()
        return {
            "role": "DETAIL",
            "component": component,
            "children": children,
            "data": data,
            "binding": binding,
            "notes": notes,
        }, notes

    if kind_text == "timeline":
        component, notes = _timeline_component(bindings)
        data, binding = _generic_binding()
        return {
            "role": "TREND",
            "component": component,
            "children": [],
            "data": data,
            "binding": binding,
            "notes": notes,
        }, notes

    if kind_text == "matrix":
        component, notes = _matrix_component(bindings)
        data, binding = _generic_binding()
        return {
            "role": "DETAIL",
            "component": component,
            "children": [],
            "data": data,
            "binding": binding,
            "notes": notes,
        }, notes

    if kind_text == "pivot_table":
        component, notes, summaries = _pivot_component(bindings)
        data, binding = _generic_binding()
        binding = {**binding, "summaries": summaries}
        return {
            "role": "DETAIL",
            "component": component,
            "children": [],
            "data": data,
            "binding": binding,
            "notes": notes,
        }, notes

    if kind_text == "page_header":
        component, notes = _page_header_component(bindings)
        return {
            "role": "DECORATION",
            "component": component,
            "children": [],
            "data": {},
            "binding": {},
            "placement": {"type": "FLOW", "width": _length(DEFAULT_PRINT_WIDTH)},
            "print": {"slot": "HEADER", "repeat": "EVERY_PAGE"},
            "notes": notes,
        }, notes

    if kind_text == "page_footer":
        component, notes = _page_footer_component(bindings)
        return {
            "role": "DECORATION",
            "component": component,
            "children": [],
            "data": {},
            "binding": {},
            "placement": {"type": "FLOW", "width": _length(DEFAULT_PRINT_WIDTH)},
            "print": {"slot": "FOOTER", "repeat": "EVERY_PAGE"},
            "notes": notes,
        }, notes

    if kind_text == "toc":
        component, notes = _toc_component(bindings)
        return {
            "role": "DECORATION",
            "component": component,
            "children": [],
            "data": {},
            "binding": {},
            "placement": {"type": "FLOW", "width": _length(DEFAULT_PRINT_WIDTH)},
            "print": {"slot": "BODY", "repeat": "NONE"},
            "notes": notes,
        }, notes

    if kind_text == "page_break":
        component, notes = _page_break_component(bindings)
        return {
            "role": "DECORATION",
            "component": component,
            "children": [],
            "data": {},
            "binding": {},
            "placement": {"type": "FLOW", "width": _length(DEFAULT_PRINT_WIDTH)},
            "print": {"slot": "BODY", "repeat": "NONE"},
            "notes": notes,
        }, notes

    return None


__all__ = [
    "BATCH4_PLAN_TYPES",
    "DEFAULT_IMAGE_HEIGHT",
    "DEFAULT_IMAGE_WIDTH",
    "DEFAULT_PRINT_WIDTH",
    "DEFAULT_LEGEND_ITEMS",
    "DEFAULT_SPACER_SIZE",
    "STATIC_PLAN_TYPES",
    "build_batch4_region",
    "is_batch4_type",
    "resolve_field_ref",
]
