"""submit_edit_plan：提交模板编辑计划（终结工具，节点 5.5）。

终结工具：调用即代表本轮结论已定。
产出由确定性层消费：仍要走一遍 grounded 校验 → TemplateEditEngine.apply，
模型只产候选计划，不直接改草稿。

**能力格式的计划会先整批试做**（2026-11-04 需求）：

* 操作清单里任意一步带 ``op`` → 走**能力目录**的隔离试做：
  在**服务端权威草稿的副本**上整批执行 + 核验；
* 试做失败 → 返回**具体错误**（哪一步、哪个目标、哪条约束、为什么），
  **不写本轮最终提交槽** —— 同一个 Agent 可以在剩余预算里修正再试；
* 试做通过 → 登记**已检查候选**，才写提交槽。

操作清单本身就是「这一件事」的全部事实：再次提交（追加 / 更正 / 撤销）就是
给一份新的完整清单。清单落在服务端会话快照的**修改事项**里，试做失败也保留。
"""
from __future__ import annotations

import logging
from typing import Any

from app.schemas.agent import AgentState
from app.tools.base import EDIT_PLAN_STATES, ToolCategory
from app.tools.context import ToolScope, current_tool_context
from app.tools.schemas import EditPlanPayload
from app.tools.submission import record_submission


logger = logging.getLogger(__name__)

NAME = "submit_edit_plan"
#: 说明的**静态**部分（流程与提交方式）。
_DESCRIPTION_BASE = (
    "提交对当前草稿的编辑计划，这是本轮的最终结论。**只收 operations 清单**："
    "每一项形如 "
    '{"op": "<能力名>", "target": {"regionId" 或 "ref"}, "params": {...}},'
    "服务端会先在草稿副本上**整批试做**；"
    "新增区块时在 params.ref 里起一个引用名，后续步骤用 target.ref 指它；"
    "试做失败会返回**具体错误**（哪一步、哪个目标、哪条约束、为什么，"
    "外加字段路径、收到的类型、要求的类型、该填在哪、最小结构示例），"
    "请按反馈改好 operations 后**再次调用本工具**，不要换别的出口；"
    "试做通过才形成待确认候选。"
    "**提交前必须先用 browse_edit_capabilities 展开分支、读要用的操作的"
    "参数契约** —— 没展开过的操作会被拒收；旧格式（intent/operation）"
    "已停止受理，混入旧步骤整批拒绝。"
    "needsClarification 为 true 时说明还缺参数并给出 clarificationQuestion。"
    "用户表达含糊（比如'改好看点'）时，把候选解释放进 options 让用户选，"
    "不要自己替用户决定。"
)


def _contract_description() -> str:
    """包装能力的那一段说明 —— **从共享契约生成**。

    包装能力（它的载荷里装的是别的操作）不是这里手写的名单：
    契约认出来的每一个包装能力都会在这里说明「子操作填在哪」，
    能力总目录里也是同一份。
    """
    try:
        from app.services.edit_capabilities.contract import build_contract

        contract = build_contract()
    except Exception:  # noqa: BLE001 — 说明文本不该让工具不可用
        return ""
    lines: list[str] = []
    for package in contract.packages:
        members = "、".join(item.op for item in package.members)
        lines.append(
            f"**包装能力 {package.op}**：它的 params.{package.payload_field} 是**非空列表**，"
            f'{{"op": "<操作名>", "params": {{...}}}}；'
            f"允许的 op：{members}。"
            "这些 op **不能**直接作为 operations 的顶层项 —— "
            f"顶层项是 {package.op} 自己，"
            f"它的子操作写在 params.{package.payload_field} 里。"
        )
    if not lines:
        return ""
    return "包装能力（子操作要放在它的 params 里，不要放在顶层）：" + "".join(lines)


def __getattr__(name: str) -> str:
    """``DESCRIPTION`` 按需生成（能力名 / 操作名不手写）。"""
    if name == "DESCRIPTION":
        return f"{_DESCRIPTION_BASE}{_contract_description()}"
    raise AttributeError(name)


PARAMETERS = EditPlanPayload.model_json_schema()
#: ``operations`` 这一项的说明：**顶层能力**与**包装能力内部的操作**不是一回事。
_PARAM_OPERATIONS_DESCRIPTION = (
    "能力格式的操作清单：每一项形如 "
    '{"op": "<能力名>", "target": {"regionId" 或 "ref"}, "params": {...}}。'
    "**包装能力**（子操作要放在它 params 里的列表字段中）不能把子操作直接写成本列表的顶层项 —— "
    "见本轮能力总目录里每项能力的「提交位置」。"
)
if isinstance(PARAMETERS.get("properties"), dict):
    operations_spec = PARAMETERS["properties"].get("operations")
    if isinstance(operations_spec, dict):
        operations_spec["description"] = _PARAM_OPERATIONS_DESCRIPTION
CATEGORY = ToolCategory.TERMINAL
IS_READ_ONLY = False
# 交编辑计划的节点：待确认和编辑中。
# 这两个节点的允许转移里都有 USER_EDITING_TEMPLATE，所以结论落得下去。
APPLICABLE_STATES = EDIT_PLAN_STATES
# 修改和局部追问都保持编辑上下文。
CONCLUSION_STATES = (AgentState.USER_EDITING_TEMPLATE.value,)


