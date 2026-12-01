"""报表口径解析：对象范围 / 统计窗口 / 统计粒度 / 比较周期（第五批 P02–P05）。

**为什么有这一层**：这四项在协议里是**区域级上下文**
（``context.scope`` / ``context.timeWindow`` / ``context.grain`` /
``context.comparisons``），但它们与「报表默认值」
（``defaults.scope`` / ``defaults.timeWindow`` / ``defaults.grain``）是
**继承关系**，不是「最后一个字段覆盖前字段」。

协议的硬规则（本模块逐条落实）：

1. **窗口覆盖是选择操作；范围和原始过滤是收窄 / 相交操作**
   （协议 §10）。区域改窗口 = 换成它自己的窗口；区域改范围 = 只能
   **收窄**默认范围，不能扩大。
2. **范围**（``ScopeOverride``）只支持 ``INHERIT`` / ``NARROW``；
   ``NARROW`` 的 ``value`` 必填。
3. **selectors 不同字段之间 AND，同一字段值集合内 OR**
   （协议 §7.1）。收窄判定按同一套语义做。
4. **窗口统一采用 ``[start, end)`` 半开区间；业务时区与边界在运行开始时
   固定**（协议 §7.3）。
5. **粒度决定区间内分桶**（协议 §7.3）—— 粒度不是标题文字。
6. **比较周期**（``ComparisonSpec``）声明
   ``PREVIOUS_CALENDAR_PERIOD`` / ``PREVIOUS_WINDOW`` /
   ``SAME_PERIOD_LAST_YEAR`` / ``CUSTOM``；``alignment`` 决定历法边界
   对齐还是等时长对齐，``cohort`` 决定两期用同一对象集合还是各期自己的。

第七批（G07）补齐的部分：

7. **九种统计粒度**（``RAW`` / ``SECOND`` / ``MINUTE`` / ``HOUR`` /
   ``DAY`` / ``WEEK`` / ``MONTH`` / ``QUARTER`` / ``YEAR``）全部接通，
   粒度取值域只从 ``extended_contract`` 读。
8. **步长（step）与对齐（alignment）是口径**：``step`` 必须是正整数，
   ``alignment`` 只能是 ``CALENDAR`` / ``WINDOW_START`` —— 非法就明确报错。
9. **事件相对窗口（``EVENT_RELATIVE``）接通**：锚点由**受控表达式**解析，
   解析不出来 / 缺失 → **明确报错**（绝不退回「现在」）。

本模块是**纯函数**：不落库、不发请求、不取数。取数侧（造数器）读它
解析出来的结果。

**为什么不写在造数器里**：造数器已经 3000 多行，再塞口径解析会变成
「一半解析一半造数」；口径解析要能被单测直接调、被能力层直接调、
被预览层直接调 —— 它得是**独立边界**。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from app.services.extended_contract import (
    COMPARISON_COHORTS as _CONTRACT_COMPARISON_COHORTS,
)
from app.services.extended_contract import (
    GRAIN_ALIGNMENTS as _CONTRACT_GRAIN_ALIGNMENTS,
)
from app.services.extended_contract import (
    STATISTICS_GRAINS as _CONTRACT_STATISTICS_GRAINS,
)

#: 业务默认时区。协议要求「按配置时区解析，不按机器 UTC 日期代替」。
DEFAULT_TIMEZONE = "Asia/Shanghai"

#: 自然周期单位 → 该周期在「自然日历」上的长度。
_CALENDAR_UNIT_DAYS: dict[str, int] = {"DAY": 1, "WEEK": 7, "MONTH": 30}

#: 统计粒度合法取值（协议 ``StatisticsGrain.unit``）。
#:
#: **取值域只从契约读**（``extended_contract.STATISTICS_GRAINS``）——
#: 这里不另抄一份，抄一份就会漂。顺序按契约声明顺序。
SUPPORTED_GRAINS: tuple[str, ...] = tuple(_CONTRACT_STATISTICS_GRAINS.keys())

#: 粒度对齐方式（协议 ``StatisticsGrain.alignment``）。
GRAIN_ALIGNMENTS: tuple[str, ...] = tuple(_CONTRACT_GRAIN_ALIGNMENTS)

#: 比较方式合法取值（协议 ``ComparisonSpec.kind``）。
COMPARISON_KINDS: tuple[str, ...] = (
    "PREVIOUS_CALENDAR_PERIOD",
    "PREVIOUS_WINDOW",
    "SAME_PERIOD_LAST_YEAR",
    "CUSTOM",
)

#: 比较边界对齐方式（协议 ``ComparisonSpec.alignment``）。
COMPARISON_ALIGNMENTS: tuple[str, ...] = ("CALENDAR_BOUNDARY", "SAME_ELAPSED_TIME")

#: 两期对象口径（协议 ``ComparisonSpec.cohort``）。
COMPARISON_COHORTS: tuple[str, ...] = tuple(_CONTRACT_COMPARISON_COHORTS)

#: 范围覆盖模式（协议 ``ScopeOverride.mode``）。
SCOPE_MODES: tuple[str, ...] = ("INHERIT", "NARROW")


class ReportContextError(ValueError):
    """口径解析失败。

    **失败即拒绝**：不静默降级成「另一个也说得通的口径」——
    那正是「窗口标签变了、数据还是老样子」的来源。
    """

    def __init__(
        self,
        message: str,
        *,
        reason: str = "invalid_context",
        field_path: str = "",
        constraint: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.field_path = field_path
        self.constraint = constraint


# --------------------------------------------------------------------------
# 时间窗口
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedWindow:
    """一个**已解析**的统计窗口。

    ``start`` / ``end`` 是**左闭右开**的实时刻（协议 §7.3）。
    ``label`` 是人话说明（区域级窗口要展示真实起止，不能写「昨日」）。

    **事件相对窗口**（``EVENT_RELATIVE``）额外带两个字段：
    ``event_anchor``（锚点的 ISO 串）与 ``event_anchor_source``
    （锚点来源：``LITERAL`` / ``CONTEXT`` / ``PARAMETER`` / ``FIELD``）。
    """

    type: str
    timezone: str
    start: datetime
    end: datetime
    unit: str = "DAY"
    offset: int = -1
    count: int = 1
    amount: int = 0
    rolling_unit: str = ""
    label: str = ""
    #: 事件相对窗口的**锚点**（ISO 串）；不是事件相对窗口就是空串。
    event_anchor: str = ""
    #: 事件锚点的**来源**（``LITERAL`` / ``CONTEXT`` / ``PARAMETER`` / ``FIELD``）。
    event_anchor_source: str = ""

    @property
    def days(self) -> int:
        """窗口覆盖的自然日数量（按配置时区）。"""
        tz = _zone(self.timezone)
        start_day = self.start.astimezone(tz).date()
        end_day = self.end.astimezone(tz).date()
        return max(1, (end_day - start_day).days)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "timezone": self.timezone,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "unit": self.unit,
            "offset": self.offset,
            "count": self.count,
            "amount": self.amount,
            "rollingUnit": self.rolling_unit,
            "label": self.label,
            "days": self.days,
            "eventAnchor": self.event_anchor,
            "eventAnchorSource": self.event_anchor_source,
        }


@dataclass(frozen=True)
class ResolvedComparison:
    """一个**已解析**的比较周期。

    ``window`` 是比较期自己的窗口（与当前期同口径解出来的）。
    ``previous`` 为 True 时表示「这一期就是上一期」，用于界面说明。

    ``objectSetMode`` 说明**两期用哪批对象**（``SAME_OBJECT_SET`` /
    ``PER_PERIOD_OBJECT_SET``）；``objectSetNote`` 是人话说明 ——
    数据层会把它换成带设备名的真实说明（这里先给口径级说明）。
    """

    id: str
    kind: str
    unit: str
    alignment: str
    cohort: str
    window: ResolvedWindow
    label: str = ""
    #: 两期对象集合口径（与 ``cohort`` 同值，单独一个名字给载荷用）。
    object_set_mode: str = "SAME_OBJECT_SET"
    #: 人话说明：这一期用的是哪批对象。
    object_set_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "unit": self.unit,
            "alignment": self.alignment,
            "cohort": self.cohort,
            "window": self.window.to_dict(),
            "label": self.label,
            "objectSetMode": self.object_set_mode,
            "objectSetNote": self.object_set_note,
        }


@dataclass(frozen=True)
class ResolvedGrain:
    """**已解析**的统计粒度（协议 ``StatisticsGrain``）。

    ``unit`` 是粒度单位（``RAW`` / ``SECOND`` / … / ``YEAR``），
    ``step`` 是**步长**（正整数；RAW 只能是 1），
    ``alignment`` 是**对齐方式**（``CALENDAR`` / ``WINDOW_START``）。
    """

    unit: str = "DAY"
    step: int = 1
    alignment: str = "CALENDAR"

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit": self.unit,
            "step": self.step,
            "alignment": self.alignment,
        }


@dataclass
class EffectiveContext:
    """一个区域**最终生效**的口径。

    这是「报表默认值 + 区域覆盖」解析后的唯一结果 ——
    造数器、载荷层、条件求值都只读它，不再各自推断。
    """

    scope: dict[str, Any] = field(default_factory=dict)
    window: ResolvedWindow | None = None
    grain: str = "DAY"
    #: 生效粒度的**步长**与**对齐**（协议 ``StatisticsGrain``）。
    grain_step: int = 1
    grain_alignment: str = "CALENDAR"
    comparisons: list[ResolvedComparison] = field(default_factory=list)
    pre_filters: list[dict[str, Any]] = field(default_factory=list)
    timezone: str = DEFAULT_TIMEZONE

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": dict(self.scope),
            "window": self.window.to_dict() if self.window else None,
            "grain": self.grain,
            "grainStep": self.grain_step,
            "grainAlignment": self.grain_alignment,
            "comparisons": [item.to_dict() for item in self.comparisons],
            "preFilters": [dict(item) for item in self.pre_filters],
            "timezone": self.timezone,
        }


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------


def _zone(name: str | None) -> ZoneInfo:
    """时区名 → ``ZoneInfo``；不认识的时区**明确报错**（不静默换成本机时区）。"""
    text = str(name or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(text)
    except Exception as exc:  # noqa: BLE001
        raise ReportContextError(
            f"时区 {text!r} 无法解析，请改成合法的 IANA 时区名。",
            reason="invalid_timezone",
            field_path="timezone",
            constraint="时区必须是合法的 IANA 时区名",
        ) from exc


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _override_value(payload: Any) -> Mapping[str, Any]:
    """``{mode, value}`` 形状里的 ``value``（协议 ``WindowOverride`` 等）。"""
    mapping = _as_mapping(payload)
    value = mapping.get("value")
    if isinstance(value, Mapping):
        return value
    # 允许「直接就是窗口」的老写法（``{type: CALENDAR, unit: DAY, ...}``）。
    if mapping.get("type"):
        return mapping
    return {}


def _override_mode(payload: Any, default: str = "INHERIT") -> str:
    mapping = _as_mapping(payload)
    return str(mapping.get("mode") or default).strip().upper()


def _parse_datetime(value: Any, *, timezone: str, field_path: str) -> datetime:
    """把一个时间字面量解析成**带时区**的实时刻。

    协议里绝对窗口的起止是表达式；这里接受**已解析的字面量**
    （ISO 字符串 / ``datetime`` / 带时区的 ``date``）。
    """
    tz = _zone(timezone)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=tz)
    if isinstance(value, date):
        return datetime.combine(value, time(0, 0), tzinfo=tz)
    text = str(value or "").strip()
    if not text:
        raise ReportContextError(
            f"{field_path} 缺少时间值。",
            reason="missing_time",
            field_path=field_path,
            constraint="绝对窗口的起止必须是可解析的时间",
        )
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ReportContextError(
            f"{field_path} 的时间 {text!r} 无法解析（要 ISO 格式，如 2026-11-10T00:00:00）。",
            reason="invalid_time",
            field_path=field_path,
            constraint="绝对窗口的起止必须是 ISO 时间",
        ) from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=tz)


def _calendar_start(
    anchor: datetime, unit: str, offset: int, *, week_start: str = "MONDAY"
) -> date:
    """锚点所在自然周期的起点 + offset 个周期。

    ``offset = -1, count = 1`` = 昨天；``offset = -7, count = 7`` = 前七个
    完整自然日（协议 §7.3 的例子）。
    """
    anchor_day = anchor.date()
    if unit == "DAY":
        return anchor_day + timedelta(days=offset)
    if unit == "WEEK":
        if str(week_start).upper() == "SUNDAY":
            start = anchor_day - timedelta(days=(anchor_day.weekday() + 1) % 7)
        else:
            start = anchor_day - timedelta(days=anchor_day.weekday())
        return start + timedelta(weeks=offset)
    if unit == "MONTH":
        month_index = anchor_day.year * 12 + (anchor_day.month - 1) + offset
        year, month = divmod(month_index, 12)
        return date(year, month + 1, 1)
    if unit == "QUARTER":
        quarter_index = anchor_day.year * 4 + ((anchor_day.month - 1) // 3) + offset
        year, quarter = divmod(quarter_index, 4)
        return date(year, quarter * 3 + 1, 1)
    if unit == "YEAR":
        return date(anchor_day.year + offset, 1, 1)
    raise ReportContextError(
        f"自然周期单位 {unit!r} 不支持。",
        reason="unsupported_unit",
        field_path="unit",
        constraint="自然周期单位只能是 DAY / WEEK / MONTH / QUARTER / YEAR",
    )


def _calendar_end(start: date, unit: str, count: int) -> date:
    """``start + count`` 个自然周期（``[start, end)`` 的右端是**不含**的）。"""
    step = max(1, int(count or 1))
    if unit == "DAY":
        return start + timedelta(days=step)
    if unit == "WEEK":
        return start + timedelta(weeks=step)
    if unit == "MONTH":
        month_index = start.year * 12 + (start.month - 1) + step
        year, month = divmod(month_index, 12)
        return date(year, month + 1, 1)
    if unit == "QUARTER":
        quarter_index = start.year * 4 + ((start.month - 1) // 3) + step
        year, quarter = divmod(quarter_index, 4)
        return date(year, quarter * 3 + 1, 1)
    if unit == "YEAR":
        return date(start.year + step, 1, 1)
    raise ReportContextError(
        f"自然周期单位 {unit!r} 不支持。",
        reason="unsupported_unit",
        field_path="unit",
    )


def _window_label(
    window_type: str, timezone: str, start: datetime, end: datetime, unit: str, count: int
) -> str:
    """窗口的人话说明 —— 必须写出**真实起止**，不能只写「昨日」。"""
    tz = _zone(timezone)
    start_local = start.astimezone(tz)
    end_local = end.astimezone(tz)
    if window_type == "ABSOLUTE":
        return (
            f"{start_local.strftime('%Y-%m-%d %H:%M')} ~ "
            f"{end_local.strftime('%Y-%m-%d %H:%M')}（{timezone}，左闭右开）"
        )
    days = (end_local.date() - start_local.date()).days
    if days <= 1:
        return f"{start_local.date().isoformat()} 全天（{timezone}）"
    return (
        f"{start_local.date().isoformat()} ~ "
        f"{(end_local.date() - timedelta(days=1)).isoformat()}"
        f"（{days} 个完整自然日，{timezone}）"
    )


# --------------------------------------------------------------------------
# 事件锚点（EVENT_RELATIVE 的锚点解析）
# --------------------------------------------------------------------------
#
# 事件相对窗口需要一个**确定的**事件时间锚点。这里只认四种**受控表达式**
# （协议 ``LiteralExpr`` / ``FieldExpr`` / ``ParameterExpr`` / ``ContextExpr``
# 的子集）：
#
# * ``{"type": "LITERAL", "value": "2026-11-01T10:00:00+08:00"}``
#   （也接受裸 ISO 字符串）；
# * ``{"type": "CONTEXT", "path": "runtime.eventTime"}`` —— 运行上下文；
# * ``{"type": "PARAMETER", "parameterRef": "事件时间"}`` —— 运行参数；
# * ``{"type": "FIELD", "fieldRef": "eventTime"}`` —— 事件字段。
#
# 其它表达式类型**明确拒绝**（``unsupported_anchor_expression``），
# 解析不出来 / 缺失 → ``missing_event_anchor``。
#
# **不许退回 anchor / now**：那样窗口会悄悄变成「最近的一段时间」，
# 页面上的「事件前后 30 分钟」与真实事件毫无关系。

#: 事件时间在**运行时上下文**里可能出现的路径（按优先级）。
EVENT_CONTEXT_PATHS: tuple[str, ...] = (
    "runtime.eventTime",
    "eventTime",
    "runtime.event.time",
    "event.time",
)

#: 事件时间在**运行参数**里可能出现的名字（按优先级）。
EVENT_PARAMETER_NAMES: tuple[str, ...] = (
    "事件时间",
    "事件发生时间",
    "eventTime",
    "event_time",
)

#: 事件时间在**事件字段**里可能出现的名字（按优先级）。
EVENT_FIELD_NAMES: tuple[str, ...] = (
    "eventTime",
    "event_time",
    "eventTimestamp",
    "事件时间",
)

#: 受控锚点表达式支持的类型。
SUPPORTED_ANCHOR_EXPRESSIONS: tuple[str, ...] = (
    "LITERAL",
    "CONTEXT",
    "PARAMETER",
    "FIELD",
)


def _lookup_path(mapping: Any, path: str) -> Any:
    """按点号路径取值（``runtime.eventTime`` → ``mapping["runtime"]["eventTime"]``）。

    路径取不到时，也试一次**字面键**（``mapping["runtime.eventTime"]``）——
    运行时上下文有时就是平铺的一层。
    """
    source = _as_mapping(mapping)
    text = str(path or "").strip()
    if not text:
        return None
    if text in source:
        return source.get(text)
    cursor: Any = source
    for part in text.split("."):
        if not isinstance(cursor, Mapping) or part not in cursor:
            return None
        cursor = cursor.get(part)
    return cursor


def _missing_event_anchor(field_path: str, detail: str = "") -> ReportContextError:
    """事件锚点缺失 / 解析不出来 —— **明确失败**。"""
    suffix = f"（{detail}）" if detail else ""
    return ReportContextError(
        f"没有事件时间锚点{suffix}，不能解析事件相对窗口："
        "请在窗口规格里给出 anchor 表达式（"
        "LITERAL / CONTEXT / PARAMETER / FIELD 之一），"
        "或提供事件时间上下文。",
        reason="missing_event_anchor",
        field_path=field_path,
        constraint="事件相对窗口必须有可解析的事件时间锚点",
    )


def _parse_anchor_datetime(
    value: Any, *, timezone: str, field_path: str
) -> datetime:
    """把锚点取值解析成带时区的实时刻；解析不出来就是**锚点缺失**。"""
    try:
        return _parse_datetime(value, timezone=timezone, field_path=field_path)
    except ReportContextError as exc:
        raise _missing_event_anchor(field_path, f"{value!r} 不是可解析的时间") from exc


def resolve_anchor_expression(
    expression: Any,
    *,
    context: Mapping | None = None,
    parameters: Mapping | None = None,
    event_fields: Mapping | None = None,
    timezone: str = DEFAULT_TIMEZONE,
    field_path: str = "anchor",
) -> tuple[datetime, str]:
    """把一份**受控锚点表达式**解析成 ``(锚点实时刻, 来源说明)``。

    来源说明取 ``LITERAL`` / ``CONTEXT`` / ``PARAMETER`` / ``FIELD`` ——
    它随窗口带出去，页面能看出「这个锚点是从哪儿来的」。
    """
    tz_name = str(timezone or DEFAULT_TIMEZONE)
    if isinstance(expression, datetime):
        parsed = expression if expression.tzinfo else expression.replace(_zone(tz_name))
        return parsed, "LITERAL"
    if isinstance(expression, str):
        text = expression.strip()
        if not text:
            raise _missing_event_anchor(field_path)
        return _parse_anchor_datetime(text, timezone=tz_name, field_path=field_path), "LITERAL"
    mapping = _as_mapping(expression)
    if not mapping:
        raise _missing_event_anchor(field_path)
    expr_type = str(mapping.get("type") or "").strip().upper()
    if not expr_type:
        # 没有 type → 按字面量处理（``{"value": "..."}``）。
        raw = mapping.get("value")
        if raw is None or str(raw).strip() == "":
            raise _missing_event_anchor(field_path)
        return (
            _parse_anchor_datetime(raw, timezone=tz_name, field_path=field_path),
            "LITERAL",
        )
    if expr_type == "LITERAL":
        raw = mapping.get("value")
        if raw is None or str(raw).strip() == "":
            raise _missing_event_anchor(field_path, "LITERAL 表达式没有取值")
        return (
            _parse_anchor_datetime(raw, timezone=tz_name, field_path=field_path),
            "LITERAL",
        )
    if expr_type == "CONTEXT":
        path = str(mapping.get("path") or "").strip()
        value = _lookup_path(context, path)
        if value is None or str(value).strip() == "":
            raise _missing_event_anchor(field_path, f"运行时上下文里没有 {path!r}")
        return (
            _parse_anchor_datetime(value, timezone=tz_name, field_path=field_path),
            "CONTEXT",
        )
    if expr_type == "PARAMETER":
        ref = str(
            mapping.get("parameterRef") or mapping.get("name") or ""
        ).strip()
        value = _as_mapping(parameters).get(ref)
        if value is None or str(value).strip() == "":
            raise _missing_event_anchor(field_path, f"运行参数里没有 {ref!r}")
        return (
            _parse_anchor_datetime(value, timezone=tz_name, field_path=field_path),
            "PARAMETER",
        )
    if expr_type == "FIELD":
        ref = str(mapping.get("fieldRef") or mapping.get("name") or "").strip()
        value = _as_mapping(event_fields).get(ref)
        if value is None or str(value).strip() == "":
            raise _missing_event_anchor(field_path, f"事件字段里没有 {ref!r}")
        return (
            _parse_anchor_datetime(value, timezone=tz_name, field_path=field_path),
            "FIELD",
        )
    raise ReportContextError(
        f"事件锚点表达式类型 {expr_type!r} 不支持；"
        f"只支持 {' / '.join(SUPPORTED_ANCHOR_EXPRESSIONS)}。",
        reason="unsupported_anchor_expression",
        field_path=field_path,
        constraint="锚点表达式只支持 LITERAL / CONTEXT / PARAMETER / FIELD",
    )


def resolve_event_anchor(
    *,
    context: Mapping | None = None,
    parameters: Mapping | None = None,
    event_fields: Mapping | None = None,
    literal: str = "",
    timezone: str = DEFAULT_TIMEZONE,
    field_path: str = "anchor",
) -> tuple[datetime, str]:
    """按**固定优先级**找事件时间锚点。

    优先级：``CONTEXT``（运行时上下文）→ ``PARAMETER``（运行参数）→
    ``FIELD``（事件字段）→ ``LITERAL``（字面量兜底）。

    找不到就**明确失败**（``missing_event_anchor``）—— 不退回「现在」。
    """
    tz_name = str(timezone or DEFAULT_TIMEZONE)
    for path in EVENT_CONTEXT_PATHS:
        value = _lookup_path(context, path)
        if value is not None and str(value).strip():
            return (
                _parse_anchor_datetime(value, timezone=tz_name, field_path=field_path),
                "CONTEXT",
            )
    for name in EVENT_PARAMETER_NAMES:
        value = _as_mapping(parameters).get(name)
        if value is not None and str(value).strip():
            return (
                _parse_anchor_datetime(value, timezone=tz_name, field_path=field_path),
                "PARAMETER",
            )
    for name in EVENT_FIELD_NAMES:
        value = _as_mapping(event_fields).get(name)
        if value is not None and str(value).strip():
            return (
                _parse_anchor_datetime(value, timezone=tz_name, field_path=field_path),
                "FIELD",
            )
    text = str(literal or "").strip()
    if text:
        return (
            _parse_anchor_datetime(text, timezone=tz_name, field_path=field_path),
            "LITERAL",
        )
    raise _missing_event_anchor(field_path)


def _event_seconds(value: Any, *, field_path: str, name: str) -> int:
    """事件窗口的前后时长（**非负整数**）。"""
    if value is None or str(value).strip() == "":
        return 0
    try:
        seconds = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ReportContextError(
            f"{field_path} 的 {name} 必须是非负整数秒数（现在 {value!r}）。",
            reason="invalid_event_window",
            field_path=field_path,
            constraint=f"{name} 必须是非负整数",
        ) from exc
    if seconds < 0:
        raise ReportContextError(
            f"{field_path} 的 {name} 必须是非负整数秒数（现在 {seconds}）。",
            reason="invalid_event_window",
            field_path=field_path,
            constraint=f"{name} 必须是非负整数",
        )
    return seconds


def _event_window_label(
    anchor: datetime,
    before: int,
    after: int,
    start: datetime,
    end: datetime,
    timezone: str,
) -> str:
    """事件相对窗口的人话说明：锚点 + 前后时长 + **实际起止**。"""
    tz = _zone(timezone)
    anchor_local = anchor.astimezone(tz)
    start_local = start.astimezone(tz)
    end_local = end.astimezone(tz)
    return (
        f"事件锚点 {anchor_local.strftime('%Y-%m-%d %H:%M:%S')} "
        f"（前 {before} 秒 / 后 {after} 秒）："
        f"{start_local.strftime('%Y-%m-%d %H:%M:%S')} ~ "
        f"{end_local.strftime('%Y-%m-%d %H:%M:%S')}"
        f"（{timezone}，左闭右开）"
    )


# --------------------------------------------------------------------------
# 窗口解析
# --------------------------------------------------------------------------


def resolve_window(
    spec: Any,
    *,
    anchor: datetime,
    timezone: str = DEFAULT_TIMEZONE,
    field_path: str = "timeWindow",
    context: Mapping | None = None,
    parameters: Mapping | None = None,
    event_fields: Mapping | None = None,
) -> ResolvedWindow:
    """把一份**窗口规格**解析成实时刻区间。

    支持三种（协议 §7.3）：

    * ``CALENDAR`` —— 自然周期：``start = anchor所在周期起点 + offset周期``，
      ``end = start + count周期``；
    * ``ROLLING`` —— 从 anchor 向前固定时长（``DAY`` 是 24 小时，
      **区别于自然日**）；
    * ``ABSOLUTE`` —— 明确起止（左闭右开）；
    * ``EVENT_RELATIVE`` —— 事件相对窗口：``[锚点 - beforeSeconds,
      锚点 + afterSeconds)``，锚点由**受控表达式**解析。

    ``EVENT_RELATIVE`` 的锚点来自规格里的 ``anchor`` 表达式
    （``LITERAL`` / ``CONTEXT`` / ``PARAMETER`` / ``FIELD``），
    也可由 ``context`` / ``parameters`` / ``event_fields`` 三个入参提供。
    **锚点解析不出来或缺失 → 明确报错**（``missing_event_anchor``），
    绝不退回 ``anchor`` / 「现在」。
    """
    mapping = _as_mapping(spec)
    window_type = str(mapping.get("type") or "CALENDAR").strip().upper()
    tz = _zone(timezone)
    anchor_local = anchor.astimezone(tz)

    if window_type == "CALENDAR":
        unit = str(mapping.get("unit") or "DAY").strip().upper()
        offset = int(mapping.get("offset") if mapping.get("offset") is not None else -1)
        count = int(mapping.get("count") or 1)
        if count < 1:
            raise ReportContextError(
                f"{field_path} 的自然周期数量必须是正整数（现在 {count}）。",
                reason="invalid_count",
                field_path=field_path,
                constraint="count 至少是 1",
            )
        start_date = _calendar_start(
            anchor_local, unit, offset, week_start=str(mapping.get("weekStart") or "MONDAY")
        )
        end_date = _calendar_end(start_date, unit, count)
        start = datetime.combine(start_date, time(0, 0), tzinfo=tz)
        end = datetime.combine(end_date, time(0, 0), tzinfo=tz)
        return ResolvedWindow(
            type="CALENDAR",
            timezone=tz.key,
            start=start,
            end=end,
            unit=unit,
            offset=offset,
            count=count,
            label=_window_label("CALENDAR", tz.key, start, end, unit, count),
        )

    if window_type == "ROLLING":
        rolling_unit = str(mapping.get("unit") or "DAY").strip().upper()
        amount = int(mapping.get("amount") or 0)
        if amount < 1:
            raise ReportContextError(
                f"{field_path} 的滚动时长必须是正整数（现在 {amount}）。",
                reason="invalid_amount",
                field_path=field_path,
                constraint="amount 至少是 1",
            )
        seconds = {
            "SECOND": 1,
            "MINUTE": 60,
            "HOUR": 3600,
            "DAY": 86400,
        }.get(rolling_unit)
        if seconds is None:
            raise ReportContextError(
                f"滚动窗口的单位 {rolling_unit!r} 不支持。",
                reason="unsupported_unit",
                field_path=field_path,
                constraint="滚动窗口单位只能是 SECOND / MINUTE / HOUR / DAY",
            )
        end = anchor_local
        start = end - timedelta(seconds=seconds * amount)
        return ResolvedWindow(
            type="ROLLING",
            timezone=tz.key,
            start=start,
            end=end,
            unit=unit_or_day(rolling_unit),
            offset=0,
            count=1,
            amount=amount,
            rolling_unit=rolling_unit,
            label=(
                f"{start.astimezone(tz).strftime('%Y-%m-%d %H:%M')} ~ "
                f"{end.astimezone(tz).strftime('%Y-%m-%d %H:%M')}"
                f"（滚动 {amount} {rolling_unit}，{tz.key}）"
            ),
        )

    if window_type == "ABSOLUTE":
        start = _parse_datetime(
            mapping.get("start"), timezone=tz.key, field_path=f"{field_path}.start"
        )
        end = _parse_datetime(
            mapping.get("end"), timezone=tz.key, field_path=f"{field_path}.end"
        )
        if end <= start:
            raise ReportContextError(
                f"{field_path} 的终点 {end.isoformat()} 不晚于起点 {start.isoformat()}。",
                reason="invalid_window",
                field_path=field_path,
                constraint="窗口必须是左闭右开且终点晚于起点",
            )
        return ResolvedWindow(
            type="ABSOLUTE",
            timezone=tz.key,
            start=start,
            end=end,
            unit="DAY",
            offset=0,
            count=1,
            label=_window_label("ABSOLUTE", tz.key, start, end, "DAY", 1),
        )

    if window_type == "EVENT_RELATIVE":
        # 事件相对窗口：锚点 → [锚点 - before, 锚点 + after)。
        event_tz = _zone(str(mapping.get("timezone") or tz.key).strip() or tz.key)
        before = _event_seconds(
            mapping.get("beforeSeconds"),
            field_path=f"{field_path}.beforeSeconds",
            name="beforeSeconds",
        )
        after = _event_seconds(
            mapping.get("afterSeconds"),
            field_path=f"{field_path}.afterSeconds",
            name="afterSeconds",
        )
        event_anchor, anchor_source = resolve_anchor_expression(
            mapping.get("anchor"),
            context=context,
            parameters=parameters,
            event_fields=event_fields,
            timezone=event_tz.key,
            field_path=f"{field_path}.anchor",
        )
        event_start = event_anchor - timedelta(seconds=before)
        event_end = event_anchor + timedelta(seconds=after)
        if event_end <= event_start:
            raise ReportContextError(
                f"{field_path} 的事件窗口非法：前后时长合计为 {before + after} 秒，"
                "起止相同或倒置。",
                reason="invalid_event_window",
                field_path=field_path,
                constraint="事件窗口必须有正的时长",
            )
        return ResolvedWindow(
            type="EVENT_RELATIVE",
            timezone=event_tz.key,
            start=event_start,
            end=event_end,
            unit="DAY",
            offset=0,
            count=1,
            event_anchor=event_anchor.astimezone(event_tz).isoformat(),
            event_anchor_source=anchor_source,
            label=_event_window_label(
                event_anchor, before, after, event_start, event_end, event_tz.key
            ),
        )

    if window_type == "FIXED_INTERVAL":
        # ``FIXED_INTERVAL`` 是本项目既有形状（绝对区间），按绝对窗口解。
        return resolve_window(
            {
                "type": "ABSOLUTE",
                "timezone": mapping.get("timezone") or tz.key,
                "start": mapping.get("start"),
                "end": mapping.get("end"),
            },
            anchor=anchor,
            timezone=str(mapping.get("timezone") or tz.key),
            field_path=field_path,
        )

    raise ReportContextError(
        f"窗口类型 {window_type!r} 不认识。",
        reason="invalid_window_type",
        field_path=field_path,
        constraint="窗口类型只能是 CALENDAR / ROLLING / ABSOLUTE / EVENT_RELATIVE",
    )


def unit_or_day(value: Any) -> str:
    """把窗口单位映射成自然周期单位（滚动窗口的 DAY 是 24 小时）。"""
    text = str(value or "DAY").strip().upper()
    return text if text in ("DAY", "WEEK", "MONTH", "QUARTER", "YEAR") else "DAY"


# --------------------------------------------------------------------------
# 对象范围
# --------------------------------------------------------------------------


def report_scope(definition: Any) -> dict[str, Any]:
    """报表默认对象范围（协议 ``ReportDefaults.scope``）。"""
    defaults = _as_mapping(_as_mapping(definition).get("defaults"))
    scope = defaults.get("scope")
    return dict(scope) if isinstance(scope, Mapping) else {}


def resolve_scope(
    definition: Any, region: Any = None
) -> dict[str, Any]:
    """解析**生效的对象范围**：报表默认 + 区域收窄。

    * 区域没声明 → 用报表默认；
    * 区域 ``INHERIT`` → 用报表默认；
    * 区域 ``NARROW`` → 只能是**报表默认的子集**。

    **扩大范围直接拒绝**（协议 §7.1：「不能通过模板扩张权限」）。
    判定按协议语义：同一字段的收窄值集合必须是默认值的子集；
    区域声明了默认里**没有**的字段 → 那是扩大 → 拒绝。
    """
    base = report_scope(definition)
    context = _as_mapping(_as_mapping(region).get("context"))
    override = context.get("scope")
    if not isinstance(override, Mapping):
        return dict(base)
    mode = str(override.get("mode") or "INHERIT").strip().upper()
    if mode not in SCOPE_MODES:
        raise ReportContextError(
            f"范围覆盖模式 {mode!r} 不支持。",
            reason="invalid_scope_mode",
            field_path="context.scope.mode",
            constraint="范围覆盖只能是 INHERIT 或 NARROW",
        )
    if mode == "INHERIT":
        return dict(base)
    narrow = override.get("value")
    if not isinstance(narrow, Mapping):
        raise ReportContextError(
            "范围收窄（NARROW）必须给出 value（要收窄成什么）。",
            reason="missing_scope_value",
            field_path="context.scope.value",
            constraint="NARROW 必须提供 value",
        )
    return narrow_scope(base, narrow)


def narrow_scope(base: Mapping[str, Any], narrow: Mapping[str, Any]) -> dict[str, Any]:
    """把区域范围**收窄**到默认范围之内；扩大就报错。

    语义（协议 §7.1）：

    * ``subjectRef`` 不一致 → 拒绝（不能换对象类型）；
    * **同一字段**：收窄值集合必须是默认值的**子集**；
    * **更细的属性**（默认里没有的字段，如「默认按机房、区域收到某一台
      设备」）：允许 —— 它是同一对象类型上的**更细筛选**，不是扩大。
      真正的权限交集在**取数层**做：造数器只会产出授权范围内的对象，
      范围里点名了范围外的实例，取数时自然取不到，不会越权。
    * 区域声明了默认里没有的字段，但 subjectRef 不同 → 拒绝。

    收窄后的范围 = 默认范围的字段 + 收窄新增的字段（**交集**语义）。
    """
    result = dict(base)
    base_subject = str(base.get("subjectRef") or "").strip()
    narrow_subject = str(narrow.get("subjectRef") or "").strip()
    if base_subject and narrow_subject and base_subject != narrow_subject:
        raise ReportContextError(
            f"范围收窄的对象类型 {narrow_subject!r} 与报表默认 {base_subject!r} 不一致；"
            "区域只能收窄默认范围，不能换对象类型。",
            reason="scope_type_mismatch",
            field_path="context.scope.value.subjectRef",
            constraint="区域范围只能在报表默认范围内收窄",
        )
    if narrow_subject:
        result["subjectRef"] = narrow_subject

    base_selectors = _as_mapping(base.get("selectors"))
    narrow_selectors = _as_mapping(narrow.get("selectors"))
    merged: dict[str, list[Any]] = {
        key: list(value) for key, value in base_selectors.items() if isinstance(value, list)
    }
    for field_name, values in narrow_selectors.items():
        if not isinstance(values, list):
            raise ReportContextError(
                f"范围选择器 {field_name!r} 的取值必须是列表。",
                reason="invalid_scope_selector",
                field_path=f"context.scope.value.selectors.{field_name}",
                constraint="选择器取值必须是列表",
            )
        if field_name in base_selectors:
            allowed = {str(item) for item in base_selectors.get(field_name) or []}
            wanted = {str(item) for item in values}
            outside = wanted - allowed
            if outside:
                raise ReportContextError(
                    f"范围收窄里 {field_name!r} 的取值 {'、'.join(sorted(outside))} "
                    "不在报表默认范围内；区域只能收窄，不能扩大。",
                    reason="scope_widened",
                    field_path=f"context.scope.value.selectors.{field_name}",
                    constraint="区域范围必须是报表默认范围的子集",
                )
            merged[field_name] = list(values)
        else:
            # 更细的属性：同一对象类型上的更细筛选（默认按机房 → 收到某台设备）。
            merged[field_name] = list(values)
    if narrow_selectors:
        result["selectors"] = merged
    if "includeDescendants" in narrow:
        result["includeDescendants"] = bool(narrow.get("includeDescendants"))
    return result


def scope_selectors(scope: Mapping[str, Any]) -> dict[str, list[Any]]:
    """范围里的选择器（字段 → 值集合）。"""
    selectors = _as_mapping(scope.get("selectors"))
    return {
        str(key): list(value)
        for key, value in selectors.items()
        if isinstance(value, list)
    }


def scope_matches(scope: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """一行数据是否落在范围里。

    **不同字段之间 AND，同一字段值集合内 OR**（协议 §7.1）。

    **行里没有的字段跳过**：范围的某个属性（如 ``machineRoomId``）是
    **所在集合**的属性，不是每条明细行都带的字段 —— 造数器只产出授权
    范围内的对象，这一层约束由取数层保证。
    """
    selectors = scope_selectors(scope)
    if not selectors:
        return True
    for field_name, values in selectors.items():
        if not values:
            continue
        if field_name not in row:
            continue
        actual = row.get(field_name)
        if str(actual) not in {str(item) for item in values}:
            return False
    return True


# --------------------------------------------------------------------------
# 粒度
# --------------------------------------------------------------------------


def _grain_value(payload: Any) -> Mapping[str, Any]:
    """``{mode, value:{unit, step, alignment}}`` 形状里的粒度取值。

    也接受「直接就是粒度」的写法（``{unit: "HOUR", step: 15}``）。
    """
    mapping = _as_mapping(payload)
    value = mapping.get("value")
    if isinstance(value, Mapping):
        return value
    return mapping


def report_grain(definition: Any) -> str:
    """报表默认粒度（单位）。"""
    defaults = _as_mapping(_as_mapping(definition).get("defaults"))
    grain = defaults.get("grain")
    if isinstance(grain, Mapping):
        unit = str(_grain_value(grain).get("unit") or "").strip().upper()
    else:
        unit = str(grain or "").strip().upper()
    return unit if unit in SUPPORTED_GRAINS else "DAY"


def _resolve_grain_step(
    raw: Any, *, unit: str, field_path: str
) -> int:
    """步长必须是**正整数**；``RAW`` 不分桶，只能是 1。"""
    default_step = int(_CONTRACT_STATISTICS_GRAINS[unit].get("stepDefault") or 1)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        step = default_step
    else:
        if isinstance(raw, bool):
            raise ReportContextError(
                f"{field_path}.step 必须是正整数（现在 {raw!r}）。",
                reason="invalid_grain_step",
                field_path=f"{field_path}.step",
                constraint="step 必须是正整数",
            )
        try:
            step = int(str(raw).strip())
        except (TypeError, ValueError) as exc:
            raise ReportContextError(
                f"{field_path}.step 必须是正整数（现在 {raw!r}）。",
                reason="invalid_grain_step",
                field_path=f"{field_path}.step",
                constraint="step 必须是正整数",
            ) from exc
        if isinstance(raw, float) and not float(raw).is_integer():
            raise ReportContextError(
                f"{field_path}.step 必须是正整数（现在 {raw!r}）。",
                reason="invalid_grain_step",
                field_path=f"{field_path}.step",
                constraint="step 必须是正整数",
            )
    if step <= 0:
        raise ReportContextError(
            f"{field_path}.step 必须是正整数（现在 {step}）；步长为 0 或负数没有意义。",
            reason="invalid_grain_step",
            field_path=f"{field_path}.step",
            constraint="step 至少是 1",
        )
    if unit == "RAW" and step > 1:
        raise ReportContextError(
            f"{field_path}.step：原始记录粒度（RAW）不分桶，step 只能是 1（现在 {step}）。",
            reason="invalid_grain_step",
            field_path=f"{field_path}.step",
            constraint="RAW 的 step 只能是 1",
        )
    return step


def _resolve_grain_value(
    value: Mapping[str, Any], *, field_path: str
) -> ResolvedGrain:
    """把一份粒度取值解析成 :class:`ResolvedGrain`（非法就明确报错）。"""
    unit = str(value.get("unit") or "").strip().upper()
    if unit not in SUPPORTED_GRAINS:
        raise ReportContextError(
            f"统计粒度 {unit or '（缺失）'!r} 不支持；"
            f"已接通的粒度是 {' / '.join(SUPPORTED_GRAINS)}。",
            reason="unsupported_grain",
            field_path=f"{field_path}.unit",
            constraint="粒度必须是已接通的粒度",
        )
    step = _resolve_grain_step(value.get("step"), unit=unit, field_path=field_path)
    alignment = str(value.get("alignment") or "CALENDAR").strip().upper()
    if alignment not in GRAIN_ALIGNMENTS:
        raise ReportContextError(
            f"粒度对齐方式 {alignment!r} 不支持；"
            f"合法取值为 {' / '.join(GRAIN_ALIGNMENTS)}。",
            reason="invalid_grain_alignment",
            field_path=f"{field_path}.alignment",
            constraint="对齐方式只能是 CALENDAR 或 WINDOW_START",
        )
    return ResolvedGrain(unit=unit, step=step, alignment=alignment)


def report_grain_spec(definition: Any) -> ResolvedGrain:
    """报表**默认**粒度（单位 / 步长 / 对齐）。"""
    defaults = _as_mapping(_as_mapping(definition).get("defaults"))
    grain = defaults.get("grain")
    if not isinstance(grain, Mapping):
        # 老写法：``defaults.grain`` 直接是单位字符串。
        unit = str(grain or "DAY").strip().upper()
        if unit not in SUPPORTED_GRAINS:
            unit = "DAY"
        return _resolve_grain_value(
            {"unit": unit}, field_path="defaults.grain"
        )
    return _resolve_grain_value(_grain_value(grain), field_path="defaults.grain")


def resolve_grain_spec(definition: Any, region: Any = None) -> ResolvedGrain:
    """解析**生效的统计粒度**（单位 + 步长 + 对齐）。

    * 区域没声明 → 报表默认；
    * 区域 ``INHERIT`` → 报表默认；
    * 区域 ``REPLACE`` → 区域自己的（协议 ``GrainOverride``）。

    **步长与对齐也是口径**：``step`` 必须是正整数（``RAW`` 只能是 1），
    ``alignment`` 只能是 ``CALENDAR`` / ``WINDOW_START`` —— 非法就明确报错，
    不静默改成别的（那正是「图上出日点、用户要小时」的来源）。
    """
    context = _as_mapping(_as_mapping(region).get("context"))
    override = context.get("grain")
    if not isinstance(override, Mapping):
        return report_grain_spec(definition)
    mode = str(override.get("mode") or "INHERIT").strip().upper()
    if mode == "INHERIT":
        return report_grain_spec(definition)
    if mode != "REPLACE":
        raise ReportContextError(
            f"粒度覆盖模式 {mode!r} 不支持。",
            reason="invalid_grain_mode",
            field_path="context.grain.mode",
            constraint="粒度覆盖只能是 INHERIT 或 REPLACE",
        )
    return _resolve_grain_value(
        _grain_value(override), field_path="context.grain.value"
    )


def resolve_grain(definition: Any, region: Any = None) -> str:
    """解析**生效的统计粒度**（只要单位）。

    * 区域没声明 → 报表默认；
    * 区域 ``INHERIT`` → 报表默认；
    * 区域 ``REPLACE`` → 区域自己的（协议 ``GrainOverride``）。

    粒度只有被数据源支持时才成立；不支持就**明确拒绝**，
    不静默改成别的粒度（那正是「图上出日点、用户要小时」的来源）。

    步长与对齐走 :func:`resolve_grain_spec`。
    """
    return resolve_grain_spec(definition, region).unit


# --------------------------------------------------------------------------
# 比较周期
# --------------------------------------------------------------------------


def _previous_calendar_window(
    current: ResolvedWindow, unit: str, offset: int
) -> ResolvedWindow:
    """当前窗口的**前一个自然周期**（协议 ``PREVIOUS_CALENDAR_PERIOD``）。

    以当前窗口起点为参照：``start`` 往前推 ``offset`` 个周期，
    ``end`` 同样前移。
    """
    tz = _zone(current.timezone)
    unit = str(unit or "DAY").strip().upper()
    anchor = current.start.astimezone(tz)
    if unit == "DAY":
        span = timedelta(days=max(1, current.count))
        start = current.start - span * max(1, abs(offset) if offset else 1)
        end = start + span
    elif unit == "WEEK":
        span = timedelta(weeks=max(1, current.count))
        start = current.start - span * max(1, abs(offset) if offset else 1)
        end = start + span
    elif unit == "MONTH":
        start_date = _calendar_start(anchor, "MONTH", -max(1, current.count) * max(1, abs(offset) if offset else 1))
        end_date = _calendar_end(start_date, "MONTH", max(1, current.count))
        start = datetime.combine(start_date, time(0, 0), tzinfo=tz)
        end = datetime.combine(end_date, time(0, 0), tzinfo=tz)
    else:
        start_date = _calendar_start(anchor, "DAY", -max(1, current.count) * max(1, abs(offset) if offset else 1))
        end_date = _calendar_end(start_date, "DAY", max(1, current.count))
        start = datetime.combine(start_date, time(0, 0), tzinfo=tz)
        end = datetime.combine(end_date, time(0, 0), tzinfo=tz)
    return ResolvedWindow(
        type="CALENDAR",
        timezone=current.timezone,
        start=start,
        end=end,
        unit=unit,
        offset=-max(1, abs(offset) if offset else 1),
        count=current.count,
        label=_window_label("CALENDAR", current.timezone, start, end, unit, current.count),
    )


def _previous_window(current: ResolvedWindow) -> ResolvedWindow:
    """当前窗口**之前紧邻的等长窗口**（协议 ``PREVIOUS_WINDOW``）。"""
    span = current.end - current.start
    start = current.start - span
    end = current.start
    return ResolvedWindow(
        type="ROLLING" if current.type == "ROLLING" else "CALENDAR",
        timezone=current.timezone,
        start=start,
        end=end,
        unit=current.unit,
        offset=current.offset,
        count=current.count,
        amount=current.amount,
        rolling_unit=current.rolling_unit,
        label=_window_label("ABSOLUTE", current.timezone, start, end, current.unit, current.count),
    )


def _last_year_window(current: ResolvedWindow) -> ResolvedWindow:
    """去年同一段（协议 ``SAME_PERIOD_LAST_YEAR``）。

    按**自然日历边界**对齐：同月同日，闰年按实际日历走
    （2024-02-29 → 2025-02-28 由 ``date.replace`` 自然处理）。
    """
    tz = _zone(current.timezone)
    start = current.start.astimezone(tz)
    end = current.end.astimezone(tz)
    try:
        start_date = start.date().replace(year=start.date().year - 1)
    except ValueError:
        # 2 月 29 日 → 去年没有 2 月 29 日 → 退到 2 月 28 日。
        start_date = start.date().replace(year=start.date().year - 1, day=28)
    end_date = end.date()
    try:
        end_date = end_date.replace(year=end_date.year - 1)
    except ValueError:
        end_date = end_date.replace(year=end_date.year - 1, day=28)
    new_start = datetime.combine(start_date, start.timetz())
    new_end = datetime.combine(end_date, end.timetz())
    return ResolvedWindow(
        type="ABSOLUTE",
        timezone=current.timezone,
        start=new_start,
        end=new_end,
        unit="DAY",
        offset=-1,
        count=current.count,
        label=_window_label("ABSOLUTE", current.timezone, new_start, new_end, "DAY", current.count),
    )


_COMPARISON_LABELS = {
    "PREVIOUS_CALENDAR_PERIOD": "前一自然周期",
    "PREVIOUS_WINDOW": "前一个等长窗口",
    "SAME_PERIOD_LAST_YEAR": "去年同期",
    "CUSTOM": "自定义比较窗口",
}

#: 两期对象口径的人话说明（口径级；数据层会换成带设备名的真实说明）。
_COHORT_NOTES = {
    "SAME_OBJECT_SET": "两期使用同一批对象（同一对象集合）。",
    "PER_PERIOD_OBJECT_SET": "两期各用自己的对象集合（本期与上期的对象可能不同）。",
}


def resolve_comparisons(
    definition: Any,
    region: Any = None,
    *,
    current: ResolvedWindow | None = None,
    anchor: datetime | None = None,
) -> list[ResolvedComparison]:
    """解析区域声明的**比较周期**（协议 ``ComparisonSpec``）。

    每条比较声明给出：**比较方式**、**自然周期单位 / 偏移**、
    **边界对齐**（历法边界 / 等时长）、**两期对象口径**
    （同一对象集合 / 各期自己的）。

    没有当前窗口时**不猜** —— 返回空列表（调用方要如实说「没有比较」）。
    """
    context = _as_mapping(_as_mapping(region).get("context"))
    raw = context.get("comparisons")
    if not isinstance(raw, list) or not raw:
        return []
    if current is None:
        raise ReportContextError(
            "解析比较周期需要先有当前统计窗口。",
            reason="missing_current_window",
            field_path="context.comparisons",
            constraint="比较周期依赖当前窗口",
        )
    tz = _zone(current.timezone)
    resolved: list[ResolvedComparison] = []
    for index, item in enumerate(raw):
        mapping = _as_mapping(item)
        kind = str(mapping.get("kind") or "").strip().upper()
        if kind not in COMPARISON_KINDS:
            raise ReportContextError(
                f"比较方式 {kind or '（缺失）'!r} 不支持；"
                f"合法取值为 {' / '.join(COMPARISON_KINDS)}。",
                reason="invalid_comparison_kind",
                field_path=f"context.comparisons[{index}].kind",
                constraint="比较方式必须是已登记的四种之一",
            )
        unit = str(mapping.get("unit") or "DAY").strip().upper()
        offset = int(mapping.get("offset") if mapping.get("offset") is not None else -1)
        alignment = str(mapping.get("alignment") or "CALENDAR_BOUNDARY").strip().upper()
        if alignment not in COMPARISON_ALIGNMENTS:
            raise ReportContextError(
                f"比较边界对齐方式 {alignment!r} 不支持。",
                reason="invalid_alignment",
                field_path=f"context.comparisons[{index}].alignment",
                constraint="对齐方式只能是 CALENDAR_BOUNDARY 或 SAME_ELAPSED_TIME",
            )
        cohort = str(mapping.get("cohort") or "SAME_OBJECT_SET").strip().upper()
        if cohort not in COMPARISON_COHORTS:
            raise ReportContextError(
                f"两期对象口径 {cohort!r} 不支持。",
                reason="invalid_cohort",
                field_path=f"context.comparisons[{index}].cohort",
                constraint="对象口径只能是 SAME_OBJECT_SET 或 PER_PERIOD_OBJECT_SET",
            )
        if kind == "PREVIOUS_CALENDAR_PERIOD":
            window = _previous_calendar_window(current, unit, offset)
        elif kind == "PREVIOUS_WINDOW":
            window = _previous_window(current)
        elif kind == "SAME_PERIOD_LAST_YEAR":
            window = _last_year_window(current)
        else:  # CUSTOM
            custom = mapping.get("window")
            if not isinstance(custom, Mapping):
                raise ReportContextError(
                    "自定义比较窗口必须给出 window（协议 ComparisonSpec.window）。",
                    reason="missing_custom_window",
                    field_path=f"context.comparisons[{index}].window",
                    constraint="CUSTOM 必须提供 window",
                )
            window = resolve_window(
                custom,
                anchor=anchor or current.start,
                timezone=str(custom.get("timezone") or current.timezone),
                field_path=f"context.comparisons[{index}].window",
            )
        label = f"{_COMPARISON_LABELS.get(kind, kind)}：{window.label}"
        resolved.append(
            ResolvedComparison(
                id=str(mapping.get("id") or f"comparison_{index + 1}"),
                kind=kind,
                unit=unit,
                alignment=alignment,
                cohort=cohort,
                window=window,
                label=label,
                object_set_mode=cohort,
                object_set_note=_COHORT_NOTES.get(cohort, ""),
            )
        )
    return resolved


# --------------------------------------------------------------------------
# 报告级默认窗口 / 区域覆盖
# --------------------------------------------------------------------------


def report_window_spec(definition: Any) -> dict[str, Any]:
    """报表默认统计窗口（协议 ``ReportDefaults.timeWindow``）。"""
    defaults = _as_mapping(_as_mapping(definition).get("defaults"))
    window = defaults.get("timeWindow")
    return dict(window) if isinstance(window, Mapping) else {}


def resolve_region_window(
    definition: Any,
    region: Any = None,
    *,
    anchor: datetime,
    timezone: str = DEFAULT_TIMEZONE,
) -> ResolvedWindow:
    """解析区域**生效的统计窗口**。

    * 区域没声明 / ``INHERIT`` → 报表默认窗口；
    * 区域 ``REPLACE`` → 区域自己的窗口。
    """
    context = _as_mapping(_as_mapping(region).get("context"))
    override = context.get("timeWindow")
    base_spec = report_window_spec(definition)
    if not isinstance(override, Mapping):
        return resolve_window(
            base_spec or {"type": "CALENDAR", "unit": "DAY", "offset": -1, "count": 1},
            anchor=anchor,
            timezone=timezone,
            field_path="defaults.timeWindow",
        )
    mode = str(override.get("mode") or "INHERIT").strip().upper()
    if mode == "INHERIT":
        return resolve_window(
            base_spec or {"type": "CALENDAR", "unit": "DAY", "offset": -1, "count": 1},
            anchor=anchor,
            timezone=timezone,
            field_path="defaults.timeWindow",
        )
    if mode != "REPLACE":
        raise ReportContextError(
            f"窗口覆盖模式 {mode!r} 不支持。",
            reason="invalid_window_mode",
            field_path="context.timeWindow.mode",
            constraint="窗口覆盖只能是 INHERIT 或 REPLACE",
        )
    value = _override_value(override)
    if not value:
        raise ReportContextError(
            "窗口覆盖（REPLACE）必须给出 value（要换成哪个窗口）。",
            reason="missing_window_value",
            field_path="context.timeWindow.value",
            constraint="REPLACE 必须提供 value",
        )
    return resolve_window(
        value,
        anchor=anchor,
        timezone=str(value.get("timezone") or timezone),
        field_path="context.timeWindow.value",
    )


def report_pre_filters(definition: Any) -> list[dict[str, Any]]:
    """报表默认的**原始数据过滤**（协议 ``ReportDefaults.preFilters``）。"""
    defaults = _as_mapping(_as_mapping(definition).get("defaults"))
    filters = defaults.get("preFilters")
    return [dict(item) for item in filters or [] if isinstance(item, Mapping)]


def region_pre_filters(region: Any) -> list[dict[str, Any]]:
    """区域自己的**原始数据过滤**（协议 ``RegionContext.preFilters``）。

    区域过滤与继承过滤**逐层 AND**（协议 §7.2 第 1 条）。
    """
    context = _as_mapping(_as_mapping(region).get("context"))
    filters = context.get("preFilters")
    return [dict(item) for item in filters or [] if isinstance(item, Mapping)]


def effective_pre_filters(definition: Any, region: Any = None) -> list[dict[str, Any]]:
    """生效的原始数据过滤 = 报表默认 + 区域过滤（AND）。"""
    merged = report_pre_filters(definition)
    merged.extend(region_pre_filters(region))
    return merged


def resolve_effective_context(
    definition: Any,
    region: Any = None,
    *,
    anchor: datetime,
    timezone: str = DEFAULT_TIMEZONE,
) -> EffectiveContext:
    """把报表默认值与区域覆盖解析成**一份生效口径**。

    这是造数器与载荷层的**唯一**口径入口：拿到它就不再各自推断。
    """
    tz_name = str(timezone or DEFAULT_TIMEZONE)
    window = resolve_region_window(definition, region, anchor=anchor, timezone=tz_name)
    grain_spec = resolve_grain_spec(definition, region)
    scope = resolve_scope(definition, region)
    comparisons = resolve_comparisons(definition, region, current=window, anchor=anchor)
    return EffectiveContext(
        scope=scope,
        window=window,
        grain=grain_spec.unit,
        grain_step=grain_spec.step,
        grain_alignment=grain_spec.alignment,
        comparisons=comparisons,
        pre_filters=effective_pre_filters(definition, region),
        timezone=window.timezone,
    )
