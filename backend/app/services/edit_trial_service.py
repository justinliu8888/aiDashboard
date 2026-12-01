"""隔离试做：把一份**动态操作清单**在草稿副本上整批执行并核验。

为什么要有这一层：

* 旧路径上「结构合法就提交」，完整执行检查发生在**接受之后** ——
  用户先看到一份看似可接受、实际不能执行的计划（需求稿 §1）。
* 需求稿要求：提交前先**完整预执行**，失败把**具体错误**退回**同一个**
  ReAct 循环，修正后再试；预执行失败**不写最终提交槽**。

这一层保证的事：

1. **副本隔离**：从权威草稿深拷贝出副本，只在副本上改。正式草稿、定义版本、
   撤销历史、共享主题都不碰（能力执行器只改副本里的 dict）。
2. **每步独立目标**：每一步有自己的 ``target``（既有 regionId 或本次新增的
   稳定 ref），不共用一个旧目标。
3. **整批原子**：任一步失败 → 整批不生效，原草稿原样。
4. **核验清单**：图表类型与数据编码、分类与数值对应、数据/输出引用、
   步骤目标、最终定义与展示载荷 —— 逐项查，不靠「执行器没报错」当通过。
"""
from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from app.schemas.change_set import ChangeSet, ChangeSetEntry, ChangeSetUnchanged
from app.schemas.report_definition import ReportDefinitionDraft

from app.services.edit_capabilities import (
    CapabilityError,
    OperationContext,
    get_capability,
    validate_params,
)
from app.services.edit_capabilities.base import (
    BUSINESS_DETAIL_FIELD,
    BUSINESS_ISSUES_FIELD,
    BUSINESS_MESSAGE_FIELD,
    BUSINESS_OK_FIELD,
    BUSINESS_REASON_FIELD,
)
from app.services.edit_capabilities.chart_data import (
    PREVIEW_SPEC_KEY,
    SIMULATED_KEY,
)
from app.services.edit_capabilities.blocks import project_structure
from app.services.edit_capabilities.intent_requirements import (
    check_intent_requirements,
)
from app.services.validation_service import SUPPORTED_CHART_KINDS

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# 结果
# --------------------------------------------------------------------------

def _business_facts(raw: Any) -> dict[str, Any]:
    """把执行实现报上来的**业务事实**整理成固定形状。

    ``businessOk`` 是**三态**：

    * ``True``  —— 业务上确实做成了；
    * ``False`` —— 业务上确实没做成（带着真实的 reason / issues）；
    * ``None``  —— **未取得**（框架没给业务结论，比如参数校验就没过）。

    **绝不拿「执行器没抛异常」当业务成功**。
    """
    data = raw if isinstance(raw, dict) else {}
    ok = data.get(BUSINESS_OK_FIELD)
    if ok is not None and not isinstance(ok, bool):
        ok = None
    issues = data.get(BUSINESS_ISSUES_FIELD)
    detail = data.get(BUSINESS_DETAIL_FIELD)
    return {
        BUSINESS_OK_FIELD: ok,
        BUSINESS_MESSAGE_FIELD: str(data.get(BUSINESS_MESSAGE_FIELD) or ""),
        BUSINESS_REASON_FIELD: str(data.get(BUSINESS_REASON_FIELD) or ""),
        BUSINESS_ISSUES_FIELD: [
            item
            for item in (issues if isinstance(issues, list) else [])
            if isinstance(item, dict)
        ],
        BUSINESS_DETAIL_FIELD: detail if isinstance(detail, dict) else {},
    }


def _attach_business(error: dict[str, Any], raw: Any) -> None:
    """把**业务事实**补进错误形状（增量字段，既有字段语义不动）。"""
    facts = _business_facts(raw)
    for field in (
        BUSINESS_OK_FIELD,
        BUSINESS_MESSAGE_FIELD,
        BUSINESS_REASON_FIELD,
        BUSINESS_ISSUES_FIELD,
        BUSINESS_DETAIL_FIELD,
    ):
        value = facts[field]
        if value in (None, "", [], {}):
            continue
        error[field] = value


def _new_batch_id() -> str:
    """一次试做的**批次 id**（同一个事实只有一个落点：由追踪服务生成）。"""
    try:
        from app.services import edit_trace_service

        return str(edit_trace_service.new_batch_id() or "")
    except Exception:  # noqa: BLE001 — 取不到批次号不该掀翻试做
        return ""


def _checks_of_step(ok: bool | None) -> dict[str, str]:
    """一步的三类检查状态。

    * 业务：这一步**确实**做成了 / 确实没做成 / **没执行**（未取得）；
    * 持久化：试做只跑在副本上，**没有**事务 → ``not_run``；
    * 效果核对：本轮**没有**效果核对行为 → ``not_run``（不推断）。
    """
    try:
        from app.services import edit_trace_service

        business = (
            edit_trace_service.CHECK_NOT_RUN
            if ok is None
            else (edit_trace_service.CHECK_PASS if ok else edit_trace_service.CHECK_FAIL)
        )
        return {
            "business": business,
            "persistence": edit_trace_service.PERSIST_NOT_RUN,
            "effect": edit_trace_service.EFFECT_NOT_RUN,
        }
    except Exception:  # noqa: BLE001
        return {"business": "unknown", "persistence": "not_run", "effect": "not_run"}


def _failed_params(operations: list[Any], index: int) -> dict[str, Any]:
    """失败那一步**实际收到的参数**（原样，截断到有界长度）。

    记下来才能回答「模型到底写了什么」—— 只记错误原因是不够的。
    """
    try:
        if not isinstance(index, int) or index < 0 or index >= len(operations):
            return {}
        raw = operations[index]
        spec = OperationSpec.from_raw(raw)
        params = spec.params if isinstance(spec.params, dict) else {}
        text = json.dumps(params, ensure_ascii=False, default=str)
        if len(text) > 4000:
            text = text[:4000] + "…（已截断）"
        return {"op": spec.op, "params": params, "paramsText": text}
    except Exception:  # noqa: BLE001 — 记参数失败不该影响主流程
        return {}


def _trace_step(
    index: int | None,
    op: str,
    target: dict,
    ok: bool | None,
    region_id: str = "",
    title: str = "",
    error: dict | None = None,
    business: Any = None,
    draft_changed: bool | None = False,
    phase: str = "trial",
    batch_id: str = "",
    changes: list[dict[str, Any]] | None = None,
    structure: dict[str, Any] | None = None,
    wrapper_path: list[str] | None = None,
    sub_step_index: int | None = None,
    not_executed: bool = False,
    truncation: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """把一步的执行结果写进追踪（**失败不影响主流程**）。

    记的是**实际发生的事**：这一步是什么能力、落在哪个目标、
    **业务上到底成没成**（``businessOk`` 三态）、失败时的真实业务原因与
    结构化问题、**正式草稿有没有变**，以及这一步的**精确前后变化**与
    **有界结构投影**。

    ``ok=None`` 表示这一步**没有执行**（前面的步骤失败导致整批放弃）：
    它既不是成功，也不是「没有变化」—— ``result`` 里带
    ``notExecuted=True`` 说清这一点。

    试做阶段一律 ``phase="trial"``、``draftChanged=False`` ——
    试做只在副本上跑，正式草稿**确实**没变（这是事实，不是推测）。
    """
    try:
        from app.services import edit_trace_service

        facts = _business_facts(business)
        result: dict = {"ok": ok, "index": index}
        if region_id:
            result["regionId"] = region_id
        if title:
            result["title"] = title
        if error:
            result["reason"] = str(error.get("reason") or "")
            result["constraint"] = str(error.get("constraint") or "")
            # 失败**原文**也留着：用户要看到「哪一步、哪条约束、为什么」，
            # 只有 reason / constraint 的机器码对用户没有意义。
            result["message"] = str(error.get("message") or "")
        if not_executed:
            # **未执行**要说得出口：不是成功，也不是「没有变化」。
            result["notExecuted"] = True
        # 业务事实也进 result：这一步**实际**发生了什么。
        result.update(facts)
        record_extra: dict[str, Any] = {
            "phase": phase,
            "draftChanged": draft_changed,
            **facts,
        }
        if extra:
            record_extra.update(extra)
        edit_trace_service.record(
            edit_trace_service.STAGE_TRIAL,
            name=op or "unknown_op",
            params={"target": target},
            result=result,
            status="ok" if ok is True else ("error" if ok is False else "skipped"),
            errorCategory="" if ok is not False else "trial_failed",
            batchId=batch_id,
            stepIndex=index,
            changes=list(changes or []),
            structure=dict(structure or {}),
            wrapperPath=list(wrapper_path or []),
            subStepIndex=sub_step_index,
            truncation=dict(truncation or {}),
            checks=_checks_of_step(ok),
            applied=False,
            # 裁剪过就**标出来**（不把「截断了」写成「完整内容」）。
            truncated=bool((truncation or {}).get("changes")),
            extra=record_extra,
        )
    except Exception:  # noqa: BLE001
        pass


@dataclass
class TrialResult:
    """一次试做的结果。

    ``ok`` 为真时：``definition`` 是**改好的副本**（可作为正式生效的目标），
    ``facts`` 是**依据实际差异**生成的确认事实（文字确认从这里来，
    不抄模型「打算做什么」）。

    新增字段（**增量**：既有字段语义不变）：

    * ``batch_id``：这次试做的**批次 id**（同一次调用里的多次试做靠它分开）；
    * ``structure``：整批的**有界结构投影**（受影响的区域 + 所在容器）。
    """

    ok: bool
    definition: ReportDefinitionDraft | None = None
    change_set: ChangeSet | None = None
    errors: list[dict[str, Any]] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)
    resolved_operations: list[dict[str, Any]] = field(default_factory=list)
    #: 试做批次 id。
    batch_id: str = ""
    #: 整批的有界结构投影（``{"affected": [...], "containers": [...]}``）。
    structure: dict[str, Any] = field(default_factory=dict)

    @property
    def error_message(self) -> str:
        """给模型看的一句话错误（指出失败步骤、目标、约束、原因）。"""
        if not self.errors:
            return ""
        first = self.errors[0]
        parts = [str(first.get("message") or "修改未通过检查。")]
        for extra in self.errors[1:3]:
            parts.append(str(extra.get("message") or ""))
        return " ".join(part for part in parts if part)


