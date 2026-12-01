"""第七批 G06：**运行参数真的收窄对象集合**（FILTER_PARAMETER 的业务效果）。

**这个文件钉死的几件事**
----------------------
1. 参数选一台设备 → 设备表**只剩这一台**，卡片合计 = 这一台的耗电，
   趋势总量同步缩小（不是「过滤完明细、总计还按全部算」）。
2. 参数选两台 → 两台都在。
3. 参数回到「全部」→ 恢复全量。
4. 参数只作用于它声明的 ``targetRegionIds``；**其它区域不受影响**。
5. 载荷里带 ``appliedScope`` —— 收窄这件事**可核对**。
6. 确定性：同一份定义 + 同一组参数值 → 同一份载荷。

运行：``cd backend && python -m pytest tests/test_batch7_parameters.py -q``
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.simulated_data_service import generate_simulated_data  # noqa: E402

SHANGHAI = "Asia/Shanghai"

PARAMETER_NAME = "设备选择"


def _definition(*, target_region_ids: list[str] | None = None) -> dict[str, Any]:
    """一份带「设备对象集参数」的最小报表定义。

    默认作用范围是**明细表 + 合计卡**（docstring 第 1 条：卡片合计要跟着
    收窄后的集合走）；「只影响声明区域」那条用 ``target_region_ids`` 显式
    缩到只有表，验证卡片不受影响。
    """
    targets = (
        target_region_ids if target_region_ids is not None else ["r_table", "r_card"]
    )
    return {
        "metadata": {"name": "参数收窄验收", "definitionId": "def_batch7_params"},
        "defaults": {
            "scope": {"selectors": {"machineRoomId": ["room_a"]}},
            "timeWindow": {
                "type": "CALENDAR",
                "timezone": SHANGHAI,
                "unit": "DAY",
                "offset": -1,
                "count": 1,
            },
            "grain": {"unit": "HOUR"},
        },
        # 第五批：参数**定义**属于模板。
        "parameters": {
            PARAMETER_NAME: {
                "name": PARAMETER_NAME,
                "type": "OBJECT_SET",
                "label": "设备选择",
                "required": False,
                "defaultValue": [],
            }
        },
        "regions": [
            {
                "id": "r_panel",
                "name": "设备选择",
                "role": "DESCRIPTION",
                "component": {
                    "type": "PARAMETER_PANEL",
                    "parameterRefs": [PARAMETER_NAME],
                    "targetRegionIds": targets,
                    "applyMode": "ON_SUBMIT",
                },
            },
            {
                "id": "r_table",
                "name": "设备明细",
                "role": "DETAIL",
                "component": {
                    "type": "TABLE",
                    "columns": [
                        {"fieldRef": "deviceName", "label": "设备名称"},
                        {"fieldRef": "energyKwh", "label": "耗电量"},
                    ],
                },
                "templateBinding": {
                    "previewSpec": {
                        "kind": "energy",
                        "unit": "kWh",
                        "metrics": [],
                        "columns": [
                            {"fieldRef": "deviceName", "label": "设备名称"},
                            {"fieldRef": "energyKwh", "label": "耗电量"},
                        ],
                    }
                },
            },
            {
                "id": "r_card",
                "name": "总耗电",
                "role": "SUMMARY",
                "component": {"type": "METRIC_CARD", "metrics": []},
                "templateBinding": {
                    "previewSpec": {"kind": "energy", "unit": "kWh", "metrics": []}
                },
            },
        ],
    }


def _context(**parameter_values: Any) -> dict[str, Any]:
    return {
        "timezone": SHANGHAI,
        "anchorTime": "2026-11-23T00:00:00+08:00",
        "windowStart": "2026-11-22T00:00:00+08:00",
        "windowEnd": "2026-11-23T00:00:00+08:00",
        "grain": "HOUR",
        "parameterValues": dict(parameter_values),
    }


def _device_names(payload: dict[str, Any]) -> list[str]:
    rows = payload.get("rows") or []
    names: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("deviceName")
        if name:
            names.append(str(name))
    return names


def _total(payload: dict[str, Any]) -> float:
    value = payload.get("value")
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return 0.0


def _all_device_names(definition: dict[str, Any]) -> list[str]:
    payloads = generate_simulated_data(definition, _context())
    return _device_names(payloads["r_table"])


# ---------------------------------------------------------------- 判据


def test_all_devices_without_parameter() -> None:
    definition = _definition()
    payloads = generate_simulated_data(definition, _context())
    names = _device_names(payloads["r_table"])
    assert len(names) >= 2, "样例里至少要有两台设备"


def test_parameter_narrows_to_one_device() -> None:
    definition = _definition()
    all_names = _all_device_names(definition)
    target = all_names[0]

    payloads = generate_simulated_data(definition, _context(**{PARAMETER_NAME: [target]}))
    names = _device_names(payloads["r_table"])
    assert names == [target], f"明细表应该只剩 {target}，实际 {names}"


def test_parameter_narrows_to_two_devices() -> None:
    definition = _definition()
    all_names = _all_device_names(definition)
    chosen = all_names[:2]

    payloads = generate_simulated_data(
        definition, _context(**{PARAMETER_NAME: list(chosen)})
    )
    names = _device_names(payloads["r_table"])
    assert sorted(names) == sorted(chosen)


def test_parameter_back_to_all_restores_everything() -> None:
    definition = _definition()
    all_names = _all_device_names(definition)
    target = all_names[0]

    narrowed = generate_simulated_data(definition, _context(**{PARAMETER_NAME: [target]}))
    restored = generate_simulated_data(definition, _context(**{PARAMETER_NAME: []}))
    assert _device_names(restored["r_table"]) == all_names
    assert _device_names(narrowed["r_table"]) != all_names


def test_total_follows_the_narrowed_object_set() -> None:
    definition = _definition()
    all_names = _all_device_names(definition)
    target = all_names[0]

    full = generate_simulated_data(definition, _context())
    narrowed = generate_simulated_data(
        definition, _context(**{PARAMETER_NAME: [target]})
    )
    assert _total(narrowed["r_card"]) < _total(full["r_card"]), (
        "收窄后总耗电必须小于全量总耗电"
    )


def test_applied_scope_is_visible_in_the_payload() -> None:
    definition = _definition()
    all_names = _all_device_names(definition)
    target = all_names[0]

    payloads = generate_simulated_data(
        definition, _context(**{PARAMETER_NAME: [target]})
    )
    scope = payloads["r_table"].get("appliedScope")
    assert isinstance(scope, dict), "载荷里要能看到这次收窄（appliedScope）。"
    assert PARAMETER_NAME in (scope.get("parameters") or [])
    assert scope.get("objectCount") == 1


def test_parameter_only_affects_its_target_regions() -> None:
    # 面板声明只作用在 r_table → r_card 不受影响。
    definition = _definition(target_region_ids=["r_table"])
    all_names = _all_device_names(definition)
    target = all_names[0]

    full = generate_simulated_data(definition, _context())
    narrowed = generate_simulated_data(
        definition, _context(**{PARAMETER_NAME: [target]})
    )
    assert _total(narrowed["r_card"]) == _total(full["r_card"]), (
        "不在作用范围内的区域不受影响"
    )
    assert _device_names(narrowed["r_table"]) == [target]


def test_same_input_gives_same_result() -> None:
    definition = _definition()
    all_names = _all_device_names(definition)
    target = all_names[0]
    first = generate_simulated_data(definition, _context(**{PARAMETER_NAME: [target]}))
    second = generate_simulated_data(definition, _context(**{PARAMETER_NAME: [target]}))
    assert first == second


# ------------------------------------------------------- 「全部」的自然表达


def test_chinese_all_sentinel_is_normalized_to_empty_set() -> None:
    """模型写「全部设备」这种自然表达时，**不该**硬失败。

    真实踩到过：模型把 OBJECT_SET 的 ``defaultValue`` 写成 ``"全部设备"``
    （不是裸的「全部」），精确哨兵集合认不到 → 参数定义校验直接抛错 →
    整份报表转草稿失败（``TEMPLATE_BUILD_FAILED``）。
    """
    from app.services.parameter_service import is_all_parameter_value, normalize_parameter_spec

    for written in ("全部设备", "所有设备", "全选", "默认全部", "ALL", "*", "全部"):
        spec = normalize_parameter_spec(
            {
                "name": "设备对象集",
                "type": "OBJECT_SET",
                "label": "设备对象集",
                "defaultValue": written,
                "required": True,
                "editable": True,
            }
        )
        assert spec["defaultValue"] == [], f"「{written}」应归一成空集合（全部）"
        assert is_all_parameter_value(written), f"「{written}」应被认成「全部」"


def test_chinese_all_sentinel_does_not_break_parameter_panel_registration() -> None:
    """定义层登记参数时带「全部设备」默认值 → 照样能定稿。"""
    from app.services.report_parameter_panel_builder import build_parameter_panel_region

    _, _, parameters = build_parameter_panel_region(
        title="设备选择",
        region_id="r_panel",
        bindings={},
        parameter_specs=[
            {
                "name": "设备对象集",
                "type": "OBJECT_SET",
                "label": "设备对象集",
                "defaultValue": "全部设备",
                "required": True,
                "editable": True,
            }
        ],
    )
    assert parameters["设备对象集"]["defaultValue"] == [], parameters


def test_chinese_all_sentinel_does_not_narrow_the_object_set() -> None:
    """运行值写「全部设备」→ **不收窄**（还是全部设备），不是收成 0 台。"""
    definition = _definition()
    all_names = _all_device_names(definition)

    payloads = generate_simulated_data(
        definition, _context(**{PARAMETER_NAME: ["全部设备"]})
    )
    assert _device_names(payloads["r_table"]) == all_names, (
        "「全部设备」表示不收窄，明细应保持全量"
    )