def _current_user_message() -> str:
    """用户**这一轮**的原话（工具上下文里带着它）。

    模型不一定传 ``originalRequest``，但服务端本来就知道用户说了什么 ——
    「用户要的那件事」只能拿**这一轮的原话**去核对。
    """
    ctx = current_tool_context()
    if ctx is None:
        return ""
    return str((ctx.extra or {}).get("userMessage") or "")


def _check_intent(
    steps: list[dict[str, Any]], user_text: str
) -> list[dict[str, Any]]:
    """核对「用户要的那件事」有没有被**必填参数**承载。

    规则只有一份（``edit_capabilities.intent_requirements``）：这里与试做层
    用的是同一张表，不各写一份关键词清单。
    """
    from app.services.edit_capabilities.intent_requirements import (
        check_intent_requirements,
    )

    # 提交层**不知道当前状态**：只核对「参数必须在场」的要求
    #（arrangement / newName）。精度类要求由试做层核对 ——
    # 它才知道「已经是两位小数」这件事（「保持两位小数」不该被拦）。
    return check_intent_requirements(steps, user_text, kinds=("presence",))


def _legacy_operation_has_content(payload: EditPlanPayload) -> bool:
    """旧格式的 ``operation`` 里**有没有任何可执行的内容**。

    实测（第三批主链第 17 步f）：模型提交了
    ``{"intent": "CHANGE_VISUALIZATION", "operation": {}, "operations": []}``
    —— 既没有能力格式的操作项，旧格式的 ``operation`` 也是空的。这种载荷
    **没有任何要改的东西**：把它当成「旧格式」收下，候选卡照样画出来，
    用户点「接受修改」才炸成一句「该区域的数据形态不支持此展示方式」
    （现场实证第 17 步f），用户和模型都看不出到底缺什么。

    这里在**提交**这一层就明确拒绝，并把「要改什么」说清楚，让模型在
    同一轮里改好再来一次 —— 候选卡不该画一个接受就会炸的方案。
    """
    operation = getattr(payload, "operation", None)
    if operation is None:
        return False
    data = (
        operation.model_dump(mode="json")
        if hasattr(operation, "model_dump")
        else dict(operation)
    )
    for value in data.values():
        if value is None:
            continue
        if isinstance(value, bool):
            if value:
                return True
            continue
        if isinstance(value, (int, float)):
            if value:
                return True
            continue
        if isinstance(value, str):
            if value.strip():
                return True
            continue
        if isinstance(value, (list, dict)):
            if value:
                return True
    return False


#: ``params`` 里**目标形状**的键（模型把操作目标写进 params 时的那些）。
_TARGET_SHAPED_KEYS = ("regionId", "ref", "region", "id", "target", "targetRef")


def _looks_like_target(value: Any) -> bool:
    """这个值是不是**目标**（而不是别的参数）。

    判据：是一个对象，且至少有一个目标键。
    """
    if not isinstance(value, dict) or not value:
        return False
    return any(key in value for key in _TARGET_SHAPED_KEYS)


def _capability_declares_target(op: str) -> bool:
    """这项能力**自己**有没有 ``target`` 参数。

    有 → ``params.target`` 是它自己的参数，不能挪走；
    没有 → ``params.target`` 只可能是模型把**操作目标**写错了地方。
    """
    from app.services.edit_capabilities.base import get_capability

    capability = get_capability(op)
    schema = getattr(capability, "params_schema", None) if capability else None
    fields = getattr(schema, "model_fields", None)
    if not isinstance(fields, dict):
        return False
    return "target" in fields


def _capability_steps(payload: EditPlanPayload) -> list[dict[str, Any]]:
    """从载荷里取出能力格式的操作项（``op`` 非空的那些）。"""
    steps: list[dict[str, Any]] = []
    for step in payload.operations or []:
        op = str(getattr(step, "op", "") or "").strip()
        if not op:
            continue
        target = getattr(step, "target", None)
        # 目标归一化由 ``EditOperationTarget`` 的别名键校验器做
        # （``{"target": "region_x"}`` → ``regionId``），这里取归一后的值。
        if isinstance(target, dict):
            target_dict = {
                "regionId": str(target.get("regionId") or ""),
                "ref": str(target.get("ref") or ""),
            }
        elif target is not None:
            target_dict = {
                "regionId": str(getattr(target, "regionId", "") or ""),
                "ref": str(getattr(target, "ref", "") or ""),
            }
        else:
            target_dict = {"regionId": "", "ref": ""}
        params = dict(getattr(step, "params", {}) or {})
        # **操作目标写错位置**（现场实证，第三批主链第 7 步）：
        # 模型把 ``{"regionId": "...", "confidence": 0.86}`` 放进
        # ``params.target``（甚至 ``params.rule.target``），而顶层
        # ``target`` 空着。
        #
        # 后果不是「目标缺失」这么轻：目标被当成**样式作用范围**去校验，
        # 报一句「作用范围 {...} 不合法」，模型完全看不懂自己写错了什么。
        #
        # 这里做**无损**归一：目标形状的对象提到**操作目标**这一层，
        # 原处删掉。只有当这项能力**自己没有** ``target`` 参数时才挪 ——
        # 有的话那是它自己的参数，挪走就是改语义。
        if (
            not target_dict.get("regionId")
            and not target_dict.get("ref")
            and _looks_like_target(params.get("target"))
            and not _capability_declares_target(op)
        ):
            hoisted = dict(params.pop("target"))
            region_id = str(
                hoisted.get("regionId")
                or hoisted.get("region")
                or hoisted.get("id")
                or ""
            ).strip()
            if not region_id and isinstance(hoisted.get("target"), (str, dict)):
                nested = hoisted.get("target")
                region_id = (
                    str(nested).strip()
                    if isinstance(nested, str)
                    else str((nested or {}).get("regionId") or "").strip()
                )
            ref = str(hoisted.get("ref") or hoisted.get("targetRef") or "").strip()
            if region_id:
                target_dict = {"regionId": region_id, "ref": ref}
            elif ref:
                target_dict = {"regionId": "", "ref": ref}
        steps.append(
            {
                "op": op,
                "target": target_dict,
                "params": params,
                "summary": str(getattr(step, "summary", "") or ""),
            }
        )
    return steps


