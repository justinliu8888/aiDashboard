"""旧格式改动 → 能力格式的**确定性翻译**。

为什么需要它（第四批 X05 / X06 / X07 实测暴露）
------------------------------------------------
``submit_change_plan``（旧的一步一意图格式）产出的 ``changeSet`` 是
**前端应用**的：``frontend/pages/workbench.js`` 的 ``applyChangeSet``
只认两种形状 —— 删除整块卡片、改时间窗口；其余形状（复制、隐藏、
改名……）一律**静默丢弃**，但界面上照样写「变更已应用，草稿版本 → N」。

现场实证（第四批专项 X05 / X06 / X07，真实浏览器 + 真实模型）：
用户说「复制『重复区-空数据』」「把『水平分隔线』隐藏起来」，
模型用旧格式提交，工具回 ``accepted: true``，代理回「已把 X 设为隐藏」，
**页面上一个字节没变**。这不是模型抖动，是这条旧路本身就是死路。

修法
----
旧格式的这几种改动**产品本来就有对应的能力操作**（展示服务白名单里）：
复制 / 隐藏 / 恢复显示。这里把它们**翻译成能力格式**，交给能力层
（``submit_edit_plan``）走同一条确定性执行链：

    整批试做 → 待确认候选 → 用户点「接受修改」→ 服务端落库

这样旧格式不再是一条「说了不算」的暗路；它和模型直接写能力格式
（第四批主链走的那条）落到**同一个执行层**、**同一份证据**上。

翻译不了的（旧格式里那些**没有对应能力**的形状，例如改区域名）
**当场拒绝并说清要什么**，让模型在同一轮里改用能力格式 ——
与 ``submit_edit_plan`` 里「空计划」「意图参数缺失」的处理一致：
宁可当场说清，也不要「收下了但没改」。

旧格式里**唯一保持原样**的是「改时间窗口」：前端的应用逻辑本来就能做
（``applyChangeSet`` 认这一种），没有对应能力也不需要硬造一个。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: 翻译结果种类。
KIND_CAPABILITY = "capability"  # 走能力层（整批试做 → 待确认候选）
KIND_LEGACY = "legacy"  # 保持旧行为（前端应用）
KIND_REJECT = "reject"  # 当场拒绝（说清要什么）

#: 旧格式里「复制一张卡片」的 path 写法（模型实际用过的几种）。
_COPY_PATHS = frozenset(
    {
        "regions[].copy",
        "regions[].clone",
        "regions[].duplicate",
        "copy",
        "clone",
        "duplicate",
    }
)

#: 旧格式里「显示 / 隐藏」的 path 写法。
_VISIBLE_PATHS = frozenset({"visible", "visibility", "hidden", "regions[].visible"})

#: 旧格式里「改时间窗口」的 path 写法（前端本来就能应用，保持原样）。
_TIME_WINDOW_SUFFIX = "/context/timewindow"


@dataclass
class LegacyTranslation:
    """翻译结果。

    ``kind == KIND_CAPABILITY`` 时 ``operations`` 是能力格式的操作项
    （可直接交给 ``submit_edit_plan``）；``kind == KIND_REJECT`` 时
    ``message`` 是给模型看的话。
    """

    kind: str
    operations: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""


def _normalize_path(path: Any) -> str:
    return str(path or "").strip().lower().replace("\\", "/")


def _iter_regions(definition: dict[str, Any] | None):
    """遍历定义里的全部区域（含子区域），产出 ``(区域, 父容器)``。"""
    if not isinstance(definition, dict):
        return

    def walk(nodes: Any, parent: dict[str, Any] | None):
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            yield node, parent
            yield from walk(node.get("children"), node)

    yield from walk(definition.get("regions"), None)


def _existing_ids(definition: dict[str, Any] | None) -> set[str]:
    return {
        str(region.get("id") or "")
        for region, _ in _iter_regions(definition)
        if str(region.get("id") or "")
    }


def _descendant_ids(definition: dict[str, Any] | None, region_id: str) -> list[str]:
    """某个区域的全部后代 id（复制时它们会被重建成 ``新根_旧id``）。"""
    found: list[str] = []

    def walk(node: Any):
        for child in node or []:
            if not isinstance(child, dict):
                continue
            child_id = str(child.get("id") or "")
            if child_id:
                found.append(child_id)
            walk(child.get("children"))

    for region, _ in _iter_regions(definition):
        if str(region.get("id") or "") == region_id:
            walk(region.get("children"))
    return found


def _new_copy_region_id(
    definition: dict[str, Any] | None, source_id: str
) -> str:
    """给复制件挑一个**不与现有 id 及其后代重建 id 撞车**的新 id。

    复制件的后代 id 按展示服务的规则重建为 ``f"{新根 id}_{旧 id}"``
    （见 ``report_presentation_service._copy_subtree_id_map``）——
    只躲开根 id 不够，后代也会撞。
    """
    existing = _existing_ids(definition)
    children = _descendant_ids(definition, source_id)
    base = f"{source_id}_copy" if source_id else "region_copy"
    for index in range(1, 1000):
        candidate = base if index == 1 else f"{base}_{index}"
        if candidate in existing:
            continue
        if any(f"{candidate}_{child}" in existing for child in children):
            continue
        return candidate
    return base


def _last_region_id(definition: dict[str, Any] | None) -> str:
    """顶层区域的最后一个 id（「放在最后」用）。"""
    if not isinstance(definition, dict):
        return ""
    regions = [r for r in (definition.get("regions") or []) if isinstance(r, dict)]
    if not regions:
        return ""
    return str(regions[-1].get("id") or "")


def _copy_operation(
    change: dict[str, Any], definition: dict[str, Any] | None
) -> dict[str, Any] | None:
    """旧格式的「复制一张卡片」→ 能力格式的 ``COPY_REGION``。"""
    after = change.get("after")
    after = after if isinstance(after, dict) else {}
    source_id = str(
        after.get("sourceRegionId")
        or after.get("regionId")
        or change.get("regionId")
        or ""
    ).strip()
    if not source_id:
        return None
    new_id = _new_copy_region_id(definition, source_id)
    params: dict[str, Any] = {"regionId": source_id, "newRegionId": new_id}
    new_name = str(after.get("name") or after.get("newName") or "").strip()
    if new_name:
        params["newName"] = new_name
    position = str(after.get("position") or "").strip().upper()
    operations: list[dict[str, Any]] = [
        {"op": "COPY_REGION", "params": params},
    ]
    # 「放在最后」：复制件默认紧跟源件；要放到末尾就再挪一次。
    if position == "LAST":
        last_id = _last_region_id(definition)
        # 源件本来就是最后一个时，复制件已经是最后一个了，不用再挪。
        if last_id and last_id != source_id:
            operations.append(
                {
                    "op": "MOVE_REGION",
                    "params": {"regionId": new_id, "afterRegionId": last_id},
                }
            )
    return {"op": "SET_PRESENTATION", "params": {"operations": operations}}


def _visible_operation(
    change: dict[str, Any], definition: dict[str, Any] | None
) -> dict[str, Any] | None:
    """旧格式的「显示 / 隐藏一张卡片」→ ``HIDE_REGION`` / ``SHOW_REGION``。"""
    region_id = str(change.get("regionId") or "").strip()
    if not region_id:
        return None
    after = change.get("after")
    if isinstance(after, dict):
        after = after.get("visible", after.get("hidden"))
    if isinstance(after, str):
        after = after.strip().lower() in {"true", "1", "yes", "show", "visible"}
    visible = bool(after)
    op = "SHOW_REGION" if visible else "HIDE_REGION"
    return {
        "op": "SET_PRESENTATION",
        "params": {"operations": [{"op": op, "params": {"regionId": region_id}}]},
    }


def _unsupported_message(change: dict[str, Any]) -> str:
    """说清「这个改法系统不支持、该用什么能力」。"""
    path = str(change.get("path") or "").strip()
    region_id = str(change.get("regionId") or "").strip()
    return (
        f"旧格式的改法 path={path!r}（区域 {region_id or '未给'}）系统没有对应的"
        "执行能力，**这一条不会被应用**。请改用能力格式再调用一次："
        'operations 里放 {"op": "SET_PRESENTATION", "params": {"operations": '
        '[{"op": "<展示操作名>", "params": {...}}]}}，展示操作名只能是白名单里的'
        "那些（COPY_REGION / HIDE_REGION / SHOW_REGION / MOVE_REGION / "
        "DELETE_REGION / SET_PLACEMENT / SET_STYLE / SET_FORMAT …）。"
        "这一轮草稿与正式数据都没有变化。"
    )


def translate_legacy_changes(
    changes: list[dict[str, Any]] | None,
    definition: dict[str, Any] | None = None,
) -> LegacyTranslation:
    """把旧格式的 ``changes[]`` 翻译成能力格式。

    返回三种结果之一：

    * ``KIND_CAPABILITY`` —— 全部翻译成功，交给能力层执行；
    * ``KIND_LEGACY`` —— 全部是前端本来就能应用的形状（改时间窗口），
      保持旧行为不变；
    * ``KIND_REJECT`` —— 有翻译不了的，当场拒绝并说清要什么。
    """
    items = [c for c in (changes or []) if isinstance(c, dict)]
    if not items:
        return LegacyTranslation(kind=KIND_LEGACY)

    operations: list[dict[str, Any]] = []
    legacy_only = 0
    for change in items:
        path = _normalize_path(change.get("path"))
        if path in _COPY_PATHS:
            operation = _copy_operation(change, definition)
            if operation is None:
                return LegacyTranslation(
                    kind=KIND_REJECT, message=_unsupported_message(change)
                )
            operations.append(operation)
        elif path in _VISIBLE_PATHS:
            operation = _visible_operation(change, definition)
            if operation is None:
                return LegacyTranslation(
                    kind=KIND_REJECT, message=_unsupported_message(change)
                )
            operations.append(operation)
        elif path.endswith(_TIME_WINDOW_SUFFIX) or path == "context/timewindow":
            # **时间窗可等价转换**（验收 R08）：报表级转 SET_TIME_WINDOW
            # （REPORT 作用域）；卡片级转 SET_TIME_WINDOW（REGION 作用域）。
            # 保留时间区间与版本绑定，接入统一试做与确认。
            operation = _time_window_operation(change)
            if operation is None:
                return LegacyTranslation(
                    kind=KIND_REJECT, message=_unsupported_message(change)
                )
            operations.append(operation)
        else:
            return LegacyTranslation(
                kind=KIND_REJECT, message=_unsupported_message(change)
            )

    if operations:
        return LegacyTranslation(kind=KIND_CAPABILITY, operations=operations)
    return LegacyTranslation(kind=KIND_LEGACY)


def _time_window_operation(change: dict[str, Any]) -> dict[str, Any] | None:
    """旧 ``changes[]`` 的时间窗改法 → ``SET_TIME_WINDOW``。

    ``path=/context/timewindow``（无 regionId）= 报表默认（REPORT）；
    ``path=/regions/<id>/context/timewindow`` = 卡片级（REGION）。
    ``after`` 是时间窗对象（type/unit/offset/count/start/end…），
    原样作为 SET_TIME_WINDOW 的参数展开 —— 区间与口径不丢。
    """
    region_id = str(change.get("regionId") or "").strip()
    after = change.get("after")
    after = after if isinstance(after, dict) else {}
    if not after:
        return None
    params: dict[str, Any] = {
        "scope": "REGION" if region_id else "REPORT",
        "mode": "REPLACE",
    }
    params.update(after)
    return {
        "op": "SET_TIME_WINDOW",
        "target": {"regionId": region_id} if region_id else {},
        "params": params,
        "summary": "时间窗已按旧格式要求更新",
    }
