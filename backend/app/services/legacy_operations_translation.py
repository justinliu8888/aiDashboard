"""旧格式编辑计划 → 新版 ``operations`` 清单（规则快路的迁移层）。

20261123 后台重构 05 §3：新任务统一生成 ``operations``，每步用
``op + target + params`` 表达。规则快路（``template_edit_engine.parse``）
产出的旧格式 ``intent / target / operation`` 在**生成候选之前**先经过
这里转换，再走同一条副本试做与确认卡路径。

转换是**逐意图的参数搬移**：旧 ``EditOperation`` 字段 → 新能力的
参数契约。搬不过去（缺参数）返回 ``None``，调用方按「规则定不出改法」
处理（追问或交给 ReAct），**不产出半截清单**。

共享主题保存（``SAVE_THEME``）不走这里：它保留独立的流程确认。
"""
from __future__ import annotations

from typing import Any

from app.schemas.edit_plan import EditIntent, EditTarget, EditPlan


def _step(
    op: str,
    region_id: str,
    params: dict[str, Any],
    summary: str = "",
    ref: str = "",
) -> dict[str, Any]:
    target: dict[str, Any] = {"regionId": region_id} if region_id else {}
    if ref:
        target = {"ref": ref}
    return {"op": op, "target": target, "params": params, "summary": summary}


def _presentation_step(
    region_id: str, sub_ops: list[dict[str, Any]], summary: str = ""
) -> dict[str, Any]:
    return {
        "op": "SET_PRESENTATION",
        "target": {"regionId": region_id} if region_id else {},
        "params": {"operations": sub_ops},
        "summary": summary,
    }


#: 展示子操作 → 顶层区域能力：这些子操作由对应的顶层能力执行更准确
#: （试做层 ``_normalize_op`` 也会包回 SET_PRESENTATION，语义一致）。
_PRESENTATION_ALIASES = {"APPLY_PRESENTATION"}


