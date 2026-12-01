"""第七批：**扩展组件**（地图 / 甘特 / 关系图 / 插件）的编辑能力包。

用户在工作台里说这些话时，必须能落到**定义**上：

* 「把『区域分布』的数值颜色改为从浅蓝到深蓝」→ ``SET_MAP_STYLE``
* 「把『运维计划』的任务显示名称加上『计划：』前缀」→ ``SET_GANTT_TASK_DISPLAY``
* 「把『设备拓扑』改为流程图 / 过程图 / 拓扑图形式」→ ``SET_DIAGRAM_FORM``
* 「把插件自身支持的标题配置改成『扩展组件检查』」→ ``SET_PLUGIN_CONFIG``

**几条硬纪律**（与 ``interaction_component`` 同一套口径）：

1. **取值域只定义一次**：关系图形式与布局来自 ``extended_contract`` /
   登记处；插件版本与 Schema 校验走 ``extended_component_service``。
2. **先校验、后落笔**：非法色值 / 模板不含 ``{name}`` / 未登记布局 /
   不合法插件配置，整体拒绝，原定义一个字节都不改。
3. **只改声明，不改数据**：这些操作改的都是**展示声明**（颜色 / 名称
   模板 / 形式 / 插件配置），不碰数据、坐标、任务起止与依赖。
"""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.services.edit_capabilities.base import (
    CapabilityError,
    CapabilityOutcome,
    EditCapability,
    FAMILY_STAT,
    OperationContext,
    business_facts,
    register,
)


_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


# --------------------------------------------------------------------------
# 参数契约
# --------------------------------------------------------------------------

class SetMapStyleParams(BaseModel):
    """设置地图（点位 / 分区着色）的展示样式。"""

    valueColors: list[str] | None = Field(
        default=None,
        description=(
            "分区着色的数值色阶，从低到高（浅到深）。"
            "至少两个颜色，只接受十六进制写法（如 #eff6ff）。"
        ),
    )

    @field_validator("valueColors")
    @classmethod
    def _colors_hex(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        if len(cleaned) < 2:
            raise ValueError("数值色阶至少要两个颜色（从低到高）。")
        for item in cleaned:
            if not _COLOR_RE.match(item):
                raise ValueError(f"颜色 {item!r} 不是十六进制写法（如 #eff6ff）。")
        return cleaned


class SetGanttTaskDisplayParams(BaseModel):
    """设置甘特任务的**显示名称模板**。"""

    taskNameTemplate: str = Field(
        ...,
        description=(
            "任务显示名称的模板，必须包含 {name} 占位符"
            "（例如「计划：{name}」）。只改显示名，任务 ID、起止、"
            "进度与依赖不动。"
        ),
    )

    @field_validator("taskNameTemplate")
    @classmethod
    def _has_name(cls, value: str) -> str:
        text = str(value or "").strip()
        if "{name}" not in text:
            raise ValueError("模板里必须包含 {name} 占位符（任务名会填进去）。")
        return text


class SetDiagramFormParams(BaseModel):
    """设置关系图的形式（拓扑 / 流程 / 过程）与布局。"""

    form: str = Field(
        ...,
        description="关系图形式：TOPOLOGY / FLOW / PROCESS。",
    )
    layout: str | None = Field(
        default=None,
        description=(
            "已登记的布局标识（如 topology_layered / flow_directed / "
            "process_grouped）。不填就沿用当前布局。"
        ),
    )

    @field_validator("form")
    @classmethod
    def _form_upper(cls, value: str) -> str:
        text = str(value or "").strip().upper()
        if text not in ("TOPOLOGY", "FLOW", "PROCESS"):
            raise ValueError("形式只能是 TOPOLOGY / FLOW / PROCESS。")
        return text


class SetPluginConfigParams(BaseModel):
    """设置注册插件的受控配置（按登记的 Schema 校验）。"""

    config: dict[str, Any] = Field(
        ...,
        description="插件的配置对象（按该插件登记的参数 Schema 整体校验）。",
    )


# --------------------------------------------------------------------------
# 公共小件
# --------------------------------------------------------------------------

def _fail(message: str, *, reason: str, constraint: str, op: str, region_id: str = "") -> CapabilityError:
    return CapabilityError(
        message,
        op=op,
        target=region_id,
        constraint=constraint,
        reason=reason,
    )


def _component_of(ctx: OperationContext, op: str, wanted_type: str) -> tuple[str, dict[str, Any]]:
    """定位目标区块并确认组件类型；不对就整体拒绝。"""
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
    component = region.get("component")
    if not isinstance(component, dict) or str(component.get("type") or "") != wanted_type:
        raise _fail(
            f"「{region.get('name') or region_id}」不是{'MAP' if wanted_type == 'MAP' else wanted_type}组件，"
            "这个操作只作用于对应类型。",
            reason="wrong_component_type",
            constraint="组件类型必须匹配",
            op=op,
            region_id=region_id,
        )
    return region_id, component


# --------------------------------------------------------------------------
# 执行
# --------------------------------------------------------------------------

def _set_map_style(ctx: OperationContext, params: SetMapStyleParams) -> CapabilityOutcome:
    op = "SET_MAP_STYLE"
    region_id, component = _component_of(ctx, op, "MAP")
    if params.valueColors is None:
        raise _fail("没有给要改的样式字段。", reason="empty_params", constraint="至少给一个样式字段", op=op, region_id=region_id)
    if str(component.get("mapMode") or "POINT").upper() != "CHOROPLETH":
        raise _fail(
            f"「{component.get('mapTitle') or region_id}」是点位图，数值色阶只作用于分区着色图。",
            reason="wrong_map_mode",
            constraint="色阶只作用于 CHOROPLETH",
            op=op,
            region_id=region_id,
        )
    component["mapValueColors"] = list(params.valueColors)
    message = (
        f"已把「{component.get('mapTitle') or region_id}」的数值色阶改为"
        f"从 {params.valueColors[0]} 到 {params.valueColors[-1]}（共 {len(params.valueColors)} 档）。"
    )
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=str(component.get("mapTitle") or ""),
        detail={
            "mapValueColors": component["mapValueColors"],
            **business_facts(
                message=message,
                detail={"valueColors": component["mapValueColors"]},
            ),
        },
    )


