"""submit_change_plan：提交对当前草稿的修改方案（终结工具，节点 4）。

终结工具：调用即代表本轮结论已定。
产出由确定性层消费：组装成 ChangeSet，附在响应里给前端做三栏 diff。

**旧格式不再是一条「说了不算」的暗路**（第四批 X05 / X06 / X07 实测）：
旧格式的 ``changes[]`` 是**前端应用**的，而前端只认两种形状
（删除整块卡片 / 改时间窗口），其余（复制、隐藏、改名……）
一律**静默丢弃**，界面却照样写「变更已应用」。

所以这里的 ``changes[]`` 先过一遍**确定性翻译**
（``app.services.legacy_change_translation``）：

* 能翻译成能力操作（复制 / 隐藏 / 恢复显示）→ **交给能力层**
  （``submit_edit_plan``）：整批试做 → 待确认候选 → 用户点「接受修改」
  → 服务端落库。与模型直接写能力格式落到**同一个执行层**。
* 翻译不了的（改区域名 —— 产品**没有**这个能力）**当场拒绝并说清要什么**。
* 只有「改时间窗口」（前端本来就能应用）→ 保持旧行为不变。

另外两件实测出来的事也一并处理：

1. **模型会把能力格式发给本工具**（现场实证：X05 复制那一步，
   模型连着三轮把 ``{"op": "SET_PRESENTATION", ...}`` 发给本工具，
   参数表里没有这些键 → 全被丢掉 → 工具收到**空载荷**）。
   所以本工具**也认能力格式**：有 ``op`` / ``operations`` / ``params``
   就直接转交能力层。
2. **空载荷不能算「提交成功」**（现场实证：模型连着三轮提交空载荷、
   每轮都拿到 ``accepted: true``，于是它以为自己做完了，
   最后只留下一句「复制没能落下去」的自白）。
   现在空载荷**当场拒绝并说清要什么** —— 与 ``submit_edit_plan``
   的「空计划」分支一致：宁可当场说清，也不要「收下了但没改」。
"""
from __future__ import annotations

from typing import Any

from app.schemas.agent import AgentState
from app.tools.base import CHANGE_PLAN_STATES, ToolCategory
from app.tools.context import current_tool_context
from app.tools.schemas import ChangePlanPayload
from app.tools.submission import submit_payload


NAME = "submit_change_plan"
DESCRIPTION = (
    "提交对当前草稿的修改方案，这是本轮的最终结论，调用后不要再调用其他工具。"
    "每处修改给出 regionId（改哪个区块）、path（改哪个属性）、"
    "after（改成什么）和 summary（为什么这么改）。"
    "**注意**：复制、隐藏、恢复显示这类展示操作请改用 submit_edit_plan"
    "（能力格式，operations 里放 SET_PRESENTATION 的展示操作）；"
    "本工具的 changes[] 只覆盖删除整块卡片与改时间窗口这两种形状。"
)
PARAMETERS = ChangePlanPayload.model_json_schema()
#: **能力格式也认**（现场实证：模型把 ``{"op": ..., "target": ..., "params": ...}``
#: 发给本工具，参数表里没有这些键 → 全被丢掉 → 工具收到空载荷）。
#: 把它们**写进参数表**，模型照着填就是合规的。
PARAMETERS.setdefault("properties", {}).update(
    {
        "op": {
            "type": "string",
            "default": "",
            "title": "能力名",
            "description": (
                "可选：直接给一项能力操作（能力格式）。"
                "复制 / 隐藏 / 恢复显示等展示操作写 "
                '"SET_PRESENTATION"，它的 params.operations 里放展示操作。'
            ),
        },
        "target": {
            "type": "object",
            "default": {},
            "title": "操作目标",
            "description": "可选：能力格式的操作目标，形如 {\"regionId\": \"region_2\"}。",
        },
        "params": {
            "type": "object",
            "default": {},
            "title": "操作参数",
            "description": "可选：能力格式的操作参数。",
        },
        "operations": {
            "type": "array",
            "items": {"type": "object"},
            "default": [],
            "title": "操作清单",
            "description": (
                "可选：一批能力格式的操作项，每项形如 "
                '{"op": "<能力名>", "target": {...}, "params": {...}}。'
            ),
        },
        "intent": {
            "type": "string",
            "default": "",
            "title": "意图",
            "description": "可选：能力格式的意图标识。",
        },
        "summary": {
            "type": "string",
            "default": "",
            "title": "摘要",
            "description": "可选：这一批改动的一句话摘要。",
        },
    }
)
CATEGORY = ToolCategory.TERMINAL
IS_READ_ONLY = False
# 交修改方案的节点：还在收集需求时、或者草稿已就绪/待确认时。
# 校验失败节点不行 —— 那里要交的是修复方案，不是修改方案。
APPLICABLE_STATES = CHANGE_PLAN_STATES
CONCLUSION_STATES = (AgentState.DEFINITION_DRAFT_READY.value,)


