"""第六批：导出任务接口。

**这些接口干什么**：

* ``POST  /api/export-tasks``              建一个导出任务（草稿 / 会话都行）；
* ``GET   /api/export-tasks``              列出这个对象的导出任务；
* ``GET   /api/export-tasks/{task_id}``    查任务状态；
* ``POST  /api/export-tasks/{task_id}/retry`` 重试（受控）；
* ``GET   /api/export-tasks/{task_id}/download`` 下载产物；
* ``GET   /api/export-capabilities``       逐格式能力矩阵（前端按它显示支持状态）。

**权限与归属**：下载**只按 taskId 取自己的产物** —— 不接受任意磁盘路径；
带了 ``draftId`` / ``sessionId`` 时还要**归属对得上**才放行。

**导出不改草稿**：不写定义、不进撤销历史、不推进版本号。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.services.draft_workspace import draft_workspace
from app.services.export_service import ExportError, get_export_service
from app.services.export_renderers import matrix_rows
from app.services.preview_service import (
    PARAMETER_VALUES_KEY,
    PreviewContextError,
    SimulatedDataError,
    build_report_preview_payload,
    resolve_preview_context,
)
from app.services.session_service import session_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["exports"])


class ExportTaskRequest(BaseModel):
    """建导出任务的请求。"""

    draftId: str = ""
    sessionId: str = ""
    format: str = Field(default="PDF")
    fileNameTemplate: str = ""
    includeHiddenRegions: bool | None = None
    unsupportedComponent: str | None = None
    pageOverride: dict[str, Any] | None = None


class ExportRetryRequest(BaseModel):
    draftId: str = ""
    sessionId: str = ""


# --------------------------------------------------------------------------
# 取数：草稿 / 会话两条路，都走**页面同一条**载荷管线
# --------------------------------------------------------------------------

def _load_source(
    draft_id: str, session_id: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """取（定义、载荷、预览上下文、元信息）。

    **和页面走同一条路**：``resolve_preview_context`` +
    ``build_report_preview_payload`` —— 导出与页面看到的是**同一份数据**。
    """
    definition: dict[str, Any] | None = None
    preview_context: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None
    runtime_parameters: dict[str, Any] = {}
    revision: Any = None
    report_name = ""
    resolved_draft_id = draft_id
    resolved_session_id = session_id

    if draft_id:
        state = draft_workspace.load_draft(draft_id)
        if state is None:
            raise ExportError("草稿不存在。", reason="draft_not_found")
        definition = state.definition if isinstance(state.definition, dict) else None
        runtime_parameters = dict(getattr(state, "runtimeParameters", {}) or {})
        revision = getattr(state, "revision", None)
        report_name = str(getattr(state, "name", "") or "")
        resolved_session_id = str(getattr(state, "sessionId", "") or resolved_session_id)
        # 草稿的窗口跟着**当初那条会话**的上下文走。
        if resolved_session_id:
            try:
                snapshot = session_service.load_snapshot(resolved_session_id)
            except Exception:  # noqa: BLE001 — 会话没了也能按定义自己解析窗口
                snapshot = {}
            existing = snapshot.get("previewContext")
            if isinstance(existing, dict):
                preview_context = existing
            plan = snapshot.get("reportPlan") if isinstance(snapshot.get("reportPlan"), dict) else None
    elif session_id:
        snapshot = session_service.load_snapshot(session_id)
        definition = snapshot.get("definition") if isinstance(snapshot.get("definition"), dict) else None
        existing = snapshot.get("previewContext")
        if isinstance(existing, dict):
            preview_context = existing
        plan = snapshot.get("reportPlan") if isinstance(snapshot.get("reportPlan"), dict) else None
        resolved_draft_id = str(snapshot.get("draftId") or "")
    else:
        raise ExportError(
            "要导出得先指定报表对象（draftId 或 sessionId）。",
            reason="target_required",
        )

    if not definition or not definition.get("regions"):
        raise ExportError("这份报表还没有生成定义，无法导出。", reason="definition_missing")

    try:
        context = resolve_preview_context(definition, plan=plan, existing=preview_context)
        context = dict(context)
        if runtime_parameters:
            context[PARAMETER_VALUES_KEY] = dict(runtime_parameters)
        payload = build_report_preview_payload(definition, context, plan=plan)
    except (SimulatedDataError, PreviewContextError) as exc:
        raise ExportError(
            f"这份报表当前的数据算不出来，导出没有开始：{exc}",
            reason="payload_failed",
        ) from exc

    meta = {
        "draftId": resolved_draft_id,
        "sessionId": resolved_session_id,
        "revision": revision,
        "reportName": report_name,
        "sourceMode": "simulated",
        "runtimeParameters": runtime_parameters,
    }
    return definition, payload, context, meta


def _make_loader(draft_id: str, session_id: str):
    def loader():
        return _load_source(draft_id, session_id)

    return loader


def _service():
    return get_export_service()


# --------------------------------------------------------------------------
# 路由
# --------------------------------------------------------------------------

@router.get("/export-capabilities")
def export_capabilities() -> dict[str, Any]:
    """逐格式能力矩阵 —— 前端按它显示「哪些格式能用、哪些组件会降级」。"""
    return {
        "formats": ["HTML", "PDF", "XLSX", "DOCX"],
        "matrix": matrix_rows(),
    }


class ExportPreviewRequest(BaseModel):
    """打印预览请求。"""

    draftId: str = ""
    sessionId: str = ""
    format: str = Field(default="PDF")


@router.post("/export-preview")
def export_preview(body: ExportPreviewRequest) -> dict[str, Any]:
    """**打印预览**：按当前默认打印版式分页，返回逐页预览。

    预览与 PDF 走**同一份分页结果**（``pagination_service``）—— 页码、
    续页表头、目录位置都一样。预览里**不含**聊天区、编辑按钮与候选卡。
    """
    from app.services.export_renderers.html_renderer import render_html_document
    from app.services.pagination_service import paginate
    from app.services.export_snapshot_service import snapshot_page_spec, visible_regions

    try:
        definition, payload, context, meta = _load_source(body.draftId, body.sessionId)
    except ExportError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc

    from app.services.export_snapshot_service import build_export_snapshot

    snapshot = build_export_snapshot(
        definition=definition,
        preview_payload=payload,
        preview_context=context,
        draft_id=meta.get("draftId") or "",
        session_id=meta.get("sessionId") or "",
        revision=meta.get("revision"),
        report_name=meta.get("reportName") or "",
        source_mode=meta.get("sourceMode") or "simulated",
        runtime_parameters=meta.get("runtimeParameters"),
    )
    # 打印预览用**报表默认版式**（不是某个输出档位的覆盖）。
    spec = snapshot_page_spec(snapshot, None)
    regions = visible_regions(snapshot, include_hidden=False)
    plan = paginate(snapshot, spec, regions=regions)
    html = render_html_document(
        plan, title=meta.get("reportName") or "报表", include_hidden=False
    )
    return {
        "html": html,
        "pageCount": len(plan.get("pages") or []),
        "pageSpec": plan.get("pageSpec"),
        "box": plan.get("box"),
        "toc": plan.get("toc"),
        "diagnostics": plan.get("diagnostics") or [],
        "snapshotId": snapshot.get("snapshotId"),
    }


@router.post("/export-tasks")
def create_export_task(body: ExportTaskRequest) -> dict[str, Any]:
    """建一个导出任务（**立即返回**，生成在后台跑）。"""
    fmt = body.format
    service = _service()
    # **同步校验目标**：没有报表对象就**当场**拒绝，不建一个注定失败的任务
    # （任务失败是「生成阶段」的事，不是「请求不合法」的事）。
    if not (body.draftId or body.sessionId):
        raise HTTPException(
            status_code=400,
            detail="要导出得先指定报表对象（draftId 或 sessionId）。",
        )
    try:
        task = service.create_task(
            draft_id=body.draftId,
            session_id=body.sessionId,
            fmt=body.format,
            file_name_template=body.fileNameTemplate,
            include_hidden_regions=body.includeHiddenRegions,
            unsupported_component=body.unsupportedComponent,
            page_override=body.pageOverride,
            loader=_make_loader(body.draftId, body.sessionId),
        )
    except ExportError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc
    return task


@router.get("/export-tasks")
def list_export_tasks(
    draftId: str = Query(default=""),
    sessionId: str = Query(default=""),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    """列出这个对象的导出任务（刷新后靠它恢复任务归属）。"""
    tasks = _service().list_tasks(draft_id=draftId, session_id=sessionId, limit=limit)
    return {"tasks": tasks}


@router.get("/export-tasks/{task_id}")
def get_export_task(task_id: str) -> dict[str, Any]:
    """查任务状态。"""
    task = _service().get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return task


@router.post("/export-tasks/{task_id}/retry")
def retry_export_task(task_id: str, body: ExportRetryRequest) -> dict[str, Any]:
    """重试一个失败的任务（**新任务**，旧记录保留可追溯）。"""
    service = _service()
    task = service.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    draft_id = body.draftId or str(task.get("draftId") or "")
    session_id = body.sessionId or str(task.get("sessionId") or "")
    try:
        return service.retry(
            task_id, loader=_make_loader(draft_id, session_id)
        )
    except ExportError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc


@router.get("/export-tasks/{task_id}/download")
def download_export_task(
    task_id: str,
    draftId: str = Query(default=""),
    sessionId: str = Query(default=""),
):
    """下载产物（**只按 taskId 取自己的文件**）。"""
    service = _service()
    task = service.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    if draftId and str(task.get("draftId") or "") != draftId:
        raise HTTPException(status_code=403, detail="这个任务不属于当前报表。")
    # 会话这一栏**只在任务自己记了会话时**才比。
    # 建任务时用草稿身份的任务，sessionId 本来就是空的（草稿对象是它的身份），
    # 这时再拿一个会话 id 来比会误判成「不属于当前会话」，把本人的文件也拦住。
    if sessionId and not draftId and str(task.get("sessionId") or "") != sessionId:
        raise HTTPException(status_code=403, detail="这个任务不属于当前会话。")
    if not draftId and not sessionId:
        raise HTTPException(status_code=403, detail="下载要带上报表身份（draftId 或 sessionId）。")
    try:
        path = service.artifact_path(task_id)
    except ExportError as exc:
        raise HTTPException(status_code=409, detail=exc.message) from exc
    file_name = service.file_name(task_id)
    media_type = service.media_type(task_id)
    return FileResponse(
        path,
        media_type=media_type,
        filename=file_name,
    )