@dataclass
class OperationSpec:
    """操作清单里的一项（模型给的结构化参数）。"""

    op: str
    target: Any = None
    params: dict[str, Any] = field(default_factory=dict)
    summary: str = ""

    @classmethod
    def from_raw(cls, raw: Any) -> "OperationSpec":
        if not isinstance(raw, dict):
            raise CapabilityError(
                "操作清单里每一项都必须是对象。",
                constraint="操作项必须是对象",
                reason="invalid_operation",
            )
        target = raw.get("target") or {}
        if isinstance(target, str):
            target = {"regionId": target}
        return cls(
            op=str(raw.get("op") or "").strip().upper(),
            target=target,
            params=raw.get("params") or {},
            summary=str(raw.get("summary") or ""),
        )


def _wrap_presentation_op(spec: OperationSpec) -> OperationSpec | None:
    """顶层写了**展示操作名** → 包进 ``SET_PRESENTATION``。

    契约说展示操作只能放在 ``SET_PRESENTATION`` 的 ``params.operations`` 里，
    但模型经常直接写 ``op="COPY_REGION"``（或 ``op="SET_STYLE"``）——
    **意图是清楚的**（哪个展示操作、改哪张卡、参数是什么都在），
    差的只是那层包装。服务端替他包好，比回一句「不是已登记的能力」
    让模型重猜要省得多。

    现场实证（第四批专项 X05 / X07，真实浏览器 + 真实模型）：
    模型在「COPY_REGION 要不要嵌套」这件事上耗光了整轮迭代（6 轮），
    最后留下一句「复制没能落下去——提交格式被系统拦下了」。

    包好之后**执行层与落库层走的是同一条路**：展示服务的白名单与校验
    一行没改；意图闸门（在提交层）看到的仍是**原始的 op 名**，
    「复制件必须带新名字」那条要求照样拦得住。
    """
    from app.services.report_presentation_service import ALLOWED_OPERATIONS

    op = str(spec.op or "").strip().upper()
    if not op or op not in ALLOWED_OPERATIONS:
        return None
    params = dict(spec.params or {})
    nested = params.get("operations")
    if isinstance(nested, list) and nested:
        # 模型把**包装层**的参数写在了展示操作名的下面
        # （op="COPY_REGION" + params.operations=[…]）——
        # 那一整份清单就是展示操作清单，原样交给 SET_PRESENTATION。
        return OperationSpec(
            op="SET_PRESENTATION",
            target=spec.target,
            params={"operations": list(nested)},
            summary=spec.summary,
        )
    return OperationSpec(
        op="SET_PRESENTATION",
        target=spec.target,
        params={"operations": [{"op": op, "params": params}]},
        summary=spec.summary,
    )


#: 意图名 → 能力名。
#:
#: 模型常把**意图**写进 ``op``（现场实证：第四批专项 X05，模型写了
#: ``op="APPLY_PRESENTATION"`` 与 ``op="CHANGE_VISUALIZATION"``）——
#: 意图不是能力名，执行层当然认不出来。这两个意图各自对应**唯一**一个
#: 能力，替他映射过去是确定的，不需要猜。
OP_ALIASES = {
    "APPLY_PRESENTATION": "SET_PRESENTATION",
    "CHANGE_VISUALIZATION": "SET_DISPLAY",
}


def _normalize_op(spec: OperationSpec) -> OperationSpec:
    """把操作名**归一**成已登记的能力名（不改语义）。

    顺序：能力别名（意图名 → 能力名）→ 展示操作名（包进 SET_PRESENTATION）。
    归一只改「这一步该走哪个能力」，**参数一个都不动**。
    """
    op = str(spec.op or "").strip().upper()
    if not op:
        return spec
    from app.services.edit_capabilities.base import get_capability

    if get_capability(op) is None:
        alias = OP_ALIASES.get(op)
        if alias and get_capability(alias) is not None:
            spec = OperationSpec(
                op=alias,
                target=spec.target,
                params=dict(spec.params or {}),
                summary=spec.summary,
            )
            op = alias
    if get_capability(op) is None:
        wrapped = _wrap_presentation_op(spec)
        if wrapped is not None:
            return wrapped
    return spec


# --------------------------------------------------------------------------
# 试做
# --------------------------------------------------------------------------

def _revision(definition: ReportDefinitionDraft) -> int:
    return int((definition.metadata or {}).get("revision") or 0)


def _bump_revision(definition: ReportDefinitionDraft) -> None:
    definition.metadata = dict(definition.metadata or {})
    definition.metadata["revision"] = _revision(definition) + 1


def _definition_unchanged(
    before: ReportDefinitionDraft, after: ReportDefinitionDraft,
) -> bool:
    """定义**实质**没有变化（忽略 revision 这类版本号）。

    比较的是**除版本号以外**的整份定义：区域、策略、页面、主题、绑定…
    都一样，才算「这次修改什么都没改」。
    """
    def _shape(draft: ReportDefinitionDraft) -> dict[str, Any]:
        metadata = {
            key: value
            for key, value in (draft.metadata or {}).items()
            if key not in ("revision", "updatedAt", "updated_at")
        }
        return {
            "schemaVersion": draft.schemaVersion,
            "metadata": metadata,
            "parameters": copy.deepcopy(draft.parameters or {}),
            "policyBinding": copy.deepcopy(draft.policyBinding or {}),
            "defaults": copy.deepcopy(draft.defaults or {}),
            "page": copy.deepcopy(draft.page or {}),
            "theme": copy.deepcopy(draft.theme or {}),
            "datasets": copy.deepcopy(draft.datasets or {}),
            "pipelines": copy.deepcopy(draft.pipelines or {}),
            "regions": copy.deepcopy(draft.regions or []),
            "outputs": copy.deepcopy(draft.outputs or {}),
            "intentBindings": copy.deepcopy(draft.intentBindings or []),
            "dependencies": copy.deepcopy(draft.dependencies or {}),
        }

    return _shape(before) == _shape(after)


def _preview_spec(region: dict[str, Any]) -> dict[str, Any]:
    binding = region.get("templateBinding") or {}
    spec = binding.get("previewSpec") if isinstance(binding, dict) else None
    return spec if isinstance(spec, dict) else {}


def _categorical_binding(region: dict[str, Any]) -> dict[str, Any] | None:
    binding = _preview_spec(region).get(PREVIEW_SPEC_KEY)
    return binding if isinstance(binding, dict) else None


def _validate_categorical(region: dict[str, Any], errors: list[dict[str, Any]]) -> None:
    """分类与数值必须一一对应，标签不能空、不能重复、数值必须是数。"""
    binding = _categorical_binding(region)
    if not binding:
        return
    region_id = str(region.get("id") or "")
    categories = binding.get("categories") or []
    labels: list[str] = []
    for item in categories:
        if not isinstance(item, dict):
            errors.append(
                {
                    "step": None,
                    "op": "SET_CATEGORY_DATA",
                    "target": region_id,
                    "constraint": "分类项必须是对象",
                    "reason": "invalid_category",
                    "message": f"区块 {region_id!r} 的分类项格式不对。",
                }
            )
            return
        label = str(item.get("label") or "").strip()
        if not label:
            errors.append(
                {
                    "step": None,
                    "op": "SET_CATEGORY_DATA",
                    "target": region_id,
                    "constraint": "分类标签不能为空",
                    "reason": "empty_category_label",
                    "message": f"区块 {region_id!r} 有一个分类没有标签。",
                }
            )
            return
        labels.append(label)
        try:
            float(item.get("value"))
        except (TypeError, ValueError):
            errors.append(
                {
                    "step": None,
                    "op": "SET_CATEGORY_DATA",
                    "target": region_id,
                    "constraint": "分类数值必须是数字",
                    "reason": "invalid_category_value",
                    "message": f"区块 {region_id!r} 的分类 {label!r} 的数值不是数字。",
                }
            )
            return
    if len(set(labels)) != len(labels):
        errors.append(
            {
                "step": None,
                "op": "SET_CATEGORY_DATA",
                "target": region_id,
                "constraint": "分类标签必须唯一",
                "reason": "duplicate_category",
                "message": f"区块 {region_id!r} 的分类标签重复。",
            }
        )


def _validate_chart_encoding(region: dict[str, Any], errors: list[dict[str, Any]]) -> None:
    """图表类型与数据编码要匹配，输出引用要有效。"""
    region_id = str(region.get("id") or "")
    component = region.get("component") or {}
    if str(component.get("type") or "") != "CHART":
        return
    chart_kind = str(component.get("chartKind") or "")
    if chart_kind not in SUPPORTED_CHART_KINDS:
        errors.append(
            {
                "step": None,
                "op": "SET_DISPLAY",
                "target": region_id,
                "constraint": "chartKind 必须在支持范围内",
                "reason": "unsupported_chart_kind",
                "message": (
                    f"区块 {region_id!r} 的图表类型 {chart_kind!r} 不支持；"
                    f"可用：{'、'.join(sorted(SUPPORTED_CHART_KINDS))}。"
                ),
            }
        )
    binding = _categorical_binding(region)
    if not binding:
        return
    encodings = component.get("encodings") or []
    channels = {
        str(e.get("channel") or "").upper(): str(e.get("fieldRef") or "")
        for e in encodings
        if isinstance(e, dict)
    }
    if channels.get("X") != str(binding.get("categoryField") or ""):
        errors.append(
            {
                "step": None,
                "op": "SET_CATEGORY_DATA",
                "target": region_id,
                "constraint": "横轴编码必须指向分类字段",
                "reason": "encoding_mismatch",
                "message": (
                    f"区块 {region_id!r} 的横轴编码与分类字段不一致"
                    f"（{channels.get('X')!r} ≠ {binding.get('categoryField')!r}）。"
                ),
            }
        )
    if channels.get("Y") != str(binding.get("valueField") or ""):
        errors.append(
            {
                "step": None,
                "op": "SET_CATEGORY_DATA",
                "target": region_id,
                "constraint": "纵轴编码必须指向计数结果字段",
                "reason": "encoding_mismatch",
                "message": (
                    f"区块 {region_id!r} 的纵轴编码与计数字段不一致"
                    f"（{channels.get('Y')!r} ≠ {binding.get('valueField')!r}）。"
                ),
            }
        )
    output_ref = str((region.get("binding") or {}).get("outputRef") or "")
    if not output_ref:
        errors.append(
            {
                "step": None,
                "op": "ADD_SECTION",
                "target": region_id,
                "constraint": "区块必须有输出引用",
                "reason": "missing_output_ref",
                "message": f"区块 {region_id!r} 没有输出引用。",
            }
        )
    else:
        pipeline = (region.get("data") or {}).get("pipeline") or {}
        outputs = pipeline.get("outputs") or {}
        key = output_ref.split(":", 1)[-1]
        if key not in outputs:
            errors.append(
                {
                    "step": None,
                    "op": "ADD_SECTION",
                    "target": region_id,
                    "constraint": "输出引用必须指向已声明的输出",
                    "reason": "unknown_output_ref",
                    "message": (
                        f"区块 {region_id!r} 的输出引用 {output_ref!r} 没有对应的输出定义。"
                    ),
                }
            )