def _capability_payload(
    op: str,
    target: dict[str, Any] | None,
    params: dict[str, Any] | None,
    operations: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """把「能力格式」的入参整理成 ``submit_edit_plan`` 认的操作项。"""
    steps: list[dict[str, Any]] = []
    for step in operations or []:
        if isinstance(step, dict):
            steps.append(dict(step))
    if op and not steps:
        steps.append(
            {
                "op": str(op),
                "target": dict(target or {}),
                "params": dict(params or {}),
            }
        )
    return steps


def run(
    baseDefinitionRevision: int = 0,
    changes: list[dict[str, Any]] | None = None,
    reply: str = "",
    # ---- 能力格式（模型有时会把能力载荷发给本工具） ----
    op: str = "",
    target: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    operations: list[dict[str, Any]] | None = None,
    intent: str = "",
    summary: str = "",
) -> dict[str, Any]:
    from app.services.legacy_change_translation import (
        KIND_CAPABILITY,
        KIND_REJECT,
        translate_legacy_changes,
    )

    ctx = current_tool_context()
    definition = getattr(ctx, "definition", None) if ctx is not None else None

    # ---- 能力格式：直接转交能力层 ----
    capability_steps = _capability_payload(op, target, params, operations)
    if capability_steps:
        from app.tools.submit_edit_plan_tool import run as run_edit_plan

        return run_edit_plan(
            isTemplateEdit=True,
            intent=intent or "APPLY_PRESENTATION",
            operations=capability_steps,
            reply=reply,
            summary=summary,
        )

    # ---- 旧格式：先翻译 ----
    items = [c for c in (changes or []) if isinstance(c, dict)]
    if not items:
        # **空载荷不是「提交成功」**：模型连着三轮提交空载荷、每轮都拿到
        # accepted，于是它以为自己做完了。这里当场拒绝并说清要什么。
        return {
            "accepted": False,
            "error": (
                "这次提交没有给出任何要改的内容：changes 为空，也没有能力格式的"
                "operations。请按能力格式在 operations 里给出至少一项"
                '（{"op": "<能力名>", "target": {...}, "params": {...}}），'
                "再调用一次 submit_edit_plan；如果只是想追问，请用 submit_clarification。"
            ),
            "hint": "草稿与正式数据都没有变化。",
        }

    translation = translate_legacy_changes(items, definition)

    if translation.kind == KIND_REJECT:
        return {
            "accepted": False,
            "error": translation.message,
            "hint": (
                "按上面的要求改用能力格式，再调用一次；"
                "草稿与正式数据都没有变化。"
            ),
        }

    if translation.kind == KIND_CAPABILITY:
        # 走能力层：整批试做 → 待确认候选 → 用户点「接受修改」→ 服务端落库。
        from app.tools.submit_edit_plan_tool import run as run_edit_plan

        return run_edit_plan(
            isTemplateEdit=True,
            intent="APPLY_PRESENTATION",
            operations=translation.operations,
            reply=reply,
        )

    return submit_payload(
        NAME,
        ChangePlanPayload,
        {
            "baseDefinitionRevision": baseDefinitionRevision,
            "changes": changes or [],
            "reply": reply,
        },
    )