def _set_gantt_task_display(ctx: OperationContext, params: SetGanttTaskDisplayParams) -> CapabilityOutcome:
    op = "SET_GANTT_TASK_DISPLAY"
    region_id, component = _component_of(ctx, op, "GANTT")
    component["ganttTaskNameTemplate"] = params.taskNameTemplate
    message = (
        f"已把「{component.get('title') or region_id}」的任务显示名称改为模板"
        f"「{params.taskNameTemplate}」；任务 ID、起止、进度与依赖保持不变。"
    )
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=str(component.get("title") or ""),
        detail={
            "ganttTaskNameTemplate": params.taskNameTemplate,
            **business_facts(
                message=message,
                detail={"taskNameTemplate": params.taskNameTemplate},
            ),
        },
    )


def _set_diagram_form(ctx: OperationContext, params: SetDiagramFormParams) -> CapabilityOutcome:
    from app.services.extended_component_service import (
        DEFAULT_DIAGRAM_LAYOUT_ID,
        diagram_layout,
    )

    op = "SET_DIAGRAM_FORM"
    region_id, component = _component_of(ctx, op, "DIAGRAM")
    layout_id = str(params.layout or component.get("diagramLayout") or DEFAULT_DIAGRAM_LAYOUT_ID)
    entry = diagram_layout(layout_id)
    if entry is None:
        available = []
        try:
            from app.services.extended_component_service import diagram_layout_refs

            available = list(diagram_layout_refs())
        except Exception:  # pragma: no cover - 登记处读取失败时退化为空清单
            available = []
        raise _fail(
            f"布局 {layout_id!r} 没有登记；可用布局：{'、'.join(available) or '（无）'}。",
            reason="unknown_layout",
            constraint="布局必须是已登记的",
            op=op,
            region_id=region_id,
        )
    component["diagramForm"] = params.form
    component["diagramLayout"] = layout_id
    message = (
        f"已把「{component.get('title') or region_id}」切换为{params.form}形式"
        f"（布局 {layout_id}）；节点 ID 与边保持不变。"
    )
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=str(component.get("title") or ""),
        detail={
            "diagramForm": params.form,
            "diagramLayout": layout_id,
            **business_facts(
                message=message,
                detail={"form": params.form, "layout": layout_id},
            ),
        },
    )