def _validate_preview_payload(
    definition: ReportDefinitionDraft,
    preview_context: dict[str, Any] | None,
    errors: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """最终定义必须有对应的展示载荷（每个区块都能出数）。"""
    if not preview_context:
        return None
    from app.services.preview_service import (
        PreviewContextError,
        build_report_preview_payload,
    )
    from app.services.simulated_data_service import SimulatedDataError

    definition_dict = definition.model_dump(mode="json")
    try:
        payload = build_report_preview_payload(
            definition_dict, preview_context
        )
    except (SimulatedDataError, PreviewContextError, ValueError) as exc:
        errors.append(
            {
                "step": None,
                "op": "CHECK_PAYLOAD",
                "target": "",
                "constraint": "最终定义必须能生成展示载荷",
                "reason": "preview_payload_failed",
                "message": f"修改后的草稿生成不出展示载荷：{exc}",
            }
        )
        return None
    regions = payload.get("regions") or []
    chart_regions = [
        region
        for region in definition.regions or []
        if str((region.get("component") or {}).get("type") or "") == "CHART"
    ]
    payload_ids = {
        str(region.get("regionId") or "") for region in regions if isinstance(region, dict)
    }
    for region in chart_regions:
        region_id = str(region.get("id") or "")
        if region_id not in payload_ids:
            errors.append(
                {
                    "step": None,
                    "op": "CHECK_PAYLOAD",
                    "target": region_id,
                    "constraint": "每个图表区块都要有展示载荷",
                    "reason": "missing_preview_payload",
                    "message": f"图表区块 {region_id!r} 没有对应的展示载荷。",
                }
            )
    # 分类载荷的标签与数值必须一一对应。
    for region in regions:
        if not isinstance(region, dict):
            continue
        payload_body = region.get("payload") or {}
        labels = payload_body.get("xLabels") or []
        values = payload_body.get("yValues") or []
        if labels and values and len(labels) != len(values):
            errors.append(
                {
                    "step": None,
                    "op": "CHECK_PAYLOAD",
                    "target": str(region.get("regionId") or ""),
                    "constraint": "标签与数值必须一一对应",
                    "reason": "payload_length_mismatch",
                    "message": (
                        f"区块 {str(region.get('regionId') or '')!r} 的标签数"
                        f"（{len(labels)}）与数值数（{len(values)}）不一致。"
                    ),
                }
            )
    return payload


#: **定义级**的改动（不在任何一个区块里）：报表默认与参数。
#:
#: 第五批把「对象范围 / 统计窗口 / 粒度 / 过滤 / 质量 / 计算策略」都接到了
#: **报表默认**这一层 —— 它不属于任何一张卡片，所以区块对比看不出来。
#: 实测（第五批主链 run5）：报表默认范围真的改了、默认窗口也真的改了，
#: 对话里却回「本次修改没有改变区块内容」「本次没有实际改动，草稿保持原样」
#: —— 用户点完「接受修改」看到的是**假话**。
#:
#: 所以这里按**实际差异**把定义级改动单独列出来，文字确认照实说。
_DEFINITION_CHANGE_LABELS: tuple[tuple[str, str], ...] = (
    ("scope", "报表默认对象范围"),
    ("timeWindow", "报表默认统计窗口"),
    ("grain", "报表默认统计粒度"),
    ("preFilters", "报表默认原始数据过滤"),
    ("quality", "报表默认质量策略"),
    ("computation", "报表默认计算策略"),
)

#: 粒度单位 → 人话（定义级改动要说人话，不点内部标识）。
_GRAIN_UNIT_LABELS: dict[str, str] = {
    "MINUTE": "分钟",
    "HOUR": "小时",
    "DAY": "天",
    "WEEK": "周",
    "MONTH": "月",
}

#: 自然周期单位 → 人话。
_CALENDAR_UNIT_LABELS: dict[str, str] = {
    "DAY": "天",
    "WEEK": "周",
    "MONTH": "月",
}


def _describe_window(window: Any) -> str:
    """统计窗口 → 一句人话（给定义级改动用）。"""
    data = window if isinstance(window, dict) else {}
    kind = str(data.get("type") or "").upper()
    if kind == "ABSOLUTE":
        start = str(data.get("start") or "").strip()
        end = str(data.get("end") or "").strip()
        if start and end:
            return f"{start} ~ {end}"
        return "绝对时间窗口"
    if kind == "ROLLING":
        amount = data.get("amount")
        unit = _GRAIN_UNIT_LABELS.get(str(data.get("rollingUnit") or "").upper(), "")
        return f"滚动 {amount} {unit}".strip()
    if kind == "CALENDAR":
        unit = _CALENDAR_UNIT_LABELS.get(str(data.get("unit") or "").upper(), "")
        count = data.get("count")
        try:
            count_text = f"{int(count)}"
        except (TypeError, ValueError):
            count_text = ""
        return f"自然周期 {count_text} {unit}".strip()
    return "统计窗口"


def _definition_level_changes(
    before: ReportDefinitionDraft, after: ReportDefinitionDraft
) -> list[dict[str, Any]]:
    """报表默认 / 参数这类**定义级**的实际差异。

    这些改动不在任何一张卡片里 —— 区块对比看不出来，但它们**确实改了**
    报表的口径。漏掉它们，确认文字就会说成「没有实际改动」。
    """
    changes: list[dict[str, Any]] = []
    before_defaults = dict(getattr(before, "defaults", {}) or {})
    after_defaults = dict(getattr(after, "defaults", {}) or {})
    for key, label in _DEFINITION_CHANGE_LABELS:
        old = before_defaults.get(key)
        new = after_defaults.get(key)
        if old == new:
            continue
        detail = ""
        if key == "timeWindow":
            detail = _describe_window(new)
        elif key == "grain":
            detail = _GRAIN_UNIT_LABELS.get(
                str((new or {}).get("unit") or "").upper(), ""
            )
        elif key == "preFilters":
            try:
                detail = f"{len(new or [])} 条"
            except TypeError:
                detail = ""
        summary = f"{label}已更新"
        if detail:
            summary = f"{summary}（{detail}）"
        changes.append(
            {
                "kind": "defaults",
                "key": key,
                "label": label,
                "summary": f"{summary}。",
            }
        )

    before_params = dict(getattr(before, "parameters", {}) or {})
    after_params = dict(getattr(after, "parameters", {}) or {})
    for name in sorted(set(before_params) | set(after_params)):
        if before_params.get(name) == after_params.get(name):
            continue
        changes.append(
            {
                "kind": "parameters",
                "key": name,
                "label": f"参数「{name}」",
                "summary": f"参数「{name}」的定义已更新。",
            }
        )

    # **报表名称 / 描述 / 标签**（20261123 重构迁移补齐）：SET_METADATA 的
    # 改动落在 metadata 上，同样不在任何一张卡片里 —— 漏掉它，
    # 改名候选的确认文字会说成「没有实际改动」（实测改名排队项）。
    before_meta = dict(before.metadata or {})
    after_meta = dict(after.metadata or {})
    for key, label in (("name", "报表名称"), ("description", "报表描述")):
        old = str(before_meta.get(key) or "")
        new = str(after_meta.get(key) or "")
        if old == new:
            continue
        changes.append(
            {
                "kind": "metadata",
                "key": key,
                "label": label,
                "summary": f"{label}：{old or "（空）"} → {new}。",
            }
        )
    return changes


def _collect_facts(
    before: ReportDefinitionDraft,
    after: ReportDefinitionDraft,
    operations: list[dict[str, Any]],
    refs: dict[str, str],
) -> dict[str, Any]:
    """依据**实际差异**整理确认事实。

    文字确认从这里生成 —— 不是抄模型「打算做什么」。
    """
    before_regions = {str(r.get("id") or ""): r for r in before.regions or []}
    after_regions = {str(r.get("id") or ""): r for r in after.regions or []}
    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    unchanged_ids: list[str] = []

    for region_id, region in after_regions.items():
        if region_id not in before_regions:
            component = region.get("component") or {}
            binding = _categorical_binding(region) or {}
            added.append(
                {
                    "regionId": region_id,
                    "title": str(region.get("name") or region_id),
                    "componentType": str(component.get("type") or ""),
                    "chartKind": str(component.get("chartKind") or ""),
                    # 地图模式（02：新增地图要说清是分区着色还是点位）。
                    "mapMode": str(component.get("mapMode") or ""),
                    "categoryLabel": str(binding.get("categoryLabel") or ""),
                    "statistic": str(binding.get("statistic") or ""),
                    "categories": [
                        {"label": item.get("label"), "value": item.get("value")}
                        for item in binding.get("categories") or []
                    ],
                    "unit": str(binding.get("unit") or ""),
                    "simulated": bool(binding.get(SIMULATED_KEY)),
                }
            )
    for region_id, region in before_regions.items():
        if region_id not in after_regions:
            removed.append(
                {
                    "regionId": region_id,
                    "title": str(region.get("name") or region_id),
                    "componentType": str((region.get("component") or {}).get("type") or ""),
                }
            )
    def _metric_labels(component: dict[str, Any]) -> list[str]:
        """多指标组各项的**实际显示名称**（确认卡「排成一行」要说得出名字）。"""
        labels: list[str] = []
        for metric in component.get("metrics") or []:
            if not isinstance(metric, dict):
                continue
            label = str(metric.get("label") or "").strip()
            if label:
                labels.append(label)
        return labels

    for region_id, region in after_regions.items():
        old = before_regions.get(region_id)
        if old is None:
            continue
        if copy.deepcopy(old) == region:
            unchanged_ids.append(region_id)
            continue
        old_component = old.get("component") or {}
        new_component = region.get("component") or {}
        item = {
            "regionId": region_id,
            "title": str(region.get("name") or region_id),
            "beforeChartKind": str(old_component.get("chartKind") or ""),
            "afterChartKind": str(new_component.get("chartKind") or ""),
        }
        # 改名（02：确认卡要说清「从什么改成什么」）。
        old_name = str(old.get("name") or "")
        new_name = str(region.get("name") or "")
        if old_name and new_name and old_name != new_name:
            item["beforeName"] = old_name
            item["afterName"] = new_name
        # 布局（位置 / 跨列）变化：前后都带，确认卡按它说「从占 4 列改为
        # 占满一行」。metadata 之外只看 placement，行号微调不算宽度变化。
        old_placement = (old.get("layout") or {}).get("placement") or {}
        new_placement = (region.get("layout") or {}).get("placement") or {}
        if old_placement != new_placement:
            item["beforePlacement"] = old_placement
            item["afterPlacement"] = new_placement
        # 多指标组的排列与指标项显示名（「把三个指标排成一行」要说得出
        # 三个名字）。arrangement 变了才算排列变化；指标清单本身的变化
        # 由「指标项数」带出。
        old_arrangement = old_component.get("arrangement")
        new_arrangement = new_component.get("arrangement")
        if isinstance(new_arrangement, dict) and old_arrangement != new_arrangement:
            item["beforeArrangement"] = (
                dict(old_arrangement) if isinstance(old_arrangement, dict) else {}
            )
            item["afterArrangement"] = dict(new_arrangement)
            item["afterMetricLabels"] = _metric_labels(new_component)
        if len(old_component.get("metrics") or []) != len(new_component.get("metrics") or []):
            item["beforeMetricCount"] = len(old_component.get("metrics") or [])
            item["afterMetricCount"] = len(new_component.get("metrics") or [])
            item["afterMetricLabels"] = _metric_labels(new_component)
        # 地图 / 甘特等扩展组件的关键配置变化（02：模式 / 底图 / 字段要说清）。
        for spec_key in ("mapMode", "mapAssetRef", "mapValueField"):
            old_value = old_component.get(spec_key)
            new_value = new_component.get(spec_key)
            if old_value != new_value and (old_value or new_value):
                item[f"before{spec_key[0].upper()}{spec_key[1:]}"] = str(old_value or "")
                item[f"after{spec_key[0].upper()}{spec_key[1:]}"] = str(new_value or "")
        # 分区色阶（05 场景：方案 2 调整渐变，确认卡要说出色阶变了）。
        old_colors = old_component.get("mapValueColors")
        new_colors = new_component.get("mapValueColors")
        if old_colors != new_colors and isinstance(new_colors, (list, tuple)) and len(new_colors) >= 2:
            item["beforeValueColors"] = (
                list(old_colors) if isinstance(old_colors, (list, tuple)) else []
            )
            item["afterValueColors"] = list(new_colors)
        modified.append(item)

    # 位置：新块是否落在被删块原来的位置。
    #
    # 判定方式：新增的区块在**改后**的顺序里必须连成一段，且这一段**前面**
    # 的区块序列与**改前**被删位置之前的区块序列完全一样 —— 换句话说，
    # 新块确实顶上了老块的位置，而不是被挪到了别处。
    replaced_in_place = False
    if removed and added:
        before_ids = [str(r.get("id") or "") for r in before.regions or []]
        after_ids = [str(r.get("id") or "") for r in after.regions or []]
        removed_id = removed[0]["regionId"]
        added_ids = [item["regionId"] for item in added]
        if removed_id in before_ids:
            removed_index = before_ids.index(removed_id)
            start = None
            for index in range(len(after_ids) - len(added_ids) + 1):
                if after_ids[index: index + len(added_ids)] == added_ids:
                    start = index
                    break
            if start is not None:
                replaced_in_place = (
                    after_ids[:start] == before_ids[:removed_index]
                )

    return {
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchangedRegionIds": unchanged_ids,
        "refs": dict(refs),
        "replacedInPlace": replaced_in_place,
        "definitionChanges": _definition_level_changes(before, after),
        # 画布列数（02）：布局变化按它说「占 4 列 → 占满一行 / 占 6 列（半行）」。
        "canvasColumns": _canvas_columns(after),
        "operationCount": len(operations),
        "primaryTargetRegionId": (
            (removed[0]["regionId"] if removed else "")
            or (added[0]["regionId"] if added else "")
            or (modified[0]["regionId"] if modified else "")
        ),
        "baseRevision": _revision(before),
    }


def _outcome_facts(detail: Any) -> dict[str, Any]:
    """能力执行器的 ``detail`` → 这一步的**前后事实**。

    ``changes`` / ``structure`` 来自能力执行器透传上来的那份（展示服务的
    精确 changeSet + 有界结构投影）；**没有**就如实说没有 —— 不自己编。
    """
    data = detail if isinstance(detail, dict) else {}
    changes = data.get("changes")
    structure = data.get("structure")
    truncation = data.get("truncation")
    sub_operations = data.get("subOperations")
    return {
        "changes": (
            [item for item in changes if isinstance(item, dict)]
            if isinstance(changes, list)
            else []
        ),
        "structure": dict(structure) if isinstance(structure, dict) else {},
        "truncation": dict(truncation) if isinstance(truncation, dict) else {},
        "subOperations": (
            [item for item in sub_operations if isinstance(item, dict)]
            if isinstance(sub_operations, list)
            else []
        ),
        # 这一步**报没报过**前后变化（没报 ≠ 没有变化）。
        "changeReported": "changes" in data,
    }


def _pending_step_facts(raw: Any) -> tuple[str, dict[str, Any]]:
    """没执行的那一步：能说清是什么能力、什么目标就说清。"""
    op = ""
    target: dict[str, Any] = {}
    if isinstance(raw, dict):
        op = str(raw.get("op") or "").strip().upper()
        raw_target = raw.get("target")
        if isinstance(raw_target, dict):
            target = {
                key: value
                for key, value in raw_target.items()
                if isinstance(value, str) and value
            }
        elif isinstance(raw_target, str) and raw_target:
            target = {"regionId": raw_target}
    return op, target


def _unchanged_operations(resolved: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """**没有变化**的操作与依据。

    只有「报过前后变化」的能力才谈得上「没有变化」：别的能力**没报**
    变化集 —— 那是「没取得」，不是「没有变化」。
    """
    out: list[dict[str, Any]] = []
    for item in resolved:
        if not item.get("changeReported"):
            continue
        if item.get("changes"):
            continue
        out.append(
            {
                "index": item.get("index"),
                "op": str(item.get("op") or ""),
                "regionId": str(item.get("regionId") or ""),
                "title": str(item.get("title") or ""),
                "basis": "执行器报出的前后变化为空",
            }
        )
    return out


def _check_report(
    preview_context: dict[str, Any] | None, *, reached: bool
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """这次试做**实际做了哪些检查**、**哪些没做**（缺失写明缺失）。

    ``reached=False``：整批在执行阶段就放弃了，核验**根本没跑到**。
    """
    if not reached:
        return [], [
            {
                "check": "batch_verification",
                "scope": "整批",
                "performed": False,
                "reason": "not_reached",
                "missing": [],
            }
        ]
    performed: list[dict[str, Any]] = [
        {
            "check": "categorical_binding",
            "scope": "每个图表区块",
            "performed": True,
        },
        {
            "check": "chart_encoding",
            "scope": "每个图表区块",
            "performed": True,
        },
    ]
    skipped: list[dict[str, Any]] = []
    if preview_context:
        performed.append(
            {"check": "preview_payload", "scope": "最终定义", "performed": True}
        )
    else:
        # 没取到上下文 → **如实说没做**，不猜它会通过。
        skipped.append(
            {
                "check": "preview_payload",
                "scope": "最终定义",
                "performed": False,
                "reason": "missing_context",
                "missing": ["previewContext"],
            }
        )
    return performed, skipped


def _truncation_of(notes: list[dict[str, Any]]) -> dict[str, Any]:
    """字段级裁剪痕迹（没裁过就是空字典 —— 不写空的假痕迹）。"""
    return {"changes": list(notes)} if notes else {}


def _batch_facts(
    *,
    batch_id: str,
    structure: dict[str, Any],
    changes: list[dict[str, Any]],
    truncation: dict[str, Any],
    scope: str,
    unchanged_operations: list[dict[str, Any]],
    checks_performed: list[dict[str, Any]],
    checks_skipped: list[dict[str, Any]],
) -> dict[str, Any]:
    """这一批的**事实**（只新增键；既有键的语义不动）。"""
    return {
        "batchId": batch_id,
        "structure": dict(structure or {}),
        # ``copy_only``：副本上的局部变化，整批没通过、没正式生效；
        # ``batch_result``：这一批跑完的结构。
        "structureScope": scope,
        "presentationChanges": list(changes or []),
        "truncation": dict(truncation or {}),
        "unchangedOperations": list(unchanged_operations or []),
        "checksPerformed": list(checks_performed or []),
        "checksSkipped": list(checks_skipped or []),
    }


def _record_not_executed(
    *, batch_id: str, operations: list[Any], start_index: int
) -> list[int]:
    """为失败步之后的步骤补记「**未执行**」。

    后续步骤**根本没跑**：既不是成功，也不是「没有变化」。
    """
    recorded: list[int] = []
    for index in range(max(start_index, 0), len(operations)):
        op, target = _pending_step_facts(operations[index])
        _trace_step(
            index=index,
            op=op,
            target=target,
            ok=None,
            batch_id=batch_id,
            not_executed=True,
            extra={"notExecutedReason": "previous_step_failed"},
        )
        recorded.append(index)
    return recorded


def _region_precisions(region: dict[str, Any] | None) -> list[int]:
    """这个区域**当前**的小数位（组件上、组件的 formats 上、子模板上）。

    用来分辨「改成两位小数」（必须写参数）与「保持两位小数」
    （已经是两位了，不用再写）。
    """
    if not isinstance(region, dict):
        return []
    found: list[int] = []

    def _walk(value: Any) -> None:
        if isinstance(value, dict):
            precision = value.get("precision")
            if isinstance(precision, int) and not isinstance(precision, bool):
                found.append(precision)
            for item in value.values():
                _walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                _walk(item)

    component = region.get("component")
    if isinstance(component, dict):
        _walk(component.get("format"))
        _walk(component.get("formats"))
    for child in region.get("children") or []:
        if isinstance(child, dict):
            _walk(child.get("format"))
            _walk(child.get("formats"))
    return found


def _current_precision_reader(
    definition: ReportDefinitionDraft,
) -> Callable[[str, dict[str, Any]], list[int]]:
    """给意图核对用：某项能力的目标区域**当前**的小数位。

    目标从 ``params`` / ``target`` 里取（模型把目标写在哪都有）。
    """

    def _reader(
        op: str, params: dict[str, Any], target: dict[str, Any]
    ) -> list[int]:
        # 目标**在哪都有**：能力格式放在 target，模型有时塞进 params。
        region_id = str(
            target.get("regionId") or params.get("regionId") or ""
        ).strip()
        if not region_id:
            return []
        for region in definition.regions or []:
            if str(region.get("id") or "") == region_id:
                return _region_precisions(region)
        return []

    return _reader


def _intent_rejected(
    errors: list[dict[str, Any]], *, definition: ReportDefinitionDraft
) -> TrialResult:
    """「用户要的那件事」没有被**必填参数**承载 —— 整批拒绝。

    副本上**一步都不执行**：这一批本来就不会有任何效果（改了等于没改），
    与其跑一遍再让用户看不出来，不如**当场**把「该补哪个参数」说清楚，
    模型在同一轮里改好再来。

    错误形状与其它试做错误一致（step / op / target / constraint / reason /
    message），模型按反馈改正 operations 后再次调用本工具即可。
    """
    batch_id = _new_batch_id()
    structure = project_structure(definition, [], before=definition)
    _trace_step(
        index=None,
        op=str(errors[0].get("op") or ""),
        target={"target": str(errors[0].get("target") or "")},
        ok=False,
        error=errors[0],
        business=errors[0],
        draft_changed=False,
        batch_id=batch_id,
        changes=[],
        structure=structure,
        truncation=_truncation_of([]),
        extra={
            "batchOutcome": "failed",
            "failureScope": "intent_param_missing",
            "copyOnly": True,
            "appliedToDraft": False,
            "note": "用户要求的参数没提交，整批未通过、未正式生效",
        },
    )
    return TrialResult(
        ok=False,
        errors=list(errors),
        batch_id=batch_id,
        structure=structure,
        facts=_batch_facts(
            batch_id=batch_id,
            structure=structure,
            changes=[],
            truncation=_truncation_of([]),
            scope="copy_only",
            unchanged_operations=[],
            checks_performed=[],
            checks_skipped=[],
        ),
    )


# --------------------------------------------------------------------------
# 用户明确要求的**效果核对**（20261130 第二次手动验收 01 / 04）
# --------------------------------------------------------------------------

#: 「占满 / 整行 / 整页」这类**明确全宽**的说法。命中 = 试做要按报表画布
#: 核对最终位置；单独「宽一点」是相对加宽，不在这里拦。
FULL_WIDTH_WORDS = (
    "占满",
    "铺满",
    "撑满",
    "满宽",
    "整行",
    "整页",
    "整个页面",
    "整个画布",
    "报表画布",
)


def requires_full_canvas_width(text: str) -> bool:
    """这句原话里有没有**明确的全宽要求**。

    含「宽一点，至少就占满整个页面」时，明确的全宽要求**优先** ——
    「宽一点」不再按相对加宽处理。用户指定「组内」范围时不按画布核对。
    """
    text = str(text or "")
    if not any(word in text for word in FULL_WIDTH_WORDS):
        return False
    from app.services.edit_capabilities.blocks import GROUP_SCOPE_WORDS

    if any(word in text for word in GROUP_SCOPE_WORDS):
        return False
    return True


def _canvas_columns(definition: ReportDefinitionDraft) -> int:
    """报表根层画布的实际列数（page.arrangement.columns，缺省 12）。"""
    page = getattr(definition, "page", None)
    arrangement = page.get("arrangement") if isinstance(page, dict) else None
    try:
        columns = int((arrangement or {}).get("columns") or 12)
    except (TypeError, ValueError):
        columns = 12
    return max(1, min(columns, 12))


def _is_full_row_placement(region: dict[str, Any], canvas: int) -> bool:
    """这个区块的 placement 是不是「第 1 列起跨满整行」。"""
    placement = ((region.get("layout") or {}).get("placement") or {})
    if str(placement.get("type") or "GRID") != "GRID":
        return False
    try:
        column = int(placement.get("column") or 1)
        span = int(placement.get("columnSpan") or 1)
    except (TypeError, ValueError):
        return False
    return column == 1 and span >= canvas


def _full_width_target_ids(operations: list[Any]) -> set[str]:
    """清单里被 ``SET_PLACEMENT``（含展示包装内的子操作）点名的目标。

    子操作的目标常写在包装层的 ``target`` 上（子项只有 ``params``）——
    子项自己的 target 优先，没有就继承包装层的目标。
    """
    ids: set[str] = set()

    def _target_id(raw_target: Any) -> str:
        if not isinstance(raw_target, dict):
            return ""
        return str(raw_target.get("regionId") or "").strip()

    for raw in operations or []:
        if not isinstance(raw, dict):
            continue
        op = str(raw.get("op") or "").strip().upper()
        params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
        wrapper_target = _target_id(raw.get("target"))
        if op == "SET_PLACEMENT":
            target_id = wrapper_target or str(params.get("regionId") or "").strip()
            if target_id:
                ids.add(target_id)
        elif op == "SET_PRESENTATION":
            for sub in params.get("operations") or []:
                if not isinstance(sub, dict):
                    continue
                if str(sub.get("op") or "").strip().upper() == "SET_PLACEMENT":
                    sub_params = (
                        sub.get("params") if isinstance(sub.get("params"), dict) else {}
                    )
                    target_id = (
                        _target_id(sub.get("target"))
                        or str(sub_params.get("regionId") or "").strip()
                        or wrapper_target
                    )
                    if target_id:
                        ids.add(target_id)
    return ids


def check_full_width_outcome(
    working: ReportDefinitionDraft,
    before: ReportDefinitionDraft,
    operations: list[Any],
    user_text: str,
    errors: list[dict[str, Any]],
) -> None:
    """用户明确要求「占满整行 / 报表画布」时，核对**副本上的最终位置**。

    - 对报表**根层**卡片按实际画布列数核对：最终 placement 必须从
      第 1 列起跨满整行（column=1 且 columnSpan ≥ 画布列数）。
    - 按用户指定的布局范围核对：卡片在分组里时「组内占满」不算数，
      要明确指出它还在分组里、画布上占不满。
    - 达不到就返回能指导修正的具体差异（当前占几列 / 画布共几列），
      模型在同一轮里改好再提交 —— 合法但只占半宽的计划也会被拦住。
    - 清单里**没有任何位置操作**承载这个要求时也要拦（新增区块自带
      整行宽度的除外）。
    """
    user_text = str(user_text or "")
    if not requires_full_canvas_width(user_text):
        return
    from app.services.report_presentation_service import region_parent

    target_ids = _full_width_target_ids(operations)
    before_regions = {
        str(region.get("id") or ""): region for region in before.regions or []
    }
    canvas = _canvas_columns(working)
    working_regions = {
        str(region.get("id") or ""): region for region in working.regions or []
    }
    if not target_ids:
        # 没有任何 SET_PLACEMENT：新增区块自带「第 1 列起跨满整行」的
        # 默认宽度时算承载住了；否则这个要求没有被任何参数承载。
        carried_by_new_section = any(
            str(region.get("id") or "") not in before_regions
            and _is_full_row_placement(region, canvas)
            for region in working.regions or []
        )
        if not carried_by_new_section:
            errors.append(
                {
                    "step": None,
                    "op": "SET_PLACEMENT",
                    "target": "",
                    "constraint": f"用户要求占满整行（画布共 {canvas} 列）",
                    "reason": "full_width_not_met",
                    "message": (
                        "用户要求把卡片占满报表画布，但这次提交的清单里"
                        "没有任何位置操作（SET_PLACEMENT）承载这个要求。"
                        f"要用 SET_PRESENTATION 包 SET_PLACEMENT，把目标卡片"
                        f"改成 column=1、columnSpan={canvas}"
                        "（从第 1 列占满整行），改正 operations 后再次提交。"
                    ),
                }
            )
        return
    for target_id in sorted(target_ids):
        region = working_regions.get(target_id)
        if region is None:
            # ref 新建的区块不在核对范围（它从空白起建，不是「改这张卡」）。
            continue
        placement = ((region.get("layout") or {}).get("placement") or {})
        parent = region_parent(working, target_id)
        if parent is not None:
            errors.append(
                {
                    "step": None,
                    "op": "SET_PLACEMENT",
                    "target": target_id,
                    "constraint": f"用户要求占满报表画布（共 {canvas} 列）",
                    "reason": "full_width_in_group",
                    "message": (
                        "用户要求把这张卡片占满报表画布，但它还在一个分组里 —— "
                        "组内占满不等于整张画布占满。先把卡片移出分组"
                        "（SET_PRESENTATION / MOVE_REGION 或解散分组），"
                        "再把它放到第 1 列跨满 "
                        f"{canvas} 列。"
                    ),
                }
            )
            continue
        if _is_full_row_placement(region, canvas):
            continue
        try:
            column = int(placement.get("column") or 1)
            span = int(placement.get("columnSpan") or 1)
        except (TypeError, ValueError):
            column, span = 1, 1
        old = before_regions.get(target_id) or {}
        old_placement = ((old.get("layout") or {}).get("placement") or {})
        old_desc = ""
        if old_placement:
            old_desc = (
                f"（改前是从第 {int(old_placement.get('column') or 1)} 列起占 "
                f"{int(old_placement.get('columnSpan') or 1)} 列）"
            )
        errors.append(
            {
                "step": None,
                "op": "SET_PLACEMENT",
                "target": target_id,
                "constraint": f"用户要求占满整行（画布共 {canvas} 列）",
                "reason": "full_width_not_met",
                "message": (
                    f"用户要求把这张卡片占满报表画布，但这份计划只让它"
                    f"从第 {column} 列起占 {span}/{canvas} 列{old_desc} —— "
                    f"当前只占 {span}/{canvas} 列，没有占满整行。"
                    f"要用 SET_PLACEMENT 改成 column=1、columnSpan={canvas}"
                    "（从第 1 列占满整行），改正 operations 后再次提交。"
                ),
            }
        )


def _check_map_payload_effect(
    before: ReportDefinitionDraft,
    working: ReportDefinitionDraft,
    payload: dict[str, Any] | None,
    errors: list[dict[str, Any]],
) -> None:
    """新增地图区块的**实际预览**必须与组件声明一致（04 整改 3）。

    只有类型和标题、或预览回落成另一种模式 / 没有分区数值时，试做失败
    并返回具体差异；0 也算有效数值，但「没有 regions」不是分区着色图。
    """
    before_ids = {
        str(region.get("id") or "") for region in before.regions or []
    }
    payload_regions = (payload or {}).get("regions") or []
    payload_by_id = {
        str(item.get("regionId") or ""): (item.get("payload") or {})
        for item in payload_regions
        if isinstance(item, dict)
    }
    for region in working.regions or []:
        region_id = str(region.get("id") or "")
        if region_id in before_ids:
            continue
        component = region.get("component") or {}
        if str(component.get("type") or "").upper() != "MAP":
            continue
        mode = str(component.get("mapMode") or "").upper()
        map_body = payload_by_id.get(region_id, {}).get("map") or {}
        if not map_body:
            errors.append(
                {
                    "step": None,
                    "op": "ADD_SECTION",
                    "target": region_id,
                    "constraint": "新增地图必须生成地图载荷",
                    "reason": "missing_map_payload",
                    "message": (
                        f"新增的地图区块 {region_id!r} 没有生成地图载荷，"
                        "页面上不会有地图。请检查 componentSpec 是否完整"
                        "（mapMode / mapAssetRef / mapValueField）。"
                    ),
                }
            )
            continue
        payload_mode = str(map_body.get("mode") or "").upper()
        if payload_mode != mode:
            errors.append(
                {
                    "step": None,
                    "op": "ADD_SECTION",
                    "target": region_id,
                    "constraint": "预览的地图模式必须与提交一致",
                    "reason": "map_payload_mode_mismatch",
                    "message": (
                        f"提交的是 {mode or '（未指定）'} 地图，"
                        f"但预览落成了 {payload_mode or '（无模式）'} —— "
                        "用户指定的模式没有生效。请补全 componentSpec 的 "
                        "mapMode / mapAssetRef / mapValueField。"
                    ),
                }
            )
            continue
        if mode == "CHOROPLETH" and not (map_body.get("regions") or []):
            errors.append(
                {
                    "step": None,
                    "op": "ADD_SECTION",
                    "target": region_id,
                    "constraint": "分区着色图必须有可用分区数值",
                    "reason": "map_payload_regions_empty",
                    "message": (
                        "分区着色地图的预览里没有任何分区数值（regions 为空），"
                        "不是可用的分区着色图。请确认 mapValueField 与底图分区匹配。"
                    ),
                }
            )
        if mode == "POINT" and not (map_body.get("points") or []):
            errors.append(
                {
                    "step": None,
                    "op": "ADD_SECTION",
                    "target": region_id,
                    "constraint": "点位图必须有可用点位",
                    "reason": "map_payload_points_empty",
                    "message": "点位地图的预览里没有任何点位（points 为空）。",
                }
            )


def run_trial(
    *,
    definition: ReportDefinitionDraft,
    operations: list[Any],
    scope: Any = None,
    preview_context: dict[str, Any] | None = None,
    original_request: str = "",
    user_message: str = "",
) -> TrialResult:
    """在**副本**上整批执行操作清单并核验。

    返回的 ``TrialResult.definition`` 是改好的副本；``ok`` 为假时
    ``definition`` 为 ``None``（原草稿原样，调用方不需要清理）。

    这次试做有**自己的批次 id**（``TrialResult.batch_id``）：同一次调用里
    的多次试做靠它分开，第 1 步不会和上一次试做的第 1 步混成一步。
    ``user_message`` 是**用户这一轮的原话**：用它核对「用户要的那件事」
    有没有被**必填参数**承载（见 ``intent_requirements``）；没有就给
    ``original_request``。
    """
    intent_errors = check_intent_requirements(
        operations,
        user_message or original_request,
        # 试做层**知道当前定义**：连「精度到位」一起核对，
        # 并能分辨「改成两位小数」与「保持两位小数」。
        current_precision=_current_precision_reader(definition),
    )
    if intent_errors:
        # 前置核对没过：**一步都不执行**（这一批本来就不会有任何效果）。
        return _intent_rejected(intent_errors, definition=definition)
    before = definition.model_copy(deep=True)
    working = definition.model_copy(deep=True)
    base_revision = _revision(definition)
    errors: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []
    batch_id = _new_batch_id()
    #: 这一批里**逐步**的前后变化（汇总用）。
    step_changes: list[dict[str, Any]] = []
    #: 这一批里受影响的区域 id（结构投影用）。
    affected_ids: list[str] = []
    #: 字段级裁剪痕迹。
    truncation_notes: list[dict[str, Any]] = []

    ctx = OperationContext(
        definition=working,
        scope=scope,
        refs={},
        base_revision=base_revision,
        preview_context=preview_context or {},
        # 用户原话：``original_request`` 优先（模型带的要求原文），缺省用
        # 这一轮的用户消息 —— 能力层核对「用户明确指定的效果」两处都要看得见。
        original_request=str(original_request or user_message or ""),
    )

    if not operations:
        errors.append(
            {
                "step": None,
                "op": "",
                "target": "",
                "constraint": "操作清单不能为空",
                "reason": "empty_operations",
                "message": "这次修改没有任何操作。",
            }
        )
        _trace_step(
            index=0,
            op="",
            target={},
            ok=False,
            error=errors[-1],
            batch_id=batch_id,
            extra={
                "batchOutcome": "failed",
                "copyOnly": True,
                "appliedToDraft": False,
                "note": "副本上的局部变化，整批未通过、未正式生效",
            },
        )
        return TrialResult(
            ok=False,
            errors=errors,
            batch_id=batch_id,
            facts=_batch_facts(
                batch_id=batch_id,
                structure={},
                changes=[],
                truncation={},
                scope="copy_only",
                unchanged_operations=[],
                checks_performed=[],
                checks_skipped=[],
            ),
        )

    for index, raw in enumerate(operations):
        ctx.step = index
        try:
            spec = OperationSpec.from_raw(raw)
        except CapabilityError as exc:
            exc.step = index
            errors.append(exc.to_dict())
            break
        ctx.op = spec.op
        capability = get_capability(spec.op)
        if capability is None:
            # 归一操作名：意图名 → 能力名；展示操作名 → 包进 SET_PRESENTATION
            # （见 _normalize_op）。参数一个都不动。
            spec = _normalize_op(spec)
            ctx.op = spec.op
            capability = get_capability(spec.op)
        if capability is None:
            errors.append(
                {
                    "step": index,
                    "op": spec.op,
                    "target": "",
                    "constraint": "操作名必须是已登记的能力",
                    "reason": "unknown_capability",
                    "message": (
                        f"第 {index + 1} 步的操作 {spec.op!r} 不是已登记的能力；"
                        "可用能力见能力目录。"
                    ),
                }
            )
            break
        try:
            params = validate_params(capability, spec.params)
            ctx.current_target = spec.target
            outcome = capability.executor(ctx, params)
        except CapabilityError as exc:
            exc.step = index
            exc.op = exc.op or spec.op
            error = exc.to_dict()
            # 业务事实是**增量字段**：不改动 step / op / target / constraint /
            # reason / message 的既有语义，只是把真实的业务结论补上去。
            _attach_business(error, getattr(exc, "business", None))
            errors.append(error)
            break
        except Exception as exc:  # noqa: BLE001 — 执行异常也要变成可修正的反馈
            errors.append(
                {
                    "step": index,
                    "op": spec.op,
                    "target": "",
                    "constraint": "这一步必须能真正执行",
                    "reason": "operation_failed",
                    "message": f"第 {index + 1} 步执行失败：{exc}",
                }
            )
            break
        if not outcome.ok:
            error = outcome.error or CapabilityError(
                outcome.message or "这一步没有成功。",
                step=index,
                op=spec.op,
                reason="operation_failed",
            )
            error.step = index
            error_dict = error.to_dict()
            _attach_business(error_dict, getattr(error, "business", None))
            errors.append(error_dict)
            break
        facts_of_step = _outcome_facts(outcome.detail)
        resolved.append(
            {
                "index": index,
                "op": spec.op,
                "target": spec.target if isinstance(spec.target, dict) else {},
                "params": spec.params if isinstance(spec.params, dict) else {},
                "regionId": outcome.region_id,
                "title": outcome.title,
                "chartKind": outcome.chart_kind,
                "message": outcome.message,
                "detail": outcome.detail,
                # 这一步的**精确前后变化**与**结构投影**（追踪与事实用）。
                "changes": facts_of_step["changes"],
                "structure": facts_of_step["structure"],
                "changeReported": facts_of_step["changeReported"],
            }
        )
        step_changes.extend(facts_of_step["changes"])
        truncation_notes.extend(facts_of_step["truncation"].get("changes") or [])
        for item in facts_of_step["structure"].get("affected") or []:
            region_id = str((item or {}).get("regionId") or "")
            if region_id and region_id not in affected_ids:
                affected_ids.append(region_id)
        _trace_step(
            index=index,
            op=spec.op,
            target=spec.target if isinstance(spec.target, dict) else {},
            ok=True,
            region_id=outcome.region_id,
            title=outcome.title,
            business=outcome.detail,
            batch_id=batch_id,
            changes=facts_of_step["changes"],
            structure=facts_of_step["structure"],
            truncation=facts_of_step["truncation"],
        )
        # 包装能力（展示操作包）里的**子操作**：只记操作名与下标 ——
        # 展示服务给的是**整批** changeSet，没法诚实地拆到子操作，
        # 所以这里不伪造子操作的前后变化。
        for position, sub in enumerate(facts_of_step["subOperations"]):
            _trace_step(
                index=index,
                op=spec.op,
                target=spec.target if isinstance(spec.target, dict) else {},
                ok=True,
                business=None,
                batch_id=batch_id,
                structure=facts_of_step["structure"],
                wrapper_path=[spec.op],
                sub_step_index=position,
                extra={
                    "subOp": str(sub.get("op") or ""),
                    "changesAttributed": False,
                },
            )

    if errors:
        # 整批放弃：原草稿不动（副本直接丢掉）。
        failed_index = errors[-1].get("step")
        failed_index = (
            int(failed_index) if isinstance(failed_index, int) else len(resolved)
        )
        structure = project_structure(working, affected_ids, before=before)
        _trace_step(
            index=failed_index,
            op=str(errors[-1].get("op") or ""),
            target={"target": str(errors[-1].get("target") or "")},
            ok=False,
            error=errors[-1],
            business=errors[-1],
            draft_changed=False,
            batch_id=batch_id,
            changes=step_changes,
            structure=structure,
            truncation=_truncation_of(truncation_notes),
            extra={
                "batchOutcome": "failed",
                "copyOnly": True,
                "appliedToDraft": False,
                # 失败那一步**收到的参数**：不记就查不出「模型到底写了什么」。
                "failedParams": _failed_params(operations, failed_index),
                "partialStepCount": len(resolved),
                "partialChanges": step_changes,
                "note": "副本上的局部变化，整批未通过、未正式生效",
            },
        )
        # 失败步之后的步骤**根本没跑** —— 明确标「未执行」。
        _record_not_executed(
            batch_id=batch_id, operations=operations, start_index=failed_index + 1
        )
        checks_performed, checks_skipped = _check_report(
            preview_context, reached=False
        )
        return TrialResult(
            ok=False,
            errors=errors,
            refs=dict(ctx.refs),
            batch_id=batch_id,
            structure=structure,
            facts=_batch_facts(
                batch_id=batch_id,
                structure=structure,
                changes=step_changes,
                truncation=_truncation_of(truncation_notes),
                scope="copy_only",
                unchanged_operations=_unchanged_operations(resolved),
                checks_performed=checks_performed,
                checks_skipped=checks_skipped,
            ),
        )

    # ---- 一个能力操作都没对上：这不算一次成功的修改 ----
    #
    # 实跑里模型有时用**旧的一步一意图格式**提交了组件内部的要求
    # （例如把「组内横向排列」写进 metricIntent）。旧格式映射不到
    # 任何能力操作 → 实际执行了 0 步 → 定义一个字都没变，试做却
    # 「通过」了 —— 用户看到的是「改了等于没改」，却查不出原因。
    # 这里明确拒绝，并把该走哪一类能力说清楚，让模型改正后再提交。
    if not resolved:
        errors.append(
            {
                "step": None,
                "op": "",
                "target": "",
                "constraint": "这次修改必须对应到至少一个能力操作",
                "reason": "no_mapped_operation",
                "message": (
                    "这次修改没有对应到任何能力操作，实际一步都没执行"
                    "（给的是旧的一步一意图格式，或操作名不在能力目录里），"
                    "草稿不会变。组件内部的字段 / 格式 / 排列要求"
                    "（重复区组内排列、矩阵与透视表的小数位与行列、图片与图例…）"
                    "要用**能力格式**提交：operations 里给 op + target + params，"
                    "能力名与参数见本轮下发的「能力总目录」。"
                ),
            }
        )
        structure = project_structure(working, affected_ids, before=before)
        _trace_step(
            index=None,
            op="",
            target={},
            ok=False,
            error=errors[-1],
            business=errors[-1],
            draft_changed=False,
            batch_id=batch_id,
            changes=step_changes,
            structure=structure,
            truncation=_truncation_of(truncation_notes),
            extra={
                "batchOutcome": "failed",
                "failureScope": "no_mapped_operation",
                "copyOnly": True,
                "appliedToDraft": False,
                "note": "没有对上任何能力操作，整批未通过、未正式生效",
            },
        )
        return TrialResult(
            ok=False,
            errors=errors,
            refs=dict(ctx.refs),
            batch_id=batch_id,
            structure=structure,
            facts=_batch_facts(
                batch_id=batch_id,
                structure=structure,
                changes=step_changes,
                truncation=_truncation_of(truncation_notes),
                scope="copy_only",
                unchanged_operations=_unchanged_operations(resolved),
                checks_performed=[],
                checks_skipped=[],
            ),
        )

    # ---- 核验最终定义 ----
    for region in working.regions or []:
        _validate_categorical(region, errors)
        _validate_chart_encoding(region, errors)
    payload = _validate_preview_payload(working, preview_context, errors)
    # 用户明确要求的**效果**核对（01 / 04）：全宽要求按副本上的最终位置
    # 核对；新增地图的预览必须与用户指定的模式一致。这些差异与其它试做
    # 错误同一形状，模型在同一轮里改正后再提交。
    check_full_width_outcome(
        working, before, operations, user_message or original_request, errors
    )
    _check_map_payload_effect(before, working, payload, errors)
    if errors:
        # 核验阶段失败：也是**业务事实**（确实没通过检查），不是框架状态。
        for item in errors:
            _attach_business(
                item,
                {
                    BUSINESS_OK_FIELD: False,
                    BUSINESS_REASON_FIELD: str(item.get("reason") or ""),
                    BUSINESS_MESSAGE_FIELD: str(item.get("message") or ""),
                },
            )
        # 也要进追踪（否则「预执行没通过」查不到是哪一步）。
        #
        # 这是**批次级**的失败（每一步都跑完了，是核验没过）：
        # 不对应某一步 → 步骤下标留空，**别把某一步说成失败**。
        structure = project_structure(working, affected_ids, before=before)
        _trace_step(
            index=None,
            op=str(errors[-1].get("op") or ""),
            target={"target": str(errors[-1].get("target") or "")},
            ok=False,
            error=errors[-1],
            business=errors[-1],
            draft_changed=False,
            batch_id=batch_id,
            changes=step_changes,
            structure=structure,
            truncation=_truncation_of(truncation_notes),
            extra={
                "batchOutcome": "failed",
                "failureScope": "batch_verification",
                "copyOnly": True,
                "appliedToDraft": False,
                "partialStepCount": len(resolved),
                "partialChanges": step_changes,
                "note": "副本上的局部变化，整批未通过、未正式生效",
            },
        )
        checks_performed, checks_skipped = _check_report(
            preview_context, reached=True
        )
        return TrialResult(
            ok=False,
            errors=errors,
            refs=dict(ctx.refs),
            batch_id=batch_id,
            structure=structure,
            facts=_batch_facts(
                batch_id=batch_id,
                structure=structure,
                changes=step_changes,
                truncation=_truncation_of(truncation_notes),
                scope="copy_only",
                unchanged_operations=_unchanged_operations(resolved),
                checks_performed=checks_performed,
                checks_skipped=checks_skipped,
            ),
        )

    _bump_revision(working)
    facts = _collect_facts(before, working, resolved, ctx.refs)
    structure = project_structure(working, affected_ids, before=before)
    checks_performed, checks_skipped = _check_report(preview_context, reached=True)
    facts.update(
        _batch_facts(
            batch_id=batch_id,
            structure=structure,
            changes=step_changes,
            truncation=_truncation_of(truncation_notes),
            scope="batch_result",
            unchanged_operations=_unchanged_operations(resolved),
            checks_performed=checks_performed,
            checks_skipped=checks_skipped,
        )
    )

    change_set = ChangeSet(
        baseDefinitionRevision=base_revision,
        changed=[
            ChangeSetEntry(
                regionId=item["regionId"],
                path=f"/regions/{item['regionId']}",
                before=None,
                after=next(
                    (
                        r
                        for r in working.regions or []
                        if str(r.get("id") or "") == item["regionId"]
                    ),
                    None,
                ),
                summary=f"新增「{item['title']}」",
            )
            for item in facts["added"]
        ]
        + [
            ChangeSetEntry(
                regionId=item["regionId"],
                path=f"/regions/{item['regionId']}",
                before=before_regions_of(before, item["regionId"]),
                after=None,
                summary=f"删除「{item['title']}」",
            )
            for item in facts["removed"]
        ]
        + [
            ChangeSetEntry(
                regionId=item["regionId"],
                path=f"/regions/{item['regionId']}/component",
                before=None,
                after=None,
                summary=f"修改「{item['title']}」的展示方式",
            )
            for item in facts["modified"]
        ],
        unchanged=[
            ChangeSetUnchanged(regionId=region_id, summary="未修改")
            for region_id in facts["unchangedRegionIds"]
        ],
        impact=[],
    )

    return TrialResult(
        ok=True,
        definition=working,
        change_set=change_set,
        facts=facts,
        refs=dict(ctx.refs),
        resolved_operations=resolved,
        batch_id=batch_id,
        structure=structure,
    )


def before_regions_of(definition: ReportDefinitionDraft, region_id: str) -> Any:
    for region in definition.regions or []:
        if str(region.get("id") or "") == region_id:
            return copy.deepcopy(region)
    return None


_CHART_KIND_CN = {
    "PIE": "饼图",
    "DONUT": "环形图",
    "BAR": "柱状图",
    "STACKED_BAR": "堆叠柱状图",
    "LINE": "折线图",
    "AREA": "面积图",
    "SCATTER": "散点图",
    "HEATMAP": "热力图",
}


def _span_phrase(span: int, canvas: int) -> str:
    """跨列数的人话：占满一行 / 半行 / 占 N 列。"""
    if canvas and span >= canvas:
        return "占满一行"
    if canvas and span * 2 == canvas:
        return f"占 {span} 列（半行）"
    return f"占 {span} 列"


#: 新增区块的组件类型 → 人话（确认卡「新增」要说清是什么）。
_ADDED_COMPONENT_CN: dict[str, str] = {
    "TABLE": "表格",
    "METRIC_CARD": "指标卡",
    "METRIC_GROUP": "多指标组",
    "TEXT": "文本卡片",
    "DATA_QUALITY": "数据质量卡",
    "ANALYSIS": "分析说明卡",
    "MAP": "地图",
    "GANTT": "甘特图",
    "DIAGRAM": "关系图",
    "PLUGIN": "插件卡",
    "IMAGE": "图片",
    "LEGEND": "图例",
    "REPEATER": "重复区",
    "TIMELINE": "时间线",
    "MATRIX": "矩阵",
    "PIVOT_TABLE": "透视表",
}


def _added_component_desc(item: dict[str, Any]) -> str:
    """新增区块的类型说明（地图带模式：分区着色 / 点位）。"""
    component_type = str(item.get("componentType") or "").upper()
    if component_type == "MAP":
        mode = str(item.get("mapMode") or "").upper()
        mode_cn = {"CHOROPLETH": "分区着色", "POINT": "点位"}.get(mode, "")
        return "地图" + (f"（{mode_cn}）" if mode_cn else "")
    if component_type == "CHART":
        return _CHART_KIND_CN.get(str(item.get("chartKind") or "").upper(), "图表")
    return _ADDED_COMPONENT_CN.get(component_type, "")


def _placement_change_phrase(item: dict[str, Any], canvas: int) -> str:
    """布局前后差异 → 「从占 4 列改为占满一行」（02 整改 1）。"""
    after = item.get("afterPlacement") or {}
    before = item.get("beforePlacement") or {}
    try:
        after_span = int(after.get("columnSpan") or 1)
        before_span = int(before.get("columnSpan") or 1)
    except (TypeError, ValueError):
        after_span, before_span = 1, 1
    if before.get("type") == "GRID" and after.get("type") == "GRID":
        return f"从{_span_phrase(before_span, canvas)}改为{_span_phrase(after_span, canvas)}"
    return f"改为{_span_phrase(after_span, canvas)}"


def _modified_change_phrase(item: dict[str, Any], canvas: int) -> str:
    """一条修改的实际差异（02：每项都说清从什么改成什么）。"""
    title = str(item.get("title") or "")
    phrases: list[str] = []
    # 改名
    before_name = str(item.get("beforeName") or "")
    after_name = str(item.get("afterName") or "")
    if before_name and after_name:
        phrases.append(f"「{before_name}」改名为「{after_name}」")
        title = after_name
    # 布局
    if item.get("afterPlacement") is not None and item.get("beforePlacement") is not None:
        phrases.append(f"「{title}」{_placement_change_phrase(item, canvas)}")
    # 图表类型
    before_kind = _CHART_KIND_CN.get(str(item.get("beforeChartKind") or ""), "")
    after_kind = _CHART_KIND_CN.get(str(item.get("afterChartKind") or ""), "")
    if before_kind and after_kind and before_kind != after_kind:
        phrases.append(f"「{title}」从{before_kind}改成{after_kind}")
    # 多指标组排列（列出实际显示名称，并说明排成了什么样）
    arrangement = item.get("afterArrangement")
    labels = item.get("afterMetricLabels") or []
    if isinstance(arrangement, dict) and arrangement and labels:
        names = "、".join(f"「{label}」" for label in labels)
        try:
            columns = int(arrangement.get("columns") or 0)
        except (TypeError, ValueError):
            columns = 0
        direction = str(arrangement.get("direction") or "").upper()
        mode = str(arrangement.get("mode") or "").upper()
        if len(labels) > 1 and (
            (columns and columns >= len(labels))
            or (mode == "FLOW" and direction != "VERTICAL")
            or direction == "HORIZONTAL"
        ):
            phrases.append(f"{names}排成一行")
        else:
            phrases.append(f"{names}的排列改为重新排布")
    # 指标项增减
    if "afterMetricCount" in item:
        phrases.append(
            f"「{title}」的指标项从 {item.get('beforeMetricCount', 0)} 项"
            f"改为 {item.get('afterMetricCount', 0)} 项"
        )
    # 地图配置（模式 / 底图 / 数值字段）
    _MAP_LABELS = {
        "mapMode": ("地图模式", {"POINT": "点位图", "CHOROPLETH": "分区着色"}),
        "mapAssetRef": ("底图", {}),
        "mapValueField": ("着色数值字段", {}),
    }
    for key, (label, value_names) in _MAP_LABELS.items():
        after_value = str(item.get(f"after{key[0].upper()}{key[1:]}") or "")
        before_value = str(item.get(f"before{key[0].upper()}{key[1:]}") or "")
        if not after_value:
            continue
        after_display = value_names.get(after_value.upper(), after_value)
        before_display = value_names.get(before_value.upper(), before_value) or "（无）"
        phrases.append(f"「{title}」的{label}从 {before_display} 改为 {after_display}")
    # 分区色阶（05：方案 2 = 渐变色阶，高值偏暖要说出来）。
    after_colors = item.get("afterValueColors") or []
    if len(after_colors) >= 2:
        phrases.append(f"「{title}」的分区色阶更新为 {_color_ramp_phrase(after_colors)}")
    if not phrases:
        phrases.append(f"调整「{title}」的展示")
    return "，".join(phrases)


def _color_ramp_phrase(colors: list[Any]) -> str:
    """色阶清单 → 方向人话（浅→深 / 深→浅）。"""
    def _luminance(hex_color: str) -> float:
        text = str(hex_color).strip().lstrip("#")
        if len(text) == 3:
            text = "".join(ch * 2 for ch in text)
        try:
            r = int(text[0:2], 16) / 255
            g = int(text[2:4], 16) / 255
            b = int(text[4:6], 16) / 255
        except (ValueError, IndexError):
            return 0.5
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    first = _luminance(str(colors[0]))
    last = _luminance(str(colors[-1]))
    if last < first:
        return f"{len(colors)} 级渐变（数值越高颜色越深）"
    if last > first:
        return f"{len(colors)} 级渐变（数值越高颜色越浅）"
    return f"{len(colors)} 级渐变"


def summarize_facts(facts: dict[str, Any], *, confirmed: bool = False) -> str:
    """依据实际差异生成**简短**确认文字（02：说清每项从什么改成什么）。

    规则：只说实际发生的事；有几处就说几处；位置只有在真的替换原位时
    才说。``confirmed=False``（待确认候选）用**计划口吻**（「将把…」）；
    ``confirmed=True``（确认落库成功后）用**完成口吻**（「已把…」）——
    「已生效」只能出现在确认保存成功之后。
    """
    verb = "已把" if confirmed else "将把"
    added = facts.get("added") or []
    removed = facts.get("removed") or []
    modified = facts.get("modified") or []
    canvas = int(facts.get("canvasColumns") or 12)
    lines: list[str] = []

    if added and removed:
        removed_titles = "、".join(f"「{item['title']}」" for item in removed)
        lines.append(f"将把{removed_titles}替换为 {len(added)} 张图：" if not confirmed
                     else f"已把{removed_titles}替换为 {len(added)} 张图：")
        for item in added:
            detail = ""
            if item.get("statistic"):
                detail = f"（{item['statistic']}）"
            kind = _CHART_KIND_CN.get(str(item.get("chartKind") or ""), "")
            suffix = f"，{kind}" if kind else ""
            lines.append(f"- {item['title']}：{detail}{suffix}")
    elif added:
        lines.append(("已新增" if confirmed else "将新增") + f" {len(added)} 个区块：")
        for item in added:
            # 02：新增也要说清「是什么」—— 组件类型的人话（地图带模式）。
            kind_desc = _added_component_desc(item)
            lines.append(f"- {item['title']}{('：' + kind_desc) if kind_desc else ''}")
    elif removed:
        titles = "、".join(f"「{item['title']}」" for item in removed)
        lines.append(("已删除 " if confirmed else "将删除 ") + titles)

    if modified:
        for item in modified:
            lines.append(f"{verb}{_modified_change_phrase(item, canvas)}。")

    # 定义级（报表默认 / 参数）的改动：不在卡片里，但**确实改了口径**。
    # 不列出来的话，确认文字会说成「没有实际改动」—— 那是假话。
    for item in facts.get("definitionChanges") or []:
        summary = str((item or {}).get("summary") or "").strip()
        if summary:
            lines.append(summary)

    if not lines:
        lines.append("本次修改没有改变区块内容。")

    if facts.get("replacedInPlace"):
        lines.append("放在原位置，其他内容不变。")
    return "\n".join(lines)