def _apply_filled_targets(
    payload_operations: list[dict[str, Any]] | None,
    capability_steps: list[dict[str, Any]],
) -> None:
    """把**补好的目标**写回载荷里的操作项（就地改）。

    **为什么必须写回**：这份载荷会原样变成**候选**（``editPlan`` /
    ``operations``），而用户点「接受修改」时服务端重放的就是它。
    试做用的是补过目标的清单，候选里存的却是没补的 —— 两者不一致，
    就会出现「试做通过、接受时报『这一步没有给出目标』」（缺陷 D8）。

    对齐按**能力步骤**的次序：载荷里可能混着旧格式的步骤（没有 ``op``），
    试做只执行能力步骤，所以不能直接按下标一一对应。
    """
    if not payload_operations:
        return
    cursor = 0
    for raw_op in payload_operations:
        if not isinstance(raw_op, dict):
            continue
        if not str(raw_op.get("op") or "").strip():
            continue
        if cursor >= len(capability_steps):
            break
        filled = capability_steps[cursor] or {}
        cursor += 1
        target = filled.get("target")
        if not isinstance(target, dict):
            continue
        region_id = str(target.get("regionId") or "").strip()
        ref = str(target.get("ref") or "").strip()
        if not region_id and not ref:
            continue
        current = raw_op.get("target")
        current_region = ""
        current_ref = ""
        if isinstance(current, dict):
            current_region = str(current.get("regionId") or "").strip()
            current_ref = str(current.get("ref") or "").strip()
        if current_region or current_ref:
            # 载荷里本来就写对了目标 → 不动（不覆盖模型写的）。
            continue
        raw_op["target"] = {"regionId": region_id, "ref": ref}


def _check_browsed_branches(validated) -> str | None:
    """核对提交的操作都属于**本轮已展开**的分支（20261123 重构 04工具.md）。

    模型必须先用 ``browse_edit_capabilities`` 展开分支、看懂用法与参数，
    才能提交对应操作。这条核对防止模型从记忆里塞回完整目录时代写过的
    操作名（提示词瘦身之后它手里没有目录了）。

    - 顶层操作：必须**看过它的参数契约**（叶子级展开记录）。
    - ``SET_PRESENTATION`` 的子操作：看过分支清单（``SET_PRESENTATION:<子操作>``）
      或叶子契约（子操作名本身）都算 —— 子操作的参数随分支展开下发。
    """
    from app.tools.browse_edit_capabilities_tool import browsed_operations

    browsed = set(browsed_operations())
    if not browsed:
        return (
            "还没有展开能力树：先调用 browse_edit_capabilities 查看操作分组，"
            "选中分支、看具体操作的参数契约，再用 submit_edit_plan 提交。"
        )
    missing: list[str] = []
    wrapper_browsed = "SET_PRESENTATION" in browsed
    for step in validated.operations or []:
        op = str(getattr(step, "op", "") or "").strip().upper()
        if not op:
            continue
        if op == "SET_PRESENTATION":
            if not wrapper_browsed:
                missing.append(op)
            params = getattr(step, "params", {}) or {}
            for sub in (params.get("operations") or []):
                sub_op = str((sub or {}).get("op") or "").strip().upper()
                if sub_op and sub_op not in browsed and f"SET_PRESENTATION:{sub_op}" not in browsed:
                    missing.append(f"SET_PRESENTATION/{sub_op}")
            continue
        if op not in browsed:
            missing.append(op)
    if not missing:
        return None
    return (
        "以下操作还没有通过 browse_edit_capabilities 展开（看不到它们的参数契约，"
        "不能提交）：" + "、".join(sorted(set(missing)))
        + "。先展开对应分支、读具体操作的参数说明，再提交。"
    )


#: 变化路径 → 人话（步骤摘要只说「改了哪张卡片的什么」）。
_STEP_CHANGE_LABELS: tuple[tuple[str, str], ...] = (
    ("/layout/placement", "位置与尺寸"),
    ("/style", "样式"),
    ("/component", "展示方式"),
    ("/format", "数值格式"),
    ("/name", "名称"),
)

#: 没有变化路径可读的操作 → 按操作类型 + 区块名给一句人话。
_STEP_OP_LABELS: dict[str, str] = {
    "ADD_SECTION": "新增区块「{title}」",
    "DELETE_SECTION": "删除区块「{title}」",
    "RENAME_SECTION": "改区块「{title}」的名称",
    "SET_PRESENTATION": "调整「{title}」",
}


#: 图表类型的中文说法（新增图表的步骤摘要带一句类型）。
_STEP_CHART_KIND_CN: dict[str, str] = {
    "PIE": "饼图",
    "DONUT": "环形图",
    "BAR": "柱状图",
    "STACKED_BAR": "堆叠柱状图",
    "LINE": "折线图",
    "AREA": "面积图",
}


