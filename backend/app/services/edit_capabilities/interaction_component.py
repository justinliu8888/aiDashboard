"""第七批：**点击交互**的编辑能力包。

用户在工作台里说这些话时，必须能落到**定义**上：

* 「把『设备耗电排名』的点击动作从筛选参数改成钻取」
* 「把点击动作改为打开系统已登记的本工作台设备详情链接」
* 「关闭『设备耗电排名』的点击交互，保留图表内容与已有数据」

**协议依据**（``report-definition-v1.md``）::

    InteractionSpec    enabled: bool, actions: List<InteractionAction]
    InteractionAction  type: FILTER_PARAMETER | DRILL_DOWN | REGISTERED_LINK
                       targetRef: string
                       bindings: Map<string, Expr>

**几条硬纪律**：

1. **取值域只定义一次**：动作类型来自 ``extended_contract``，只读目标
   来自 ``interaction_service`` 的登记处 —— 不在这里另抄一份。
2. **先校验、后落笔**：非法动作类型 / 没登记的目标 / 不存在的参数，
   整体拒绝，原定义一个字节都不改。
3. **关闭交互不等于删配置**：``enabled=false`` 时动作**保留**，
   重新打开时能恢复 —— 用户说「关掉交互」不是「删掉交互」。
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
    business_facts,
    register,
)
from app.services.extended_contract import INTERACTION_ACTION_TYPES
from app.services.interaction_service import (
    interaction_of,
    registered_target,
)


# --------------------------------------------------------------------------
# 参数契约
# --------------------------------------------------------------------------

class SetInteractionParams(BaseModel):
    """设置某个区块的**点击交互**。"""

    enabled: bool | None = Field(
        default=None,
        description="交互开关。false = 关闭点击交互（配置保留，可再打开）。",
    )
    actionType: str | None = Field(
        default=None,
        description=(
            "点击动作类型（FILTER_PARAMETER / DRILL_DOWN / REGISTERED_LINK）。"
            "不填表示不改动作类型。"
        ),
        json_schema_extra={"x-allowedValues": sorted(INTERACTION_ACTION_TYPES)},
    )
    targetRef: str | None = Field(
        default=None,
        description=(
            "动作目标：FILTER_PARAMETER 填**参数名**；"
            "DRILL_DOWN / REGISTERED_LINK 填**已登记的只读目标标识**。"
        ),
    )
    bindings: dict[str, Any] | None = Field(
        default=None,
        description="动作的受控参数绑定（协议 bindings）。",
    )

    @field_validator("actionType")
    @classmethod
    def _type_upper(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return str(value).strip().upper()


# --------------------------------------------------------------------------
# 执行
# --------------------------------------------------------------------------

def _fail(message: str, *, reason: str, constraint: str, op: str, region_id: str = "") -> CapabilityError:
    return CapabilityError(
        message,
        op=op,
        target=region_id,
        constraint=constraint,
        reason=reason,
    )


def _parameter_names(ctx: OperationContext) -> list[str]:
    """当前定义里**已定义**的参数名。"""
    definition = getattr(ctx, "definition", None)
    if not isinstance(definition, dict):
        return []
    params = definition.get("parameters")
    if isinstance(params, dict):
        return [str(name) for name in params]
    if isinstance(params, list):
        names: list[str] = []
        for item in params:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                if name:
                    names.append(name)
        return names
    return []


def _set_interaction(ctx: OperationContext, params: SetInteractionParams) -> CapabilityOutcome:
    """设置某个区块的点击交互（开关 / 动作类型 / 目标 / 绑定）。"""
    op = "SET_INTERACTION"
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

    spec = interaction_of(region)
    actions: list[dict[str, Any]] = [dict(item) for item in (spec.get("actions") or [])]
    enabled = bool(spec.get("enabled"))

    action_type = params.actionType
    target_ref = params.targetRef
    if action_type is not None and action_type not in INTERACTION_ACTION_TYPES:
        raise _fail(
            f"点击动作类型 {action_type!r} 不支持；"
            f"合法取值为 {' / '.join(sorted(INTERACTION_ACTION_TYPES))}。",
            reason="invalid_interaction_action",
            constraint="动作类型必须是已登记的三种之一",
            op=op,
            region_id=region_id,
        )

    if target_ref is not None and action_type is None:
        # 只给目标不给类型 → 用当前已有动作的类型；一个都没有就拒绝。
        existing_types = [str(item.get("type") or "") for item in actions]
        if not existing_types:
            raise _fail(
                "这个区块还没有点击动作，只改目标没有意义；请同时给出动作类型。",
                reason="missing_interaction_action",
                constraint="改目标时必须先有动作类型",
                op=op,
                region_id=region_id,
            )
        action_type = existing_types[0]

    if action_type is not None:
        effective_target = target_ref
        if effective_target is None:
            # 沿用当前同类型动作的目标；没有就按类型给默认目标。
            for item in actions:
                if str(item.get("type") or "") == action_type:
                    effective_target = str(item.get("targetRef") or "")
                    break
        if not effective_target:
            raise _fail(
                f"{action_type} 动作需要指定目标（targetRef）。",
                reason="missing_interaction_target",
                constraint="动作必须有目标",
                op=op,
                region_id=region_id,
            )
        if action_type == "FILTER_PARAMETER":
            names = _parameter_names(ctx)
            if names and effective_target not in names:
                raise _fail(
                    f"筛选动作指向参数 {effective_target!r}，但这份报表没有定义这个参数。",
                    reason="unknown_parameter",
                    constraint="筛选动作的目标必须是已定义的参数",
                    op=op,
                    region_id=region_id,
                )
        else:
            target = registered_target(effective_target)
            if target is None:
                raise _fail(
                    f"目标 {effective_target!r} 没有登记，不能打开任意地址。",
                    reason="unknown_interaction_target",
                    constraint="目标必须是已登记的只读目标",
                    op=op,
                    region_id=region_id,
                )
            if not target.get("readonly"):
                raise _fail(
                    f"目标 {effective_target!r} 不是只读目标。",
                    reason="interaction_target_not_readonly",
                    constraint="交互只能指向只读目标",
                    op=op,
                    region_id=region_id,
                )
        action = {
            "type": action_type,
            "targetRef": effective_target,
            "bindings": dict(params.bindings or {}),
        }
        # 「改成」= **换掉**这一类动作，不是再叠一条。
        #
        # 用户说「把点击动作从筛选参数改成钻取」时，期望的是**换**，
        # 不是「筛选参数 + 钻取」两个都留着（那会让一次点击有两个后果）。
        actions = [action]
        enabled = True

    if params.enabled is not None:
        enabled = bool(params.enabled)

    region["interaction"] = {"enabled": enabled, "actions": actions}

    action_desc = "、".join(
        f"{item.get('type')} → {item.get('targetRef')}" for item in actions
    )
    message = (
        f"已{'开启' if enabled else '关闭'}「{region.get('name') or region_id}」的点击交互"
        + (f"（{action_desc}）" if action_desc else "")
        + "。"
    )
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "interaction": region["interaction"],
            "enabled": enabled,
            "actions": actions,
            # 业务事实：交互开关与动作目标（追踪层读真实结论）。
            **business_facts(
                message=message,
                detail={
                    "enabled": enabled,
                    "actionTypes": [str(item.get("type")) for item in actions],
                    "targetRefs": [str(item.get("targetRef")) for item in actions],
                },
            ),
        },
    )


register(
    EditCapability(
        id="SET_INTERACTION",
        family=FAMILY_STAT,
        title="设置点击交互",
        description=(
            "设置**某个区块的点击交互**：开/关交互开关，或把点击动作改成"
            "筛选参数 / 钻取详情 / 已注册链接，并指定它的目标。"
            "用户说「点这个图筛选参数」「点击后看详情」「改成打开已登记的"
            "设备详情链接」「关掉这个图的点击」时用这一项。"
            "**关闭交互会保留动作配置** —— 重新打开即可恢复。"
        ),
        params_schema=SetInteractionParams,
        executor=_set_interaction,
        needs_target=True,
    )
)


__all__ = ["SetInteractionParams"]
