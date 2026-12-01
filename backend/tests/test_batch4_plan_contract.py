"""第四批在**方案层**的三个坑的回归断言。

为什么要有这个文件
------------------
第四批实跑（真实模型）暴露了三个**入口**级的坑 —— 都在方案这一层，
而且都不是第四批的组件本身出错，是「模型按提示词写的东西到不了转换层」：

1. **方案里的排版数字被当成业务数值挡下**。说明书第 2 步那段提示词里有
   「24像素留白」「保留1位小数」—— 那是**显示格式与排版参数**，不是实测值。
   数值扫描器一刀切拒掉，整轮方案作废、用户被无端重问。
2. **第四批的组件类型不在方案侧的合法取值里**。agent 模块自己抄了一份
   六行的元组，加了八个新组件之后它没跟着改 —— 模型按提示词写了
   ``image``，校验却说「不在允许的取值里」。
3. **板块校验把 ``fieldBindings`` 整块丢掉了**。模型写的
   「按设备名称分组」「24 像素」到不了转换层，图片、图例、重复区、
   矩阵、透视表全都按默认值定稿：用户明明说了，页面上却不是那样。

这三条都是**入口**问题：入口不对，后面每一块都白搭。所以这里钉死它们。
断言落在**真实的方案校验**上（``generate_candidate`` 跑一遍模型输出的
JSON），不碰正式草稿、不调真实模型。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from app.agents.report_plan_agent import generate_candidate
from app.schemas.report_plan import ComponentType


def run_async(coro: Any) -> Any:
    """本仓库没有 pytest-asyncio，同步用例里直接驱动协程。"""
    return asyncio.run(coro)


def model_returning(payload: Any) -> Any:
    """只回放一段模型文本的替身；不替换模块内部任何逻辑。"""

    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)

    async def _model_call(messages: list[dict[str, Any]]) -> str:
        return text

    return _model_call


def _candidate(sections: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "kind": "plan_candidate",
        "candidate": {
            "topic": "机房运行展示日报",
            "requirements": {
                "metrics": [],
                "subject": "machine_room / room_a",
                "timeRange": "最近一个完整自然日",
                "exclusions": [],
                "grainUnit": "DAY",
            },
            "sections": sections,
            "assumptions": [],
            "suggestions": [],
            "referenceTemplates": [],
        },
    }


async def _run(sections: list[dict[str, Any]]) -> Any:
    return await generate_candidate(
        message="生成一份机房运行展示日报",
        current_plan=None,
        history=None,
        model_call=model_returning(_candidate(sections)),
    )


# --------------------------------------------------------------------------
# 1. 排版 / 格式数字不是业务数值
# --------------------------------------------------------------------------

def test_layout_numbers_in_field_bindings_are_accepted():
    """「24 像素留白」「保留 1 位小数」这类**排版参数**不挡方案。"""
    result = run_async(_run([
        {
            "title": "段间留白",
            "componentType": "spacer",
            "fieldBindings": {"spacerSize": 24},
        },
        {
            "title": "设备时段矩阵",
            "componentType": "matrix",
            "fieldBindings": {
                "rowFieldRef": "deviceName",
                "columnFieldRef": "timeSlot",
                "valueFieldRef": "energyKwh",
                "format": {"kind": "NUMBER", "precision": 1, "unitLabel": "kWh"},
            },
        },
        {
            "title": "机房设备透视",
            "componentType": "pivot_table",
            "fieldBindings": {
                "rowDimensions": ["roomName", "deviceName"],
                "columnDimensions": ["date"],
                "valueFields": ["energyKwh", "alarmCount"],
                "formats": {
                    "energyKwh": {"kind": "NUMBER", "precision": 2, "unitLabel": "kWh"},
                    "alarmCount": {"kind": "NUMBER", "precision": 0, "unitLabel": "条"},
                },
            },
        },
    ]))
    assert result["kind"] == "plan_candidate", result
    assert len(result["candidate"]["sections"]) == 3


def test_real_business_numbers_are_still_rejected():
    """**业务数值**照旧被拒 —— 这条护栏不能因为放行排版参数就松掉。"""
    result = run_async(_run([
        {
            "title": "设备耗电",
            "metricIntents": ["耗电量"],
            "componentType": "metric_card",
            "displayIntent": "total",
            "value": 120.4,
        },
    ]))
    assert result["kind"] == "failure"
    assert result["code"] == "UNSAFE_CONTENT"


# --------------------------------------------------------------------------
# 2. 第四批的组件类型在方案侧合法
# --------------------------------------------------------------------------

def test_batch4_component_types_are_accepted_by_the_plan_agent():
    """八类新组件都是合法的 ``componentType``。"""
    types = [
        ("机房示意图", "image"),
        ("状态图例", "legend"),
        ("内容分隔线", "divider"),
        ("段间留白", "spacer"),
        ("逐设备概览", "repeater"),
        ("运行事件", "timeline"),
        ("设备时段矩阵", "matrix"),
        ("机房设备透视", "pivot_table"),
    ]
    sections = [
        {
            "title": title,
            "componentType": kind,
            "fieldBindings": {
                "image": {"assetRef": "machine_room_layout"},
                "legend": {"legendItems": [{"label": "正常", "color": "#16a34a"}]},
                "divider": {"dividerOrientation": "HORIZONTAL"},
                "spacer": {"spacerSize": 24},
                "repeater": {"groupFields": ["deviceName"]},
                "timeline": {"timeFieldRef": "eventTime", "labelFieldRef": "eventName"},
                "matrix": {
                    "rowFieldRef": "deviceName",
                    "columnFieldRef": "timeSlot",
                    "valueFieldRef": "energyKwh",
                },
                "pivot_table": {
                    "rowDimensions": ["roomName", "deviceName"],
                    "columnDimensions": ["date"],
                    "valueFields": ["energyKwh"],
                },
            }[kind],
        }
        for title, kind in types
    ]
    result = run_async(_run(sections))
    assert result["kind"] == "plan_candidate", result
    assert len(result["candidate"]["sections"]) == len(types)


def test_agent_component_types_match_the_schema_enum():
    """方案侧的组件类型取值域**只有一处**：``ComponentType`` 枚举。

    agent 模块以前自己抄了一份六行的元组，加了八个新组件之后它没跟着改。
    """
    from app.agents.report_plan_agent import COMPONENT_TYPES

    assert COMPONENT_TYPES == tuple(item.value for item in ComponentType)
    for kind in (
        "image", "legend", "divider", "spacer",
        "repeater", "timeline", "matrix", "pivot_table",
    ):
        assert kind in COMPONENT_TYPES


# --------------------------------------------------------------------------
# 3. fieldBindings 与正文原样透传
# --------------------------------------------------------------------------

def test_field_bindings_reach_the_candidate():
    """模型写的绑定**原样**带出来（不被丢掉、不被改写）。"""
    bindings = {
        "groupFields": ["deviceName"],
        "repeaterChildren": [
            {"type": "text", "title": "设备名称", "text": "{{deviceName}}"},
            {
                "type": "metric_card",
                "title": "耗电量",
                "fieldRef": "energyKwh",
                "label": "耗电量",
                "unit": "kWh",
            },
        ],
    }
    result = run_async(_run([
        {"title": "逐设备概览", "componentType": "repeater", "fieldBindings": bindings},
    ]))
    assert result["kind"] == "plan_candidate", result
    assert result["candidate"]["sections"][0]["fieldBindings"] == bindings


def test_text_section_body_is_kept():
    """纯说明板块的**正文**原样保留（不能只剩标题）。"""
    result = run_async(_run([
        {
            "title": "日报说明",
            "componentType": "text",
            "description": "本报表用于查看机房运行情况",
        },
    ]))
    assert result["kind"] == "plan_candidate", result
    assert result["candidate"]["sections"][0]["description"] == "本报表用于查看机房运行情况"


def test_text_section_body_accepts_the_colloquial_key():
    """模型口语写 ``text`` 也认 —— 用户的话不因为键名不一样就丢掉。"""
    result = run_async(_run([
        {
            "title": "日报说明",
            "componentType": "text",
            "text": "本报表用于查看机房运行情况",
        },
    ]))
    assert result["kind"] == "plan_candidate", result
    assert result["candidate"]["sections"][0]["description"] == "本报表用于查看机房运行情况"


def test_metric_intents_are_optional_for_non_data_sections():
    """纯说明板块与第四批新组件**不填** metricIntents 也没问题。"""
    result = run_async(_run([
        {"title": "日报说明", "componentType": "text", "description": "说明"},
        {
            "title": "机房示意图",
            "componentType": "image",
            "fieldBindings": {"assetRef": "machine_room_layout"},
        },
    ]))
    assert result["kind"] == "plan_candidate", result
    assert result["candidate"]["sections"][0]["metricIntents"] == []
