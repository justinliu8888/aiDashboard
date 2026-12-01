"""会话与项目管理接口。

会话 id 由后端生成（sessionId），一条对话从建到删永不改变；
conversationId 仍是一次请求线程，停止生成时会换新，两者不要混用。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.schemas.feedback import FeedbackTarget
from app.schemas.session import (
    CreateSessionRequest,
    CreateWorkspaceRequest,
    SessionDetail,
    SessionListResponse,
    SessionMessage,
    SessionSummary,
    UpdateSessionRequest,
    UpdateWorkspaceRequest,
    WorkspaceItem,
)

from app.services.plan_version_service import plan_version_service
from app.services.preview_service import (
    PARAMETER_VALUES_KEY,
    PreviewContextError,
    build_report_preview_payload,
    resolve_preview_context,
)
from app.services.session_service import resolve_placeholders, session_service
from app.services.simulated_data_service import SimulatedDataError
from app.storage.models import MessageRecord, SessionRecord, WorkspaceRecord


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["sessions"])


def _to_summary(record: SessionRecord) -> SessionSummary:
    return SessionSummary(
        sessionId=record.id,
        title=record.title,
        state=record.state,
        workspaceId=record.workspaceId,
        messageCount=record.messageCount,
        createdAt=record.createdAt,
        updatedAt=record.updatedAt,
    )


def _to_message(record: MessageRecord) -> SessionMessage:
    # 评价目标（20261104 反馈功能）：助手消息的 payload 里带着这一轮登记的
    # 目标。**可选字段** —— 老消息没有就是 None（明确不支持反馈，
    # 不按最新回复补绑）。
    feedback_target = None
    payload = record.payload
    if isinstance(payload, dict):
        raw = payload.get("feedbackTarget")
        if isinstance(raw, dict) and raw.get("id"):
            feedback_target = FeedbackTarget(
                id=str(raw.get("id")),
                kind=str(raw.get("kind") or ""),
                createdAt=str(raw.get("createdAt") or ""),
                available=bool(raw.get("available", True)),
            )
    return SessionMessage(
        seq=record.seq,
        role=record.role,
        content=record.content,
        payload=payload,
        createdAt=record.createdAt,
        feedbackTarget=feedback_target,
    )


def _to_workspace(record: WorkspaceRecord) -> WorkspaceItem:
    return WorkspaceItem(
        id=record.id,
        name=record.name,
        description=record.description,
        subjectRef=record.subjectRef,
        subjectId=record.subjectId,
        sessionCount=record.sessionCount,
        createdAt=record.createdAt,
        updatedAt=record.updatedAt,
    )


# ---------- 会话 ----------


@router.post("/sessions", response_model=SessionSummary)
def create_session(payload: CreateSessionRequest) -> SessionSummary:
    """新建会话：只铸 id，不建库行。

    库行在第一轮对话成功完成后随消息一起创建，
    这样侧边栏不会堆积「点开是空的」的会话条目。
    """
    session_id = session_service.new_session_id()
    return SessionSummary(
        sessionId=session_id,
        title=payload.title or "新对话",
        state="ANALYZING",
        workspaceId=payload.workspaceId,
        messageCount=0,
    )


@router.get("/sessions", response_model=SessionListResponse)
def list_sessions(
    workspaceId: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> SessionListResponse:
    records, total = session_service.repository.list_sessions(
        workspaceId=workspaceId, keyword=q, limit=limit, offset=offset
    )
    return SessionListResponse(
        items=[_to_summary(record) for record in records], total=total
    )


def _with_report_preview_payload(
    record: SessionRecord, snapshot: dict[str, Any] | None
) -> dict[str, Any] | None:
    """恢复会话时**重新生成**示意载荷，临时挂在 ``snapshot`` 上。

    ADR 0004 的存储边界：模拟业务数据只在响应与内存里，**不落盘**。
    所以恢复时按「定义 + 冻结的时间窗」重新生成一遍（确定性种子：
    同一定义 + 同一窗口 → 数字完全一致），返回给前端；这一份
    **不写回持久化快照**。

    - 快照里已有 ``previewContext`` → 原样复用（同一定义版本跨天、刷新、
      重启都复用同一份，数字不跳）；
    - 历史会话没有上下文 → 用会话**已有的创建时间**只读推导一份，
      **不自动确认、不迁移、不写回**；
    - 没有有效定义 → 不返回无关的示意。
    - 生成失败 → **不伪造载荷、不给空壳卡片**，但**原因要看得见**：
      挂在这次响应的 ``snapshot.error`` 上（``code`` + ``message``，
      与聊天响应的 ``error`` 同一套口径），否则刷新页面后右侧是空的，
      用户只看到一片空白，不知道发生了什么。
    """
    if not isinstance(snapshot, dict):
        return snapshot
    definition = snapshot.get("definition")
    if not isinstance(definition, dict) or not definition.get("regions"):
        # 没有有效定义就不返回无关示意（也不凭空造一份上下文）。
        return snapshot
    plan = snapshot.get("reportPlan") if isinstance(snapshot.get("reportPlan"), dict) else None
    existing = snapshot.get("previewContext")
    try:
        if isinstance(existing, dict):
            context = resolve_preview_context(
                definition, plan=plan, existing=existing
            )
        else:
            # 历史会话没有上下文：按**已有的创建时间**只读推导。用创建时间
            # 而不是「此刻」—— 它是稳定的，推导出的时间窗跨天、跨重启都一样，
            # 数字不会因为刷新一次就跳。
            context = resolve_preview_context(
                definition,
                plan=plan,
                existing=None,
                anchor_time=_session_anchor(record.createdAt),
            )
        payload = build_report_preview_payload(definition, context, plan=plan)
    except (SimulatedDataError, PreviewContextError) as exc:
        code = str(getattr(exc, "code", "") or "REPORT_PREVIEW_PAYLOAD_FAILED")
        # 异常原文不进日志（#61）：这条异常的消息里带着时间窗/粒度等
        # 载荷字段的值（可能含用户数据）—— 只留错误码、原因类型与调用栈。
        logger.warning(
            "[sessions] 恢复会话时示意载荷生成失败 code=%s errorType=%s",
            code,
            type(exc).__name__,
            exc_info=(type(exc), None, exc.__traceback__),
        )
        # 失败原因随这次响应回去（响应级，不落库）：用户刷新后仍看得见
        # 「为什么右侧是空的」，而不是只剩一片空白。
        #
        # 消息取**人话**（异常自带的 message，不带错误码前缀）：错误码单独
        # 放在 ``code`` 里给机器看，消息是给人看的。
        reason = str(getattr(exc, "message", "") or exc)
        failed = dict(snapshot)
        failed["error"] = {
            "code": code,
            "message": f"示意数据没有生成出来：{reason}",
        }
        return failed
    result = dict(snapshot)
    result["reportPreviewPayload"] = payload
    return result


def _session_anchor(created_at: str) -> datetime | None:
    """会话创建时间（读不出来就 None → 按「此刻」处理）。"""
    if not created_at:
        return None
    try:
        return datetime.fromisoformat(created_at)
    except ValueError:
        return None


@router.get("/sessions/{session_id}", response_model=SessionDetail)
def get_session(session_id: str) -> SessionDetail:
    # 恢复会话时带上**这一版一版的方案版本序列**（契约表 §4.1.2）。
    #
    # 以前方案是「整份覆盖」写进会话的：旧版正文只残留在历史消息的响应
    # 载荷里，既查不到也还原不回来。前端要的「底部追加最新方案」「旧卡片
    # 留原地当历史」「刷新后按真实保存顺序还原」都靠这条序列。
    #
    # 序列按**真实保存顺序**（``sequence``）排，不按时间戳排 —— 时间戳只到
    # 秒，两版可能同秒。
    #
    # 老会话没有版本历史时，读取层按**实际存储**恢复当前那一版并标
    # ``recovered``；**不伪造**过去的版本（不会凭空多出「第 1 版、第 2 版」）。
    #
    # 这一份是**读时组装**的：版本记录本来就在自己的表里，不往会话快照
    # 里再抄一份（抄了就会有两份可能对不上的真相）。
    try:
        plan_versions = plan_version_service.list_versions(session_id)
    except Exception:  # noqa: BLE001
        # 读不出来不能把整个会话读挂：版本序列读不到只是「没有历史卡片」，
        # 别的内容（草稿、当前方案、消息）照常返回。
        logger.warning("[sessions] 读方案版本序列失败 sessionId=%s", session_id)
        plan_versions = None

    record = session_service.repository.get_session(session_id)
    if record is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    messages = session_service.repository.list_messages(session_id)
    snapshot = dict(record.snapshot) if record.snapshot else None
    # 待确认计划独立成列。执行计划和授权范围只留在服务端，
    # 会话恢复只需要展示字段。
    pending_plan = _public_pending_plan(record.pendingEditPlan)
    if snapshot and isinstance(snapshot.get("pendingPlan"), dict):
        # 老会话的计划还留在 snapshot 里，兼容读一次。
        pending_plan = pending_plan or _public_pending_plan(snapshot["pendingPlan"])
        snapshot.pop("pendingPlan", None)
    if snapshot and isinstance(snapshot.get("definition"), dict):
        # 老会话的快照里可能还留着 {{roomName}} 之类占位符，
        # 返回前解析一次，恢复出来的标题就是成品文本。
        snapshot = dict(snapshot)
        snapshot["definition"] = resolve_placeholders(snapshot["definition"])
    snapshot = _with_report_preview_payload(record, snapshot)
    # 模板态的试运行结果**不落库**（ADR 0004：模拟业务数据只存在于响应与内存），
    # 读会话时按**内存里**的运行结果挂回响应 —— 响应里可以有模拟数据，
    # 持久化快照里不行。非模板态的既有链路原样保留库里那份。
    snapshot = session_service.restore_trial_preview_payload(snapshot)
    # 旧「请选择下一步操作」菜单在草稿就绪会话上已作废（20261123 重构
    # 05 §1：统一编辑状态）—— 读取层直接**不给**：刷新恢复时不再把
    # 旧下拉画成可操作状态。真正的修改确认卡与方案确认卡按原样恢复。
    pending_choice = record.pendingChoice
    if (
        isinstance(pending_choice, dict)
        and isinstance(pending_choice.get("question"), dict)
        and str(pending_choice["question"].get("id") or "") == "template_edit_confirm"
        and isinstance(snapshot, dict)
        and snapshot.get("designPhase") == "DRAFT_READY"
    ):
        pending_choice = None
    if plan_versions is not None:
        # 版本序列挂在响应里（读时组装，不落库）。
        if snapshot is None:
            snapshot = {"planVersions": plan_versions}
        else:
            snapshot = dict(snapshot)
            snapshot["planVersions"] = plan_versions
    # 排队中的修改要求（20261123 重构 01）：随快照一起给前端 ——
    # 刷新后能看到「还有几条在排队」，当前卡处理完后逐条接着处理。
    if isinstance(snapshot, dict) and isinstance(snapshot.get("queuedEditRequests"), list):
        snapshot = dict(snapshot)
    return SessionDetail(
        sessionId=record.id,
        title=record.title,
        state=record.state,
        workspaceId=record.workspaceId,
        designSessionId=record.designSessionId,
        reportDefinitionId=record.reportDefinitionId,
        previewRunId=record.previewRunId,
        messageCount=record.messageCount,
        snapshot=snapshot,
        pendingChoice=pending_choice,
        pendingEditPlan=pending_plan,
        messages=[_to_message(message) for message in messages],
        createdAt=record.createdAt,
        updatedAt=record.updatedAt,
    )


def _public_pending_plan(plan: Any) -> dict[str, Any] | None:
    """裁掉内部字段，只回传前端要展示的部分。"""
    if not isinstance(plan, dict):
        return None
    return {
        key: plan[key]
        for key in (
            "planId", "draftRevision", "targetRegionId",
            "operations", "summary", "createdAt",
            # 统一修改确认卡（20261123 重构 05）：改哪儿 / 怎么改。
            "targetLabel", "changeSummary", "planFormat",
            # **草稿身份**（版本与候选确认共用链路）：页面拿它与当前
            # 工作区身份 / 版本比对，判断这张卡还能不能确认。
            "draftId", "workspaceRevision", "basisFingerprint",
        )
        if key in plan
    }


@router.patch("/sessions/{session_id}", response_model=SessionSummary)
def update_session(session_id: str, payload: UpdateSessionRequest) -> SessionSummary:
    record = session_service.repository.update_session(
        session_id, title=payload.title, workspaceId=payload.workspaceId
    )
    if record is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return _to_summary(record)


# --------------------------------------------------------------------------
# 会话级**运行参数**应用（第五批 P01）
# --------------------------------------------------------------------------
#
# 参数面板的「应用」**不是一次修改**：它只改「本次查看所用的运行参数」。
#
# 草稿对象还没建出来的时候（报表刚生成、还没保存），面板也得能用 ——
# 这时候运行值跟着**会话快照的预览上下文**走
# （``previewContext.parameterValues``），载荷按新值重算。
#
# 保存成草稿之后，面板走 ``POST /api/drafts/{id}/parameters/apply``：
# 那条路径把运行值写进草稿对象（权威副本），会话上下文只是同步。
# 两条路径**校验与语义完全一致**，前端按「有没有草稿对象」选一条。


class SessionParameterApplyRequest(BaseModel):
    """会话级参数面板「应用」请求。

    字段与草稿级那条一致：``values`` 是面板上的取值，
    ``regionId`` 说明是哪个面板发的，``applyMode`` 说明是点「应用」
    还是变化后自动应用，``requestId`` 是前端递增的请求序号
    （迟到响应靠它丢弃）。
    """

    values: dict[str, Any] = Field(default_factory=dict)
    regionId: str | None = None
    applyMode: str | None = None
    requestId: str | None = None


@router.post("/sessions/{session_id}/parameters/apply")
def apply_session_parameters(
    session_id: str, body: SessionParameterApplyRequest
) -> dict[str, Any]:
    """把面板上的取值变成**本次查看所用的运行参数**（草稿还没保存时用这条）。

    **服务端再校验一次**（前端禁用不算保护）：只读参数、越界取值、
    未登记的参数一律拒绝 —— 拒绝时**保留上一份完整结果**，
    页面可以继续操作、可以改对了重试。

    **不改模板默认值**、不进撤销历史、不推进版本号：
    它只是让**受影响区域按新值重新执行**。
    """
    from app.services.parameter_service import (
        ParameterError,
        normalize_applied_values,
        validate_applied_values,
    )

    try:
        snapshot = session_service.load_snapshot(session_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[sessions] 读取会话快照失败 sessionId=%s", session_id)
        raise HTTPException(status_code=500, detail="读取会话快照失败") from exc
    definition = snapshot.get("definition")
    if not isinstance(definition, dict) or not definition.get("regions"):
        raise HTTPException(
            status_code=409,
            detail="这份报表还没有生成定义，无法应用参数。",
        )
    try:
        # 提交值（只含用户显式改过的那些）与当前生效值（提交值 + 必填兜底）
        # 分开算：运行层存的是**提交值**，默认值是读时合并进来的。
        submitted = normalize_applied_values(definition, body.values or {})
        applied = validate_applied_values(definition, body.values or {})
    except ParameterError as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc

    plan = snapshot.get("reportPlan") if isinstance(snapshot.get("reportPlan"), dict) else None
    existing = (
        snapshot.get("previewContext")
        if isinstance(snapshot.get("previewContext"), dict)
        else None
    )
    try:
        context = resolve_preview_context(definition, plan=plan, existing=existing)
        context = dict(context)
        context[PARAMETER_VALUES_KEY] = dict(submitted)
        preview = build_report_preview_payload(definition, context, plan=plan)
    except (SimulatedDataError, PreviewContextError) as exc:
        logger.warning(
            "[sessions] 应用参数后重算载荷失败 sessionId=%s code=%s",
            session_id,
            str(getattr(exc, "code", "") or ""),
        )
        raise HTTPException(status_code=422, detail="按新取值重算载荷失败。") from exc

    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        ctx = current.get("previewContext")
        ctx = dict(ctx) if isinstance(ctx, dict) else {}
        ctx[PARAMETER_VALUES_KEY] = dict(submitted)
        return {**current, "previewContext": ctx}

    try:
        session_service.update_snapshot(session_id, mutate)
    except Exception as exc:  # noqa: BLE001 — 上下文同步失败不掀翻已成功的应用
        logger.warning(
            "[sessions] 运行参数写进预览上下文失败 sessionId=%s", session_id
        )
        raise HTTPException(status_code=500, detail="运行参数没有保存成功。") from exc

    return {
        "sessionId": session_id,
        "reportPreviewPayload": preview,
        "appliedParameters": applied,
        "parameterValues": submitted,
        "requestId": body.requestId or "",
    }


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: str) -> None:
    if not session_service.repository.delete_session(session_id):
        raise HTTPException(status_code=404, detail="会话不存在")


# ---------- 项目 ----------


@router.get("/workspaces", response_model=list[WorkspaceItem])
def list_workspaces() -> list[WorkspaceItem]:
    return [_to_workspace(record) for record in session_service.list_workspaces()]


@router.post("/workspaces", response_model=WorkspaceItem)
def create_workspace(payload: CreateWorkspaceRequest) -> WorkspaceItem:
    if not payload.name.strip():
        raise HTTPException(status_code=400, detail="项目名不能为空")
    record = session_service.create_workspace(
        name=payload.name.strip(),
        description=payload.description,
        subjectRef=payload.subjectRef,
        subjectId=payload.subjectId,
    )
    return _to_workspace(record)


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceItem)
def update_workspace(
    workspace_id: str, payload: UpdateWorkspaceRequest
) -> WorkspaceItem:
    record = session_service.update_workspace(
        workspace_id, name=payload.name, description=payload.description
    )
    if record is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return _to_workspace(record)


@router.delete("/workspaces/{workspace_id}", status_code=204)
def delete_workspace(workspace_id: str) -> None:
    if not session_service.delete_workspace(workspace_id):
        raise HTTPException(status_code=404, detail="项目不存在")
