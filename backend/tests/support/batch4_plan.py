"""第四批的**方案样例**（八类组件各一段）。

为什么单独放一个文件
------------------
第四批的验收要反复用到**同一份**方案：出定义、出载荷、试做八项能力、
核对「改了展示没改数值」，全都从这份方案出发。

放在 ``support/`` 下（不是测试文件）是因为：
* 探针脚本 ``scripts/batch4_probe.py`` 也要用它 —— 探针与单测跑的是
  **同一份**方案，探针看到的和单测断言的才是同一件事；
* 它是**输入**，不是断言 —— 断言写在 ``test_batch4_components.py`` 里。

**字段绑定只取登记过的**（``report_component_registry``）：图片资产、
图例符号、矩阵 / 透视 / 时间线 / 重复区的字段都在那里登记，
这里不另立一套取值域。
"""

from __future__ import annotations

from typing import Any


#: 第四批验收用方案：九个板块，八类新组件全在里面。
BATCH4_PLAN: dict[str, Any] = {
    "id": "plan_b4",
    "revision": 1,
    "topic": "机房运行展示日报",
    "requirements": {
        "metrics": [],
        "subject": "machine_room / room_a",
        "timeRange": "最近一个完整自然日",
        "exclusions": [],
        "grainUnit": "DAY",
    },
    "sections": [
        {
            "id": "section_intro",
            "title": "日报说明",
            "metricIntents": [],
            "componentType": "text",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": None,
        },
        {
            "id": "section_image",
            "title": "机房示意图",
            "metricIntents": [],
            "componentType": "image",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": {
                "assetRef": "machine_room_layout",
                "alt": "机房布局示意",
                "fit": "CONTAIN",
                "caption": "机房布局，仅供示意",
            },
        },
        {
            "id": "section_legend",
            "title": "状态图例",
            "metricIntents": [],
            "componentType": "legend",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": {
                "legendItems": [
                    {"label": "正常", "color": "#16a34a"},
                    {"label": "关注", "color": "#d97706"},
                    {"label": "异常", "color": "#dc2626"},
                ]
            },
        },
        {
            "id": "section_divider",
            "title": "内容分隔线",
            "metricIntents": [],
            "componentType": "divider",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": {"dividerOrientation": "HORIZONTAL"},
        },
        {
            "id": "section_spacer",
            "title": "段间留白",
            "metricIntents": [],
            "componentType": "spacer",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": {"spacerSize": 24},
        },
        {
            "id": "section_repeater",
            "title": "逐设备概览",
            "metricIntents": [],
            "componentType": "repeater",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": {
                "groupFields": ["deviceName"],
                # 子模板的键是 ``repeaterChildren``（定义构造器认这一个）。
                "repeaterChildren": [
                    {"type": "text", "title": "设备名称", "text": "{{deviceName}}"},
                    {
                        "type": "metric_card",
                        "title": "耗电量",
                        "fieldRef": "energyKwh",
                        "label": "耗电量",
                        "unit": "kWh",
                        "precision": 1,
                    },
                ],
            },
        },
        {
            "id": "section_timeline",
            "title": "运行事件",
            "metricIntents": [],
            "componentType": "timeline",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": {
                "timeFieldRef": "eventTime",
                "labelFieldRef": "eventName",
                "categoryFieldRef": "eventCategory",
            },
        },
        {
            "id": "section_matrix",
            "title": "设备时段矩阵",
            "metricIntents": [],
            "componentType": "matrix",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": {
                "rowFieldRef": "deviceName",
                "columnFieldRef": "timeSlot",
                "valueFieldRef": "energyKwh",
                "format": {"kind": "NUMBER", "precision": 1, "unitLabel": "kWh"},
            },
        },
        {
            "id": "section_pivot",
            "title": "机房设备透视",
            "metricIntents": [],
            "componentType": "pivot_table",
            "displayIntent": None,
            "columns": [],
            "fieldBindings": {
                "rowDimensions": ["roomName", "deviceName"],
                "columnDimensions": ["date"],
                "valueFields": ["energyKwh", "alarmCount"],
                "formats": {
                    "energyKwh": {"kind": "NUMBER", "precision": 1, "unitLabel": "kWh"},
                    "alarmCount": {"kind": "NUMBER", "precision": 0, "unitLabel": "条"},
                },
                "showRowTotals": False,
                "showColumnTotals": False,
                # 总计的**绑定**由定义构造器统一挂上（后台已算好的完整口径
                # 汇总，basis=FULL_RESULT）—— 方案侧不用、也不该自己声明。
            },
        },
    ],
    "assumptions": [],
    "suggestions": [],
    "referenceTemplates": [],
    "ruleVersion": None,
    "selectionEvidence": [],
}


def plan_copy() -> dict[str, Any]:
    """方案的**深拷贝**（测试里改了不影响原样例）。"""
    import copy

    return copy.deepcopy(BATCH4_PLAN)


#: 预览上下文（时间窗 / 时区）。
BATCH4_PREVIEW_CONTEXT: dict[str, Any] = {
    "definitionId": "plan_b4",
    "definitionVersion": 1,
    "timezone": "Asia/Shanghai",
    "anchorTime": "2026-11-11T00:00:00+08:00",
}


#: 区域名 → 区域 id（说明书里用的就是这些名字）。
REGION_IDS: dict[str, str] = {
    "日报说明": "region_1",
    "机房示意图": "region_2",
    "状态图例": "region_3",
    "内容分隔线": "region_4",
    "段间留白": "region_5",
    "逐设备概览": "region_6",
    "运行事件": "region_7",
    "设备时段矩阵": "region_8",
    "机房设备透视": "region_9",
}
