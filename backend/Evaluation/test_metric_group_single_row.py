"""metric_group_single_row —— 智能看板端到端回归（DeepEval 承载，确定性判分）。

还原原始现场（sess_8311596a7304 / trace_f2e7923b63434612）：
  起始状态 = 10998 的报表草稿（region_1「核心巡检指标总览」是普通 METRIC_CARD，
  templateBinding.previewSpec.metrics 带三个模拟指标）+ 冻结 previewContext；
  用户原话（10999，保留原有换行）= "核心巡检指标总览\\n \\n\\n把这三个放到一行去"。

隔离环境（本轮加固）：
  - 启动走 ``metric_group_single_row/run_isolated_backend.py``：导入 app.main **之前**
    把能力目录生成物重定向进本次运行目录（app.main 导入期会 force 刷新
    capability_catalog.generated.md，不改写业务目录里已跟踪的生成文件）；
  - AI_SESSION_DB_PATH / AI_EDIT_TRACE_DIR / AI_BACKEND_LOG_PATH / DEEPEVAL_HOME
    全部指进 Evaluation；seed 与启动入口都会先校验库路径属于评测运行目录；
  - AGENT_IMPL=agentscope 显式指定，并从 backend.log 取实际走到 AgentScope 的证据；
  - 每次运行生成新的 sessionId / draftId / 运行目录。

判分（确定性 Python 规则，无模型裁判；kind 分级）：
  通过   —— 全部条件满足，score 1.0；
  业务红灯 —— 隔离库/页面证据确凿的业务失败（如 EDIT_TRIAL_FAILED）；
  取证问题 —— 缺关键证据或浏览器超时，无法下定论；
  环境错误 —— 服务没起来 / 起点与原现场不符 / 隔离被破坏。
业务结果判分：接受后按**实际预览载荷**（GET /api/drafts/{id} 的
reportPreviewPayload）对照三项的身份、顺序与原始值；旧 templateBinding 留在草稿里
不算数（组件实际经 component.metrics[].fieldRef 取数，见
simulated_data_service._metric_group_payload）；保留标签但换数据、数值变占位符、
溢出裁切都判失败。允许满足条件的不同布局实现。

运行（从 backend 目录，Evaluation venv）：

    DEEPEVAL_HOME="$PWD/Evaluation/.deepeval" \
      Evaluation/.venv/bin/deepeval test run Evaluation/test_metric_group_single_row.py

评分器自验（合成同结构证据，不碰浏览器/后端）：

    Evaluation/.venv/bin/deepeval test run Evaluation/test_metric_group_single_row_judge_selfcheck.py
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
EVAL_DIR = Path(__file__).resolve().parent
CASE_DIR = EVAL_DIR / "metric_group_single_row"
RUNS_DIR = EVAL_DIR / "run_artifacts"
FIXTURE_PATH = CASE_DIR / "fixture_metric_group_single_row.json"
FLOW_TEMPLATE_PATH = CASE_DIR / "browser_flow_metric_group_single_row.json"
LAUNCHER_PATH = CASE_DIR / "run_isolated_backend.py"

# 业务目录里 app.main 导入期会刷新的生成物（隔离后必须原样保留）。
BUSINESS_CATALOG_PATH = (
    BACKEND_DIR / "app" / "agents" / "prompts" / "capability_catalog.generated.md"
)

# DeepEval 的家目录 / 缓存 / 遥测全部关进 Evaluation 内，不污染仓库与用户目录。
# （必须在 import deepeval 之前设置；命令行也应显式传这几个变量 —— CLI 在导入
#   测试模块前就读它们。DEEPEVAL_CACHE_FOLDER 下 deepeval 会建 `.deepeval/` 缓存
#   子目录，与 legacy keystore 文件同名，必须 DISABLE_LEGACY_KEYFILE 才能共存。）
os.environ.setdefault("DEEPEVAL_HOME", str(EVAL_DIR / ".deepeval"))
os.environ.setdefault("DEEPEVAL_CACHE_FOLDER", str(EVAL_DIR / ".deepeval" / "cache"))
os.environ.setdefault("DEEPEVAL_DISABLE_LEGACY_KEYFILE", "1")
os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "1")
os.environ.setdefault("DEEPEVAL_UPDATE_WARNING_CHECK", "0")
# 关闭 pytest 缓存写入（.pytest_cache 不落在 backend/）。
os.environ.setdefault("PYTEST_ADDOPTS", "-p no:cacheprovider")

from deepeval import assert_test  # noqa: E402
from deepeval.metrics import BaseMetric  # noqa: E402
from deepeval.test_case import LLMTestCase  # noqa: E402

import pytest  # noqa: E402

#: 业务后端解释器：真实模型跑在既有环境里（与历史批次一致）。
#: 评测 venv 只装判分依赖，不混入业务环境。
BACKEND_PYTHON = os.environ.get(
    "MGS_BACKEND_PYTHON",
    "/opt/anaconda3/bin/python3" if Path("/opt/anaconda3/bin/python3").exists() else sys.executable,
)
ROUND_TIMEOUT_MS = int(os.environ.get("MGS_ROUND_TIMEOUT_MS", "420000"))
HEADLESS_NOTE = "浏览器窗口固定 1440x900（interact.mjs launchChrome 默认）"

#: 外层 ``status=ok`` 但工具返回内容里记了异常的事件（run1 的 field_values 就是这种）。
_EXCEPTION_TEXT_RE = re.compile(
    r"Traceback|UnboundLocalError|NameError|AttributeError|TypeError|KeyError|"
    r"RuntimeError|ValueError|IndexError|cannot access local variable"
)


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_health(base_url: str, deadline_s: float = 90.0) -> bool:
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=2) as res:
                if res.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    return False


def _http_get_json(url: str, timeout: float = 15.0) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as res:
            return json.loads(res.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _load_fixture() -> dict:
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        return json.load(f)


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _business_view(definition: dict | None) -> str:
    """草稿的**业务内容**视图：去掉 metadata.revision 这类非业务版本号。"""
    if not isinstance(definition, dict):
        return ""
    trimmed = json.loads(json.dumps(definition, ensure_ascii=False))
    metadata = trimmed.get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("revision", None)
    return json.dumps(trimmed, ensure_ascii=False, sort_keys=True)


def _region_of(definition: dict | None, region_id: str) -> dict | None:
    for region in (definition or {}).get("regions") or []:
        if isinstance(region, dict) and region.get("id") == region_id:
            return region
    return None


def _preview_metrics_of(preview_payload: dict | None, region_id: str) -> list | None:
    """GET /api/drafts/{id} 的 reportPreviewPayload 里目标卡片实际返回的指标。"""
    if not isinstance(preview_payload, dict):
        return None
    for region in preview_payload.get("regions") or []:
        if not isinstance(region, dict):
            continue
        if region.get("regionId") == region_id or region.get("id") == region_id:
            payload = region.get("payload") or {}
            metrics = payload.get("metrics")
            return metrics if isinstance(metrics, list) else None
    return None


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _value_in_text(text: str, value: float) -> bool:
    """可见文本里是否出现了这个数值（允许 0~1 位小数的显示舍入）。"""
    for raw in re.findall(r"[-+]?\d+(?:\.\d+)?", text or ""):
        number = _num(raw)
        if number is not None and abs(number - value) <= 0.51:
            return True
    return False


def _same_row(rects: list[dict], tolerance: float = 2.0) -> tuple[bool, str]:
    """各块是否水平同排：同一 y 带 + 互不重叠 + 横向铺开。"""
    tops = [r["y"] for r in rects]
    bottoms = [r["y"] + r["h"] for r in rects]
    band_top, band_bottom = min(tops), max(bottoms)
    for r in rects:
        if r["y"] - band_top > tolerance or band_bottom - (r["y"] + r["h"]) > tolerance:
            return False, (
                f"y 带不一致：top={tops} bottom={bottoms}（容差 {tolerance}px）"
            )
    ordered = sorted(rects, key=lambda r: r["x"])
    for left, right in zip(ordered, ordered[1:]):
        if right["x"] < left["x"] + left["w"] - tolerance:
            return False, (
                f"横向重叠：left(x={left['x']},w={left['w']}) 与 right(x={right['x']})"
            )
    widths = [r["w"] for r in rects]
    if max(widths) > 0.9 * sum(widths):
        return False, f"宽度分布不像横向铺开：w={widths}"
    return True, f"tops={tops} widths={widths}"


def _clipping_issues(blocks: list[dict], region: dict, panel: dict | None,
                     tolerance: float = 2.0) -> list[str]:
    """块溢出区域 / 区域超出面板可视范围 → 裁切。"""
    issues: list[str] = []
    region_right = region["x"] + region["w"]
    region_bottom = region["y"] + region["h"]
    for index, rect in enumerate((b.get("rect") or {}) for b in blocks):
        if not rect:
            issues.append(f"第 {index + 1} 块没有位置数据")
            continue
        if (rect.get("x", -1e9) < region["x"] - tolerance
                or rect.get("y", -1e9) < region["y"] - tolerance
                or rect.get("x", 1e9) + rect.get("w", 0) > region_right + tolerance
                or rect.get("y", 1e9) + rect.get("h", 0) > region_bottom + tolerance):
            issues.append(
                f"第 {index + 1} 块溢出原卡片边界被裁切：block(x={rect.get('x')},"
                f"y={rect.get('y')},w={rect.get('w')},h={rect.get('h')}) vs "
                f"region(x={region['x']},y={region['y']},w={region['w']},h={region['h']})"
            )
    if panel:
        panel_right = panel["x"] + panel["w"]
        if region_right > panel_right + tolerance or region["x"] < panel["x"] - tolerance:
            issues.append(
                f"原卡片超出面板可视范围：region right={region_right} vs panel right={panel_right}"
            )
    return issues


# --------------------------------------------------------------------------
# 取证：会话库（只读）、edit-trace、AgentScope 实证
# --------------------------------------------------------------------------

def _collect_db_evidence(db_path: Path, session_id: str) -> dict:
    out: dict = {
        "dbReadable": False,
        "userMessages": [],
        "assistantErrors": [],
        "pendingEditPlanPresent": None,
        "sessionState": None,
    }
    if not db_path.exists():
        out["error"] = f"会话库不存在: {db_path}"
        return out
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        out["dbReadable"] = True
        for row in conn.execute(
            "SELECT id, role, content, payload FROM messages "
            "WHERE session_id = ? ORDER BY id",
            (session_id,),
        ):
            role = row["role"]
            if role == "user":
                out["userMessages"].append(row["content"])
            elif role == "assistant":
                out["lastAssistantReply"] = (row["content"] or "")[:400]
                try:
                    payload = json.loads(row["payload"] or "{}")
                except ValueError:
                    payload = {}
                error = payload.get("error")
                if isinstance(error, dict) and error.get("code"):
                    out["assistantErrors"].append(
                        {
                            "messageId": row["id"],
                            "code": error.get("code"),
                            "message": error.get("message"),
                        }
                    )
        sess = conn.execute(
            "SELECT state, pending_edit_plan FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if sess is not None:
            out["sessionState"] = sess["state"]
            raw_plan = sess["pending_edit_plan"]
            out["pendingEditPlanPresent"] = bool(raw_plan)
        conn.close()
    except sqlite3.Error as exc:
        out["error"] = f"会话库只读失败: {exc}"
    return out


def _collect_trace_evidence(trace_dir: Path, session_id: str) -> dict:
    """收集本会话的追踪事件与失败证据。

    失败判定不只看外层 ``status``/``businessOk``：外层 ``status=ok`` 但工具返回
    内容里记了异常文本的事件（run1 的 field_values 三连就是 businessOk=null +
    status=ok）同样要收进来，并标 ``suspicious``。
    """
    path = trace_dir / "edit-trace.jsonl"
    out: dict = {"traceFile": str(path), "traceIds": [], "failures": []}
    if not path.exists():
        out["error"] = "追踪文件不存在"
        return out
    events = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    mine = [e for e in events if e.get("sessionId") == session_id]
    out["traceIds"] = sorted({e.get("traceId") for e in mine if e.get("traceId")})
    out["eventCount"] = len(mine)
    for e in mine:
        message = e.get("businessMessage") or ""
        exception_in_message = bool(message and _EXCEPTION_TEXT_RE.search(message))
        hard_failed = (
            e.get("businessOk") is False
            or e.get("status") == "error"
            or bool(e.get("errorCategory"))
        )
        if not hard_failed and not exception_in_message:
            continue
        out["failures"].append(
            {
                "eventId": e.get("eventId"),
                "name": e.get("name"),
                "stage": e.get("stage"),
                "phase": e.get("phase"),
                "status": e.get("status"),
                "businessOk": e.get("businessOk"),
                "businessMessage": message[:300],
                "errorCategory": e.get("errorCategory"),
                "stopReason": e.get("stopReason"),
                "at": e.get("at"),
                # 外层 ok 但返回内容记了异常：采集器补标，README 有说明。
                "suspicious": None if hard_failed else "outer-ok-but-exception-in-result",
            }
        )
    return out


def _collect_agent_evidence(run_dir: Path) -> dict:
    """从 backend.log 确认这一轮实际走到真实 AgentScope（而不是 Fake）。"""
    out: dict = {"impl": None, "provider": None, "model": None,
                 "fakeUsed": False, "logLines": []}
    log_path = run_dir / "backend.log"
    if not log_path.exists():
        out["error"] = "backend.log 不存在"
        return out
    text = log_path.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        if "impl=AgentScopeReportAgent" in line or "使用 AgentScopeReportAgent" in line:
            out["impl"] = "AgentScopeReportAgent"
            out["logLines"].append(line[:240])
            match = re.search(r"provider=([^）)\s]+)", line)
            if match:
                out["provider"] = match.group(1)
            match = re.search(r"model=([^）)\s]+)", line)
            if match:
                out["model"] = match.group(1)
        if "impl=FakeReportAgent" in line or "使用 FakeReportAgent" in line:
            out["fakeUsed"] = True
            out["logLines"].append(line[:240])
    if out["impl"] is None and not out["logLines"]:
        out["error"] = "backend.log 里没有找到业务实现记录"
    return out


# --------------------------------------------------------------------------
# 浏览器流程
# --------------------------------------------------------------------------

def _build_flow_config(template: dict, run_dir: Path, base_url: str,
                       session_id: str, draft_id: str, fixture: dict) -> dict:
    user_msg_json = json.dumps(fixture["userMessage"], ensure_ascii=False)
    target = fixture["target"]
    substitutions = {
        "__MGS_BASE_URL__": base_url,
        "__MGS_SESSION_ID__": session_id,
        "__MGS_DRAFT_ID__": draft_id,
        "__MGS_REGION_ID__": target["regionId"],
        "__MGS_NEIGHBOR_ID__": target["neighborRegionId"],
        "__MGS_USER_MESSAGE_JSON__": user_msg_json,
        "__MGS_ROUND_TIMEOUT_MS__": str(ROUND_TIMEOUT_MS),
        "__MGS_OUT_DIR__": str(run_dir / "browser"),
        "__MGS_RUN_TS__": str(int(time.time())),
        "__MGS_RUN_TS2__": str(int(time.time()) + 1),
    }

    def substitute(value):
        if isinstance(value, str):
            for key, rep in substitutions.items():
                value = value.replace(key, rep)
            return value
        if isinstance(value, list):
            return [substitute(item) for item in value]
        if isinstance(value, dict):
            return {key: substitute(item) for key, item in value.items()}
        return value

    config = dict(template["configTemplate"])
    config["flows"] = []
    for flow in template["flows"]:
        config["flows"].append(
            {
                "name": flow["name"],
                "url": flow["urlTemplate"],
                "continueOnError": flow.get("continueOnError", True),
                "steps": substitute(flow["steps"]),
            }
        )
    return substitute(config)


def _run_browser_flow(node_bin: str, interact_script: str, config_path: Path,
                      out_dir: Path) -> dict:
    proc = subprocess.run(
        [node_bin, interact_script, "--config", str(config_path)],
        cwd=str(CASE_DIR),
        capture_output=True,
        text=True,
        timeout=1200,
    )
    report_path = out_dir / "report.json"
    report = None
    if report_path.exists():
        with open(report_path, encoding="utf-8") as f:
            report = json.load(f)
    return {
        "exitCode": proc.returncode,
        "stdoutTail": (proc.stdout or "")[-2000:],
        "stderrTail": (proc.stderr or "")[-2000:],
        "report": report,
    }


def _flow_vars(browser: dict, flow_name: str) -> dict:
    report = browser.get("report") or {}
    for flow in report.get("flows") or []:
        if flow.get("name") == flow_name:
            return flow.get("vars") or {}
    return {}


# --------------------------------------------------------------------------
# 环境编排：隔离后端（能力目录重定向）+ 播种 + 浏览器流程
# --------------------------------------------------------------------------

def _prepare_environment(run_dir: Path, run_id: str, fixture: dict) -> dict:
    evidence: dict = {
        "caseId": fixture["caseId"],
        "source": fixture["source"],
        "runDir": str(run_dir),
        "runId": run_id,
        "browserWindow": HEADLESS_NOTE,
        "environmentError": None,
        "catalogIntact": None,
        "catalogHashBefore": None,
        "catalogHashAfter": None,
    }
    node_bin = os.environ.get("MGS_NODE_BIN", "node")
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    evidence["baseUrl"] = base_url
    evidence["port"] = port

    # 唯一运行 ID 派生全部运行内标识：同一秒启动也不会撞名。
    session_id = f"sess_{run_id}"
    draft_id = f"draft_{run_id}"
    db_path = run_dir / "haewu.db"
    trace_dir = run_dir / "edit-trace"
    browser_dir = run_dir / "browser"
    browser_dir.mkdir(parents=True, exist_ok=True)
    evidence["sessionId"] = session_id
    evidence["draftId"] = draft_id

    env = dict(os.environ)
    env.update(
        {
            "AI_SESSION_DB_PATH": str(db_path),
            "AI_EDIT_TRACE_DIR": str(trace_dir),
            "AI_BACKEND_LOG_PATH": str(run_dir / "backend.log"),
            "AI_DIAGNOSTICS_DIR": str(run_dir / "diagnostics"),
            "AGENT_IMPL": "agentscope",  # 显式真实 AgentScope，不依赖 .env 默认
            "MGS_PORT": str(port),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )

    # 业务生成文件内容基线：跑完必须原样（隔离验证）。
    evidence["catalogHashBefore"] = _sha256(BUSINESS_CATALOG_PATH)

    server = None
    try:
        with open(run_dir / "uvicorn.out", "w", encoding="utf-8") as out_log:
            server = subprocess.Popen(
                [BACKEND_PYTHON, str(LAUNCHER_PATH)],
                cwd=str(BACKEND_DIR),
                env=env,
                stdout=out_log,
                stderr=subprocess.STDOUT,
            )
            if not _wait_health(base_url):
                tail = _tail_file(run_dir / "uvicorn.out")
                evidence["environmentError"] = (
                    f"隔离后端 {base_url} 未在 90s 内就绪。uvicorn 输出尾部：{tail}"
                )
                return evidence

        seed = subprocess.run(
            [BACKEND_PYTHON, str(CASE_DIR / "seed_metric_group_single_row.py")],
            cwd=str(BACKEND_DIR),
            env={**env, "MGS_SESSION_ID": session_id, "MGS_DRAFT_ID": draft_id},
            capture_output=True,
            text=True,
            timeout=120,
        )
        if seed.returncode != 0:
            evidence["environmentError"] = (
                f"播种失败 exit={seed.returncode} stderr={seed.stderr[-800:]}"
            )
            return evidence

        with open(FLOW_TEMPLATE_PATH, encoding="utf-8") as f:
            template = json.load(f)
        config = _build_flow_config(template, run_dir, base_url, session_id,
                                    draft_id, fixture)
        config_path = run_dir / "browser_flow_config.json"
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=1)

        browser = _run_browser_flow(node_bin, template["interactScript"],
                                    config_path, browser_dir)
        evidence["browser"] = {k: v for k, v in browser.items() if k != "report"}
        evidence["browserReport"] = browser.get("report")
        evidence["flowVars"] = {
            "sendAndAccept": _flow_vars(browser, "mgsr_send_and_accept"),
            "reopen": _flow_vars(browser, "mgsr_reopen_and_measure"),
        }
        # 服务端读回必须在后端还活着的时候做（finally 会关掉它）。
        evidence["serverReadback"] = {
            "draft": _http_get_json(f"{base_url}/api/drafts/{draft_id}"),
            "session": _http_get_json(f"{base_url}/api/sessions/{session_id}"),
        }
    except subprocess.TimeoutExpired as exc:
        evidence["environmentError"] = f"子进程超时: {exc}"
    except FileNotFoundError as exc:
        evidence["environmentError"] = f"可执行文件找不到: {exc}"
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()

    evidence.setdefault("serverReadback", {"draft": None, "session": None})
    evidence["db"] = _collect_db_evidence(db_path, session_id)
    evidence["trace"] = _collect_trace_evidence(trace_dir, session_id)
    evidence["agent"] = _collect_agent_evidence(run_dir)

    # 隔离验证：业务生成文件必须与跑前逐字节一致。
    evidence["catalogHashAfter"] = _sha256(BUSINESS_CATALOG_PATH)
    evidence["catalogIntact"] = (
        evidence["catalogHashBefore"] is not None
        and evidence["catalogHashBefore"] == evidence["catalogHashAfter"]
    )
    return evidence


def _tail_file(path: Path, limit: int = 1500) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return "(无输出)"


# --------------------------------------------------------------------------
# 确定性判分
# --------------------------------------------------------------------------

def _judge(fixture: dict, evidence: dict) -> dict:
    """按通过条件判分。返回 verdict：
    score + kind（通过/业务红灯/取证问题/环境错误）+ checks + evidenceIssues。
    """
    checks: list[dict] = []
    evidence_issues: list[str] = []
    target = fixture["target"]
    want_labels = target["metricLabels"]

    def finish(score: float, kind: str, reason: str, extra: dict | None = None) -> dict:
        verdict = {
            "score": score,
            "kind": kind,
            "reason": reason,
            "checks": checks,
            "evidenceIssues": evidence_issues,
        }
        if extra:
            verdict.update(extra)
        return verdict

    if evidence.get("environmentError"):
        checks.append({"condition": "environment", "ok": False,
                       "detail": evidence["environmentError"]})
        return finish(0.0, "环境错误", "【环境错误】" + evidence["environmentError"])

    vars_a = (evidence.get("flowVars") or {}).get("sendAndAccept") or {}
    vars_b = (evidence.get("flowVars") or {}).get("reopen") or {}
    start: dict = vars_a.get("startState") or {}
    start_readback: dict = vars_a.get("startReadback") or {}
    sent: dict = vars_a.get("sent") or {}
    outcome: dict = vars_a.get("outcome") or {}
    before_accept: dict = vars_a.get("draftBeforeAccept") or {}
    accept: dict = vars_a.get("accept") or {}
    after_accept: dict = vars_a.get("afterAccept") or {}
    final: dict = vars_b.get("finalLayout") or {}
    readback: dict = (evidence.get("serverReadback") or {}).get("draft") or {}
    db = evidence.get("db") or {}
    trace = evidence.get("trace") or {}
    trace_id = (trace.get("traceIds") or [""])[0]
    errors = db.get("assistantErrors") or []

    # ---- 条件一：起点必须与原现场一致（否则是环境问题，不判业务） --------
    start_ok = True
    start_detail = ""
    if not start or start.get("startTimeout"):
        start_ok, start_detail = False, "起始页状态取证缺失（startState）"
    elif not start.get("regionVisible"):
        start_ok, start_detail = False, "起始页没有渲染出目标区域"
    elif start.get("componentType") != target["componentTypeBefore"]:
        start_ok, start_detail = False, (
            f"起始组件类型 {start.get('componentType')} != 期望 "
            f"{target['componentTypeBefore']}"
        )
    else:
        blocks = start.get("metricBlocks") or []
        labels = [b.get("label") for b in blocks]
        visible = all((b.get("rect") or {}).get("visible") for b in blocks)
        if len(blocks) != len(want_labels) or labels != want_labels or not visible:
            start_ok = False
            start_detail = (
                f"起始指标块不足/不符：labels={labels} want={want_labels} visible={visible}"
            )
        else:
            row_ok, row_why = _same_row([b["rect"] for b in blocks])
            if row_ok:
                start_ok, start_detail = False, "起始状态三个指标已经排成一行，与原现场不符"
            else:
                start_detail = f"起始为非一行布局（{row_why}）—— 符合原现场"
    checks.append({"condition": "1_start", "ok": start_ok, "detail": start_detail})
    if not start_ok:
        return finish(0.0, "环境错误", f"【环境错误】起点与原现场不符：{start_detail}")

    # ---- 隔离验证：业务生成文件必须原样 --------------------------------
    if evidence.get("catalogIntact") is False:
        evidence_issues.append(
            "隔离被破坏：业务目录的 capability_catalog.generated.md 被本次运行改写"
        )

    # ---- 取证完整性 -----------------------------------------------------
    if not sent.get("sent"):
        evidence_issues.append("发送步骤未确认生效（sent.sent 非真）")
    if not outcome or not outcome.get("done"):
        evidence_issues.append("浏览器轮次结果缺失（outcome 未取到）")
    elif outcome.get("timeout"):
        evidence_issues.append("等待页面结果超时（outcome.timeout=true）")
    if not start_readback.get("ok"):
        evidence_issues.append("发送前草稿读回缺失或失败（startReadback）")
    if not before_accept.get("ok"):
        evidence_issues.append("接受前草稿读回缺失或失败（draftBeforeAccept）")
    if not accept or ("clicked" not in accept):
        evidence_issues.append("接受动作取证缺失（accept 未取到）")
    if not after_accept or (not after_accept.get("applied")
                            and not after_accept.get("skipped")
                            and not after_accept.get("timeout")):
        evidence_issues.append("接受后读回缺失（afterAccept 未取到）")
    if final.get("finalTimeout") or not final.get("metricBlocks"):
        evidence_issues.append("重开页布局取证缺失或超时（finalLayout）")
    elif final.get("metricBlocks"):
        # 缺卡片边界或缺指标坐标 → 取证不完整，不允许跳过几何检查给绿灯。
        if not final.get("regionRect"):
            evidence_issues.append("终态布局缺卡片边界（finalLayout.regionRect 缺失）")
        for index, block in enumerate(final.get("metricBlocks") or []):
            if not ((block.get("rect") or {}).get("w")
                    and (block.get("rect") or {}).get("h")):
                evidence_issues.append(
                    f"终态布局缺指标坐标（第 {index + 1} 块 rect 缺失）"
                )
    if not readback.get("definition"):
        evidence_issues.append("终态草稿读回缺失（serverReadback.draft）")
    if not db.get("dbReadable"):
        evidence_issues.append("会话库取证缺失（haewu.db 不可读）")
    if not trace.get("traceIds"):
        evidence_issues.append("edit-trace 里没有本会话的追踪记录（traceId 缺失）")
    agent = evidence.get("agent") or {}
    if agent.get("impl") != "AgentScopeReportAgent" or agent.get("fakeUsed"):
        evidence_issues.append("未能确认实际使用真实 AgentScope（见 evidence.agent）")

    # ---- 权威的业务失败证据（不依赖浏览器取证是否完整） ------------------
    edit_error = next(
        (e for e in errors if str(e.get("code", "")).startswith("EDIT_")), None
    )
    trace_exception = next(
        (f for f in trace.get("failures") or []
         if f.get("suspicious") == "outer-ok-but-exception-in-result"),
        None,
    )

    if edit_error is not None:
        # 业务红灯：隔离库消息表是权威证据，浏览器取证缺口如实另列。
        gap_note = (
            f"；取证缺口：{'、'.join(evidence_issues)}" if evidence_issues else ""
        )
        checks.append(
            {
                "condition": "2_card_and_readback",
                "ok": False,
                "detail": (
                    f"返回业务错误 {edit_error.get('code')}：{edit_error.get('message')}"
                    f"（隔离库 messageId={edit_error.get('messageId')}）；"
                    f"页面出现错误气泡={bool(outcome.get('errorBubble'))}；"
                    f"traceId={trace_id}{gap_note}"
                ),
            }
        )
        checks.append(
            {
                "condition": "3_final_layout",
                "ok": False,
                "detail": "业务在确认卡之前失败，接受后的终态尚未走到（如实保留红灯）",
            }
        )
        extra = {
            "traceId": trace_id,
            "editError": edit_error,
            "traceFailures": trace.get("failures") or [],
            "traceExceptionEvidence": trace_exception,
        }
        reason = (
            f"【业务红灯】发送原话后未生成可操作的修改确认卡：返回 "
            f"{edit_error.get('code')}（{edit_error.get('message')}）。"
            f"traceId={trace_id}。"
            + (
                f"追踪里的异常证据：{trace_exception.get('businessMessage')}"
                if trace_exception else ""
            )
            + gap_note
            + "。真实流程尚未验证接受后的结果。"
        )
        return finish(0.0, "业务红灯", reason, extra)

    if evidence_issues:
        checks.append(
            {
                "condition": "evidence",
                "ok": False,
                "detail": "；".join(evidence_issues),
            }
        )
        return finish(
            0.0,
            "取证问题",
            "【取证问题】业务未见权威失败证据，但关键取证缺失，无法下定论："
            + "；".join(evidence_issues),
            {"traceId": trace_id},
        )

    # ---- 条件二：页面级确认卡 + 发送前/接受前读回一致 --------------------
    has_page_card = bool(outcome.get("hasCard")) and bool(outcome.get("planId"))
    if has_page_card and accept.get("clicked") and accept.get("planId") \
            and accept.get("planId") != outcome.get("planId"):
        evidence_issues.append(
            f"确认卡 planId 不一致：outcome={outcome.get('planId')} accept={accept.get('planId')}"
        )

    unchanged_start = bool(start_readback.get("definition")) and _business_view(
        start_readback.get("definition")
    ) == _business_view(fixture["definition"])
    # 确认前对照**发送前**的读回：业务内容和版本都保持原样。
    same_revision = (
        isinstance(start_readback.get("revision"), int)
        and start_readback.get("revision") == before_accept.get("revision")
    )
    unchanged_before_accept = bool(before_accept.get("definition")) and _business_view(
        before_accept.get("definition")
    ) == _business_view(fixture["definition"])
    cond2_ok = (
        has_page_card
        and unchanged_start
        and unchanged_before_accept
        and same_revision
        and accept.get("clicked") is True
        and not evidence_issues
    )
    checks.append(
        {
            "condition": "2_card_and_readback",
            "ok": cond2_ok,
            "detail": (
                f"页面出现可操作的「接受修改」按钮={has_page_card}"
                f"（planId={outcome.get('planId')}，改哪儿=「{outcome.get('targetLabel')}」）；"
                f"发送前读回未变={unchanged_start}；"
                f"接受前对照发送前：内容未变={unchanged_before_accept}，"
                f"版本一致={same_revision}"
                f"（revision {start_readback.get('revision')}→{before_accept.get('revision')}）；"
                f"已点接受={accept.get('clicked')}"
            ),
        }
    )

    # ---- 条件三：按实际预览载荷与页面几何判终态 --------------------------
    cond3_ok = True
    cond3_details: list[str] = []

    if not cond2_ok:
        cond3_ok = False
        cond3_details.append("前置未通过（无页面确认卡 / 读回不一致 / 未接受），不进入终态判定")
    else:
        final_def = readback.get("definition")
        region_after = _region_of(final_def, target["regionId"])
        component_after = (region_after or {}).get("component") or {}
        cond3_details.append(
            f"终态组件类型={component_after.get('type') or '缺失'}"
            "（提交成功按草稿状态判断，组件类型与布局实现由业务决定）"
        )

        # --- 提交证明：同一草稿的实际读回（版本推进 + 业务内容变化） -------
        before_rev = before_accept.get("revision")
        final_rev = readback.get("revision")
        content_changed = _business_view(final_def) != _business_view(fixture["definition"])
        committed = (
            isinstance(before_rev, int)
            and isinstance(final_rev, int)
            and final_rev > before_rev
            and content_changed
        )
        if not committed:
            cond3_ok = False
            cond3_details.append(
                f"修改未提交：接受前 revision={before_rev}，终态读回 revision={final_rev}，"
                f"业务内容变化={content_changed}"
            )
        else:
            cond3_details.append(f"修改已提交：revision {before_rev} → {final_rev}，业务内容已变化")

        # --- 非目标区域保持原样（含没有多出卡片） -------------------------
        fixture_region_ids = [r.get("id") for r in fixture["definition"].get("regions") or []]
        final_region_ids = [r.get("id") for r in (final_def or {}).get("regions") or []]
        if final_region_ids != fixture_region_ids:
            cond3_ok = False
            cond3_details.append(
                f"非目标区域发生变化：区域列表 {fixture_region_ids} → {final_region_ids}"
                "（可能多出/缺失卡片或顺序变化）"
            )
        else:
            for region in (final_def or {}).get("regions") or []:
                rid = region.get("id")
                if rid in (target["regionId"], target["neighborRegionId"]):
                    continue
                before_region = _region_of(fixture["definition"], rid)
                if _business_view(region) != _business_view(before_region):
                    cond3_ok = False
                    cond3_details.append(
                        f"非目标区域「{region.get('name') or rid}」业务内容被改动"
                    )
            neighbor_after = _region_of(final_def, target["neighborRegionId"])
            neighbor_before = _region_of(fixture["definition"], target["neighborRegionId"])
            if neighbor_after is None or _business_view(neighbor_after) != _business_view(
                neighbor_before
            ):
                cond3_ok = False
                cond3_details.append("相邻「当前未处理告警列表」业务内容被改动")
            else:
                cond3_details.append("非目标区域（含相邻卡片）业务内容均未变")

        # --- 实际预览载荷对照：以原始标识为准（换绑在这里现形） ------------
        start_metrics = start_readback.get("targetPreviewMetrics") or []
        final_metrics = _preview_metrics_of(
            readback.get("reportPreviewPayload"), target["regionId"]
        ) or []
        payload_ok = False
        if len(start_metrics) != 3 or len(final_metrics) != 3:
            cond3_ok = False
            cond3_details.append(
                f"预览载荷指标数不对：start={len(start_metrics)} final={len(final_metrics)}，期望各 3 项"
            )
        else:
            payload_ok = True
            start_keys = [m.get("metricKey") for m in start_metrics]
            final_keys = [m.get("metricKey") for m in final_metrics]
            labels_final = [m.get("label") for m in final_metrics]
            if labels_final != want_labels:
                cond3_ok = False
                cond3_details.append(f"指标标签/顺序变化：{labels_final} != {want_labels}")
            for index, (m_final, m_start) in enumerate(zip(final_metrics, start_metrics)):
                label = f"第 {index + 1} 项「{m_final.get('label')}」"
                if m_final.get("metricKey") != m_start.get("metricKey"):
                    # 同名同值换了数据源也判失败：本题以原始标识为准。
                    cond3_ok = False
                    cond3_details.append(
                        f"第 {index + 1} 项指标身份变化：原始 metricKey="
                        f"{m_start.get('metricKey')}，重开后={m_final.get('metricKey')}"
                        "（当前源码没有证明两者等价）"
                    )
                if m_final.get("placeholderOnly") or m_final.get("value") is None:
                    cond3_ok = False
                    cond3_details.append(f"{label} 原数值变成占位符（value={m_final.get('value')}）")
                    continue
                value_start, value_final = _num(m_start.get("value")), _num(m_final.get("value"))
                if value_start is None or value_final is None or abs(value_start - value_final) > 1e-6:
                    cond3_ok = False
                    cond3_details.append(
                        f"{label} 数值与起始预览不一致：start={m_start.get('value')} "
                        f"final={m_final.get('value')}"
                    )
            cond3_details.append(
                "预览载荷对照：metricKeys=" + f"{final_keys}（原始 {start_keys}）"
                + f"，values={[m.get('value') for m in final_metrics]}"
            )

        # --- 页面几何：屏幕顺序 / 同排 / 不重叠 / 不裁切 / 数值可见 --------
        fblocks = final.get("metricBlocks") or []
        flabels = [b.get("label") for b in fblocks]
        frects = [b.get("rect") or {} for b in fblocks]
        fvisible = bool(fblocks) and all(r.get("visible") for r in frects)
        if len(fblocks) != 3 or not fvisible:
            cond3_ok = False
            cond3_details.append(
                f"重开页后卡内指标块数量/可见性不符：count={len(fblocks)} visible={fvisible}"
            )
        else:
            if flabels != want_labels:
                cond3_ok = False
                cond3_details.append(f"DOM 顺序与原顺序不一致：{flabels} != {want_labels}")
            # 屏幕顺序：按三个块的 x 坐标从左到右核对原顺序。
            by_x = sorted(fblocks, key=lambda b: (b.get("rect") or {}).get("x", 0.0))
            screen_labels = [b.get("label") for b in by_x]
            if screen_labels != want_labels:
                cond3_ok = False
                cond3_details.append(
                    f"屏幕顺序变化：按 x 从左到右应为 {want_labels}，实际 {screen_labels}"
                )
            elif payload_ok:
                # 每个屏幕位置的块标识必须与对应预览项一致。
                for index, block in enumerate(by_x):
                    if block.get("key") != final_metrics[index].get("metricKey"):
                        cond3_ok = False
                        cond3_details.append(
                            f"浏览器标识与预览项不一致：第 {index + 1} 位（按 x）"
                            f"data-region-metric={block.get('key')}，预览 "
                            f"metricKey={final_metrics[index].get('metricKey')}"
                        )
            if screen_labels == want_labels:
                cond3_details.append(f"屏幕顺序与原顺序一致（x 从左到右：{screen_labels}）")
            for block, m_final in zip(fblocks, final_metrics):
                value = _num((m_final or {}).get("value"))
                if value is not None and not _value_in_text(block.get("text") or "", value):
                    cond3_ok = False
                    cond3_details.append(
                        f"「{block.get('label')}」可见文本里没有数值 {value}：text=「{block.get('text')}」"
                    )
            row_ok, row_why = _same_row(frects)
            if not row_ok:
                cond3_ok = False
                cond3_details.append(f"终态未排成一行/有重叠：{row_why}")
            else:
                cond3_details.append(f"终态三块同排不重叠（{row_why}）")
            region_rect = final.get("regionRect")
            if region_rect:
                clip_issues = _clipping_issues(
                    fblocks, region_rect, final.get("panelRect")
                )
                if clip_issues:
                    cond3_ok = False
                    cond3_details.extend(clip_issues)
                else:
                    cond3_details.append("三块均在原卡片边界内，无溢出裁切")
        if not ((final.get("neighbor") or {}).get("visible")):
            cond3_ok = False
            cond3_details.append("重开页后相邻表格不可见")
    checks.append({"condition": "3_final_layout", "ok": cond3_ok,
                   "detail": "；".join(cond3_details) or "终态满足"})

    score = 1.0 if (cond2_ok and cond3_ok and not evidence_issues) else 0.0
    if score == 1.0:
        reason = (
            f"全部条件满足：确认卡页面可操作且确认前草稿保持原样；接受后"
            f"「{target['name']}」三项指标（{'、'.join(want_labels)}）按原顺序、"
            f"原数值完整同排一行、互不重叠、无裁切，相邻表格未变，重开草稿后仍生效。"
        )
        kind = "通过"
    else:
        lines = []
        for c in checks:
            lines.append(f"{'✓' if c['ok'] else '✗'} {c['condition']}：{c['detail']}")
        reason = "；".join(lines)
        kind = "业务红灯"
        # 红灯理由带上决定性事实：页面轮次结果、库里最后回复、追踪异常证据。
        if not has_page_card:
            round_note = (
                "轮次正常结束但未生成确认卡"
                if outcome.get("roundEnded")
                else ("页面出现错误气泡" if outcome.get("errorBubble") else "轮次结果见 outcome")
            )
            exception_hits = [
                f for f in trace.get("failures") or []
                if f.get("suspicious") == "outer-ok-but-exception-in-result"
            ]
            reason = (
                f"【业务红灯】发送原话后页面没有出现可操作的「接受修改」按钮"
                f"（{round_note}），确认前草稿保持原样"
                f"（发送前读回未变={unchanged_start}，接受前读回未变={unchanged_before_accept}）。"
                + (
                    f"本轮未返回结构化错误码，最后助手回复："
                    f"「{(db.get('lastAssistantReply') or '')[:200]}」。"
                    if not edit_error else ""
                )
                + (
                    f"追踪异常证据 {len(exception_hits)} 条"
                    + (
                        f"（如：{exception_hits[0].get('businessMessage')[:120]}）"
                        if exception_hits else ""
                    )
                    + "。"
                    if exception_hits else ""
                )
                + f"traceId={trace_id}。接受后的终态因此未走到，如实保留红灯。"
            )
    return finish(
        score,
        kind,
        reason,
        {
            "traceId": trace_id,
            "editError": edit_error,
            "traceFailures": trace.get("failures") or [],
            "traceExceptionEvidence": trace_exception,
            "lastAssistantReply": db.get("lastAssistantReply"),
        },
    )


class MetricGroupSingleRowMetric(BaseMetric):
    """确定性判分：从实际证据判断通过条件，无模型裁判。"""

    def __init__(self, fixture: dict, evidence: dict, run_dir: Path):
        self.threshold = 1.0
        self.fixture = fixture
        self.evidence = evidence
        self.run_dir = run_dir
        self.score = None
        self.reason = ""

    def measure(self, test_case: LLMTestCase) -> float:
        verdict = _judge(self.fixture, self.evidence)
        self.score = verdict["score"]
        self.reason = verdict["reason"]
        with open(self.run_dir / "verdict.json", "w", encoding="utf-8") as f:
            json.dump(verdict, f, ensure_ascii=False, indent=1, default=str)
        return self.score

    async def a_measure(self, test_case: LLMTestCase) -> float:
        return self.measure(test_case)

    def is_successful(self) -> bool:
        return self.score is not None and self.score >= self.threshold

    @property
    def __name__(self) -> str:
        return "metric_group_single_row"


# --------------------------------------------------------------------------
# pytest + DeepEval 入口
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def mgsr_evidence():
    fixture = _load_fixture()
    # 唯一运行 ID（秒级时间戳 + 短随机后缀）：目录、sessionId、draftId 同源派生，
    # 同一秒重复启动也不会与旧运行产物或旧会话撞名。
    run_id = f"mgsr_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    evidence = _prepare_environment(run_dir, run_id, fixture)
    with open(run_dir / "evidence.json", "w", encoding="utf-8") as f:
        json.dump(evidence, f, ensure_ascii=False, indent=1, default=str)
    yield {"fixture": fixture, "evidence": evidence, "run_dir": run_dir}
    # 收尾：隔离库与追踪都在 run_dir 内，保留作运行产物，不清理。


def test_metric_group_single_row(mgsr_evidence):
    fixture = mgsr_evidence["fixture"]
    evidence = mgsr_evidence["evidence"]
    run_dir = mgsr_evidence["run_dir"]
    summary = {
        "sessionId": evidence.get("sessionId"),
        "draftId": evidence.get("draftId"),
        "baseUrl": evidence.get("baseUrl"),
        "environmentError": evidence.get("environmentError"),
        "catalogIntact": evidence.get("catalogIntact"),
        "agent": evidence.get("agent"),
        "outcome": (evidence.get("flowVars", {}).get("sendAndAccept") or {}).get("outcome"),
        "traceIds": (evidence.get("trace") or {}).get("traceIds"),
        "assistantErrors": (evidence.get("db") or {}).get("assistantErrors"),
    }
    print("\n[mgsr] 运行摘要：")
    print(json.dumps(summary, ensure_ascii=False, indent=1, default=str))

    test_case = LLMTestCase(
        input=fixture["userMessage"],
        actual_output=json.dumps(
            {
                "startState": (evidence.get("flowVars", {}).get("sendAndAccept") or {}).get("startState"),
                "startReadback": {k: v for k, v in ((evidence.get("flowVars", {}).get("sendAndAccept") or {}).get("startReadback") or {}).items() if k != "definition"},
                "outcome": summary["outcome"],
                "draftBeforeAccept": {k: v for k, v in ((evidence.get("flowVars", {}).get("sendAndAccept") or {}).get("draftBeforeAccept") or {}).items() if k != "definition"},
                "finalLayout": (evidence.get("flowVars", {}).get("reopen") or {}).get("finalLayout"),
                "assistantErrors": summary["assistantErrors"],
                "traceIds": summary["traceIds"],
                "agent": summary["agent"],
                "catalogIntact": summary["catalogIntact"],
                "environmentError": summary["environmentError"],
            },
            ensure_ascii=False,
        ),
    )
    metric = MetricGroupSingleRowMetric(fixture, evidence, run_dir)
    assert_test(test_case, [metric])
