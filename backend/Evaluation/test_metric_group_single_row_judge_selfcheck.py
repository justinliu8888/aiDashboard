"""metric_group_single_row 评分器自验（不碰浏览器/后端，纯确定性）。

用与浏览器真实产物**同结构**的合成证据验证 `_judge` 的判分行为（20261127 第三轮口径）：
  1. 合格正例：原指标（原始 metricKey）、原数值，确认后已提交，重开后完整同排 → 1 分；
  2. 只换第一项数据身份（终态定义/实际预览/浏览器标识同步替换，标签、数值、布局不变）→ 0 分，理由=指标身份变化；
  3. 只交换首尾指标的屏幕 x 坐标（DOM 顺序不变）→ 0 分，理由=屏幕顺序变化；
  4. 三项同排但最后一项移出卡片右边界 → 0 分，理由=溢出；
  5. 只移除 finalLayout.regionRect → 取证不完整；
  6. 只新增一张无关卡片 → 0 分，理由=非目标区域发生变化。
另保留回归项：数值变占位符 → 0 分；浏览器超时+库内权威错误 → 业务红灯+取证缺口；
trace 采集器抓「外层 ok 但返回内容记异常」的事件。

运行（从 backend 目录）：

    Evaluation/.venv/bin/deepeval test run Evaluation/test_metric_group_single_row_judge_selfcheck.py
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

from test_metric_group_single_row import _judge, _load_fixture  # noqa: E402

FIXTURE = _load_fixture()
TARGET = FIXTURE["target"]

#: 原始标识（来自起始草稿接口返回的实际预览）：本题以原始 metricKey 为准。
ORIGINAL_KEYS = list(TARGET["metricKeys"])
ORIGINAL_VALUES = [62.2, 5.0, 64.5]

REGION_RECT = {"x": 100.0, "y": 200.0, "w": 640.0, "h": 140.0, "visible": True}
PANEL_RECT = {"x": 80.0, "y": 0.0, "w": 700.0, "h": 800.0, "visible": True}


def _start_preview_metrics() -> list[dict]:
    return [
        {
            "metricKey": ORIGINAL_KEYS[index],
            "label": TARGET["metricLabels"][index],
            "kind": "generic",
            "unit": "",
            "value": ORIGINAL_VALUES[index],
            "precision": 1,
            "capabilityPending": True,
            "bindingKind": "simulated",
            "simulatedId": TARGET["simulatedIds"][index],
        }
        for index in range(3)
    ]


def _final_preview_metrics(values=None, keys=None, placeholder=False) -> list[dict]:
    values = values if values is not None else ORIGINAL_VALUES
    keys = keys if keys is not None else ORIGINAL_KEYS
    return [
        {
            "metricKey": keys[index],
            "id": f"m_{index + 1}",
            "label": TARGET["metricLabels"][index],
            "kind": "generic",
            "unit": "",
            "value": None if placeholder else values[index],
            "precision": 1,
            "capabilityPending": False,
            **({"placeholderOnly": True} if placeholder else {}),
        }
        for index in range(3)
    ]


def _final_definition(values=None, keys=None, placeholder=False, extra_card=False) -> dict:
    definition = copy.deepcopy(FIXTURE["definition"])
    region = _region(definition, TARGET["regionId"])
    component = region["component"]
    group_component = {
        key: value for key, value in component.items() if key not in ("type", "metric")
    }
    group_component["type"] = "METRIC_GROUP"
    group_component["arrangement"] = {
        "mode": "GRID", "columns": 3, "direction": "HORIZONTAL",
        "gap": {"value": 16, "unit": "PX"},
    }
    effective_keys = keys if keys is not None else ORIGINAL_KEYS
    group_component["metrics"] = [
        {
            "id": f"m_{index + 1}",
            "label": TARGET["metricLabels"][index],
            "fieldRef": effective_keys[index],
            "format": {"kind": "NUMBER", "precision": 1, "unitLabel": ""},
            "comparisonFieldRef": None,
            "iconRef": None,
        }
        for index in range(3)
    ]
    region["component"] = group_component
    definition["metadata"]["revision"] = 1  # 接受后推进一次（业务链版本号）
    if extra_card:
        definition["regions"] = definition["regions"] + [
            {
                "id": "region_extra",
                "name": "多出来的无关卡片",
                "role": "SUMMARY",
                "component": {"type": "TEXT", "text": "不该出现"},
                "layout": {"placement": {"type": "GRID", "column": 1, "row": 9,
                                         "columnSpan": 4, "rowSpan": 1}},
            }
        ]
    return definition


def _region(definition: dict, region_id: str) -> dict:
    return next(r for r in definition["regions"] if r["id"] == region_id)


def _final_readback(values=None, keys=None, placeholder=False, extra_card=False) -> dict:
    definition = _final_definition(values=values, keys=keys, placeholder=placeholder,
                                   extra_card=extra_card)
    payload_regions = [
        {
            "regionId": TARGET["regionId"],
            "payload": {"metrics": _final_preview_metrics(values=values, keys=keys,
                                                          placeholder=placeholder)},
        },
        {
            "regionId": TARGET["neighborRegionId"],
            "payload": {"rows": []},
        },
    ]
    return {
        "draftId": "draft_mgsr_selfcheck",
        "revision": 2,
        "definition": definition,
        "reportPreviewPayload": {"regions": payload_regions},
    }


def _final_blocks(keys=None, texts_values=None, x_positions=None,
                  placeholder=False) -> list[dict]:
    keys = keys if keys is not None else ORIGINAL_KEYS
    values = ORIGINAL_VALUES if texts_values is None else texts_values
    xs = x_positions if x_positions is not None else [110.0, 320.0, 530.0]
    blocks = []
    for index in range(3):
        shown = "—" if placeholder else values[index]
        blocks.append(
            {
                "key": keys[index],
                "label": TARGET["metricLabels"][index],
                "text": f"{TARGET['metricLabels'][index]} {shown}",
                "rect": {"x": xs[index], "y": 210.0, "w": 200.0, "h": 120.0,
                         "visible": True},
            }
        )
    return blocks


def _golden_evidence() -> dict:
    definition = FIXTURE["definition"]
    return {
        "caseId": FIXTURE["caseId"],
        "environmentError": None,
        "catalogIntact": True,
        "flowVars": {
            "sendAndAccept": {
                "startState": {
                    "sessionState": "USER_EDITING_TEMPLATE",
                    "draftId": "draft_mgsr_selfcheck",
                    "componentType": "METRIC_CARD",
                    "regionVisible": True,
                    "regionRect": REGION_RECT,
                    "metricBlocks": [
                        {"key": ORIGINAL_KEYS[index],
                         "label": TARGET["metricLabels"][index],
                         "text": f"{TARGET['metricLabels'][index]} {ORIGINAL_VALUES[index]}",
                         "rect": {"x": 110.0 + 100.0 * (index % 2),
                                  "y": 470.0 + (88.0 if index == 2 else 0.0),
                                  "w": 90.0, "h": 80.0, "visible": True}}
                        for index in range(3)
                    ],
                    "panelRect": PANEL_RECT,
                    "viewport": {"w": 1440, "h": 813},
                },
                "startReadback": {
                    "ok": True, "status": 200, "revision": 1,
                    "definition": copy.deepcopy(definition),
                    "targetPreviewMetrics": _start_preview_metrics(),
                },
                "sent": {"sent": True, "sendDisabledBefore": False,
                         "inputDisabledAfter": True, "valueLength": 0},
                "outcome": {
                    "done": True, "hasCard": True, "pageConfirmed": True,
                    "planId": "plan_selfcheck_1",
                    "targetLabel": "「核心巡检指标总览」",
                    "changeSummary": "改为多指标组并横向排成一行",
                },
                "draftBeforeAccept": {
                    "ok": True, "status": 200, "revision": 1,
                    "definition": copy.deepcopy(definition),
                    "targetPreviewMetrics": _start_preview_metrics(),
                },
                "accept": {"clicked": True, "planId": "plan_selfcheck_1"},
                "afterAccept": {"applied": True, "chatTail": ""},
            },
            "reopen": {
                "finalLayout": {
                    "sessionState": "USER_EDITING_TEMPLATE",
                    "componentType": "METRIC_GROUP",
                    "regionVisible": True,
                    "regionRect": REGION_RECT,
                    "metricBlocks": _final_blocks(),
                    "neighbor": {"visible": True, "name": TARGET["neighborName"],
                                 "rect": {"x": 100.0, "y": 360.0, "w": 640.0, "h": 200.0,
                                          "visible": True}},
                    "panelRect": PANEL_RECT,
                    "viewport": {"w": 1440, "h": 813},
                },
            },
        },
        "serverReadback": {"draft": _final_readback(),
                           "session": {"state": "USER_EDITING_TEMPLATE"}},
        "db": {
            "dbReadable": True,
            "userMessages": [FIXTURE["userMessage"]],
            "assistantErrors": [],
            "pendingEditPlanPresent": False,
            "sessionState": "USER_EDITING_TEMPLATE",
        },
        "trace": {
            "traceFile": "(selfcheck)",
            "traceIds": ["trace_selfcheck_golden"],
            "failures": [],
            "eventCount": 42,
        },
        "agent": {
            "impl": "AgentScopeReportAgent", "provider": "selfcheck",
            "model": "selfcheck", "fakeUsed": False,
            "logLines": ["impl=AgentScopeReportAgent"],
        },
    }


# --------------------------------------------------------------------------
# 场景 1：合格正例（原指标、原数值、已提交、重开完整同排）→ 1 分
# --------------------------------------------------------------------------

def test_selfcheck_golden_scores_one():
    verdict = _judge(FIXTURE, _golden_evidence())
    assert verdict["score"] == 1.0, verdict["reason"]
    assert verdict["kind"] == "通过", verdict["reason"]
    assert all(c["ok"] for c in verdict["checks"]), verdict["reason"]


# --------------------------------------------------------------------------
# 场景 2：只换第一项数据身份（标签/数值/布局不变）→ 0 分，理由=指标身份变化
# --------------------------------------------------------------------------

def test_selfcheck_identity_swap_scores_zero():
    evidence = _golden_evidence()
    swapped_key = "deviceActiveCount"
    keys = list(ORIGINAL_KEYS)
    keys[0] = swapped_key
    # 终态定义、实际预览、浏览器标识同步替换；起始证据保持原样。
    readback = _final_readback(keys=keys)
    evidence["serverReadback"]["draft"] = readback
    blocks = evidence["flowVars"]["reopen"]["finalLayout"]["metricBlocks"]
    blocks[0]["key"] = swapped_key
    verdict = _judge(FIXTURE, evidence)
    assert verdict["score"] == 0.0, verdict["reason"]
    assert verdict["kind"] == "业务红灯", verdict["reason"]
    assert "指标身份变化" in verdict["reason"], verdict["reason"]
    assert "metric.generic.section_1_1" in verdict["reason"], verdict["reason"]


# --------------------------------------------------------------------------
# 场景 3：只交换首尾指标的屏幕 x 坐标（DOM 顺序不变）→ 0 分，理由=屏幕顺序变化
# --------------------------------------------------------------------------

def test_selfcheck_screen_order_swap_scores_zero():
    evidence = _golden_evidence()
    blocks = evidence["flowVars"]["reopen"]["finalLayout"]["metricBlocks"]
    # DOM 顺序、标识、标签都不动，只换首尾两块的屏幕 x。
    blocks[0]["rect"]["x"], blocks[2]["rect"]["x"] = blocks[2]["rect"]["x"], blocks[0]["rect"]["x"]
    verdict = _judge(FIXTURE, evidence)
    assert verdict["score"] == 0.0, verdict["reason"]
    assert verdict["kind"] == "业务红灯", verdict["reason"]
    assert "屏幕顺序变化" in verdict["reason"], verdict["reason"]


# --------------------------------------------------------------------------
# 场景 4：三项同排但最后一项移出卡片右边界 → 0 分，理由=溢出
# --------------------------------------------------------------------------

def test_selfcheck_clipping_scores_zero():
    evidence = _golden_evidence()
    blocks = evidence["flowVars"]["reopen"]["finalLayout"]["metricBlocks"]
    # 第三块右缘 560+200=760 超出区域右缘 740 → 溢出（仍同排、不重叠）
    blocks[2]["rect"] = {"x": 560.0, "y": 210.0, "w": 200.0, "h": 120.0, "visible": True}
    verdict = _judge(FIXTURE, evidence)
    assert verdict["score"] == 0.0, verdict["reason"]
    assert verdict["kind"] == "业务红灯", verdict["reason"]
    assert "溢出" in verdict["reason"], verdict["reason"]
    # 同排本身仍然成立（裁切是独立判据）
    assert "终态三块同排不重叠" in verdict["reason"], verdict["reason"]


# --------------------------------------------------------------------------
# 场景 5：只移除 finalLayout.regionRect → 报告取证不完整
# --------------------------------------------------------------------------

def test_selfcheck_missing_region_rect_reports_evidence_problem():
    evidence = _golden_evidence()
    del evidence["flowVars"]["reopen"]["finalLayout"]["regionRect"]
    verdict = _judge(FIXTURE, evidence)
    assert verdict["score"] == 0.0
    assert verdict["kind"] == "取证问题", verdict["reason"]
    assert verdict["reason"].startswith("【取证问题】"), verdict["reason"]
    assert "regionRect" in verdict["reason"], verdict["reason"]


# --------------------------------------------------------------------------
# 场景 6：只新增一张无关卡片 → 0 分，理由=非目标区域发生变化
# --------------------------------------------------------------------------

def test_selfcheck_extra_card_scores_zero():
    evidence = _golden_evidence()
    evidence["serverReadback"]["draft"] = _final_readback(extra_card=True)
    verdict = _judge(FIXTURE, evidence)
    assert verdict["score"] == 0.0, verdict["reason"]
    assert verdict["kind"] == "业务红灯", verdict["reason"]
    assert "非目标区域发生变化" in verdict["reason"], verdict["reason"]


# --------------------------------------------------------------------------
# 回归项 A：原数值变成占位符 → 0 分
# --------------------------------------------------------------------------

def test_selfcheck_placeholder_scores_zero():
    evidence = _golden_evidence()
    evidence["serverReadback"]["draft"] = _final_readback(placeholder=True)
    blocks = evidence["flowVars"]["reopen"]["finalLayout"]["metricBlocks"]
    for index, block in enumerate(blocks):
        block["text"] = f"{TARGET['metricLabels'][index]} —"
    verdict = _judge(FIXTURE, evidence)
    assert verdict["score"] == 0.0, verdict["reason"]
    assert "占位符" in verdict["reason"], verdict["reason"]


# --------------------------------------------------------------------------
# 回归项 B：浏览器超时但库里有权威 EDIT 错误 → 业务红灯 + 取证缺口另列
# --------------------------------------------------------------------------

def test_selfcheck_browser_timeout_with_db_error_is_business_red():
    evidence = _golden_evidence()
    evidence["flowVars"]["sendAndAccept"]["outcome"] = None
    evidence["flowVars"]["sendAndAccept"]["draftBeforeAccept"] = None
    evidence["flowVars"]["reopen"]["finalLayout"] = {"finalTimeout": True}
    evidence["serverReadback"]["draft"] = None
    evidence["db"]["assistantErrors"] = [
        {
            "messageId": 3,
            "code": "EDIT_TRIAL_FAILED",
            "message": "本次编辑没有完成：修改计划在预执行校验时没有通过，原草稿保持不变。可以调整要求后重试。",
        }
    ]
    verdict = _judge(FIXTURE, evidence)
    assert verdict["score"] == 0.0
    assert verdict["kind"] == "业务红灯", verdict["reason"]
    assert "EDIT_TRIAL_FAILED" in verdict["reason"], verdict["reason"]
    assert "取证缺口" in verdict["reason"], verdict["reason"]
    assert "真实流程尚未验证接受后的结果" in verdict["reason"], verdict["reason"]


# --------------------------------------------------------------------------
# 回归项 C：trace 里外层 ok 但返回内容记异常的事件必须被采集到
# --------------------------------------------------------------------------

def test_selfcheck_trace_collector_catches_outer_ok_exception(tmp_path):
    from test_metric_group_single_row import _collect_trace_evidence

    trace_dir = tmp_path / "edit-trace"
    trace_dir.mkdir()
    event_ok_outer = {
        "eventId": "evt_1", "sessionId": "sess_x", "traceId": "trace_x",
        "name": "submit_edit_plan", "stage": "tool_call", "status": "ok",
        "businessOk": None,
        "businessMessage": "cannot access local variable 'field_values' where it is not associated with a value",
    }
    event_normal = {
        "eventId": "evt_2", "sessionId": "sess_x", "traceId": "trace_x",
        "name": "SET_METRIC_GROUP", "stage": "trial", "status": "ok",
        "businessOk": True, "businessMessage": "已设为多指标组",
    }
    with open(trace_dir / "edit-trace.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps(event_ok_outer, ensure_ascii=False) + "\n")
        f.write(json.dumps(event_normal, ensure_ascii=False) + "\n")
    evidence = _collect_trace_evidence(trace_dir, "sess_x")
    names = [f["name"] for f in evidence["failures"]]
    assert "submit_edit_plan" in names
    suspicious = [f for f in evidence["failures"] if f.get("suspicious")]
    assert len(suspicious) == 1
    assert "field_values" in suspicious[0]["businessMessage"]
    assert "SET_METRIC_GROUP" not in names
