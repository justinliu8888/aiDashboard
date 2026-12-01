"""第六批：导出快照 —— 页面预览与导出文件**共用同一份**只读快照。

**为什么要有这一层**：页面预览、打印预览、PDF / XLSX / HTML / DOCX 输出
必须来自**同一份已接受的定义 + 同一份执行/示意数据快照**。否则会出现
「页面上是 158.4 kWh、导出文件里是 160.2 kWh」这种说不清的事。

**快照里记什么**（协议 §7「输出与冻结」）：

* ``snapshotId`` —— 定义 + 运行参数的**内容指纹**（同一份内容 → 同一份快照）；
* ``definition`` —— 已接受的报表定义（深拷贝，不带聊天 / Trace / 密钥）；
* ``regions[]`` —— 按阅读顺序摊平的区域 + **同一份载荷** + 打印排版 + Excel 定位；
* ``page`` / ``outputs`` —— 归一后的打印版式与输出档位；
* ``parameters`` —— **冻结的运行参数**（第五批口径：本次查看所用的值）；
* ``context`` —— 冻结的实际窗口 / 范围 / 粒度；
* ``source`` —— 草稿 id / 会话 id / 版本号 / 来源模式。

**边界**：这一层**不渲染、不建任务、不写文件**。渲染在
``export_renderers``，任务在 ``export_service``。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from app.services.page_layout_service import (
    PageLayoutError,
    effective_page_spec,
    normalize_output_profile,
    normalize_page_spec,
    normalize_print_placement,
    normalize_sheet_placement,
)
from app.services.report_presentation_service import is_container, is_repeater, iter_regions

#: 区域角色 —— 标题区（不出数、不进正文流）。
TITLE_ROLES: tuple[str, ...] = ("REPORT_TITLE",)


class ExportSnapshotError(Exception):
    """快照建不起来（定义非法 / 载荷缺失）。"""

    def __init__(self, message: str, *, reason: str = "invalid_snapshot") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


def _fingerprint(payload: Any) -> str:
    try:
        blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        blob = repr(payload)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _print_placement_of(region: dict[str, Any]) -> dict[str, Any]:
    """区域上的打印排版（协议 ``RegionLayout.print``）。

    区域自己没写就取默认：**正文槽位、不重复、允许拆分**。
    """
    layout = region.get("layout")
    raw = layout.get("print") if isinstance(layout, dict) else None
    try:
        return normalize_print_placement(raw)
    except PageLayoutError:
        # 定义里的打印排版非法时**不静默改写**：这一条留给导出校验去报错，
        # 这里先退回默认，让「哪里不合法」由错误提示说清楚。
        return normalize_print_placement(None)


def _sheet_placement_of(region: dict[str, Any]) -> dict[str, Any] | None:
    """区域上的 Excel 定位。

    **非法值不吞掉**：原样带到渲染层，由渲染层按协议报错（非法表名、
    越界锚点不能悄悄变成"没定位"）。
    """
    layout = region.get("layout")
    raw = layout.get("sheet") if isinstance(layout, dict) else None
    if not isinstance(raw, dict):
        return None
    return dict(raw)


def _is_hidden(region: dict[str, Any], payload: dict[str, Any]) -> bool:
    """这个区域是不是「隐藏的」。

    两套语义都要认：

    * ``region.hidden`` —— 第四批的显隐开关；
    * ``payload.visibility.visible == False`` —— 条件显示求值后的结论。

    两者任一成立就算隐藏（**默认输出不含隐藏区域**）。
    """
    if region.get("hidden") is True:
        return True
    visibility = payload.get("visibility")
    if isinstance(visibility, dict) and visibility.get("visible") is False:
        return True
    return False


def normalize_outputs(definition: dict[str, Any]) -> dict[str, Any]:
    """定义里的输出档位归一（协议 ``outputs``）。

    非法档位**不静默丢掉**：这里保留原值并标记 ``valid=False``，
    由导出校验去报错（报清楚是哪一条、哪个字段）。
    """
    raw = definition.get("outputs")
    outputs: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return outputs
    for key, value in raw.items():
        fmt = str(key or "").strip().upper()
        try:
            profile = normalize_output_profile(value, fmt=fmt)
            outputs[fmt] = profile
        except PageLayoutError as exc:
            outputs[fmt] = {
                "format": fmt,
                "unsupportedComponent": "ERROR",
                "includeHiddenRegions": False,
                "fileNameTemplate": "",
                "valid": False,
                "error": {"message": exc.message, "reason": exc.reason, "field": exc.field},
            }
    return outputs


def build_export_snapshot(
    *,
    definition: dict[str, Any],
    preview_payload: dict[str, Any],
    preview_context: dict[str, Any] | None = None,
    draft_id: str = "",
    session_id: str = "",
    revision: Any = None,
    report_name: str = "",
    source_mode: str = "simulated",
    runtime_parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """建一份**只读**导出快照。

    ``preview_payload`` 必须是**当前页面正在显示的那一份**载荷 ——
    导出不重新随机造数、不换指标、不增加统计。
    """
    if not isinstance(definition, dict) or not definition.get("regions"):
        raise ExportSnapshotError(
            "这份报表还没有生成定义，无法导出。", reason="definition_missing"
        )
    if not isinstance(preview_payload, dict):
        raise ExportSnapshotError(
            "这份报表还没有可用的示意载荷，无法导出。", reason="payload_missing"
        )

    payloads = {
        str(item.get("regionId") or ""): item
        for item in (preview_payload.get("regions") or [])
        if isinstance(item, dict) and item.get("regionId")
    }

    page = normalize_page_spec(definition.get("page"))
    outputs = normalize_outputs(definition)

    regions: list[dict[str, Any]] = []
    for region, ancestors in iter_regions(definition):
        if is_container(region):
            # 容器不出数，但它**可以是分页的载体**（区域前分页）。
            regions.append(
                {
                    "regionId": str(region.get("id") or ""),
                    "name": str(region.get("name") or ""),
                    "role": str(region.get("role") or "").upper(),
                    "componentType": "CONTAINER",
                    "component": {},
                    "payload": {},
                    "print": _print_placement_of(region),
                    "sheet": _sheet_placement_of(region),
                    "hidden": bool(region.get("hidden") is True),
                    "level": len(ancestors),
                    "inRepeater": bool(ancestors and is_repeater(ancestors[-1])),
                    "children": [
                        str(child.get("id") or "")
                        for child in (region.get("children") or [])
                        if isinstance(child, dict)
                    ],
                }
            )
            continue

        region_id = str(region.get("id") or "")
        if ancestors and is_repeater(ancestors[-1]):
            # 重复区的子模板不是独立卡片：它由重复区自己渲染。
            continue

        role = str(region.get("role") or "").upper()
        if role in TITLE_ROLES:
            continue

        component = region.get("component") if isinstance(region.get("component"), dict) else {}
        envelope = payloads.get(region_id)
        payload = envelope.get("payload") if isinstance(envelope, dict) else {}
        if not isinstance(payload, dict):
            payload = {}

        regions.append(
            {
                "regionId": region_id,
                "name": str(region.get("name") or ""),
                "role": role,
                "componentType": str(component.get("type") or "").upper(),
                "component": component,
                "payload": payload,
                "print": _print_placement_of(region),
                "sheet": _sheet_placement_of(region),
                "hidden": _is_hidden(region, payload),
                "level": len(ancestors),
                "inRepeater": False,
            }
        )

    context = preview_context if isinstance(preview_context, dict) else {}
    frozen_parameters = dict(runtime_parameters or {})
    if not frozen_parameters:
        raw_values = context.get("parameterValues")
        if isinstance(raw_values, dict):
            frozen_parameters = dict(raw_values)

    snapshot_body = {
        "definitionRegions": [
            {
                "id": item["regionId"],
                "name": item["name"],
                "role": item["role"],
                "componentType": item["componentType"],
            }
            for item in regions
        ],
        "page": page,
        "outputs": outputs,
        "parameters": frozen_parameters,
    }

    return {
        "snapshotId": _fingerprint(snapshot_body)[:32],
        "createdAt": datetime.now().isoformat(timespec="seconds"),
        "source": {
            "draftId": str(draft_id or ""),
            "sessionId": str(session_id or ""),
            "revision": revision,
            "reportName": str(report_name or ""),
            "sourceMode": str(source_mode or "simulated"),
        },
        "definition": json.loads(json.dumps(definition, ensure_ascii=False, default=str)),
        "page": page,
        "outputs": outputs,
        "regions": regions,
        "parameters": frozen_parameters,
        "context": {
            key: context.get(key)
            for key in (
                "window",
                "start",
                "end",
                "timezone",
                "scope",
                "grain",
                "sourceMode",
                "dataSourceMode",
                "parameterValues",
            )
            if key in context
        },
        "sourceMode": str(source_mode or "simulated"),
    }


def snapshot_page_spec(snapshot: dict[str, Any], output_profile: dict[str, Any] | None) -> dict[str, Any]:
    """这次输出**实际用**的打印版式（报表默认 + 输出覆盖）。"""
    return effective_page_spec((snapshot or {}).get("page"), output_profile)


def visible_regions(
    snapshot: dict[str, Any], *, include_hidden: bool = False
) -> list[dict[str, Any]]:
    """这次输出**要渲染**的区域。

    隐藏区域默认**不含**；输出档位显式要求包含时才带上。
    """
    regions = (snapshot or {}).get("regions") or []
    out: list[dict[str, Any]] = []
    for region in regions:
        if not isinstance(region, dict):
            continue
        if region.get("hidden") and not include_hidden:
            continue
        out.append(region)
    return out