def translate_edit_plan(plan: EditPlan) -> list[dict[str, Any]] | None:
    """把旧格式计划转换成 ``operations`` 清单。

    返回 ``None`` = 这个意图迁不过去（信息缺失或属于保留的独立流程）。
    复合计划（``plan.operations``）逐步转换，任何一步迁不过去整份返回
    ``None`` —— **清单内不允许混入旧步骤**。
    """
    intent = plan.intent
    operation = plan.operation
    region_id = str(plan.target.regionId or "")

    # 复合计划：逐步转换（例如「删 X 再加 Y」「换源 + 改粒度」）。
    # 旧形态的组合步骤**共用顶层 target** —— 子步骤自己的 target 为空时
    # 沿用父计划的目标。
    if plan.operations:
        steps: list[dict[str, Any]] = []
        for sub in plan.operations:
            sub_target = getattr(sub, "target", None)
            region_of_sub = (
                str(getattr(sub_target, "regionId", "") or "")
                if sub_target is not None
                else ""
            ) or region_id
            raw_intent = getattr(sub, "intent", None)
            intent_text = str(getattr(raw_intent, "value", raw_intent) or "").strip() or "UNKNOWN"
            try:
                sub_intent = EditIntent(intent_text)
            except ValueError:
                return None
            sub_plan = EditPlan(
                intent=sub_intent,
                target=EditTarget(regionId=region_of_sub),
                operation=sub.operation,
            )
            converted = translate_edit_plan(sub_plan)
            if converted is None:
                return None
            steps.extend(converted)
        return steps or None

    if intent == EditIntent.RENAME_REPORT:
        new_name = str(operation.newTitle or "").strip()
        if not new_name:
            return None
        return [
            _presentation_step(
                "", [{"op": "SET_METADATA", "params": {"name": new_name}}],
                summary=f"报表名称改为「{new_name}」",
            )
        ]

    if intent == EditIntent.RENAME_SECTION:
        new_title = str(operation.newTitle or "").strip()
        if not (region_id and new_title):
            return None
        return [
            _step(
                "SET_REGION_NAME", region_id, {"newName": new_title},
                summary=f"卡片改名为「{new_title}」",
            )
        ]

    if intent == EditIntent.DELETE_SECTION:
        if not region_id:
            return None
        return [_step("DELETE_SECTION", region_id, {}, summary="删除这张卡片")]

    if intent == EditIntent.ADD_SECTION:
        title = str(operation.sectionTitle or "").strip()
        if not title:
            return None
        params: dict[str, Any] = {"title": title}
        component_type = str(operation.componentType or "").strip().upper()
        if component_type:
            params["componentType"] = component_type
        chart_kind = str(operation.chartKind or "").strip().upper()
        if chart_kind:
            params["chartKind"] = chart_kind
        insert_after = str(operation.insertAfterRegionId or "").strip()
        if insert_after:
            params["afterRegionId"] = insert_after
        metric_ref = str(operation.metricRef or "").strip()
        metric_intent = str(operation.metricIntent or "").strip()
        # **带指标的新增**（20261123 重构迁移补齐）：旧实现一条 ADD_SECTION
        # 同时定组件、指标与数据源。整段委托既有引擎的 ``_apply_add``
        # （组件选型规则、指标列装配、目录外指标解析、数据源绑定一行不改）。
        if metric_ref or metric_intent or str(operation.sourceRef or "").strip():
            composite: dict[str, Any] = {"sectionTitle": title}
            if component_type:
                composite["componentType"] = component_type
            if chart_kind:
                composite["chartKind"] = chart_kind
            if operation.sourceRef:
                composite["sourceRef"] = str(operation.sourceRef)
            if metric_ref:
                composite["metricRef"] = metric_ref
            if metric_intent:
                composite["metricIntent"] = metric_intent
            if operation.metricCandidate:
                composite["metricCandidate"] = dict(operation.metricCandidate)
            if operation.insertAfterRegionId:
                composite["insertAfterRegionId"] = str(operation.insertAfterRegionId)
            return [
                _step(
                    "ADD_SECTION_WITH_METRIC", "", composite,
                    summary=f"新增卡片「{title}」并挂上指标",
                )
            ]
        return [_step("ADD_SECTION", "", params, summary=f"新增卡片「{title}」")]

    if intent == EditIntent.ADD_METRIC:
        additions = [
            item.model_dump(mode="json", exclude_none=True)
            for item in (operation.addMetrics or [])
        ]
        if not additions:
            return None
        return [
            _step(
                "ADD_METRICS", region_id, {"addMetrics": additions},
                summary="追加指标（原有指标保留）",
            )
        ]

    if intent == EditIntent.DELETE_METRIC:
        deletions = [
            item.model_dump(mode="json", exclude_none=True)
            for item in (operation.deleteMetrics or [])
        ]
        if not deletions:
            return None
        return [
            _step(
                "DELETE_METRICS", region_id, {"deleteMetrics": deletions},
                summary="删除指标（卡片保留）",
            )
        ]

    if intent == EditIntent.CHANGE_METRIC:
        metric_ref = str(operation.metricRef or "").strip()
        metric_intent = str(operation.metricIntent or "").strip()
        if not (region_id and (metric_ref or metric_intent)):
            return None
        params = {"metricRef": metric_ref, "metricIntent": metric_intent}
        if operation.metricCandidate:
            params["metricCandidate"] = dict(operation.metricCandidate)
        return [_step("CHANGE_METRIC", region_id, params, summary="替换指标")]

    if intent == EditIntent.CHANGE_DATA_SOURCE:
        source_ref = str(operation.sourceRef or "").strip()
        if not (region_id and source_ref):
            return None
        return [
            _step(
                "SET_DATA_SOURCE", region_id, {"sourceRef": source_ref},
                summary=f"数据源换成 {source_ref}",
            )
        ]

    if intent == EditIntent.CHANGE_VISUALIZATION:
        params: dict[str, Any] = {}
        component_type = str(operation.componentType or "").strip().upper()
        chart_kind = str(operation.chartKind or "").strip().upper()
        if component_type:
            params["componentType"] = component_type
        if chart_kind:
            params["chartKind"] = chart_kind
        if not params:
            return None
        return [
            _step(
                "SET_DISPLAY", region_id, params,
                summary="改统计与显示形态",
            )
        ]

    if intent == EditIntent.CHANGE_COMPILATION_GRAIN:
        grain = dict(operation.grain or {})
        unit = str(grain.get("unit") or "").strip().upper()
        if not (region_id and unit):
            return None
        params: dict[str, Any] = {"scope": "REGION", "mode": "REPLACE", "unit": unit}
        if grain.get("step") is not None:
            params["step"] = grain.get("step")
        if grain.get("alignment"):
            params["alignment"] = grain.get("alignment")
        return [_step("SET_GRAIN", region_id, params, summary=f"统计粒度改为 {unit}")]

    if intent == EditIntent.CHANGE_TIME_RANGE:
        window = dict(operation.timeWindow or {})
        if not window:
            return None
        # 两种历史形状都收：
        # * 信封形 ``{"mode": ..., "value": {...}}``（时间解析器的输出）；
        # * 裸值形 ``{type, timezone, start, end...}``（旧 operation 直存）。
        params: dict[str, Any] = {"scope": "REGION", "mode": "REPLACE"}
        if isinstance(window.get("value"), dict):
            params["mode"] = str(window.get("mode") or "REPLACE").strip().upper() or "REPLACE"
            params.update(window["value"])
        else:
            params.update(window)
        label = str(operation.timeWindowLabel or "")
        return [
            _step(
                "SET_TIME_WINDOW", region_id, params,
                summary=label or "时间窗已更新",
            )
        ]

    if intent == EditIntent.CHANGE_TOP_N:
        top_n = operation.topN
        if not (region_id and isinstance(top_n, int) and top_n > 0):
            return None
        return [
            _step(
                "SET_DATA_BINDING", region_id, {"topN": top_n},
                summary=f"只展示前 {top_n} 项",
            )
        ]

    if intent == EditIntent.CHANGE_SORT:
        direction = str(operation.sortDirection or "").strip().upper() or "DESC"
        field = str(operation.sortField or "").strip()
        if not field:
            # 只说方向（「改成升序」）：沿用旧执行器的规则 —— 保留当前
            # 排序字段，只翻方向；没有当前排序时退默认字段 energyKwh
            # （与 template_edit_engine._apply_change_sort 一致）。
            field = "energyKwh"
        params: dict[str, Any] = {
            "sort": [{"fieldRef": field, "direction": direction}],
        }
        return [
            _step(
                "SET_DATA_BINDING", region_id, params,
                summary=f"排序改为{direction}",
            )
        ]

    if intent in {EditIntent.APPLY_PRESENTATION} | _PRESENTATION_ALIASES:
        sub_ops = [
            {"op": str(item.get("op") or "").strip(), "params": dict(item.get("params") or {})}
            for item in (operation.presentationOperations or [])
            if str(item.get("op") or "").strip()
        ]
        if not sub_ops:
            return None
        return [_presentation_step(region_id, sub_ops, summary="一批外观修改")]

    # SUGGEST_VISUALIZATION 走只读回答；SAVE_THEME 保留独立流程确认；
    # UNKNOWN 迁不过去。
    return None


#: 不迁移、保留旧语义的意图（调用方按各自既有分支处理）。
KEEP_LEGACY_INTENTS = frozenset({
    EditIntent.SAVE_THEME.value,
    EditIntent.SUGGEST_VISUALIZATION.value,
    EditIntent.UNKNOWN.value,
})
