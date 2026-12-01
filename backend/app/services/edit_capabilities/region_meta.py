"""卡片改名能力（SET_REGION_NAME）—— 旧格式 RENAME_SECTION / RENAME_REPORT
通用改名路径的新版等价能力（20261123 后台重构 05 §3 旧功能迁移）。

复用旧实现（``template_edit_engine._apply_rename``）的语义：同步改
``region.name``、``component.title``，以及所有**与旧标题一致的专用标题
字段**（例如地图的 ``mapTitle``）。整份报表的名称由
``SET_PRESENTATION → SET_METADATA`` 负责，不在这里。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.services.edit_capabilities.base import (
    CapabilityError,
    CapabilityOutcome,
    EditCapability,
    OperationContext,
    FAMILY_BLOCK,
    business_facts,
    register,
)


class SetRegionNameParams(BaseModel):
    """改一张卡片的名称。"""

    newName: str = Field(..., description="新的卡片名称（必填，非空）")


_OP = "SET_REGION_NAME"


def _region_label(region: dict[str, Any]) -> str:
    for key in ("name", "title"):
        value = str(region.get(key) or "").strip()
        if value:
            return value
    component = region.get("component") or {}
    return str(component.get("title") or region.get("id") or "")


def _set_region_name(
    ctx: OperationContext, params: SetRegionNameParams
) -> CapabilityOutcome:
    region_id = ctx.resolve_target(ctx.current_target)
    if not region_id:
        raise CapabilityError(
            "这一步没有给出目标卡片；先用 get_current_draft 查 regionId。",
            op=_OP,
            constraint="必须给出目标卡片",
            reason="missing_target",
        )
    new_title = str(getattr(params, "newName", "") or "").strip()
    if not new_title:
        raise CapabilityError(
            "新名称为空，请填写 newName。",
            op=_OP,
            target=region_id,
            constraint="newName 必须非空",
            reason="missing_new_name",
        )
    region = ctx.find_region(region_id)
    if region is None:
        raise CapabilityError(
            f"目标区块 {region_id!r} 不存在。",
            op=_OP,
            target=region_id,
            constraint="目标必须存在",
            reason="unknown_region",
        )
    before_title = _region_label(region)
    region["name"] = new_title
    if isinstance(region.get("component"), dict):
        component = region["component"]
        component["title"] = new_title
        # 扩展组件（地图 / 甘特 / 关系图 / 插件）还有各自的**显示标题字段**
        # —— 哪个标题字段原来的值就是旧标题，就跟着一起改。
        for key in list(component.keys()):
            if not key.endswith("Title") or key == "title":
                continue
            if str(component.get(key) or "") == str(before_title):
                component[key] = new_title
    message = f"已把「{before_title}」改名为「{new_title}」。"
    detail = {
        "regionId": region_id,
        "before": before_title,
        "after": new_title,
    }
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=new_title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


register(
    EditCapability(
        id=_OP,
        family=FAMILY_BLOCK,
        title="卡片改名",
        description=(
            "改一张卡片的显示名称：region.name、component.title，以及与旧标题"
            "一致的专用标题字段（如地图 mapTitle）一起同步。"
            "**整份报表的名称**不在本能力：走 SET_PRESENTATION → SET_METADATA。"
        ),
        params_schema=SetRegionNameParams,
        executor=_set_region_name,
    )
)