def _set_plugin_config(ctx: OperationContext, params: SetPluginConfigParams) -> CapabilityOutcome:
    from app.services.extended_component_service import plugin, validate_plugin_config

    op = "SET_PLUGIN_CONFIG"
    region_id, component = _component_of(ctx, op, "PLUGIN")
    plugin_ref = str(component.get("pluginRef") or "")
    version = str(component.get("pluginVersion") or "") or None
    entry = plugin(plugin_ref, version)
    if entry is None:
        raise _fail(
            f"插件 {plugin_ref!r}（版本 {version or '未指定'}）没有登记，不能改它的配置。",
            reason="unknown_plugin",
            constraint="插件必须已登记",
            op=op,
            region_id=region_id,
        )
    schema = entry.get("configSchema") or {}
    normalized, errors = validate_plugin_config(params.config, schema)
    if errors:
        raise _fail(
            f"插件 {plugin_ref!r} 的配置不合法：{'；'.join(errors)}",
            reason="invalid_plugin_config",
            constraint="配置必须通过该插件登记的 Schema",
            op=op,
            region_id=region_id,
        )
    old = dict(component.get("pluginConfig") or {})
    component["pluginConfig"] = dict(normalized)
    changed = [key for key in normalized if old.get(key) != normalized.get(key)]
    message = (
        f"已更新插件 {plugin_ref!r}（版本 {component.get('pluginVersion')}）的配置："
        f"{'、'.join(changed) or '（无变化）'}。"
    )
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=str(component.get("title") or ""),
        detail={
            "pluginConfig": component["pluginConfig"],
            **business_facts(
                message=message,
                detail={"changedKeys": changed},
            ),
        },
    )


# --------------------------------------------------------------------------
# 注册
# --------------------------------------------------------------------------

register(
    EditCapability(
        id="SET_MAP_STYLE",
        family=FAMILY_STAT,
        title="设置地图样式",
        description=(
            "设置**分区着色地图**的数值色阶（从浅到深）。"
            "用户说「把区域分布的颜色改为从浅蓝到深蓝」「换个色阶」时用这一项。"
            "只改色阶声明，不动地区代码、数值与底图。"
        ),
        params_schema=SetMapStyleParams,
        executor=_set_map_style,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_GANTT_TASK_DISPLAY",
        family=FAMILY_STAT,
        title="设置甘特任务显示名",
        description=(
            "设置**甘特图任务显示名称的模板**（必须含 {name} 占位符）。"
            "用户说「任务名加上『计划：』前缀」时用这一项。"
            "只改显示名，任务 ID、起止时间、进度与依赖不动。"
        ),
        params_schema=SetGanttTaskDisplayParams,
        executor=_set_gantt_task_display,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_DIAGRAM_FORM",
        family=FAMILY_STAT,
        title="设置关系图形式",
        description=(
            "把**关系图**切换为拓扑 / 流程 / 过程三种形式之一，"
            "并可指定已登记的布局（topology_layered / flow_directed / process_grouped）。"
            "用户说「改成流程图形式」「恢复拓扑图」时用这一项。"
            "节点 ID、标签与所有边保持不变。"
        ),
        params_schema=SetDiagramFormParams,
        executor=_set_diagram_form,
        needs_target=True,
    )
)

register(
    EditCapability(
        id="SET_PLUGIN_CONFIG",
        family=FAMILY_STAT,
        title="设置插件配置",
        description=(
            "按插件登记的参数 Schema 更新**注册插件**的受控配置"
            "（例如插件自身支持的标题）。不执行用户脚本，"
            "配置整体校验不过就整体拒绝。"
        ),
        params_schema=SetPluginConfigParams,
        executor=_set_plugin_config,
        needs_target=True,
    )
)


__all__ = [
    "SetMapStyleParams",
    "SetGanttTaskDisplayParams",
    "SetDiagramFormParams",
    "SetPluginConfigParams",
]
