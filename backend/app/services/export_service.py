"""第六批：导出任务服务 —— 建任务、跑生成、给状态、给下载。

**任务生命周期**：``PENDING`` → ``RUNNING`` → ``SUCCEEDED`` / ``FAILED``。

**几条硬纪律**：

1. **冻结**：任务一建就绑定**当时的定义版本 + 运行参数 + 窗口**。
   之后继续编辑**不改写已生成的文件**；旧任务完成**不冒充**最新版本的结果。
2. **重复点击不失控**：同一对象 + 同一格式已有任务在跑 → **返回那个任务**，
   不再起第二个。
3. **失败不破坏草稿**：导出**不写草稿**（不进撤销历史、不推进版本号）。
4. **下载只认自己的任务**：下载接口只接 ``taskId``，文件路径由服务端
   自己解析 —— **不接受任意磁盘路径**，也不接受跨任务取文件。
5. **产物过期有说明**：产物保留时间与实际状态都写在任务记录里。

**产物落盘**：``backend/app/data/exports/``（随机文件名 + 元数据，
仿反馈截图的存盘范式）。任务记录落 ``tasks.json``（进程内也有一份）。
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.services.export_snapshot_service import (
    ExportSnapshotError,
    build_export_snapshot,
    normalize_outputs,
    snapshot_page_spec,
    visible_regions,
)
from app.services.export_renderers import check_components
from app.services.export_renderers.docx_renderer import render_docx
from app.services.export_renderers.html_renderer import render_html_document
from app.services.export_renderers.pdf_renderer import render_pdf
from app.services.export_renderers.xlsx_renderer import render_xlsx
from app.services.page_layout_service import (
    PageLayoutError,
    effective_page_spec,
    normalize_output_profile,
    render_file_name,
)
from app.services.pagination_service import PaginationError, paginate

#: 任务状态。
STATE_PENDING = "PENDING"
STATE_RUNNING = "RUNNING"
STATE_SUCCEEDED = "SUCCEEDED"
STATE_FAILED = "FAILED"

#: 产物保留时长（小时）。过期产物在下载时明确说明。
ARTIFACT_TTL_HOURS = 72

#: 格式 → (媒体类型, 扩展名)。
FORMAT_MEDIA: dict[str, tuple[str, str]] = {
    "PDF": ("application/pdf", ".pdf"),
    "XLSX": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    "HTML": ("text/html; charset=utf-8", ".html"),
    "DOCX": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
}


class ExportError(Exception):
    """导出失败（给用户看的原因 + 机器可读原因码）。"""

    def __init__(self, message: str, *, reason: str = "export_failed", detail: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.detail = detail


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _expires_at() -> str:
    return (datetime.now() + timedelta(hours=ARTIFACT_TTL_HOURS)).isoformat(timespec="seconds")


def _logical_date(preview_payload: Any) -> str:
    """本次统计日期（取数窗口的那一天）。

    文件名里的「统计日期」是**报表统计的那天**，不是导出那天 ——
    昨天出的报表，文件名就该写昨天。
    """
    context = preview_payload.get("previewContext") if isinstance(preview_payload, dict) else None
    if not isinstance(context, dict):
        return ""
    start = context.get("windowStart")
    if not start:
        return ""
    text = str(start)
    try:
        return datetime.fromisoformat(text).date().isoformat()
    except ValueError:
        # 带时区偏移的 ISO 串（``+08:00``）Python 3.11 以下也能解；
        # 解不了就取前 10 位日期。
        return text[:10] if len(text) >= 10 else ""


class ExportService:
    """导出任务服务（**进程内单例**）。"""

    def __init__(self, directory: Path) -> None:
        self._directory = Path(directory)
        self._directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._by_target: dict[str, str] = {}
        self._load_tasks()

    # -- 目录 ------------------------------------------------------------
    @property
    def directory(self) -> Path:
        return self._directory

    def _task_path(self, task_id: str) -> Path:
        safe = "".join(ch for ch in str(task_id) if ch.isalnum() or ch in "-_")
        if not safe:
            raise ExportError("任务编号不合法。", reason="invalid_task_id")
        return self._directory / f"{safe}.task.json"

    def _load_tasks(self) -> None:
        """读回上次留下的任务记录（**重启不丢归属**）。"""
        for path in sorted(self._directory.glob("*.task.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            task_id = str(data.get("taskId") or "")
            if not task_id:
                continue
            state = str(data.get("state") or "")
            if state in {STATE_PENDING, STATE_RUNNING}:
                # 服务重启时正在跑的任务已经断了 —— 说清楚，不假装成功。
                data["state"] = STATE_FAILED
                data["error"] = {
                    "reason": "service_restarted",
                    "message": "服务重启，生成中断。请重新发起导出。",
                }
                data["updatedAt"] = _now()
                self._write_task_file(data)
            self._tasks[task_id] = data
            target = str(data.get("targetKey") or "")
            if target and data.get("state") == STATE_RUNNING:
                self._by_target[target] = task_id

    def _write_task_file(self, task: dict[str, Any]) -> None:
        path = self._task_path(str(task.get("taskId") or ""))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    # -- 建任务 ----------------------------------------------------------
    def create_task(
        self,
        *,
        draft_id: str = "",
        session_id: str = "",
        fmt: str = "PDF",
        file_name_template: str = "",
        include_hidden_regions: bool | None = None,
        unsupported_component: str | None = None,
        page_override: dict[str, Any] | None = None,
        report_name: str = "",
        loader: Any = None,
    ) -> dict[str, Any]:
        """建一个导出任务。

        ``loader`` 是**取数回调**：``loader() -> (definition, preview_payload,
        preview_context, meta)``。它由路由层提供（草稿 / 会话两条路）。
        """
        fmt = str(fmt or "").strip().upper()
        if fmt not in FORMAT_MEDIA:
            raise ExportError(
                f"输出格式 {fmt!r} 不支持。", reason="unsupported_output_format"
            )
        target_key = f"{draft_id or session_id}|{fmt}"
        with self._lock:
            existing_id = self._by_target.get(target_key)
            if existing_id:
                existing = self._tasks.get(existing_id)
                if existing and existing.get("state") in {STATE_PENDING, STATE_RUNNING}:
                    # 重复点击 → 返回同一个任务，不起第二个。
                    return dict(existing)
            task_id = "exp_" + secrets.token_hex(10)
            task: dict[str, Any] = {
                "taskId": task_id,
                "state": STATE_PENDING,
                "format": fmt,
                "draftId": draft_id,
                "sessionId": session_id,
                "targetKey": target_key,
                "fileNameTemplate": file_name_template,
                "includeHiddenRegions": include_hidden_regions,
                "unsupportedComponent": unsupported_component,
                "pageOverride": page_override,
                "reportName": report_name,
                "createdAt": _now(),
                "updatedAt": _now(),
                "expiresAt": _expires_at(),
                "fileName": "",
                "storedName": "",
                "byteSize": 0,
                "error": None,
                "snapshot": None,
                "diagnostics": [],
            }
            self._tasks[task_id] = task
            self._by_target[target_key] = task_id
            self._write_task_file(task)

        thread = threading.Thread(
            target=self._run_task,
            args=(task_id, loader),
            name=f"export-{task_id}",
            daemon=True,
        )
        thread.start()
        return dict(task)

    # -- 执行 ------------------------------------------------------------
    def _run_task(self, task_id: str, loader: Any) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task["state"] = STATE_RUNNING
            task["updatedAt"] = _now()
            self._write_task_file(task)

        try:
            definition, preview_payload, preview_context, meta = loader()
            snapshot = build_export_snapshot(
                definition=definition,
                preview_payload=preview_payload,
                preview_context=preview_context,
                draft_id=str(meta.get("draftId") or ""),
                session_id=str(meta.get("sessionId") or ""),
                revision=meta.get("revision"),
                report_name=str(meta.get("reportName") or ""),
                source_mode=str(meta.get("sourceMode") or "simulated"),
                runtime_parameters=meta.get("runtimeParameters"),
            )
            fmt = str(task["format"])
            outputs = snapshot.get("outputs") or {}
            profile = outputs.get(fmt) if isinstance(outputs, dict) else None
            if not isinstance(profile, dict) or profile.get("valid") is False:
                profile = normalize_output_profile({"format": fmt}, fmt=fmt)
            # 任务上显式给的参数**优先**于定义里的输出档位。
            if task.get("unsupportedComponent"):
                profile["unsupportedComponent"] = str(task["unsupportedComponent"]).upper()
            if task.get("includeHiddenRegions") is not None:
                profile["includeHiddenRegions"] = bool(task["includeHiddenRegions"])
            if task.get("fileNameTemplate"):
                profile["fileNameTemplate"] = str(task["fileNameTemplate"])
            if task.get("pageOverride"):
                profile["pageOverride"] = task["pageOverride"]

            include_hidden = bool(profile.get("includeHiddenRegions"))
            regions = visible_regions(snapshot, include_hidden=include_hidden)

            check = check_components(
                regions, fmt, str(profile.get("unsupportedComponent") or "ERROR")
            )
            if not check["ok"]:
                raise ExportError(
                    check["errors"][0]["message"],
                    reason="unsupported_component",
                    detail=json.dumps(check["errors"], ensure_ascii=False),
                )

            page_spec = snapshot_page_spec(snapshot, profile)
            plan = paginate(snapshot, page_spec, regions=regions)
            diagnostics = list(plan.get("diagnostics") or [])
            for item in check["fallbacks"]:
                diagnostics.append(
                    {"code": "STATIC_FALLBACK", "message": item["message"], "regionId": item["regionId"]}
                )

            if fmt == "PDF":
                data = render_pdf(plan, title=snapshot["source"].get("reportName") or "报表")
            elif fmt == "XLSX":
                data = render_xlsx(
                    snapshot,
                    title=snapshot["source"].get("reportName") or "报表",
                    regions=regions,
                    # 目录条目由分页引擎算好；XLSX 不分页，只列章节名。
                    toc_entries=list(plan.get("toc") or []),
                )
            elif fmt == "HTML":
                html = render_html_document(
                    plan,
                    title=snapshot["source"].get("reportName") or "报表",
                    include_hidden=include_hidden,
                )
                data = html.encode("utf-8")
            else:
                data = render_docx(
                    plan,
                    title=snapshot["source"].get("reportName") or "报表",
                    diagnostics=diagnostics,
                )

            if not data:
                raise ExportError(
                    "生成结果是空的，没有产出文件。", reason="empty_artifact"
                )

            media_type, suffix = FORMAT_MEDIA[fmt]
            base_name = render_file_name(
                str(profile.get("fileNameTemplate") or "")
                or str(snapshot["source"].get("reportName") or "报表"),
                fmt=fmt,
                revision=snapshot["source"].get("revision"),
                logical_date=_logical_date(preview_payload),
            )
            # 模板自带扩展名时**不再补一遍**：
            # 「machine_room_energy.html」不该变成「machine_room_energy.html.html」。
            if suffix and not base_name.lower().endswith(suffix.lower()):
                base_name = f"{base_name}{suffix}"
            stored_name = f"{secrets.token_hex(12)}{suffix}"
            target = self._directory / stored_name
            with open(target, "wb") as handle:
                handle.write(data)

            with self._lock:
                task = self._tasks.get(task_id)
                if task is None:
                    return
                task["state"] = STATE_SUCCEEDED
                task["fileName"] = base_name
                task["storedName"] = stored_name
                task["byteSize"] = len(data)
                task["mediaType"] = media_type
                task["pageCount"] = len(plan.get("pages") or [])
                task["snapshot"] = {
                    "snapshotId": snapshot.get("snapshotId"),
                    "revision": snapshot["source"].get("revision"),
                    "draftId": snapshot["source"].get("draftId"),
                    "sessionId": snapshot["source"].get("sessionId"),
                    "sourceMode": snapshot.get("sourceMode"),
                    "parameters": snapshot.get("parameters"),
                    "pageSpec": plan.get("pageSpec"),
                    "toc": plan.get("toc"),
                }
                task["diagnostics"] = diagnostics
                task["updatedAt"] = _now()
                self._write_task_file(task)
        except ExportError as exc:
            self._fail(task_id, exc.message, exc.reason, exc.detail)
        except (ExportSnapshotError, PageLayoutError, PaginationError) as exc:
            self._fail(task_id, getattr(exc, "message", str(exc)), getattr(exc, "reason", "export_failed"))
        except Exception as exc:  # noqa: BLE001 — 任何异常都要收尾，不能留半截状态
            self._fail(
                task_id,
                f"生成失败：{exc}",
                "export_crashed",
                traceback.format_exc(limit=6),
            )

    def _fail(self, task_id: str, message: str, reason: str, detail: str = "") -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task["state"] = STATE_FAILED
            task["error"] = {"reason": reason, "message": message, "detail": detail}
            task["updatedAt"] = _now()
            self._write_task_file(task)

    # -- 查询 ------------------------------------------------------------
    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(str(task_id or ""))
            return dict(task) if task else None

    def list_tasks(
        self, *, draft_id: str = "", session_id: str = "", limit: int = 20
    ) -> list[dict[str, Any]]:
        with self._lock:
            tasks = list(self._tasks.values())
        out = []
        for task in tasks:
            if draft_id and str(task.get("draftId") or "") != draft_id:
                continue
            if session_id and str(task.get("sessionId") or "") != session_id:
                continue
            out.append(
                {
                    "taskId": task.get("taskId"),
                    "state": task.get("state"),
                    "format": task.get("format"),
                    "fileName": task.get("fileName"),
                    "byteSize": task.get("byteSize"),
                    "pageCount": task.get("pageCount"),
                    "createdAt": task.get("createdAt"),
                    "updatedAt": task.get("updatedAt"),
                    "expiresAt": task.get("expiresAt"),
                    "error": task.get("error"),
                }
            )
        out.sort(key=lambda item: str(item.get("createdAt") or ""), reverse=True)
        return out[: max(1, int(limit))]

    def retry(self, task_id: str, loader: Any = None) -> dict[str, Any]:
        """重试：按**同一份档位**重新起一个任务。

        失败任务**不写草稿、不锁死编辑**；重试出来的是**新任务**，
        旧任务记录仍在（可追溯）。
        """
        task = self.get_task(task_id)
        if task is None:
            raise ExportError("任务不存在。", reason="task_not_found")
        if task.get("state") in {STATE_PENDING, STATE_RUNNING}:
            raise ExportError(
                "任务还在处理中，不用重复发起。", reason="task_running"
            )
        return self.create_task(
            draft_id=str(task.get("draftId") or ""),
            session_id=str(task.get("sessionId") or ""),
            fmt=str(task.get("format") or "PDF"),
            file_name_template=str(task.get("fileNameTemplate") or ""),
            include_hidden_regions=task.get("includeHiddenRegions"),
            unsupported_component=task.get("unsupportedComponent"),
            page_override=task.get("pageOverride"),
            report_name=str(task.get("reportName") or ""),
            loader=loader,
        )

    # -- 下载 ------------------------------------------------------------
    def artifact_path(self, task_id: str) -> Path:
        """这个任务的产物路径（**只认自己的记录**，不接受任意路径）。"""
        task = self.get_task(task_id)
        if task is None:
            raise ExportError("任务不存在。", reason="task_not_found")
        if task.get("state") != STATE_SUCCEEDED:
            raise ExportError(
                "任务还没成功，没有可下载的文件。", reason="task_not_succeeded"
            )
        stored = str(task.get("storedName") or "")
        if not stored or "/" in stored or "\\" in stored or stored.startswith("."):
            raise ExportError("产物记录不合法。", reason="invalid_artifact")
        path = self._directory / stored
        if not path.exists():
            raise ExportError(
                "产物文件已不在了（可能已过期清理），请重新导出。",
                reason="artifact_missing",
            )
        expires = str(task.get("expiresAt") or "")
        if expires:
            try:
                if datetime.fromisoformat(expires) < datetime.now():
                    raise ExportError(
                        "产物已超过保留期限，请重新导出。", reason="artifact_expired"
                    )
            except ValueError:
                pass
        return path

    def media_type(self, task_id: str) -> str:
        task = self.get_task(task_id) or {}
        fmt = str(task.get("format") or "PDF").upper()
        return FORMAT_MEDIA.get(fmt, ("application/octet-stream", ".bin"))[0]

    def file_name(self, task_id: str) -> str:
        task = self.get_task(task_id) or {}
        return str(task.get("fileName") or "报表")


_SERVICE: ExportService | None = None
_SERVICE_LOCK = threading.Lock()


def get_export_service(settings: Any = None) -> ExportService:
    """导出服务单例（目录来自配置）。"""
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            directory = Path("app/data/exports")
            if settings is not None:
                configured = getattr(settings, "export_dir", None) or getattr(
                    settings, "export_output_dir", None
                )
                if configured:
                    directory = Path(str(configured))
            _SERVICE = ExportService(directory)
        return _SERVICE


def reset_export_service() -> None:
    """测试用：丢掉单例（下次重新建）。"""
    global _SERVICE
    with _SERVICE_LOCK:
        _SERVICE = None
