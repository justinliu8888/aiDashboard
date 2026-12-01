"""第五批：参数面板的定义区构造。

**为什么单独一个模块**：参数面板不是第四批那八类组件 —— 它消费的是
**参数**（用户可设置的口径），不是结构化结果里的字段。

**它定稿的东西**（协议 ``PARAMETER_PANEL`` 区域组件）：

* ``parameterRefs`` —— 面板上展示哪些参数；
* ``targetRegionIds`` —— 参数作用的目标区域（为空 = 整份报表）；
* ``applyMode`` —— ``ON_SUBMIT``（点「应用」才生效）/ ``ON_CHANGE``
  （变化后自动应用）。

**参数定义**（``ParameterSpec``）落在**定义级** ``parameters`` 里 ——
参数是**模板的一部分**，改它要走候选确认、走撤销；
「本次运行用哪个值」是**运行参数**，走面板的应用入口，不改这里。
"""
from __future__ import annotations

from typing import Any, Mapping

from app.services.parameter_service import (
    ParameterError,
    normalize_parameter_spec,
)

#: 方案侧的**小写**组件类型。
PARAMETER_PANEL_PLAN_TYPE = "parameter_panel"

#: 定义层的**大写**组件类型。
PARAMETER_PANEL_DEFINITION_TYPE = "PARAMETER_PANEL"

#: 合法的应用方式。
APPLY_MODES: tuple[str, ...] = ("ON_SUBMIT", "ON_CHANGE")


def is_parameter_panel_type(kind: Any) -> bool:
    """这个组件类型是不是参数面板。"""
    return str(kind or "").strip().lower() == PARAMETER_PANEL_PLAN_TYPE


def build_parameter_panel_region(
    *,
    title: str,
    region_id: str,
    bindings: Mapping[str, Any] | None = None,
    parameter_specs: list[Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
    """构造参数面板的定义区域。

    返回 ``(region, notes, parameters)``：

    * ``region`` —— ``component`` / ``context`` 形状的区域字典（**不含**
      ``id`` / ``name`` / ``layout`` / ``templateBinding``，那几样由转换层补）；
    * ``notes`` —— 定稿时用到的默认值说明；
    * ``parameters`` —— 这块面板登记的**参数定义**（落进定义级 ``parameters``）。

    参数定义不合法 → **抛** ``ParameterError``（转换层转成契约错误），
    不静默丢一个参数。
    """
    bindings = bindings if isinstance(bindings, Mapping) else {}
    notes: list[str] = []

    refs = [str(item).strip() for item in (bindings.get("parameterRefs") or []) if str(item).strip()]
    target_ids = [
        str(item).strip() for item in (bindings.get("targetRegionIds") or []) if str(item).strip()
    ]
    apply_mode = str(bindings.get("applyMode") or "ON_SUBMIT").strip().upper()
    if apply_mode not in APPLY_MODES:
        raise ParameterError(
            f"参数面板的应用方式 {apply_mode!r} 不支持；只能是 {' / '.join(APPLY_MODES)}。",
            reason="invalid_apply_mode",
            field_path="fieldBindings.applyMode",
            constraint="应用方式只能是 ON_SUBMIT 或 ON_CHANGE",
        )

    # 参数定义：优先取板块自己声明的 ``parameters``，否则取 fieldBindings 里的。
    raw_specs = parameter_specs if parameter_specs is not None else (bindings.get("parameters") or [])
    parameters: dict[str, Any] = {}
    for index, raw in enumerate(raw_specs or []):
        if not isinstance(raw, Mapping):
            raise ParameterError(
                f"参数定义第 {index + 1} 项不是对象。",
                reason="invalid_parameter",
                field_path=f"parameters[{index}]",
                constraint="参数定义必须包含类型与标签",
            )
        spec = normalize_parameter_spec(
            {
                "type": raw.get("type"),
                "label": raw.get("label") or raw.get("name"),
                "required": bool(raw.get("required")),
                "defaultValue": raw.get("defaultValue"),
                "constraints": raw.get("constraints") or {},
                "optionSourceRef": raw.get("optionSourceRef") or "",
                "editable": raw.get("editable", True),
            },
            field_path=f"parameters[{index}]",
        )
        name = str(raw.get("name") or "").strip()
        if not name:
            raise ParameterError(
                f"参数定义第 {index + 1} 项没有名字。",
                reason="missing_parameter_name",
                field_path=f"parameters[{index}].name",
                constraint="每个参数都要有名字",
            )
        spec["name"] = name
        parameters[name] = spec
        if name not in refs:
            refs.append(name)

    if not refs:
        notes.append("参数面板没有声明任何参数：面板会展示报表里已登记的全部参数。")
    if not target_ids:
        notes.append("参数面板没有声明目标区域：参数作用范围是整份报表。")

    component = {
        "type": PARAMETER_PANEL_DEFINITION_TYPE,
        "parameterRefs": refs,
        "targetRegionIds": target_ids,
        "applyMode": apply_mode,
    }
    region = {
        "role": "DESCRIPTION",
        "component": component,
        "data": {},
        "binding": {},
    }
    return region, notes, parameters


__all__ = [
    "APPLY_MODES",
    "PARAMETER_PANEL_DEFINITION_TYPE",
    "PARAMETER_PANEL_PLAN_TYPE",
    "build_parameter_panel_region",
    "is_parameter_panel_type",
]
