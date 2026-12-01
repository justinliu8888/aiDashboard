"""模拟业务数据生成器：把一份报表定义按**固定时间窗**渲染成区域数据。

**为什么单独一个模块**
``mock_data_service`` 是既有的**基础数据层**（机房能耗快照：确定性种子、
小时形状、设备排名）。本模块是**生成层**：在基础数据之上，按区域语义
（能耗 / 电费 / PUE / 功率 / 告警 / 机柜状态 / 通用）产出**既有公开预览接口
那种 componentType 数据对象**，让「报表示意」与将来的「报表预览」共用一套渲染逻辑。

**跨工单契约（规格「固定时间与造数」）**

    generate_simulated_data(definition, preview_context) -> {regionId: payload}

- ``preview_context`` 由 05 号票管理：``definitionId`` / ``definitionVersion`` /
  ``timezone`` / ``anchorTime`` / ``windowStart`` / ``windowEnd`` / ``grainUnit`` /
  ``generatorVersion``。
- 时间窗**左闭右开**（``[windowStart, windowEnd)``），按报表时区解析；
  跨午夜用**输入窗口**，不用当前日期。
- 返回**所有非标题区域**的 ``{regionId: payload}``；``payload`` 就是既有公开预览
  接口该 componentType 的数据对象，不是另一套原始快照。
- 结构非法或粒度无法解析 → **明确抛 :class:`SimulatedDataError`**，不返回半份
  成功载荷、不默默空表。
- **不落库、不写文件**，只在内存里出数。

**勾稽（同一对象范围、同一窗口共用一套基础数据）**
卡片总量 = 设备表各行之和 = 能量趋势各桶之和；总电费 = 总耗电 × 单价；
功率趋势按时长积分（积分回总耗电）；PUE 落在 1.2~1.8；告警约 5 条；
机柜状态行数 = 设备数。

**确定性（种子材料）**
规格「按对象、逻辑日期、**区域**与字段组合哈希生成」：种子材料 =
报表级（定义 + 定义版本 + 生成器版本 + 时间窗）+ **区域标识** + 对象 +
逻辑日期 + 字段。区域级噪声（告警行、机柜行、趋势点、通用行、PUE、功率桶、
指标卡示例值）都带区域标识 —— 同一份定义里两个板块的同类指标不撞值。

同比（``yoyPercent``）**例外**：它按**量族**给，不按区域给 ——
同一个量的同比跨区域共享；总电费与总耗电是同一个量族（能耗），必然同一个同比，
否则同一份报表内部自相矛盾。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from collections.abc import Mapping
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.data.machine_room_energy import METRIC_DEVICE_ENERGY, METRIC_TOTAL_ENERGY
from app.schemas.edit_plan import (
    DISPLAY_MODE_PLACEHOLDER_ONLY,
    DISPLAY_MODE_SIMULATED,
)
from app.services.data_source_mode import (
    SOURCE_MODE_KEY,
    SOURCE_MODE_USER_JSON,
    SourceMode,
    source_mode_of_definition,
    source_mode_of_region,
)
from app.services.chart_dimension_service import (
    canonical_field_of,
    is_device_dimension,
)
from app.services.display_binding_service import simulated_field
from app.services.edit_time_resolver import DEFAULT_TIMEZONE
from app.services.parameter_service import ALL_PARAMETER_VALUES, is_all_parameter_value
from app.services.mock_data_service import (
    ROOM_A_DEVICES,
    build_snapshot,
    definition_timezone,
    hash_float,
    resolve_room_name,
    room_id_of_definition,
)
from app.services.report_presentation_service import (
    format_display_value,
    is_repeater as is_repeater_region,
    region_authoritative_format,
)
from app.services import report_component_payload_service
from app.services import extended_chart_payload_service, extended_component_service
from app.services.extended_contract import is_extended_chart_kind as _is_extended_chart_kind
from app.services.extended_contract import GRAIN_ALIGNMENTS as _CONTRACT_GRAIN_ALIGNMENTS
from app.services.extended_contract import STATISTICS_GRAINS
from app.services.simulated_field_semantics import (
    BINDING_KIND_SIMULATED,
    SEMANTIC_KIND_ALARMS,
    SEMANTIC_KIND_CABINET_STATUS,
    SEMANTIC_KIND_COST,
    SEMANTIC_KIND_ENERGY,
    SEMANTIC_KIND_GENERIC,
    SEMANTIC_KIND_POWER,
    SEMANTIC_KIND_PUE,
    VALUE_TYPE_COUNT,
    VALUE_TYPE_COST,
    VALUE_TYPE_CURRENT,
    VALUE_TYPE_DURATION,
    VALUE_TYPE_ENERGY,
    VALUE_TYPE_PERCENT,
    VALUE_TYPE_POWER,
    VALUE_TYPE_TEMPERATURE,
    VALUE_TYPE_VOLTAGE,
    description_of,
    describe_simulated_metric,
    metric_family_seed_key,
)


#: 生成器版本。随 ``previewContext.generatorVersion`` 冻结；
#: 变更生成器版本不得无声改变旧版本示意（规格「固定时间与造数」）。
GENERATOR_VERSION = "simulated-data/1"

#: 模拟电价（元/kWh）。总电费 = 总耗电 × 单价，所以总耗电保留 1 位小数、
#: 单价保留 1 位小数 → 乘积恰好 2 位小数，卡片上的两个数**严格相等**。
SIMULATED_ELECTRICITY_PRICE_PER_KWH = 0.7

#: 告警列表行数（约 5 条，需求稿 4.5）。
ALARM_ROW_COUNT = 5

#: **固定的模拟事件时间**（第七批 G07）。
#:
#: 事件相对窗口（``EVENT_RELATIVE``）需要一个**确定**的事件时间锚点。
#: 模拟数据里给了一个固定事件：``2026-11-01T10:00:00+08:00`` 的一次告警。
#:
#: 锚点解析优先级：**运行时上下文 → 运行参数 → 事件字段 → 这个字面量兜底**。
#: 四处都没有 → **明确失败**（``missing_event_anchor``），绝不退回「现在」。
SIMULATED_EVENT_TIME = "2026-11-01T10:00:00+08:00"

#: **两期对象集合**的固定差异（第七批 G07）。
#:
#: ``PER_PERIOD_OBJECT_SET`` 要求两期**各用自己的对象集合**，所以模拟样例里
#: 放了一台**本期新增**的设备与一台**上期退出**的设备：
#:
#: * ``CURRENT_PERIOD_NEW_DEVICE_ID`` —— ``ups_01``（UPS-01 不间断）：
#:   **本期新增**，上期没有；
#: * ``PREVIOUS_PERIOD_EXITED_DEVICE_ID`` —— ``crac_02``（CRAC-02 空调）：
#:   **上期退出**，本期没有。
#:
#: 两个集合都**固定且可核对**（不随机），注释里写明是哪两台设备。
CURRENT_PERIOD_NEW_DEVICE_ID = "ups_01"
PREVIOUS_PERIOD_EXITED_DEVICE_ID = "crac_02"

#: 区域量身份（``previewSpec.kind`` / ``metrics[].kind``）。
#:
#: 语义类别集中在 ``simulated_field_semantics``（模拟字段描述契约），
#: 这里只是**转出**同一组常量，方便本模块与外部按旧名字引用。
KIND_ENERGY = SEMANTIC_KIND_ENERGY
KIND_COST = SEMANTIC_KIND_COST
KIND_PUE = SEMANTIC_KIND_PUE
KIND_POWER = SEMANTIC_KIND_POWER
KIND_ALARMS = SEMANTIC_KIND_ALARMS
KIND_CABINET_STATUS = SEMANTIC_KIND_CABINET_STATUS
KIND_GENERIC = SEMANTIC_KIND_GENERIC

KNOWN_KINDS = (
    KIND_ENERGY,
    KIND_COST,
    KIND_PUE,
    KIND_POWER,
    KIND_ALARMS,
    KIND_CABINET_STATUS,
    KIND_GENERIC,
)

#: 支持的趋势粒度。**取值域只从契约读**（``extended_contract.STATISTICS_GRAINS``）——
#: 这里不另抄一份，抄一份就会漂（第七批 G07）。
SUPPORTED_GRAINS: tuple[str, ...] = tuple(STATISTICS_GRAINS.keys())

#: 粒度对齐方式（契约 ``GRAIN_ALIGNMENTS``）。
GRAIN_ALIGNMENTS: tuple[str, ...] = tuple(_CONTRACT_GRAIN_ALIGNMENTS)

#: **固定步长**粒度（秒 / 分 / 时）—— 它们按步长分段，不按自然历法分桶。
FIXED_STEP_GRAINS: tuple[str, ...] = ("SECOND", "MINUTE", "HOUR")

#: **自然历法**粒度（日 / 周 / 月 / 季 / 年）—— 按历法边界分桶。
CALENDAR_GRAINS: tuple[str, ...] = ("DAY", "WEEK", "MONTH", "QUARTER", "YEAR")

#: 固定步长粒度的单位秒数。
_GRAIN_UNIT_SECONDS: dict[str, int] = {"SECOND": 1, "MINUTE": 60, "HOUR": 3600}

#: 一个本地自然日里有多少个该粒度的单位（历法对齐时用它画网格）。
_GRAIN_UNITS_PER_DAY: dict[str, int] = {"SECOND": 86400, "MINUTE": 1440, "HOUR": 24}

#: 标题区域不产出数据载荷（规格：覆盖所有**非标题**区域）。
TITLE_ROLES = ("REPORT_TITLE",)

#: 语义未声明的列，造数器给的是**占位**。占位文案必须让人一眼看出这是
#: 占位、不是业务数（契约表 §3.4 的 ⑤ 级：语义未声明 → 明确标注）。
PLACEHOLDER_VALUE_SUFFIX = "（口径待确认）"

# ---------------------------------------------------------------- 展示模式
#
# 列上带 ``displayMode``：这一列**怎么展示**。
#
# 取值域只有两个，**唯一出处**是 ``app.schemas.edit_plan``（编辑层写、
# 这里读）：``simulated`` = 照常出模拟数值（缺省）；``placeholder_only`` =
# 只显示名称、**不显示数值**（用户明确要求「先占位 / 先加标签」时才用）。
#: 告警级别取值池（示例值，非真实告警）。
_ALARM_LEVELS = ("严重", "重要", "一般", "提示", "警告")

#: 告警描述模板（示例值，非真实告警）。
_ALARM_ISSUES = (
    "送风温度偏高，制冷效率下降",
    "配电回路电流接近告警阈值",
    "市电中断，切换到 UPS 供电",
    "机柜进风温度超过建议值",
    "单机柜负载率持续偏高",
)

#: 设备运行状态取值池。
_CABINET_STATUSES = ("运行中", "运行中", "运行中", "运行中", "运行中", "告警", "维护中")

#: 图表纵轴字段：按量身份映射（前端按这个字段名取数）。
_CHART_Y_FIELDS = {
    KIND_ENERGY: "energyKwh",
    KIND_COST: "costYuan",
    KIND_POWER: "powerKw",
    KIND_PUE: "pueValue",
}

#: 图表纵轴单位：按纵轴字段反推。量身份认不出来、但定义里声明了
#: 纵轴字段时用它兜底（``pueValue`` 无量纲，用空串）。
_CHART_Y_FIELD_UNITS = {
    "energyKwh": "kWh",
    "costYuan": "元",
    "powerKw": "kW",
    "pueValue": "",
}


class SimulatedDataError(RuntimeError):
    """模拟数据生成失败。

    触发场景：定义结构非法、区域组件类型未知、表格区域没有列定义、
    时间窗或粒度无法解析。

    调用方（05 号票）必须把它转成**明确的失败响应**——不能退回空表、
    不能宣称成功。
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------------------------------------------------------- 基础结构


@dataclass
class _Context:
    """解析后的生成上下文（时间窗已冻结在报表时区里）。"""

    timezone: str
    tz: ZoneInfo
    start: datetime
    end: datetime
    grain: str
    definition_id: str
    definition_version: str
    generator_version: str
    #: 锚点（窗口是相对它推导的）—— 区域级窗口用同一个锚点推导。
    anchor: datetime | None = None
    #: **运行参数**的当前生效值（模板默认值 + 面板上应用过的值）。
    #:
    #: 面板要显示的是「当前生效值」，不是模板默认值 —— 两者在页面上
    #: 是分开的两栏，用户得看清自己改的是哪一个。
    parameter_values: dict[str, Any] = field(default_factory=dict)
    #: 粒度的**步长**（正整数）与**对齐**（``CALENDAR`` / ``WINDOW_START``）。
    grain_step: int = 1
    grain_alignment: str = "CALENDAR"
    #: **运行时上下文**（事件相对窗口的锚点可以从这里取）。
    runtime_context: dict[str, Any] = field(default_factory=dict)
    #: **事件字段**（事件相对窗口的锚点可以从这里取）。
    event_fields: dict[str, Any] = field(default_factory=dict)
    #: 实际窗口的**类型**（``CALENDAR`` / ``ROLLING`` / ``ABSOLUTE`` /
    #: ``EVENT_RELATIVE``）—— 随载荷带出去，页面能显示「实际窗口」。
    window_type: str = ""
    #: 事件相对窗口的**锚点**（ISO 串）；不是事件相对窗口就是空串。
    event_anchor: str = ""
    #: 事件锚点的**来源**（``LITERAL`` / ``CONTEXT`` / ``PARAMETER`` / ``FIELD``）。
    event_anchor_source: str = ""

    @property
    def seed_scope(self) -> str:
        """报表级种子材料：同一份定义 + 同一时间窗 → 同一组数。

        把**生成器版本**也算进来：版本一变，种子就变，界面上的数字跟着变，
        不会拿旧版本的数字冒充新版本的示意。
        """
        return (
            f"{self.definition_id}|{self.definition_version}|{self.generator_version}|"
            f"{self.start.isoformat()}|{self.end.isoformat()}"
        )

    def identity_seed_scope(self, identity: str) -> str:
        """区域级种子材料：报表级种子 **+ 数据身份**。

        规格「确定性：按对象、逻辑日期、**区域**与字段组合哈希生成」——
        区域（报表板块）也是种子材料的一部分：同一份定义里两个板块的同类
        指标不能撞出同一个值（趋势、告警、机柜、PUE、功率……）。

        报表级前缀（定义 + 定义版本 + 生成器版本 + 时间窗）**原样保留**，
        所以两份不同方案仍然各自一套噪声，不会共用同一批数。

        **这里放的是"数据身份"而不是"展示 id"**（契约 0002 §2）：
        数据身份 = ``previewSpec.simulationIdentity``，老卡片缺这个字段时
        回退成它原来的区域 id —— 所以老卡片的数值与改造前**逐字节一致**。

        由此得到两条强约束：

        - 移动 / 成组 / 改样式 → 身份不变 → 数值不漂；
        - 复制 → 展示 id 换新的、身份沿用源的 → 复制件与源件数值一致。
        """
        return f"{self.seed_scope}|{identity}"

    def region_seed_scope(self, region_id: str) -> str:
        """区域级种子材料的**旧名**：按区域 id 取。

        等价于 :meth:`identity_seed_scope`。新代码请直接用
        :meth:`identity_seed_scope` 并显式给数据身份。
        """
        return self.identity_seed_scope(region_id)


@dataclass
class _DayEntry:
    """窗口覆盖的一个报表本地自然日。"""

    day: date
    snapshot: Any
    #: 该自然日被窗口覆盖的比例（整天覆盖时为 1.0）。
    fraction: float
    #: 该自然日在真实时间轴上的小时数（夏令时日可能是 23 / 25）。
    full_hours: float


@dataclass
class _Bucket:
    """一个趋势桶。"""

    start: datetime
    end: datetime
    hours: float
    energy: float


@dataclass
class _Base:
    """同一对象范围 + 同一时间窗共用的基础数据。"""

    total_kwh: float
    devices: list[dict[str, Any]]
    window_label: str
    days: list[_DayEntry] = field(default_factory=list)
    #: 过滤后的总量与房间总量之比（桶按它缩放，桶和才与卡片一致）。
    scale: float = 1.0


# ---------------------------------------------------------------- 通用工具


def _round_to_total(values: list[float], target: float, ndigits: int = 1) -> list[float]:
    """把一组比例值按 ``target`` 归一，并**保证舍入后总和精确等于 target**。

    用「最大余数法」分配尾差：先各自向下取整到最小刻度，再把剩下的刻度
    按小数部分从大到小补给各项。��是各区域**统一舍入**的唯一入口——
    卡片、表格、趋势都走它，三者的和才不会差 0.1。
    """
    if not values:
        return []
    step = 10 ** (-ndigits)
    target_units = int(round(target / step))
    raw_total = sum(values)
    if raw_total <= 0:
        # 全零：均摊刻度
        base = target_units // len(values)
        units = [base] * len(values)
        for i in range(target_units - base * len(values)):
            units[i] += 1
        return [round(u * step, ndigits) for u in units]
    scaled = [v * (target / raw_total) for v in values]
    units = [int(math.floor(v / step + 1e-9)) for v in scaled]
    deficit = target_units - sum(units)
    if deficit > 0:
        order = sorted(
            range(len(values)),
            key=lambda i: (-(scaled[i] - units[i] * step), i),
        )
        for k in range(deficit):
            units[order[k % len(order)]] += 1
    elif deficit < 0:
        order = sorted(
            range(len(values)),
            key=lambda i: ((scaled[i] - units[i] * step), i),
        )
        for k in range(-deficit):
            units[order[k % len(order)]] -= 1
    # 再按刻度收一次口：避免 7849 * 0.1 这种二进制浮点尾巴漏到界面上。
    return [round(u * step, ndigits) for u in units]


def _hours_between(start: datetime, end: datetime) -> float:
    """两个时刻之间的**真实**小时数。

    两个时刻共用同一个 ``tzinfo`` 时，Python 的相减会**忽略时区偏移**，
    只算墙上时钟之差 —— 夏令时那天就会算成 24 小时。必须先换算到 UTC。
    """
    return (
        end.astimezone(dt_timezone.utc) - start.astimezone(dt_timezone.utc)
    ).total_seconds() / 3600.0


