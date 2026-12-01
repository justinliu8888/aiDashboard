"""旧格式改动（``submit_change_plan``）→ 能力格式的**翻译与委托**断言。

为什么要有这个文件
------------------
第四批专项 X05 / X06 / X07 实测（真实浏览器 + 真实模型）暴露了一条死路：
模型用旧格式提交「复制」「隐藏」，工具回 ``accepted: true``，代理回
「已把 X 设为隐藏」，**页面上一个字节没变** —— 因为旧格式的改动是
**前端应用**的，而前端只认「删除整块卡片」「改时间窗口」两种形状。

这个文件把修好的那条路钉死：

1. **复制 / 隐藏 / 恢复显示** 能翻译成能力格式的操作，且**真的执行**
   （走 ``run_trial`` 验，不是只看翻译结果长什么样）；
2. 翻译出来的操作**落到草稿副本上**（试做），复制件带自己的名字、
   子模板 id 重建；隐藏只动一张卡；
3. **翻译不了的**（改区域名 —— 产品没有这个能力）**当场拒绝并说清要什么**，
   绝不「收下了但没改」；
4. **旧格式里前端本来就能应用的**（改时间窗口）保持原样，不被这次改动波及。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.edit_trial_service import run_trial  # noqa: E402
from app.services.legacy_change_translation import (  # noqa: E402
    KIND_CAPABILITY,
    KIND_LEGACY,
    KIND_REJECT,
    translate_legacy_changes,
)


def _definition() -> dict:
    """一份最小定义：两张顶层卡片，其中一张带子卡片。"""
    return {
        "regions": [
            {"id": "region_1", "name": "机房示意图", "component": {"type": "IMAGE"}},
            {
                "id": "region_2",
                "name": "重复区-空数据",
                "component": {"type": "REPEATER"},
                "children": [
                    {"id": "region_2_child_1", "name": "设备", "component": {"type": "TEXT"}}
                ],
            },
        ]
    }


# --------------------------------------------------------------------------
# 1. 翻译：复制 / 隐藏 / 恢复显示
# --------------------------------------------------------------------------

def test_copy_translates_to_capability_operation():
    """「复制一张卡片」→ SET_PRESENTATION 里的 COPY_REGION。"""
    result = translate_legacy_changes(
        [
            {
                "regionId": "region_2",
                "path": "regions[].copy",
                "after": {"sourceRegionId": "region_2", "name": "重复区-空数据副本"},
                "summary": "复制一张卡片",
            }
        ],
        _definition(),
    )
    assert result.kind == KIND_CAPABILITY
    assert len(result.operations) == 1
    step = result.operations[0]
    assert step["op"] == "SET_PRESENTATION"
    operations = step["params"]["operations"]
    assert operations[0]["op"] == "COPY_REGION"
    params = operations[0]["params"]
    assert params["regionId"] == "region_2"
    assert params["newName"] == "重复区-空数据副本"
    assert params["newRegionId"] not in {"", "region_2"}


def test_visible_translates_to_hide_and_show():
    """「隐藏」/「恢复显示」→ HIDE_REGION / SHOW_REGION。"""
    hidden = translate_legacy_changes(
        [{"regionId": "region_7", "path": "visible", "after": False}], _definition()
    )
    assert hidden.kind == KIND_CAPABILITY
    op = hidden.operations[0]["params"]["operations"][0]
    assert op["op"] == "HIDE_REGION"
    assert op["params"]["regionId"] == "region_7"

    shown = translate_legacy_changes(
        [{"regionId": "region_7", "path": "visible", "after": True}], _definition()
    )
    assert shown.operations[0]["params"]["operations"][0]["op"] == "SHOW_REGION"


def test_copy_position_last_moves_the_duplicate_to_the_end():
    """「放在最后」→ 复制之后再挪一次（挪到最后一个已有卡片之后）。

    源件**本来就是最后一张**时不用挪 —— 复制件紧跟源件，已经在最后。
    """
    result = translate_legacy_changes(
        [
            {
                "regionId": "region_1",
                "path": "regions[].copy",
                "after": {
                    "sourceRegionId": "region_1",
                    "name": "副本",
                    "position": "LAST",
                },
            }
        ],
        _definition(),
    )
    operations = result.operations[0]["params"]["operations"]
    assert [op["op"] for op in operations] == ["COPY_REGION", "MOVE_REGION"]
    move = operations[1]["params"]
    assert move["regionId"] == operations[0]["params"]["newRegionId"]
    assert move["afterRegionId"] == "region_2"


def test_copy_of_the_last_region_needs_no_move():
    """源件本来就是最后一张 → 复制件已经最后，不再多挪一次。"""
    result = translate_legacy_changes(
        [
            {
                "regionId": "region_2",
                "path": "regions[].copy",
                "after": {"sourceRegionId": "region_2", "position": "LAST"},
            }
        ],
        _definition(),
    )
    operations = result.operations[0]["params"]["operations"]
    assert [op["op"] for op in operations] == ["COPY_REGION"]


def test_time_window_is_translated_to_set_time_window():
    """时间窗改法现在由**服务端等价转换**为 SET_TIME_WINDOW
    （验收 R08：不再走前端旧路径，接入统一试做与确认）。"""
    changes = [
        {
            "path": "/context/timewindow",
            "value": {"type": "ROLLING", "amount": 7, "rollingUnit": "DAY"},
            "after": {"type": "ROLLING", "amount": 7, "rollingUnit": "DAY"},
        }
    ]
    translation = translate_legacy_changes(changes, None)
    assert translation.kind == "capability"
    op = translation.operations[0]
    assert op["op"] == "SET_TIME_WINDOW"
    assert op["params"]["scope"] == "REPORT"
    assert op["params"]["amount"] == 7
    """「改时间窗口」前端本来就能应用 —— 不被这次改动波及。"""
    result = translate_legacy_changes(
        [
            {
                "regionId": "region_1",
                "path": "/regions/region_1/context/timeWindow",
                "after": {"unit": "DAY"},
            }
        ],
        _definition(),
    )
    # R08 语义更新：时间窗由服务端等价转换，不再保留旧前端路径。
    # regionId=region_1 → 卡片级（REGION 作用域）。
    assert result.kind == KIND_CAPABILITY
    assert result.operations[0]["op"] == "SET_TIME_WINDOW"
    assert result.operations[0]["params"]["scope"] == "REGION"


def test_unsupported_path_is_rejected_with_a_usable_message():
    """翻译不了的（改区域名）→ 当场拒绝，并说清该用什么。"""
    result = translate_legacy_changes(
        [{"regionId": "region_2", "path": "name", "after": "新名字"}], _definition()
    )
    assert result.kind == KIND_REJECT
    assert "name" in result.message
    assert "SET_PRESENTATION" in result.message
    assert "没有变化" in result.message


def test_mixing_time_window_and_operations_translates_together():
    """复制 + 卡片级时间窗：R08 后都能等价转换，一批进统一试做。"""
    result = translate_legacy_changes(
        [
            {"regionId": "region_2", "path": "regions[].copy", "after": {"sourceRegionId": "region_2"}},
            {
                "regionId": "region_1",
                "path": "/regions/region_1/context/timeWindow",
                "after": {"unit": "DAY"},
            },
        ],
        _definition(),
    )
    assert result.kind == KIND_CAPABILITY
    kinds = [op["op"] for op in result.operations]
    assert "SET_PRESENTATION" in kinds and "SET_TIME_WINDOW" in kinds


def test_new_copy_id_does_not_collide_with_existing_ids():
    """复制件的新 id 不与现有 id 撞车（撞了执行器会整批失败）。"""
    definition = _definition()
    definition["regions"][1]["children"][0]["id"] = "region_2_child_1"
    definition["regions"].append({"id": "region_2_copy", "name": "已有一张", "component": {"type": "TEXT"}})
    result = translate_legacy_changes(
        [
            {
                "regionId": "region_2",
                "path": "regions[].copy",
                "after": {"sourceRegionId": "region_2"},
            }
        ],
        definition,
    )
    new_id = result.operations[0]["params"]["operations"][0]["params"]["newRegionId"]
    assert new_id != "region_2_copy"


# --------------------------------------------------------------------------
# 2. 翻译出来的操作**真的执行**（试做，不是纸面翻译）
# --------------------------------------------------------------------------

def test_translated_copy_actually_changes_the_definition():
    """翻译出的复制操作落到草稿副本上：副本带自己的名字，子模板 id 重建。"""
    from app.schemas.report_definition import ReportDefinitionDraft

    definition = ReportDefinitionDraft.model_validate(_definition())
    translation = translate_legacy_changes(
        [
            {
                "regionId": "region_2",
                "path": "regions[].copy",
                "after": {"sourceRegionId": "region_2", "name": "重复区-空数据副本"},
            }
        ],
        definition.model_dump(mode="json"),
    )
    assert translation.kind == KIND_CAPABILITY

    trial = run_trial(
        definition=definition,
        operations=[
            {
                "op": step["op"],
                "target": {"regionId": ""},
                "params": step["params"],
            }
            for step in translation.operations
        ],
    )
    assert trial.ok, trial.errors
    working = trial.definition
    names = [r.get("name") for r in working.regions or []]
    assert "重复区-空数据副本" in names
    assert "重复区-空数据" in names
    # 副本的子模板 id 必须重建（否则与源件抢同一个 id）。
    child_ids = [
        child.get("id")
        for region in working.regions or []
        for child in (region.get("children") or [])
    ]
    assert len(child_ids) == len(set(child_ids))


def test_translated_hide_actually_hides_only_that_region():
    """翻译出的隐藏操作只动一张卡，其它卡片不受影响。"""
    from app.schemas.report_definition import ReportDefinitionDraft

    definition = ReportDefinitionDraft.model_validate(_definition())
    translation = translate_legacy_changes(
        [{"regionId": "region_1", "path": "visible", "after": False}], _definition()
    )
    assert translation.kind == KIND_CAPABILITY

    trial = run_trial(
        definition=definition,
        operations=[
            {
                "op": step["op"],
                "target": {"regionId": ""},
                "params": step["params"],
            }
            for step in translation.operations
        ],
    )
    assert trial.ok, trial.errors
    regions = {r.get("id"): r for r in trial.definition.regions or []}
    assert regions["region_1"].get("hidden") is True
    assert not regions["region_2"].get("hidden")


# --------------------------------------------------------------------------
# 2b. 顶层写「展示操作名」→ 服务端自动包进 SET_PRESENTATION
# --------------------------------------------------------------------------

def test_top_level_presentation_op_is_wrapped_and_executed():
    """顶层直接写 COPY_REGION → 自动包好并**真的执行**。

    现场实证（第四批专项 X05 / X07）：模型在「COPY_REGION 要不要嵌套进
    SET_PRESENTATION」这件事上耗光了整轮迭代（6 轮），最后留下一句
    「复制没能落下去——提交格式被系统拦下了」。意图是清楚的，差的只是
    那层包装 —— 服务端替他包好。
    """
    from app.schemas.report_definition import ReportDefinitionDraft

    definition = ReportDefinitionDraft.model_validate(_definition())
    trial = run_trial(
        definition=definition,
        operations=[
            {
                "op": "COPY_REGION",
                "target": {"regionId": "region_2"},
                "params": {
                    "regionId": "region_2",
                    "newRegionId": "region_2_copy",
                    "newName": "重复区-空数据副本",
                },
            }
        ],
    )
    assert trial.ok, trial.errors
    names = [r.get("name") for r in trial.definition.regions or []]
    assert "重复区-空数据副本" in names
    assert "重复区-空数据" in names
    # 副本的子模板 id 必须重建（否则与源件抢同一个 id）。
    child_ids = [
        child.get("id")
        for region in trial.definition.regions or []
        for child in (region.get("children") or [])
    ]
    assert len(child_ids) == len(set(child_ids))


def test_top_level_hide_region_is_wrapped_and_executed():
    """顶层直接写 HIDE_REGION → 自动包好并真的隐藏那一张卡。"""
    from app.schemas.report_definition import ReportDefinitionDraft

    definition = ReportDefinitionDraft.model_validate(_definition())
    trial = run_trial(
        definition=definition,
        operations=[
            {
                "op": "HIDE_REGION",
                "target": {"regionId": "region_1"},
                "params": {"regionId": "region_1"},
            }
        ],
    )
    assert trial.ok, trial.errors
    regions = {r.get("id"): r for r in trial.definition.regions or []}
    assert regions["region_1"].get("hidden") is True
    assert not regions["region_2"].get("hidden")


def test_unknown_capability_is_still_rejected():
    """不是展示操作的陌生能力名 → 照样明确拒绝（不猜、不硬套）。"""
    from app.schemas.report_definition import ReportDefinitionDraft

    definition = ReportDefinitionDraft.model_validate(_definition())
    trial = run_trial(
        definition=definition,
        operations=[{"op": "NOT_A_REAL_OP", "target": {}, "params": {}}],
    )
    assert not trial.ok
    assert trial.errors[0]["reason"] == "unknown_capability"


@pytest.mark.parametrize(
    "label,step",
    [
        (
            "展示操作名 + 扁平参数",
            {
                "op": "COPY_REGION",
                "target": {"regionId": "region_2"},
                "params": {
                    "regionId": "region_2",
                    "newRegionId": "region_2_copy",
                    "newName": "重复区-空数据副本",
                },
            },
        ),
        (
            "展示操作名 + 包装层的参数",
            {
                "op": "COPY_REGION",
                "target": {"regionId": "region_2"},
                "params": {
                    "operations": [
                        {
                            "op": "COPY_REGION",
                            "params": {
                                "regionId": "region_2",
                                "newRegionId": "region_2_copy",
                                "newName": "重复区-空数据副本",
                            },
                        }
                    ]
                },
            },
        ),
        (
            "意图名（APPLY_PRESENTATION）",
            {
                "op": "APPLY_PRESENTATION",
                "target": {"regionId": "region_2"},
                "params": {
                    "operations": [
                        {
                            "op": "COPY_REGION",
                            "params": {
                                "regionId": "region_2",
                                "newRegionId": "region_2_copy",
                                "newName": "重复区-空数据副本",
                            },
                        }
                    ]
                },
            },
        ),
        (
            "标准写法（SET_PRESENTATION 包着展示操作）",
            {
                "op": "SET_PRESENTATION",
                "target": {},
                "params": {
                    "operations": [
                        {
                            "op": "COPY_REGION",
                            "params": {
                                "regionId": "region_2",
                                "newRegionId": "region_2_copy",
                                "newName": "重复区-空数据副本",
                            },
                        }
                    ]
                },
            },
        ),
    ],
)
def test_every_shape_of_a_copy_request_executes(label, step):
    """模型能写出来的四种「复制」写法 → 都要真的复制出来。

    现场实证（第四批专项 X05）：模型在「COPY_REGION 到底要不要嵌套进
    SET_PRESENTATION」上耗光整轮迭代。意图是清楚的，差的只是写法 ——
    服务端替他归一，参数一个都不动。
    """
    from app.schemas.report_definition import ReportDefinitionDraft

    definition = ReportDefinitionDraft.model_validate(_definition())
    trial = run_trial(definition=definition, operations=[step])
    assert trial.ok, (label, trial.errors)
    names = [r.get("name") for r in trial.definition.regions or []]
    assert "重复区-空数据副本" in names, label
    assert "重复区-空数据" in names, label


# --------------------------------------------------------------------------
# 3. 工具层：旧格式提交真的被翻译 / 被拒
# --------------------------------------------------------------------------

def test_submit_change_plan_delegates_copy_to_the_capability_layer():
    """旧格式工具收到「复制」→ 走能力层（不再回一条前端应用不了的 changeSet）。"""
    from app.tools import submit_change_plan_tool

    captured: dict = {}

    def _fake_run_edit_plan(**kwargs):
        captured.update(kwargs)
        return {"accepted": True, "tool": "submit_edit_plan"}

    import app.tools.submit_edit_plan_tool as edit_plan_tool

    original = edit_plan_tool.run
    edit_plan_tool.run = _fake_run_edit_plan
    try:
        result = submit_change_plan_tool.run(
            baseDefinitionRevision=1,
            changes=[
                {
                    "regionId": "region_2",
                    "path": "regions[].copy",
                    "after": {"sourceRegionId": "region_2", "name": "副本"},
                }
            ],
            reply="已复制",
        )
    finally:
        edit_plan_tool.run = original

    assert result.get("accepted") is True
    assert captured.get("intent") == "APPLY_PRESENTATION"
    operations = captured["operations"][0]["params"]["operations"]
    assert operations[0]["op"] == "COPY_REGION"


def test_submit_change_plan_rejects_an_untranslatable_change():
    """旧格式工具遇到翻译不了的改动 → 当场拒绝，草稿不变。"""
    from app.tools import submit_change_plan_tool

    result = submit_change_plan_tool.run(
        baseDefinitionRevision=1,
        changes=[{"regionId": "region_2", "path": "name", "after": "新名字"}],
        reply="已改名",
    )
    assert result.get("accepted") is False
    assert "name" in result["error"]
    assert "没有变化" in result["hint"]


def test_submit_change_plan_rejects_an_empty_payload():
    """空载荷**不是**「提交成功」—— 模型会以为自己做完了。

    现场实证（X05 复制那一步）：模型连着三轮提交空载荷，
    每轮都拿到 accepted，于是它以为复制做完了，最后只留下一句
    「复制没能落下去」的自白。
    """
    from app.tools import submit_change_plan_tool

    result = submit_change_plan_tool.run(baseDefinitionRevision=1, changes=[], reply="已完成")
    assert result.get("accepted") is False
    assert "没有给出任何要改的内容" in result["error"]

    # 连参数都不给（模型把能力格式发给本工具时就是这个形状）也一样拒。
    empty = submit_change_plan_tool.run()
    assert empty.get("accepted") is False


def test_submit_change_plan_accepts_the_capability_shape():
    """模型把能力格式发给旧工具时 → 转交能力层，不再是空载荷。"""
    from app.tools import submit_change_plan_tool

    captured: dict = {}

    def _fake_run_edit_plan(**kwargs):
        captured.update(kwargs)
        return {"accepted": True, "tool": "submit_edit_plan"}

    import app.tools.submit_edit_plan_tool as edit_plan_tool

    original = edit_plan_tool.run
    edit_plan_tool.run = _fake_run_edit_plan
    try:
        result = submit_change_plan_tool.run(
            op="SET_PRESENTATION",
            target={"regionId": "region_2"},
            params={"operations": [{"op": "COPY_REGION", "params": {"regionId": "region_2"}}]},
            reply="已复制",
        )
    finally:
        edit_plan_tool.run = original

    assert result.get("accepted") is True
    assert captured["operations"][0]["op"] == "SET_PRESENTATION"
    assert captured["intent"] == "APPLY_PRESENTATION"


def test_submit_change_plan_schema_advertises_the_capability_shape():
    """能力格式的键**写进参数表** —— 模型照着填才是合规的。"""
    from app.tools import submit_change_plan_tool

    properties = submit_change_plan_tool.PARAMETERS["properties"]
    for key in ("op", "target", "params", "operations"):
        assert key in properties, key


@pytest.mark.parametrize(
    "path,after",
    [
        ("regions[].copy", {"sourceRegionId": "region_2", "name": "副本"}),
        ("visible", False),
        ("visible", True),
    ],
)
def test_translation_covers_the_shapes_the_model_actually_used(path, after):
    """模型实际用过的三种旧格式形状，都要翻译得动。"""
    result = translate_legacy_changes(
        [{"regionId": "region_2", "path": path, "after": after}], _definition()
    )
    assert result.kind == KIND_CAPABILITY
    assert result.operations
