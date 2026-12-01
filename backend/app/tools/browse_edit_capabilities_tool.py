"""browse_edit_capabilities：按能力树逐层浏览草稿编辑操作（只读）。

重构目标（20261123 后台重构 04工具.md）：模型沿树逐层选操作，
每次只看到当前层的候选，选中分支后由程序展开下一层，选到具体
操作才返回参数契约。完整目录不再整份塞进系统提示。

展开记录属于**本次执行**（工具上下文 ``extra["browsedCapabilities"]``）：
可在同一轮反复调用、重新选择；``submit_edit_plan`` 提交时据此核对
「操作确实属于本轮已展开的分支」。
"""
from __future__ import annotations

from typing import Any

from app.tools.base import EDIT_STATES, ToolCategory
from app.tools.context import current_tool_context

NAME = "browse_edit_capabilities"
DESCRIPTION = (
    "按能力树逐层浏览草稿编辑操作：先看操作分组，选中分支看该分支的"
    "操作候选与用法边界，选到具体操作后返回它的参数契约与提交位置。"
    "拟定草稿修改前必须先用本工具找到要用的操作，再用 submit_edit_plan "
    "整批提交。同一轮可以反复调用、展开多个分支。"
)
PARAMETERS = {
    "type": "object",
    "properties": {
        "branchId": {
            "type": "string",
            "description": (
                "要展开的分支 ID（第一次调用留空看全部分组）。"
                "分支里的 SET_PRESENTATION 是一个包装操作："
                "隐藏/删除/复制/移动/样式等子操作在它的 params.operations[] 里。"
            ),
        },
        "op": {
            "type": "string",
            "description": (
                "要看参数契约的具体操作名（第三层）。"
                "SET_PRESENTATION 的子操作（如 HIDE_REGION）也在这里查。"
            ),
        },
    },
    "required": [],
}
CATEGORY = ToolCategory.FACT
IS_READ_ONLY = True
APPLICABLE_STATES = EDIT_STATES

#: 展开记录在工具上下文里的键。
_BROWSED_KEY = "browsedCapabilities"
_BROWSED_BRANCH_KEY = "browsedBranches"


def _record_browsed_branch(branch_id: str) -> None:
    """把展开过的分支记进本轮上下文（与操作记录同一口径，不跨执行）。"""
    ctx = current_tool_context()
    if ctx is None:
        return
    branches = ctx.extra.get(_BROWSED_BRANCH_KEY)
    if not isinstance(branches, list):
        branches = []
        ctx.extra[_BROWSED_BRANCH_KEY] = branches
    branch_id = str(branch_id or "").strip()
    if branch_id and branch_id not in branches:
        branches.append(branch_id)


def _record_browsed(op: str) -> None:
    """把这次展开到的操作记进本次执行的展开记录。"""
    ctx = current_tool_context()
    if ctx is None:
        return
    browsed = ctx.extra.get(_BROWSED_KEY)
    if not isinstance(browsed, list):
        browsed = []
        ctx.extra[_BROWSED_KEY] = browsed
    op = str(op or "").strip().upper()
    if op and op not in browsed:
        browsed.append(op)


def browsed_operations() -> list[str]:
    """本次执行已展开过参数契约的操作（含展示子操作）。"""
    ctx = current_tool_context()
    if ctx is None:
        return []
    browsed = ctx.extra.get(_BROWSED_KEY)
    if not isinstance(browsed, list):
        return []
    return [str(op or "").strip().upper() for op in browsed if str(op or "").strip()]


#: 同轮重复浏览的提醒（重复请求不再返回整份内容 —— 每次重复都烧掉
#: 一轮预算，实测模型会在能力树上重复浏览 6-8 次直到 exceed_max_iters）。
_REPEAT_HINT = (
    "这一项本轮已经展开过了，参数契约在上面，不要重复浏览。"
    "信息够了就直接调用 submit_edit_plan 提交 operations。"
)


def run(branchId: str = "", op: str = "") -> dict[str, Any]:
    """按层展开能力树。"""
    from app.services.capability_tree import (
        branch_detail,
        first_layer_index_text,
        leaf_contract,
        tree_branches,
    )

    op = str(op or "").strip().upper()
    branch_id = str(branchId or "").strip()
    browsed = set(browsed_operations())

    if op:
        if op in browsed:
            return {"found": True, "op": op, "repeat": True, "hint": _REPEAT_HINT}
        contract = leaf_contract(op)
        if contract is None:
            return {
                "found": False,
                "error": f"操作 {op} 不在能力树上；先展开分支看看有哪些操作。",
                "branches": tree_branches(),
            }
        _record_browsed(contract["op"])
        if contract.get("isPresentationSubOp"):
            _record_browsed("SET_PRESENTATION")
        return {"found": True, **contract}

    if branch_id:
        ctx = current_tool_context()
        seen_branches = (
            ctx.extra.get(_BROWSED_BRANCH_KEY)
            if ctx is not None and isinstance(ctx.extra.get(_BROWSED_BRANCH_KEY), list)
            else []
        )
        if branch_id in seen_branches:
            return {"found": True, "branchId": branch_id, "repeat": True, "hint": _REPEAT_HINT}
        detail = branch_detail(branch_id)
        if detail is None:
            return {
                "found": False,
                "error": f"分支 {branchId} 不存在。",
                "branches": tree_branches(),
            }
        _record_browsed_branch(branch_id)
        return {"found": True, **detail}
        for sub in detail.get("wrapper", {}).get("subOperations", []) or []:
            _record_browsed(f"{detail.get('wrapper', {}).get('op', '')}:{sub.get('op', '')}")
        return {"found": True, **detail}

    return {
        "found": True,
        "layer": "branches",
        "branches": tree_branches(),
        "indexText": first_layer_index_text(),
    }
