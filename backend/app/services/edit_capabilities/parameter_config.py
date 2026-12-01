"""第五批能力包：参数 / 范围 / 窗口 / 粒度 / 比较 / 过滤 / 已有计算能力。

**为什么有这一层**：第五批要做的事（参数面板、对象范围、统计窗口、
统计粒度、比较周期、三层过滤、已有计算能力配置）在协议里都落在
**区域上下文与数据规格**上（``context.*`` / ``data.*`` / ``binding.*`` /
``parameters``），原先**没有任何能力**能改它们 —— 模型与规则都落不到
定义上。

这里把**一项能力 = 一条记录**收在一起：参数说明、取值域、校验与执行实现
只写一次，模型工具与规则快路共用同一份。

**几条硬纪律**：

1. **先校验、后落笔**：任何一项不合法就**整体拒绝**，原定义一个字节都不改；
2. **不改数据**：这一层改的是**口径与绑定**；数值由执行层按新口径重算，
   不在这里造数；
3. **不发明字段**：范围、窗口、粒度、比较、过滤引用的字段与参数
   **必须已登记**；没登记就明确拒绝；
4. **收窄不能扩大**：区域范围只能是报表默认范围的**子集**（协议 §7.1）；
5. **默认与运行是两件事**：改参数**定义**走本能力；面板上**运行**的值走
   面板应用入口（``drafts/{id}/parameters/apply``），**不暗改模板默认值**。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.services.compute_config_service import (
    ComputeConfigError,
    normalize_computation_defaults,
    normalize_formula,
    normalize_quality_policy,
    normalize_unit_conversion,
)
from app.services.display_binding_service import (
    DisplayBindingError,
    validate_condition,
)
from app.services.edit_capabilities.base import (
    CapabilityError,
    CapabilityOutcome,
    EditCapability,
    FAMILY_STAT,
    OperationContext,
    business_facts,
    register,
)
from app.services.parameter_service import (
    ParameterError,
    definition_parameters,
    normalize_parameter_spec,
    parameter_references,
)
from app.services.report_context_service import (
    COMPARISON_KINDS,
    SCOPE_MODES,
    SUPPORTED_GRAINS,
    ReportContextError,
    narrow_scope,
    report_scope,
    resolve_window,
)


# --------------------------------------------------------------------------
# 通用工具
# --------------------------------------------------------------------------


def _as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


#: 结果过滤（``data.resultFilters``）按**输出**分键。同一个主输出在协议与
#: 历史草稿里有两种写法：``main`` 与 ``output:main``。
#:
#: 为什么要归一（实测缺陷，run9 第 13 步最后一条）：
#: 写入按模型回传的 ``outputRef`` 取键（那次是 ``output:main``），
#: 清除时模型没回传 ``outputRef`` → 按 ``main`` 取键 → 弹出的是另一个键，
#: 过滤一直没删掉，**候选卡却写「已清除」**（能力自称清过了，事实是
#: 没动过）。键一旦归一，写入与清除落在同一个键上，这类「静默没清掉」
#: 就不再发生；旧草稿里已经写下的别名键也能被清掉。
_OUTPUT_REF_ALIASES: dict[str, set[str]] = {
    "main": {"main", "output:main"},
}


def _canonical_output_ref(output_ref: Any) -> str:
    """输出键归一：``main`` / ``output:main`` / 空 → ``main``。

    与执行端 ``simulated_data_service._result_filters`` 的主键一致
    （它先读 ``main``，再回退到任意列表值）。
    """
    text = str(output_ref or "").strip()
    if not text:
        return "main"
    if text in _OUTPUT_REF_ALIASES.get("main", {"main"}):
        return "main"
    return text


def _output_ref_aliases(canonical: str) -> set[str]:
    """规范键对应的全部别名（含它自己）。"""
    if canonical == "main":
        return set(_OUTPUT_REF_ALIASES["main"])
    return {canonical}


def _definition_dict(ctx: OperationContext) -> dict[str, Any]:
    """当前定义（隔离副本）的字典视图。"""
    definition = ctx.definition
    if isinstance(definition, dict):
        return definition
    dump = getattr(definition, "model_dump", None)
    if callable(dump):
        return dump(mode="python")
    return {}


def _write_parameters(ctx: OperationContext, parameters: dict[str, Any]) -> None:
    """把参数表写回定义（pydantic 模型与字典两种形态都支持）。"""
    definition = ctx.definition
    if isinstance(definition, dict):
        definition["parameters"] = parameters
        return
    try:
        definition.parameters = parameters  # type: ignore[attr-defined]
    except (AttributeError, ValueError) as exc:  # pragma: no cover - 防御
        raise CapabilityError(
            "写回参数定义失败：当前定义不接受 parameters 字段。",
            op=ctx.op,
            reason="definition_write_failed",
            constraint="定义必须接受 parameters",
        ) from exc


def _write_defaults(ctx: OperationContext, defaults: dict[str, Any]) -> None:
    definition = ctx.definition
    if isinstance(definition, dict):
        definition["defaults"] = defaults
        return
    try:
        definition.defaults = defaults  # type: ignore[attr-defined]
    except (AttributeError, ValueError) as exc:  # pragma: no cover - 防御
        raise CapabilityError(
            "写回报表默认口径失败。",
            op=ctx.op,
            reason="definition_write_failed",
            constraint="定义必须接受 defaults",
        ) from exc


def _defaults_of(ctx: OperationContext) -> dict[str, Any]:
    definition = ctx.definition
    if isinstance(definition, dict):
        return dict(definition.get("defaults") or {})
    return dict(getattr(definition, "defaults", None) or {})


def _region_context(region: dict[str, Any]) -> dict[str, Any]:
    context = region.get("context")
    return dict(context) if isinstance(context, dict) else {}


def _write_region_context(region: dict[str, Any], context: dict[str, Any]) -> None:
    region["context"] = context


def _region_data(region: dict[str, Any]) -> dict[str, Any]:
    data = region.get("data")
    return dict(data) if isinstance(data, dict) else {}


def _write_region_data(region: dict[str, Any], data: dict[str, Any]) -> None:
    region["data"] = data


def _region_binding(region: dict[str, Any]) -> dict[str, Any]:
    binding = region.get("binding")
    return dict(binding) if isinstance(binding, dict) else {}


def _write_region_binding(region: dict[str, Any], binding: dict[str, Any]) -> None:
    region["binding"] = binding


def _require_region(ctx: OperationContext, op: str) -> tuple[str, dict[str, Any]]:
    region_id = ctx.resolve_target(ctx.current_target)
    region = ctx.find_region(region_id)
    if region is None:
        raise CapabilityError(
            f"目标区块 {region_id!r} 不存在。",
            op=op,
            target=region_id,
            constraint="目标必须存在",
            reason="unknown_region",
        )
    return region_id, region


def _scope_target(ctx: OperationContext, op: str, scope: str) -> tuple[str, dict[str, Any] | None]:
    """按 ``scope`` 决定作用对象：报表默认（REPORT）还是某个区域（REGION）。"""
    text = str(scope or "REPORT").strip().upper()
    if text == "REPORT":
        return "", None
    if text != "REGION":
        raise CapabilityError(
            f"作用范围 {text!r} 不认识；只能是 REPORT（报表默认）或 REGION（某个区域）。",
            op=op,
            constraint="作用范围只能是 REPORT 或 REGION",
            reason="invalid_scope_target",
        )
    return _require_region(ctx, op)


def _fail(message: str, *, reason: str, constraint: str, region_id: str = "", op: str = ""):
    return CapabilityError(
        message,
        op=op,
        target=region_id,
        constraint=constraint,
        reason=reason,
    )


# --------------------------------------------------------------------------
# P01：参数
# --------------------------------------------------------------------------


class SetParameterParams(BaseModel):
    """登记或修改**一个参数定义**。"""

    name: str = Field(description="参数名（报表内唯一引用它的键）")
    type: str = Field(
        default="NUMBER",
        description=(
            "参数类型：STRING / INTEGER / NUMBER / BOOLEAN / DATE / DATETIME / "
            "ENUM / MULTI_ENUM / OBJECT_SET"
        ),
    )
    label: str = Field(default="", description="参数标签（给人看的名字）")
    required: bool = Field(default=False, description="是否必填")
    #: 模板默认值 —— **按字符串写**，由服务端按上面的 ``type`` 解析成
    #: 真正��类型（数字写 ``"3000"``、布尔写 ``"true"``、多选写 ``"A,B"``）。
    #:
    #: 为什么走字符串：一份参数定义的默认值类型**取决于这个参数自己的
    #: 类型**，所以它在能力接口上只能是「文本 + 类型」这一对；直接收
    #: 一个任意 JSON 值的话，能力目录（给模型看的契约）就没法说清它的
    #: 取值域 —— 同一件事只能有一处定义。
    defaultValue: str | None = Field(
        default=None,
        description=(
            "模板默认值（字符串形式，服务端按 type 解析：数字写 '3000'、"
            "布尔写 'true'、多选写 'A,B'）"
        ),
    )
    constraints: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "参数约束：minimum / maximum / allowedValues / pattern / maxItems"
        ),
    )
    optionSourceRef: str = Field(
        default="", description="动态选项来源（必须是已登记的选项能力）"
    )
    editable: bool = Field(default=True, description="是否允许在面板上改值（只读就不给改）")

    @field_validator("defaultValue", mode="before")
    @classmethod
    def _default_to_text(cls, value: Any) -> Any:
        """模型把默认值写成数字 / 布尔 / 数组时，**不拒绝** —— 转成文本。

        拒绝会逼模型重试一轮，而这里转一下就能得到同样的结果：
        真正��类型由服务端按 ``type`` 解析，语义不变。
        """
        if value is None or isinstance(value, str):
            return value
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, (list, tuple)):
            return ", ".join(str(item) for item in value)
        return value


class DeleteParameterParams(BaseModel):
    """删除一个参数定义。"""

    name: str = Field(description="要删除的参数名")


class SetParameterPanelParams(BaseModel):
    """配置**参数面板**区域。"""

    parameterRefs: list[str] = Field(
        default_factory=list, description="面板上展示哪些参数（为空表示全部已登记参数）"
    )
    targetRegionIds: list[str] = Field(
        default_factory=list, description="参数作用的目标区域（为空表示整份报表）"
    )
    applyMode: str = Field(
        default="ON_SUBMIT",
        description="应用方式：ON_SUBMIT（点应用才生效）/ ON_CHANGE（变化后自动应用）",
    )


def _parse_default_for_type(text: str | None, param_type: str) -> Any:
    """把能力接口上的**字符串默认值**解析成参数真正要的类型。

    解析不出来就**抛 ParameterError**（整次拒绝，原定义一个字节不改）——
    不塞一个类型不对的值进去（那会让面板上显示一个错的默认值）。
    """
    if text is None:
        return None
    kind = str(param_type or "").strip().upper()
    raw = text.strip()
    if kind in ("INTEGER", "NUMBER"):
        try:
            number = float(raw)
        except (TypeError, ValueError) as exc:
            raise ParameterError(
                f"参数类型是 {kind}，默认值要写成数字（现在写的是 {text!r}）。",
                reason="invalid_default_value",
                field_path="parameter.defaultValue",
                constraint="数值型参数的默认值要写成数字",
            ) from exc
        return int(number) if kind == "INTEGER" else number
    if kind == "BOOLEAN":
        lowered = raw.lower()
        if lowered in ("true", "是", "1"):
            return True
        if lowered in ("false", "否", "0"):
            return False
        raise ParameterError(
            f"参数类型是 BOOLEAN，默认值要写成 true 或 false（现在写的是 {text!r}）。",
            reason="invalid_default_value",
            field_path="parameter.defaultValue",
            constraint="布尔型参数的默认值要写成 true 或 false",
        )
    if kind == "MULTI_ENUM":
        return [item.strip() for item in raw.split(",") if item.strip()]
    if kind == "OBJECT_SET":
        import json

        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise ParameterError(
                f"参数类型是 OBJECT_SET，默认值要写成 JSON 对象（现在写的是 {text!r}）。",
                reason="invalid_default_value",
                field_path="parameter.defaultValue",
                constraint="对象型参数的默认值要写成 JSON",
            ) from exc
        if not isinstance(parsed, dict):
            raise ParameterError(
                f"参数类型是 OBJECT_SET，默认值要写成 JSON **对象**（现在写的是 {text!r}）。",
                reason="invalid_default_value",
                field_path="parameter.defaultValue",
                constraint="对象型参数的默认值要写成 JSON 对象",
            )
        return parsed
    # STRING / DATE / DATETIME / ENUM：文本本身就是值。
    return raw


def _set_parameter(ctx: OperationContext, params: SetParameterParams) -> CapabilityOutcome:
    op = "SET_PARAMETER"
    name = str(params.name or "").strip()
    if not name:
        raise _fail(
            "参数名不能为空。",
            reason="missing_parameter_name",
            constraint="每个参数都要有名字",
            op=op,
        )
    # **只改用户真的说了的字段**。
    #
    # 实测（第五批主链第 6 步，run5）：「把「耗电提醒阈值」的模板默认值改为
    # 550，标签改为「高耗电提醒阈值」，保留原参数引用、范围和必填约束」
    # —— 模型没重复写必填与范围，执行器就把它们按**能力参数的默认值**
    # （required=False、constraints={}）覆盖掉了：约束没了、必填没了，
    # 参数面板的最小值 / 最大值随之变空。
    #
    # 口径：**没点名就是不改**。已存在的参数以原定义打底，
    # 只有这次真的给出的字段才覆盖。
    provided = set(getattr(params, "model_fields_set", set()) or set())
    parameters = definition_parameters(_definition_dict(ctx))
    existing = parameters.get(name)
    base: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}

    raw: dict[str, Any] = {
        "type": (
            params.type
            if "type" in provided
            else str(base.get("type") or params.type)
        ),
        "label": (
            params.label
            if params.label
            else str(base.get("label") or name)
        ),
        "required": (
            params.required
            if "required" in provided
            else bool(base.get("required", False))
        ),
        "editable": (
            params.editable
            if "editable" in provided
            else bool(base.get("editable", True))
        ),
    }
    if "defaultValue" in base and "defaultValue" not in provided:
        raw["defaultValue"] = base.get("defaultValue")
    if params.defaultValue is not None:
        try:
            raw["defaultValue"] = _parse_default_for_type(
                params.defaultValue, params.type
            )
        except ParameterError as exc:
            raise _fail(
                exc.message,
                reason=exc.reason,
                constraint=exc.constraint,
                op=op,
            ) from exc
    # 约束：**合并**而不是替换 —— 只说了一个方向就只改那一个方向。
    merged_constraints = dict(base.get("constraints") or {})
    if params.constraints:
        merged_constraints.update(params.constraints)
    if merged_constraints:
        raw["constraints"] = merged_constraints
    if base.get("optionSourceRef") and "optionSourceRef" not in provided:
        raw["optionSourceRef"] = base.get("optionSourceRef")
    if params.optionSourceRef:
        raw["optionSourceRef"] = params.optionSourceRef
    try:
        spec = normalize_parameter_spec(raw, field_path="parameter")
    except ParameterError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint=exc.constraint,
            op=op,
        ) from exc

    existing = parameters.get(name)
    if isinstance(existing, dict) and existing.get("type") != spec["type"]:
        # 改型：先核对引用。引用还在用旧类型的参数 → 明确拒绝，不留半份定义。
        references = parameter_references(_definition_dict(ctx)).get(name) or []
        if references:
            raise _fail(
                f"参数「{name}」正被 {len(references)} 处引用"
                f"（{'、'.join(references)}），改类型会让这些引用失效；"
                "请先解除引用再改型。",
                reason="parameter_type_change_conflict",
                constraint="被引用的参数不能直接改型",
                op=op,
            )
    parameters[name] = spec
    _write_parameters(ctx, parameters)
    label = str(spec.get("label") or name)
    return CapabilityOutcome(
        ok=True,
        message=(
            f"参数「{label}」已登记"
            f"（类型 {spec['type']}，"
            f"默认值 {spec.get('defaultValue', '（无）')}"
            f"{'，必填' if spec.get('required') else ''}）。"
        ),
        detail={
            "parameterName": name,
            "label": label,
            "spec": spec,
            "changed": [{"field": f"parameters.{name}", "before": existing, "after": spec}],
            **business_facts(
                message=f"参数「{label}」已登记。",
                detail={"parameterName": name, "type": spec["type"]},
            ),
        },
    )


def _delete_parameter(ctx: OperationContext, params: DeleteParameterParams) -> CapabilityOutcome:
    op = "DELETE_PARAMETER"
    name = str(params.name or "").strip()
    parameters = definition_parameters(_definition_dict(ctx))
    if name not in parameters:
        raise _fail(
            f"参数「{name}」没有在报表里登记。",
            reason="unknown_parameter",
            constraint="只能删除已登记的参数",
            op=op,
        )
    references = parameter_references(_definition_dict(ctx)).get(name) or []
    if references:
        raise _fail(
            f"参数「{name}」正被 {len(references)} 处引用"
            f"（{'、'.join(references)}），不能删除；"
            "请先解除这些引用。",
            reason="parameter_in_use",
            constraint="被引用的参数不能删除",
            op=op,
        )
    parameters.pop(name, None)
    _write_parameters(ctx, parameters)
    return CapabilityOutcome(
        ok=True,
        message=f"参数「{name}」已删除。",
        detail={
            "parameterName": name,
            "changed": [{"field": f"parameters.{name}", "before": parameters.get(name), "after": None}],
            **business_facts(message=f"参数「{name}」已删除。", detail={"parameterName": name}),
        },
    )


def _set_parameter_panel(
    ctx: OperationContext, params: SetParameterPanelParams
) -> CapabilityOutcome:
    op = "SET_PARAMETER_PANEL"
    region_id, region = _require_region(ctx, op)
    component = _as_mapping(region.get("component"))
    if str(component.get("type") or "").upper() != "PARAMETER_PANEL":
        raise _fail(
            f"区块「{region_id}」不是参数面板（组件类型 "
            f"{component.get('type') or '（缺失）'!r}），不能配置参数面板。",
            reason="not_parameter_panel",
            constraint="只能配置 PARAMETER_PANEL 类型的区块",
            region_id=region_id,
            op=op,
        )
    apply_mode = str(params.applyMode or "ON_SUBMIT").strip().upper()
    if apply_mode not in ("ON_SUBMIT", "ON_CHANGE"):
        raise _fail(
            f"参数面板的应用方式 {apply_mode!r} 不支持；只能是 ON_SUBMIT 或 ON_CHANGE。",
            reason="invalid_apply_mode",
            constraint="应用方式只能是 ON_SUBMIT 或 ON_CHANGE",
            region_id=region_id,
            op=op,
        )
    parameters = definition_parameters(_definition_dict(ctx))
    refs = [str(item) for item in (params.parameterRefs or []) if str(item).strip()]
    unknown = [item for item in refs if item not in parameters]
    if unknown:
        raise _fail(
            f"参数面板引用了没有登记的参数：{'、'.join(unknown)}；"
            f"已登记的参数：{'、'.join(sorted(parameters)) or '（一个都没有）'}。",
            reason="unknown_parameter",
            constraint="面板只能引用已登记的参数",
            region_id=region_id,
            op=op,
        )
    target_ids = [str(item) for item in (params.targetRegionIds or []) if str(item).strip()]
    for target in target_ids:
        if ctx.find_region(target) is None:
            raise _fail(
                f"参数面板的目标区域 {target!r} 在当前草稿里不存在。",
                reason="unknown_region",
                constraint="目标区域必须真实存在",
                region_id=region_id,
                op=op,
            )
    new_component = dict(component)
    new_component["parameterRefs"] = refs
    new_component["targetRegionIds"] = target_ids
    new_component["applyMode"] = apply_mode
    before = {
        "parameterRefs": list(component.get("parameterRefs") or []),
        "targetRegionIds": list(component.get("targetRegionIds") or []),
        "applyMode": str(component.get("applyMode") or "ON_SUBMIT"),
    }
    region["component"] = new_component
    return CapabilityOutcome(
        ok=True,
        message=(
            f"参数面板已更新：展示 {len(refs) or len(parameters)} 个参数，"
            f"目标区域 {len(target_ids)} 个，应用方式 {apply_mode}。"
        ),
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "before": before,
            "after": {
                "parameterRefs": refs,
                "targetRegionIds": target_ids,
                "applyMode": apply_mode,
            },
            **business_facts(
                message="参数面板已更新。",
                detail={"regionId": region_id, "applyMode": apply_mode},
            ),
        },
    )


# --------------------------------------------------------------------------
# P02：对象范围
# --------------------------------------------------------------------------


class SetScopeParams(BaseModel):
    """设置**对象范围**（报表默认或某个区域）。"""

    scope: str = Field(
        default="REPORT",
        description="作用对象：REPORT（报表默认）/ REGION（某个区域）",
    )
    mode: str = Field(
        default="NARROW",
        description="范围覆盖方式：INHERIT（继承报表默认）/ NARROW（收窄）",
    )
    subjectRef: str = Field(default="", description="业务对象类型（收窄时通常沿用默认）")
    selectors: dict[str, list[Any]] = Field(
        default_factory=dict, description="对象属性选择集（不同字段 AND，同字段内 OR）"
    )
    includeDescendants: bool = Field(
        default=False, description="是否包含层级子对象"
    )


def _set_scope(ctx: OperationContext, params: SetScopeParams) -> CapabilityOutcome:
    op = "SET_SCOPE"
    region_id, region = _scope_target(ctx, op, params.scope)
    mode = str(params.mode or "NARROW").strip().upper()
    if mode not in SCOPE_MODES:
        raise _fail(
            f"范围覆盖方式 {mode!r} 不支持；只能是 INHERIT 或 NARROW。",
            reason="invalid_scope_mode",
            constraint="范围覆盖只能是 INHERIT 或 NARROW",
            region_id=region_id,
            op=op,
        )
    if region is None:
        defaults = _defaults_of(ctx)
        if mode == "INHERIT":
            defaults.pop("scope", None)
        else:
            value: dict[str, Any] = {}
            if params.subjectRef:
                value["subjectRef"] = params.subjectRef
            if params.selectors:
                value["selectors"] = {k: list(v) for k, v in params.selectors.items()}
            if params.includeDescendants:
                value["includeDescendants"] = True
            defaults["scope"] = value
        _write_defaults(ctx, defaults)
        return CapabilityOutcome(
            ok=True,
            message="报表默认对象范围已更新。",
            detail={
                "scope": "REPORT",
                "mode": mode,
                "value": defaults.get("scope"),
                **business_facts(message="报表默认对象范围已更新。"),
            },
        )
    context = _region_context(region)
    if mode == "INHERIT":
        context["scope"] = {"mode": "INHERIT"}
    else:
        value = {}
        if params.subjectRef:
            value["subjectRef"] = params.subjectRef
        if params.selectors:
            value["selectors"] = {k: list(v) for k, v in params.selectors.items()}
        if params.includeDescendants:
            value["includeDescendants"] = True
        # 收窄必须落在默认范围之内 —— 扩大直接拒绝。
        base = report_scope(_definition_dict(ctx))
        try:
            narrow_scope(base, value)
        except ReportContextError as exc:
            raise _fail(
                exc.message,
                reason=exc.reason,
                constraint=exc.constraint,
                region_id=region_id,
                op=op,
            ) from exc
        context["scope"] = {"mode": "NARROW", "value": value}
    _write_region_context(region, context)
    return CapabilityOutcome(
        ok=True,
        message=(
            f"区块「{region.get('name') or region_id}」的对象范围已收窄。"
            if mode == "NARROW"
            else f"区块「{region.get('name') or region_id}」的对象范围已恢复继承报表默认。"
        ),
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "mode": mode,
            "value": context.get("scope"),
            **business_facts(message="区域对象范围已更新。", detail={"regionId": region_id}),
        },
    )


# --------------------------------------------------------------------------
# P03：统计窗口
# --------------------------------------------------------------------------


class SetTimeWindowParams(BaseModel):
    """设置**统计窗口**（报表默认或某个区域）。"""

    scope: str = Field(
        default="REPORT", description="作用对象：REPORT（报表默认）/ REGION（某个区域）"
    )
    mode: str = Field(
        default="REPLACE", description="窗口覆盖方式：INHERIT（继承）/ REPLACE（替换）"
    )
    type: str = Field(
        default="CALENDAR",
        description="窗口类型：CALENDAR（自然周期）/ ROLLING（滚动）/ ABSOLUTE 或 FIXED_INTERVAL（绝对时间段，起止 ISO 时间）",
    )
    timezone: str = Field(default="", description="业务时区（IANA 名，如 Asia/Shanghai）")
    unit: str = Field(default="DAY", description="自然周期单位：DAY / WEEK / MONTH")
    offset: int = Field(default=-1, description="自然周期偏移（-1 = 昨天）")
    count: int = Field(default=1, description="连续自然周期数量")
    amount: int = Field(default=1, description="滚动窗口的时长数量")
    rollingUnit: str = Field(default="DAY", description="滚动窗口单位：SECOND / MINUTE / HOUR / DAY")
    start: str = Field(default="", description="绝对窗口起点（ISO 时间）")
    end: str = Field(default="", description="绝对窗口终点（ISO 时间，左闭右开）")
    # ---- 事件相对窗口（EVENT_RELATIVE，第七批 G07）----
    anchorType: str = Field(
        default="",
        description=(
            "事件锚点表达式类型：LITERAL / CONTEXT / PARAMETER / FIELD"
            "（EVENT_RELATIVE 时必填）"
        ),
    )
    anchorValue: str = Field(
        default="",
        description="事件锚点取值（LITERAL 是 ISO 时间；PARAMETER/FIELD 是键名）",
    )
    beforeSeconds: int = Field(
        default=0, ge=0, description="事件相对窗口：锚点之前多少秒"
    )
    afterSeconds: int = Field(
        default=0, ge=0, description="事件相对窗口：锚点之后多少秒"
    )


def _window_spec_from_params(params: SetTimeWindowParams) -> dict[str, Any]:
    window_type = str(params.type or "CALENDAR").strip().upper()
    spec: dict[str, Any] = {"type": window_type}
    if params.timezone:
        spec["timezone"] = params.timezone
    if window_type == "CALENDAR":
        spec["unit"] = str(params.unit or "DAY").strip().upper()
        spec["offset"] = int(params.offset)
        spec["count"] = int(params.count)
    elif window_type in ("ABSOLUTE", "FIXED_INTERVAL"):
        # FIXED_INTERVAL 与 ABSOLUTE 同义（旧协议的时间段类型，
        # 时间解析器输出用它）：起止写进 spec，类型名保持原样 ——
        # 校验层与渲染层按两种名字都能识别绝对窗口。
        spec["start"] = params.start
        spec["end"] = params.end
    elif window_type == "ROLLING":
        spec["unit"] = str(params.rollingUnit or "DAY").strip().upper()
        spec["amount"] = int(params.amount)
    elif window_type == "EVENT_RELATIVE":
        # 锚点表达式（受控四种），缺失要明确失败 —— 不能退回「现在」。
        anchor_type = str(params.anchorType or "").strip().upper()
        if anchor_type not in ("LITERAL", "CONTEXT", "PARAMETER", "FIELD"):
            return {"type": window_type, "_error": "missing_event_anchor"}
        anchor: dict[str, Any] = {"type": anchor_type}
        if anchor_type in ("LITERAL", "PARAMETER", "FIELD"):
            anchor["value"] = params.anchorValue
            anchor["key"] = params.anchorValue
        spec["anchor"] = anchor
        spec["beforeSeconds"] = int(params.beforeSeconds)
        spec["afterSeconds"] = int(params.afterSeconds)
    return spec


def _set_time_window(ctx: OperationContext, params: SetTimeWindowParams) -> CapabilityOutcome:
    op = "SET_TIME_WINDOW"
    region_id, region = _scope_target(ctx, op, params.scope)
    mode = str(params.mode or "REPLACE").strip().upper()
    if mode not in ("INHERIT", "REPLACE"):
        raise _fail(
            f"窗口覆盖方式 {mode!r} 不支持；只能是 INHERIT 或 REPLACE。",
            reason="invalid_window_mode",
            constraint="窗口覆盖只能是 INHERIT 或 REPLACE",
            region_id=region_id,
            op=op,
        )
    if region is None:
        defaults = _defaults_of(ctx)
        previous = defaults.get("timeWindow")
        if mode == "INHERIT":
            defaults.pop("timeWindow", None)
        else:
            spec = _window_spec_from_params(params)
            if spec.get("_error") == "missing_event_anchor":
                raise _fail(
                    "事件相对窗口需要明确的事件锚点（anchorType = "
                    "LITERAL / CONTEXT / PARAMETER / FIELD 之一），"
                    "不能退回「现在」。",
                    reason="missing_event_anchor",
                    constraint="EVENT_RELATIVE 必须给受控锚点表达式",
                    op=op,
                )
            # 解析一次：不合法当场拒绝，不落半份窗口。
            from datetime import datetime

            from app.services.report_context_service import DEFAULT_TIMEZONE

            try:
                resolve_window(
                    spec,
                    anchor=datetime.now(),
                    timezone=str(spec.get("timezone") or DEFAULT_TIMEZONE),
                    field_path="defaults.timeWindow",
                )
            except ReportContextError as exc:
                raise _fail(
                    exc.message,
                    reason=exc.reason,
                    constraint=exc.constraint,
                    op=op,
                ) from exc
            defaults["timeWindow"] = spec
            _inherit_regions_matching(ctx, previous, "timeWindow")
        _write_defaults(ctx, defaults)
        return CapabilityOutcome(
            ok=True,
            message="报表默认统计窗口已更新。",
            detail={
                "scope": "REPORT",
                "mode": mode,
                "before": previous,
                "after": defaults.get("timeWindow"),
                **business_facts(message="报表默认统计窗口已更新。"),
            },
        )
    context = _region_context(region)
    previous = context.get("timeWindow")
    if mode == "INHERIT":
        context["timeWindow"] = {"mode": "INHERIT"}
    else:
        spec = _window_spec_from_params(params)
        if spec.get("_error") == "missing_event_anchor":
            raise _fail(
                "事件相对窗口需要明确的事件锚点（anchorType = "
                "LITERAL / CONTEXT / PARAMETER / FIELD 之一），"
                "不能退回「现在」。",
                reason="missing_event_anchor",
                constraint="EVENT_RELATIVE 必须给受控锚点表达式",
                region_id=region_id,
                op=op,
            )
        from datetime import datetime

        from app.services.report_context_service import DEFAULT_TIMEZONE

        try:
            resolve_window(
                spec,
                anchor=datetime.now(),
                timezone=str(spec.get("timezone") or DEFAULT_TIMEZONE),
                field_path="context.timeWindow.value",
            )
        except ReportContextError as exc:
            raise _fail(
                exc.message,
                reason=exc.reason,
                constraint=exc.constraint,
                region_id=region_id,
                op=op,
            ) from exc
        context["timeWindow"] = {"mode": "REPLACE", "value": spec}
    _write_region_context(region, context)
    return CapabilityOutcome(
        ok=True,
        message=(
            f"区块「{region.get('name') or region_id}」的统计窗口已更新。"
            if mode == "REPLACE"
            else f"区块「{region.get('name') or region_id}」的统计窗口已恢复继承报表默认。"
        ),
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "mode": mode,
            "before": previous,
            "after": context.get("timeWindow"),
            **business_facts(message="区域统计窗口已更新。", detail={"regionId": region_id}),
        },
    )


def _inherit_regions_matching(
    ctx: OperationContext, previous: Any, key: str
) -> None:
    """报表默认口径变了 → **跟着默认值走的区域**改成继承。

    判定：区域当前的覆盖值与**旧默认值**一致 → 它本来就是在跟着默认值走，
    默认值改了它就该跟着改。**区域自己另设的覆盖不动**（区域覆盖不被
    默认修改覆盖）。
    """
    if not isinstance(previous, dict):
        return
    for region in _all_regions(ctx):
        context = _region_context(region)
        override = context.get(key)
        if not isinstance(override, dict):
            continue
        value = override.get("value")
        if not isinstance(value, dict):
            continue
        if str(override.get("mode") or "").upper() != "REPLACE":
            continue
        if _window_spec_equal(value, previous):
            context[key] = {"mode": "INHERIT"}
            _write_region_context(region, context)


def _window_spec_equal(left: Any, right: Any) -> bool:
    """两份窗口规格是否等价（只比影响解析的键）。"""
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    keys = ("type", "unit", "offset", "count", "amount", "timezone", "start", "end")
    for key in keys:
        if key not in left and key not in right:
            continue
        if str(left.get(key) or "") != str(right.get(key) or ""):
            return False
    return True


def _all_regions(ctx: OperationContext) -> list[dict[str, Any]]:
    """定义里的**全部区域**（含组内子区域）。"""
    regions: list[dict[str, Any]] = []

    def walk(items: Any) -> None:
        for region in items or []:
            if not isinstance(region, dict):
                continue
            regions.append(region)
            walk(region.get("children"))

    definition = ctx.definition
    if isinstance(definition, dict):
        walk(definition.get("regions"))
    else:
        walk(getattr(definition, "regions", None))
    return regions


# --------------------------------------------------------------------------
# P04：统计粒度
# --------------------------------------------------------------------------


class SetGrainParams(BaseModel):
    """设置**统计粒度**（报表默认或某个区域）。"""

    scope: str = Field(
        default="REPORT", description="作用对象：REPORT（报表默认）/ REGION（某个区域）"
    )
    mode: str = Field(
        default="REPLACE", description="粒度覆盖方式：INHERIT（继承）/ REPLACE（替换）"
    )
    unit: str = Field(
        default="DAY",
        description=(
            "统计粒度：RAW / SECOND / MINUTE / HOUR / DAY / WEEK / MONTH / "
            "QUARTER / YEAR（九种已接通的粒度）"
        ),
    )
    step: int | None = Field(
        default=None,
        ge=1,
        description=(
            "粒度步长（>=1）：例如 MINUTE + step=15 = 按 15 分钟一桶。"
            "不填表示步长 1。"
        ),
    )
    alignment: str | None = Field(
        default=None,
        description=(
            "桶对齐方式：CALENDAR（历法边界）/ WINDOW_START（从窗口起点"
            "对齐）。不填保持现有对齐（缺省 CALENDAR）。"
        ),
    )


def _set_grain(ctx: OperationContext, params: SetGrainParams) -> CapabilityOutcome:
    op = "SET_GRAIN"
    region_id, region = _scope_target(ctx, op, params.scope)
    mode = str(params.mode or "REPLACE").strip().upper()
    if mode not in ("INHERIT", "REPLACE"):
        raise _fail(
            f"粒度覆盖方式 {mode!r} 不支持；只能是 INHERIT 或 REPLACE。",
            reason="invalid_grain_mode",
            constraint="粒度覆盖只能是 INHERIT 或 REPLACE",
            region_id=region_id,
            op=op,
        )
    unit = str(params.unit or "DAY").strip().upper()
    if mode == "REPLACE" and unit not in SUPPORTED_GRAINS:
        raise _fail(
            f"统计粒度 {unit or '（缺失）'!r} 不支持；"
            f"已接通的粒度是 {' / '.join(SUPPORTED_GRAINS)}。",
            reason="unsupported_grain",
            constraint="粒度必须是已接通的粒度",
            region_id=region_id,
            op=op,
        )
    if region is None:
        defaults = _defaults_of(ctx)
        previous = defaults.get("grain")
        if mode == "INHERIT":
            defaults.pop("grain", None)
        else:
            entry = {"unit": unit}
            if params.step is not None:
                entry["step"] = int(params.step)
            if params.alignment:
                entry["alignment"] = str(params.alignment).strip().upper()
            defaults["grain"] = entry
            _inherit_regions_matching(ctx, previous, "grain")
        _write_defaults(ctx, defaults)
        return CapabilityOutcome(
            ok=True,
            message="报表默认统计粒度已更新。",
            detail={
                "scope": "REPORT",
                "mode": mode,
                "before": previous,
                "after": defaults.get("grain"),
                **business_facts(message="报表默认统计粒度已更新。"),
            },
        )
    context = _region_context(region)
    previous = context.get("grain")
    if mode == "INHERIT":
        context["grain"] = {"mode": "INHERIT"}
    else:
        value = {"unit": unit}
        if params.step is not None:
            value["step"] = int(params.step)
        if params.alignment:
            value["alignment"] = str(params.alignment).strip().upper()
        context["grain"] = {"mode": "REPLACE", "value": value}
    _write_region_context(region, context)
    # 趋势卡标题跟随粒度（旧实现 _apply_change_grain 的既有行为，
    # 20261123 迁移保持一致）：卡片名是这一族标准名（如「小时趋势」）时，
    # 改成新粒度的标准名（如「日趋势」）。名字不是标准名就不动。
    title_change: tuple[str, str] | None = None
    try:
        from app.services.template_edit_engine import TREND_GRAIN_TITLES

        old_unit = ""
        if isinstance(previous, dict):
            old_value = previous.get("value")
            old_value = old_value if isinstance(old_value, dict) else previous
            old_unit = str(old_value.get("unit") or "").strip().upper()
        before_label = str(region.get("name") or "")
        new_title = TREND_GRAIN_TITLES.get(unit)
        if (
            new_title
            and old_unit in TREND_GRAIN_TITLES
            and before_label == TREND_GRAIN_TITLES.get(old_unit)
            and new_title != before_label
        ):
            region["name"] = new_title
            component = region.get("component")
            if isinstance(component, dict) and component.get("title") == before_label:
                component["title"] = new_title
            title_change = (before_label, new_title)
    except Exception:  # noqa: BLE001 — 标题跟随尽力而为，不影响粒度本身
        title_change = None
    message = (
        f"区块「{region.get('name') or region_id}」的统计粒度已改为 {unit}"
        + (f"（步长 {params.step}" if params.step is not None else "")
        + (f"、对齐 {params.alignment.upper()}" if params.alignment else "")
        + ("）。" if params.step is not None or params.alignment else "。")
        if mode == "REPLACE"
        else f"区块「{region.get('name') or region_id}」的统计粒度已恢复继承报表默认。"
    )
    if title_change:
        message += f"趋势标题：{title_change[0]} → {title_change[1]}。"
    detail = {
        "regionId": region_id,
        "mode": mode,
        "before": previous,
        "after": context.get("grain"),
        **business_facts(message="区域统计粒度已更新。", detail={"regionId": region_id}),
    }
    if title_change:
        detail["titleChange"] = {"before": title_change[0], "after": title_change[1]}
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail=detail,
    )


# --------------------------------------------------------------------------
# P05：比较周期
# --------------------------------------------------------------------------


class SetComparisonParams(BaseModel):
    """设置区域的**比较周期**。"""

    id: str = Field(default="", description="比较窗口标识（同一区域内唯一）")
    kind: str = Field(
        default="PREVIOUS_WINDOW",
        description=(
            "比较方式：PREVIOUS_CALENDAR_PERIOD（前一自然周期）/ "
            "PREVIOUS_WINDOW（前一个等长窗口）/ SAME_PERIOD_LAST_YEAR（去年同期）/ "
            "CUSTOM（自定义）"
        ),
    )
    unit: str = Field(default="DAY", description="自然周期比较单位：DAY / WEEK / MONTH")
    offset: int = Field(default=-1, description="相对当前窗口起点的周期偏移")
    alignment: str = Field(
        default="CALENDAR_BOUNDARY",
        description="边界对齐：CALENDAR_BOUNDARY（自然日历边界）/ SAME_ELAPSED_TIME（等时长）",
    )
    cohort: str = Field(
        default="SAME_OBJECT_SET",
        description="两期对象口径：SAME_OBJECT_SET（同一对象集合）/ PER_PERIOD_OBJECT_SET（各期各自）",
    )
    window: dict[str, Any] = Field(
        default_factory=dict, description="自定义比较窗口（kind=CUSTOM 时必填）"
    )


def _set_comparison(ctx: OperationContext, params: SetComparisonParams) -> CapabilityOutcome:
    op = "SET_COMPARISON"
    region_id, region = _require_region(ctx, op)
    kind = str(params.kind or "PREVIOUS_WINDOW").strip().upper()
    if kind not in COMPARISON_KINDS:
        raise _fail(
            f"比较方式 {kind!r} 不支持；合法取值为 {' / '.join(COMPARISON_KINDS)}。",
            reason="invalid_comparison_kind",
            constraint="比较方式必须是已登记的四种之一",
            region_id=region_id,
            op=op,
        )
    spec: dict[str, Any] = {
        "id": str(params.id or "comparison"),
        "kind": kind,
        "unit": str(params.unit or "DAY").strip().upper(),
        "offset": int(params.offset),
        "alignment": str(params.alignment or "CALENDAR_BOUNDARY").strip().upper(),
        "cohort": str(params.cohort or "SAME_OBJECT_SET").strip().upper(),
    }
    if kind == "CUSTOM":
        if not params.window:
            raise _fail(
                "自定义比较窗口必须给出 window。",
                reason="missing_custom_window",
                constraint="CUSTOM 必须提供 window",
                region_id=region_id,
                op=op,
            )
        spec["window"] = dict(params.window)
    context = _region_context(region)
    existing = [
        item for item in (context.get("comparisons") or []) if isinstance(item, dict)
    ]
    if len(existing) <= 1:
        # 这块区域**只有一条比较**时，设置就是**换掉它**
        # （用户说「把比较方式改为……」时，改的是这一条）。
        comparisons = [spec]
    else:
        # 多条比较时按 id 认领那一条；认不到就替换第一条。
        index = next(
            (
                position
                for position, item in enumerate(existing)
                if str(item.get("id") or "") == spec["id"]
            ),
            0,
        )
        comparisons = list(existing)
        comparisons[index] = spec
    context["comparisons"] = comparisons
    _write_region_context(region, context)
    return CapabilityOutcome(
        ok=True,
        message=(
            f"区块「{region.get('name') or region_id}」的比较周期已设为 {kind}"
            f"（对齐 {spec['alignment']}，对象口径 {spec['cohort']}）。"
        ),
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "comparison": spec,
            **business_facts(message="比较周期已更新。", detail={"regionId": region_id}),
        },
    )


class ClearComparisonParams(BaseModel):
    """清除区域的比较周期。"""

    id: str = Field(default="", description="要清除的比较窗口标识（为空表示全部）")


def _clear_comparison(ctx: OperationContext, params: ClearComparisonParams) -> CapabilityOutcome:
    op = "CLEAR_COMPARISON"
    region_id, region = _require_region(ctx, op)
    context = _region_context(region)
    comparisons = context.get("comparisons") or []
    name = str(params.id or "").strip()
    kept = [
        item
        for item in comparisons
        if isinstance(item, dict) and (not name or str(item.get("id") or "") != name)
    ]
    if len(kept) == len(comparisons):
        raise _fail(
            f"区块「{region.get('name') or region_id}」没有可清除的比较周期。",
            reason="nothing_to_clear",
            constraint="只有已声明的比较周期才能清除",
            region_id=region_id,
            op=op,
        )
    context["comparisons"] = kept
    _write_region_context(region, context)
    return CapabilityOutcome(
        ok=True,
        message=f"区块「{region.get('name') or region_id}」的比较周期已清除。",
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            **business_facts(message="比较周期已清除。", detail={"regionId": region_id}),
        },
    )


# --------------------------------------------------------------------------
# P07：三层过滤
# --------------------------------------------------------------------------


class SetFilterParams(BaseModel):
    """设置**过滤条件**（三层里的一层）。"""

    layer: str = Field(
        default="DISPLAY",
        description=(
            "过滤层：PRE（原始数据过滤，取数前）/ "
            "RESULT（计算结果过滤，计算后）/ DISPLAY（展示过滤，只裁剪可见行）"
        ),
    )
    scope: str = Field(
        default="REPORT", description="作用对象：REPORT（报表默认）/ REGION（某个区域）"
    )
    conditions: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "过滤条件列表（传空数组 = 清除这一层的过滤）。"
            "条件形状：fieldRef（字段）/ op（运算符）/ values（取值列表）；"
            "也接受协议形状 left/operator/operands，服务端会归一。"
            "**PRE 层的字段写取数前的源字段名**"
            "（本数据源是 deviceId / deviceName / deviceType / energyKwh / timestamp），"
            "不是表格列名 —— 写错字段名会被服务端拒绝（不会静默过滤掉全部数据）。"
        ),
    )
    outputRef: str = Field(
        default="main", description="计算结果过滤作用的输出名（RESULT 层用）"
    )


#: PRE / RESULT 层**执行端**真的支持的运算符。
#:
#: 执行端是 ``simulated_data_service._matches_condition`` —— 它只认这些。
#: 协议取值域里更宽的算子（``CONTAINS`` / ``BETWEEN`` / ``IS_NULL`` …）
#: 在取数层**没有实现**：明确拒绝，不写成「设置成功但一条都匹配不上」。
_RESULT_FILTER_OPERATORS: dict[str, str] = {
    "IN": "IN",
    "NOT_IN": "NOT_IN",
    "EQ": "EQ",
    "NE": "NE",
    "GT": "GT",
    "GTE": "GTE",
    "GE": "GTE",
    "LT": "LT",
    "LTE": "LTE",
    "LE": "LTE",
}

#: 这些运算符**必须有取值**（没有取值就没有可执行的条件）。
_OPERATORS_REQUIRING_VALUES: frozenset[str] = frozenset(
    {"IN", "NOT_IN", "EQ", "NE", "GT", "GTE", "LT", "LTE"}
)


def _left_field_ref(left: Any) -> str:
    """协议形状 ``left`` 里的字段引用。"""
    if not isinstance(left, dict):
        return ""
    if str(left.get("type") or "FIELD").upper() != "FIELD":
        return ""
    return str(left.get("fieldRef") or "").strip()


def _literal_values(condition: dict[str, Any]) -> list[Any]:
    """条件里的取值（各种写法都收成一份列表）。"""
    values = condition.get("values")
    if values is None:
        values = condition.get("value")
    if values is None and isinstance(condition.get("operands"), list):
        values = []
        for operand in condition["operands"]:
            if isinstance(operand, dict):
                values.append(operand.get("value"))
            else:
                values.append(operand)
    if values is None:
        return []
    if not isinstance(values, list):
        values = [values]
    # 取值可能被包成 ``{"item": 1500}`` —— 不拆开的话执行端拿到的是对象，
    # 和数值比恒为假（条件恒不成立，界面却说「已设置」）。现场实证：run17 第 13 步。
    from app.services.edit_capabilities.binding_component import unwrap_literal_value

    return [unwrap_literal_value(value) for value in values]


def _ensure_scalar_values(
    values: list[Any], *, index: int, op: str, field_ref: str
) -> list[Any]:
    """过滤条件的取值必须是**标量**。

    取数层把取值存成字符串再比大小，所以取值是对象（``{"item": 1500}``
    这类包装、或任何 dict/list）就意味着**恒不成立**。这种情况必须
    **明确拒绝**，不能「设置成功但一条都匹配不上」。
    """
    bad = [
        value
        for value in values
        if not isinstance(value, (str, int, float, bool)) or isinstance(value, (dict, list))
    ]
    if bad:
        raise _fail(
            f"过滤条件第 {index + 1} 条（{field_ref}）的取值不是标量："
            f"{bad[0]!r}；取值只能是数字、字符串或布尔值。",
            reason="invalid_filter_value",
            constraint="过滤条件的取值必须是标量",
            op=op,
        )
    return values


def _region_field_refs(region: dict[str, Any]) -> set[str]:
    """这个区域**已声明**的字段（表格列 / 图表列）。"""
    refs: set[str] = set()
    for container in (region.get("component") or {}, region.get("previewSpec") or {}):
        if not isinstance(container, dict):
            continue
        for column in container.get("columns") or []:
            if not isinstance(column, dict):
                continue
            ref = str(column.get("fieldRef") or "").strip()
            if ref:
                refs.add(ref)
    return refs


def _normalize_result_filter_condition(
    condition: dict[str, Any],
    *,
    index: int,
    op: str,
    region: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """归一成 **PRE / RESULT 执行端**认的形状 ``{fieldRef, op, values}``。

    **RESULT 层的字段要解析成这一列的取值键** —— 结果行也是按列取值键
    （``section_4.col_2``）拼的，写口径名（``energyKwh``）就一条都匹配不上。
    PRE 层**不解析**：它作用在取数前的原始行上，字段名就是源字段名
    （``deviceName`` / ``energyKwh``）。
    """
    field_ref = str(
        condition.get("fieldRef") or _left_field_ref(condition.get("left")) or ""
    ).strip()
    if not field_ref:
        raise _fail(
            f"过滤条件第 {index + 1} 条没有写字段（fieldRef）。",
            reason="invalid_filter_condition",
            constraint="过滤条件必须写明字段",
            op=op,
        )
    if region:
        field_ref = _resolve_result_filter_field_ref(
            field_ref, region=region, index=index, op=op
        )
    operator = str(
        condition.get("op") or condition.get("operator") or ""
    ).strip().upper().replace(" ", "_").replace("-", "_")
    mapped = _RESULT_FILTER_OPERATORS.get(operator)
    if not mapped:
        raise _fail(
            f"过滤条件第 {index + 1} 条的运算符 {operator!r} 在取数层没有实现；"
            f"可用：{'、'.join(sorted(set(_RESULT_FILTER_OPERATORS.values())))}。",
            reason="unsupported_filter_operator",
            constraint="运算符必须在该层执行端的支持取值域内",
            op=op,
        )
    values = _literal_values(condition)
    if mapped in _OPERATORS_REQUIRING_VALUES and not values:
        raise _fail(
            f"过滤条件第 {index + 1} 条（{field_ref} {mapped}）没有取值。",
            reason="invalid_filter_condition",
            constraint="这些运算符必须给出取值",
            op=op,
        )
    _ensure_scalar_values(values, index=index, op=op, field_ref=field_ref)
    return {
        "fieldRef": field_ref,
        "op": mapped,
        "values": [str(value) for value in values],
    }


def _resolve_result_filter_field_ref(
    field_ref: str, *, region: dict[str, Any], index: int, op: str
) -> str:
    """计算结果过滤的字段 → 解析成**这一列的取值键**。

    结果行按列取值键（``section_4.col_2``）取值；条件里写口径名
    （``energyKwh``）就一条都匹配不上（界面说「已设置」，结果没变）。
    """
    component = region.get("component") if isinstance(region, dict) else None
    component = component if isinstance(component, dict) else {}
    columns = [
        column
        for column in (component.get("columns") or [])
        if isinstance(column, dict)
    ]
    if not columns:
        return field_ref
    from app.services.conditional_style_service import resolve_column_field_ref

    resolved = resolve_column_field_ref(columns, field_ref)
    if not resolved:
        labels = "、".join(
            str(column.get("label") or column.get("fieldRef") or "")
            for column in columns
        )
        raise _fail(
            f"计算结果过滤第 {index + 1} 条引用的字段 {field_ref!r} 不是本表里的列；"
            f"本表的列是：{labels}。",
            reason="unknown_filter_field",
            constraint="过滤字段必须是本表某一列（写列名或口径名都行）",
            op=op,
        )
    return resolved


def _ensure_display_scalar_operands(expr: dict[str, Any], *, index: int, op: str) -> None:
    """展示过滤的字面量取值必须是**标量**。

    取值是对象（``{"item": 1500}`` 这类包装没拆开、或任何 dict/list）时，
    执行端和数值比大小恒为假 —— 条件一条都不成立，而界面照样显示
    「展示过滤已设置（1 条）」（现场实证：run17 第 13 步，十行未裁）。
    """
    operands = expr.get("operands")
    if not isinstance(operands, list):
        return
    for operand in operands:
        if not isinstance(operand, dict):
            continue
        if str(operand.get("type") or "LITERAL").upper() != "LITERAL":
            continue
        value = operand.get("value")
        if isinstance(value, (str, int, float, bool)) and not isinstance(value, (dict, list)):
            continue
        raise _fail(
            f"过滤条件第 {index + 1} 条的取值不是标量：{value!r}；"
            "取值只能是数字、字符串或布尔值。",
            reason="invalid_filter_value",
            constraint="过滤条件的取值必须是标量",
            op=op,
        )


def _normalize_display_filter_condition(
    condition: dict[str, Any],
    *,
    index: int,
    region: dict[str, Any],
    op: str,
) -> dict[str, Any]:
    """归一成 **DISPLAY 执行端**认的协议形状并校验字段准入。

    字段引用必须**解析成这一列的取值键** —— 表格的行是按列取值键
    （``section_4.col_2``）拼的，条件里写产品口径名（``energyKwh``）
    就**一条都匹配不上**：界面照样说「展示过滤已设置（1 条）」，
    表格还是十行。实测（第五批主链第 13 步，run7）。
    """
    from app.services.edit_capabilities.binding_component import (
        normalize_filter_expression,
    )

    expr = dict(condition)
    if "operator" not in expr and expr.get("op"):
        expr["operator"] = expr.pop("op")
    if "operands" not in expr and expr.get("values") is not None:
        values = expr.pop("values")
        if not isinstance(values, list):
            values = [values]
        expr["operands"] = [{"type": "LITERAL", "value": value} for value in values]
    expr = normalize_filter_expression(expr)
    expr = _resolve_display_filter_field_refs(expr, region=region, index=index, op=op)
    _ensure_display_scalar_operands(expr, index=index, op=op)
    try:
        validate_condition(expr, region, path=f"过滤条件第 {index + 1} 条")
    except DisplayBindingError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint=exc.constraint,
            op=op,
        ) from exc
    return expr


def _resolve_display_filter_field_refs(
    expr: dict[str, Any],
    *,
    region: dict[str, Any],
    index: int,
    op: str,
) -> dict[str, Any]:
    """展示过滤里的字段引用 → 解析成**这一列的取值键**。

    表格的行按列取值键取值（``section_4.col_2``），条件里写口径名
    （``energyKwh``）就永远匹配不上 —— 表现为「过滤已设置，但表格还是
    十行」。解析不出来就**明确失败**：留一条永远不命中的过滤，比报错更坏。
    """
    component = region.get("component") if isinstance(region, dict) else None
    component = component if isinstance(component, dict) else {}
    columns = [
        column
        for column in (component.get("columns") or [])
        if isinstance(column, dict)
    ]
    if not columns:
        return expr
    left = expr.get("left")
    if not isinstance(left, dict):
        return expr
    field_ref = str(left.get("fieldRef") or "").strip()
    if not field_ref:
        return expr
    from app.services.conditional_style_service import resolve_column_field_ref

    resolved = resolve_column_field_ref(columns, field_ref)
    if not resolved:
        labels = "、".join(
            str(column.get("label") or column.get("fieldRef") or "")
            for column in columns
        )
        raise _fail(
            f"展示过滤第 {index + 1} 条引用的字段 {field_ref!r} 不是本表里的列；"
            f"本表的列是：{labels}。",
            reason="unknown_filter_field",
            constraint="展示过滤的字段必须是本表某一列（写列名或口径名都行）",
            op=op,
        )
    new_expr = dict(expr)
    new_left = dict(left)
    new_left["fieldRef"] = resolved
    new_expr["left"] = new_left
    return new_expr


def _source_field_refs(ctx: OperationContext) -> set[str]:
    """这份报表**取数前**能用的源字段（原始数据过滤作用在这些字段上）。

    原始数据过滤作用在**源行**上，字段名就是源字段名（``deviceName``）——
    与表格的列取值键（``section_4.col_2``）不是一回事。
    取不到定义里的数据源声明时，回落到数据源目录登记的字段。
    """
    definition = _definition_dict(ctx)
    fields: set[str] = set()
    for dataset in (definition.get("datasets") or {}).values():
        if isinstance(dataset, dict):
            fields |= {str(name) for name in (dataset.get("fields") or {})}
    if fields:
        return fields
    source = (definition.get("defaults") or {}).get("source") or {}
    source_ref = str(source.get("sourceRef") or "")
    try:
        from app.services.catalog_mock_service import get_catalog
        from app.services.report_template_service import DEFAULT_SOURCE_REF

        catalog = get_catalog(source_ref or DEFAULT_SOURCE_REF) or {}
    except Exception:  # noqa: BLE001 — 取不到就按「不校验」处理
        return set()
    return {str(name) for name in (catalog.get("fields") or {})}


def _normalize_filter_conditions(
    conditions: list[dict[str, Any]],
    *,
    layer: str,
    region: dict[str, Any] | None,
    op: str,
    source_fields: set[str] | None = None,
) -> list[dict[str, Any]]:
    """把过滤条件归一成**这一层执行端真的认**的形状。

    不归一的后果很具体：条件写下来了、界面也说「已设置」，执行端却
    一条都匹配不上 —— 表现为「过滤已设置，但表格还是十行」。
    """
    normalized: list[dict[str, Any]] = []
    for index, condition in enumerate(conditions):
        if not isinstance(condition, dict):
            raise _fail(
                f"过滤条件第 {index + 1} 条不是对象。",
                reason="invalid_filter_condition",
                constraint="过滤条件必须是对象",
                op=op,
            )
        if layer == "DISPLAY":
            normalized.append(
                _normalize_display_filter_condition(
                    condition, index=index, region=region or {}, op=op
                )
            )
            continue
        if str(condition.get("type") or "").upper() == "GROUP":
            raise _fail(
                f"过滤条件第 {index + 1} 条是条件组；"
                "取数层（原始数据过滤 / 计算结果过滤）不支持条件组。",
                reason="unsupported_condition_group",
                constraint="取数层只支持单条条件",
                op=op,
            )
        normalized.append(
            _normalize_result_filter_condition(
                condition, index=index, op=op, region=region
            )
        )
    if layer == "RESULT" and region is not None:
        declared = _region_field_refs(region)
        if declared:
            unknown = sorted(
                {
                    item["fieldRef"]
                    for item in normalized
                    if item["fieldRef"] not in declared
                }
            )
            if unknown:
                raise _fail(
                    f"计算结果过滤引用了本区域没有声明的字段：{'、'.join(unknown)}；"
                    f"本区域已声明的字段：{'、'.join(sorted(declared))}。",
                    reason="unknown_filter_field",
                    constraint="过滤字段必须是本区域已声明的字段",
                    op=op,
                )
    if layer == "PRE" and source_fields:
        # 原始数据过滤作用在**源行**上：字段名必须是取数前真有的源字段。
        # 写错字段名（实测 run13：模型写了 ``rackName``）不会报错，
        # 只会**一条都匹配不上** —— 表格全空，看着还「设置成功」。
        unknown = sorted(
            {
                item["fieldRef"]
                for item in normalized
                if item["fieldRef"] not in source_fields
            }
        )
        if unknown:
            raise _fail(
                f"原始数据过滤引用了取数前不存在的字段：{'、'.join(unknown)}；"
                f"这份报表取数前的字段是：{'、'.join(sorted(source_fields))}。",
                reason="unknown_filter_field",
                constraint="原始数据过滤的字段必须是取数前的源字段",
                op=op,
            )
    return normalized


def _set_filter(ctx: OperationContext, params: SetFilterParams) -> CapabilityOutcome:
    op = "SET_FILTER"
    layer = str(params.layer or "DISPLAY").strip().upper()
    if layer not in ("PRE", "RESULT", "DISPLAY"):
        raise _fail(
            f"过滤层 {layer!r} 不认识；只能是 PRE / RESULT / DISPLAY。",
            reason="invalid_filter_layer",
            constraint="过滤层只能是 PRE / RESULT / DISPLAY",
            op=op,
        )
    region_id, region = _scope_target(ctx, op, params.scope)
    if region is None and layer != "PRE":
        raise _fail(
            "报表默认只支持原始数据过滤（PRE）；"
            "计算结果过滤与展示过滤要作用在具体区域上。",
            reason="invalid_filter_layer",
            constraint="报表默认只支持原始数据过滤",
            op=op,
        )
    raw_conditions = [dict(item) for item in (params.conditions or []) if isinstance(item, dict)]
    # 先归一、再落笔：条件认不出来就**整体拒绝**，不留「设置成功但一条都
    # 匹配不上」的半份定义。
    conditions = _normalize_filter_conditions(
        raw_conditions,
        layer=layer,
        region=region,
        op=op,
        source_fields=_source_field_refs(ctx) if layer == "PRE" else None,
    )
    if region is None:
        defaults = _defaults_of(ctx)
        previous = defaults.get("preFilters")
        if conditions:
            defaults["preFilters"] = conditions
        else:
            defaults.pop("preFilters", None)
        _write_defaults(ctx, defaults)
        return CapabilityOutcome(
            ok=True,
            message=(
                f"报表默认原始数据过滤已设置（{len(conditions)} 条）。"
                if conditions
                else "报表默认原始数据过滤已清除。"
            ),
            detail={
                "scope": "REPORT",
                "layer": layer,
                "before": previous,
                "after": defaults.get("preFilters"),
                **business_facts(message="报表默认原始数据过滤已更新。"),
            },
        )
    if layer == "PRE":
        context = _region_context(region)
        previous = context.get("preFilters")
        if conditions:
            context["preFilters"] = conditions
        else:
            context.pop("preFilters", None)
        _write_region_context(region, context)
        after = context.get("preFilters")
    elif layer == "RESULT":
        data = _region_data(region)
        result_filters = _as_mapping(data.get("resultFilters"))
        # 键归一：写入与清除落在**同一个**键上（历史草稿里的别名键也算）。
        canonical = _canonical_output_ref(params.outputRef)
        aliases = _output_ref_aliases(canonical)
        previous = None
        for key in sorted(aliases):
            value = result_filters.get(key)
            if isinstance(value, list) and value:
                previous = value
                break
        cleared = False
        if conditions:
            for key in aliases:
                result_filters.pop(key, None)
            result_filters[canonical] = conditions
        else:
            for key in list(aliases):
                if key in result_filters:
                    result_filters.pop(key, None)
                    cleared = True
        if result_filters:
            data["resultFilters"] = result_filters
        else:
            data.pop("resultFilters", None)
        _write_region_data(region, data)
        after = (data.get("resultFilters") or {}).get(canonical)
        if not conditions and not cleared:
            # 这一层本来就没有过滤：说清楚是「本来就没有」，
            # 不写成「已清除」（能力自称清过了、定义却没动过 —— 实测踩过）。
            message = (
                f"区块「{region.get('name') or region_id}」的"
                f"{_FILTER_LAYER_LABELS[layer]}本来就没有设置，无需清除。"
            )
        else:
            message = (
                f"区块「{region.get('name') or region_id}」的"
                f"{_FILTER_LAYER_LABELS[layer]}已设置（{len(conditions)} 条）。"
                if conditions
                else f"区块「{region.get('name') or region_id}」的{_FILTER_LAYER_LABELS[layer]}已清除。"
            )
    else:
        binding = _region_binding(region)
        previous = binding.get("presentationFilters")
        if conditions:
            binding["presentationFilters"] = conditions
        else:
            binding.pop("presentationFilters", None)
        _write_region_binding(region, binding)
        after = binding.get("presentationFilters")
        message = (
            f"区块「{region.get('name') or region_id}」的"
            f"{_FILTER_LAYER_LABELS[layer]}已设置（{len(conditions)} 条）。"
            if conditions
            else f"区块「{region.get('name') or region_id}」的{_FILTER_LAYER_LABELS[layer]}已清除。"
        )
    return CapabilityOutcome(
        ok=True,
        message=message,
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "layer": layer,
            "before": previous,
            "after": after,
            **business_facts(
                message="过滤条件已更新。", detail={"regionId": region_id, "layer": layer}
            ),
        },
    )


_FILTER_LAYER_LABELS = {
    "PRE": "原始数据过滤",
    "RESULT": "计算结果过滤",
    "DISPLAY": "展示过滤",
}


# --------------------------------------------------------------------------
# P08：已有计算能力
# --------------------------------------------------------------------------


class SetUnitConvertParams(BaseModel):
    """给区域设置**单位转换**（真实换算，不是改标签）。"""

    fromUnit: str = Field(default="", description="原单位（必须是已登记的换算）")
    toUnit: str = Field(default="", description="目标单位（必须是已登记的换算）")
    precision: int | None = Field(default=None, description="换算后保留的小数位")
    columnId: str = Field(default="", description="作用到哪一列（为空表示区域主指标）")


class SetFormulaParams(BaseModel):
    """给区域设置**受控公式**（产出新列）。"""

    expression: str = Field(description="受限表达式（字段 / 数字 / 已登记函数 / 四则运算）")
    outputField: str = Field(description="公式结果落到哪一列")
    columnId: str = Field(default="", description="结果列绑到哪一列（为空表示新建列）")


class SetQualityPolicyParams(BaseModel):
    """设置**质量策略**（区域级或报表默认级）。"""

    scope: str = Field(
        default="REGION",
        description="作用对象：REGION（某个区域）/ REPORT（报表默认）",
    )
    missing: str = Field(default="KEEP_NULL", description="缺失值处理：KEEP_NULL / DROP_ROW / FILL_ZERO / FILL_LAST")
    duplicates: str = Field(default="KEEP_FIRST", description="重复处理：KEEP_FIRST / KEEP_LAST / DROP_DUPLICATE")
    invalid: str = Field(default="KEEP", description="非法值处理：KEEP / DROP_ROW / SET_NULL")
    failurePolicy: str = Field(default="CONTINUE", description="质量失败策略：CONTINUE / FAIL_REGION")
    coverageThreshold: float | None = Field(default=None, description="覆盖率阈值（0 到 1）")
    maxFillGap: int | None = Field(default=None, description="最大填补间隔")


class SetComputationDefaultsParams(BaseModel):
    """设置**计算策略**（区域级或报表默认级）。"""

    scope: str = Field(
        default="REGION",
        description="作用对象：REGION（某个区域）/ REPORT（报表默认）",
    )
    divisionByZero: str = Field(default="RETURN_NULL", description="除零处理：RETURN_NULL / RETURN_ZERO / ERROR")
    missingMerge: str = Field(default="KEEP_NULL", description="缺失合并：KEEP_NULL / SUM_AS_ZERO / AVERAGE_IGNORED")
    rounding: str = Field(default="HALF_UP", description="舍入方式：HALF_UP / HALF_EVEN / TRUNCATE / CEILING / FLOOR")


def _set_unit_convert(ctx: OperationContext, params: SetUnitConvertParams) -> CapabilityOutcome:
    op = "SET_UNIT_CONVERT"
    region_id, region = _require_region(ctx, op)
    try:
        conversion = normalize_unit_conversion(
            {"from": params.fromUnit, "to": params.toUnit, "precision": params.precision}
        )
    except ComputeConfigError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint=exc.constraint,
            region_id=region_id,
            op=op,
        ) from exc
    data = _region_data(region)
    previous = data.get("unitConversion")
    conversion = dict(conversion)
    if params.columnId:
        conversion["columnId"] = str(params.columnId)
    data["unitConversion"] = conversion
    _write_region_data(region, data)
    return CapabilityOutcome(
        ok=True,
        message=(
            f"区块「{region.get('name') or region_id}」已启用单位转换 "
            f"{conversion['from']} → {conversion['to']}（数值会真的换算）。"
        ),
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "before": previous,
            "after": conversion,
            **business_facts(message="单位转换已设置。", detail={"regionId": region_id}),
        },
    )


class ClearUnitConvertParams(BaseModel):
    """清除区域的单位转换。"""


def _clear_unit_convert(ctx: OperationContext, params: ClearUnitConvertParams) -> CapabilityOutcome:
    op = "CLEAR_UNIT_CONVERT"
    region_id, region = _require_region(ctx, op)
    data = _region_data(region)
    previous = data.get("unitConversion")
    if not previous:
        raise _fail(
            f"区块「{region.get('name') or region_id}」本来就没有单位转换。",
            reason="nothing_to_clear",
            constraint="只能清除已存在的单位转换",
            region_id=region_id,
            op=op,
        )
    data.pop("unitConversion", None)
    _write_region_data(region, data)
    return CapabilityOutcome(
        ok=True,
        message=f"区块「{region.get('name') or region_id}」的单位转换已清除，恢复原单位。",
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "before": previous,
            **business_facts(message="单位转换已清除。", detail={"regionId": region_id}),
        },
    )


def _set_formula(ctx: OperationContext, params: SetFormulaParams) -> CapabilityOutcome:
    op = "SET_FORMULA"
    region_id, region = _require_region(ctx, op)
    try:
        formula = normalize_formula(
            {"expression": params.expression, "outputField": params.outputField}
        )
    except ComputeConfigError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint=exc.constraint,
            region_id=region_id,
            op=op,
        ) from exc
    data = _region_data(region)
    formulas = [item for item in (data.get("formulas") or []) if isinstance(item, dict)]
    previous = list(formulas)
    formulas.append(formula.to_dict())
    data["formulas"] = formulas
    _write_region_data(region, data)
    return CapabilityOutcome(
        ok=True,
        message=(
            f"区块「{region.get('name') or region_id}」已设置受控公式 "
            f"「{formula.outputField} = {formula.expression}」。"
        ),
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "before": previous,
            "after": formulas,
            **business_facts(message="受控公式已设置。", detail={"regionId": region_id}),
        },
    )


def _set_quality_policy(
    ctx: OperationContext, params: SetQualityPolicyParams
) -> CapabilityOutcome:
    op = "SET_QUALITY_POLICY"
    region_id, region = _scope_target(ctx, op, params.scope)
    try:
        policy = normalize_quality_policy(
            {
                "missing": params.missing,
                "duplicates": params.duplicates,
                "invalid": params.invalid,
                "failurePolicy": params.failurePolicy,
                "coverageThreshold": params.coverageThreshold,
                "maxFillGap": params.maxFillGap,
            }
        )
    except ComputeConfigError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint=exc.constraint,
            region_id=region_id,
            op=op,
        ) from exc
    if region is None:
        # 报表默认：区域没有自己的策略时用这一份。
        defaults = _defaults_of(ctx)
        previous = defaults.get("quality")
        defaults["quality"] = policy
        _write_defaults(ctx, defaults)
        return CapabilityOutcome(
            ok=True,
            message=f"报表默认质量策略已更新（缺失 {policy['missing']}）。",
            detail={
                "scope": "REPORT",
                "before": previous,
                "after": policy,
                **business_facts(message="报表默认质量策略已更新。"),
            },
        )
    data = _region_data(region)
    previous = data.get("quality")
    data["quality"] = policy
    _write_region_data(region, data)
    return CapabilityOutcome(
        ok=True,
        message=(
            f"区块「{region.get('name') or region_id}」的质量策略已更新"
            f"（缺失 {policy['missing']}）。"
        ),
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "before": previous,
            "after": policy,
            **business_facts(message="质量策略已更新。", detail={"regionId": region_id}),
        },
    )


def _set_computation_defaults(
    ctx: OperationContext, params: SetComputationDefaultsParams
) -> CapabilityOutcome:
    op = "SET_COMPUTATION_DEFAULTS"
    region_id, region = _scope_target(ctx, op, params.scope)
    try:
        computation = normalize_computation_defaults(
            {
                "divisionByZero": params.divisionByZero,
                "missingMerge": params.missingMerge,
                "rounding": params.rounding,
            }
        )
    except ComputeConfigError as exc:
        raise _fail(
            exc.message,
            reason=exc.reason,
            constraint=exc.constraint,
            region_id=region_id,
            op=op,
        ) from exc
    if region is None:
        defaults = _defaults_of(ctx)
        previous = defaults.get("computation")
        defaults["computation"] = computation
        _write_defaults(ctx, defaults)
        return CapabilityOutcome(
            ok=True,
            message=f"报表默认计算策略已更新（除零 {computation['divisionByZero']}）。",
            detail={
                "scope": "REPORT",
                "before": previous,
                "after": computation,
                **business_facts(message="报表默认计算策略已更新。"),
            },
        )
    data = _region_data(region)
    previous = data.get("computation")
    data["computation"] = computation
    _write_region_data(region, data)
    return CapabilityOutcome(
        ok=True,
        message=(
            f"区块「{region.get('name') or region_id}」的计算策略已更新"
            f"（除零 {computation['divisionByZero']}）。"
        ),
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "before": previous,
            "after": computation,
            **business_facts(message="计算策略已更新。", detail={"regionId": region_id}),
        },
    )


# --------------------------------------------------------------------------
# P06：已有数据 / 字段 / 指标 / 输出配置
# --------------------------------------------------------------------------


class SetMetricSelectionParams(BaseModel):
    """把区域的一列**换成已有目录里的指标**。"""

    columnId: str = Field(default="", description="要换的列（为空表示区域主指标）")
    metricRef: str = Field(default="", description="已有目录里的指标引用")
    label: str = Field(default="", description="新的列名（为空表示沿用目录里的名字）")


def _set_metric_selection(ctx: OperationContext, params: SetMetricSelectionParams) -> CapabilityOutcome:
    op = "SET_METRIC_SELECTION"
    region_id, region = _require_region(ctx, op)
    from app.services.metric_mock_service import get_metric

    metric_ref = str(params.metricRef or "").strip()
    metric = get_metric(metric_ref)
    if metric is None:
        from app.services.metric_mock_service import list_metrics

        available = "、".join(
            f"{item['metricRef']}（{item.get('label') or ''}）" for item in list_metrics()
        )
        raise _fail(
            f"指标 {metric_ref or '（缺失）'!r} 不在已登记的指标目录里；"
            f"已登记的指标：{available or '（无）'}。",
            reason="unknown_metric",
            constraint="只能选择已登记的指标",
            region_id=region_id,
            op=op,
        )
    component = _as_mapping(region.get("component"))
    columns = [item for item in (component.get("columns") or []) if isinstance(item, dict)]
    column_id = str(params.columnId or "").strip()
    target_index = -1
    for index, column in enumerate(columns):
        if str(column.get("id") or column.get("fieldRef") or "") == column_id:
            target_index = index
            break
    if column_id and target_index < 0:
        raise _fail(
            f"列 {column_id!r} 不在区块「{region.get('name') or region_id}」里；"
            f"现有列：{'、'.join(str(item.get('id') or item.get('fieldRef') or '') for item in columns) or '（无）'}。",
            reason="unknown_column",
            constraint="列必须在当前区块里存在",
            region_id=region_id,
            op=op,
        )
    label = str(params.label or metric.get("label") or "")
    unit = str(metric.get("unit") or "")
    field_ref = str(metric.get("fieldRef") or "")
    changes: list[dict[str, Any]] = []
    if target_index >= 0:
        column = dict(columns[target_index])
        before = dict(column)
        column["label"] = label
        column["fieldRef"] = field_ref
        column["metricRef"] = metric_ref
        column["metricVersion"] = str(metric.get("metricVersion") or "")
        fmt = _as_mapping(column.get("format"))
        fmt["kind"] = "NUMBER"
        fmt["unitLabel"] = unit
        column["format"] = fmt
        columns[target_index] = column
        new_component = dict(component)
        new_component["columns"] = columns
        region["component"] = new_component
        changes.append({"field": f"regions/{region_id}/component/columns/{target_index}", "before": before, "after": column})
    else:
        # 区域主指标：指标卡 / 指标组的 metric 声明。
        new_component = dict(component)
        metric_decl = _as_mapping(new_component.get("metric"))
        before = dict(metric_decl)
        metric_decl.update(
            {
                "id": metric_ref,
                "label": label,
                "fieldRef": field_ref,
                "metricRef": metric_ref,
                "metricVersion": str(metric.get("metricVersion") or ""),
            }
        )
        fmt = _as_mapping(metric_decl.get("format"))
        fmt["kind"] = "NUMBER"
        fmt["unitLabel"] = unit
        metric_decl["format"] = fmt
        new_component["metric"] = metric_decl
        region["component"] = new_component
        changes.append({"field": f"regions/{region_id}/component/metric", "before": before, "after": metric_decl})
    # 执行绑定：管道里的 METRIC 节点同步换成新指标。
    data = _region_data(region)
    pipeline = _as_mapping(data.get("pipeline"))
    nodes = pipeline.get("nodes")
    if isinstance(nodes, list):
        new_nodes = []
        for node in nodes:
            if isinstance(node, dict) and str(node.get("type") or "") == "METRIC":
                updated = dict(node)
                before_node = dict(node)
                updated["metricRef"] = metric_ref
                updated["metricVersion"] = str(metric.get("metricVersion") or "")
                changes.append({"field": "data/pipeline/nodes/METRIC", "before": before_node, "after": updated})
                node = updated
            new_nodes.append(node)
        pipeline = dict(pipeline)
        pipeline["nodes"] = new_nodes
        data = dict(data)
        data["pipeline"] = pipeline
        _write_region_data(region, data)
    return CapabilityOutcome(
        ok=True,
        message=(
            f"区块「{region.get('name') or region_id}」已改用指标「{label}」"
            f"（{metric_ref}，单位 {unit or '无'}）。"
        ),
        region_id=region_id,
        title=str(region.get("name") or ""),
        detail={
            "regionId": region_id,
            "metricRef": metric_ref,
            "label": label,
            "unit": unit,
            "changes": changes,
            **business_facts(
                message="指标已切换。", detail={"regionId": region_id, "metricRef": metric_ref}
            ),
        },
    )


# --------------------------------------------------------------------------
# 注册
# --------------------------------------------------------------------------


register(
    EditCapability(
        id="SET_PARAMETER",
        family=FAMILY_STAT,
        title="登记参数",
        description=(
            "在报表里登记或修改**一个参数**：name（参数名）/ type"
            "（STRING / INTEGER / NUMBER / BOOLEAN / DATE / DATETIME / ENUM / "
            "MULTI_ENUM / OBJECT_SET）/ label（标签）/ required（必填）/ "
            "defaultValue（默认值）/ constraints（minimum / maximum / "
            "allowedValues / pattern / maxItems）/ optionSourceRef（已登记的"
            "动态选项来源）/ editable（是否允许在面板上改值，只读就不给改）。"
            "**改的是模板默认值**：运行值走面板的应用入口，不暗改这里。"
            "被引用的参数不能直接改型（会先拒绝）。"
            "**完整示例**：{'name': '耗电提醒阈值', 'type': 'NUMBER', "
            "'label': '耗电提醒阈值', 'required': True, 'defaultValue': 3000, "
            "'constraints': {'minimum': 0, 'maximum': 10000}}。"
        ),
        params_schema=SetParameterParams,
        executor=_set_parameter,
    )
)


register(
    EditCapability(
        id="DELETE_PARAMETER",
        family=FAMILY_STAT,
        title="删除参数",
        description=(
            "删除一个已登记的参数（给出 name）。"
            "**被引用的参数不能删** —— 会明确拒绝并列出引用位置，"
            "不会删掉一半留一半。"
        ),
        params_schema=DeleteParameterParams,
        executor=_delete_parameter,
    )
)


register(
    EditCapability(
        id="SET_PARAMETER_PANEL",
        family=FAMILY_STAT,
        title="配置参数面板",
        description=(
            "配置**参数面板**区域：parameterRefs（面板上展示哪些参数，"
            "为空表示全部已登记参数）/ targetRegionIds（参数作用的目标区域，"
            "为空表示整份报表）/ applyMode（ON_SUBMIT 点「应用」才生效 / "
            "ON_CHANGE 变化后自动应用）。"
            "**参数面板必须先登记参数**：引用没登记的参数会被拒绝。"
            "**完整示例**：{'parameterRefs': ['耗电提醒阈值'], "
            "'targetRegionIds': ['region_device_ranking'], "
            "'applyMode': 'ON_SUBMIT'}。"
        ),
        params_schema=SetParameterPanelParams,
        executor=_set_parameter_panel,
    )
)


register(
    EditCapability(
        id="SET_SCOPE",
        family=FAMILY_STAT,
        title="设置对象范围",
        description=(
            "设置**对象范围**：scope='REPORT' 改报表默认范围，"
            "scope='REGION' 改某个区域的覆盖。"
            "mode='NARROW' 收窄（selectors：不同字段之间 AND，同一字段值集合内 OR），"
            "mode='INHERIT' 恢复继承报表默认。"
            "**区域只能收窄默认范围，不能扩大** —— 扩大会明确拒绝。"
            "**完整示例**：{'scope': 'REGION', 'mode': 'NARROW', "
            "'subjectRef': 'machine_room', "
            "'selectors': {'deviceId': ['dev_001']}}。"
        ),
        params_schema=SetScopeParams,
        executor=_set_scope,
    )
)


register(
    EditCapability(
        id="SET_TIME_WINDOW",
        family=FAMILY_STAT,
        title="设置统计窗口",
        description=(
            "设置**统计窗口**：scope='REPORT' 改报表默认，scope='REGION' 改某个区域。"
            "mode='REPLACE' 换窗口，mode='INHERIT' 恢复继承。"
            "type='CALENDAR' 自然周期（unit DAY/WEEK/MONTH、offset 相对锚点、"
            "count 连续周期数：offset=-1 count=1 是昨天，offset=-7 count=7 是前七个完整自然日）；"
            "type='ROLLING' 固定时长滚动（rollingUnit SECOND/MINUTE/HOUR/DAY、amount 数量，"
            "DAY 是 24 小时，区别于自然日）；"
            "type='ABSOLUTE' 绝对窗口（start / end ISO 时间，**左闭右开**）。"
            "timezone 用 IANA 时区名（如 Asia/Shanghai）。"
            "**改报表默认时，跟着默认走的区域会自动跟着变**："
            "声明值还等于旧默认的那些区域会改成继承 —— "
            "**不要**再逐个区域重复设一遍窗口。"
            "**完整示例**：{'scope': 'REGION', 'mode': 'REPLACE', "
            "'type': 'CALENDAR', 'unit': 'DAY', 'offset': -7, 'count': 7, "
            "'timezone': 'Asia/Shanghai'}。"
        ),
        params_schema=SetTimeWindowParams,
        executor=_set_time_window,
    )
)


register(
    EditCapability(
        id="SET_GRAIN",
        family=FAMILY_STAT,
        title="设置统计粒度",
        description=(
            "设置**统计粒度**（区间内怎么分桶）：scope='REPORT' 改报表默认，"
            "scope='REGION' 改某个区域；mode='REPLACE' 换粒度，mode='INHERIT' 恢复继承。"
            "unit 取已接通的粒度：MINUTE / HOUR / DAY。"
            "**粒度会真的改变时间桶**，不只是改标题；不支持的粒度明确拒绝。"
            "**改报表默认时，跟着默认走的区域会自动跟着变**（声明值还等于旧默认的"
            "那些区域会改成继承）—— **不要**再逐个区域重复设一遍粒度。"
            "**完整示例**：{'scope': 'REGION', 'mode': 'REPLACE', 'unit': 'DAY'}。"
        ),
        params_schema=SetGrainParams,
        executor=_set_grain,
    )
)


register(
    EditCapability(
        id="SET_COMPARISON",
        family=FAMILY_STAT,
        title="设置比较周期",
        description=(
            "给区域设置**比较周期**：kind 取 "
            "PREVIOUS_CALENDAR_PERIOD（前一个自然周期）/ "
            "PREVIOUS_WINDOW（前一个等长窗口）/ "
            "SAME_PERIOD_LAST_YEAR（去年同期，按自然日历边界对齐）/ "
            "CUSTOM（自定义 window）。"
            "alignment 取 CALENDAR_BOUNDARY（自然日历边界）/ SAME_ELAPSED_TIME（等时长）；"
            "cohort 取 SAME_OBJECT_SET（两期同一对象集合）/ "
            "PER_PERIOD_OBJECT_SET（各期各自的对象集合）。"
            "**完整示例**：{'kind': 'PREVIOUS_WINDOW', 'unit': 'DAY', "
            "'alignment': 'CALENDAR_BOUNDARY', 'cohort': 'SAME_OBJECT_SET'}。"
        ),
        params_schema=SetComparisonParams,
        executor=_set_comparison,
    )
)


register(
    EditCapability(
        id="CLEAR_COMPARISON",
        family=FAMILY_STAT,
        title="清除比较周期",
        description="清除区域的比较周期（给出 id 清一条，不给 id 清全部）。",
        params_schema=ClearComparisonParams,
        executor=_clear_comparison,
    )
)


register(
    EditCapability(
        id="SET_FILTER",
        family=FAMILY_STAT,
        title="设置过滤条件",
        description=(
            "设置**过滤条件**，layer 决定它在哪个阶段生效："
            "PRE（原始数据过滤：取数前，参与统计的原始数据就被过滤，"
            "影响全量合计与其它继承区域）/ "
            "RESULT（计算结果过滤：计算之后按输出名过滤，形成该区域的最终输出）/ "
            "DISPLAY（展示过滤：只裁剪可见行，**不改变全量计算口径**）。"
            "scope='REPORT' 改报表默认（只支持 PRE），scope='REGION' 改某个区域。"
            "conditions 传空数组 = 清除这一层的过滤。"
            "**完整示例**：{'scope': 'REGION', 'layer': 'DISPLAY', "
            "'conditions': [{'fieldRef': 'energyKwh', 'op': 'GT', "
            "'values': [3000]}]}。"
        ),
        params_schema=SetFilterParams,
        executor=_set_filter,
    )
)


register(
    EditCapability(
        id="SET_METRIC_SELECTION",
        family=FAMILY_STAT,
        title="选择已有指标",
        description=(
            "把区域的一列（或主指标）**换成已有目录里的指标**："
            "metricRef 取已登记的指标引用（可先用 list_metrics 看清单），"
            "columnId 指定列（为空表示区域主指标），label 给新列名（为空沿用目录名）。"
            "换完执行绑定与单位标签一起跟着换 —— 不虚构没登记的数据来源。"
        ),
        params_schema=SetMetricSelectionParams,
        executor=_set_metric_selection,
    )
)


register(
    EditCapability(
        id="SET_UNIT_CONVERT",
        family=FAMILY_STAT,
        title="设置单位转换",
        description=(
            "给区域设置**已有单位转换能力**：fromUnit（原单位）/ toUnit（目标单位）/ "
            "precision（保留小数位）/ columnId（作用到哪一列，为空表示区域主指标）。"
            "**数值会真的换算**（1000 kWh = 1 MWh），不是只改单位标签；"
            "没登记的换算明确拒绝。"
        ),
        params_schema=SetUnitConvertParams,
        executor=_set_unit_convert,
    )
)


register(
    EditCapability(
        id="CLEAR_UNIT_CONVERT",
        family=FAMILY_STAT,
        title="清除单位转换",
        description="清除区域已设置的单位转换，恢复原单位与原数值。本区域本来就没有转换时明确拒绝。",
        params_schema=ClearUnitConvertParams,
        executor=_clear_unit_convert,
    )
)


register(
    EditCapability(
        id="SET_FORMULA",
        family=FAMILY_STAT,
        title="设置受控公式",
        description=(
            "给区域设置**受控公式**：expression（受限表达式：字段 / 数字 / "
            "已登记函数 / 四则运算）/ outputField（结果落到哪一列）。"
            "**不 eval 用户代码**：函数走白名单（abs / round / min / max / "
            "floor / ceil / safe_divide），字段必须在当前区域已声明。"
        ),
        params_schema=SetFormulaParams,
        executor=_set_formula,
    )
)


register(
    EditCapability(
        id="SET_QUALITY_POLICY",
        family=FAMILY_STAT,
        title="设置质量策略",
        description=(
            "设置区域的**质量策略**：missing（缺失值：KEEP_NULL / DROP_ROW / "
            "FILL_ZERO / FILL_LAST）/ duplicates（重复：KEEP_FIRST / KEEP_LAST / "
            "DROP_DUPLICATE）/ invalid（非法值：KEEP / DROP_ROW / SET_NULL）/ "
            "failurePolicy（质量失败：CONTINUE / FAIL_REGION）/ "
            "coverageThreshold（覆盖率阈值 0~1）/ maxFillGap（最大填补间隔）。"
            "**策略在执行端落实** —— 不是只保存一个字段。"
        ),
        params_schema=SetQualityPolicyParams,
        executor=_set_quality_policy,
    )
)


register(
    EditCapability(
        id="SET_COMPUTATION_DEFAULTS",
        family=FAMILY_STAT,
        title="设置计算策略",
        description=(
            "设置区域的**计算策略**：divisionByZero（除零：RETURN_NULL / "
            "RETURN_ZERO / ERROR）/ missingMerge（缺失合并：KEEP_NULL / "
            "SUM_AS_ZERO / AVERAGE_IGNORED）/ rounding（舍入：HALF_UP / "
            "HALF_EVEN / TRUNCATE / CEILING / FLOOR）。"
            "**除零返回 null 时不会伪造 0**。"
        ),
        params_schema=SetComputationDefaultsParams,
        executor=_set_computation_defaults,
    )
)
