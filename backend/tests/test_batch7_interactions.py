"""第七批：三类**交互动作**的专项测试。

判据（每条都对应一条硬纪律）：

1. ``enabled=false`` → 不执行（也不许有副作用）；
2. 点选只认**稳定身份**，字段值由服务端从自己生成的载荷里取；
3. ``REGISTERED_LINK`` / ``DRILL_DOWN`` 只允许**已登记的只读目标**；
4. 失败一律**明确报错**，现场不变。
"""
from __future__ import annotations

import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.services.interaction_service import (  # noqa: E402
    InteractionError,
    execute_interaction,
    find_object_detail,
    find_object_record,
    interaction_enabled,
    interaction_of,
    normalize_interaction,
    registered_target,
    registered_target_refs,
    resolve_action,
    validate_interaction,
)


# --------------------------------------------------------------------------
# 样例
# --------------------------------------------------------------------------

def _region(**interaction) -> dict:
    return {
        "regionId": "region_ranking",
        "name": "设备耗电排名",
        "componentType": "CHART",
        "interaction": interaction,
    }


def _preview() -> dict:
    """一份服务端生成的载荷（图表点 + 设备明细表行）。"""
    return {
        "regions": [
            {
                "regionId": "region_ranking",
                "payload": {
                    "chartKind": "BAR",
                    "xLabels": ["空调1#", "空调2#"],
                    "yValues": [120.4, 96.8],
                    "points": [
                        {"objectId": "dev-1", "deviceName": "空调1#", "energyKwh": 120.4},
                        {"objectId": "dev-2", "deviceName": "空调2#", "energyKwh": 96.8},
                    ],
                },
            },
            {
                "regionId": "region_detail",
                "payload": {
                    "columns": [
                        {"fieldRef": "deviceName", "label": "设备名称"},
                        {"fieldRef": "energyKwh", "label": "耗电量"},
                        {"fieldRef": "status", "label": "状态"},
                    ],
                    "rows": [
                        {
                            "deviceName": "空调1#",
                            "energyKwh": 120.4,
                            "status": "运行",
                        }
                    ],
                },
            },
        ]
    }


_PARAM_SPECS = {
    "设备选择": {
        "name": "设备选择",
        "type": "OBJECT_SET",
        "label": "设备选择",
    }
}


# --------------------------------------------------------------------------
# 规格归一与开关
# --------------------------------------------------------------------------

def test_normalize_defaults_to_disabled() -> None:
    assert normalize_interaction(None) == {"enabled": False, "actions": []}
    assert normalize_interaction({})["enabled"] is False


def test_enabled_false_keeps_actions_but_blocks_execution() -> None:
    region = _region(
        enabled=False,
        actions=[{"type": "FILTER_PARAMETER", "targetRef": "设备选择"}],
    )
    assert interaction_enabled(region) is False
    with pytest_raises(InteractionError):
        execute_interaction(
            definition={},
            preview_payload=_preview(),
            region=region,
            action_type="FILTER_PARAMETER",
            object_id="dev-1",
            parameter_specs=_PARAM_SPECS,
        )


def test_enabled_false_leaves_no_actions_when_action_list_empty() -> None:
    region = _region(enabled=False, actions=[])
    assert interaction_enabled(region) is False


# --------------------------------------------------------------------------
# 校验
# --------------------------------------------------------------------------

def test_validate_rejects_unknown_action_type() -> None:
    issues = validate_interaction(
        _region(enabled=True, actions=[{"type": "TELEPORT", "targetRef": "x"}]),
        region_id="region_ranking",
    )
    assert any(item["code"] == "INTERACTION_ACTION_TYPE_UNSUPPORTED" for item in issues)


def test_validate_rejects_unregistered_target() -> None:
    issues = validate_interaction(
        _region(enabled=True, actions=[{"type": "REGISTERED_LINK", "targetRef": "https://example.com"}]),
        region_id="region_ranking",
    )
    assert any(item["code"] == "INTERACTION_TARGET_UNKNOWN" for item in issues)


def test_validate_rejects_missing_target_ref() -> None:
    issues = validate_interaction(
        _region(enabled=True, actions=[{"type": "DRILL_DOWN"}]),
        region_id="region_ranking",
    )
    assert any(item["code"] == "INTERACTION_TARGET_MISSING" for item in issues)


def test_validate_accepts_registered_target() -> None:
    issues = validate_interaction(
        _region(
            enabled=True,
            actions=[
                {
                    "type": "REGISTERED_LINK",
                    "targetRef": registered_target_refs()[0],
                }
            ],
        ),
        region_id="region_ranking",
    )
    assert issues == []


def test_registered_targets_are_readonly() -> None:
    for ref in registered_target_refs():
        target = registered_target(ref)
        assert target is not None
        assert target.get("readonly") is True


# --------------------------------------------------------------------------
# 对象解析
# --------------------------------------------------------------------------

def test_find_object_record_by_object_id() -> None:
    found = find_object_record(_preview(), "region_ranking", "dev-1")
    assert found is not None
    _payload, record = found
    assert record["deviceName"] == "空调1#"


def test_find_object_record_by_device_name() -> None:
    found = find_object_record(_preview(), "region_ranking", "空调2#")
    assert found is not None


def test_find_object_record_missing_returns_none() -> None:
    assert find_object_record(_preview(), "region_ranking", "dev-999") is None


