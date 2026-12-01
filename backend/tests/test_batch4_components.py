"""第四批八类组件（IMAGE / LEGEND / DIVIDER / SPACER / REPEATER /
TIMELINE / MATRIX / PIVOT_TABLE）的**契约与试做**断言。

为什么要有这个文件
------------------
第四批引入了八类新组件，每一类都有**自己的口径**（图片宽高走定位、
透视总计只取已绑定汇总、矩阵 0 与缺失必须分开、时间线按时间排序…）。
这些口径一旦没钉住，现场只会看到「这次改完数值变了」—— 看不出是
口径写错还是模型写错。

这个文件把四件事钉死：

1. **八项契约表**：每一类都能「方案 → 定义 → 载荷」跑通，
   且载荷带得上说明书里承诺的形状；
2. **能力可用**：说明书第 3–10 步的每一句改动，都有对应的能力动作，
   且**只改该改的**（数值、来源、口径一个字节都不动）；
3. **该拒的必须拒**：未登记的资产 / 符号 / 字段、越界的尺寸、
   没有绑定就打开总计 —— 一律明确报错，**原定义一个字节都不改**；
4. **0、null、缺失是三件事**：矩阵里的 0 显示 0，缺失显示空值标识，
   透视总计**不等于**可见明细之和（它来自已绑定的完整口径）。

断言全部落在**真实执行**上（``run_trial`` 在草稿副本上跑），
不碰正式草稿。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.schemas.report_definition import ReportDefinitionDraft  # noqa: E402
from app.services.edit_trial_service import run_trial  # noqa: E402
from app.services.preview_service import build_report_preview_payload  # noqa: E402
from app.services.report_component_registry import (  # noqa: E402
    IMAGE_ASSETS,
    LEGEND_SYMBOLS,
    MATRIX_FIELDS,
    PIVOT_FIELDS,
    REPEATER_FIELDS,
    TIMELINE_FIELDS,
)
from app.services.report_template_service import build_template_design  # noqa: E402
from app.services.template_definition_service import (  # noqa: E402
    build_template_definition,
)
from app.services.validation_service import SUPPORTED_COMPONENT_TYPES  # noqa: E402
from tests.support.batch4_plan import (  # noqa: E402
    BATCH4_PREVIEW_CONTEXT,
    REGION_IDS,
    plan_copy,
)

IMAGE_ID = REGION_IDS["机房示意图"]
LEGEND_ID = REGION_IDS["状态图例"]
DIVIDER_ID = REGION_IDS["内容分隔线"]
SPACER_ID = REGION_IDS["段间留白"]
REPEATER_ID = REGION_IDS["逐设备概览"]
TIMELINE_ID = REGION_IDS["运行事件"]
MATRIX_ID = REGION_IDS["设备时段矩阵"]
PIVOT_ID = REGION_IDS["机房设备透视"]

BATCH4_TYPES = (
    "IMAGE", "LEGEND", "DIVIDER", "SPACER",
    "REPEATER", "TIMELINE", "MATRIX", "PIVOT_TABLE",
)


# --------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def plan() -> dict:
    return plan_copy()


@pytest.fixture(scope="module")
def draft(plan: dict) -> ReportDefinitionDraft:
    """第四批那份方案的定稿（九区域）。"""
    template = build_template_design(plan, subject_id=None)
    return build_template_definition(
        template.model_dump(mode="json"), plan, "room_a",
    )


@pytest.fixture(scope="module")
def payload(draft: ReportDefinitionDraft, plan: dict) -> dict:
    """定稿对应的示意载荷。"""
    return build_report_preview_payload(
        draft.model_dump(mode="json"), dict(BATCH4_PREVIEW_CONTEXT), plan=plan,
    )


def _region(definition: ReportDefinitionDraft, region_id: str) -> dict:
    """按 id 找区域（含重复区的子模板）。"""
    def walk(regions):
        for region in regions or []:
            if region.get("id") == region_id:
                return region
            hit = walk(region.get("children"))
            if hit:
                return hit
        return None

    hit = walk(definition.regions or [])
    assert hit is not None, f"区域 {region_id} 不在定义里"
    return hit


def _component(definition: ReportDefinitionDraft, region_id: str) -> dict:
    return _region(definition, region_id).get("component") or {}


def _payload_region(payload: dict, region_id: str) -> dict:
    for region in payload.get("regions") or []:
        if region.get("regionId") == region_id:
            return region
    raise AssertionError(f"区域 {region_id} 不在载荷里")


def _run(draft: ReportDefinitionDraft, op: str, region_id: str, params: dict):
    return run_trial(
        definition=draft,
        operations=[{"op": op, "target": {"regionId": region_id}, "params": params}],
    )


# --------------------------------------------------------------------------
# 1. 八项契约表：每一类都能从方案走到载荷
# --------------------------------------------------------------------------

def test_eight_component_types_are_registered():
    """八类组件都进了服务端的合法组件类型表。"""
    for component_type in BATCH4_TYPES:
        assert component_type in SUPPORTED_COMPONENT_TYPES, component_type


def test_definition_has_all_nine_regions(draft):
    """方案里的九个板块都进了定义，类型对得上。"""
    by_id = {region.get("id"): region for region in draft.regions or []}
    for region_id in REGION_IDS.values():
        assert region_id in by_id, region_id
    assert _component(draft, IMAGE_ID).get("type") == "IMAGE"
    assert _component(draft, LEGEND_ID).get("type") == "LEGEND"
    assert _component(draft, DIVIDER_ID).get("type") == "DIVIDER"
    assert _component(draft, SPACER_ID).get("type") == "SPACER"
    assert _component(draft, REPEATER_ID).get("type") == "REPEATER"
    assert _component(draft, TIMELINE_ID).get("type") == "TIMELINE"
    assert _component(draft, MATRIX_ID).get("type") == "MATRIX"
    assert _component(draft, PIVOT_ID).get("type") == "PIVOT_TABLE"


def test_every_region_has_payload(draft, payload):
    """九块都有载荷，且状态是 OK。"""
    for region_id in REGION_IDS.values():
        region = _payload_region(payload, region_id)
        assert region["payload"].get("status") == "OK", region_id


def test_plan_bindings_are_actually_used(draft):
    """方案的 ``fieldBindings`` **真的**被读走了（没退回默认值）。

    退回默认值时会写一条 note；这里逐块核对 note 是空的 ——
    说明九块都是按方案定的稿，不是默认值凑出来的。
    """
    for region_id in (
        IMAGE_ID, LEGEND_ID, DIVIDER_ID, SPACER_ID,
        REPEATER_ID, TIMELINE_ID, MATRIX_ID, PIVOT_ID,
    ):
        notes = (_region(draft, region_id).get("templateBinding") or {}).get("notes") or []
        assert notes == [], f"{region_id} 有 notes：{notes}"


def test_image_payload_carries_asset_and_box(payload):
    """图片：资产、适配、图注、显示框宽高都在载荷里。"""
    body = _payload_region(payload, IMAGE_ID)["payload"]
    assert body["assetRef"] == "machine_room_layout"
    assert body["assetValid"] is True
    assert body["src"] == IMAGE_ASSETS["machine_room_layout"]["src"]
    assert body["fit"] == "CONTAIN"
    assert body["caption"] == "机房布局，仅供示意"
    assert body["width"] == 400
    assert body["height"] == 160


def test_legend_payload_has_three_items_in_order(payload):
    """图例：三个名称，按方案给的顺序，颜色一致。"""
    body = _payload_region(payload, LEGEND_ID)["payload"]
    items = body["items"]
    assert [item["label"] for item in items] == ["正常", "关注", "异常"]
    assert items[0]["color"] == "#16a34a"


def test_divider_and_spacer_are_static_layout(payload):
    """分隔线与留白：只有形状，没有数据；状态恒 OK。"""
    divider = _payload_region(payload, DIVIDER_ID)["payload"]
    spacer = _payload_region(payload, SPACER_ID)["payload"]
    assert divider["orientation"] == "HORIZONTAL"
    assert divider["status"] == "OK"
    assert spacer["pixels"] == 24
    assert spacer["status"] == "OK"
    # 布局元素**没有**指标、没有口径。
    assert "metrics" not in divider
    assert "metrics" not in spacer


def test_repeater_payload_groups_each_with_own_values(payload):
    """重复区：至少两组，每组带自己的值与子模板载荷。"""
    body = _payload_region(payload, REPEATER_ID)["payload"]
    groups = body["groups"]
    assert len(groups) >= 2
    assert body["groupFields"] == ["deviceName"]
    keys = [group["key"] for group in groups]
    assert len(set(keys)) == len(keys), "分组名必须各不相同"
    # 每组自己的值：不能串组。
    first, second = groups[0], groups[1]
    assert first["values"]["deviceName"] != second["values"]["deviceName"]
    text_id = "region_6_child_1"
    metric_id = "region_6_child_2"
    assert first["children"][text_id]["rendered"] == first["values"]["deviceName"]
    assert second["children"][text_id]["rendered"] == second["values"]["deviceName"]
    # 指标卡取的是**组内**的值。
    assert first["children"][metric_id]["value"] == first["values"]["energyKwh"]
    assert second["children"][metric_id]["value"] == second["values"]["energyKwh"]
    # 两组的值不能相同（串组时它们会一样）。
    assert first["children"][metric_id]["value"] != second["children"][metric_id]["value"]


def test_timeline_payload_sorted_by_time_keeps_same_moment(payload):
    """时间线：按时间排；同一时刻的两条都保留。"""
    body = _payload_region(payload, TIMELINE_ID)["payload"]
    times = [event["time"] for event in body["events"]]
    assert times == sorted(times), "必须按时间排序"
    assert len(body["events"]) >= 3
    # 同一时刻的事件都保留（样例里 01:20 有两条）。
    assert sum(1 for event in body["events"] if event["time"].endswith("01:20:00+08:00")) == 2
    assert body["diagnostics"] == []


def test_matrix_payload_keeps_zero_and_missing_apart(payload):
    """矩阵：0 显示 0，缺失显示空值标识（**不是 0**）。"""
    body = _payload_region(payload, MATRIX_ID)["payload"]
    assert body["columns"] == ["上午", "下午"]
    rows = {row["row"]: row for row in body["rows"]}
    assert set(rows) == {"空调1#", "空调2#", "UPS-01"}

    ups_cells = {cell["column"]: cell for cell in rows["UPS-01"]["cells"]}
    assert ups_cells["上午"]["value"] == 0.0
    assert ups_cells["上午"]["display"] == "0.0 kWh"
    assert ups_cells["上午"]["state"] == "OK"
    assert ups_cells["下午"]["value"] is None
    assert ups_cells["下午"]["display"] == "—"
    assert ups_cells["下午"]["state"] == "MISSING"
    assert body["diagnostics"] == []


def test_pivot_payload_has_two_row_levels_and_bound_totals(draft, payload):
    """透视表：两级行维度；总计来自已绑定的完整口径（不等于可见明细之和）。"""
    body = _payload_region(payload, PIVOT_ID)["payload"]
    assert body["rowDimensions"] == ["roomName", "deviceName"]
    assert body["columnDimensions"] == ["date"]
    assert body["valueFields"] == ["energyKwh", "alarmCount"]
    assert body["showRowTotals"] is False
    assert body["showColumnTotals"] is False
    assert body["totalsBasis"] == "FULL_RESULT"

    row = next(r for r in body["rows"] if r["key"] == "机房A|空调2#")
    # 关闭总计时**不带**总计值（不画一个假的）。
    assert "totals" not in row
    # 缺失不是 0。
    missing = next(c for c in row["cells"] if c["column"] == "2026-11-11")
    assert missing["values"]["energyKwh"] is None
    assert missing["states"]["energyKwh"] == "MISSING"

    # 打开总计后：总计是**绑定来的**，不等于可见明细之和。
    opened = _run(draft, "SET_PIVOT_TABLE", PIVOT_ID, {
        "showRowTotals": True, "showColumnTotals": True,
    })
    assert opened.ok, opened.errors
    after = build_report_preview_payload(
        opened.definition.model_dump(mode="json"),
        dict(BATCH4_PREVIEW_CONTEXT),
        plan=plan_copy(),
    )
    body2 = _payload_region(after, PIVOT_ID)["payload"]
    assert body2["showRowTotals"] is True
    row2 = next(r for r in body2["rows"] if r["key"] == "机房A|空调2#")
    # 空调2# 的行总计 185.3 覆盖**完整口径**（含 2026-11-11），
    # 而当前可见明细里 2026-11-11 那一格**缺失** —— 两者不等。
    assert row2["totals"]["values"]["energyKwh"] == 185.3
    visible = [c for c in row2["cells"] if c["values"]["energyKwh"] is not None]
    assert sum(c["values"]["energyKwh"] for c in visible) == 96.8
    assert 185.3 != 96.8
    # 比率**不可加**：不在总计里。
    assert "loadRate" not in row2["totals"]["values"]


# --------------------------------------------------------------------------
# 2. 能力可用：说明书第 3–10 步
# --------------------------------------------------------------------------

def test_set_image_cover_and_box(draft):
    """第 3 步：图片改成填满显示 + 指定宽高 + 换图注。"""
    result = _run(draft, "SET_IMAGE", IMAGE_ID, {
        "fit": "COVER",
        "caption": "机房布局示意，不代表实时状态",
        "width": 400,
        "height": 160,
    })
    assert result.ok, result.errors
    component = _component(result.definition, IMAGE_ID)
    assert component["fit"] == "COVER"
    assert component["caption"]["template"] == "机房布局示意，不代表实时状态"
    # 显示框宽高走**区域定位**，不是组件上的新字段。
    placement = _region(result.definition, IMAGE_ID)["layout"]["placement"]
    assert placement["type"] == "FLOW"
    assert placement["width"] == {"value": 400, "unit": "PX"}
    assert placement["minHeight"] == {"value": 160, "unit": "PX"}
    assert "width" not in component and "height" not in component


def test_set_image_back_to_contain_keeps_caption(draft):
    """第 3 步后半：改回完整显示，宽高不变，图注保留。"""
    result = _run(draft, "SET_IMAGE", IMAGE_ID, {"fit": "CONTAIN"})
    assert result.ok, result.errors
    component = _component(result.definition, IMAGE_ID)
    assert component["fit"] == "CONTAIN"
    assert component["caption"]["template"] == "机房布局，仅供示意"


def test_set_image_rejects_unregistered_asset(draft):
    """未登记的图片资产必须被拒，原定义一个字节都不改。"""
    before = draft.model_dump(mode="json")
    result = _run(draft, "SET_IMAGE", IMAGE_ID, {"assetRef": "/etc/passwd"})
    assert not result.ok
    assert result.definition is None
    assert draft.model_dump(mode="json") == before


def test_set_legend_rename_recolor_reorder(draft):
    """第 4 步：图例改名、换色、调整顺序。"""
    result = _run(draft, "SET_LEGEND", LEGEND_ID, {
        "rename": {"关注": "需要关注"},
        "recolor": {"需要关注": "#2563eb"},
        "reorder": ["异常", "需要关注", "正常"],
    })
    assert result.ok, result.errors
    items = _component(result.definition, LEGEND_ID)["items"]
    assert [item["label"] for item in items] == ["异常", "需要关注", "正常"]
    assert items[1]["color"] == "#2563eb"
    assert items[0]["color"] == "#dc2626"


def test_set_legend_rejects_unregistered_symbol(draft):
    """未登记的图例符号必须被拒。"""
    result = _run(draft, "SET_LEGEND", LEGEND_ID, {
        "items": [{"label": "正常", "color": "#16a34a", "symbolRef": "pentagram"}],
    })
    assert not result.ok
    assert result.definition is None


def test_set_spacer_size(draft):
    """第 5 步：留白从 24 改成 48。"""
    result = _run(draft, "SET_SPACER", SPACER_ID, {"size": 48})
    assert result.ok, result.errors
    component = _component(result.definition, SPACER_ID)
    assert component["size"] == {"value": 48, "unit": "PX"}


def test_set_spacer_rejects_out_of_range(draft):
    """越界的留白尺寸必须被拒。"""
    result = _run(draft, "SET_SPACER", SPACER_ID, {"size": 5000})
    assert not result.ok
    assert result.definition is None


def test_set_divider_keeps_orientation(draft):
    """第 5 步：分隔线仍是水平线。"""
    result = _run(draft, "SET_DIVIDER", DIVIDER_ID, {"orientation": "HORIZONTAL"})
    assert result.ok, result.errors
    assert _component(result.definition, DIVIDER_ID)["orientation"] == "HORIZONTAL"


def test_set_repeater_metric_precision_and_prefix(draft):
    """第 6 步：指标卡改两位小数；文字子模板加「设备：」前缀。"""
    result = _run(draft, "SET_REPEATER", REPEATER_ID, {
        "children": [
            {"type": "metric_card", "precision": 2, "unit": "kWh"},
            {"type": "text", "prefix": "设备："},
        ],
    })
    assert result.ok, result.errors
    children = _region(result.definition, REPEATER_ID)["children"]
    metric = next(c for c in children if c["component"]["type"] == "METRIC_CARD")
    text = next(c for c in children if c["component"]["type"] == "TEXT")
    assert metric["component"]["metric"]["format"]["precision"] == 2
    assert metric["component"]["metric"]["format"]["unitLabel"] == "kWh"
    assert text["component"]["content"]["template"].startswith("设备：")
    # 分组占位符还在（没被前缀吃掉）。
    assert "{{deviceName}}" in text["component"]["content"]["template"]


def test_set_repeater_keeps_group_fields_and_values(draft):
    """第 6 步：改展示**不改**分组字段，也不改数值来源。"""
    result = _run(draft, "SET_REPEATER", REPEATER_ID, {
        "children": [{"type": "metric_card", "precision": 2}],
    })
    assert result.ok, result.errors
    component = _component(result.definition, REPEATER_ID)
    assert component["groupFields"] == ["deviceName"]
    # 分组字段登记还在（可绑字段没变）。
    assert "deviceName" in REPEATER_FIELDS


def test_set_repeater_horizontal_arrangement(draft):
    """第 7 步：组内横向排列。"""
    result = _run(draft, "SET_REPEATER", REPEATER_ID, {
        "arrangement": {"mode": "FLOW", "direction": "HORIZONTAL", "gap": 12},
    })
    assert result.ok, result.errors
    component = _component(result.definition, REPEATER_ID)
    assert component["arrangement"]["mode"] == "FLOW"
    assert component["arrangement"]["direction"] == "HORIZONTAL"
    # 间距落笔统一成协议 ``Length``（与容器排列同一套写法）。
    assert component["arrangement"]["gap"] == {"value": 12, "unit": "PX"}


def test_repeater_default_arrangement_gap_is_length(draft):
    """定稿里的重复区排列间距也是协议长度（前端读得懂）。"""
    arrangement = _component(draft, REPEATER_ID)["arrangement"]
    assert arrangement["gap"]["unit"] == "PX"
    assert isinstance(arrangement["gap"]["value"], int)


def test_set_timeline_label_field_switch_and_back(draft):
    """第 8 步：事件标签换成事件分类，再换回事件名称。"""
    result = _run(draft, "SET_TIMELINE", TIMELINE_ID, {"labelFieldRef": "eventCategory"})
    assert result.ok, result.errors
    component = _component(result.definition, TIMELINE_ID)
    assert component["labelFieldRef"] == "eventCategory"
    # 时间字段没动。
    assert component["timeFieldRef"] == "eventTime"
    assert "eventCategory" in TIMELINE_FIELDS

    back = _run(draft, "SET_TIMELINE", TIMELINE_ID, {"labelFieldRef": "eventName"})
    assert back.ok, back.errors
    assert _component(back.definition, TIMELINE_ID)["labelFieldRef"] == "eventName"
    # 分类字段仍然显示。
    assert _component(back.definition, TIMELINE_ID)["categoryFieldRef"] == "eventCategory"


def test_set_timeline_rejects_unknown_field(draft):
    """未登记的时间线字段必须被拒。"""
    result = _run(draft, "SET_TIMELINE", TIMELINE_ID, {"labelFieldRef": "eventMood"})
    assert not result.ok
    assert result.definition is None


def test_set_matrix_precision(draft):
    """第 9 步：矩阵值保留两位小数。"""
    result = _run(draft, "SET_MATRIX", MATRIX_ID, {
        "format": {"kind": "NUMBER", "precision": 2, "unitLabel": "kWh"},
    })
    assert result.ok, result.errors
    component = _component(result.definition, MATRIX_ID)
    assert component["format"]["precision"] == 2
    assert component["format"]["unitLabel"] == "kWh"
    # 行列绑定没动。
    assert component["rowFieldRef"] == "deviceName"
    assert component["columnFieldRef"] == "timeSlot"
    assert component["valueFieldRef"] == "energyKwh"


def test_set_matrix_swap_axes_keeps_values(draft):
    """第 9 步后半：行列对调 —— 数值跟着位置走。"""
    result = _run(draft, "SET_MATRIX", MATRIX_ID, {"swapAxes": True})
    assert result.ok, result.errors
    component = _component(result.definition, MATRIX_ID)
    assert component["rowFieldRef"] == "timeSlot"
    assert component["columnFieldRef"] == "deviceName"
    assert component["valueFieldRef"] == "energyKwh"


def test_set_pivot_formats(draft):
    """第 10 步：耗电量两位小数 + kWh；告警数保留整数。"""
    result = _run(draft, "SET_PIVOT_TABLE", PIVOT_ID, {
        "formats": {
            "energyKwh": {"kind": "NUMBER", "precision": 2, "unitLabel": "kWh"},
            "alarmCount": {"kind": "NUMBER", "precision": 0, "unitLabel": "条"},
        },
    })
    assert result.ok, result.errors
    formats = _component(result.definition, PIVOT_ID)["formats"]
    assert formats["energyKwh"]["precision"] == 2
    assert formats["energyKwh"]["unitLabel"] == "kWh"
    assert formats["alarmCount"]["precision"] == 0
    # 总计开关没动。
    component = _component(result.definition, PIVOT_ID)
    assert component["showRowTotals"] is False
    assert component["showColumnTotals"] is False


def test_set_pivot_precision_written_as_string_is_accepted(draft):
    """精度写成**数字字符串**也要收下（现场实证 run12 第 10 步）。

    模型把 ``precision`` 写成 ``"2"``（带引号）时，旧实现只认 Python 的
    ``int`` → 报「小数位必须是整数」，而错误信息又不说清收到的是什么类型，
    模型在同一个错上连改 8 轮数值才放弃。
    ``"2"`` 与 ``2`` 是**同一个值**的两种写法，不该把整轮修改判死。
    """
    result = _run(draft, "SET_PIVOT_TABLE", PIVOT_ID, {
        "formats": {
            "energyKwh": {"kind": "NUMBER", "precision": "2", "unitLabel": "kWh"},
            "alarmCount": {"kind": "NUMBER", "precision": "0", "unitLabel": "条"},
        },
    })
    assert result.ok, result.errors
    formats = _component(result.definition, PIVOT_ID)["formats"]
    assert formats["energyKwh"]["precision"] == 2
    assert formats["alarmCount"]["precision"] == 0


def test_set_matrix_precision_written_as_float_is_accepted(draft):
    """精度写成整值浮点（``2.0``）同样收下（与第三批图表/表格口径一致）。"""
    result = _run(draft, "SET_MATRIX", MATRIX_ID, {
        "format": {"kind": "NUMBER", "precision": 2.0, "unitLabel": "kWh"},
    })
    assert result.ok, result.errors
    assert _component(result.definition, MATRIX_ID)["format"]["precision"] == 2


def test_precision_that_is_not_a_number_is_rejected_with_type(draft):
    """真的不是数字时仍要拒，但**要说清收到的是什么类型**。

    模型要能看出自己错在哪：只说「必须是整数」而不说「你给的是字符串」，
    模型会把同一个错反复改数值（现场实证 run12 第 10 步：8 轮）。
    """
    result = _run(draft, "SET_MATRIX", MATRIX_ID, {
        "format": {"kind": "NUMBER", "precision": "两位"},
    })
    assert not result.ok
    assert result.definition is None
    issue = next(e for e in result.errors if e.get("reason") == "invalid_format")
    assert issue.get("receivedType") == "string"
    assert issue.get("requiredType") == "integer"
    assert "整数" in str(issue.get("message"))


def test_set_pivot_totals_requires_binding(draft):
    """没有绑定汇总结果时，打开总计必须被拒（不许把明细求和当真值）。"""
    stripped = draft.model_copy(deep=True)
    for region in stripped.regions or []:
        if region.get("id") == PIVOT_ID:
            region["binding"] = {
                key: value for key, value in (region.get("binding") or {}).items()
                if key != "summaries"
            }
    before = stripped.model_dump(mode="json")
    result = _run(stripped, "SET_PIVOT_TABLE", PIVOT_ID, {"showRowTotals": True})
    assert not result.ok
    assert result.definition is None
    reasons = [str(error.get("reason")) for error in result.errors]
    assert "totals_binding_missing" in reasons
    assert stripped.model_dump(mode="json") == before


def test_set_pivot_totals_with_binding(draft):
    """有绑定时才能打开总计；关掉时明细与格式都保留。"""
    opened = _run(draft, "SET_PIVOT_TABLE", PIVOT_ID, {
        "showRowTotals": True, "showColumnTotals": True,
    })
    assert opened.ok, opened.errors
    component = _component(opened.definition, PIVOT_ID)
    assert component["showRowTotals"] is True
    assert component["showColumnTotals"] is True
    # 绑定还在（不是把明细求和当真值）。
    summaries = _region(opened.definition, PIVOT_ID)["binding"]["summaries"]
    assert {item["fieldRef"] for item in summaries} == {"rowTotals", "columnTotals"}
    assert all(item["basis"] == "FULL_RESULT" for item in summaries)

    closed = _run(draft, "SET_PIVOT_TABLE", PIVOT_ID, {
        "showRowTotals": False, "showColumnTotals": False,
    })
    assert closed.ok, closed.errors
    closed_component = _component(closed.definition, PIVOT_ID)
    assert closed_component["showRowTotals"] is False
    assert closed_component["showColumnTotals"] is False
    assert closed_component["formats"] == component["formats"]


def test_pivot_totals_come_from_binding_not_visible_sum(payload):
    """透视结果声明的总计口径是「完整口径」，不是可见明细。"""
    body = _payload_region(payload, PIVOT_ID)["payload"]
    assert body["totalsBasis"] == "FULL_RESULT"


# --------------------------------------------------------------------------
# 3. 展示修改不改源值 / 来源 / 口径 / 全量合计
# --------------------------------------------------------------------------

def test_display_edits_do_not_change_other_regions(draft, payload):
    """改图片 / 图例 / 留白之后，别处的载荷一个字节都不变。"""
    before = {r["regionId"]: r["payload"] for r in payload["regions"]}
    result = _run(draft, "SET_IMAGE", IMAGE_ID, {"fit": "COVER"})
    assert result.ok, result.errors
    after = build_report_preview_payload(
        result.definition.model_dump(mode="json"),
        dict(BATCH4_PREVIEW_CONTEXT),
        plan=plan_copy(),
    )
    after_map = {r["regionId"]: r["payload"] for r in after["regions"]}
    for region_id in (MATRIX_ID, PIVOT_ID, TIMELINE_ID, REPEATER_ID):
        assert after_map[region_id] == before[region_id], region_id


def test_display_edits_keep_source_mode_and_marker(draft, payload):
    """展示修改不碰来源模式，也不碰「示意数据」标识。"""
    result = _run(draft, "SET_LEGEND", LEGEND_ID, {"recolor": {"正常": "#111111"}})
    assert result.ok, result.errors
    after = build_report_preview_payload(
        result.definition.model_dump(mode="json"),
        dict(BATCH4_PREVIEW_CONTEXT),
        plan=plan_copy(),
    )
    region = _payload_region(after, LEGEND_ID)
    assert region["payload"].get("sourceMode") == "simulated"
    assert region["payload"].get("marker") == "示意数据"


# --------------------------------------------------------------------------
# 4. 取值域只定义一次
# --------------------------------------------------------------------------

def test_field_catalogs_are_the_only_source():
    """四套字段目录各自登记自己的能力，能力目录读的就是它们。"""
    assert set(REPEATER_FIELDS) == {"deviceName", "roomName", "energyKwh"}
    assert set(TIMELINE_FIELDS) == {"eventTime", "eventName", "eventCategory"}
    assert set(MATRIX_FIELDS) == {"deviceName", "timeSlot", "energyKwh"}
    assert set(PIVOT_FIELDS) == {
        "roomName", "deviceName", "date", "energyKwh", "alarmCount", "loadRate",
    }
    # 比率**不可加**：不进任何总计。
    assert PIVOT_FIELDS["loadRate"]["additive"] is False
    assert PIVOT_FIELDS["energyKwh"]["additive"] is True


def test_assets_and_symbols_are_registered():
    """图片资产与图例符号都有登记，且不接受任意路径。"""
    assert set(IMAGE_ASSETS) == {"machine_room_layout", "machine_room_overview"}
    for asset in IMAGE_ASSETS.values():
        assert asset["src"].startswith("/playground/pages/assets/")
        assert asset["src"].endswith(".svg")
    assert set(LEGEND_SYMBOLS) == {"circle", "square", "triangle", "diamond", "line"}


# --------------------------------------------------------------------------
# 5. 模拟供数剖面（故障注入用的固定样例）
# --------------------------------------------------------------------------

def test_sample_profiles_produce_fault_states():
    """故障注入剖面走的是**真实载荷构造**，不是临时拼的假数据。

    验收要的几种故障态（空数据 / 组内取值为空 / 无效时刻 / 交叉键重复）
    在默认样例里造不出来；剖面让它们能被真实的渲染路径画出来。
    """
    from app.services.report_component_payload_service import (
        build_matrix_payload,
        build_repeater_payload,
        build_timeline_payload,
    )

    # 空数据：一组都没有。
    empty = build_repeater_payload(
        {
            "component": {
                "type": "REPEATER",
                "groupFields": ["deviceName"],
                "dataProfile": "EMPTY",
            },
            "children": [],
        },
        child_regions=[],
    )
    assert empty["groups"] == []

    # 组内取值为空：是 null，**不是 0**。
    nulled = build_repeater_payload(
        {
            "component": {
                "type": "REPEATER",
                "groupFields": ["deviceName"],
                "dataProfile": "NULL_GROUP_VALUE",
            },
            "children": [],
        },
        child_regions=[],
    )
    assert nulled["groups"]
    for group in nulled["groups"]:
        assert group["values"]["energyKwh"] is None

    # 无效时刻：进诊断，不混进排好的序列。
    timeline = build_timeline_payload({
        "component": {
            "type": "TIMELINE",
            "timeFieldRef": "eventTime",
            "labelFieldRef": "eventName",
            "categoryFieldRef": "eventCategory",
            "dataProfile": "INVALID_TIME",
        },
    })
    assert len(timeline["invalidEvents"]) == 1
    assert [d["code"] for d in timeline["diagnostics"]] == ["TIMELINE_INVALID_TIME"]
    assert all(event.get("timeValid") for event in timeline["events"])

    # 重复交叉键：那一格不取数，状态是 DUPLICATE，并给诊断。
    matrix = build_matrix_payload({
        "component": {
            "type": "MATRIX",
            "rowFieldRef": "deviceName",
            "columnFieldRef": "timeSlot",
            "valueFieldRef": "energyKwh",
            "dataProfile": "DUPLICATE_KEY",
            "format": {"kind": "NUMBER", "precision": 1, "unitLabel": "kWh"},
        },
    })
    duplicate_cells = [
        cell
        for row in matrix["rows"]
        for cell in row["cells"]
        if cell["state"] == "DUPLICATE"
    ]
    assert duplicate_cells
    assert all(cell["value"] is None for cell in duplicate_cells)
    assert [d["code"] for d in matrix["diagnostics"]] == ["MATRIX_DUPLICATE_KEY"]


def test_default_profile_keeps_the_normal_sample():
    """没填剖面就是默认剖面 —— 产品路径的行为一个字都不变。"""
    from app.services.report_component_registry import (
        matrix_sample,
        repeater_sample,
        timeline_sample,
    )

    assert len(repeater_sample()["groups"]) == 3
    assert len(timeline_sample()["events"]) == 5
    assert len(matrix_sample()["records"]) == 6
    # 剖面是**供数侧**的开关，不改样例本身。
    assert len(repeater_sample()["groups"]) == 3


# --------------------------------------------------------------------------
# 6. 真实实跑暴露的三个缺陷（回归钉死）
# --------------------------------------------------------------------------

def test_set_matrix_swap_axes_is_not_applied_twice(draft):
    """行列对调**只做一次**。

    实跑里模型把同一次对调说了两遍：既把行列字段互换，又把
    ``swapAxes`` 置 true —— 对调两次等于没对调（页面看着毫无变化）。
    这里钉死：两种写法都只对调一次。
    """
    # 只用 swapAxes。
    only_flag = _run(draft, "SET_MATRIX", MATRIX_ID, {"swapAxes": True})
    assert only_flag.ok, only_flag.errors
    component = _component(only_flag.definition, MATRIX_ID)
    assert component["rowFieldRef"] == "timeSlot"
    assert component["columnFieldRef"] == "deviceName"

    # 两种一起给：仍然是**对调一次**，不是零次也不是两次。
    both = _run(draft, "SET_MATRIX", MATRIX_ID, {
        "rowFieldRef": "timeSlot",
        "columnFieldRef": "deviceName",
        "swapAxes": True,
    })
    assert both.ok, both.errors
    component = _component(both.definition, MATRIX_ID)
    assert component["rowFieldRef"] == "timeSlot", component
    assert component["columnFieldRef"] == "deviceName", component


def test_set_legend_accepts_old_name_in_recolor_and_reorder(draft):
    """改名 + 换色 + 调顺序：换色与顺序按**旧名**写也算数。

    实跑里模型写的是旧名（「关注」），而改名已经先落了一次；
    后端原来只认新名，于是整批试做失败。
    """
    result = _run(draft, "SET_LEGEND", LEGEND_ID, {
        "rename": {"关注": "需要关注"},
        "recolor": {"关注": "#1e88e5"},
        "reorder": ["异常", "关注", "正常"],
    })
    assert result.ok, result.errors
    items = _component(result.definition, LEGEND_ID)["items"]
    labels = [item["label"] for item in items]
    assert labels == ["异常", "需要关注", "正常"], labels
    colors = {item["label"]: item["color"] for item in items}
    assert colors["需要关注"].lower() == "#1e88e5", colors


def test_copy_region_can_give_the_copy_a_new_name(draft):
    """复制件可以**起新名字**（说明书第 11 步：「新区域命名为…」）。

    复制件是新 id、内部引用重写，**原件一个字节都不改**。
    """
    from app.services.edit_capabilities.blocks import SetPresentationParams

    result = _run(draft, "SET_PRESENTATION", LEGEND_ID, {
        "operations": [{
            "op": "COPY_REGION",
            "params": {
                "regionId": LEGEND_ID,
                "newRegionId": "region_3_copy_test",
                "newName": "状态图例副本",
            },
        }],
    })
    assert result.ok, result.errors
    names = [
        region.get("name")
        for region in result.definition.regions or []
        if str(region.get("id") or "").startswith("region_3")
    ]
    assert "状态图例" in names, names
    assert "状态图例副本" in names, names
    # 原件的 id 与名字都没动。
    original = next(
        region for region in result.definition.regions or []
        if region.get("id") == LEGEND_ID
    )
    assert original.get("name") == "状态图例"


# --------------------------------------------------------------------------
# 6. 「用户要的那件事」必须被必填参数承载（第四批主链第 7 / 11 步）
# --------------------------------------------------------------------------

#: 主链第 7 步的原话（组内横向排列）。
STEP07_TEXT = (
    "把「逐设备概览」每组内部改成横向排列，设备名称在左、耗电量指标卡在右，"
    "保持分组和数据不变。"
)
#: 主链第 11 步的原话（复制并命名）。
STEP11_TEXT = "复制「状态图例」，新区域命名为「状态图例副本」，放在原图例后面。"


def test_intent_guard_rejects_repeater_without_arrangement(draft):
    """第 7 步：只提交 children（还是上一轮的参数）→ **当场拒绝**。

    实跑里模型这么提交过：试做「通过」、定义一个字节没变，用户看到的是
    「改了等于没改」。这里钉死：缺 ``arrangement`` 必须明确失败，并说清
    该补什么。
    """
    result = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_REPEATER",
            "target": {"regionId": REPEATER_ID},
            "params": {"children": [{"index": "0", "type": "text", "prefix": "设备："}]},
        }],
        user_message=STEP07_TEXT,
    )
    assert not result.ok, result.facts
    reasons = [str(item.get("reason") or "") for item in result.errors or []]
    assert "intent_param_missing" in reasons, reasons
    message = " ".join(str(item.get("message") or "") for item in result.errors or [])
    assert "arrangement" in message, message
    # 原草稿不受影响。
    assert result.definition is None


def test_intent_guard_accepts_repeater_with_arrangement(draft):
    """补上 ``arrangement`` 就该放行（同一句话，不是同一种失败）。"""
    result = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_REPEATER",
            "target": {"regionId": REPEATER_ID},
            "params": {"arrangement": {"mode": "FLOW", "direction": "HORIZONTAL"}},
        }],
        user_message=STEP07_TEXT,
    )
    assert result.ok, result.errors


def test_intent_guard_rejects_copy_without_new_name(draft):
    """第 11 步：复制件没给新名字 → **当场拒绝**并点名 ``newName``。"""
    result = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_PRESENTATION",
            "target": {"regionId": LEGEND_ID},
            "params": {"operations": [{
                "op": "COPY_REGION",
                "params": {"regionId": LEGEND_ID, "newRegionId": "region_3_copy_guard"},
            }]},
        }],
        user_message=STEP11_TEXT,
    )
    assert not result.ok, result.facts
    reasons = [str(item.get("reason") or "") for item in result.errors or []]
    assert "intent_param_missing" in reasons, reasons
    message = " ".join(str(item.get("message") or "") for item in result.errors or [])
    assert "newName" in message, message


def test_intent_guard_accepts_copy_with_new_name(draft):
    """给了 ``newName`` 就该放行（复制件真的带上了名字）。"""
    result = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_PRESENTATION",
            "target": {"regionId": LEGEND_ID},
            "params": {"operations": [{
                "op": "COPY_REGION",
                "params": {
                    "regionId": LEGEND_ID,
                    "newRegionId": "region_3_copy_guard2",
                    "newName": "状态图例副本",
                },
            }]},
        }],
        user_message=STEP11_TEXT,
    )
    assert result.ok, result.errors
    names = [
        region.get("name")
        for region in result.definition.regions or []
        if str(region.get("id") or "").startswith("region_3_copy_guard2")
    ]
    assert names == ["状态图例副本"], names


#: 主链第 9 步a 的原话（矩阵两位小数）。
STEP09A_TEXT = "把「设备时段矩阵」的耗电量改为保留2位小数，保持单位kWh。"
#: 主链第 9 步b 的原话（矩阵行列对调，**保持**两位小数）。
STEP09B_TEXT = (
    "把「设备时段矩阵」的行列对调：行显示时段，列显示设备名称，"
    "值仍为原耗电量，保持2位小数。"
)


def test_intent_guard_requires_matrix_precision(draft):
    """第 9 步：提交了 SET_MATRIX 却**没带小数位** → 当场拒绝。

    实跑里模型这么提交过：行列改对了，小数位没改（页面还是 62.5 kWh），
    用户要的「两位小数」被悄悄丢掉。
    """
    result = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_MATRIX",
            "target": {"regionId": MATRIX_ID},
            "params": {
                "rowFieldRef": "deviceName",
                "columnFieldRef": "timeSlot",
                "valueFieldRef": "energyKwh",
            },
        }],
        user_message=STEP09A_TEXT,
    )
    assert not result.ok, result.facts
    reasons = [str(item.get("reason") or "") for item in result.errors or []]
    assert "intent_param_missing" in reasons, reasons
    message = " ".join(str(item.get("message") or "") for item in result.errors or [])
    assert "precision" in message, message


def test_intent_guard_accepts_matrix_with_precision(draft):
    """带上 ``format.precision=2`` 就该放行。"""
    result = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_MATRIX",
            "target": {"regionId": MATRIX_ID},
            "params": {
                "rowFieldRef": "deviceName",
                "columnFieldRef": "timeSlot",
                "valueFieldRef": "energyKwh",
                "format": {"precision": 2},
            },
        }],
        user_message=STEP09A_TEXT,
    )
    assert result.ok, result.errors


def test_intent_guard_allows_keeping_the_current_precision(draft):
    """「**保持**两位小数」不该被拦：当前已经是两位了，不用再写一遍。

    判据来自**当前定义**（试做层才知道），不是从提交的参数猜。
    """
    first = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_MATRIX",
            "target": {"regionId": MATRIX_ID},
            "params": {
                "rowFieldRef": "deviceName",
                "columnFieldRef": "timeSlot",
                "valueFieldRef": "energyKwh",
                "format": {"precision": 2},
            },
        }],
        user_message=STEP09A_TEXT,
    )
    assert first.ok, first.errors
    result = run_trial(
        definition=first.definition,
        operations=[{
            "op": "SET_MATRIX",
            "target": {"regionId": MATRIX_ID},
            "params": {
                "rowFieldRef": "timeSlot",
                "columnFieldRef": "deviceName",
                "valueFieldRef": "energyKwh",
            },
        }],
        user_message=STEP09B_TEXT,
    )
    assert result.ok, result.errors


def test_capability_tolerates_json_string_for_object_and_list_params(draft):
    """模型把**对象 / 列表字段写成 JSON 字符串**时，要能无损还原。

    现场实证（run10 第 9 步）：模型把矩阵格式写成
    ``"format": "{\"kind\": \"NUMBER\", \"precision\": 2}"`` ——
    契约认的是对象，写法不同但**无损**：归一那一层还原后再校验，
    模型不必为此重写整份参数。
    """
    result = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_MATRIX",
            "target": {"regionId": MATRIX_ID},
            "params": {
                "rowFieldRef": "deviceName",
                "columnFieldRef": "timeSlot",
                "valueFieldRef": "energyKwh",
                "format": '{"kind": "NUMBER", "precision": 2, "unitLabel": "kWh"}',
            },
        }],
        user_message=STEP09A_TEXT,
    )
    assert result.ok, result.errors
    component = _component(result.definition, MATRIX_ID)
    assert component.get("format", {}).get("precision") == 2, component.get("format")
    assert component.get("format", {}).get("unitLabel") == "kWh", component.get("format")


def test_intent_guard_accepts_precision_written_as_json_string(draft):
    """闸门不能因为「写法不同」把模型挡在门外。

    闸门放行 → 由能力层给**更准**的类型错误；闸门反复拦同一个写法 →
    模型会一直改不对，最后耗尽迭代（run10 第 9 步现场）。
    """
    result = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_MATRIX",
            "target": {"regionId": MATRIX_ID},
            "params": {
                "rowFieldRef": "deviceName",
                "columnFieldRef": "timeSlot",
                "valueFieldRef": "energyKwh",
                "format": '{"kind": "NUMBER", "precision": 2, "unitLabel": "kWh"}',
            },
        }],
        user_message=STEP09A_TEXT,
    )
    assert result.ok, result.errors


def test_intent_guard_does_not_fire_on_unrelated_request(draft):
    """**不误伤**：与组件内部参数无关的话，原样放行。"""
    result = run_trial(
        definition=draft,
        operations=[{
            "op": "SET_SPACER",
            "target": {"regionId": SPACER_ID},
            "params": {"size": 48},
        }],
        user_message="把「段间留白」从24像素改为48像素，保留「内容分隔线」为水平线。",
    )
    assert result.ok, result.errors


def test_submit_tool_rejects_legacy_plan_for_component_internal_intent():
    """**旧的一步一意图格式**在**提交层**就被拒（20261123 重构 05 §3）。

    旧契约是「旧格式也必须过意图核对（intent_param_missing + 指路
    SET_REPEATER/arrangement）」；重构后旧格式（intent/operation）整体
    停止受理 —— 组件内部诉求也一样，必须改写成 capabilities 清单再交。
    """
    from app.tools.submit_edit_plan_tool import run as submit_edit_plan

    result = submit_edit_plan(
        operations=[],
        operation={"intent": "CHANGE_METRIC", "metricIntent": "横向排列，设备名称在左"},
        originalRequest=STEP07_TEXT,
        intent="CHANGE_METRIC",
    )
    assert result.get("accepted") is False, result
    assert "旧格式（intent/operation）已停止受理" in str(result.get("error") or "")


def test_rule_fast_path_defers_repeater_inner_arrangement(draft):
    """重复区**组内排列**必须整句让路给模型支路（主链第 7 步的真正堵点）。

    实测：规则层认不出「组内排列」，把整句当成**更换指标** —— 候选卡写着
    「更换指标」，用户点了「接受修改」，组内还是上下叠放，报表一个字没变。
    """
    from app.services.template_edit_engine import TemplateEditEngine

    engine = TemplateEditEngine()
    result = engine.parse(
        message=STEP07_TEXT, definition=draft, selected_region_id=None,
    )
    intent = str(
        result.intent.value if hasattr(result.intent, "value") else result.intent
    )
    assert intent == "UNKNOWN", (intent, result.operation)


def test_rule_fast_path_keeps_container_group_arrangement(draft):
    """**容器分组**的并排排列仍由规则层处理（不该被上面的让路规则抢走）。

    「把前两张卡片组成一组并排显示」说的是**容器**排布，不是重复区组内。
    """
    from app.services.template_edit_engine import TemplateEditEngine

    engine = TemplateEditEngine()
    result = engine.parse(
        message="把前两张卡片组成一组并排显示，间距 16",
        definition=draft,
        selected_region_id=None,
    )
    intent = str(
        result.intent.value if hasattr(result.intent, "value") else result.intent
    )
    assert intent == "APPLY_PRESENTATION", (intent, result.operation)


def test_rule_fast_path_copy_carries_the_new_name(draft):
    """**规则快路**复制时也要带上新名字（主链第 11 步走的是这条路）。

    实跑里「复制…新区域命名为…」被规则快路接走，而快路只给了
    ``regionId`` / ``newRegionId`` —— 复制件沿用原名，用户要的名字没生效。
    """
    from app.services.template_edit_engine import TemplateEditEngine

    engine = TemplateEditEngine()
    target = next(
        region for region in draft.regions or []
        if region.get("id") == LEGEND_ID
    )
    operations = engine._parse_presentation(STEP11_TEXT, draft, target)
    copies = [
        item for item in operations
        if str(item.get("op") or "") == "COPY_REGION"
    ]
    assert copies, operations
    assert copies[0]["params"].get("newName") == "状态图例副本", copies[0]


def test_trial_refuses_a_plan_that_maps_to_no_capability_operation(draft):
    """「一步一意图」的诉求不再被**静默吞掉**（原缺陷的反向守卫）。

    原缺陷：模型把「组内横向排列」写进 metricIntent，试做「通过」了
    但一步都没执行、草稿一个字没变。20261123 重构后 ``CHANGE_METRIC``
    映射成了**真实执行**的换指标操作 —— 要么明确失败、要么真的改：
    「试做通过但什么都没发生」这条死路已经封掉。
    """
    from app.services.edit_trial_service import run_trial

    result = run_trial(
        definition=draft,
        operations=[{"op": "CHANGE_METRIC", "target": {"regionId": REPEATER_ID},
                     "params": {"metricIntent": "横向排列，设备名称在左、耗电量指标卡在右"}}],
    )
    if result.ok:
        # 真的执行了：目标区域出现在 modified 里，定义有产出。
        modified = {item.get("regionId") for item in result.facts.get("modified") or []}
        assert REPEATER_ID in modified, result.facts
        assert result.definition is not None
    else:
        # 或者明确失败并给出原因。
        assert result.errors, result.facts
        assert result.definition is None