def _step_summary_of(resolved: dict[str, Any]) -> str:
    """一步试做结果 → 一句**用户可读**的话（不带回执与内部 ID）。"""
    title = str((resolved or {}).get("title") or "").strip()
    aspects: list[str] = []
    for change in (resolved or {}).get("changes") or []:
        if not isinstance(change, dict):
            continue
        path = str(change.get("path") or "")
        for marker, label in _STEP_CHANGE_LABELS:
            if marker in path and label not in aspects:
                aspects.append(label)
    if not aspects:
        op = str((resolved or {}).get("op") or "").strip().upper()
        template = _STEP_OP_LABELS.get(op)
        if template and title:
            summary = template.format(title=title)
            if op == "ADD_SECTION":
                kind = _STEP_CHART_KIND_CN.get(
                    str((resolved or {}).get("chartKind") or "").upper(), ""
                )
                if kind:
                    summary += f"（{kind}）"
            return summary
        return ""
    if not title:
        return "调整" + "、".join(aspects)
    return f"调整「{title}」的" + "、".join(aspects)


def _fill_step_summaries(
    operations: list[dict[str, Any]], resolved_operations: list[dict[str, Any]]
) -> None:
    """给每一步补一句**人能读懂**的话（就地改）。

    **不再搬运执行回执**（20261130 第二次手动验收 02）：回执里的
    「已应用一批展示操作」、内部 ID 与字段名只进 Debug Trace。步骤摘要
    按**试做解析出的前后变化**写「改了哪张卡片的什么」；候选级的
    ``changeSummary`` 才是逐条「从什么改成什么」的确认文案。
    """
    cursor = 0
    for step in operations:
        if not str(step.get("op") or "").strip():
            continue
        if cursor >= len(resolved_operations):
            break
        resolved = resolved_operations[cursor] or {}
        cursor += 1
        summary = _step_summary_of(resolved if isinstance(resolved, dict) else {})
        if summary:
            step["summary"] = summary


