"""metric_group_single_row 隔离会话播种：还原 sess_8311596a7304 的修改前现场。

从 fixture（10998 草稿 + 冻结 previewContext + 用户原话）种出一条**全新**测试
会话：草稿、快照（含 previewContext）、无待确认计划、输入自由（与原会话
questions=[] 一致）。绝不预填任何修改计划 —— 候选必须由真实自然语言入口产生。

每次运行由评测入口派生唯一的 sessionId / draftId / 独立数据库，因此这里**不做**
任何删除（不删同名草稿、不用 SQL 清旧消息）—— 撞名在源头就不会发生。

用法（隔离环境变量由评测入口统一传）：

    AI_SESSION_DB_PATH=/path/run.db \
    MGS_SESSION_ID=sess_mgsr_xxx MGS_DRAFT_ID=draft_mgsr_xxx \
    python Evaluation/metric_group_single_row/seed_metric_group_single_row.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR))

FIXTURE_PATH = Path(__file__).resolve().parent / "fixture_metric_group_single_row.json"

STATE = "USER_EDITING_TEMPLATE"


def _guard_db_path() -> Path:
    """导入业务服务**之前**确认隔离库路径属于本次评测运行目录。"""
    raw = os.environ.get("AI_SESSION_DB_PATH")
    if not raw:
        raise SystemExit("[mgsr-seed] 终止：AI_SESSION_DB_PATH 未设置。")
    db_path = Path(raw).expanduser().resolve()
    eval_root = (BACKEND_DIR / "Evaluation" / "run_artifacts").resolve()
    if eval_root not in db_path.parents:
        raise SystemExit(
            "[mgsr-seed] 终止：AI_SESSION_DB_PATH 不在评测运行目录内 "
            f"({db_path} 不属于 {eval_root})。评测绝不写业务库。"
        )
    return db_path


def _load_fixture() -> dict:
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        return json.load(f)


def main() -> int:
    _guard_db_path()
    session_id = os.environ.get("MGS_SESSION_ID")
    draft_id = os.environ.get("MGS_DRAFT_ID")
    if not session_id or not draft_id:
        raise SystemExit("需要 MGS_SESSION_ID 与 MGS_DRAFT_ID 环境变量。")

    fixture = _load_fixture()
    definition = fixture["definition"]
    conversation_id = "conv_" + session_id.removeprefix("sess_")

    from app.services.draft_workspace import draft_workspace
    from app.services.session_service import session_service

    policy = None
    try:
        from app.services.report_policy_service import build_report_policy

        policy = build_report_policy(definition)
    except Exception:  # noqa: BLE001 — 策略可选， fixture 未带也能跑
        policy = None

    draft_workspace.create_draft(
        draft_id,
        session_id=session_id,
        name=fixture["reportName"],
        definition=definition,
    )

    snapshot: dict = {
        "definition": definition,
        "draftId": draft_id,
        # 冻结的示意上下文（10998 原样）：时间窗稳定，试运行预览核验按它跑。
        "previewContext": fixture["frozenPreviewContext"],
    }
    if policy is not None:
        snapshot["policy"] = policy.model_dump(mode="json")

    session_service.repository.upsert_session(
        session_id=session_id, state=STATE, snapshot=snapshot,
    )
    # 原现场没有任何待确认计划 / 菜单（10998 的 questions=[]）：
    # 输入自由，用户直接发修改原话。
    session_service.clear_pending_plan(session_id)
    session_service.repository.set_pending_choice(session_id, None)

    session_service.repository.append_message(
        session_id=session_id,
        role="assistant",
        content=(
            "已按第 1 版方案生成报表草稿。右侧这份报表用系统生成的**模拟业务数据**"
            "渲染。可以直接在下面输入修改要求，确认卡核对后才会更新草稿。"
        ),
        payload={
            "conversationId": conversation_id,
            "state": STATE,
            "reply": "报表草稿已生成，右侧可以直接编辑。",
            "questions": [],
            "uiActions": ["template_editing"],
            "domainObjects": {"reportDefinitionDraft": definition},
        },
    )
    print(
        f"[seed] sessionId={session_id} conversationId={conversation_id} "
        f"draftId={draft_id} db={os.environ.get('AI_SESSION_DB_PATH')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