def test_find_object_detail_prefers_richer_record() -> None:
    # 排除来源区域后 → 用明细表那份（字段更多）。
    detail = find_object_detail(
        _preview(), "空调1#", exclude_region_id="region_ranking"
    )
    assert detail is not None
    # 明细表里有「状态」，图表点里没有 —— 详情要用更完整的那份。
    assert detail.get("status") == "运行"


def test_find_object_detail_falls_back_to_source_record() -> None:
    # 找不到别的区域时 → 回来源区域那份（不能空）。
    detail = find_object_detail(
        _preview(), "空调2#", exclude_region_id="region_ranking"
    )
    assert detail is not None
    assert detail.get("deviceName") == "空调2#"


# --------------------------------------------------------------------------
# 三类动作
# --------------------------------------------------------------------------

def test_filter_parameter_returns_parameter_value() -> None:
    region = _region(
        enabled=True,
        actions=[{"type": "FILTER_PARAMETER", "targetRef": "设备选择"}],
    )
    result = execute_interaction(
        definition={},
        preview_payload=_preview(),
        region=region,
        action_type="FILTER_PARAMETER",
        object_id="dev-1",
        parameter_specs=_PARAM_SPECS,
    )
    assert result["kind"] == "FILTER_PARAMETER"
    assert result["parameter"] == "设备选择"
    # OBJECT_SET 参数 → 集合
    assert result["value"] == ["dev-1"]
    assert result["objectId"] == "dev-1"


def test_filter_parameter_unknown_parameter_is_rejected() -> None:
    region = _region(
        enabled=True,
        actions=[{"type": "FILTER_PARAMETER", "targetRef": "不存在的参数"}],
    )
    with pytest_raises(InteractionError):
        execute_interaction(
            definition={},
            preview_payload=_preview(),
            region=region,
            action_type="FILTER_PARAMETER",
            object_id="dev-1",
            parameter_specs=_PARAM_SPECS,
        )


def test_filter_parameter_unknown_object_is_rejected() -> None:
    region = _region(
        enabled=True,
        actions=[{"type": "FILTER_PARAMETER", "targetRef": "设备选择"}],
    )
    with pytest_raises(InteractionError):
        execute_interaction(
            definition={},
            preview_payload=_preview(),
            region=region,
            action_type="FILTER_PARAMETER",
            object_id="dev-999",
            parameter_specs=_PARAM_SPECS,
        )


def test_drill_down_returns_readonly_detail() -> None:
    region = _region(
        enabled=True,
        actions=[{"type": "DRILL_DOWN", "targetRef": "workbench.device_detail"}],
    )
    result = execute_interaction(
        definition={},
        preview_payload=_preview(),
        region=region,
        action_type="DRILL_DOWN",
        object_id="空调1#",
        parameter_specs=_PARAM_SPECS,
    )
    assert result["kind"] == "DRILL_DOWN"
    detail = result["detail"]
    assert detail["title"] == "空调1#"
    labels = {field["label"] for field in detail["fields"]}
    assert "耗电量" in labels
    assert "状态" in labels


def test_registered_link_returns_registered_target_and_params() -> None:
    region = _region(
        enabled=True,
        actions=[{"type": "REGISTERED_LINK", "targetRef": "workbench.device_detail"}],
    )
    result = execute_interaction(
        definition={},
        preview_payload=_preview(),
        region=region,
        action_type="REGISTERED_LINK",
        object_id="dev-1",
        parameter_specs=_PARAM_SPECS,
    )
    assert result["kind"] == "REGISTERED_LINK"
    assert result["target"]["targetRef"] == "workbench.device_detail"
    assert result["params"]["objectId"] == "dev-1"


def test_unregistered_route_is_rejected() -> None:
    region = _region(
        enabled=True,
        actions=[{"type": "REGISTERED_LINK", "targetRef": "javascript:alert(1)"}],
    )
    with pytest_raises(InteractionError):
        execute_interaction(
            definition={},
            preview_payload=_preview(),
            region=region,
            action_type="REGISTERED_LINK",
            object_id="dev-1",
            parameter_specs=_PARAM_SPECS,
        )


def test_action_not_configured_is_rejected() -> None:
    region = _region(
        enabled=True,
        actions=[{"type": "FILTER_PARAMETER", "targetRef": "设备选择"}],
    )
    with pytest_raises(InteractionError):
        execute_interaction(
            definition={},
            preview_payload=_preview(),
            region=region,
            action_type="DRILL_DOWN",
            object_id="dev-1",
            parameter_specs=_PARAM_SPECS,
        )


def test_resolve_action_picks_by_type() -> None:
    region = _region(
        enabled=True,
        actions=[{"type": "DRILL_DOWN", "targetRef": "workbench.device_detail"}],
    )
    action = resolve_action(region, "drill_down")
    assert action is not None
    assert action["targetRef"] == "workbench.device_detail"
    assert resolve_action(region, "REGISTERED_LINK") is None


# --------------------------------------------------------------------------
# 小工具（pytest.raises 的薄封装，避免额外 import）
# --------------------------------------------------------------------------

def pytest_raises(exc_type):
    import contextlib

    @contextlib.contextmanager
    def _cm():
        try:
            yield
        except exc_type:
            return
        raise AssertionError(f"期望抛出 {exc_type.__name__}，但没有抛。")

    return _cm()