def _trace_submit(
    *,
    stage: str,
    name: str,
    params: dict,
    result: dict,
    status: str = "ok",
    error_category: str = "",
    phase: str = "",
    batch_id: str = "",
    checks: dict[str, str] | None = None,
    candidate_registered: bool | None = None,
    applied: bool | None = None,
    changes: list[dict[str, Any]] | None = None,
    structure: dict[str, Any] | None = None,
    truncation: dict[str, Any] | None = None,
    step_index: int | None = None,
    business_reason: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    """写一条追踪事件（**失败不影响主流程**）。

    既有参数形态**不变**；新增的都是**关键字**参数（透传冻结契约里的
    一等字段：批次 / 三类检查 / 候选登记 / 前后变化 / 结构投影）。
    """
    try:
        from app.services import edit_trace_service

        edit_trace_service.record(
            stage,
            name=name,
            params=params,
            result=result,
            status=status,
            errorCategory=error_category,
            phase=phase,
            batchId=batch_id,
            checks=dict(checks or {}),
            candidateRegistered=candidate_registered,
            applied=applied,
            changes=list(changes or []),
            structure=dict(structure or {}),
            truncation=dict(truncation or {}),
            stepIndex=step_index,
            businessReason=business_reason,
            # 裁剪过就**标出来**（不把「截断了」写成「完整内容」）。
            truncated=bool((truncation or {}).get("changes")),
            extra=dict(extra or {}),
        )
    except Exception:  # noqa: BLE001
        pass


def _bind_real_ids(item: dict[str, Any]) -> tuple[str, str]:
    """把**真实存在**的修改事项 / 候选计划标识绑到本轮追踪上。

    * ``itemId``：来自 ``new_item()`` / ``load_edit_item()`` —— 真实存在；
    * ``planId``：事项里**真有**候选计划标识时才绑（没有就空着 ——
      **不提前造候选 id**，也不从别的请求借）。

    返回 ``(item_id, plan_id)``。
    """
    item_id = str((item or {}).get("itemId") or "")
    plan_id = str((item or {}).get("candidatePlanId") or "")
    try:
        from app.services import edit_trace_service

        edit_trace_service.set_ids(item_id=item_id, plan_id=plan_id)
    except Exception:  # noqa: BLE001 — 绑定失败不该掀翻提交
        pass
    return item_id, plan_id


def _checks(business: str) -> dict[str, str]:
    """三类检查状态（分开记，不混成一句「已生效」）。

    * 业务：试做通过 = ``pass``，失败 = ``fail``，没跑 = ``not_run``；
    * 持久化：事务在**请求层**，工具层**没跑** → ``not_run``；
    * 效果核对：本轮**没有**效果核对行为 → ``not_run``（不推断）。
    """
    try:
        from app.services import edit_trace_service

        return {
            "business": business,
            "persistence": edit_trace_service.PERSIST_NOT_RUN,
            "effect": edit_trace_service.EFFECT_NOT_RUN,
        }
    except Exception:  # noqa: BLE001
        return {"business": business, "persistence": "not_run", "effect": "not_run"}


#: 这些能力是「在**已有**区块上改」，目标不能空。
#: ``ADD_SECTION`` 是**新建**区块 —— 目标本来就空，不参与补目标。
_TARGET_REQUIRED_OPS = frozenset({
    "SET_METRIC_ITEM",
    "SET_METRIC_GROUP",
    "SET_TEXT_CONTENT",
    "SET_TABLE_COLUMNS",
    "SET_TABLE_DISPLAY",
    "SET_TABLE_SUMMARIES",
    "SET_CHART_KIND",
    "SET_CHART_ENCODINGS",
    "SET_CHART_AXES",
    "SET_CHART_LEGEND",
    "SET_CHART_TOOLTIP",
    "SET_CHART_REFERENCE_LINES",
    "SET_DISPLAY",
    "SET_CATEGORY_DATA",
    "SET_PRESENTATION",
    "SET_DATA_BINDING",
    # 第三批：条件样式 / 条件显示 / 展示策略 / 质量展示项。
    "SET_CONDITIONAL_STYLE",
    "REMOVE_CONDITIONAL_STYLE",
    "CLEAR_CONDITIONAL_STYLES",
    "SET_VISIBILITY",
    "SET_RENDER_POLICY",
    "SET_DATA_QUALITY_FIELDS",
    "DELETE_SECTION",
    "DELETE_METRIC",
    "RENAME_SECTION",
    "SET_FORMAT",
    "SET_PAGE",
    "MOVE_REGION",
    "DELETE_REGION",
    "HIDE_REGION",
    "SHOW_REGION",
    "SET_PLACEMENT",
    "SET_STYLE",
    "SET_METADATA",
    "UNGROUP",
    "COPY_REGION",
    "ADD_METRIC",
})


def _fill_missing_targets(
    steps: list[dict[str, Any]],
    *,
    definition: Any,
    user_message: str,
) -> list[dict[str, Any]]:
    """目标没写对时，按**用户原话里点名的区块**补上（唯一命中才补）。

    模型有时会把目标写成 ``{"target": ""}`` —— 目标键名不对、值也空。
    这时候试做会报「找不到要改的卡片」，用户只能重说一遍。

    这里用**用户自己的话**补：原话里出现的**区块名**（草稿里真实存在的
    那些）**唯一命中**时才补 —— 命中多个说明用户指的是好几块，不猜。

    这不是「按标题猜目标」：区块名是用户原话里**点名**的，且唯一命中。
    """
    text = str(user_message or "").strip()
    if not text or definition is None:
        return steps
    regions = list(getattr(definition, "regions", None) or [])
    if not regions:
        return steps
    names = {
        str(region.get("name") or "").strip(): str(region.get("id") or "").strip()
        for region in regions
        if isinstance(region, dict)
    }
    names = {name: rid for name, rid in names.items() if name and rid}
    if not names:
        return steps
    matched = [
        (name, rid) for name, rid in names.items() if name and name in text
    ]
    if len(matched) != 1:
        return steps
    region_id = matched[0][1]
    out: list[dict[str, Any]] = []
    for step in steps:
        op = str(step.get("op") or "").strip()
        target = dict(step.get("target") or {})
        if (
            op in _TARGET_REQUIRED_OPS
            and not str(target.get("regionId") or "").strip()
            and not str(target.get("ref") or "").strip()
        ):
            target["regionId"] = region_id
            step = {**step, "target": target}
        out.append(step)
    return out


def run(
    isTemplateEdit: bool = True,
    intent: str = "UNKNOWN",
    target: dict[str, Any] | None = None,
    operation: dict[str, Any] | None = None,
    confidence: float = 0.0,
    needsClarification: bool = False,
    clarificationQuestion: str = "",
    operations: list[dict[str, Any]] | None = None,
    summary: str = "",
    options: list[dict[str, Any]] | None = None,
    reply: str = "",
    originalRequest: str = "",
    # 下面两个字段**在工具的 JSON Schema 里声明了**（``EditPlanPayload``
    # 继承自 ``EditPlan``）—— 模型照着填是合规的。
    #
    # 但它们都是**服务端自己算**的东西：生效组合快照由服务端按当前草稿
    # 取（规则路径就是 ``_current_combination(definition)``），证据由服务端
    # 落。按模型说的用会让「生效组合变了」误报（旧组合 / 臆造组合）。
    #
    # 现场实证：模型带上 ``baseCombination`` 调用本工具 → ``run()`` 直接抛
    # ``TypeError: run() got an unexpected keyword argument 'baseCombination'``，
    # **整轮修改全废**（用户只看到一句「没能把修改提交成待确认候选」，
    # 草稿一个字没改）。所以这里**收下但不用**。
    baseCombination: dict[str, Any] | None = None,
    editFacts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from pydantic import ValidationError

    raw_payload = {
        "isTemplateEdit": isTemplateEdit,
        "intent": intent,
        "target": target or {},
        "operation": operation or {},
        "confidence": confidence,
        "needsClarification": needsClarification,
        "clarificationQuestion": clarificationQuestion,
        "operations": operations or [],
        "summary": summary,
        "options": options or [],
        "reply": reply,
        "originalRequest": originalRequest,
    }
    try:
        validated = EditPlanPayload.model_validate(raw_payload)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in exc.errors()
        )
        # 参数不合法：**结构就不合法**，没到试做那一步。
        _trace_submit(
            stage="submit",
            name=NAME,
            params={"format": "capability", "intent": str(intent or "")},
            result={"accepted": False, "reason": "params_invalid"},
            status="error",
            error_category="params_invalid",
            phase="plan",
            checks=_checks("not_run"),
        )
        return {"accepted": False, "error": f"载荷不合法：{details}"}
    except Exception as exc:  # noqa: BLE001
        _trace_submit(
            stage="submit",
            name=NAME,
            params={"format": "capability", "intent": str(intent or "")},
            result={"accepted": False, "reason": "params_invalid"},
            status="error",
            error_category="params_invalid",
            phase="plan",
            checks=_checks("not_run"),
        )
        return {"accepted": False, "error": f"载荷不合法：{exc}"}

    capability_steps = _capability_steps(validated)
    legacy_step_count = sum(
        1
        for step in (validated.operations or [])
        if not str(getattr(step, "op", "") or "").strip()
    )

    # ---- 格式统一（20261123 重构 05 §3）----
    #
    # 新任务**只收** ``operations``（op + target + params）：
    # * 混入旧步骤（一部分有 op、一部分没有）→ **整批拒绝**；
    # * 纯旧格式（intent/operation，没有 op）→ 拒绝并指路；
    #   共享主题保存由服务端规则流程单独处理，模型不再提交它。
    if capability_steps and legacy_step_count:
        message = (
            f"这份清单里混了 {legacy_step_count} 个旧格式步骤（没有 op 字段）。"
            "operations 里**每一步都必须是 {op, target, params}**；"
            "把旧步骤改写成对应的能力操作后，重新提交完整清单。"
        )
        _trace_submit(
            stage="submit",
            name=NAME,
            params={"format": "mixed", "steps": len(capability_steps),
                    "legacySteps": legacy_step_count},
            result={"accepted": False, "reason": "mixed_format_rejected"},
            status="error",
            error_category="format_rejected",
            phase="plan",
            checks=_checks("not_run"),
        )
        return {"accepted": False, "error": message}
    if not capability_steps:
        if _legacy_operation_has_content(validated) or str(
            getattr(validated, "intent", "") or ""
        ).strip() not in {"", "UNKNOWN"}:
            message = (
                "旧格式（intent/operation）已停止受理：请改用 operations 清单，"
                "每步 {op, target, params}。要浏览可用操作用 "
                "browse_edit_capabilities。共享主题保存由服务端流程单独确认，"
                "不要在这里提交。"
            )
            _trace_submit(
                stage="submit",
                name=NAME,
                params={"format": "legacy", "intent": str(validated.intent or "")},
                result={"accepted": False, "reason": "legacy_format_rejected"},
                status="error",
                error_category="format_rejected",
                phase="plan",
                checks=_checks("not_run"),
            )
            return {"accepted": False, "error": message}
        # **空计划**：既没有能力格式的操作项，也没有任何要改的内容。
        #
        # 收下它没有好处：候选卡照样画出来，用户点「确认修改」才炸成一句
        # 领域内看不懂的话（现场实证：第三批主链第 17 步f）。
        #
        # 这里**当场拒绝并说清楚要什么**，模型在**同一轮**里改好再来一次。
        #
        # **两种情况不算「什么都没说」**（照旧收下）：
        # * ``needsClarification=true`` —— 只是追问；
        # * 给了 ``options`` —— 让用户选（选项本身就是待办内容）。
        if not validated.needsClarification and not (validated.options or []):
            message = (
                "这次提交没有给出任何要改的内容：operations 为空。请先用 "
                "browse_edit_capabilities 找到要用的操作，再在 operations 里"
                "给出至少一项（op + target + params）；如果只是想追问，请把 "
                "needsClarification 设为 true 并写清 clarificationQuestion；"
                "如果是想让用户选，请给出 options。"
            )
            _trace_submit(
                stage="submit",
                name=NAME,
                params={"format": "capability", "intent": str(validated.intent or "")},
                result={"accepted": False, "reason": "empty_plan"},
                status="error",
                error_category="empty_plan",
                phase="plan",
                checks=_checks("not_run"),
            )
            return {"accepted": False, "error": message}
        # 只是追问 / 让用户选：原样收下（不产生可执行清单）。
        record_submission(NAME, validated.model_dump(mode="json"))
        _trace_submit(
            stage="submit",
            name=NAME,
            params={"format": "clarification", "intent": str(validated.intent or "")},
            result={"accepted": True, "trial": False},
            phase="plan",
        )
        return {"accepted": True, "tool": NAME}

    # ---- 分支核对：操作必须属于本轮已展开的分支 ----
    branch_error = _check_browsed_branches(validated)
    if branch_error is not None:
        _trace_submit(
            stage="submit",
            name=NAME,
            params={"format": "capability", "steps": len(capability_steps)},
            result={"accepted": False, "reason": "branch_not_browsed"},
            status="error",
            error_category="branch_not_browsed",
            phase="plan",
            checks=_checks("fail"),
        )
        return {"accepted": False, "error": branch_error}

    # ---- 前置核对：用户要的那件事有没有被**必填参数**承载 ----
    trigger_text = _current_user_message() or str(originalRequest or "")
    intent_errors = _check_intent(capability_steps, trigger_text)
    if intent_errors:
        _trace_submit(
            stage="submit",
            name=NAME,
            params={"format": "capability", "steps": len(capability_steps)},
            result={"accepted": False, "reason": "intent_param_missing"},
            status="error",
            error_category="intent_param_missing",
            phase="plan",
            checks=_checks("fail"),
        )
        return {
            "accepted": False,
            "error": " ".join(
                str(item.get("message") or "") for item in intent_errors
            ),
            "errors": intent_errors,
            "hint": (
                "按上面的具体错误改正 operations，然后再次调用 submit_edit_plan。"
                "草稿与正式数据都没有变化。"
            ),
        }


    # ---- 能力格式：先整批试做 ----
    from app.services.edit_item_service import (
        DraftReadError,
        load_authoritative_definition,
        load_edit_item,
        load_preview_context,
        new_item,
        read_bound_draft,
        save_edit_item,
    )
    from app.services.edit_trial_service import run_trial, summarize_facts

    scope = None
    ctx = current_tool_context()
    if ctx is not None:
        scope = ToolScope(
            project_id=ctx.project_id,
            subject_ref=ctx.subject_ref,
            subject_id=ctx.subject_id,
        )
    try:
        # **统一读取**（会话绑定草稿时以工作区为权威）：试做、目标补全、
        # 候选全部基于这一份；绑定但读不到 → 明确失败，不落任何东西。
        bound = read_bound_draft()
        definition, source = (
            (bound.definition, "workspace") if bound is not None
            else load_authoritative_definition(
                fallback=ctx.definition if ctx is not None else None
            )
        )
    except DraftReadError as exc:
        _trace_submit(
            stage="submit",
            name=NAME,
            params={"format": "capability", "steps": len(capability_steps)},
            result={"accepted": False, "draftId": exc.draft_id},
            status="error",
            error_category="draft_unreadable",
            phase="plan",
            checks=_checks("not_run"),
        )
        return {
            "accepted": False,
            "error": str(exc),
            "hint": "草稿读不到时不能继续修改；请先恢复或重新生成报表草稿。",
        }
    if definition is None:
        _trace_submit(
            stage="submit",
            name=NAME,
            params={"format": "capability", "steps": len(capability_steps)},
            result={"accepted": False},
            status="error",
            error_category="tool_error",
            phase="plan",
            checks=_checks("not_run"),
        )
        return {
            "accepted": False,
            "error": "服务端没有读到当前草稿，无法试做；草稿没有变化。",
        }

    item = load_edit_item()
    # 原要求优先用模型传的 ``originalRequest``；模型没传时用**用户这一轮
    # 的原话**兜底 —— 服务端在工具上下文里带着它，不能让归档记录丢掉
    # 最关键的那句话。
    user_message = ""
    ctx_now = current_tool_context()
    if ctx_now is not None:
        user_message = str((ctx_now.extra or {}).get("userMessage") or "")
    original_text = originalRequest or user_message
    if item is None:
        item = new_item(
            original_request=original_text,
            base_revision=int((definition.metadata or {}).get("revision") or 0),
        )
    elif original_text and not item.get("originalRequest"):
        # 事项已存在但**原话还空着** → 补上。
        # 只在空值时补：补充同一事项时不得覆盖原要求。
        item["originalRequest"] = original_text
    # **试做的草稿身份**（统一读取，验收：版本与候选确认共用链路）：
    # 试做实际用的 draftId / 工作区版本 / 内容指纹，在试做**之前**记进
    # 事项，随已校验的操作清单一路带到候选登记 / 纠正 / 接受 —— 之后
    # **不再重读**工作区来盖版本（旧代码在试做后才读当前版本写进候选，
    # 会给基于旧草稿的计划盖上新版本）。试做之后工作区若变了，接受时
    # 按冲突处理，不重绑到最新版本。
    item["draftIdentity"] = (
        {
            "draftId": bound.draft_id,
            "workspaceRevision": int(bound.revision),
            "basisFingerprint": bound.basis_fingerprint,
        }
        if bound is not None
        else None
    )
    # 这一件事的操作清单：**每次提交都以本次为准**（追加 / 更正 / 撤销
    # 都是「给一份新的完整清单」）。
    #
    # **在补目标之后**才写：这份清单就是**用户点「接受修改」时要重放的
    # 那一份**，写进去的必须和试做用的那一份**完全一致**。
    #
    # 现场实证（第三批主链第 7 步 / 缺陷 D8）：补目标只补到了试做用的
    # 临时清单，候选里存的仍是**空目标** —— 试做通过、候选卡画出来，
    # 用户一点「接受修改」，服务端重放那份空目标的清单，报一句
    # 「这一步没有给出目标」，整条链断在最后一步。
    item["operations"] = capability_steps
    # **真实存在的 id 立刻绑定**（``new_item`` / ``load_edit_item`` 给的）：
    # 不提前造候选 id，也不从别的请求借。
    item_id, plan_id = _bind_real_ids(item)

    capability_steps = _fill_missing_targets(
        capability_steps, definition=definition, user_message=original_text
    )
    # 补完的目标**回写**到这一件事的清单（上面写的是补之前的版本）。
    item["operations"] = capability_steps

    trial = run_trial(
        definition=definition,
        operations=capability_steps,
        scope=scope,
        preview_context=load_preview_context(definition),
        original_request=original_text,
        # **用户这一轮的原话**：核对「用户要的那件事」有没有被必填参数
        # 承载（组内横向排列、复制件新名字…）。拿不到就用事项的原要求。
        user_message=user_message or original_text,
    )
    if not trial.ok:
        # 试做失败：**不写提交槽**，错误退回同一个 ReAct 循环。
        # 清单与上下文**保留**（下一轮补充或纠正接着用）。
        item["status"] = "drafting"
        item["lastErrors"] = trial.errors
        save_edit_item(item)
        _trace_submit(
            stage="trial",
            name=NAME,
            params={"format": "capability", "steps": len(capability_steps)},
            result={
                "ok": False,
                "errorCount": len(trial.errors or []),
                "firstError": (trial.errors or [{}])[0] if trial.errors else {},
            },
            status="error",
            error_category="trial_failed",
            phase="trial",
            batch_id=trial.batch_id,
            checks=_checks("fail"),
            # 试做没过 → 候选**没有**登记（不是「提交槽写成功了」）。
            candidate_registered=False,
            applied=False,
            changes=list(trial.facts.get("presentationChanges") or []),
            structure=dict(trial.structure or {}),
            truncation=dict(trial.facts.get("truncation") or {}),
            extra={
                "batchOutcome": "failed",
                "copyOnly": True,
                "appliedToDraft": False,
                "itemId": item_id,
                "planId": plan_id,
                "note": "副本上的局部变化，整批未通过、未正式生效",
                # 失败原因**原文**进追踪：不记就查不出模型到底写错了什么。
                "trialErrors": list(trial.errors or []),
            },
        )
        return {
            "accepted": False,
            "error": trial.error_message,
            "errors": trial.errors,
            "hint": (
                "按上面的具体错误改正 operations，然后再次调用 submit_edit_plan。"
                "草稿与正式数据都没有变化。"
            ),
        }

    facts = trial.facts
    facts["summary"] = summarize_facts(facts)
    # 这一件事的**主目标**在整件事里保持稳定：纠正 / 补充之后仍然指向
    # 同一处（用户最初点名的那块），不因为改了操作清单就漂走。
    existing_ids = {
        str(region.get("id") or "") for region in definition.regions or []
    }
    primary = str(facts.get("primaryTargetRegionId") or "")
    item_primary = str((item.get("facts") or {}).get("primaryTargetRegionId") or "")
    if primary and primary not in existing_ids:
        primary = ""
    if not primary and item_primary:
        primary = item_primary
    facts["primaryTargetRegionId"] = primary
    item["status"] = "checked"
    item["resolvedOperations"] = trial.resolved_operations
    item["refs"] = trial.refs
    item["facts"] = facts
    # 候选**真的登记成功**才算登记成功：``save_edit_item`` 抛了就记 False
    # （工具提交槽写成功**不能**代替持久化成功）。异常照旧往上抛 ——
    # 返回语义不变。
    try:
        save_edit_item(item)
    except Exception as exc:  # noqa: BLE001 — 记事实，异常照旧往上抛
        _trace_submit(
            stage="candidate",
            name=NAME,
            params={"format": "capability"},
            result={
                "registered": False,
                "reason": "candidate_save_failed",
                "errorType": type(exc).__name__,
            },
            status="error",
            error_category="tool_error",
            phase="candidate",
            batch_id=trial.batch_id,
            checks=_checks("pass"),
            candidate_registered=False,
            applied=False,
            business_reason="candidate_save_failed",
            extra={"itemId": item_id, "planId": plan_id},
        )
        raise
    candidate_registered = True

    payload = validated.model_dump(mode="json")
    payload["editFacts"] = facts
    payload["summary"] = facts["summary"]
    payload["confidence"] = max(float(validated.confidence or 0.0), 0.9)
    payload["needsClarification"] = False
    if primary:
        payload["target"] = {**(payload.get("target") or {}), "regionId": primary}
    _fill_step_summaries(payload.get("operations") or [], trial.resolved_operations)
    # 试做用的目标**回写**到载荷：候选（= 用户接受时重放的那份）必须
    # 和试做用的那一份**完全一致**（缺陷 D8）。
    _apply_filled_targets(payload.get("operations"), capability_steps)
    record_submission(NAME, payload)
    # 提交**结构合法**（过了载荷校验 + 试做校验），这一轮真的写进了提交槽。
    _trace_submit(
        stage="submit",
        name=NAME,
        params={"format": "capability", "steps": len(capability_steps)},
        result={"accepted": True, "checked": True, "trial": True},
        phase="plan",
        batch_id=trial.batch_id,
        checks=_checks("pass"),
    )
    _trace_submit(
        stage="trial",
        name=NAME,
        params={"format": "capability", "steps": len(capability_steps)},
        result={"ok": True, "resolved": len(trial.resolved_operations or [])},
        phase="trial",
        batch_id=trial.batch_id,
        checks=_checks("pass"),
        applied=False,
        changes=list(facts.get("presentationChanges") or []),
        structure=dict(trial.structure or {}),
        truncation=dict(facts.get("truncation") or {}),
    )
    _trace_submit(
        stage="candidate",
        name=NAME,
        params={"format": "capability"},
        result={
            "registered": True,
            "primaryTargetRegionId": primary,
            "summary": facts["summary"],
        },
        phase="candidate",
        batch_id=trial.batch_id,
        checks=_checks("pass"),
        # 候选**真的登记了**（``save_edit_item`` 成功）。
        candidate_registered=candidate_registered,
        applied=False,
        changes=list(facts.get("presentationChanges") or []),
        structure=dict(trial.structure or {}),
        truncation=dict(facts.get("truncation") or {}),
        extra={"itemId": item_id, "planId": plan_id},
    )
    return {
        "accepted": True,
        "tool": NAME,
        "checked": True,
        "summary": facts["summary"],
        "resolvedOperations": [
            {
                "op": resolved["op"],
                "regionId": resolved["regionId"],
                "title": resolved["title"],
                "chartKind": resolved["chartKind"],
            }
            for resolved in trial.resolved_operations
        ],
    }
