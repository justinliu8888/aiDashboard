"""get_current_region：读当前草稿中某个区块的详情（只读事实）。

先从 get_current_draft 拿到 regionId，再用本工具看该区块的完整内容：
数据源、指标、时间范围、粒度、展示方式。

**还带这个区块当前的数值**（``currentValues``）：条件样式 / 条件显示的
阈值必须写在**原始类型值**上，而原始值与显示串不是一回事（百分比字段
显示 85.0%，原始值是 0.85）。模型看不见当前值就只能猜阈值 —— 猜出来的
阈值要么永远命中、要么永远不命中。这里把事实给出来，阈值才写得对。
"""
from __future__ import annotations

from typing import Any

from app.tools.base import EDIT_STATES, FIX_STATES, ToolCategory
from app.tools.context import current_tool_context


NAME = "get_current_region"
DESCRIPTION = (
    "读取当前草稿中某个 region（区块）的完整内容，包含数据源、指标、"
    "时间范围、粒度、展示方式，以及该区块**当前的数值**"
    "（currentValues：原始值 + 显示值）。"
    "用户要修改某个具体区块时，先用 get_current_draft 找到 regionId，"
    "再用本工具看细节。"
    "写条件样式的阈值时用**原始值**（currentValues 里的 raw），"
    "不是显示串 —— 百分比字段显示 85.0% 时原始值是 0.85。"
)
PARAMETERS = {
    "type": "object",
    "properties": {
        "regionId": {
            "type": "string",
            "description": "目标区块 ID，先从 get_current_draft 拿到",
        },
    },
    "required": ["regionId"],
}
CATEGORY = ToolCategory.FACT
IS_READ_ONLY = True
APPLICABLE_STATES = EDIT_STATES + FIX_STATES


def _current_values(region_id: str, region: dict[str, Any]) -> list[dict[str, Any]]:
    """这个区块当前的**原始值与显示值**（按已登记字段）。

    取不到就返回空列表 —— **不编值**。条件求值用的是原始值，
    模型必须看见它才知道阈值该写多少。
    """
    from app.services.preview_service import (
        PreviewContextError,
        build_report_preview_payload,
    )
    from app.services.simulated_data_service import SimulatedDataError

    ctx = current_tool_context()
    if ctx is None or ctx.definition is None:
        return []
    try:
        from app.services.edit_item_service import load_preview_context

        context = load_preview_context(ctx.definition)
        if not context:
            return []
        payload = build_report_preview_payload(
            ctx.definition.model_dump(mode="json"), context
        )
    except Exception:  # noqa: BLE001
        # 载荷算不出来就**不给值** —— 宁可少说，不许说假话。
        return []
    for entry in payload.get("regions") or []:
        if not isinstance(entry, dict) or str(entry.get("regionId") or "") != region_id:
            continue
        return _values_of(entry.get("payload") or {})
    return []


def _values_of(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """从区域载荷里抽出「字段 → 原始值 / 显示值」。"""
    out: list[dict[str, Any]] = []

    def add(field_ref: str, raw: Any, display: Any = None, unit: str = "") -> None:
        if not field_ref:
            return
        out.append(
            {
                "fieldRef": field_ref,
                "raw": raw,
                "displayValue": display if display is not None else raw,
                "unit": unit,
            }
        )

    for item in payload.get("metrics") or []:
        if not isinstance(item, dict):
            continue
        field_ref = str(item.get("fieldRef") or item.get("metricKey") or "")
        add(
            field_ref,
            item.get("value"),
            item.get("displayValue"),
            str(item.get("unit") or ""),
        )
    for binding in payload.get("bindings") or []:
        if isinstance(binding, dict):
            add(
                str(binding.get("fieldRef") or ""),
                binding.get("value"),
                binding.get("value"),
                "",
            )
    rows = payload.get("rows") or payload.get("visibleRows") or []
    if rows and isinstance(rows[0], dict):
        for key, value in list(rows[0].items())[:6]:
            add(str(key), value, value, "")
    for series in payload.get("series") or []:
        if not isinstance(series, dict):
            continue
        y_field = str(series.get("yField") or "")
        values = series.get("yValues") or []
        if y_field and values:
            add(y_field, values[0], values[0], str(series.get("unit") or ""))
    return out


def run(regionId: str) -> dict[str, Any]:
    ctx = current_tool_context()
    if ctx is None or ctx.definition is None:
        return {"found": False, "reason": "当前没有草稿，无法读取区块详情。"}

    for region in ctx.definition.regions or []:
        if region.get("id") == regionId:
            return {
                "found": True,
                "region": region,
                "currentValues": _current_values(regionId, region),
            }
    return {
        "found": False,
        "reason": f"草稿中不存在 regionId={regionId}，请先调用 get_current_draft 确认。",
        "availableRegionIds": [
            r.get("id", "") for r in (ctx.definition.regions or [])
        ],
    }
