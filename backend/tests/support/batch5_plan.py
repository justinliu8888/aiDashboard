"""第五批的**方案样例**（参数面板 + 范围 / 窗口 / 粒度 / 比较 / 过滤）。

为什么单独放一个文件
------------------
与第四批同理：验收要反复用到**同一份**方案 —— 出定义、出载荷、试做
第五批的能力、核对「改了口径数值跟着变」，全都从这份方案出发。

放在 ``support/`` 下（不是测试文件）是因为：
* 探针脚本也要用它 —— 探针与单测跑的是**同一份**方案；
* 它是**输入**，不是断言 —— 断言写在 ``test_batch5_context.py`` 里。

**方案里能写什么**：面板参数定义（``parameters``）、面板绑定
（``fieldBindings.parameterRefs`` / ``targetRegionIds`` / ``applyMode``）、
条件样式（``conditionalStyles``）。执行层的口径（范围 / 窗口 / 粒度 /
比较 / 过滤）**不写在方案里** —— 那是编辑能力的事。
"""

from __future__ import annotations

from typing import Any


#: 第五批验收用方案：八个板块，覆盖说明书第 2 步要的那份报表。
BATCH5_PLAN: dict[str, Any] = {
    "id": "plan_b5",
    "revision": 1,
    "topic": "机房参数与统计日报",
    "requirements": {
        "metrics": [],
        "subject": "machine_room / room_a",
        "timeRange": "最近一个完整自然日",
        "exclusions": [],
        "grainUnit": "HOUR",
    },
    "sections": [
        {
            "id": "section_params",
            "title": "查询参数",
            "metricIntents": [],
            "componentType": "parameter_panel",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": {
                "parameterRefs": ["耗电提醒阈值"],
                "targetRegionIds": ["region_device_detail"],
                "applyMode": "ON_SUBMIT",
            },
            "parameters": [
                {
                    "name": "耗电提醒阈值",
                    "type": "NUMBER",
                    "label": "耗电提醒阈值",
                    "required": True,
                    "defaultValue": 600,
                    "constraints": {"minimum": 0, "maximum": 10000},
                }
            ],
        },
        {
            "id": "section_stat",
            "title": "统计说明",
            "metricIntents": [],
            "componentType": "text",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": None,
        },
        {
            "id": "section_total",
            "title": "总耗电",
            "metricIntents": ["总耗电"],
            "componentType": "metric_card",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": None,
        },
        {
            "id": "section_device_detail",
            "title": "设备耗电明细",
            "metricIntents": ["设备耗电"],
            "componentType": "table",
            "displayIntent": None,
            "columns": [
                {
                    "id": "col_device_name",
                    "label": "设备名称",
                    "fieldRef": "deviceName",
                    "valueType": "TEXT",
                    "format": {"kind": "TEXT"},
                },
                {
                    "id": "col_energy",
                    "label": "耗电量",
                    "fieldRef": "energyKwh",
                    "valueType": "NUMBER",
                    "format": {"kind": "NUMBER", "precision": 1, "unitLabel": "kWh"},
                },
                {
                    "id": "col_status",
                    "label": "状态",
                    "fieldRef": "deviceStatus",
                    "valueType": "TEXT",
                    "format": {"kind": "TEXT"},
                },
            ],
            "fieldBindings": None,
            "conditionalStyles": [
                {
                    "id": "rule_energy_alert",
                    "name": "耗电提醒",
                    "target": "CELL",
                    "fieldRef": "energyKwh",
                    "condition": {
                        "type": "CONDITION",
                        "left": {"type": "FIELD", "fieldRef": "energyKwh"},
                        "operator": "GT",
                        "operands": [
                            {
                                "type": "PARAMETER",
                                "parameterRef": "耗电提醒阈值",
                            }
                        ],
                    },
                    "style": {"textColor": "#dc2626"},
                }
            ],
        },
        {
            "id": "section_trend",
            "title": "耗电趋势",
            "metricIntents": ["设备耗电"],
            "componentType": "line_chart",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": None,
        },
        {
            "id": "section_compare",
            "title": "耗电比较",
            "metricIntents": ["总耗电"],
            "componentType": "metric_card",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": None,
            # 第五批：比较周期声明（和前一个自然日比，两期同一批设备）。
            "comparisons": [
                {
                    "kind": "PREVIOUS_CALENDAR_PERIOD",
                    "unit": "DAY",
                    "offset": -1,
                    "alignment": "CALENDAR_BOUNDARY",
                    "cohort": "SAME_OBJECT_SET",
                }
            ],
        },
        {
            "id": "section_key_devices",
            "title": "重点设备",
            "metricIntents": ["设备耗电"],
            "componentType": "table",
            "displayIntent": None,
            "columns": [
                {
                    "id": "col_key_device_name",
                    "label": "设备名称",
                    "fieldRef": "deviceName",
                    "valueType": "TEXT",
                    "format": {"kind": "TEXT"},
                },
                {
                    "id": "col_key_energy",
                    "label": "耗电量",
                    "fieldRef": "energyKwh",
                    "valueType": "NUMBER",
                    "format": {"kind": "NUMBER", "precision": 1, "unitLabel": "kWh"},
                },
            ],
            "fieldBindings": None,
        },
        {
            "id": "section_summary",
            "title": "口径摘要",
            "metricIntents": [],
            "componentType": "text",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": None,
        },
    ],
}

#: 预览上下文（与第四批同一套口径）。
BATCH5_PREVIEW_CONTEXT: dict[str, Any] = {
    "definitionId": "plan_b5",
    "definitionVersion": 1,
    "timezone": "Asia/Shanghai",
    "anchorTime": "2026-11-16T08:00:00+08:00",
    "windowStart": "2026-11-15T00:00:00+08:00",
    "windowEnd": "2026-11-16T00:00:00+08:00",
    "grainUnit": "HOUR",
    "generatorVersion": "simulated-data/1",
}

#: 区域 id → 板块标题。
REGION_IDS: dict[str, str] = {
    "查询参数": "region_1",
    "统计说明": "region_2",
    "总耗电": "region_3",
    "设备耗电明细": "region_4",
    "耗电趋势": "region_5",
    "耗电比较": "region_6",
    "重点设备": "region_7",
    "口径摘要": "region_8",
}

#: 参数名 → 定义里的键。
PARAMETER_NAME = "耗电提醒阈值"


def plan_copy() -> dict[str, Any]:
    """一份**可改**的方案副本（测试与探针各自改自己的那份）。"""
    import copy

    return copy.deepcopy(BATCH5_PLAN)


__all__ = [
    "BATCH5_PLAN",
    "BATCH5_PREVIEW_CONTEXT",
    "PARAMETER_NAME",
    "REGION_IDS",
    "plan_copy",
]
