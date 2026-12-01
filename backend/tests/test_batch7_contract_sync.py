"""第七批：前端扩展契约镜像必须与后端契约**完全一致**。

契约的权威源是 ``app.services.extended_contract``；前端镜像
``frontend/pages/workbench_extended_contract.js`` 由脚本生成。
本测试保证：**后端改了契约而没重新生成前端镜像时，测试会失败** ——
不会出现「后端字段名改了、前端还按老字段读」这种静默漂移。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_ROOT = _BACKEND_DIR.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.services.extended_contract import (  # noqa: E402
    CONTRACT_VERSION,
    EXTENDED_CHART_KINDS,
    EXTENDED_COMPONENT_TYPES,
    INTERACTION_ACTION_TYPES,
    STATISTICS_GRAINS,
    contract_snapshot,
)

MIRROR = _ROOT / "frontend" / "pages" / "workbench_extended_contract.js"
GENERATOR = _BACKEND_DIR / "scripts" / "gen_extended_contract_js.py"


def _mirror_snapshot() -> dict:
    """从前端镜像里抠出 ``CONTRACT`` 字面量并解析成 dict。"""
    text = MIRROR.read_text(encoding="utf-8")
    marker = "const CONTRACT = "
    start = text.index(marker) + len(marker)
    depth = 0
    end = start
    for index in range(start, len(text)):
        ch = text[index]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = index + 1
                break
    raw = text[start:end]
    return json.loads(raw)


def test_mirror_is_up_to_date() -> None:
    """镜像文件必须与「重新生成的结果」逐字一致。"""
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--check"],
        capture_output=True,
        text=True,
        cwd=str(_ROOT),
    )
    assert result.returncode == 0, (
        "前端契约镜像已过期，请重新生成："
        f"\n{result.stdout}{result.stderr}"
    )


def test_mirror_contract_equals_backend_contract() -> None:
    """镜像里的契约内容与后端契约**逐项相等**。"""
    assert _mirror_snapshot() == contract_snapshot()


def test_contract_covers_required_batches() -> None:
    """第十种图型、四类组件、三类交互、九种粒度都在契约里。"""
    assert len(EXTENDED_CHART_KINDS) == 10
    assert set(EXTENDED_CHART_KINDS) == {
        "STACKED_AREA",
        "SCATTER",
        "BUBBLE",
        "HISTOGRAM",
        "BOXPLOT",
        "HEATMAP",
        "RADAR",
        "GAUGE",
        "WATERFALL",
        "COMBO",
    }
    assert set(EXTENDED_COMPONENT_TYPES) == {"MAP", "GANTT", "DIAGRAM", "PLUGIN"}
    assert set(INTERACTION_ACTION_TYPES) == {
        "FILTER_PARAMETER",
        "DRILL_DOWN",
        "REGISTERED_LINK",
    }
    assert set(STATISTICS_GRAINS) == {
        "RAW",
        "SECOND",
        "MINUTE",
        "HOUR",
        "DAY",
        "WEEK",
        "MONTH",
        "QUARTER",
        "YEAR",
    }


def test_every_chart_kind_declares_channels_and_payload_fields() -> None:
    """每个图型都要说清必填通道与载荷字段 —— 没有就不算契约化。"""
    for kind, entry in EXTENDED_CHART_KINDS.items():
        assert entry["requiredChannels"], f"{kind} 没有声明必填通道"
        assert entry["payloadFields"], f"{kind} 没有声明载荷字段"
        assert entry["planComponentType"], f"{kind} 没有对应的方案组件类型"
        assert entry["exportSupport"], f"{kind} 没有声明导出支持"


def test_contract_version_matches_mirror() -> None:
    """版本号一致（前端能据此判断自己是不是旧镜像）。"""
    assert _mirror_snapshot()["version"] == CONTRACT_VERSION
