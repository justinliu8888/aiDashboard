"""指标成员与数据源能力 —— 旧格式的指标增删换与换数据源的新版等价能力
（20261123 后台重构 05 §3 旧功能迁移）。

**复用旧实现**：这四个能力的执行器委托既有编辑引擎里**已验证**的
逐意图应用（``template_edit_engine._apply_add_metric`` 等）——
模拟身份防撞号、目录外指标解析、卡片保留、字段同步这些行为一行不改。
试做层（``run_trial``）在草稿**副本**上调用它们，任一步失败整批不生效；
接受时重放的是**同一份已校验清单**，路径与试做完全一致。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.services.edit_capabilities.base import (
    CapabilityError,
    CapabilityOutcome,
    EditCapability,
    OperationContext,
    FAMILY_STAT,
    business_facts,
    register,
)


_OP_ADD = "ADD_METRICS"
_OP_DELETE = "DELETE_METRICS"
_OP_CHANGE = "CHANGE_METRIC"
_OP_SOURCE = "SET_DATA_SOURCE"
_OP_ADD_SECTION_METRIC = "ADD_SECTION_WITH_METRIC"


def _fail(message: str, *, region_id: str, op: str, reason: str) -> CapabilityError:
    return CapabilityError(
        message,
        op=op,
        target=region_id,
        constraint="这一步必须能在当前草稿上执行",
        reason=reason,
    )


def _run_legacy_applier(
    ctx: OperationContext,
    *,
    op: str,
    intent: str,
    operation_payload: dict[str, Any],
) -> CapabilityOutcome:
    """在试做副本上调既有引擎的逐意图应用，返回统一结果。

    ``返回 changeSet=None`` = 旧实现的**业务拒绝**（目标缺失、指标认不出、
    形态不支持……）—— 原样作为本步失败反馈给模型，整批不生效。
    """
    from app.schemas.edit_plan import EditOperation, EditPlan, EditTarget
    from app.services.template_edit_engine import (
        TemplateEditEngine,
        _definition_revision,
    )

    region_id = ctx.resolve_target(ctx.current_target)
    if not region_id:
        raise _fail(
            "这一步没有给出目标卡片；先用 get_current_draft 查 regionId。",
            region_id="",
            op=op,
            reason="missing_target",
        )
    plan = EditPlan(
        intent=intent,
        target=EditTarget(regionId=region_id),
        operation=EditOperation(**operation_payload),
    )
    engine = TemplateEditEngine()
    if intent in {"ADD_METRIC", "DELETE_METRIC", "CHANGE_METRIC"}:
        _, metrics = engine._visible_items(ctx.scope)
        catalogs: dict[str, dict] = {}
    else:
        catalogs, metrics = engine._visible_items(ctx.scope)

    if intent == "ADD_METRIC":
        change_set, message = engine._apply_add_metric(
            ctx.definition, plan, ctx.base_revision, metrics,
        )
    elif intent == "DELETE_METRIC":
        change_set, message = engine._apply_delete_metric(
            ctx.definition, plan, ctx.base_revision, metrics,
        )
    elif intent == "CHANGE_METRIC":
        change_set, message = engine._apply_change_metric(
            ctx.definition, plan, ctx.base_revision, metrics,
        )
    elif intent == "CHANGE_DATA_SOURCE":
        change_set, message = TemplateEditEngine._apply_change_source(
            ctx.definition, plan, ctx.base_revision, catalogs,
        )
    else:  # pragma: no cover — 调用方只传四种意图
        raise _fail(f"{intent} 没有对应的执行实现。", region_id=region_id, op=op, reason="no_impl")
    if change_set is None:
        raise _fail(
            message or "这一步没有执行成功。",
            region_id=region_id,
            op=op,
            reason="legacy_apply_rejected",
        )
    detail: dict[str, Any] = {"regionId": region_id, "entries": [
        {
            "regionId": entry.regionId,
            "path": entry.path,
            "summary": entry.summary,
        }
        for entry in getattr(change_set, "changed", []) or []
    ]}
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


class AddMetricsParams(BaseModel):
    """往一张已有卡片追加指标（**保留原有指标**）。"""

    addMetrics: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "要追加的指标清单，每项：{label(必填), unit(可空=口径待确认), "
            "displayMode(simulated 默认 / placeholder_only 只占位), "
            "metricRef(目录内指标给), metricCandidate(目录外由服务端解析)}。"
        ),
    )


class DeleteMetricsParams(BaseModel):
    """从一张已有卡片删掉指标（卡片本身保留）。"""

    deleteMetrics: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "要删除的指标实例清单，每项至少给 {label, metricKey}；"
            "目录外模拟指标同时给 simulatedId。卡片本身保留。"
        ),
    )


class ChangeMetricParams(BaseModel):
    """把卡片的一列指标换成另一个指标。"""

    metricRef: str = Field(default="", description="目录内指标的引用")
    metricIntent: str = Field(
        default="", description="目录外指标的用户原话（服务端解析候选）"
    )
    metricCandidate: dict[str, Any] = Field(
        default_factory=dict, description="目录外指标的服务端解析结果"
    )


class SetDataSourceParams(BaseModel):
    """换一张卡片的数据源。与改粒度一起提出时写成两步。"""

    sourceRef: str = Field(..., description="目标数据源引用")


def _exec_add_metrics(ctx: OperationContext, params: BaseModel) -> CapabilityOutcome:
    return _run_legacy_applier(
        ctx, op=_OP_ADD, intent="ADD_METRIC",
        operation_payload={"addMetrics": list(getattr(params, "addMetrics", []) or [])},
    )


def _exec_delete_metrics(ctx: OperationContext, params: BaseModel) -> CapabilityOutcome:
    return _run_legacy_applier(
        ctx, op=_OP_DELETE, intent="DELETE_METRIC",
        operation_payload={"deleteMetrics": list(getattr(params, "deleteMetrics", []) or [])},
    )


def _exec_change_metric(ctx: OperationContext, params: BaseModel) -> CapabilityOutcome:
    return _run_legacy_applier(
        ctx, op=_OP_CHANGE, intent="CHANGE_METRIC",
        operation_payload={
            "metricRef": str(getattr(params, "metricRef", "") or ""),
            "metricIntent": str(getattr(params, "metricIntent", "") or ""),
            "metricCandidate": dict(getattr(params, "metricCandidate", {}) or {}) or None,
        },
    )


def _exec_set_data_source(ctx: OperationContext, params: BaseModel) -> CapabilityOutcome:
    return _run_legacy_applier(
        ctx, op=_OP_SOURCE, intent="CHANGE_DATA_SOURCE",
        operation_payload={"sourceRef": str(getattr(params, "sourceRef", "") or "")},
    )


class AddSectionWithMetricParams(BaseModel):
    """新增一张**带指标**的卡片（指标 + 数据源 + 展示一次落位）。

    规则快路迁移（20261123 重构 05 §3）：旧格式一条 ADD_SECTION 同时定
    组件、指标与数据源；新格式里这条复合动作整段委托既有引擎的
    ``_apply_add`` —— 组件类型规则、指标列装配、目录外指标解析与
    数据源绑定一行不改。
    """

    sectionTitle: str = Field(..., description="新卡片标题（必填）")
    componentType: str = Field(default="", description="组件类型（缺省按规则选型）")
    chartKind: str = Field(default="", description="图表类型（CHART 时给）")
    sourceRef: str = Field(default="", description="数据源引用")
    metricRef: str = Field(default="", description="目录内指标引用")
    metricIntent: str = Field(default="", description="目录外指标的用户原话")
    metricCandidate: dict[str, Any] = Field(
        default_factory=dict, description="目录外指标的服务端解析结果"
    )
    insertAfterRegionId: str = Field(default="", description="插到这张卡片之后")


def _exec_add_section_with_metric(
    ctx: OperationContext, params: BaseModel
) -> CapabilityOutcome:
    from app.schemas.edit_plan import EditOperation, EditPlan, EditTarget
    from app.services.template_edit_engine import TemplateEditEngine

    title = str(getattr(params, "sectionTitle", "") or "").strip()
    if not title:
        raise _fail(
            "新卡片还缺标题（sectionTitle）。", region_id="", op=_OP_ADD_SECTION_METRIC,
            reason="missing_title",
        )
    engine = TemplateEditEngine()
    catalogs, metrics = engine._visible_items(ctx.scope)
    plan = EditPlan(
        intent="ADD_SECTION",
        target=EditTarget(),
        operation=EditOperation(
            sectionTitle=title,
            componentType=str(getattr(params, "componentType", "") or "") or None,
            chartKind=str(getattr(params, "chartKind", "") or "") or None,
            sourceRef=str(getattr(params, "sourceRef", "") or "") or None,
            metricRef=str(getattr(params, "metricRef", "") or "") or None,
            metricIntent=str(getattr(params, "metricIntent", "") or "") or None,
            metricCandidate=dict(getattr(params, "metricCandidate", {}) or {}) or None,
            insertAfterRegionId=str(getattr(params, "insertAfterRegionId", "") or "") or None,
        ),
    )
    change_set, message = engine._apply_add(
        ctx.definition, plan, ctx.base_revision, catalogs, metrics,
    )
    if change_set is None:
        raise _fail(
            message or "新增卡片没有执行成功。",
            region_id="",
            op=_OP_ADD_SECTION_METRIC,
            reason="legacy_apply_rejected",
        )
    region_id = ""
    for entry in getattr(change_set, "changed", []) or []:
        region_id = str(getattr(entry, "regionId", "") or "") or region_id
    detail: dict[str, Any] = {"regionId": region_id, "title": title}
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=title,
        detail={**detail, **business_facts(message=message, detail=detail)},
    )


register(
    EditCapability(
        id=_OP_ADD,
        family=FAMILY_STAT,
        title="追加指标",
        description=(
            "往一张已有卡片追加一个或多个指标，**原有指标保留**。目录外指标"
            "不拒绝：服务端按通用模拟能力出数并标注「口径待确认」；用户明确"
            "说「先占位 / 只显示名称」才用 placeholder_only。一次追加多个是"
            "一次原子修改。"
        ),
        params_schema=AddMetricsParams,
        needs_target=True,
        executor=_exec_add_metrics,
    )
)

register(
    EditCapability(
        id=_OP_DELETE,
        family=FAMILY_STAT,
        title="删除指标",
        description=(
            "从一张已有卡片删掉一个或多个指标实例（previewSpec.metrics 里的"
            "稳定身份定位，不按下标），**卡片本身保留**。一次删多个是"
            "一次原子修改。"
        ),
        params_schema=DeleteMetricsParams,
        needs_target=True,
        executor=_exec_delete_metrics,
    )
)

register(
    EditCapability(
        id=_OP_CHANGE,
        family=FAMILY_STAT,
        title="替换指标",
        description=(
            "把卡片的一列指标换成另一个指标：metricRef 给目录内指标；"
            "目录外指标给 metricIntent（用户原话），服务端解析候选。"
        ),
        params_schema=ChangeMetricParams,
        needs_target=True,
        executor=_exec_change_metric,
    )
)

register(
    EditCapability(
        id=_OP_SOURCE,
        family=FAMILY_STAT,
        title="换数据源",
        description=(
            "换一张卡片的数据源（sourceRef）。换源并改粒度一起提出时，"
            "在 operations 里写两步（SET_DATA_SOURCE + SET_GRAIN），"
            "整批试做通过才生效。"
        ),
        params_schema=SetDataSourceParams,
        needs_target=True,
        executor=_exec_set_data_source,
    )
)

register(
    EditCapability(
        id=_OP_ADD_SECTION_METRIC,
        family=FAMILY_STAT,
        title="新增卡片并挂指标",
        description=(
            "新增一张卡片，同时把指标与数据源一次挂上（目录外指标走服务端"
            "解析，不拒绝；组件类型缺省按规则选型）。规则快路迁移专用，"
            "模型也可以用：一句「新增一张 XX 卡」就能落位。"
        ),
        params_schema=AddSectionWithMetricParams,
        needs_target=False,
        executor=_exec_add_section_with_metric,
    )
)