def _parse_iso(value: str, tz: ZoneInfo) -> datetime:
    """解析 ISO 时间串；没有偏移量时按**报表时区**理解。"""
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise SimulatedDataError(
            "INVALID_CONTEXT", f"时间窗不是合法的 ISO 时间串：{value!r}"
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed


def _resolve_zone(name: str | None) -> tuple[str, ZoneInfo]:
    """解析报表时区。**认不出来就明确失败**（不静默按 UTC 出数）。"""
    tz_name = str(name or DEFAULT_TIMEZONE)
    try:
        return tz_name, ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise SimulatedDataError(
            "INVALID_CONTEXT", f"无法解析报表时区：{tz_name!r}"
        ) from exc


def _normalize_grain(value: Any) -> str | None:
    """把粒度归一成受支持的取值；明确给了非法值就报错。

    **不支持的粒度必须明确失败**（而不是悄悄换成天）：方案里按周 / 按月
    是用户确认过的口径，造不出来就要说清楚造不出来、为什么、改成什么。

    取值域只从契约读（``extended_contract.STATISTICS_GRAINS``）——
    第七批起是**九种**粒度：RAW / SECOND / MINUTE / HOUR / DAY / WEEK /
    MONTH / QUARTER / YEAR。
    """
    if value is None or str(value).strip() == "":
        return None
    grain = str(value).strip().upper()
    if grain not in SUPPORTED_GRAINS:
        raise SimulatedDataError(
            "UNRESOLVED_GRAIN",
            f"无法解析的时间粒度：{value!r}；受支持的取值为 {' / '.join(SUPPORTED_GRAINS)}。"
            "示意数据只能按这几个粒度生成，请把方案里的时间粒度改成其中之一后重试。",
        )
    return grain


def _definition_grain(definition: dict[str, Any]) -> str | None:
    defaults = definition.get("defaults") or {}
    grain = defaults.get("grain") or {}
    value = grain.get("value") if isinstance(grain.get("value"), dict) else grain
    return _normalize_grain(value.get("unit"))


def _grain_value(raw: Any) -> dict[str, Any]:
    """``{mode, value:{unit, step, alignment}}`` 形状里的粒度取值。"""
    if not isinstance(raw, dict):
        return {}
    value = raw.get("value")
    return dict(value) if isinstance(value, dict) else dict(raw)


def _normalize_grain_step(raw: Any, *, unit: str) -> int:
    """步长：**正整数**；``RAW`` 不分桶，只能是 1。"""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return int(STATISTICS_GRAINS[unit].get("stepDefault") or 1)
    try:
        step = int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise SimulatedDataError(
            "INVALID_CONTEXT", f"时间粒度的步长必须是正整数：{raw!r}"
        ) from exc
    if step <= 0:
        raise SimulatedDataError(
            "INVALID_CONTEXT", f"时间粒度的步长必须是正整数（现在 {step}）。"
        )
    if unit == "RAW" and step > 1:
        raise SimulatedDataError(
            "INVALID_CONTEXT",
            f"原始记录粒度（RAW）不分桶，步长只能是 1（现在 {step}）。",
        )
    return step


def _normalize_grain_alignment(raw: Any) -> str:
    """对齐方式：``CALENDAR`` / ``WINDOW_START``。"""
    text = str(raw or "CALENDAR").strip().upper()
    if text not in GRAIN_ALIGNMENTS:
        raise SimulatedDataError(
            "INVALID_CONTEXT",
            f"粒度对齐方式 {text!r} 不支持；合法取值为 {' / '.join(GRAIN_ALIGNMENTS)}。",
        )
    return text


def _region_grain_spec(region: dict[str, Any]) -> tuple[str, int, str] | None:
    """区域**自己声明**的统计粒度（单位 / 步长 / 对齐）。

    ``mode=INHERIT`` → 沿用报表默认粒度（返回 ``None``）。
    ``mode=REPLACE`` → 区域自己的粒度。
    """
    context = region.get("context") if isinstance(region.get("context"), dict) else {}
    grain = context.get("grain") or {}
    if not isinstance(grain, dict):
        return None
    mode = str(grain.get("mode") or "INHERIT").upper()
    if mode != "REPLACE":
        return None
    value = _grain_value(grain)
    unit = _normalize_grain(value.get("unit"))
    if unit is None:
        return None
    step = _normalize_grain_step(value.get("step"), unit=unit)
    alignment = _normalize_grain_alignment(value.get("alignment"))
    return unit, step, alignment


def _region_grain(region: dict[str, Any]) -> str | None:
    """区域**自己声明**的统计粒度（只要单位）。"""
    spec = _region_grain_spec(region)
    return spec[0] if spec else None


def _report_window_type(definition: dict[str, Any]) -> str:
    """报表默认统计窗口的**类型**（``CALENDAR`` / ``ROLLING`` / …）。"""
    defaults = definition.get("defaults") or {}
    window = defaults.get("timeWindow") or {}
    value = window.get("value") if isinstance(window.get("value"), dict) else window
    if not isinstance(value, dict):
        return ""
    return str(value.get("type") or "").strip().upper()


def _window_from_calendar(
    definition: dict[str, Any],
    anchor: datetime,
    tz: ZoneInfo,
    *,
    runtime_context: dict[str, Any] | None = None,
    parameters: dict[str, Any] | None = None,
    event_fields: dict[str, Any] | None = None,
) -> Any | None:
    """上下文没给绝对窗口时，用**定义里既有的统计窗口** + 锚点推导。

    口径与预览层一致：``offset = -1`` 是「昨天」，``offset = -7, count = 7``
    是「过去 7 个完整自然日」。

    第五批：自然周期 / 滚动 / 绝对三种都走**统一解析**
    （``report_context_service.resolve_window``）—— 报表默认窗口换了类型，
    取数窗口必须跟着换，不能还停在自然日上。

    第七批：**事件相对窗口**（``EVENT_RELATIVE``）也走同一套解析 ——
    锚点解析不出来 → **明确失败**（不退回「现在」）。

    返回**已解析**的窗口（``ResolvedWindow``）；推不出来就是 ``None``。
    """
    from app.services.report_context_service import ReportContextError, resolve_window

    defaults = definition.get("defaults") or {}
    window = defaults.get("timeWindow") or {}
    value = window.get("value") if isinstance(window.get("value"), dict) else window
    if not isinstance(value, dict) or not value:
        return None
    spec = dict(value)
    spec.setdefault("timezone", tz.key)
    is_event_window = str(spec.get("type") or "").strip().upper() == "EVENT_RELATIVE"
    if is_event_window:
        spec = _resolve_event_window_spec(
            spec,
            _Context(
                timezone=tz.key,
                tz=tz,
                start=anchor,
                end=anchor,
                grain="DAY",
                definition_id="",
                definition_version="",
                generator_version="",
                runtime_context=dict(runtime_context or {}),
                event_fields=dict(event_fields or {}),
                parameter_values=dict(parameters or {}),
            ),
        )
    try:
        resolved = resolve_window(
            spec,
            anchor=anchor,
            timezone=tz.key,
            field_path="defaults.timeWindow",
            context=runtime_context,
            parameters=parameters,
            event_fields=event_fields,
        )
    except ReportContextError as exc:
        if is_event_window:
            # 事件相对窗口解析不出来 → **明确失败**。
            raise SimulatedDataError("INVALID_CONTEXT", str(exc)) from exc
        return None
    return resolved


def _build_context(
    definition: dict[str, Any], preview_context: dict[str, Any]
) -> _Context:
    """把 ``previewContext`` 解析成生成上下文。"""
    if not isinstance(preview_context, dict):
        raise SimulatedDataError(
            "INVALID_CONTEXT", "previewContext 必须是对象（05 号票负责提供）。"
        )
    if not isinstance(definition, dict):
        raise SimulatedDataError("INVALID_DEFINITION", "报表定义必须是对象。")

    timezone, tz = _resolve_zone(
        preview_context.get("timezone") or definition_timezone(definition)
    )

    metadata = definition.get("metadata") or {}
    # 第五批：运行参数跟着上下文走 —— 面板要显示**当前生效值**
    # （模板默认值 + 面板上应用过的值），不是只看模板默认值。
    parameter_values: dict[str, Any] = {}
    try:
        from app.services.parameter_service import effective_parameter_values

        runtime = preview_context.get("parameterValues")
        parameter_values = effective_parameter_values(
            definition, runtime if isinstance(runtime, dict) else {}
        )
    except Exception:  # noqa: BLE001 — 参数读不出来不影响出数
        parameter_values = {}
    runtime_context = dict(preview_context.get("runtimeContext") or {})
    event_fields = dict(preview_context.get("eventFields") or {})

    start_raw = preview_context.get("windowStart")
    end_raw = preview_context.get("windowEnd")
    window_type = ""
    event_anchor = ""
    event_anchor_source = ""
    if start_raw and end_raw:
        start = _parse_iso(start_raw, tz)
        end = _parse_iso(end_raw, tz)
        # 窗口**类型**来自报表默认窗口规格（上下文只给了起止）。
        window_type = _report_window_type(definition)
    else:
        anchor_raw = preview_context.get("anchorTime")
        if not anchor_raw:
            raise SimulatedDataError(
                "INVALID_CONTEXT",
                "previewContext 必须提供 windowStart / windowEnd（时间窗左闭右开）。",
            )
        anchor = _parse_iso(anchor_raw, tz)
        derived = _window_from_calendar(
            definition,
            anchor,
            tz,
            runtime_context=runtime_context,
            parameters=parameter_values,
            event_fields=event_fields,
        )
        if derived is None:
            raise SimulatedDataError(
                "INVALID_CONTEXT",
                "previewContext 缺少 windowStart / windowEnd，且定义里没有可推导的日历窗口。",
            )
        start, end = derived.start, derived.end
        window_type = derived.type
        event_anchor = derived.event_anchor
        event_anchor_source = derived.event_anchor_source

    if end <= start:
        raise SimulatedDataError(
            "INVALID_CONTEXT",
            f"时间窗非法：windowStart={start.isoformat()} 不早于 windowEnd={end.isoformat()}。",
        )

    grain = (
        _normalize_grain(preview_context.get("grainUnit"))
        or _definition_grain(definition)
        or "HOUR"
    )
    # 第七批：粒度的**步长**与**对齐**也是口径 —— 报表默认粒度里声明的
    # 步长 / 对齐要真的生效（预览上下文也可以覆盖）。
    default_grain_value = _grain_value((definition.get("defaults") or {}).get("grain"))
    grain_step = _normalize_grain_step(
        preview_context.get("grainStep")
        if preview_context.get("grainStep") is not None
        else default_grain_value.get("step"),
        unit=grain,
    )
    grain_alignment = _normalize_grain_alignment(
        preview_context.get("grainAlignment")
        or default_grain_value.get("alignment")
    )

    return _Context(
        timezone=timezone,
        tz=tz,
        start=start,
        end=end,
        grain=grain,
        definition_id=str(
            preview_context.get("definitionId") or metadata.get("definitionId") or "definition"
        ),
        definition_version=str(
            preview_context.get("definitionVersion")
            or metadata.get("definitionVersion")
            or "1"
        ),
        generator_version=str(preview_context.get("generatorVersion") or GENERATOR_VERSION),
        anchor=_parse_iso(preview_context["anchorTime"], tz)
        if preview_context.get("anchorTime")
        else end,
        parameter_values=parameter_values,
        grain_step=grain_step,
        grain_alignment=grain_alignment,
        runtime_context=runtime_context,
        event_fields=event_fields,
        window_type=window_type,
        event_anchor=event_anchor,
        event_anchor_source=event_anchor_source,
    )


def _resolve_event_window_spec(
    spec: dict[str, Any], ctx: _Context
) -> dict[str, Any]:
    """事件相对窗口（``EVENT_RELATIVE``）：把锚点**解析成确定值**。

    规格里没写 ``anchor`` 时，按**固定优先级**找事件时间：
    **运行时上下文 → 运行参数 → 事件字段 → 固定模拟事件**
    （``SIMULATED_EVENT_TIME``）。四处都没有 → **明确失败**
    （``missing_event_anchor``）—— 绝不退回「现在」。
    """
    from app.services.report_context_service import (
        ReportContextError,
        resolve_event_anchor,
    )

    resolved = dict(spec)
    if resolved.get("anchor"):
        return resolved
    try:
        anchor, source = resolve_event_anchor(
            context=ctx.runtime_context,
            parameters=ctx.parameter_values,
            event_fields=ctx.event_fields,
            literal=SIMULATED_EVENT_TIME,
            timezone=ctx.timezone,
        )
    except ReportContextError as exc:
        raise SimulatedDataError("INVALID_CONTEXT", str(exc)) from exc
    resolved["anchor"] = {"type": "LITERAL", "value": anchor.isoformat()}
    resolved["anchorSource"] = source
    return resolved


def _region_window_bounds(
    ctx: _Context, region: dict[str, Any]
) -> Any | None:
    """区域**自己声明**的统计窗口（协议 ``RegionContext.timeWindow``）。

    走**统一的口径解析**（``report_context_service``）：自然周期（DAY /
    WEEK / MONTH）、滚动窗口（固定时长）、绝对窗口（左闭右开）、
    **事件相对窗口**（锚点由受控表达式解析）都认。

    区域没有声明 / 声明的是 ``INHERIT`` → 返回 ``None``（**沿用报表窗口**，
    不自己猜一个窗口）。

    返回的是**已解析**的窗口（``ResolvedWindow``）—— 窗口类型与事件锚点
    随它带出去。
    """
    from app.services.report_context_service import ReportContextError, resolve_window

    context = region.get("context") if isinstance(region, dict) else None
    if not isinstance(context, dict):
        return None
    window = context.get("timeWindow")
    if not isinstance(window, dict):
        return None
    if str(window.get("mode") or "INHERIT").upper() != "REPLACE":
        return None
    value = window.get("value") if isinstance(window.get("value"), dict) else window
    spec = dict(value)
    spec.setdefault("timezone", ctx.timezone)
    is_event_window = str(spec.get("type") or "").strip().upper() == "EVENT_RELATIVE"
    if is_event_window:
        spec = _resolve_event_window_spec(spec, ctx)
    try:
        resolved = resolve_window(
            spec,
            anchor=ctx.anchor or ctx.end,
            timezone=ctx.timezone,
            field_path="context.timeWindow.value",
            context=ctx.runtime_context,
            parameters=ctx.parameter_values,
            event_fields=ctx.event_fields,
        )
    except ReportContextError as exc:
        if is_event_window:
            # 事件相对窗口解析不出来 → **明确失败**，不偷偷退回报表窗口。
            raise SimulatedDataError("INVALID_CONTEXT", str(exc)) from exc
        return None
    except Exception:  # noqa: BLE001 - 窗口不合法时沿用报表窗口，不让整份报表崩
        return None
    return resolved


def _region_context(ctx: _Context, region: dict[str, Any]) -> _Context:
    """区域级上下文：区域声明了自己的窗口就按它推导，否则沿用报表上下文。

    **只换窗口**（起点 / 终点）；粒度、身份与生成器版本一律沿用 ——
    区域改窗口不该顺带改出数口径。
    """
    resolved = _region_window_bounds(ctx, region)
    if resolved is None:
        return ctx
    start, end = resolved.start, resolved.end
    if (
        start == ctx.start
        and end == ctx.end
        and resolved.type == ctx.window_type
    ):
        return ctx
    return _Context(
        timezone=ctx.timezone,
        tz=ctx.tz,
        start=start,
        end=end,
        grain=ctx.grain,
        definition_id=ctx.definition_id,
        definition_version=ctx.definition_version,
        generator_version=ctx.generator_version,
        anchor=ctx.anchor,
        parameter_values=dict(ctx.parameter_values),
        grain_step=ctx.grain_step,
        grain_alignment=ctx.grain_alignment,
        runtime_context=dict(ctx.runtime_context),
        event_fields=dict(ctx.event_fields),
        window_type=resolved.type,
        event_anchor=resolved.event_anchor,
        event_anchor_source=resolved.event_anchor_source,
    )


# ---------------------------------------------------------------- 基础数据


def _day_entries(
    ctx: _Context, room_id: str, room_name: str
) -> list[_DayEntry]:
    """窗口覆盖到的每个报表本地自然日 + 它的能耗快照与覆盖比例。"""
    entries: list[_DayEntry] = []
    tz = ctx.tz
    day = ctx.start.astimezone(tz).date()
    last_day = (ctx.end - timedelta(microseconds=1)).astimezone(tz).date()
    while day <= last_day:
        snapshot = build_snapshot(
            room_id=room_id,
            room_name=room_name,
            logical_date=day.isoformat(),
            timezone=ctx.timezone,
        )
        day_start = datetime.combine(day, time(0, 0), tzinfo=tz)
        next_day = day + timedelta(days=1)
        day_end = datetime.combine(next_day, time(0, 0), tzinfo=tz)
        full_hours = _hours_between(day_start, day_end)
        covered_start = max(day_start, ctx.start)
        covered_end = min(day_end, ctx.end)
        covered_hours = max(0.0, _hours_between(covered_start, covered_end))
        fraction = (covered_hours / full_hours) if full_hours > 0 else 0.0
        entries.append(
            _DayEntry(
                day=day,
                snapshot=snapshot,
                fraction=fraction,
                full_hours=full_hours,
            )
        )
        day = next_day
    return entries


def _parameter_panel_payload(
    region: dict[str, Any], *, definition: dict[str, Any], ctx: "_Context | None" = None
) -> dict[str, Any]:
    """参数面板的载荷（第五批 P01）。

    载荷给出**面板要展示什么**：参数定义、**当前生效值**、模板默认值、
    应用方式与目标区域。

    **默认值与当前值分开展示**：用户要能看清「我改的是本次运行的取值，
    还是模板的默认值」。

    **当前值取的是运行值**（模板默认值 + 面板上应用过的值）——
    只显示默认值的话，用户刚点完「应用」，面板还写着旧值，
    与报表实际用的口径对不上。
    """
    from app.services.parameter_service import (
        definition_parameters,
        effective_parameter_values,
        option_values,
    )

    component = region.get("component") or {}
    parameters = definition_parameters(definition)
    runtime = (
        dict(ctx.parameter_values)
        if ctx is not None and getattr(ctx, "parameter_values", None)
        else effective_parameter_values(definition, {})
    )
    refs = [str(item) for item in (component.get("parameterRefs") or []) if str(item)]
    if not refs:
        refs = list(parameters)
    items: list[dict[str, Any]] = []
    for name in refs:
        spec = parameters.get(name)
        if not isinstance(spec, dict):
            continue
        entry = {
            "name": name,
            "label": str(spec.get("label") or name),
            "type": str(spec.get("type") or "STRING"),
            "required": bool(spec.get("required")),
            "editable": bool(spec.get("editable", True)),
            "defaultValue": spec.get("defaultValue"),
            "currentValue": runtime.get(name),
            "constraints": dict(spec.get("constraints") or {}),
        }
        source = str(spec.get("optionSourceRef") or "")
        if source:
            entry["optionSourceRef"] = source
            entry["optionValues"] = option_values(source)
        items.append(entry)
    return {
        "parameters": items,
        "applyMode": str(component.get("applyMode") or "ON_SUBMIT"),
        "targetRegionIds": list(component.get("targetRegionIds") or []),
        "dataSource": "simulated",
    }


def _current_value_from_payload(payload: dict[str, Any]) -> Any:
    """这一块**当前期**的数值（从它自己的载荷里读）。

    * 指标卡 / 指标组：主指标的值；
    * 图表：时间桶（对象对比时是各对象）那一列的合计 —— 也就是
      **这一块在当前窗口里的总量**；
    * 表格：数值列的合计。

    读不到就返回 ``None`` —— 调用方据此写「当前期没有可用数值」，
    **不拿别的口径的数字顶上**（那会让比较值对不上它自己声称的口径）。
    """
    if not isinstance(payload, dict):
        return None
    value = payload.get("value")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    metrics = payload.get("metrics")
    if isinstance(metrics, list):
        for item in metrics:
            if isinstance(item, dict):
                candidate = item.get("value")
                if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                    return candidate
    points = payload.get("points")
    if isinstance(points, list) and points:
        total = 0.0
        seen = False
        for point in points:
            if not isinstance(point, dict):
                continue
            for key, item in point.items():
                if key in ("x", "xValue", "timestamp", "deviceName", "label", "name"):
                    continue
                if isinstance(item, (int, float)) and not isinstance(item, bool):
                    total += float(item)
                    seen = True
                    break
        if seen:
            return round(total, 1)
    rows = payload.get("rows")
    if isinstance(rows, list) and rows:
        total = 0.0
        seen = False
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key, item in row.items():
                if not isinstance(item, (int, float)) or isinstance(item, bool):
                    continue
                total += float(item)
                seen = True
                break
        if seen:
            return round(total, 1)
    return None


#: **两期对象集合**的固定成员（第七批 G07）。
#:
#: 默认集合 = 设备全集；本期集合 = 默认集合去掉「上期退出」的那台
#: （``crac_02`` / CRAC-02 空调）；上期集合 = 默认集合去掉「本期新增」
#: 的那台（``ups_01`` / UPS-01 不间断）。两期集合因此**确实不同**。
def _default_object_set() -> list[str]:
    """设备全集（默认对象集合）。"""
    return [str(d["deviceId"]) for d in ROOM_A_DEVICES]


def _current_period_object_set() -> list[str]:
    """**本期**的对象集合 = 设备全集去掉「上期退出」的那台。"""
    return [
        device_id
        for device_id in _default_object_set()
        if device_id != PREVIOUS_PERIOD_EXITED_DEVICE_ID
    ]


def _previous_period_object_set() -> list[str]:
    """**上期**的对象集合 = 设备全集去掉「本期新增」的那台。"""
    return [
        device_id
        for device_id in _default_object_set()
        if device_id != CURRENT_PERIOD_NEW_DEVICE_ID
    ]


def _device_name_of(device_id: str) -> str:
    for device in ROOM_A_DEVICES:
        if str(device.get("deviceId")) == str(device_id):
            return str(device.get("deviceName") or device_id)
    return str(device_id)


def _object_set_note(
    current_ids: list[str], previous_ids: list[str]
) -> str:
    """两期对象集合的人话说明（哪台设备不在其中）。"""
    default_ids = _default_object_set()
    missing_current = [
        device_id for device_id in default_ids if device_id not in current_ids
    ]
    missing_previous = [
        device_id for device_id in default_ids if device_id not in previous_ids
    ]
    current_text = f"本期 {len(current_ids)} 台设备"
    if missing_current:
        current_text += "（不含 " + "、".join(
            _device_name_of(device_id) for device_id in missing_current
        ) + "）"
    previous_text = f"上期 {len(previous_ids)} 台设备"
    if missing_previous:
        previous_text += "（不含 " + "、".join(
            _device_name_of(device_id) for device_id in missing_previous
        ) + "）"
    return f"{previous_text}，{current_text}"


def _comparison_cohort_of(region: dict[str, Any]) -> str:
    """区域声明的**两期对象口径**（第一个比较项的 cohort）。"""
    context = region.get("context") if isinstance(region.get("context"), dict) else {}
    comparisons = context.get("comparisons")
    if not isinstance(comparisons, list):
        return "SAME_OBJECT_SET"
    for item in comparisons:
        if isinstance(item, dict):
            return str(item.get("cohort") or "SAME_OBJECT_SET").strip().upper()
    return "SAME_OBJECT_SET"


def _region_object_set(region: dict[str, Any]) -> list[str] | None:
    """区域声明 ``PER_PERIOD_OBJECT_SET`` 时，**本期**用本期自己的对象集合。"""
    if _comparison_cohort_of(region) != "PER_PERIOD_OBJECT_SET":
        return None
    return _current_period_object_set()


# ---------------------------------------------------------------- 运行参数收窄
#
# 第七批 G06 的 ``FILTER_PARAMETER``：点设备后**明细表要真的只剩那台设备**。
# 参数值进的是**对象集合**（设备层），与 ``scope.selectors`` 同一套口径：
# 同一字段值集合内 OR，不同字段（= 不同参数）之间 AND。
#
# **参数的生效范围**由参数面板声明：``PARAMETER_PANEL`` 组件上的
# ``parameterRefs``（哪些参数）与 ``targetRegionIds``（作用到哪些区域，
# 空 = 整份报表）。

#: 会**收窄对象集合**的参数类型（协议 ``ParameterSpec.type``）。
OBJECT_SET_PARAMETER_TYPES: tuple[str, ...] = ("OBJECT_SET", "MULTI_ENUM")

#: 「全部」的取值 —— 默认是全部时**不收窄**（空列表 / ``ALL`` / 未设置）。
#: 与 ``parameter_service`` 的 ``is_all_parameter_value`` 同一份判定（那里归一
#: 「默认全部」的定义写法；这里认运行值里的「全部」—— 单一来源，不漂移）。
_ALL_PARAMETER_VALUES: frozenset[str] = ALL_PARAMETER_VALUES

#: 参数值里可能是**对象**（带标识字段的字典）—— 这些键按顺序认。
_OBJECT_ID_KEYS: tuple[str, ...] = (
    "deviceId",
    "objectId",
    "objectRef",
    "id",
    "deviceName",
    "name",
)


def _object_identifiers(value: Any) -> list[str]:
    """参数取值里的**对象标识**列表（设备 id 或设备名）。

    取值可能是：字符串、字符串列表、对象列表（带 ``deviceId`` /
    ``deviceName`` 的字典）、或「对象 → 属性」的映射。
    """
    if value is None:
        return []
    if isinstance(value, Mapping):
        for key in ("ids", "deviceIds", "objectIds", "values", "selected"):
            inner = value.get(key)
            if isinstance(inner, (list, tuple)):
                return _object_identifiers(inner)
        return [str(item) for item in value.keys() if str(item)]
    if isinstance(value, (list, tuple, set)):
        found: list[str] = []
        for item in value:
            if isinstance(item, Mapping):
                for key in _OBJECT_ID_KEYS:
                    if item.get(key):
                        found.append(str(item[key]))
                        break
            elif str(item).strip():
                found.append(str(item).strip())
        return found
    text = str(value).strip()
    return [text] if text else []


def _parameter_panels(definition: dict[str, Any]) -> list[dict[str, Any]]:
    """定义里的**参数面板**区域（连容器里的也一并找）。"""

    def walk(regions: Any) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for region in regions or []:
            if not isinstance(region, dict):
                continue
            component = region.get("component") or {}
            if str(component.get("type") or "").upper() == "PARAMETER_PANEL":
                found.append(region)
            found.extend(walk(region.get("children")))
        return found

    return walk((definition or {}).get("regions"))


def _applicable_parameter_names(
    definition: dict[str, Any], region_id: str
) -> list[str]:
    """某个区域**受哪些参数**影响（按参数面板声明的作用范围）。

    ``targetRegionIds`` 里模型常写**板块标题**（「设备明细」）而不是
    region id（``region_2``）—— 两种写法都认：id 精确匹配 + 标题匹配
    该区域当前的 ``name``。只认 id 的话，名称声明的面板永远收窄不到
    任何区域（run10 第 8 步实测：参数收窄了、明细表纹丝不动）。
    """
    from app.services.parameter_service import definition_parameters

    parameters = definition_parameters(definition)

    # 这个区域自己的名字（标题匹配用）。
    region_name = ""
    for region in definition.get("regions") or []:
        if isinstance(region, dict) and str(region.get("id") or "") == str(region_id):
            region_name = str(region.get("name") or "")
            break

    names: list[str] = []
    for panel in _parameter_panels(definition):
        component = panel.get("component") or {}
        targets = [
            str(item) for item in (component.get("targetRegionIds") or []) if str(item)
        ]
        if targets:
            hit = str(region_id) in targets or (
                region_name and region_name in targets
            )
            if not hit:
                continue
        refs = [
            str(item) for item in (component.get("parameterRefs") or []) if str(item)
        ]
        if not refs:
            # 面板没点名参数 → 它管的是报表登记的全部参数。
            refs = list(parameters)
        for ref in refs:
            if ref in parameters and ref not in names:
                names.append(ref)
    return names


def _parameter_narrowing(
    definition: dict[str, Any],
    region_id: str,
    parameter_values: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """运行参数对**对象集合**的收窄（设备层）。

    返回 ``{"groups": [[标识, ...], ...], "parameters": [{name, value}]}``；
    没有可收窄的参数就是 ``None``（不收窄）。

    * 参数类型必须是 ``OBJECT_SET`` / ``MULTI_ENUM``；
    * 取值为空 / ``ALL`` / 未设置 → **不收窄**（默认就是「全部」）；
    * 多个参数之间 **AND**（与 ``scope.selectors`` 不同字段之间 AND 一致）。
    """
    from app.services.parameter_service import definition_parameters

    parameters = definition_parameters(definition)
    applied: list[dict[str, Any]] = []
    groups: list[list[str]] = []
    for name in _applicable_parameter_names(definition, region_id):
        spec = parameters.get(name)
        if not isinstance(spec, Mapping):
            continue
        param_type = str(spec.get("type") or "").strip().upper()
        if param_type not in OBJECT_SET_PARAMETER_TYPES:
            continue
        value = (parameter_values or {}).get(name)
        identifiers = _object_identifiers(value)
        if not identifiers:
            continue
        if all(
            is_all_parameter_value(identifier)
            for identifier in identifiers
        ):
            continue
        groups.append(identifiers)
        applied.append({"name": name, "identifiers": list(identifiers)})
    if not applied:
        return None
    return {"groups": groups, "parameters": applied}


def _applied_scope_facts(
    region_base: _Base, parameter_filter: dict[str, Any] | None
) -> dict[str, Any]:
    """载荷里**可核对**的收窄事实（``appliedScope``）。"""
    if not parameter_filter:
        return {}
    parameters = parameter_filter.get("parameters") or []
    names = [str(item.get("name") or "") for item in parameters]
    values = {
        str(item.get("name") or ""): "、".join(
            str(identifier) for identifier in (item.get("identifiers") or [])[:3]
        )
        + ("…" if len(item.get("identifiers") or []) > 3 else "")
        for item in parameters
    }
    device_ids = [str(row.get("deviceId")) for row in region_base.devices]
    note = (
        f"按运行参数 {'、'.join(names)} 收窄对象集合："
        f"共 {len(device_ids)} 台设备"
    )
    return {
        "parameters": names,
        "values": values,
        "objectCount": len(device_ids),
        "objectIds": device_ids,
        "note": note,
    }


def _comparison_payload(
    region: dict[str, Any],
    *,
    definition: dict[str, Any],
    current_base: _Base,
    current_ctx: _Context,
    scope: dict[str, Any],
    current_value: Any,
    room_name: str,
    parameter_filter: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """按区域的**比较周期**算出比较期结果（协议 ``ComparisonSpec``）。

    比较期用**同一套对象范围**（``SAME_OBJECT_SET``）重算同一段量纲，
    于是「当前值 / 比较值 / 差值 / 变化率」都能核对到真实的两段窗口。

    ``PER_PERIOD_OBJECT_SET``（两期各用自己的对象集合）时，比较期用
    **它自己那期的对象集合**重算 —— 两期的对象集合确实不同，
    ``objectSet`` / ``objectSetNote`` 随结果带出去，可以核对。

    **比较值缺失或为 0 时变化率是 ``None``** —— 如实说「算不出来」，
    不伪造百分比。
    """
    from app.services.report_context_service import ResolvedWindow, resolve_comparisons

    current_window = ResolvedWindow(
        type="ABSOLUTE",
        timezone=current_ctx.timezone,
        start=current_ctx.start,
        end=current_ctx.end,
        unit="DAY",
        offset=-1,
        count=max(1, (current_ctx.end.date() - current_ctx.start.date()).days),
        label=current_base.window_label,
    )
    try:
        comparisons = resolve_comparisons(
            definition, region, current=current_window, anchor=current_ctx.anchor
        )
    except Exception:  # noqa: BLE001 — 比较口径不合法时不编比较值
        return None
    if not comparisons:
        return None
    comparison = comparisons[0]
    window = comparison.window
    comparison_ctx = _Context(
        timezone=current_ctx.timezone,
        tz=current_ctx.tz,
        start=window.start,
        end=window.end,
        grain=current_ctx.grain,
        definition_id=current_ctx.definition_id,
        definition_version=current_ctx.definition_version,
        generator_version=current_ctx.generator_version,
        anchor=current_ctx.anchor,
        parameter_values=dict(current_ctx.parameter_values),
        grain_step=current_ctx.grain_step,
        grain_alignment=current_ctx.grain_alignment,
        runtime_context=dict(current_ctx.runtime_context),
        event_fields=dict(current_ctx.event_fields),
    )
    # 第七批：两期对象集合口径。
    #
    # * ``SAME_OBJECT_SET`` —— 两期用**同一批对象**（现状）；
    # * ``PER_PERIOD_OBJECT_SET`` —— 比较期用**它自己那期的对象集合**，
    #   本期用本期自己的 —— 两期集合因此确实不同。
    per_period = comparison.cohort == "PER_PERIOD_OBJECT_SET"
    current_ids = _current_period_object_set() if per_period else [
        str(row.get("deviceId")) for row in current_base.devices
    ]
    previous_ids = _previous_period_object_set() if per_period else list(current_ids)
    if per_period:
        current_base = _build_base(
            definition,
            current_ctx,
            scope=scope,
            object_set=current_ids,
            parameter_filter=parameter_filter,
        )
        comparison_base = _build_base(
            definition,
            comparison_ctx,
            scope=scope,
            object_set=previous_ids,
            parameter_filter=parameter_filter,
        )
    else:
        comparison_base = _build_base(
            definition, comparison_ctx, scope=scope, parameter_filter=parameter_filter
        )
    comparison_total = float(comparison_base.total_kwh)
    current_total = float(current_base.total_kwh)
    ratio = 1.0
    if current_total > 0 and isinstance(current_value, (int, float)):
        ratio = float(current_value) / current_total
    comparison_value = round(comparison_total * ratio, 1)
    difference: float | None = None
    change_rate: float | None = None
    note = ""
    if isinstance(current_value, (int, float)) and not isinstance(current_value, bool):
        difference = round(float(current_value) - comparison_value, 1)
        if comparison_value > 0:
            change_rate = round(difference / comparison_value * 100, 1)
        else:
            note = "比较期为 0，无法计算变化率。"
    else:
        note = "当前期没有可用数值，无法比较。"
    object_set_note = (
        _object_set_note(current_ids, previous_ids)
        if per_period
        else f"两期使用同一批对象（共 {len(current_ids)} 台设备）。"
    )
    return {
        "id": comparison.id,
        "kind": comparison.kind,
        "label": comparison.label,
        "alignment": comparison.alignment,
        "cohort": comparison.cohort,
        "objectSetMode": comparison.object_set_mode or comparison.cohort,
        # 比较期**自己那期**的对象 id 列表（可核对）。
        "objectSet": list(previous_ids),
        # 本期的对象 id 列表（两期是否真的不同，看这两个列表）。
        "currentObjectSet": list(current_ids),
        "objectSetNote": object_set_note,
        "currentWindow": {
            "start": current_ctx.start.isoformat(),
            "end": current_ctx.end.isoformat(),
            "timezone": current_ctx.timezone,
            "label": current_base.window_label,
        },
        "comparisonWindow": window.to_dict(),
        "currentValue": current_value,
        "comparisonValue": comparison_value,
        "difference": difference,
        "changeRate": change_rate,
        "changeRateAvailable": change_rate is not None,
        "note": note,
    }


def _apply_unit_conversion_to_payload(
    region: dict[str, Any], payload: dict[str, Any]
) -> None:
    """把**已登记的单位转换**落到载荷上（数值真的变）。

    * 指标卡：主指标值按系数换算，单位标签跟着换；
    * 表格 / 图表：指定列（或数值列）按系数换算。

    没有登记的换算不会走到这里 —— 能力层已经明确拒绝过了。
    """
    data = region.get("data") or {}
    conversion = data.get("unitConversion")
    if not isinstance(conversion, dict):
        return
    from app.services.compute_config_service import apply_unit_conversion

    column_id = str(conversion.get("columnId") or "").strip()
    component = region.get("component") or {}
    ctype = str(component.get("type") or "")

    if ctype == "METRIC_CARD":
        metrics = payload.get("metrics")
        if isinstance(metrics, list) and metrics:
            for item in metrics:
                if not isinstance(item, dict):
                    continue
                item["value"] = apply_unit_conversion(item.get("value"), conversion)
                item["unit"] = str(conversion.get("to") or item.get("unit") or "")
                fmt = item.get("format") if isinstance(item.get("format"), dict) else {}
                fmt["unitLabel"] = str(conversion.get("to") or fmt.get("unitLabel") or "")
                item["format"] = fmt
            # 顶层主量**与**清单里的主量是同一个数 —— 两个都要换。
            primary = next(
                (
                    item
                    for item in metrics
                    if isinstance(item, dict) and item.get("value") is not None
                ),
                None,
            )
            if primary is not None:
                payload["value"] = primary.get("value")
                payload["unit"] = str(conversion.get("to") or payload.get("unit") or "")
        else:
            payload["value"] = apply_unit_conversion(payload.get("value"), conversion)
            payload["unit"] = str(conversion.get("to") or payload.get("unit") or "")
        return

    field_ref = ""
    for column in component.get("columns") or []:
        if not isinstance(column, dict):
            continue
        if column_id and str(column.get("id") or column.get("fieldRef") or "") == column_id:
            field_ref = str(column.get("fieldRef") or "")
            fmt = column.get("format") if isinstance(column.get("format"), dict) else {}
            fmt["unitLabel"] = str(conversion.get("to") or fmt.get("unitLabel") or "")
            column["format"] = fmt
            break
    if not field_ref and not column_id:
        for column in component.get("columns") or []:
            if isinstance(column, dict) and str(column.get("fieldRef") or "").endswith("Kwh"):
                field_ref = str(column.get("fieldRef") or "")
                fmt = column.get("format") if isinstance(column.get("format"), dict) else {}
                fmt["unitLabel"] = str(conversion.get("to") or fmt.get("unitLabel") or "")
                column["format"] = fmt
                break
    if not field_ref:
        return
    # 载荷里**这一列自己的格式**也要跟着换：表格逐格按列级格式优先，
    # 列上还是旧单位的话，页面显示的是「换算后的数 + 旧单位」。
    target_unit = str(conversion.get("to") or "")
    for column in payload.get("columns") or []:
        if not isinstance(column, dict):
            continue
        if str(column.get("fieldRef") or "") != field_ref:
            continue
        fmt = column.get("format") if isinstance(column.get("format"), dict) else {}
        fmt["unitLabel"] = target_unit or fmt.get("unitLabel") or ""
        column["format"] = fmt
        break
    for row in payload.get("rows") or []:
        if isinstance(row, dict) and field_ref in row:
            row[field_ref] = apply_unit_conversion(row.get(field_ref), conversion)


def _canonical_field_aliases(region: dict[str, Any]) -> dict[str, str]:
    """产品口径名 → 这一列的取值键。

    公式写的是**产品口径名**（``energyKwh``），表格的行却是**按列的取值键**
    拼的（``section_4.col_2``）。不搭这座桥，公式永远算不出东西 ——
    算出来是 null，看着却像「算过了」。

    口径名与列的对应关系来自**产品自己的词表**
    （``PRODUCT_COLUMN_VOCABULARY``：产品措辞 → 口径），不是猜的。
    """
    from app.services.simulated_field_semantics import PRODUCT_COLUMN_VOCABULARY

    component = region.get("component") if isinstance(region, dict) else {}
    aliases: dict[str, str] = {}
    for column in (component or {}).get("columns") or []:
        if not isinstance(column, dict):
            continue
        label = str(column.get("label") or "").strip()
        field_ref = str(column.get("fieldRef") or "").strip()
        canonical = PRODUCT_COLUMN_VOCABULARY.get(label)
        if label and field_ref and canonical:
            aliases.setdefault(str(canonical), field_ref)
    return aliases


def _apply_formulas_to_payload(
    region: dict[str, Any], payload: dict[str, Any]
) -> None:
    """执行**受控公式**（受限 AST 求值），给表格产出派生列。"""
    data = region.get("data") or {}
    formulas = data.get("formulas")
    if not isinstance(formulas, list) or not formulas:
        return
    from app.services.compute_config_service import evaluate_formula

    rows = payload.get("rows")
    if not isinstance(rows, list):
        return
    aliases = _canonical_field_aliases(region)
    for formula in formulas:
        if not isinstance(formula, dict):
            continue
        output_field = str(formula.get("outputField") or "").strip()
        if not output_field:
            continue
        # 结果落到哪一列：写的是口径名就落到那一列的取值键上，
        # 写的是新名字就作为新的一列进载荷。
        target_key = aliases.get(output_field, output_field)
        for row in rows:
            if not isinstance(row, dict):
                continue
            scope: dict[str, Any] = dict(row)
            for canonical, column_key in aliases.items():
                if canonical not in scope and column_key in row:
                    scope[canonical] = row[column_key]
            row[target_key] = evaluate_formula(formula, scope)


def _apply_computation_to_payload(
    region: dict[str, Any],
    payload: dict[str, Any],
    *,
    computation: Mapping[str, Any] | None = None,
    source: str = "",
) -> None:
    """把**计算策略**落到载荷上（舍入 / 缺失合并）。

    除零返回 ``null`` 时**不伪造 0**。

    ``computation`` 传进来的是**生效的策略**：区域自己有就用自己的，
    没有就用报表默认（``defaults.computation``）—— 报表默认不是摆着看的。
    """
    data = region.get("data") or {}
    if computation is None:
        computation = data.get("computation")
    if not isinstance(computation, dict):
        return
    from app.services.compute_config_service import apply_rounding

    rounding = str(computation.get("rounding") or "").strip().upper()
    merge = str(computation.get("missingMerge") or "KEEP_NULL").strip().upper()
    if not rounding and merge == "KEEP_NULL":
        return
    for rows_key in ("rows", "points"):
        for row in payload.get(rows_key) or []:
            if not isinstance(row, dict):
                continue
            for key, value in list(row.items()):
                if value is None:
                    if merge == "SUM_AS_ZERO":
                        row[key] = 0
                    continue
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    continue
                if rounding:
                    row[key] = apply_rounding(float(value), rounding)
    metrics = payload.get("metrics")
    if isinstance(metrics, list):
        for item in metrics:
            if not isinstance(item, dict):
                continue
            value = item.get("value")
            if isinstance(value, (int, float)) and not isinstance(value, bool) and rounding:
                item["value"] = apply_rounding(float(value), rounding)
    payload["computation"] = {"policy": dict(computation), "source": source}


def _effective_quality_policy(
    definition: dict[str, Any], region: dict[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    """这个区域**生效**的质量策略。

    区域自己有就用自己的（区域覆盖不被报表默认改写）；没有就继承
    **报表默认**（``defaults.quality``）。返回 ``(策略, 来源)``。
    """
    from app.services.compute_config_service import QUALITY_REPORT_KEY

    data = region.get("data") or {}
    policy = data.get(QUALITY_REPORT_KEY)
    if isinstance(policy, dict) and policy:
        return policy, "REGION"
    defaults = definition.get("defaults") or {}
    policy = defaults.get(QUALITY_REPORT_KEY)
    if isinstance(policy, dict) and policy:
        return policy, "REPORT_DEFAULT"
    return None, ""


def _effective_computation_policy(
    definition: dict[str, Any], region: dict[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    """这个区域**生效**的计算策略（区域优先，其次报表默认）。"""
    data = region.get("data") or {}
    policy = data.get("computation")
    if isinstance(policy, dict) and policy:
        return policy, "REGION"
    defaults = definition.get("defaults") or {}
    policy = defaults.get("computation")
    if isinstance(policy, dict) and policy:
        return policy, "REPORT_DEFAULT"
    return None, ""


def _apply_quality_policy_to_payload(
    region: dict[str, Any],
    payload: dict[str, Any],
    *,
    policy: Mapping[str, Any],
    source: str,
) -> bool:
    """按**生效的质量策略**处理载荷里的记录，返回**记录有没有变**。

    策略是真的在处理数据（丢行、填格、剔重复、判覆盖率），不是把一个
    字段存下来就算数。执行报告挂在 ``payload["quality"]`` 上。
    """
    from app.services.compute_config_service import (
        IDENTITY_VALUE_TYPES,
        NUMERIC_VALUE_TYPES,
        QUALITY_REPORT_KEY,
        apply_quality_policy,
    )

    component = region.get("component") or {}
    ctype = str(component.get("type") or "")
    if ctype not in ("TABLE", "CHART"):
        return False
    rows_key = "rows" if ctype == "TABLE" else "points"
    rows = payload.get(rows_key)
    if not isinstance(rows, list):
        return False

    key_fields: list[str] = []
    numeric_fields: list[str] = []
    try:
        columns = _columns_of(region, _preview_spec(region))
    except Exception:  # noqa: BLE001 - 列解析不了就不猜字段类型
        columns = []
    for column, value_type in zip(columns, _column_value_types(columns)):
        if not isinstance(column, dict):
            continue
        field_ref = str(column.get("fieldRef") or "")
        if not field_ref:
            continue
        if value_type in IDENTITY_VALUE_TYPES:
            key_fields.append(field_ref)
        if value_type in NUMERIC_VALUE_TYPES:
            numeric_fields.append(field_ref)

    processed, report = apply_quality_policy(
        rows,
        policy,
        key_fields=tuple(key_fields),
        numeric_fields=tuple(numeric_fields),
    )
    report["source"] = source
    payload[QUALITY_REPORT_KEY] = report
    if report.get("decision") == "FAILED":
        raise SimulatedDataError(
            "QUALITY_FAILED",
            str(report.get("note") or "质量策略判定本次不出结果。"),
        )
    if len(processed) == len(rows) and processed == rows:
        return False
    payload[rows_key] = processed
    return True


def _resolve_report_scope(definition: dict[str, Any]) -> dict[str, Any]:
    """报表默认对象范围（协议 ``ReportDefaults.scope``）。"""
    from app.services.report_context_service import report_scope

    return report_scope(definition)


def _resolve_region_scope(
    definition: dict[str, Any], region: dict[str, Any]
) -> dict[str, Any]:
    """区域**生效**的对象范围（报表默认 + 区域收窄）。

    收窄不合法（扩大）时**沿用报表默认范围**并把问题记在诊断里 ——
    取数层不能因为口径写错就取不到数。
    """
    from app.services.report_context_service import ReportContextError, resolve_scope

    try:
        return resolve_scope(definition, region)
    except ReportContextError:
        return _resolve_report_scope(definition)


def _result_filters(region: dict[str, Any]) -> list[dict[str, Any]]:
    """区域的**计算结果过滤**（协议 ``data.resultFilters``）。

    与原始数据过滤（取数前）与展示过滤（渲染时）是**三件不同的事**：
    这一层在**计算之后**作用于指定输出，形成该区域的最终结果。
    """
    data = region.get("data") or {}
    result_filters = data.get("resultFilters") or {}
    if not isinstance(result_filters, dict):
        return []
    for output_ref in ("main",):
        conditions = result_filters.get(output_ref)
        if isinstance(conditions, list):
            return [c for c in conditions if isinstance(c, dict)]
    for conditions in result_filters.values():
        if isinstance(conditions, list):
            return [c for c in conditions if isinstance(c, dict)]
    return []


def _apply_result_filter(
    rows: list[dict[str, Any]], conditions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """按**计算结果过滤**裁剪结果行（计算之后才发生）。"""
    if not conditions:
        return rows
    return [
        row
        for row in rows
        if all(_matches_condition(row, condition) for condition in conditions)
    ]


def _week_start_of(definition: dict[str, Any], region: dict[str, Any]) -> str:
    """自然周的**首日**（区域窗口规格优先，否则报表默认；默认周一）。"""
    for source in (region, definition):
        context = source.get("context") if isinstance(source, dict) else None
        if not isinstance(context, dict):
            context = {}
        window = context.get("timeWindow")
        if not isinstance(window, dict):
            defaults = source.get("defaults") if isinstance(source, dict) else None
            window = (defaults or {}).get("timeWindow") if isinstance(defaults, dict) else None
        if not isinstance(window, dict):
            continue
        value = window.get("value") if isinstance(window.get("value"), dict) else window
        if isinstance(value, dict) and value.get("weekStart"):
            return str(value["weekStart"]).strip().upper()
    return "MONDAY"


def _build_base(
    definition: dict[str, Any],
    ctx: _Context,
    *,
    scope: dict[str, Any] | None = None,
    object_set: list[str] | None = None,
    parameter_filter: dict[str, Any] | None = None,
) -> _Base:
    """同一对象范围 + 同一时间窗的**共同基础数据**。

    能耗总量、设备明细按同一份日快照累加，再统一舍入——所以卡片、表格、
    趋势用的是同一套数，不会各造各的。

    ``scope`` 是**生效的对象范围**（报表默认 + 区域收窄）：
    范围收窄与原始数据过滤一样，缩小**对象集合** —— 卡片、设备表、趋势
    一起缩小，三者的和才不会各算各的。

    ``object_set`` 是**这一期自己的对象集合**（协议 ``ComparisonSpec.cohort``
    = ``PER_PERIOD_OBJECT_SET``）：两期各用自己的对象集合时，比较期要传
    它自己那一份 —— 否则两期算的是同一批对象，口径名存实亡。

    ``parameter_filter`` 是**运行参数**的对象集合收窄（``FILTER_PARAMETER``
    的业务效果）：参数值里的设备 id / 设备名真的把设备集合收窄 ——
    与 ``scope`` 收窄走**同一条路径**（设备层过滤 + 合计跟着收窄 +
    趋势按同一比例缩放），所以卡片合计与设备表求和始终相等。
    """
    room_id = room_id_of_definition(definition)
    room_name = resolve_room_name(room_id)
    entries = _day_entries(ctx, room_id, room_name)

    total = sum(entry.snapshot.totalEnergyKwh * entry.fraction for entry in entries)

    device_ids = [d["deviceId"] for d in ROOM_A_DEVICES]
    device_names = {d["deviceId"]: d["deviceName"] for d in ROOM_A_DEVICES}
    device_types = {d["deviceId"]: d.get("deviceType", "") for d in ROOM_A_DEVICES}
    raw_devices: list[float] = []
    for device_id in device_ids:
        amount = 0.0
        for entry in entries:
            for row in entry.snapshot.deviceRanking:
                if row.deviceId == device_id:
                    amount += row.energyKwh * entry.fraction
        raw_devices.append(amount)
    # 总量先定死（1 位小数），设备行再按它归一 —— 卡片与表格的和才严格相等。
    total = round(total, 1)
    rounded_devices = _round_to_total(raw_devices, total, ndigits=1)

    devices = [
        {
            "deviceId": device_id,
            "deviceName": device_names.get(device_id, device_id),
            "deviceType": device_types.get(device_id, ""),
            "energyKwh": rounded_devices[index],
        }
        for index, device_id in enumerate(device_ids)
    ]
    devices.sort(key=lambda row: row["energyKwh"], reverse=True)

    # 报表口径的过滤：缩小**对象范围**。卡片、设备表、趋势一起缩小，
    # 三者的和才不会各算各的。
    room_total = total
    # 第七批：**这一期自己的对象集合**。它同样缩小对象集合，合计跟着缩小。
    if object_set is not None:
        allowed = {str(item) for item in object_set}
        devices = [
            row for row in devices if str(row.get("deviceId")) in allowed
        ]
        total = round(sum(row["energyKwh"] for row in devices), 1)
    # 第七批：**运行参数**收窄对象集合（``FILTER_PARAMETER``）。
    #
    # 标识既可能是 ``deviceId`` 也可能是 ``deviceName`` —— 先按 id 认，
    # 再按名字认。多个参数之间 **AND**（与范围选择器同一套语义）。
    if parameter_filter is not None:
        groups = parameter_filter.get("groups") or []
        if groups:
            devices = [
                row
                for row in devices
                if all(
                    str(row.get("deviceId")) in group
                    or str(row.get("deviceName")) in group
                    for group in groups
                )
            ]
            total = round(sum(row["energyKwh"] for row in devices), 1)
    filters = _report_filters(definition)
    if filters:
        devices = [
            row
            for row in devices
            if all(_matches_condition(row, condition) for condition in filters)
        ]
        total = round(sum(row["energyKwh"] for row in devices), 1)
    # 第五批：**生效的对象范围**（协议 §7.1）。范围收窄同样是收窄对象集合，
    # 合计跟着收窄 —— 不是只藏表格行。
    effective_scope = scope if isinstance(scope, dict) else {}
    if effective_scope.get("selectors"):
        from app.services.report_context_service import scope_matches

        devices = [
            row for row in devices if scope_matches(effective_scope, row)
        ]
        total = round(sum(row["energyKwh"] for row in devices), 1)
    scale = (total / room_total) if room_total > 0 else 0.0

    return _Base(
        total_kwh=total,
        devices=devices,
        window_label=_window_label(ctx, entries),
        days=entries,
        scale=scale,
    )


def _window_label(ctx: _Context, entries: list[_DayEntry]) -> str:
    """窗口标签：单日「某天 全天」，多日「首日 ~ 末日（N 天）」。"""
    if not entries:
        return ""
    days = [entry.day.isoformat() for entry in entries]
    if len(days) == 1:
        return f"{days[0]} 全天"
    return f"{days[0]} ~ {days[-1]}（{len(days)} 天）"


def _segments(
    start: datetime, end: datetime, step: timedelta, tz: ZoneInfo
) -> list[tuple[datetime, datetime]]:
    """在**真实时间轴**上切段（不是墙上时钟）。

    夏令时那天，本地自然日可能是 23 或 25 小时：在 UTC 上步进才能得到
    真实时长，桶数自然等于实际窗口长度，不会写死 24。
    """
    segments: list[tuple[datetime, datetime]] = []
    cursor = start.astimezone(dt_timezone.utc)
    stop = end.astimezone(dt_timezone.utc)
    while cursor < stop:
        nxt = min(cursor + step, stop)
        segments.append((cursor.astimezone(tz), nxt.astimezone(tz)))
        cursor = nxt
    return segments


#: 每周首日的**星期序号**（``date.weekday()``：周一 = 0）。
_WEEK_START_INDEX: dict[str, int] = {
    "MONDAY": 0,
    "TUESDAY": 1,
    "WEDNESDAY": 2,
    "THURSDAY": 3,
    "FRIDAY": 4,
    "SATURDAY": 5,
    "SUNDAY": 6,
}

#: 周期序号的原点日（1970-01-01 是星期四）。
_PERIOD_ORIGIN = date(1970, 1, 1)


def _week_start_index(week_start: str) -> int:
    return _WEEK_START_INDEX.get(str(week_start or "MONDAY").strip().upper(), 0)


def _period_index(day: date, unit: str, week_start: str) -> int:
    """某个自然日落在**第几个周期**里（周期序号可跨年比较）。"""
    if unit == "WEEK":
        shift = (_PERIOD_ORIGIN.weekday() - _week_start_index(week_start)) % 7
        return ((day - _PERIOD_ORIGIN).days + shift) // 7
    if unit == "MONTH":
        return day.year * 12 + (day.month - 1)
    if unit == "QUARTER":
        return day.year * 4 + ((day.month - 1) // 3)
    if unit == "YEAR":
        return day.year
    raise SimulatedDataError(
        "UNRESOLVED_GRAIN", f"不支持的自然周期粒度：{unit!r}"
    )


def _period_bounds(index: int, unit: str, week_start: str) -> tuple[date, date]:
    """第 ``index`` 个自然周期的 ``[start, end)`` 日期边界（真实历法边界）。

    闰月 / 跨年都按真实日历走：2 月桶的结束是 3 月 1 日（闰年 29 天），
    年桶的结束是次年 1 月 1 日。
    """
    if unit == "WEEK":
        shift = (_PERIOD_ORIGIN.weekday() - _week_start_index(week_start)) % 7
        start = _PERIOD_ORIGIN + timedelta(days=index * 7 - shift)
        return start, start + timedelta(days=7)
    if unit == "MONTH":
        year, month = divmod(index, 12)
        start = date(year, month + 1, 1)
        next_year, next_month = divmod(index + 1, 12)
        return start, date(next_year, next_month + 1, 1)
    if unit == "QUARTER":
        year, quarter = divmod(index, 4)
        start = date(year, quarter * 3 + 1, 1)
        next_year, next_quarter = divmod(index + 1, 4)
        return start, date(next_year, next_quarter * 3 + 1, 1)
    if unit == "YEAR":
        return date(index, 1, 1), date(index + 1, 1, 1)
    raise SimulatedDataError(
        "UNRESOLVED_GRAIN", f"不支持的自然周期粒度：{unit!r}"
    )


def _day_spans(ctx: _Context, base: _Base) -> list[tuple[datetime, datetime]]:
    """窗口覆盖到的每个本地自然日的边界。"""
    tz = ctx.tz
    spans: list[tuple[datetime, datetime]] = []
    for entry in base.days:
        day_start = datetime.combine(entry.day, time(0, 0), tzinfo=tz)
        day_end = datetime.combine(
            entry.day + timedelta(days=1), time(0, 0), tzinfo=tz
        )
        spans.append((day_start, day_end))
    return spans


def _day_buckets(ctx: _Context, base: _Base) -> list[_Bucket]:
    """``DAY`` 粒度：每个本地自然日一个桶（**现状保留**）。

    桶的边界是**真实自然日**（不是窗口起点）；窗口没覆盖满的那一天，
    数值按覆盖比例折算。
    """
    tz = ctx.tz
    raw: list[float] = []
    spans: list[tuple[datetime, datetime, float]] = []
    for entry in base.days:
        day_start = datetime.combine(entry.day, time(0, 0), tzinfo=tz)
        day_end = datetime.combine(
            entry.day + timedelta(days=1), time(0, 0), tzinfo=tz
        )
        raw.append(entry.snapshot.totalEnergyKwh * entry.fraction)
        spans.append((day_start, day_end, entry.fraction))
    values = _round_to_total(
        [value * base.scale for value in raw], base.total_kwh, ndigits=1
    )
    return [
        _Bucket(start=start, end=min(end, ctx.end), hours=_hours_between(start, min(end, ctx.end)),
                energy=value)
        for (start, end, _fraction), value in zip(spans, values)
    ]


def _fixed_step_spans(
    ctx: _Context, unit: str, *, step: int, alignment: str
) -> list[tuple[datetime, datetime]]:
    """**固定步长**粒度（秒 / 分 / 时）的桶边界。

    * ``CALENDAR``：桶边界对齐到**历法单位边界**（15 分钟桶对齐到
      00 / 15 / 30 / 45；网格以**本地自然日**为零点，逐日重画）。
    * ``WINDOW_START``：桶边界**从窗口起点**开始对齐（``ctx.start``
      就是第一桶的起点），之后按步长等分。
    """
    tz = ctx.tz
    unit_seconds = _GRAIN_UNIT_SECONDS[unit]
    if alignment == "WINDOW_START":
        return _segments(
            ctx.start, ctx.end, timedelta(seconds=unit_seconds * step), tz
        )
    units_per_day = _GRAIN_UNITS_PER_DAY[unit]
    spans: list[tuple[datetime, datetime]] = []
    day = ctx.start.astimezone(tz).date()
    last_day = (ctx.end - timedelta(microseconds=1)).astimezone(tz).date()
    while day <= last_day:
        day_start = datetime.combine(day, time(0, 0), tzinfo=tz)
        next_day = day + timedelta(days=1)
        day_end = datetime.combine(next_day, time(0, 0), tzinfo=tz)
        boundaries = [
            day_start + timedelta(seconds=index * step * unit_seconds)
            for index in range(0, units_per_day // step)
        ]
        boundaries.append(day_end)
        for left, right in zip(boundaries, boundaries[1:]):
            if right > ctx.start and left < ctx.end:
                spans.append((left, right))
        day = next_day
    return spans


def _shape_energy(entry: _DayEntry, start: datetime, end: datetime, tz: ZoneInfo) -> float:
    """按**小时形状**积分出一段时间的能耗（kWh）。

    小时形状是「每个本地钟点的整点能耗」；这里按**真实时长**积分，
    所以半个钟点只算一半 —— 桶的数值与它的时长严格对应。
    """
    shape = [point.energyKwh for point in entry.snapshot.hourlyTrend]
    if not shape:
        return 0.0
    total = 0.0
    cursor = start.astimezone(dt_timezone.utc)
    stop = end.astimezone(dt_timezone.utc)
    while cursor < stop:
        local = cursor.astimezone(tz)
        index = min(23, max(0, local.hour))
        # **fold 必须跟着带上**（夏令时结束日本地 1:00 出现两次）：
        # 丢掉 fold 的话，第二次 1:00（-05:00）会被构造成第一次 1:00
        # （-04:00）——换算回 UTC 后 ``hour_end <= cursor``，光标倒退，
        # 这里就死循环了（实测：美国纽约 2026-11-01 挂死）。
        # ``datetime.combine`` 不收 fold 参数 → 先 combine 再 replace。
        hour_start = datetime.combine(local.date(), time(local.hour, 0), tzinfo=tz)
        if local.fold:
            hour_start = hour_start.replace(fold=local.fold)
        hour_end = hour_start.astimezone(dt_timezone.utc) + timedelta(hours=1)
        segment_end = min(stop, hour_end)
        if segment_end <= cursor:
            # 兜底：任何情况下光标都必须前进。
            segment_end = min(stop, cursor + timedelta(minutes=30))
        hours = (segment_end - cursor).total_seconds() / 3600.0
        total += shape[index] * hours
        cursor = segment_end
    return total


def _fixed_step_buckets(
    ctx: _Context, base: _Base, spans: list[tuple[datetime, datetime]]
) -> list[_Bucket]:
    """固定步长桶的数值：按小时形状积分，再归一到总量。"""
    tz = ctx.tz
    raw_values: list[float] = []
    for left, right in spans:
        covered_start = max(left, ctx.start)
        covered_end = min(right, ctx.end)
        if covered_end <= covered_start:
            raw_values.append(0.0)
            continue
        value = 0.0
        for entry in base.days:
            day_start = datetime.combine(entry.day, time(0, 0), tzinfo=tz)
            day_end = datetime.combine(
                entry.day + timedelta(days=1), time(0, 0), tzinfo=tz
            )
            overlap_start = max(covered_start, day_start)
            overlap_end = min(covered_end, day_end)
            if overlap_end <= overlap_start:
                continue
            value += _shape_energy(entry, overlap_start, overlap_end, tz)
        raw_values.append(value)
    values = _round_to_total(
        [value * base.scale for value in raw_values], base.total_kwh, ndigits=1
    )
    buckets: list[_Bucket] = []
    for (left, right), value in zip(spans, values):
        end = min(right, ctx.end)
        buckets.append(
            _Bucket(
                start=left,
                end=end,
                hours=_hours_between(left, end),
                energy=value,
            )
        )
    return buckets


def _calendar_period_spans(
    ctx: _Context, unit: str, *, step: int, week_start: str
) -> list[tuple[datetime, datetime]]:
    """自然历法周期桶的边界（WEEK / MONTH / QUARTER / YEAR）。

    桶的边界是**真实历法边界**（周一 / 1 号 / 季度首月 1 号 / 1 月 1 日）；
    ``step`` 表示**几个连续周期**合成一个桶。
    """
    tz = ctx.tz
    start_date = ctx.start.astimezone(tz).date()
    index = _period_index(start_date, unit, week_start)
    spans: list[tuple[datetime, datetime]] = []
    while True:
        group_start, _ = _period_bounds(index, unit, week_start)
        next_index = index + max(1, step)
        # 这一组的**结束** = 下一组的开始（真实历法边界）。
        group_end, _ = _period_bounds(next_index, unit, week_start)
        left = datetime.combine(group_start, time(0, 0), tzinfo=tz)
        right = datetime.combine(group_end, time(0, 0), tzinfo=tz)
        if left >= ctx.end:
            break
        spans.append((left, right))
        index = next_index
    return spans


def _aggregate_day_buckets(
    ctx: _Context,
    base: _Base,
    day_buckets: list[_Bucket],
    spans: list[tuple[datetime, datetime]],
) -> list[_Bucket]:
    """把**日桶**聚合成周期桶（自然历法）。"""
    buckets: list[_Bucket] = []
    for left, right in spans:
        end = min(right, ctx.end)
        energy = 0.0
        for bucket in day_buckets:
            if bucket.start < end and bucket.end > left:
                energy += bucket.energy
        buckets.append(
            _Bucket(start=left, end=end, hours=_hours_between(left, end), energy=energy)
        )
    values = _round_to_total(
        [bucket.energy for bucket in buckets], base.total_kwh, ndigits=1
    )
    return [
        _Bucket(start=bucket.start, end=bucket.end, hours=bucket.hours, energy=value)
        for bucket, value in zip(buckets, values)
    ]


def _group_day_buckets(
    ctx: _Context, base: _Base, day_buckets: list[_Bucket], *, step: int
) -> list[_Bucket]:
    """``DAY`` 粒度的步长：每 ``step`` 个自然日一个桶。"""
    if step <= 1:
        return day_buckets
    spans: list[tuple[datetime, datetime]] = []
    for index in range(0, len(day_buckets), step):
        group = day_buckets[index : index + step]
        if not group:
            break
        spans.append((group[0].start, group[-1].end))
    return _aggregate_day_buckets(ctx, base, day_buckets, spans)


def _buckets_for_grain(
    ctx: _Context,
    base: _Base,
    grain: str,
    *,
    step: int = 1,
    alignment: str = "CALENDAR",
    week_start: str = "MONDAY",
) -> list[_Bucket]:
    """按粒度切桶（**九种粒度** + 步长 + 对齐）。

    粒度规则（取值域只从契约读）：

    ======  ========================================================
    粒度    分桶规则
    ======  ========================================================
    RAW     **不造时间桶**（返回空列表）—— 上层走「原始记录」路径。
    SECOND  固定步长（``step`` 秒），按 ``alignment`` 决定首桶对齐。
    MINUTE  固定步长（``step`` 分钟），按 ``alignment`` 决定首桶对齐。
    HOUR    固定步长（``step`` 小时），按 ``alignment`` 决定首桶对齐。
    DAY     每个**本地自然日**一个桶（步长 = 几个自然日）。
    WEEK    自然周（周首日与 ``week_start`` 一致，默认周一）。
    MONTH   自然月（闰月按真实日历，2 月桶 28/29 天）。
    QUARTER 自然季度（一年 4 个）。
    YEAR    自然年（跨年正确）。
    ======  ========================================================

    **对齐**只对固定步长粒度有意义：

    * ``CALENDAR`` —— 桶边界对齐到**历法单位边界**（15 分钟桶 →
      00 / 15 / 30 / 45）；网格以本地自然日为零点。
    * ``WINDOW_START`` —— 桶边界**从窗口起点**开始（``ctx.start`` 就是
      第一桶起点），之后按步长等分。

    窗口是**左闭右开** ``[start, end)``；桶**不得越过窗口右端**
    （最后一个桶的 end 会截到 ``ctx.end``）。
    """
    unit = _normalize_grain(grain) or "DAY"
    if unit == "RAW":
        # 原始记录粒度**不造时间桶**：上层（图表等）走「原始记录」路径。
        return []
    step_value = max(1, int(step or 1))
    alignment_value = str(alignment or "CALENDAR").strip().upper()

    if unit in FIXED_STEP_GRAINS:
        spans = _fixed_step_spans(
            ctx, unit, step=step_value, alignment=alignment_value
        )
        return _fixed_step_buckets(ctx, base, spans)

    day_buckets = _day_buckets(ctx, base)
    if unit == "DAY":
        return _group_day_buckets(ctx, base, day_buckets, step=step_value)
    spans = _calendar_period_spans(
        ctx, unit, step=step_value, week_start=week_start
    )
    return _aggregate_day_buckets(ctx, base, day_buckets, spans)


def _bucket_powers(base: _Base, buckets: list[_Bucket], seed: str = "") -> list[float]:
    """每个桶的平均功率（kW），**按真实时长**换算。

    功率趋势的积分必须回到总耗电，所以先给桶能耗，再除以时长得到功率，
    加一点确定性噪声后再整体缩放，最后把尾差补回最后一个桶——
    这样 ``Σ(功率 × 时长)`` 与总量一致。
    """
    powers: list[float] = []
    for index, bucket in enumerate(buckets):
        hours = bucket.hours if bucket.hours > 0 else 1.0
        average = bucket.energy / hours
        noise = hash_float(f"power/{seed or base.window_label}/{index}", 0.88, 1.12)
        powers.append(average * noise)
    integral = sum(p * (b.hours if b.hours > 0 else 1.0) for p, b in zip(powers, buckets))
    if integral > 0 and buckets:
        scale = base.total_kwh / integral
        powers = [round(p * scale, 3) for p in powers]
        residual = base.total_kwh - sum(
            p * (b.hours if b.hours > 0 else 1.0) for p, b in zip(powers, buckets)
        )
        if buckets:
            last_hours = buckets[-1].hours if buckets[-1].hours > 0 else 1.0
            powers[-1] = round(powers[-1] + residual / last_hours, 6)
    return powers


# ---------------------------------------------------------------- 区域语义


def _preview_spec(region: dict[str, Any]) -> dict[str, Any]:
    binding = region.get("templateBinding") or {}
    spec = binding.get("previewSpec") if isinstance(binding, dict) else None
    return spec if isinstance(spec, dict) else {}


#: 容器组件类型：容器**不造数**、**不进载荷**，它只是排版与阅读顺序的组织者。
CONTAINER_COMPONENT_TYPE = "CONTAINER"


def is_container_region(region: dict[str, Any]) -> bool:
    """这个区域是不是**容器**（分组）。

    容器只管排列与阅读顺序：它没有数据、没有统计口径，
    因此造数与载荷两层都**跳过它**，只递归它的 ``children``。
    """
    component = region.get("component") or {}
    if not isinstance(component, dict):
        return False
    return str(component.get("type") or "").upper() == CONTAINER_COMPONENT_TYPE


def effective_simulation_identity(region: dict[str, Any]) -> str:
    """这个区域的**数据身份**（契约 0002 §2）。

    新身份 = ``templateBinding.previewSpec.simulationIdentity``；
    老卡片没有这个字段 → **回退成它原来的区域 id**，
    所以老卡片的种子与改造前完全一致（数值不漂）。

    **绑定层的 ``templateBinding.simulationIdentity`` 是第二个出处**：
    复制件把源身份写在绑定层（**不碰** ``previewSpec``）——
    老卡片被复制时不必凭空造一个空壳 ``previewSpec``（空壳会让
    ``adapt_preview_spec`` 的回退路径绕过去 → 整批丢数），
    复制件与源件读到的却是**同一个身份** → 数值一致。

    展示 id（``region["id"]``）与数据身份**分开**：
    复制件换展示 id、沿用数据身份 → 复制件与源件数值一致。
    """
    binding = region.get("templateBinding") or {}
    if not isinstance(binding, dict):
        binding = {}
    identity = str(_preview_spec(region).get("simulationIdentity") or "").strip()
    if not identity:
        identity = str(binding.get("simulationIdentity") or "").strip()
    if identity:
        return identity
    return str(region.get("id") or "")


def _column_formats(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """表格载荷里**每一列自己的格式**：``{fieldRef: format}``。

    显示串**按列自己的格式优先**，列没声明才回落到区域格式 ——
    区域级设了 ``DATE`` 之后，同区域的数值列不该也被按日期渲染
    （那不是显示，是语义错）。
    """
    formats: dict[str, dict[str, Any]] = {}
    columns = payload.get("columns")
    if not isinstance(columns, list):
        return formats
    for column in columns:
        if not isinstance(column, dict):
            continue
        field_ref = str(column.get("fieldRef") or "").strip()
        fmt = column.get("format")
        if not field_ref or not isinstance(fmt, dict) or not fmt:
            continue
        formats[field_ref] = fmt
    return formats


def _display_cell(
    value: Any, region_format: dict[str, Any], column_format: dict[str, Any]
) -> Any:
    """一格的显示串：**列级优先**，列没声明的键回落到区域级。

    两边都没有格式 → **原值**（这一列没有格式约定，就显示原值，
    不替它编一个显示串）。
    """
    effective = {**region_format, **column_format}
    if not effective:
        return value
    return format_display_value(value, effective)


def _item_format(region_format: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """区域格式落到**某一个指标项**上时用的那份格式。

    区域格式里的 ``unitLabel`` 是**这张卡**的单位，不该顺手改掉
    **别的指标项**的单位：指标卡上除主指标外还有别的指标（卡片追加过
    指标时清单里有好几项），把主指标的单位（台）写到 kWh 那一项头上，
    显示出来就是「3,033 台」这种不像话的数字。

    所以：**这一项自己声明了单位**时，区域格式的单位标签让位给这一项的
    单位；其余显示约定（精度、千分位）照旧由区域格式说了算。
    """
    item_unit = str(item.get("unit") or "").strip()
    label = str(region_format.get("unitLabel") or "").strip()
    if not item_unit or not label or label == item_unit:
        return region_format
    return {key: value for key, value in region_format.items() if key != "unitLabel"}


def _attach_authoritative_format(
    payload: dict[str, Any], region: dict[str, Any]
) -> dict[str, Any]:
    """把该区域的**权威格式**挂进载荷，并按它算出显示串。

    契约 0002 §3.5：显示格式走**权威格式**，
    **不通过改数据精度或改统计结果实现外观格式** —— 所以：

    - ``payload["format"]`` = 该区域的权威格式（``SET_FORMAT`` 写的那一份）；
    - ``payload["value"] / rows / points`` **一个字节都不动**（底层值原样）；
    - 显示串另开字段：``displayValue``（指标卡主值与逐项指标）、
      ``displayRows``（表格逐格）、``displayXLabels``（图表横轴）。

    **表格逐格按列自己的格式优先**（列没声明才回落到区域格式）：
    区域级是兜底，列级才是这一列的 —— 否则区域级一设 ``DATE``，
    同区域的数值列也跟着被按日期渲染。

    **区域没有格式时，列自己的格式照样生效**（第三轮 R07）：
    列级格式是这一列**自己**声明的，不该因为区域级是空的就整批不算 ——
    否则页面显示裸 ISO 串 / 裸数值。
    区域级与列级**都没有**时：不产出显示串（与改造前一致）。

    没有格式的区域照样带 ``format``（空对象）—— 载荷结构是**封闭**的，
    前端按同一个字段读，不用猜有没有。
    """
    fmt = region_authoritative_format(region)
    # 单位转换后，显示串的单位标签必须**跟着换**（实测缺陷，run9 第 14 步）：
    # 数值已经按系数换算（15947.8 kWh → 15.9），但显示串还挂着定义里的
    # 「kWh」——页面显示「15.9 kWh」，数字与单位对不上。
    # 换算的目标单位就是这一区域此刻该用的单位。
    conversion = (region.get("data") or {}).get("unitConversion")
    target_unit = ""
    if isinstance(conversion, dict):
        target_unit = str(conversion.get("to") or "").strip()
        if target_unit:
            fmt = {**fmt, "unitLabel": target_unit}
    payload["format"] = fmt

    # 指标卡与图表横轴**只有区域级**格式可用（没有列的概念）。
    if fmt:
        if "value" in payload:
            payload["displayValue"] = format_display_value(
                payload.get("value"), fmt, unit=str(payload.get("unit") or "")
            )
        metrics = payload.get("metrics")
        if isinstance(metrics, list):
            for item in metrics:
                if not isinstance(item, dict) or "value" not in item:
                    continue
                if target_unit:
                    # 这一项自己的单位标签也换过来：载荷里不能一个字段说
                    # MWh、另一个字段还写 kWh。
                    item_format = item.get("format") if isinstance(item.get("format"), dict) else {}
                    item_format["unitLabel"] = target_unit
                    item["format"] = item_format
                item["displayValue"] = format_display_value(
                    item.get("value"),
                    _item_format(fmt, item),
                    unit=str(item.get("unit") or ""),
                )
    rows = payload.get("rows")
    if isinstance(rows, list):
        column_formats = _column_formats(payload)
        # 有区域格式**或**有列格式，才算显示串（两边都没有 = 不产出）。
        if fmt or column_formats:
            payload["displayRows"] = [
                {
                    str(key): _display_cell(
                        value, fmt, column_formats.get(str(key), {})
                    )
                    for key, value in row.items()
                }
                for row in rows
                if isinstance(row, dict)
            ]
    x_field = str(payload.get("xField") or "")
    points = payload.get("points")
    if fmt and x_field and isinstance(points, list):
        payload["displayXLabels"] = [
            format_display_value(point.get(x_field), fmt)
            for point in points
            if isinstance(point, dict)
        ]
    return payload


def _iter_leaf_regions(regions: Any) -> Any:
    """按阅读顺序产出**要造数的叶子区域**。

    容器（分组）本身跳过，递归它的 ``children``；老平面定义没有
    ``children`` 时，产出结果与改造前**逐条一致**。

    **重复区（REPEATER）自己是一个叶子**（它产出一组载荷）；
    它的 ``children`` 是**子模板** —— 每一组各渲染一次，
    不是独立区域，所以**不单独造数**。
    """
    if not isinstance(regions, list):
        return
    for region in regions:
        if not isinstance(region, dict):
            raise SimulatedDataError(
                "INVALID_DEFINITION", "regions 里存在不是对象的区域定义。"
            )
        if is_container_region(region):
            yield from _iter_leaf_regions(region.get("children"))
            continue
        if is_repeater_region(region):
            yield region
            continue
        yield region


def _binding_metric_refs(region: dict[str, Any]) -> set[str]:
    """区域既有执行绑定里出现的指标引用。"""
    refs: set[str] = set()
    binding = region.get("binding") or {}
    if isinstance(binding, dict):
        refs.update(str(r) for r in (binding.get("metricRefs") or []))
    data = region.get("data") or {}
    nodes = ((data.get("pipeline") or {}).get("nodes") or []) if isinstance(data, dict) else []
    for node in nodes:
        if isinstance(node, dict) and node.get("metricRef"):
            refs.add(str(node["metricRef"]))
    return refs


def _region_filters(region: dict[str, Any]) -> list[dict[str, Any]]:
    """区域 pipeline 里的过滤条件。"""
    data = region.get("data") or {}
    nodes = ((data.get("pipeline") or {}).get("nodes") or []) if isinstance(data, dict) else []
    for node in nodes:
        if isinstance(node, dict) and node.get("type") == "FILTER":
            return [c for c in (node.get("conditions") or []) if isinstance(c, dict)]
    return []


def _report_filters(definition: dict[str, Any]) -> list[dict[str, Any]]:
    """报表口径的过滤条件（**原始数据过滤**，取数之前生效）。

    两个来源**合并**：

    * 定义级 ``defaults.preFilters``（协议 ``ReportDefaults.preFilters``）；
    * 区域管道里的 ``FILTER`` 节点（历史定义把过滤写在管道里）。

    两者都是「取数前」的口径：缩小**参与统计的原始数据**，卡片、表格、
    趋势一起缩小 —— 所以三者的和不会各算各的。
    """
    merged: list[dict[str, Any]] = []
    for condition in (definition.get("defaults") or {}).get("preFilters") or []:
        if isinstance(condition, dict):
            merged.append(dict(condition))
    for region in definition.get("regions") or []:
        if not isinstance(region, dict):
            continue
        conditions = _region_filters(region)
        if conditions:
            merged.extend(dict(item) for item in conditions)
            break
    return merged


def _matches_condition(row: dict[str, Any], condition: dict[str, Any]) -> bool:
    """过滤条件是否命中一行（口径与既有预览层一致）。

    认应用内的规范形状 ``{fieldRef, op, values}``，也认协议形状
    ``{left, operator, operands}`` —— 同一件事两种口径会让「过滤已设置，
    但表格还是十行」这种假成功溜过去。
    """
    if not isinstance(condition, dict):
        return True
    field_ref = condition.get("fieldRef")
    operator = condition.get("op")
    values = condition.get("values")
    if not field_ref:
        # 协议形状 → 规范形状（执行端只认一种）。
        left = condition.get("left")
        if isinstance(left, dict):
            field_ref = left.get("fieldRef")
        operator = condition.get("operator") or operator
        if values is None and isinstance(condition.get("operands"), list):
            values = []
            for operand in condition["operands"]:
                if isinstance(operand, dict):
                    values.append(operand.get("value"))
                else:
                    values.append(operand)
    if not field_ref:
        return True
    if values is None:
        values = []
    if not isinstance(values, list):
        values = [values]
    op = str(operator or "IN").upper().replace(" ", "_").replace("-", "_")
    actual = row.get(field_ref)
    if op == "IN":
        return str(actual) in {str(v) for v in values}
    if op == "NOT_IN":
        return str(actual) not in {str(v) for v in values}
    if op == "EQ":
        return str(actual) == str(values[0] if values else "")
    if op == "NE":
        return str(actual) != str(values[0] if values else "")
    try:
        left = float(actual)
        right = float(values[0] if values else 0)
    except (TypeError, ValueError):
        return True
    if op == "GT":
        return left > right
    if op in ("GTE", "GE"):
        return left >= right
    if op == "LT":
        return left < right
    if op in ("LTE", "LE"):
        return left <= right
    return True


def _resolve_kind(region: dict[str, Any], spec: dict[str, Any]) -> str:
    """区域的主展示量身份。

    优先用 03 号票写在 ``previewSpec.kind`` 的量身份；**不按区域标题猜量**。
    历史定义没有 previewSpec 时，退回**既有执行绑定**的指标引用；
    认不出来就是 ``generic``（明确标注为模拟的示例），不因此留空。
    """
    kind = str(spec.get("kind") or "").strip().lower()
    if kind in KNOWN_KINDS:
        return kind
    refs = _binding_metric_refs(region)
    if refs & {METRIC_TOTAL_ENERGY["metricRef"], METRIC_DEVICE_ENERGY["metricRef"]}:
        return KIND_ENERGY
    return KIND_GENERIC


def _region_primary_metric_ref(region: dict[str, Any]) -> str:
    """区域**主指标**绑的目录指标引用（数据管道里的 METRIC 节点）。

    目录内指标的清单项 ``metricKey`` 就是这个引用 —— 靠它就能认出
    「清单里的哪一项是主指标」，不靠位置。
    """
    nodes = ((region.get("data") or {}).get("pipeline") or {}).get("nodes") or []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if str(node.get("type") or "").upper() == "METRIC":
            return str(node.get("metricRef") or "")
    return ""


def _primary_metric_entry(
    region: dict[str, Any], spec: dict[str, Any], kind: str,
) -> dict[str, Any] | None:
    """老式指标卡的**主指标**（``component.metric``）在指标清单里的那一条。

    卡片被**追加过指标**之后，``previewSpec.metrics[]`` 里只有追加的那些，
    主指标不在清单里 —— 载荷就会把追加的那一项当成主指标来渲染，
    单位 / 字段 / 数值全被主指标顶掉（反馈 F02-04：新增的「总告警数」
    显示成 ``5.0 kWh``）。

    所以这里把主指标**按它自己的身份**补成清单的第一条。

    * **只有真绑了字段的单指标卡才有主指标**（``component.metric.fieldRef``）：
      多指标卡里 ``component.metric.label`` 是**卡片标题**、不是某一项指标，
      按它补会补出一条重复项；
    * 「能力待接通」**必须带原因**：原因说不出来就不标（契约：标了就要说得清
      为什么）。
    """
    metric = (region.get("component") or {}).get("metric") or {}
    if not isinstance(metric, dict) or not metric:
        return None
    field_ref = str(metric.get("fieldRef") or "")
    if not field_ref:
        # 没绑字段：认不出主指标是哪一项 —— 不补（宁可少补，也不能造重复项）。
        return None
    label = str(metric.get("label") or "")
    metric_id = str(metric.get("id") or "")
    pending_reason = str(spec.get("pendingReason") or "")
    return {
        "metricKey": kind,
        "label": label or str(region.get("name") or "指标"),
        "kind": kind,
        "unit": str(
            spec.get("unit") or (metric.get("format") or {}).get("unitLabel") or ""
        ),
        "capabilityPending": bool(spec.get("capabilityPending")) and bool(pending_reason),
        "pendingReason": pending_reason or None,
        # **身份**：主指标是谁，靠这几个字段说清 —— 载荷层按它认主指标，
        # 不按「清单里的第一项」猜。
        "id": metric_id,
        "fieldRef": field_ref,
        "metricRef": _region_primary_metric_ref(region),
    }


def _entry_is_primary(entry: dict[str, Any], primary: dict[str, Any]) -> bool:
    """清单里的这一项是不是就是**主指标**那一条（按身份，不按位置）。"""
    if not isinstance(entry, dict) or not isinstance(primary, dict):
        return False
    primary_field = str(primary.get("fieldRef") or "")
    primary_id = str(primary.get("id") or "")
    primary_label = str(primary.get("label") or "")
    primary_key = str(primary.get("metricKey") or "")
    primary_ref = str(primary.get("metricRef") or "")
    if primary_field and (
        str(entry.get("fieldRef") or "") == primary_field
        or str(entry.get("metricKey") or "") == primary_field
    ):
        return True
    if primary_id and str(entry.get("id") or "") == primary_id:
        return True
    if primary_label and str(entry.get("label") or "") == primary_label:
        return True
    # 目录内指标：清单项的 ``metricKey`` 就是目录指标引用。
    if primary_ref and str(entry.get("metricKey") or "") == primary_ref:
        return True
    # 老式形状：主指标在清单里的 ``metricKey`` 就是区域量身份。
    if primary_key and str(entry.get("metricKey") or "") == primary_key:
        return True
    return False


def _resolve_metrics(
    region: dict[str, Any],
    spec: dict[str, Any],
    kind: str,
    *,
    columns: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """区域的指标清单（多指标消费 ``metrics[]``，不是只看主量）。

    描述侧的三个字段（``bindingKind`` / ``simulatedId`` /
    ``deterministicScope``）**原样带过来** —— 载荷层照着它们说清「这一项
    是目录内指标还是目录外模拟」。

    **合并**（与列同一套口径）：

    - ``previewSpec.metrics[]`` 是**底**；
    - 卡片的老式**主指标**（``component.metric``）**也要在清单里** ——
      卡片被追加过指标时清单里只有追加的那些，不补回去的话主指标会被
      挤掉，追加的那一项反而继承主指标的单位 / 字段（反馈 F02-04）；
    - 列里声明了、清单里**还没有**的**目录外指标**追加进来 ——
      目录外指标也要出现在 ``metrics[]`` 里，不能只活在列上；
    - 占位模式（``displayMode = "placeholder_only"``）的指标标上
      ``placeholderOnly``：只显示名称，**不显示数值**。
    """
    raw_metrics = spec.get("metrics") or []
    metrics: list[dict[str, Any]] = []
    for item in raw_metrics:
        if not isinstance(item, dict):
            continue
        metric_kind = str(item.get("kind") or "").strip().lower()
        if metric_kind not in KNOWN_KINDS:
            metric_kind = kind
        resolved = {
            "metricKey": str(item.get("metricKey") or metric_kind),
            "label": str(item.get("label") or region.get("name") or "指标"),
            "kind": metric_kind,
            "unit": str((item.get("unit") if "unit" in item else spec.get("unit")) or ""),
            "capabilityPending": bool(item.get("capabilityPending")),
            "pendingReason": item.get("pendingReason"),
        }
        for key in ("bindingKind", "simulatedId", "deterministicScope", "displayMode"):
            if key in item:
                resolved[key] = item[key]
        metrics.append(resolved)
    primary_entry = _primary_metric_entry(region, spec, kind)
    if not metrics:
        metrics = [
            {
                "metricKey": kind,
                "label": str((region.get("component") or {}).get("metric", {}).get("label")
                             or region.get("name") or "指标"),
                "kind": kind,
                "unit": str(
                    spec.get("unit")
                    or ((region.get("component") or {}).get("metric", {}).get("format") or {}).get("unitLabel")
                    or ""
                ),
                "capabilityPending": bool(spec.get("capabilityPending")),
                "pendingReason": spec.get("pendingReason"),
            }
        ]
    elif primary_entry is not None:
        matched = [item for item in metrics if _entry_is_primary(item, primary_entry)]
        if matched:
            # 清单里那一条**就是**主指标 → 名字与单位按**定义**说了算。
            #
            # ``previewSpec.metrics[]`` 是**目录快照**：卡片改过名字之后
            # （改名 / 换绑），快照里的标签就过期了。前端渲染的是这份清单
            # （``metrics[]`` 优先于载荷顶层的 ``label``），不刷新的话
            # **卡片上还是旧名字** —— 现场实证：定义里
            # ``component.metric.label`` 已经是「耗电格式验证」，页面上的
            # 指标卡却仍显示「总耗电」。
            for item in matched:
                if primary_entry.get("label"):
                    item["label"] = primary_entry["label"]
                if primary_entry.get("unit"):
                    item["unit"] = primary_entry["unit"]
        else:
            # 主指标不在清单里（卡片被追加过指标）→ **按身份补回去**，
            # 放第一条：主指标仍是卡片的主量。
            metrics = [primary_entry] + metrics
    region_columns = columns if columns is not None else _columns_of(region, spec)
    metrics.extend(_column_metrics(region_columns, metrics))
    for item in metrics:
        item["placeholderOnly"] = _is_placeholder_metric(item, region_columns)
    return metrics


def _column_metrics(
    columns: list[dict[str, Any]], metrics: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """列里声明的、**指标清单里还没有**的目录外指标 → 追加进清单。

    只收**目录外**的列（``bindingKind = "simulated"``）：维度列（设备名称、
    时间……）不是指标，进了清单会凭空多出一项。
    """
    extra: list[dict[str, Any]] = []
    for column in columns:
        if str(column.get("bindingKind") or "") != BINDING_KIND_SIMULATED:
            continue
        field_ref = str(column.get("fieldRef") or "").strip()
        label = str(column.get("label") or "").strip()
        if not field_ref and not label:
            continue
        if any(_metric_matches_column(item, column) for item in metrics):
            continue
        extra.append(
            {
                "metricKey": field_ref or label,
                "label": label or field_ref,
                "kind": str(column.get("semanticKind") or KIND_GENERIC),
                "unit": _column_unit(column),
                "capabilityPending": bool(column.get("capabilityPending")),
                "pendingReason": None,
                "bindingKind": BINDING_KIND_SIMULATED,
            }
        )
    return extra


def _unit_for(kind: str, spec: dict[str, Any], fallback: str = "") -> str:
    """区域主量的单位：优先定义里声明的，其次按量身份的默认值。"""
    declared = str(spec.get("unit") or "").strip()
    if declared:
        return declared
    defaults = {
        KIND_ENERGY: "kWh",
        KIND_COST: "元",
        KIND_POWER: "kW",
        KIND_PUE: "",
        KIND_ALARMS: "条",
        KIND_CABINET_STATUS: "个",
        KIND_GENERIC: fallback or "",
    }
    return defaults.get(kind, fallback or "")


def _chart_units(
    spec: dict[str, Any], kind: str, metrics: list[dict[str, Any]]
) -> list[str]:
    """图表里每个系列各自的单位（顺序与 ``metrics`` 一致）。

    单位来源优先级（规格：数值型组件带 ``unit``，前端从载荷读，不得硬编码）：
    1. 该指标自己声明的单位（``previewSpec.metrics[].unit``）；
    2. 区域声明的单位（``previewSpec.unit``）——**只对区域主量**套用：
       多指标时把主量的单位盖到别的指标上会显示错误单位；
    3. 按量身份（``kind``）的默认单位（``energy``→``kWh``、``cost``→``元``…）；
    4. 按纵轴字段反推（``energyKwh``→``kWh``…）——由调用方兜底。

    ``previewSpec.unit`` 还没落地（03 号票）时自动落到 3 级——
    **代码容忍它缺失**，不因此留空或瞎猜。
    """
    declared: dict[str, str] = {}
    for raw in spec.get("metrics") or []:
        if isinstance(raw, dict):
            key = str(raw.get("metricKey") or "").strip()
            if key:
                declared[key] = str(raw.get("unit") or "").strip()

    units: list[str] = []
    for item in metrics:
        key = str(item.get("metricKey") or "").strip()
        metric_kind = str(item.get("kind") or kind or "").strip().lower()
        unit = declared.get(key, "")
        if not unit and metric_kind == kind:
            # 区域主量：区域声明的单位就是它的单位（单指标区域同样适用）。
            unit = str(item.get("unit") or "").strip()
        if not unit:
            unit = _unit_for(metric_kind, {}, "")
        units.append(unit)
    return units


# ---------------------------------------------------------------- 量族与同比


def _metric_family(kind: str, metric_key: str, unit: str) -> str:
    """量族：这个指标是**由哪个基础量算出来的**。

    同比（``yoyPercent``）按量族给，不是按区域给 —— 同一个量的同比只能有
    一个，否则同一份报表内部自相矛盾。

    判据集中在 ``simulated_field_semantics.metric_family_seed_key``（**全仓库
    只有这一处来源**）。

    **与描述里的 ``deterministicScope`` 的关系（如实记录，别当成约束）**：
    描述里的 ``deterministicScope`` **记录**该字段的预期作用域；当前造数器
    **按区域 / 量族自行推导**种子，**不由本字段决定** —— 也就是说，本函数
    返回的量族**不读**描述里的 ``seedKey``。两侧目前对得上，是靠「写入侧
    与本函数用同一套判据」保证的，不是靠字段本身约束的。
    """
    return metric_family_seed_key(kind, metric_key, unit)


def _yoy_for(ctx: _Context, family: str) -> float:
    """某个量族的同比百分比。

    种子**不含区域**：同一个量族（哪怕落在不同板块）给出同一个同比 ——
    同一个量的同比只有一个。不同量族才各给各的。
    """
    return round(hash_float(f"yoy/{ctx.seed_scope}/{family}", -8.0, 20.0), 1)


# ---------------------------------------------------------------- 列语义


def _column_value_types(columns: list[dict[str, Any]]) -> list[str]:
    """每一列的**值形态** —— 按**描述**读，不按列名或标题猜。

    描述落在 ``previewSpec.columns[]``（转换层写、这里读）。历史定义里没有
    描述时，按**字段身份 / 声明单位**解析一份（``description_of``）——
    仍然不看显示名里有没有「耗电」「率」这种字样。

    ADR 0004 §5.4：表格列必须来自方案声明，系统**不得按标题猜**。
    """
    value_types: list[str] = []
    for column in columns:
        description = description_of(column)
        value_types.append(description.valueType)
    return value_types


# ---------------------------------------------------------------- 值生成


def _generic_value(kind: str, seed: str) -> Any:
    """按列的值类型给一个合理的示例值。"""
    if kind == "level":
        index = int(hash_float(seed, 0, len(_ALARM_LEVELS) - 1e-6))
        return _ALARM_LEVELS[index % len(_ALARM_LEVELS)]
    if kind == "status":
        index = int(hash_float(seed, 0, len(_CABINET_STATUSES) - 1e-6))
        return _CABINET_STATUSES[index % len(_CABINET_STATUSES)]
    if kind == "percent":
        return round(hash_float(seed, 8.0, 92.0), 1)
    if kind == "count":
        return int(hash_float(seed, 1, 20))
    if kind == "duration":
        return round(hash_float(seed, 1.0, 120.0), 1)
    if kind == "temperature":
        return round(hash_float(seed, 18.0, 29.0), 1)
    if kind == "voltage":
        return round(hash_float(seed, 218.0, 242.0), 1)
    if kind == "current":
        return round(hash_float(seed, 3.0, 42.0), 1)
    if kind == "pue":
        return round(hash_float(seed, 1.2, 1.8 - 1e-6), 2)
    if kind == "text":
        # 语义没解析出来的列给的是**占位**，不是业务数。占位文案必须说清
        # 自己是占位（契约表 §3.4 的 ⑤ 级：语义未声明 → 明确标注），
        # 用户不能把「示例值 11」当成真的业务数值。
        return f"示例值 {int(hash_float(seed, 1, 99))}{PLACEHOLDER_VALUE_SUFFIX}"
    return round(hash_float(seed, 10.0, 500.0), 1)


#: 金额单位各自的**取值区间**（示意值）。每个单位用自己的量级 ——
#: 「万元」不是「元」除以一万的那种写法，是**另一个量纲**。
_MONEY_RANGES: dict[str, tuple[float, float]] = {
    "元": (500.0, 3600.0),
    "千元": (5.0, 36.0),
    "万元": (0.5, 3.6),
    "亿元": (0.05, 0.36),
}

#: 计数单位（目录外指标按单位识别出「这是个计数」时用它）。
_COUNT_UNITS: frozenset[str] = frozenset(
    {"个", "台", "条", "次", "件", "套", "只", "人", "人次", "户"}
)


def _money_range(unit: str) -> tuple[float, float] | None:
    """金额单位 → 它的取值区间；不是金额单位就是 ``None``。"""
    text = str(unit or "").strip()
    if text in _MONEY_RANGES:
        return _MONEY_RANGES[text]
    if text.lower() in ("cny", "rmb"):
        return _MONEY_RANGES["元"]
    return None


#: **维度列**的值形态：维度不是指标，不该被当成「目录外指标」。
#:
#: 维度列取的是**数据里的真实对象**（设备名、设备号、时间），不是通用
#: 示意值 —— 这一列标着「设备名称」，就该显示设备名。
_DIMENSION_VALUE_TYPES: frozenset[str] = frozenset(
    {"device_id", "device_name", "device_type", "time"}
)


def _simulated_value(value_type: str, unit: str, seed: str) -> float:
    """目录外列的**通用示意数值**。

    认得出量纲就按量纲给一个量级合理的数（% → 0~100、kWh → 百位、
    计数 → 整数、金额 → 按单位量级），认不出就给一个通用数值 + 空单位。

    **不编造业务含义**：这是「这一列长什么样」的示意，不是业务结论。

    列上记的 ``valueType`` 是**口径判定**的结果（目录外列认不出口径 →
    ``text``）；**值本身**按单位给一个示意数值 —— 认不出口径不等于没有值
    （值形态取值域里没有「通用数值」这一项，所以按单位定形状）。

    **维度列不走这里**：设备名 / 设备号 / 时间不是指标，取的是数据里的
    真实对象（见 :func:`_simulated_column_flags`）。
    """
    text = str(unit or "").strip()
    if value_type == VALUE_TYPE_PERCENT:
        return round(hash_float(f"simulated/{seed}", 8.0, 92.0), 1)
    if value_type == VALUE_TYPE_COUNT:
        return float(int(hash_float(f"simulated/{seed}", 1, 20)))
    if value_type == VALUE_TYPE_ENERGY:
        return round(hash_float(f"simulated/{seed}", 800.0, 5200.0), 1)
    if value_type == VALUE_TYPE_POWER:
        return round(hash_float(f"simulated/{seed}", 20.0, 400.0), 1)
    if value_type == VALUE_TYPE_COST:
        low, high = _money_range(text) or _MONEY_RANGES["元"]
        return round(hash_float(f"simulated/{seed}", low, high), 2)
    if value_type == VALUE_TYPE_TEMPERATURE:
        return round(hash_float(f"simulated/{seed}", 18.0, 29.0), 1)
    if value_type == VALUE_TYPE_VOLTAGE:
        return round(hash_float(f"simulated/{seed}", 218.0, 242.0), 1)
    if value_type == VALUE_TYPE_CURRENT:
        return round(hash_float(f"simulated/{seed}", 3.0, 42.0), 1)
    if value_type == VALUE_TYPE_DURATION:
        return round(hash_float(f"simulated/{seed}", 1.0, 120.0), 1)
    # 单位本身就说明了量纲（值形态没认出来时按单位再判一次）。
    if text in _COUNT_UNITS:
        return float(int(hash_float(f"simulated/{seed}", 1, 20)))
    if text in ("%", "％"):
        return round(hash_float(f"simulated/{seed}", 8.0, 92.0), 1)
    if text.lower() in ("kwh", "mwh", "wh"):
        return round(hash_float(f"simulated/{seed}", 800.0, 5200.0), 1)
    if text.lower() in ("kw", "mw", "w"):
        return round(hash_float(f"simulated/{seed}", 20.0, 400.0), 1)
    money = _money_range(text)
    if money is not None:
        return round(hash_float(f"simulated/{seed}", money[0], money[1]), 2)
    if text in ("℃", "°C", "°c"):
        return round(hash_float(f"simulated/{seed}", 18.0, 29.0), 1)
    if text in ("V", "v"):
        return round(hash_float(f"simulated/{seed}", 218.0, 242.0), 1)
    if text in ("A", "a"):
        return round(hash_float(f"simulated/{seed}", 3.0, 42.0), 1)
    if text in ("分钟", "min", "小时", "h"):
        return round(hash_float(f"simulated/{seed}", 1.0, 120.0), 1)
    # 认不出量纲 → **通用数值 + 空单位**（不是「不支持」）。
    return round(hash_float(f"simulated/{seed}", 10.0, 500.0), 1)


def _metric_value(
    kind: str,
    *,
    base: _Base,
    buckets: list[_Bucket],
    powers: list[float],
    seed: str,
    unit: str,
) -> float:
    """某个量身份对应的数值（卡片、指标清单共用同一个口径）。"""
    if kind == KIND_ENERGY:
        return base.total_kwh
    if kind == KIND_COST:
        return round(base.total_kwh * SIMULATED_ELECTRICITY_PRICE_PER_KWH, 2)
    if kind == KIND_PUE:
        # PUE 只给一个**标注为模拟**的合理区间值，不编造真实计算公式。
        return round(hash_float(f"pue/{seed}", 1.2, 1.8 - 1e-6), 2)
    if kind == KIND_POWER:
        return powers[-1] if powers else 0.0
    if kind == KIND_ALARMS:
        return float(ALARM_ROW_COUNT)
    if kind == KIND_CABINET_STATUS:
        return float(len(base.devices))
    # generic：一个量级合理的示例值（明确标注为模拟）。
    # 目录外指标按**单位**给量级 —— 认得出量纲就按量纲给，认不出给通用数值。
    if unit in ("kWh", "kwh"):
        return round(hash_float(f"generic/{seed}", 800.0, 5200.0), 1)
    money = _money_range(unit)
    if money is not None:
        return round(hash_float(f"generic/{seed}", money[0], money[1]), 2)
    if unit in ("%", "％"):
        return round(hash_float(f"generic/{seed}", 10.0, 90.0), 1)
    if unit in _COUNT_UNITS:
        return float(int(hash_float(f"generic/{seed}", 1, 20)))
    if unit in ("℃", "°C", "°c"):
        return round(hash_float(f"generic/{seed}", 18.0, 29.0), 1)
    if unit in ("V", "v"):
        return round(hash_float(f"generic/{seed}", 218.0, 242.0), 1)
    if unit in ("A", "a"):
        return round(hash_float(f"generic/{seed}", 3.0, 42.0), 1)
    if unit in ("分钟", "min", "小时", "h"):
        return round(hash_float(f"generic/{seed}", 1.0, 120.0), 1)
    return round(hash_float(f"generic/{seed}", 5.0, 95.0), 1)


# ---------------------------------------------------------------- 载荷构造


def _metric_card_payload(
    region: dict[str, Any],
    spec: dict[str, Any],
    kind: str,
    metrics: list[dict[str, Any]],
    *,
    base: _Base,
    buckets: list[_Bucket],
    powers: list[float],
    ctx: _Context,
    seed_scope: str,
) -> dict[str, Any]:
    component = region.get("component") or {}
    metric = component.get("metric") or {}
    fmt = metric.get("format") or {}
    declared_precision = fmt.get("precision")

    metric_payloads: list[dict[str, Any]] = []
    primary_value: float | None = None
    primary_unit = ""
    primary_precision = 1
    # 主量：区域 kind 声明的那个指标；没有就取清单里的第一个。
    primary = next((item for item in metrics if item["kind"] == kind), None)
    # Keep the confirmed order of the remaining metrics, rather than grouping by kind.
    ordered = ([primary] + [item for item in metrics if item is not primary]) if primary else metrics
    # 同比按**主量的量族**给：总耗电与总电费同族 → 同一个同比；
    # PUE / 实时功率 / 告警各自一族 → 各自的同比。
    primary_metric = ordered[0] if ordered else None
    # 占位模式：主量只显示名称 → 卡片**不出大数字、不出趋势**。
    primary_is_placeholder = bool(primary_metric and primary_metric.get("placeholderOnly"))
    yoy = _yoy_for(
        ctx,
        _metric_family(
            str((primary_metric or {}).get("kind") or kind),
            str((primary_metric or {}).get("metricKey") or kind),
            str((primary_metric or {}).get("unit") or ""),
        ),
    )
    for item in ordered:
        precision = declared_precision
        if precision is None:
            precision = 2 if item["kind"] in (KIND_COST, KIND_PUE) else 1
        if item["kind"] == KIND_COST:
            # 电费按 2 位小数：总耗电（1 位）× 单价（1 位）= 2 位，两个卡片严格相等。
            precision = max(int(precision), 2)
        if item.get("placeholderOnly"):
            # 只显示名称：这一项**不带数值**（前端渲染成「—」）。
            metric_payload = {
                "metricKey": item["metricKey"],
                "label": item["label"],
                "kind": item["kind"],
                "unit": item.get("unit") or "",
                "precision": int(precision),
                "placeholderOnly": True,
                "capabilityPending": bool(item["capabilityPending"]),
                "pendingReason": item.get("pendingReason"),
            }
            for key in ("bindingKind", "simulatedId"):
                if item.get(key) is not None:
                    metric_payload[key] = item[key]
            metric_payloads.append(metric_payload)
            continue
        value = _metric_value(
            item["kind"],
            base=base,
            buckets=buckets,
            powers=powers,
            seed=f"{seed_scope}|{item['metricKey']}",
            unit=item.get("unit") or "",
        )
        value = round(float(value), int(precision))
        metric_payload = {
            "metricKey": item["metricKey"],
            "label": item["label"],
            "kind": item["kind"],
            "unit": item.get("unit") or "",
            "value": value,
            "precision": int(precision),
            "capabilityPending": bool(item["capabilityPending"]),
            "pendingReason": item.get("pendingReason"),
        }
        # 目录内 / 目录外随载荷带出去：前端与下游据此知道这一项的来源。
        for key in ("bindingKind", "simulatedId"):
            if item.get(key) is not None:
                metric_payload[key] = item[key]
        metric_payloads.append(metric_payload)
        if primary_value is None and not primary_is_placeholder:
            primary_value = value
            primary_unit = item.get("unit") or ""
            primary_precision = int(precision)

    if primary_value is None and not primary_is_placeholder:
        primary_value = 0.0

    unit = primary_unit or _unit_for(kind, spec, str(fmt.get("unitLabel") or ""))
    return {
        "label": str(metric.get("label") or region.get("name") or "指标"),
        "value": None if primary_is_placeholder else primary_value,
        "unit": unit,
        "precision": primary_precision,
        # 占位模式：不出趋势值（前端据 ``yoyPercent`` 为空就不画趋势）。
        "yoyPercent": None if primary_is_placeholder else yoy,
        "comparisonAvailable": not primary_is_placeholder,
        "windowLabel": base.window_label,
        "dataSource": "simulated",
        "metrics": metric_payloads,
    }


def _display_mode_of(column: dict[str, Any]) -> str:
    """列的**展示模式**（缺省 = 照常出数）。"""
    mode = str(column.get("displayMode") or "").strip().lower()
    return mode or DISPLAY_MODE_SIMULATED


def _is_placeholder_only(column: dict[str, Any]) -> bool:
    """这一列是不是**只显示名称**（占位模式）。"""
    return _display_mode_of(column) == DISPLAY_MODE_PLACEHOLDER_ONLY


def _merged_columns(region: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, Any]]:
    """区域的列：``component.columns`` 与 ``previewSpec.columns`` **合并**。

    **第二批起，``component.columns`` 是展示列的定义之源**（协议
    ``TableComponent.columns``）：它决定**列集合与顺序**。
    ``previewSpec.columns`` 退回到**语义描述的来源** —— 它带着
    ``semanticKind`` / ``valueType`` / ``deterministicScope``，但**不再**
    决定哪些列出现、按什么顺序出现。

    合并规则（两边都有时以谁为准是**定死的**）：

    - ``component.columns`` 非空 → **以它为准**（列集合 + 顺序）；
      ``previewSpec`` 里 ``fieldRef`` 对得上的列**只补语义描述**，
      对不上的（历史遗留的旧列）**不再进入展示**。
    - ``component.columns`` 为空（老定义）→ 退回旧口径：以
      ``previewSpec.columns`` 为底，组件列追加在后面 —— 与改造前一致。

    旧行为是「有 previewSpec.columns 就整份丢掉组件列」—— 目录外新增的列
    会连同它的展示值一起消失；**第二批修复的正是这个覆盖风险**：旧
    ``previewSpec`` 的列与顺序不能盖住新定义。
    """
    preview_raw = [
        item for item in (spec.get("columns") or []) if isinstance(item, dict)
    ]
    component_raw = [
        item
        for item in ((region.get("component") or {}).get("columns") or [])
        if isinstance(item, dict)
    ]
    if not component_raw:
        # 老定义：没有组件列 —— 退回旧口径（previewSpec 为底，组件列追加）。
        merged: list[dict[str, Any]] = []
        position_by_ref: dict[str, int] = {}
        for item in preview_raw:
            field_ref = str(item.get("fieldRef") or "").strip()
            if not field_ref:
                continue
            merged.append(dict(item))
            position_by_ref.setdefault(field_ref, len(merged) - 1)
        for item in component_raw:
            field_ref = str(item.get("fieldRef") or "").strip()
            if not field_ref:
                continue
            position = position_by_ref.get(field_ref)
            if position is None:
                merged.append(dict(item))
                position_by_ref[field_ref] = len(merged) - 1
                continue
            target = merged[position]
            for key in ("id", "label", "displayMode", "bindingKind"):
                value = item.get(key)
                if value is None:
                    continue
                if key == "label" and not str(value).strip():
                    continue
                target[key] = value
            component_format = item.get("format")
            if isinstance(component_format, dict) and component_format:
                base_format = target.get("format")
                target["format"] = (
                    {**base_format, **component_format}
                    if isinstance(base_format, dict)
                    else dict(component_format)
                )
        return merged

    # 新定义：组件列说了算（列集合 + 顺序）。
    semantic_by_ref: dict[str, dict[str, Any]] = {}
    for item in preview_raw:
        field_ref = str(item.get("fieldRef") or "").strip()
        if field_ref and field_ref not in semantic_by_ref:
            semantic_by_ref[field_ref] = item
    merged = []
    for item in component_raw:
        field_ref = str(item.get("fieldRef") or "").strip()
        if not field_ref:
            continue
        column = dict(item)
        source = semantic_by_ref.get(field_ref)
        if source:
            # 语义描述跟着 previewSpec 走（组件列没写的那几个键）。
            for key, value in source.items():
                if key in ("id", "label", "format", "displayMode", "bindingKind"):
                    continue
                column.setdefault(key, value)
            component_format = item.get("format")
            base_format = source.get("format")
            if isinstance(base_format, dict) and base_format:
                column["format"] = (
                    {**base_format, **component_format}
                    if isinstance(component_format, dict) and component_format
                    else dict(base_format)
                )
        merged.append(column)
    return merged


def _columns_of(region: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, Any]]:
    """区域声明的列（``previewSpec.columns`` 与 ``component.columns`` 合并后）。

    列的**语义描述**（``semanticKind`` / ``valueType`` / ``deterministicScope``）
    跟着列一起读；历史定义没有描述时按声明事实补一份（见
    :func:`_column_value_types`）。
    """
    columns: list[dict[str, Any]] = []
    for item in _merged_columns(region, spec):
        field_ref = str(item.get("fieldRef") or "").strip()
        if not field_ref:
            continue
        column = {
            "id": item.get("id"),
            "label": item.get("label"),
            "fieldRef": field_ref,
            "format": item.get("format"),
        }
        mode = _display_mode_of(item)
        if mode != DISPLAY_MODE_SIMULATED:
            column["displayMode"] = mode
        binding_kind = str(item.get("bindingKind") or "").strip()
        if binding_kind:
            column["bindingKind"] = binding_kind
        # 已经记着描述就原样带（转换层写的），没记的补一份。
        description = description_of(item)
        column.update(description.as_dict())
        columns.append(column)
    return columns


def _column_unit(column: dict[str, Any]) -> str:
    """列的**有效单位**：声明的单位优先，没有就按显示名**推断量纲**。

    推断走的是通用形态（单位符号 / 计数单位 / 比率后缀），不是按业务词猜。
    """
    declared = str(column.get("unit") or "").strip()
    if not declared:
        fmt = column.get("format")
        if isinstance(fmt, dict):
            declared = str(fmt.get("unitLabel") or "").strip()
    return describe_simulated_metric(
        str(column.get("label") or ""), unit=declared
    ).unit


def _metric_matches_column(metric: dict[str, Any], column: dict[str, Any]) -> bool:
    """这个指标是不是这一列说的那一个。

    判据是**键**（取值键 / 模拟身份 / 显示名），不是「像不像」——
    目录外的列与目录外的指标靠同一个键对上。
    """
    field_ref = str(column.get("fieldRef") or "").strip()
    label = str(column.get("label") or "").strip()
    if not field_ref and not label:
        return False
    for key in ("metricKey", "simulatedId", "label"):
        value = str(metric.get(key) or "").strip()
        if not value:
            continue
        if field_ref and value == field_ref:
            return True
        if label and value == label:
            return True
    return False


def _simulated_column_flags(
    columns: list[dict[str, Any]], metrics: list[dict[str, Any]]
) -> list[bool]:
    """每一列是不是**目录外**（模拟）的列。

    目录外的列要**出数值**：用户要的是「这个新指标长什么样」，
    给一段占位文字不算展示值。判据是**显式标记**：

    1. 列自己标了 ``bindingKind = "simulated"``；
    2. 这一列对得上一个**目录外指标**（模拟绑定的那一项）。

    目录内的列认不出来时仍然是占位文字（契约表 §3.4 的 ⑤ 级不变）。
    """
    simulated_keys: set[str] = set()
    for item in metrics:
        if str(item.get("bindingKind") or "") != BINDING_KIND_SIMULATED:
            continue
        for key in ("metricKey", "simulatedId", "label"):
            value = str(item.get(key) or "").strip()
            if value:
                simulated_keys.add(value)
    flags: list[bool] = []
    for column in columns:
        if str(column.get("bindingKind") or "") == BINDING_KIND_SIMULATED:
            flags.append(True)
            continue
        # 维度列（设备名 / 设备号 / 设备类型 / 时间）**不是指标**：它们取的是
        # 数据里的真实对象，不该被当成「目录外指标」给通用示意数值
        # （那会让「设备名称」列显示 270.8）。
        value_type = str(description_of(column).valueType or "").strip().lower()
        if value_type in _DIMENSION_VALUE_TYPES:
            flags.append(False)
            continue
        field_ref = str(column.get("fieldRef") or "").strip()
        label = str(column.get("label") or "").strip()
        flags.append(
            bool((field_ref and field_ref in simulated_keys)
                 or (label and label in simulated_keys))
        )
    return flags


def _is_placeholder_metric(
    metric: dict[str, Any], columns: list[dict[str, Any]]
) -> bool:
    """这个指标是不是**只显示名称**（占位模式）。

    指标自己标了 ``displayMode``，或者它对得上一个占位列 —— 两种都算。
    """
    if str(metric.get("displayMode") or "").strip().lower() == DISPLAY_MODE_PLACEHOLDER_ONLY:
        return True
    return any(
        _is_placeholder_only(column) and _metric_matches_column(metric, column)
        for column in columns
    )


def _row_value(
    value_kind: str,
    *,
    seed: str,
    device: dict[str, Any] | None,
    bucket: _Bucket | None,
    hours: float,
    simulated: bool = False,
    unit: str = "",
    record_energy: float | None = None,
) -> Any:
    """一列在一个具体行里的值。

    ``record_energy`` 是**记录级明细**那一行的能耗（设备 × 时刻）。
    给了它就用它 —— 设备级汇总值是「整窗合计」，不能直接当某条记录的取值。
    """
    if simulated:
        # 目录外的列：**通用示意数值**（口径待确认也要有数）。
        return _simulated_value(value_kind, unit, seed)
    if value_kind == "device_id":
        return (device or {}).get("deviceId", "")
    if value_kind == "device_name":
        return (device or {}).get("deviceName", "")
    if value_kind == "device_type":
        return (device or {}).get("deviceType", "")
    if value_kind == "energy":
        if record_energy is not None:
            return record_energy
        if device is not None:
            return device["energyKwh"]
        if bucket is not None:
            return bucket.energy
        return 0.0
    if value_kind == "cost":
        amount = (
            record_energy
            if record_energy is not None
            else (
                device["energyKwh"]
                if device is not None
                else (bucket.energy if bucket is not None else 0.0)
            )
        )
        return round(amount * SIMULATED_ELECTRICITY_PRICE_PER_KWH, 2)
    if value_kind == "power":
        amount = (
            record_energy
            if record_energy is not None
            else (
                device["energyKwh"]
                if device is not None
                else (bucket.energy if bucket is not None else 0.0)
            )
        )
        return round(amount / hours if hours > 0 else 0.0, 2)
    if value_kind == "time":
        moment = bucket.start if bucket is not None else None
        return moment.isoformat() if moment is not None else ""
    if value_kind == "level":
        index = int(hash_float(seed, 0, len(_ALARM_LEVELS) - 1e-6))
        return _ALARM_LEVELS[index % len(_ALARM_LEVELS)]
    if value_kind == "status":
        index = int(hash_float(seed, 0, len(_CABINET_STATUSES) - 1e-6))
        return _CABINET_STATUSES[index % len(_CABINET_STATUSES)]
    if value_kind == "description":
        issue = _ALARM_ISSUES[
            int(hash_float(seed, 0, len(_ALARM_ISSUES) - 1e-6)) % len(_ALARM_ISSUES)
        ]
        return issue
    return _generic_value(value_kind, seed)


def _is_record_level_region(region: dict[str, Any]) -> bool:
    """这块表格是不是**明细区域**（协议 role=DETAIL）。

    协议的 ``role`` 把区域分得很清楚：

    * ``DETAIL`` —— **明细**：一行一条记录（设备 × 时刻）；
    * ``TREND``  —— **趋势**：一行一个对象（设备），时间列取「取数时刻」。

    两者不是同一张表的两种画法，**粒度必须分开**：明细表出记录级行，
    趋势表出设备级行（第二批的契约：趋势表每台设备一行、时间列有值）。
    """
    return str(region.get("role") or "").strip().upper() == "DETAIL"


def _record_energy(
    bucket: _Bucket, device: dict[str, Any], device_total: float
) -> float:
    """一条记录的能耗（设备 × 时刻）。

    「该时刻整房能耗 × 这台设备在窗口内的占比」——
    同一台设备在不同时刻取值不同，同一时刻不同设备取值也不同；
    逐条相加回到整房逐时能耗，逐设备相加回到该设备的窗口内合计。
    """
    share = 0.0
    if device_total > 0:
        share = float(device.get("energyKwh") or 0.0) / device_total
    return round(float(bucket.energy) * share, 2)


def _inject_zero_and_missing(
    rows: list[dict[str, Any]],
    plans: list[tuple[dict[str, Any], str, bool, str]],
) -> None:
    """明细表里**稳定地**放一个 0 值和一条缺失值（就地改）。

    **为什么要有**：报表里最容易被糊弄过去的就是「0 和缺失」——
    缺的那格如果被当成 0 填上，数字看着对，含义是错的。
    模拟明细里固定留出这两种情形，导出、打印、表格软件里都能被核对。

    位置按行序取（ thirds ），**不按随机数**：同一份定义重复出数，
    这两行的位置和取值都不变，用户核对得准。
    """
    energy_field = ""
    for column, value_kind, simulated, _unit in plans:
        if value_kind == "energy" and not simulated:
            energy_field = str(column.get("fieldRef") or "")
            break
    if not energy_field or len(rows) < 3:
        return
    zero_index = len(rows) // 3
    missing_index = (2 * len(rows)) // 3
    rows[zero_index][energy_field] = 0.0
    rows[missing_index][energy_field] = None


def _table_payload(
    region: dict[str, Any],
    spec: dict[str, Any],
    kind: str,
    *,
    base: _Base,
    buckets: list[_Bucket],
    ctx: _Context,
    seed_scope: str,
    columns: list[dict[str, Any]] | None = None,
    metrics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """表格载荷：按**列名**生成行，列的 fieldRef 一定能读到单元格。

    - **目录外的列照样出数值**（通用示意值），不跳列、不留空；
    - **占位模式**的列只显示名称：这一格**不写值**（前端渲染成空格子），
      列名照常出现在表头。
    """
    region_columns = columns if columns is not None else _columns_of(region, spec)
    if not region_columns:
        raise SimulatedDataError(
            "MISSING_COLUMNS",
            f"区域 {region.get('id')!r} 是表格，但没有声明任何列，无法生成行。",
        )
    columns = region_columns
    kinds = _column_value_types(columns)
    simulated_flags = _simulated_column_flags(columns, metrics or [])
    # 每一列的取值计划：值形态、是不是目录外、有效单位。
    plans = [
        (column, value_kind, simulated, _column_unit(column))
        for column, value_kind, simulated in zip(columns, kinds, simulated_flags)
    ]
    has_device = any(k in kinds for k in ("device_name", "device_id", "device_type"))
    has_time = "time" in kinds
    has_energy = "energy" in kinds
    #: 明细区域（协议 role=DETAIL）出**记录级**行；趋势区域（role=TREND）
    #: 出**设备级**行 —— 两者是协议里写明的两种区域语义，不是同一张表。
    record_level = _is_record_level_region(region)

    window_hours = _window_hours(buckets)

    rows: list[dict[str, Any]] = []
    if kind == KIND_ALARMS:
        for index in range(ALARM_ROW_COUNT):
            device = base.devices[
                int(hash_float(f"alarm/{seed_scope}/{index}", 0, len(base.devices) - 1e-6))
                % len(base.devices)
            ] if base.devices else None
            row: dict[str, Any] = {}
            for column, value_kind, simulated, unit in plans:
                if _is_placeholder_only(column):
                    # 占位模式：只显示名称，不出数值。
                    continue
                seed = f"alarm/{seed_scope}/{index}/{column['fieldRef']}"
                if value_kind in ("device_name", "device_id", "device_type") and device:
                    row[column["fieldRef"]] = _row_value(
                        value_kind, seed=seed, device=device, bucket=None,
                        hours=window_hours, simulated=simulated, unit=unit,
                    )
                elif value_kind == "time":
                    moment = _moment_in_window(
                        ctx, index, f"alarm/{seed_scope}/{index}"
                    )
                    row[column["fieldRef"]] = moment.isoformat()
                else:
                    row[column["fieldRef"]] = _row_value(
                        value_kind, seed=seed, device=device, bucket=None,
                        hours=window_hours, simulated=simulated, unit=unit,
                    )
            rows.append(row)
    elif kind == KIND_CABINET_STATUS:
        for device in base.devices:
            row = {}
            for column, value_kind, simulated, unit in plans:
                if _is_placeholder_only(column):
                    continue
                seed = f"cabinet/{seed_scope}/{device['deviceId']}/{column['fieldRef']}"
                row[column["fieldRef"]] = _row_value(
                    value_kind, seed=seed, device=device, bucket=None,
                    hours=window_hours, simulated=simulated, unit=unit,
                )
            rows.append(row)
    elif has_device and has_time and record_level:
        # **记录级明细**：既有设备列、又有时间列，且这块是**明细区域** ——
        # 每台设备每个时间桶一行。
        #
        # 只有设备列的是「设备汇总表」（每台设备一行，窗口内合计）；
        # 一旦带上时间列，它就是「明细 / 流水表」：一行代表某台设备在某个
        # 时刻的一条记录。粒度要分清，否则「设备耗电明细」这种表只会出
        # 十来行汇总，既撑不起分页，也谈不上「完整记录」。
        #
        # 行的取值按「设备 + 时刻 + 列」取种子 —— **每行都是自己的值**，
        # 不是同一行复制多份。能耗按「该时刻整房能耗 × 这台设备的占比」
        # 算：同一台设备在不同时刻也不同，同一时刻不同设备也不同，
        # 且逐条相加仍等于整房与整窗的总量（口径自洽）。
        device_total = sum(float(row.get("energyKwh") or 0.0) for row in base.devices)
        for bucket in buckets:
            for device in base.devices:
                record_energy = _record_energy(bucket, device, device_total)
                row: dict[str, Any] = {}
                for column, value_kind, simulated, unit in plans:
                    if _is_placeholder_only(column):
                        continue
                    seed = (
                        f"record/{seed_scope}/{device['deviceId']}"
                        f"/{bucket.start.isoformat()}/{column['fieldRef']}"
                    )
                    if value_kind in ("device_name", "device_id", "device_type") and device:
                        row[column["fieldRef"]] = _row_value(
                            value_kind, seed=seed, device=device, bucket=bucket,
                            hours=window_hours, simulated=simulated, unit=unit,
                        )
                    elif value_kind == "time":
                        row[column["fieldRef"]] = bucket.start.isoformat()
                    else:
                        row[column["fieldRef"]] = _row_value(
                            value_kind, seed=seed, device=device, bucket=bucket,
                            hours=window_hours, simulated=simulated, unit=unit,
                            record_energy=record_energy,
                        )
                rows.append(row)
        _inject_zero_and_missing(rows, plans)
    elif has_device:
        # 设备粒度：每台设备一行。**时间列也要有值** —— 一张「设备 + 时间 +
        # 数值」的明细表里，时间列空着会让用户以为产品坏了。
        # 设备级是「窗口内每台设备各一条汇总」，时间取窗口里的最后一个桶起点
        # （报表口径的取数时刻），不是空白。
        device_bucket = buckets[-1] if buckets else None
        for device in base.devices:
            row = {}
            for column, value_kind, simulated, unit in plans:
                if _is_placeholder_only(column):
                    continue
                seed = f"device/{seed_scope}/{device['deviceId']}/{column['fieldRef']}"
                row[column["fieldRef"]] = _row_value(
                    value_kind, seed=seed, device=device, bucket=device_bucket,
                    hours=window_hours, simulated=simulated, unit=unit,
                )
            rows.append(row)
    elif has_time and has_energy:
        for bucket in buckets:
            row = {}
            for column, value_kind, simulated, unit in plans:
                if _is_placeholder_only(column):
                    continue
                seed = f"trend/{seed_scope}/{bucket.start.isoformat()}/{column['fieldRef']}"
                row[column["fieldRef"]] = _row_value(
                    value_kind, seed=seed, device=None, bucket=bucket,
                    hours=window_hours, simulated=simulated, unit=unit,
                )
            rows.append(row)
    elif has_time:
        for bucket in buckets:
            row = {}
            for column, value_kind, simulated, unit in plans:
                if _is_placeholder_only(column):
                    continue
                seed = f"series/{seed_scope}/{bucket.start.isoformat()}/{column['fieldRef']}"
                row[column["fieldRef"]] = _row_value(
                    value_kind, seed=seed, device=None, bucket=bucket,
                    hours=window_hours, simulated=simulated, unit=unit,
                )
            rows.append(row)
    else:
        for device in base.devices:
            row = {}
            for column, value_kind, simulated, unit in plans:
                if _is_placeholder_only(column):
                    continue
                seed = f"generic/{seed_scope}/{device['deviceId']}/{column['fieldRef']}"
                row[column["fieldRef"]] = _row_value(
                    value_kind, seed=seed, device=device, bucket=None,
                    hours=window_hours, simulated=simulated, unit=unit,
                )
            rows.append(row)

    return {
        "columns": columns,
        "rowNumber": bool((region.get("component") or {}).get("rowNumber", True)),
        "rows": rows,
        "dataSource": "simulated",
    }


def _moment_in_window(ctx: _Context, index: int, seed: str = "") -> datetime:
    """告警发生时间：窗口内的一个确定时刻。

    ``seed`` 非空时按种子在窗口内**错开**一点点：区域是种子材料的一部分，
    同一份定义里两个告警板块的行不该整行撞上。
    """
    span = _hours_between(ctx.start, ctx.end) * 3600.0
    if span <= 0:
        return ctx.start
    offset = span * ((index + 0.5) / ALARM_ROW_COUNT)
    if seed:
        offset += span * (hash_float(seed, 0.0, 1.0) - 0.5) / ALARM_ROW_COUNT
    return ctx.start + timedelta(seconds=offset)


def _axis_labels(buckets: list[_Bucket], grain: str, multi_day: bool) -> list[str]:
    """横轴标签：与点数一一对应，且能看出是哪一天。

    标签跟着**实际粒度**走：月桶写「2026-11」、季桶写「2026-Q4」、
    年桶写「2026」—— 桶的粒度换了，标签也必须换（否则月图上写着「00:00」）。
    """
    labels: list[str] = []
    for bucket in buckets:
        stamp = bucket.start
        if grain == "DAY":
            labels.append(stamp.strftime("%m-%d"))
        elif grain == "MINUTE":
            labels.append(
                stamp.strftime("%m-%d %H:%M") if multi_day else stamp.strftime("%H:%M")
            )
        elif grain == "SECOND":
            labels.append(
                stamp.strftime("%m-%d %H:%M:%S")
                if multi_day
                else stamp.strftime("%H:%M:%S")
            )
        elif grain == "WEEK":
            labels.append(stamp.strftime("%m-%d"))
        elif grain == "MONTH":
            labels.append(stamp.strftime("%Y-%m"))
        elif grain == "QUARTER":
            labels.append(f"{stamp.year}-Q{(stamp.month - 1) // 3 + 1}")
        elif grain == "YEAR":
            labels.append(stamp.strftime("%Y"))
        else:
            labels.append(
                stamp.strftime("%m-%d %H:00") if multi_day else stamp.strftime("%H:%M")
            )
    return labels


def _fine_buckets_for_chart(
    ctx: _Context,
    base: _Base,
    buckets: list[_Bucket],
    chart_kind: str,
) -> list[_Bucket]:
    """**底座原生分辨率（小时）**的桶 —— 给需要多个时间点的新图型用。

    什么时候给：

    * 图型需要多个时间点（堆叠面积 / 组合 / 瀑布 / 箱线 / 直方）；
    * 且声明粒度在本窗口里**不足 3 个桶**（1 个桶 = 一根柱子，箱线的
      五数概括也就不是五数）。

    其余情况给空列表 —— 图型照常用声明粒度出数，统计口径不变。
    """
    if chart_kind not in extended_chart_payload_service.TIME_POINT_CHART_KINDS:
        return []
    if len(buckets) >= extended_chart_payload_service.MIN_TIME_POINTS:
        return []
    return _buckets_for_grain(ctx, base, "HOUR", step=1, alignment="CALENDAR")


def _chart_payload(
    region: dict[str, Any],
    spec: dict[str, Any],
    kind: str,
    metrics: list[dict[str, Any]],
    *,
    base: _Base,
    buckets: list[_Bucket],
    powers: list[float],
    ctx: _Context,
    seed_scope: str,
) -> dict[str, Any]:
    """图表载荷：轴、序列与点，横轴时间和点数一一对应。"""
    component = region.get("component") or {}
    role = str(region.get("role") or "").upper()
    encodings = component.get("encodings") or []
    chart_kind = str(component.get("chartKind") or "LINE").strip().upper()
    # 第七批：九种**形状各异**的新图型（散点/气泡/直方/箱线/热力/雷达/
    # 仪表/瀑布/组合）以及堆叠面积各有自己的载荷契约，不能拿
    # 「xLabels + yValues」那套折线载荷冒充。交给
    # ``extended_chart_payload_service`` 按契约生成。
    if _is_extended_chart_kind(chart_kind):
        return extended_chart_payload_service.build_extended_chart_payload(
            region,
            metrics=metrics,
            base=base,
            buckets=buckets,
            ctx=ctx,
            seed_scope=seed_scope,
            fine_buckets=_fine_buckets_for_chart(ctx, base, buckets, chart_kind),
        )
    declared_x = next(
        (e.get("fieldRef") for e in encodings if e.get("channel") == "X"), None
    )
    declared_y = next(
        (e.get("fieldRef") for e in encodings if e.get("channel") == "Y"), None
    )
    region_grain_spec = _region_grain_spec(region)
    grain = region_grain_spec[0] if region_grain_spec else ctx.grain
    grain_step = region_grain_spec[1] if region_grain_spec else ctx.grain_step
    grain_alignment = region_grain_spec[2] if region_grain_spec else ctx.grain_alignment
    multi_day = len({b.start.date() for b in buckets}) > 1
    # 窗口时长（小时）：设备级功率换算要用它。RAW 粒度没有时间桶，
    # 所以退回窗口本身的长度。
    window_hours = _window_hours(buckets) or _hours_between(ctx.start, ctx.end)
    # 横轴绑了**设备维度**字段时，这一块按设备出数（不是时间桶）——
    # 验收 11-01：用户说「横轴保持用设备名称」，这里原先把声明的
    # ``deviceName`` 强行改回 ``timestamp``，图上还是 0–23 的小时序号，
    # 「设备名称」反而被当成一条数值系列。
    x_is_device = is_device_dimension(str(declared_x or ""))
    # 第七批：**原始记录粒度（RAW）不造时间桶** —— 这一块按**设备级原始记录**
    # 出数（每个设备一条），横轴是设备字段。**不是**把日汇总换个标签。
    raw_records = grain == "RAW"
    if raw_records:
        x_is_device = True

    def _y_field_for(metric_kind: str) -> str:
        return _CHART_Y_FIELDS.get(metric_kind, "value")

    declared_y_field = str(declared_y or "").strip()

    def _declared_numeric_values() -> tuple[list[float], str] | None:
        """声明的纵轴字段是**逐点数值字段**时，按它出数。

        验收 11-01：用户说「纵轴保持用耗电量」，纵轴字段就是 ``energyKwh``。
        那这一块每个点的耗电量必须是**那个字段自己的值**（设备级就是各台设备
        的能耗），不能因为区域的指标登记成「通用示意指标」就拿示意值顶上 ——
        那样图上标着 kWh、数字却是另一套口径。
        """
        if declared_y_field == "energyKwh":
            if x_is_device:
                return [d["energyKwh"] for d in base.devices], "energyKwh"
            return [b.energy for b in buckets], "energyKwh"
        if declared_y_field in ("costYuan", "energyCost"):
            price = SIMULATED_ELECTRICITY_PRICE_PER_KWH
            if x_is_device:
                return (
                    [round(d["energyKwh"] * price, 2) for d in base.devices],
                    declared_y_field,
                )
            return [round(b.energy * price, 2) for b in buckets], declared_y_field
        if declared_y_field == "powerKw":
            if x_is_device:
                return (
                    [
                        round(d["energyKwh"] / max(1.0, window_hours), 2)
                        for d in base.devices
                    ],
                    declared_y_field,
                )
            return list(powers), declared_y_field
        return None

    def _series_for(
        metric_kind: str
    ) -> tuple[list[str], list[float], str, list[Any]]:
        """返回 (x 标签, y 值, y 字段名, x 原值)。

        x 原值是**带时区的 ISO 时间戳**（趋势）或对象名（对比），
        与既有预览接口的 ``points`` 形状一致；``xLabels`` 才是给人看的标签。
        """
        declared_values = _declared_numeric_values()
        if declared_values is not None:
            values, y_field = declared_values
            if x_is_device:
                names = [d["deviceName"] for d in base.devices]
                return names, values, y_field, names
            return (
                _axis_labels(buckets, grain, multi_day),
                values,
                y_field,
                [b.start.isoformat() for b in buckets],
            )
        if role == "TREND" and not x_is_device:
            if metric_kind == KIND_COST:
                # 各桶电费之和 == 卡片上的总电费（同一套舍入，不差分毫）。
                values = _round_to_total(
                    [b.energy * SIMULATED_ELECTRICITY_PRICE_PER_KWH for b in buckets],
                    round(base.total_kwh * SIMULATED_ELECTRICITY_PRICE_PER_KWH, 2),
                    ndigits=2,
                )
            elif metric_kind == KIND_POWER:
                values = list(powers)
            elif metric_kind == KIND_PUE:
                values = [
                    round(hash_float(f"pue/{seed_scope}/{b.start.isoformat()}", 1.2, 1.8 - 1e-6), 2)
                    for b in buckets
                ]
            elif metric_kind == KIND_GENERIC:
                values = [
                    round(hash_float(f"generic/{seed_scope}/{b.start.isoformat()}", 10.0, 90.0), 1)
                    for b in buckets
                ]
            else:
                values = [b.energy for b in buckets]
            return (
                _axis_labels(buckets, grain, multi_day),
                values,
                _y_field_for(metric_kind),
                [b.start.isoformat() for b in buckets],
            )
        # 对象对比（柱状/占比）：横轴是对象名，纵轴是该对象的量。
        if metric_kind == KIND_POWER:
            values = [
                round(d["energyKwh"] / max(1.0, _window_hours(buckets)), 2)
                for d in base.devices
            ]
        elif metric_kind == KIND_COST:
            values = [
                round(d["energyKwh"] * SIMULATED_ELECTRICITY_PRICE_PER_KWH, 2)
                for d in base.devices
            ]
        elif metric_kind == KIND_PUE:
            values = [
                round(hash_float(f"pue/{seed_scope}/{d['deviceId']}", 1.2, 1.8 - 1e-6), 2)
                for d in base.devices
            ]
        elif metric_kind == KIND_GENERIC:
            values = [
                round(hash_float(f"generic/{seed_scope}/{d['deviceId']}", 10.0, 90.0), 1)
                for d in base.devices
            ]
        else:
            values = [d["energyKwh"] for d in base.devices]
        names = [d["deviceName"] for d in base.devices]
        return names, values, _y_field_for(metric_kind), names

    # 占位模式的指标**不产生数据点**（整列不进 series）。
    visible = [item for item in metrics if not item.get("placeholderOnly")]
    # 横轴用的**分类字段**不是这一块的量：它已经当横轴用了，不能再当一条
    # 数值系列（验收 11-01：图例把「设备名称」和「耗电量」并排画成两个
    # 堆叠数值系列）。
    if declared_x:
        kept: list[dict[str, Any]] = []
        for item in visible:
            label = str(item.get("label") or "").strip()
            key = str(item.get("metricKey") or "").strip()
            canonical = canonical_field_of(label) or canonical_field_of(key)
            if canonical and canonical == str(declared_x):
                continue
            kept.append(item)
        visible = kept
    primary = (
        visible[0]
        if visible
        else {"kind": kind, "metricKey": kind, "label": region.get("name")}
    )
    if visible:
        x_labels, y_values, y_field, x_values = _series_for(primary["kind"])
    else:
        # 全是占位：仍然给一份**合法**的载荷（没有点，不报错）。
        x_labels = _axis_labels(buckets, grain, multi_day)
        y_values = []
        y_field = _y_field_for(kind)
        x_values = []
    if declared_y and y_field == "value":
        # 量身份认不出来时，认定义里声明的纵轴字段。
        y_field = declared_y
    if raw_records:
        # 原始记录：横轴是**设备字段**（每个设备一条原始记录）。
        x_field = declared_x if is_device_dimension(str(declared_x or "")) else "deviceName"
    else:
        x_field = declared_x or ("timestamp" if role == "TREND" else "deviceName")

    points = [
        {x_field: x_value, y_field: value}
        for x_value, value in zip(x_values, y_values)
    ]

    # 单位：规格要求数值型组件自带单位，前端从载荷读，不硬编码。
    units = _chart_units(spec, kind, visible or metrics)
    unit = units[0] if units else ""
    if not unit:
        # 量身份认不出来时，按纵轴字段反推（energyKwh→kWh …）。
        unit = _CHART_Y_FIELD_UNITS.get(y_field, "")

    payload: dict[str, Any] = {
        "chartKind": str(component.get("chartKind") or "LINE"),
        "grain": grain,
        # 第七批：实际生效的**步长**与**对齐**随载荷带出去 ——
        # 载荷里能看出**实际**用的粒度口径，不只是定义里写了什么。
        "grainStep": grain_step,
        "grainAlignment": grain_alignment,
        "xField": x_field,
        "yField": y_field,
        "unit": unit,
        "xLabels": x_labels,
        "yValues": y_values,
        "points": points,
        "dataSource": "simulated",
    }
    if raw_records:
        # 原始记录路径：点就是**设备级原始记录**（不是时间桶）。
        payload["rawRecords"] = True
        payload["recordCount"] = len(points)
    if len(visible) > 1:
        series = []
        for index, item in enumerate(visible):
            labels, values, field, x_values = _series_for(item["kind"])
            series_unit = units[index] if index < len(units) else ""
            if not series_unit:
                series_unit = _CHART_Y_FIELD_UNITS.get(field, "")
            series.append(
                {
                    "metricKey": item["metricKey"],
                    "label": item["label"],
                    "kind": item["kind"],
                    "unit": series_unit,
                    "yField": field,
                    "yValues": values,
                    "points": [
                        {x_field: x_value, field: value}
                        for x_value, value in zip(x_values, values)
                    ],
                }
            )
        payload["series"] = series
    # **分类统计口径**（饼图 / 分类图）：区块上挂了分类绑定就按它出数。
    #
    # 这一支的横轴是**分类**（告警等级、告警区域…），不是时间，也不是设备 ——
    # 分类标签与数值一一对应，并标注「模拟」。
    categorical = _categorical_binding(region)
    if categorical:
        categories = [
            item
            for item in (categorical.get("categories") or [])
            if isinstance(item, dict)
        ]
        labels = [str(item.get("label") or "") for item in categories]
        values = [item.get("value") for item in categories]
        payload.update(
            {
                "chartKind": str(component.get("chartKind") or "PIE"),
                "grain": categorical.get("grain") or grain,
                "xField": str(categorical.get("categoryField") or x_field),
                "yField": str(categorical.get("valueField") or y_field),
                "unit": str(categorical.get("unit") or unit or ""),
                "xLabels": labels,
                "yValues": values,
                "points": [
                    {
                        str(categorical.get("categoryField") or "category"): label,
                        str(categorical.get("valueField") or "count"): value,
                    }
                    for label, value in zip(labels, values)
                ],
                "simulated": True,
                "categoryLabel": str(categorical.get("categoryLabel") or ""),
                "statistic": str(categorical.get("statistic") or ""),
                "dataSource": "simulated",
            }
        )
        payload.pop("series", None)
    return payload


def _categorical_binding(region: dict[str, Any]) -> dict[str, Any] | None:
    """区块上的**分类统计口径**绑定（``previewSpec.categoricalBinding``）。

    绑定是「分类 + 计数」的权威来源：标签与数值一一对应，
    数值是**模拟**的（``simulated`` 标记随载荷带出去）。
    """
    binding = region.get("templateBinding") or {}
    spec = binding.get("previewSpec") if isinstance(binding, dict) else None
    if not isinstance(spec, dict):
        return None
    categorical = spec.get("categoricalBinding")
    return categorical if isinstance(categorical, dict) else None


def _window_hours(buckets: list[_Bucket]) -> float:
    if not buckets:
        return 1.0
    return max(_hours_between(b.start, b.end) for b in buckets)


def _data_quality_payload(base: _Base) -> dict[str, Any]:
    """数据质量载荷：取窗口内最后一天的快照质量（确定性）。

    **六项质量指标**（协议 ``DataQualityComponent.fields`` 的取值域）：
    覆盖率 / 缺失 / 重复 / 非法值 / 新鲜度 / 来源状态。

    取不到就是 ``None``（**未知**）—— 不拿 0 冒充「没有缺失」。
    """
    quality: dict[str, Any] = {}
    if base.days:
        quality = base.days[-1].snapshot.quality or {}
    return {
        "coverage": quality.get("coverage"),
        "missing": quality.get("missing"),
        "duplicates": quality.get("duplicates"),
        "invalid": quality.get("invalid"),
        "freshnessSeconds": quality.get("freshnessSeconds"),
        "sourceStatus": quality.get("sourceStatus"),
        "sourceStatusCode": quality.get("sourceStatusCode"),
        "dataSource": "simulated",
    }


def _analysis_payload(
    region: dict[str, Any],
    *,
    base: _Base,
    buckets: list[_Bucket],
    ctx: _Context,
) -> dict[str, Any]:
    """分析段：只说这份模拟数据里已经算出来的量。"""
    component = region.get("component") or {}
    facts = component.get("facts") or []
    parts = [
        f"窗口 {base.window_label} 的总耗电为 {base.total_kwh} kWh，"
        f"按电价 {SIMULATED_ELECTRICITY_PRICE_PER_KWH} 元/kWh 折算约为 "
        f"{round(base.total_kwh * SIMULATED_ELECTRICITY_PRICE_PER_KWH, 2)} 元。"
    ]
    if base.devices:
        top = base.devices[0]
        parts.append(f"其中 {top['deviceName']} 耗电最高，为 {top['energyKwh']} kWh。")
    if buckets:
        peak = max(buckets, key=lambda b: b.energy)
        parts.append(
            f"耗电峰值出现在 {peak.start.strftime('%m-%d %H:%M')}，"
            f"该时段耗电 {peak.energy} kWh。"
        )
    return {
        "goal": component.get("goal", "基于数据给出一段解读"),
        "analysis": "".join(parts),
        "evidenceRefs": [
            {"name": f.get("name"), "outputRef": f.get("outputRef")} for f in facts
        ],
        "dataSource": "simulated",
    }


def _metric_group_payload(
    region: dict[str, Any],
    spec: dict[str, Any],
    *,
    field_values: dict[str, Any],
    comparison_values: dict[str, Any],
    base: _Base,
    ctx: _Context,
    buckets: list[_Bucket] | None = None,
    powers: list[float] | None = None,
    seed_scope: str = "",
) -> dict[str, Any]:
    """多指标组的基础载荷：一个区域里的**指标项列表**。

    指标组的每一项绑定一个**已声明的单值字段**（模拟字段目录），值来自
    本区域的受控模拟供给 —— **不凭空造数**、不自动聚合、不生成子卡片。

    带 ``metricKey`` 身份、没绑 fieldRef 的项（能力待接通：只改排版时从
    指标卡**原样保留**过来的）按**指标卡同一套确定性口径**出同一个数
    （同一 seed、同一精度缺省）—— 排版转换前后，每项的身份与数值
    一个都不变。
    """
    component = region.get("component") or {}
    items = component.get("metrics")
    items = [item for item in (items or []) if isinstance(item, dict)]
    metrics: list[dict[str, Any]] = []
    for item in items:
        field_ref = str(item.get("fieldRef") or "")
        metric_key = str(item.get("metricKey") or "").strip()
        if not field_ref and metric_key:
            kind = str(item.get("kind") or KIND_GENERIC).strip().lower() or KIND_GENERIC
            unit = str(item.get("unit") or "")
            raw_value = _metric_value(
                kind,
                base=base,
                buckets=buckets or [],
                powers=powers or [],
                seed=f"{seed_scope}|{metric_key}",
                unit=unit,
            )
            precision = 2 if kind in (KIND_COST, KIND_PUE) else 1
            if kind == KIND_COST:
                precision = max(precision, 2)
            entry: dict[str, Any] = {
                "metricKey": metric_key,
                "id": str(item.get("id") or ""),
                "label": str(item.get("label") or metric_key),
                "kind": kind,
                "unit": unit,
                "value": round(float(raw_value), int(precision)),
                "precision": int(precision),
                "capabilityPending": bool(item.get("capabilityPending")),
                "pendingReason": item.get("pendingReason"),
            }
            for key in ("bindingKind", "simulatedId"):
                if item.get(key) is not None:
                    entry[key] = item[key]
            metrics.append(entry)
            continue
        value = field_values.get(field_ref)
        declared = simulated_field(field_ref)
        metrics.append(
            {
                "metricKey": field_ref or str(item.get("id") or ""),
                "id": str(item.get("id") or ""),
                "label": str(item.get("label") or field_ref or "指标"),
                "kind": str((declared or {}).get("dataType") or "GENERIC").lower(),
                "unit": str((declared or {}).get("unit") or ""),
                "value": value,
                "precision": int((item.get("format") or {}).get("precision") or 0),
                "capabilityPending": False,
                "pendingReason": None,
            }
        )
    primary = metrics[0] if metrics else {}
    value = primary.get("value")
    return {
        "label": str(component.get("title") or region.get("name") or "指标组"),
        "value": value,
        "unit": str(primary.get("unit") or ""),
        "precision": int(primary.get("precision") or 0),
        "yoyPercent": None,
        "comparisonAvailable": any(
            item.get("fieldRef") in comparison_values for item in items
        ),
        "windowLabel": base.window_label,
        "dataSource": "simulated",
        "metrics": metrics,
        "arrangement": component.get("arrangement") or {},
    }


def _apply_metric_field_binding(
    region: dict[str, Any],
    payload: dict[str, Any],
    field_values: dict[str, Any],
) -> None:
    """指标卡绑定到**具体字段**时，数值真的跟着字段走（M01）。

    没绑字段（或字段取不到值）→ **保留原有口径**，不换数、不造数。

    **写在哪一项上按身份来，不按位置来**：卡片被追加过指标之后，清单里的
    第一项是**追加的那一项**（反馈 F02-04）。按位置写会把主指标的数值 /
    字段 / 单位盖到追加项上 —— 新增的「总告警数」就显示成 ``5.0 kWh``。
    """
    metric = (region.get("component") or {}).get("metric") or {}
    field_ref = str(metric.get("fieldRef") or "")
    if not field_ref:
        return
    if field_ref not in field_values:
        return
    value = field_values.get(field_ref)
    declared = simulated_field(field_ref)
    payload["value"] = value
    payload["unit"] = str((declared or {}).get("unit") or payload.get("unit") or "")
    metrics = payload.get("metrics")
    if not isinstance(metrics, list) or not metrics:
        return
    index = _index_of_primary_metric(metrics, metric, field_ref)
    if index is None:
        # 清单里没有主指标这一项 → **不往别的项上写**。
        # 宁可主数值停在载荷顶层，也不把主指标的身份盖到别的指标上。
        return
    item = metrics[index]
    if not isinstance(item, dict):
        return
    item["value"] = value
    item["metricKey"] = field_ref
    item["unit"] = payload["unit"]


def _index_of_primary_metric(
    metrics: list[dict[str, Any]], metric: dict[str, Any], field_ref: str,
) -> int | None:
    """指标清单里**主指标**那一条的下标（认不出就是 ``None``）。

    判据是**身份**：字段引用 / 指标 id / 标签任一对上就是它。
    「清单里只有一项」时也认（老式指标卡：清单里就主指标一项）。
    """
    primary_id = str(metric.get("id") or "")
    primary_label = str(metric.get("label") or "")
    for index, item in enumerate(metrics):
        if not isinstance(item, dict):
            continue
        if str(item.get("fieldRef") or "") == field_ref:
            return index
        if str(item.get("metricKey") or "") == field_ref:
            return index
        if primary_id and str(item.get("id") or "") == primary_id:
            return index
        if primary_label and str(item.get("label") or "") == primary_label:
            return index
    if len(metrics) == 1:
        # 只有一项：它就是主指标（老式指标卡的历史形状）。
        return 0
    return None


def _chart_series_keys(region: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """图表的**稳定系列标识**（图例配色按它认系列）。

    来源：组件指标项的 id / 指标键 / 字段键、``previewSpec`` 的指标键、
    分类绑定的分类标签、以及声明的编码字段。**按定义取**，不按顺序猜。
    """
    component = region.get("component") or {}
    keys: list[str] = []
    seen: set[str] = set()

    def _add(value: Any) -> None:
        text = str(value or "").strip()
        if not text or text in seen:
            return
        seen.add(text)
        keys.append(text)

    for item in component.get("metrics") or []:
        if isinstance(item, dict):
            _add(item.get("id"))
            _add(item.get("metricKey"))
            _add(item.get("fieldRef"))
    metric = component.get("metric")
    if isinstance(metric, dict):
        _add(metric.get("id"))
        _add(metric.get("metricKey"))
        _add(metric.get("fieldRef"))
    for item in spec.get("metrics") or []:
        if isinstance(item, dict):
            _add(item.get("metricKey"))
    categorical = _categorical_binding(region)
    if categorical:
        for item in categorical.get("categories") or []:
            if isinstance(item, dict):
                _add(item.get("label"))
    for encoding in component.get("encodings") or []:
        if isinstance(encoding, dict):
            _add(encoding.get("fieldRef"))
    return keys


def _decorate_component_payload(
    region: dict[str, Any],
    payload: dict[str, Any],
    *,
    field_values: dict[str, Any],
    comparison_values: dict[str, Any],
    full_rows: list[dict[str, Any]],
    visible_rows: list[dict[str, Any]],
    summary_values: dict[str, Any],
    base: _Base,
    ctx: _Context,
    seed_scope: str,
    room_name: str = "",
) -> dict[str, Any]:
    """第二批的**组件专属载荷接线**（C0 侧）。

    这里只做**编排**：造数仍然是本模块的事（口径统一、确定性不变），
    各组件包负责「定义 → 组件载荷」的**纯转换**（协议字段落到载荷键）。

    * 文本      → ``text_metric_payload_service.build_text_payload``
    * 指标卡/指标组 → ``text_metric_payload_service.decorate_metric_payload``
    * 表格      → ``table_payload_service.decorate_table_payload``
    * 图表      → ``chart_payload_service.decorate_chart_payload``

    组件包**不取生产数据、不存库、不调模型** —— 这里也不给它们写权限。
    """
    component = region.get("component") or {}
    ctype = str(component.get("type") or "")
    spec = _preview_spec(region)
    ctx_payload = {
        "fieldValues": dict(field_values),
        "comparisonValues": dict(comparison_values),
        "roomName": room_name,
        "logicalDate": str(ctx.start.astimezone(ctx.tz).date().isoformat()),
        "fullRows": list(full_rows),
        "visibleRows": list(visible_rows),
        "summaryValues": dict(summary_values),
        "seriesKeys": _chart_series_keys(region, spec),
        "base": base,
        "seedScope": seed_scope,
    }
    if ctype == "TEXT":
        from app.services import text_metric_payload_service

        return text_metric_payload_service.build_text_payload(region, ctx=ctx_payload)
    if ctype in ("METRIC_CARD", "METRIC_GROUP"):
        from app.services import text_metric_payload_service

        _apply_metric_field_binding(region, payload, field_values)
        decorated = text_metric_payload_service.decorate_metric_payload(
            region, payload, ctx=ctx_payload
        )
        # 区域格式在**字段绑定之后**再算一遍显示串。
        #
        # 绑定把主指标的值换成了它真正绑的字段（9 台），显示串必须跟着
        # 换 —— 不然卡片上会出现「数值 9、显示 3,199 台」这种自相矛盾
        # 的载荷（实测：给指标卡设一次区域级格式就出现）。
        _attach_authoritative_format(decorated, region)
        return decorated
    if ctype == "TABLE":
        from app.services import table_payload_service

        return table_payload_service.decorate_table_payload(
            region, payload, ctx=ctx_payload
        )
    if ctype == "CHART":
        from app.services import chart_payload_service

        return chart_payload_service.decorate_chart_payload(
            region, payload, ctx=ctx_payload
        )
    return payload


def _text_payload(
    region: dict[str, Any], ctx: _Context, room_name: str
) -> dict[str, Any]:
    """说明区：把占位符换成模拟口径的说法。"""
    component = region.get("component") or {}
    template = str((component.get("content") or {}).get("template") or "")
    rendered = template.replace("{{roomName}}", room_name).replace(
        "{{logicalDate}}", ctx.start.astimezone(ctx.tz).date().isoformat()
    )
    return {"rendered": rendered, "template": template, "dataSource": "simulated"}


# --------------------------------------------------------------------------
# 模拟字段目录的**受控单值**供给（第二批）
# --------------------------------------------------------------------------
#
# 第二批要绑的是「**已有输出里的字段**」。当前是模拟数据阶段，没有生产
# 计算引擎，因此这里按模拟字段目录
# （``display_binding_service.SIMULATED_FIELD_CATALOG``）给出**受控、
# 确定性**的单值：
#
# * 来源清楚：每个字段都来自本区域已有的模拟基础数据（能耗、设备、告警），
#   不是随手编的数字；
# * 确定性：按**区域种子**推导，同一份定义两次生成结果相同；
# * **不写进纯定义**、不迁移历史数据。

def _simulated_field_values(
    base: _Base,
    ctx: _Context,
    region: dict[str, Any],
    seed_scope: str,
    room_name: str,
) -> dict[str, Any]:
    """按模拟字段目录给出本区域的**单值**字典。"""
    device_count = len(base.devices)
    alarm_total = ALARM_ROW_COUNT
    serious = int(
        hash_float(f"serious/{seed_scope}", 1, max(1, alarm_total - 1))
    )
    processing = max(0, alarm_total - serious - 1)
    running = int(
        hash_float(f"running/{seed_scope}", max(1, device_count - 1), device_count)
    )
    pue = round(hash_float(f"pue/{seed_scope}", 1.2, 1.8 - 1e-6), 2)
    logical_date = ctx.start.astimezone(ctx.tz).date().isoformat()
    return {
        "totalAlarmCount": alarm_total,
        "seriousAlarmCount": serious,
        "processingAlarmCount": processing,
        "deviceCount": device_count,
        "runningDeviceCount": running,
        "totalEnergyKwh": round(float(base.total_kwh), 1),
        "totalCost": round(
            float(base.total_kwh) * SIMULATED_ELECTRICITY_PRICE_PER_KWH, 2
        ),
        "averagePue": pue,
        "roomName": room_name,
        "logicalDate": logical_date,
    }


def _comparison_field_values(
    field_values: dict[str, Any],
    seed_scope: str,
) -> dict[str, Any]:
    """比较字段的**对照值**（模拟的上一期口径）。

    口径写在 ``detail`` 里：同一个量的对照值按**量族**给（同一份报表里
    同一个量的对照一致），不是随机数。
    """
    out: dict[str, Any] = {}
    total_energy = field_values.get("totalEnergyKwh")
    if isinstance(total_energy, (int, float)):
        out["totalEnergyKwh"] = round(float(total_energy) * 0.92, 1)
    total_cost = field_values.get("totalCost")
    if isinstance(total_cost, (int, float)):
        out["totalCost"] = round(float(total_cost) * 0.92, 2)
    alarms = field_values.get("totalAlarmCount")
    if isinstance(alarms, (int, float)):
        out["totalAlarmCount"] = int(alarms)
        out["seriousAlarmCount"] = field_values.get("seriousAlarmCount")
        out["processingAlarmCount"] = field_values.get("processingAlarmCount")
    devices = field_values.get("deviceCount")
    if isinstance(devices, (int, float)):
        out["deviceCount"] = int(devices)
        out["runningDeviceCount"] = field_values.get("runningDeviceCount")
    pue = field_values.get("averagePue")
    if isinstance(pue, (int, float)):
        out["averagePue"] = round(float(pue) * 0.98, 2)
    return out


# --------------------------------------------------------------------------
# 展示裁剪（第二批 B03 / B04）
# --------------------------------------------------------------------------

def _display_pipeline_rows(
    region: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    allow_sort_and_topn: bool = True,
) -> list[dict[str, Any]]:
    """本区域的**展示记录**（别名 → 过滤 → 排序 → 前 N 项）。

    只作用这个区域的展示：源输出、全量总计、其他区域的输入**不动**。

    ``allow_sort_and_topn=False`` 时**只做别名与过滤** —— 时间序列的横轴
    顺序是数据的含义，排序与前 N 项会把它破坏掉（那不是展示裁剪，是改口径）。
    """
    from app.services.display_binding_service import apply_presentation_pipeline

    binding = region.get("binding") or {}
    if not isinstance(binding, dict):
        binding = {}
    return apply_presentation_pipeline(
        rows,
        field_aliases=binding.get("fieldAliases"),
        presentation_filters=binding.get("presentationFilters"),
        sort=binding.get("sort") if allow_sort_and_topn else None,
        top_n=binding.get("topN") if allow_sort_and_topn else None,
    )


def _summary_values(
    region: dict[str, Any],
    *,
    full_rows: list[dict[str, Any]],
    visible_rows: list[dict[str, Any]],
    field_values: dict[str, Any],
) -> dict[str, Any]:
    """汇总取值：**后台**算出来的受控模拟值（不在浏览器累加）。

    * ``FULL_RESULT``   → 全量结果口径（裁剪**之前**的记录）；
    * ``VISIBLE_ROWS``  → 可见行口径（裁剪**之后**的记录）。

    取不到合法口径时**不返回值**（载荷层据此显示「没有对应输出」，
    **不沿用旧数字、不临时求和**）。
    """
    from app.services.display_binding_service import resolve_summary_output

    summaries = (region.get("component") or {}).get("summaries")
    if not isinstance(summaries, list) or not summaries:
        return {}
    values: dict[str, Any] = {}
    for summary in summaries:
        if not isinstance(summary, dict):
            continue
        check = resolve_summary_output(region, summary)
        if not check.get("ok"):
            continue
        output_ref = str(check.get("outputRef") or "")
        field_ref = str(check.get("fieldRef") or "")
        basis = str(check.get("basis") or "")
        rows = full_rows if basis == "FULL_RESULT" else visible_rows
        numeric = [
            row.get(field_ref)
            for row in rows
            if isinstance(row, dict) and isinstance(row.get(field_ref), (int, float))
        ]
        if numeric:
            values[f"{output_ref}|{field_ref}|{basis}"] = round(
                float(sum(numeric)), 2
            )
            continue
        # 记录里没有该字段的数值时，只在**全量口径**下退回模拟字段目录的单值。
        if basis == "FULL_RESULT" and field_ref in field_values:
            value = field_values.get(field_ref)
            if isinstance(value, (int, float)):
                values[f"{output_ref}|{field_ref}|{basis}"] = value
    return values


# ---------------------------------------------------------------- 公开入口


def _source_mode_of_region(region: dict[str, Any], definition_mode: SourceMode) -> SourceMode:
    """这一个区域的来源模式：区域级记录优先，没记录就用定义级。

    区域级与定义级**不一致**是校验层的失败项（契约表 §1.4）—— 造数这一层
    不改写谁的值，只按服务端记录的那一份来标。
    """
    region_mode = source_mode_of_region(region)
    return region_mode if region_mode.recorded else definition_mode


def _generate_user_json_payloads(
    definition: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """用户 JSON 模式的载荷：用**完整已校验数据**渲染。

    数据从**已保存的原始输入**里取（生效组合绑定的那一版），
    不用模型看到的样本，也不重新随机选图（规格第 22 / 43 / 48 条）。

    没有绑定输入、或绑定的输入找不到了 → **明确失败**，
    不拿模拟数字冒充用户的真实数据（规格第 49 条）。
    """
    from app.services.effective_combination import combination_of_definition
    from app.services.json_payload_service import build_user_json_payloads
    from app.services.user_json_service import user_json_service

    combination = combination_of_definition(definition)
    input_id = combination.get("inputId")
    input_version = combination.get("inputVersion")
    if not input_id or input_version is None:
        raise SimulatedDataError(
            "JSON_INPUT_MISSING",
            "这份报表声明使用用户 JSON 数据，但没有绑定输入记录。",
        )
    record = user_json_service.get(str(input_id), int(input_version))
    if record is None:
        raise SimulatedDataError(
            "JSON_INPUT_MISSING",
            "绑定的用户 JSON 输入记录不存在，无法渲染。",
        )
    rows = user_json_service.rows_of(record)
    # 全局数据问题（`metadata.jsonInputIssues.dataIssues`）**不进区域载荷** ——
    # 它由报表面板顶部渲染一次；塞进每块板的 notes 就是同一句话说 N 遍。
    payloads = build_user_json_payloads(
        definition=definition,
        rows=rows,
        combination=combination,
    )
    # 权威格式随载荷带出去（与模拟模式同一套字段）。
    for region in _iter_leaf_regions(definition.get("regions")):
        region_id = str(region.get("id") or "")
        payload = payloads.get(region_id)
        if isinstance(payload, dict):
            _attach_authoritative_format(payload, region)
    for payload in payloads.values():
        payload[SOURCE_MODE_KEY] = SOURCE_MODE_USER_JSON
    return payloads


def generate_simulated_data(
    definition: dict[str, Any], preview_context: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """按定义与冻结的时间窗生成**区域模拟数据**（只在内存里）。

    返回 ``{regionId: payload}``，覆盖所有**非标题**区域。``payload`` 就是
    既有公开预览接口该 componentType 的数据对象：

    - ``METRIC_CARD`` → ``{label, value, unit, precision, yoyPercent,
      comparisonAvailable, windowLabel, dataSource, metrics[]}``
    - ``TABLE`` → ``{columns[], rowNumber, rows[], dataSource}``
    - ``CHART`` → ``{chartKind, grain, xField, yField, unit, xLabels[], yValues[],
      points[], series[]?, dataSource}``
    - ``DATA_QUALITY`` → ``{coverage, missing, duplicates, freshnessSeconds}``
    - ``ANALYSIS`` → ``{goal, analysis, evidenceRefs[]}``
    - ``TEXT`` → ``{rendered, template}``

    结构非法或粒度无法解析时抛 :class:`SimulatedDataError`。
    """
    regions = definition.get("regions")
    if not isinstance(regions, list):
        raise SimulatedDataError(
            "INVALID_DEFINITION", "报表定义缺少 regions 列表。"
        )

    definition_mode = source_mode_of_definition(definition)
    if definition_mode.is_user_json:
        # 用户 JSON 模式：数字来自用户粘贴并经服务端校验的数据，
        # 不是造数器编出来的示例值（ADR 0004 §8）。
        return _generate_user_json_payloads(definition)

    ctx = _build_context(definition, preview_context)
    base = _build_base(definition, ctx)
    room_name = resolve_room_name(room_id_of_definition(definition))
    buckets = _buckets_for_grain(
        ctx,
        base,
        ctx.grain,
        step=ctx.grain_step,
        alignment=ctx.grain_alignment,
        week_start=_week_start_of(definition, {}),
    )

    result: dict[str, dict[str, Any]] = {}
    for region in _iter_leaf_regions(regions):
        region_id = str(region.get("id") or "")
        if not region_id:
            raise SimulatedDataError(
                "INVALID_DEFINITION", "存在没有 id 的区域定义。"
            )
        role = str(region.get("role") or "").upper()
        if role in TITLE_ROLES:
            # 标题区域不产出数据载荷。
            continue
        component = region.get("component") or {}
        ctype = str(component.get("type") or "")
        spec = _preview_spec(region)
        kind = _resolve_kind(region, spec)
        # 列先算一遍：指标清单（目录外指标）与表格 / 图表都用同一份列。
        columns = _columns_of(region, spec)
        metrics = _resolve_metrics(region, spec, kind, columns=columns)
        # 区域级窗口：区域自己声明了统计窗口就按它推导（趋势区常见「近 7 天」，
        # 报表默认可能只有一天）；**没声明就沿用报表窗口** —— 不自己猜一个窗口。
        region_ctx = _region_context(ctx, region)
        # 第五批：**区域粒度**也要跟窗口一起换（粒度决定区间内怎么分桶）。
        # 第七批：**步长**与**对齐**也跟着换 —— 它们同样是分桶口径。
        region_grain_spec = _region_grain_spec(region)
        region_grain = region_grain_spec[0] if region_grain_spec else region_ctx.grain
        region_grain_step = (
            region_grain_spec[1] if region_grain_spec else region_ctx.grain_step
        )
        region_grain_alignment = (
            region_grain_spec[2] if region_grain_spec else region_ctx.grain_alignment
        )
        if (
            region_grain != region_ctx.grain
            or region_grain_step != region_ctx.grain_step
            or region_grain_alignment != region_ctx.grain_alignment
        ):
            region_ctx = _Context(
                timezone=region_ctx.timezone,
                tz=region_ctx.tz,
                start=region_ctx.start,
                end=region_ctx.end,
                grain=region_grain,
                definition_id=region_ctx.definition_id,
                definition_version=region_ctx.definition_version,
                generator_version=region_ctx.generator_version,
                anchor=region_ctx.anchor,
                parameter_values=dict(region_ctx.parameter_values),
                grain_step=region_grain_step,
                grain_alignment=region_grain_alignment,
                runtime_context=dict(region_ctx.runtime_context),
                event_fields=dict(region_ctx.event_fields),
            )
        # 第五批：**生效的对象范围**（报表默认 + 区域收窄）。
        region_scope = _resolve_region_scope(definition, region)
        report_scope_value = _resolve_report_scope(definition)
        scope_changed = bool(
            region_scope.get("selectors")
            and region_scope.get("selectors") != report_scope_value.get("selectors")
        )
        # 第七批：``PER_PERIOD_OBJECT_SET`` —— **本期**用本期自己的对象集合。
        region_object_set = _region_object_set(region)
        # 第七批 G06：**运行参数**收窄对象集合（``FILTER_PARAMETER``）。
        # 参数只作用于**它声明作用范围的区域**（参数面板的 targetRegionIds）。
        parameter_filter = _parameter_narrowing(
            definition, region_id, region_ctx.parameter_values
        )
        if (
            region_ctx is ctx
            and not scope_changed
            and region_object_set is None
            and parameter_filter is None
        ):
            region_base = base
            region_default_buckets = buckets
        else:
            region_base = _build_base(
                definition,
                region_ctx,
                scope=region_scope,
                object_set=region_object_set,
                parameter_filter=parameter_filter,
            )
            region_default_buckets = _buckets_for_grain(
                region_ctx,
                region_base,
                region_ctx.grain,
                step=region_ctx.grain_step,
                alignment=region_ctx.grain_alignment,
                week_start=_week_start_of(definition, region),
            )
        # 区域级种子材料：报表级种子 + **数据身份**（不是展示 id）。
        # 移动 / 成组 / 改样式 → 身份不变 → 数值不漂；
        # 复制 → 展示 id 换新的、身份沿用源的 → 复制件数值与源件一致。
        seed_scope = region_ctx.identity_seed_scope(
            effective_simulation_identity(region) or region_id
        )
        region_buckets = (
            region_default_buckets
            if region_grain == region_ctx.grain
            else _buckets_for_grain(
                region_ctx,
                region_base,
                region_grain,
                step=region_grain_step,
                alignment=region_grain_alignment,
                week_start=_week_start_of(definition, region),
            )
        )
        # 功率桶的噪声也带区域：两个功率趋势板块不该给出同一组点。
        region_powers = _bucket_powers(region_base, region_buckets, seed_scope)

        # -- 第二批：受控模拟单值 + 展示裁剪 + 汇总取值 -------------------
        # 本区域的**字段单值 / 对照值**先算（验收 08 后第 2 项）：它们是
        # 区域展示数据的**输入** —— METRIC_GROUP 分支要用。原先排在载荷
        # 分派**之后**：指标组当第一个出数区域时读到未赋值名字直接崩；
        # 排在别的区域后面则读到**上一个区域**的值。
        field_values = _simulated_field_values(
            region_base, region_ctx, region, seed_scope, room_name
        )
        comparison_values = _comparison_field_values(field_values, seed_scope)

        if ctype == "METRIC_CARD":
            payload = _metric_card_payload(
                region, spec, kind, metrics,
                base=region_base, buckets=region_buckets, powers=region_powers,
                ctx=region_ctx, seed_scope=seed_scope,
            )
        elif ctype == "METRIC_GROUP":
            payload = _metric_group_payload(
                region, spec,
                field_values=field_values,
                comparison_values=comparison_values,
                base=region_base, ctx=region_ctx,
                buckets=region_buckets, powers=region_powers,
                seed_scope=seed_scope,
            )
        elif ctype == "TABLE":
            payload = _table_payload(
                region, spec, kind, base=region_base, buckets=region_buckets, ctx=region_ctx,
                seed_scope=seed_scope, columns=columns, metrics=metrics,
            )
        elif ctype == "CHART":
            payload = _chart_payload(
                region, spec, kind, metrics,
                base=region_base, buckets=region_buckets, powers=region_powers, ctx=region_ctx,
                seed_scope=seed_scope,
            )
        elif ctype in ("MAP", "GANTT", "DIAGRAM", "PLUGIN"):
            # 第七批：地图 / 甘特 / 关系图 / 注册插件。
            # 载荷由 ``extended_component_service`` 按登记处生成（确定性模拟结果）。
            payload = extended_component_service.build_extended_payload(
                region,
                timezone=str(region_ctx.timezone or "Asia/Shanghai"),
                logical_date=str(region_base.window_label or ""),
            )
        elif ctype == "DATA_QUALITY":
            payload = _data_quality_payload(region_base)
        elif ctype == "ANALYSIS":
            payload = _analysis_payload(
                region, base=region_base, buckets=region_buckets, ctx=region_ctx
            )
        elif ctype == "TEXT":
            payload = _text_payload(region, region_ctx, room_name)
        elif ctype == "IMAGE":
            payload = report_component_payload_service.build_image_payload(region)
        elif ctype == "LEGEND":
            payload = report_component_payload_service.build_legend_payload(region)
        elif ctype == "DIVIDER":
            payload = report_component_payload_service.build_divider_payload(region)
        elif ctype == "SPACER":
            payload = report_component_payload_service.build_spacer_payload(region)
        elif ctype == "REPEATER":
            payload = report_component_payload_service.build_repeater_payload(
                region,
                child_regions=[
                    child for child in (region.get("children") or [])
                    if isinstance(child, dict)
                ],
                room_name=room_name,
                logical_date=str(region_base.window_label or ""),
            )
        elif ctype == "TIMELINE":
            payload = report_component_payload_service.build_timeline_payload(
                region, timezone=str(region_ctx.timezone or "Asia/Shanghai"),
            )
        elif ctype == "MATRIX":
            payload = report_component_payload_service.build_matrix_payload(region)
        elif ctype == "PIVOT_TABLE":
            payload = report_component_payload_service.build_pivot_payload(region)
        elif ctype == "PARAMETER_PANEL":
            payload = _parameter_panel_payload(region, definition=definition, ctx=region_ctx)
        elif ctype == "PAGE_HEADER":
            payload = report_component_payload_service.build_page_header_payload(region)
        elif ctype == "PAGE_FOOTER":
            payload = report_component_payload_service.build_page_footer_payload(region)
        elif ctype == "TOC":
            payload = report_component_payload_service.build_toc_payload(region)
        elif ctype == "PAGE_BREAK":
            payload = report_component_payload_service.build_page_break_payload(region)
        else:
            raise SimulatedDataError(
                "UNSUPPORTED_COMPONENT",
                f"区域 {region_id!r} 的组件类型 {ctype!r} 无法生成模拟数据。",
            )
        # 来源模式随载荷带出去（契约表 §1.1：``regions[].payload.sourceMode``）。
        #
        # 区域级记录优先，没记录就用定义级 —— 一份报表不混两种来源的数字，
        # 真混了由校验层拦（``validation_service`` 的来源模式一致性规则）。
        payload[SOURCE_MODE_KEY] = _source_mode_of_region(region, definition_mode).mode
        # 该区域的**权威格式**随载荷带出去（显示格式走权威格式）。
        _attach_authoritative_format(payload, region)
        # 第七批 G06：运行参数收窄了对象集合时，把**可核对的收窄事实**
        # （appliedScope）随载荷带出去 —— 页面与测试都能对上「这次真的收窄了」。
        if parameter_filter:
            payload["appliedScope"] = _applied_scope_facts(region_base, parameter_filter)
        # -- 第二批：受控模拟单值 + 展示裁剪 + 汇总取值 -------------------
        # （field_values / comparison_values 已在本区域**载荷分派前**算好，
        #   见上方 —— 每个区域用自己的，不读别的区域残留。）
        full_rows: list[dict[str, Any]] = []
        visible_rows: list[dict[str, Any]] = []
        if ctype == "TABLE":
            full_rows = [
                row for row in (payload.get("rows") or []) if isinstance(row, dict)
            ]
            visible_rows = _display_pipeline_rows(region, full_rows)
        elif ctype == "CHART":
            full_rows = [
                row for row in (payload.get("points") or []) if isinstance(row, dict)
            ]
            # 时间序列的横轴顺序是数据的含义 —— 排序与前 N 项不作用在它上面。
            is_trend = str(region.get("role") or "").upper() == "TREND"
            visible_rows = _display_pipeline_rows(
                region, full_rows, allow_sort_and_topn=not is_trend
            )
        summary_values = _summary_values(
            region,
            full_rows=full_rows,
            visible_rows=visible_rows,
            field_values=field_values,
        )
        # -- 第五批：计算结果过滤（计算**之后**才裁剪最终结果） ------------
        #
        # 这一层与原始数据过滤（取数前）、展示过滤（渲染时）是三件事：
        # 结果过滤形成该区域的**最终计算结果**。
        result_filter_conditions = _result_filters(region)
        if result_filter_conditions:
            if ctype == "TABLE":
                payload["rows"] = _apply_result_filter(
                    [row for row in (payload.get("rows") or []) if isinstance(row, dict)],
                    result_filter_conditions,
                )
                full_rows = [
                    row for row in (payload.get("rows") or []) if isinstance(row, dict)
                ]
                visible_rows = _display_pipeline_rows(region, full_rows)
                summary_values = _summary_values(
                    region,
                    full_rows=full_rows,
                    visible_rows=visible_rows,
                    field_values=field_values,
                )
            elif ctype == "CHART":
                payload["points"] = _apply_result_filter(
                    [row for row in (payload.get("points") or []) if isinstance(row, dict)],
                    result_filter_conditions,
                )
                full_rows = [
                    row for row in (payload.get("points") or []) if isinstance(row, dict)
                ]
                visible_rows = _display_pipeline_rows(region, full_rows)
        # -- 第五批：质量策略（区域自己的优先，否则继承报表默认） ------------
        #
        # 质量策略在**结果出来之后**处理：丢行、填格、剔重复、判覆盖率。
        # 顺序很要紧：它排在计算结果过滤**之后**、单位转换与公式**之前**，
        # 这样公式看到的是**干净**的数据。
        quality_policy, quality_source = _effective_quality_policy(definition, region)
        if quality_policy:
            changed = _apply_quality_policy_to_payload(
                region, payload, policy=quality_policy, source=quality_source
            )
            if changed:
                if ctype == "TABLE":
                    full_rows = [
                        row for row in (payload.get("rows") or []) if isinstance(row, dict)
                    ]
                    visible_rows = _display_pipeline_rows(region, full_rows)
                elif ctype == "CHART":
                    full_rows = [
                        row for row in (payload.get("points") or []) if isinstance(row, dict)
                    ]
                    visible_rows = _display_pipeline_rows(
                        region, full_rows, allow_sort_and_topn=False
                    )
                summary_values = _summary_values(
                    region,
                    full_rows=full_rows,
                    visible_rows=visible_rows,
                    field_values=field_values,
                )
        # -- 第五批：单位转换 / 受控公式 / 计算策略 -------------------------
        _apply_unit_conversion_to_payload(region, payload)
        _apply_formulas_to_payload(region, payload)
        computation_policy, computation_source = _effective_computation_policy(
            definition, region
        )
        _apply_computation_to_payload(
            region, payload, computation=computation_policy, source=computation_source
        )
        # -- 第五批：比较周期（当前值 / 比较值 / 差值 / 变化率） ------------
        if (region.get("context") or {}).get("comparisons"):
            current_value = _current_value_from_payload(payload)
            comparison = _comparison_payload(
                region,
                definition=definition,
                current_base=region_base,
                current_ctx=region_ctx,
                scope=region_scope,
                current_value=current_value,
                room_name=room_name,
                parameter_filter=parameter_filter,
            )
            if comparison is not None:
                payload["comparison"] = comparison
        # -- 第二批：组件专属的载荷接线（文本 / 指标 / 表格 / 图表） --------
        payload = _decorate_component_payload(
            region, payload,
            field_values=field_values,
            comparison_values=comparison_values,
            full_rows=full_rows,
            visible_rows=visible_rows,
            summary_values=summary_values,
            base=region_base,
            ctx=region_ctx,
            seed_scope=seed_scope,
            room_name=room_name,
        )
        # -- 第三批：区域**实际统计窗口**随载荷带出去 ----------------------
        #
        # 区域自己声明了窗口就按它算（趋势区常是「近 7 天」，报表默认可能只
        # 有一天）；没声明就沿用报表窗口。**这是解析出来的真窗口**，
        # 不是模板标签。
        payload["window"] = {
            "start": region_ctx.start.isoformat(),
            "end": region_ctx.end.isoformat(),
            "timezone": region_ctx.timezone,
            "label": region_base.window_label,
            "known": True,
            # 第七批：窗口**类型**与**事件锚点**（事件相对窗口才有锚点）。
            "type": region_ctx.window_type,
            "eventAnchor": region_ctx.event_anchor,
            "eventAnchorSource": region_ctx.event_anchor_source,
        }
        # 第七批：实际生效的**粒度口径**随载荷带出去（不只留在定义里）。
        payload.setdefault("grain", region_grain)
        payload["grainStep"] = region_grain_step
        payload["grainAlignment"] = region_grain_alignment
        result[region_id] = payload
    return result
