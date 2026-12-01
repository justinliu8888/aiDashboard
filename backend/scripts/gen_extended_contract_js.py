#!/usr/bin/env python3
"""把 ``extended_contract`` 的快照**生成**成前端镜像。

前端不能同步读 Python 文件，所以有一份 JS 镜像
（``frontend/pages/workbench_extended_contract.js``）。它**不是手写的** ——
由本脚本从后端契约生成，并由 ``test_batch7_contract_sync.py`` 保证
「重新生成结果 == 仓库里的文件」。改了契约就重跑本脚本。

用法::

    python backend/scripts/gen_extended_contract_js.py          # 写文件
    python backend/scripts/gen_extended_contract_js.py --check  # 只检查是否一致
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_ROOT = _BACKEND_DIR.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.services.extended_contract import contract_snapshot  # noqa: E402

TARGET = _ROOT / "frontend" / "pages" / "workbench_extended_contract.js"

_HEADER = """// 前端扩展契约镜像（**自动生成，不要手改**）。
//
// 生成器：backend/scripts/gen_extended_contract_js.py
// 权威源：backend/app/services/extended_contract.py
// 同步校验：backend/tests/test_batch7_contract_sync.py
//
// 改动契约的流程：先改 Python 契约 → 重新生成本文件 → 跑同步测试。
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.WorkbenchExtendedContract = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const CONTRACT = %s;

  return {
    CONTRACT,
    version: CONTRACT.version,
    chartKinds: CONTRACT.chartKinds,
    componentTypes: CONTRACT.componentTypes,
    interactionActions: CONTRACT.interactionActions,
    grains: CONTRACT.grains,
    grainAlignments: CONTRACT.grainAlignments,
    comparisonCohorts: CONTRACT.comparisonCohorts,
    channels: CONTRACT.channels,

    /** 图型 → 载荷必须有的键。 */
    payloadFields: function (chartKind) {
      const entry = CONTRACT.chartKinds[String(chartKind || "").toUpperCase()];
      return entry ? entry.payloadFields.slice() : [];
    },

    /** 图型 → 必填通道。 */
    requiredChannels: function (chartKind) {
      const entry = CONTRACT.chartKinds[String(chartKind || "").toUpperCase()];
      return entry ? entry.requiredChannels.slice() : [];
    },

    /** 载荷形状（前端渲染器分派键）。 */
    shapeOf: function (chartKind) {
      const entry = CONTRACT.chartKinds[String(chartKind || "").toUpperCase()];
      return entry ? entry.shape : "";
    },

    /** 组件类型 → 载荷形状。 */
    componentShapeOf: function (componentType) {
      const entry = CONTRACT.componentTypes[String(componentType || "").toUpperCase()];
      return entry ? entry.payloadShape : "";
    },
  };
});
"""


def render() -> str:
    snapshot = contract_snapshot()
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True)
    return _HEADER % payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="只检查，不写文件")
    args = parser.parse_args()

    text = render()
    if args.check:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current != text:
            print("契约镜像与后端契约不一致，请重新生成：")
            print("  python backend/scripts/gen_extended_contract_js.py")
            return 1
        print("契约镜像一致。")
        return 0

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(text, encoding="utf-8")
    print(f"已生成：{TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
