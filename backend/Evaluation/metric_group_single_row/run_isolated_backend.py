"""metric_group_single_row 隔离后端启动入口。

职责（顺序不可换）：
  1. 在导入任何业务模块**之前**校验 AI_SESSION_DB_PATH 属于本次评测运行目录
     （backend/Evaluation/run_artifacts/<run>/），缺失或指错目录直接终止 ——
     绝不允许评测写业务库。
  2. 把能力目录生成物 ``capability_catalog_service.CATALOG_PATH`` 指到本次运行目录。
     ``app.main`` 导入时会 ``ensure_catalog_fresh(force=True)`` 改写生成物；不重定向
     就会改写业务目录里已跟踪的
     ``app/agents/prompts/capability_catalog.generated.md``（20261127 run1~run3 实测）。
  3. 之后再导入 ``app.main`` 并程序化启动 uvicorn（真实 AgentScope 由
     ``AGENT_IMPL=agentscope`` 显式指定，不依赖 .env 默认）。

由 ``test_metric_group_single_row.py`` 以业务解释器启动；本脚本不读不写任何
Evaluation 之外的路径。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
EVAL_DIR = BACKEND_DIR / "Evaluation"


def _guard_db_path() -> Path:
    raw = os.environ.get("AI_SESSION_DB_PATH")
    if not raw:
        raise SystemExit("[mgsr-launch] 终止：AI_SESSION_DB_PATH 未设置。")
    db_path = Path(raw).expanduser().resolve()
    eval_root = (EVAL_DIR / "run_artifacts").resolve()
    if eval_root not in db_path.parents:
        raise SystemExit(
            "[mgsr-launch] 终止：AI_SESSION_DB_PATH 不在评测运行目录内 "
            f"({db_path} 不属于 {eval_root})。评测绝不写业务库。"
        )
    return db_path


def main() -> int:
    db_path = _guard_db_path()

    # 守卫通过后才把业务后端加进 import 路径（插入 sys.path 本身不触发业务导入）。
    sys.path.insert(0, str(BACKEND_DIR))

    import app.services.capability_catalog_service as catalog_service

    run_dir = db_path.parent
    catalog_service.CATALOG_PATH = run_dir / "capability_catalog.generated.md"

    # 这一步之后 app.main 的导入期刷新只会写运行目录里的副本。
    import uvicorn
    from app.main import app  # noqa: F401 — 导入即完成启动期同步

    host = os.environ.get("MGS_HOST", "127.0.0.1")
    port = os.environ["MGS_PORT"]
    uvicorn.run(app, host=host, port=int(port), log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
