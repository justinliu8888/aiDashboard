"""第四批新增组件的**登记处**（图片资产、图例符号、字段目录、结构化样例）。

第四批引入八类新组件：IMAGE、LEGEND、DIVIDER、SPACER、REPEATER、
TIMELINE、MATRIX、PIVOT_TABLE。

**这份模块是它们唯一的「登记事实」来源**：

* **图片资产**（``IMAGE_ASSETS``）—— 本地静态示意图片。``assetRef`` 只能
  取这里登记过的键；**不接受任意本地文件路径**（那等于把文件系统
  暴露给定义）。每个资产给出默认 alt 与自然尺寸。
* **图例符号**（``LEGEND_SYMBOLS``）—— ``LEGEND.items[].symbolRef``
  只能用这里登记过的符号；不登记就不给 symbolRef。
* **字段目录**（``*_FIELDS``）—— TIMELINE / MATRIX / PIVOT_TABLE / REPEATER
  可绑定的字段、各自的类型与单位。能力目录与后端校验读同一份。
* **结构化样例**（``*_SAMPLE``）—— 后台模拟数据服务提供的**固定**样例：
  分组结果、事件序列、交叉结果、已绑定的汇总结果。样例带「示意」标识，
  不冒充真实业务结果。

**这里不提供新字段**：协议（report-definition-v1.md）里
``ImageComponent`` 只有 assetRef / alt / fit / caption，
``LegendComponent`` 只有 items，其余按协议 §4 区域类型目录。
图片的**显示框宽高**走区域定位 ``layout.placement``（FLOW 的 width 与
minHeight），不是组件上的新字段。
"""
from __future__ import annotations

from typing import Any


# --------------------------------------------------------------------------
# 图片资产登记
# --------------------------------------------------------------------------

#: 已登记的本地静态图片资产。键 = ``assetRef``。
#:
#: ``src`` 是**工作台静态目录下的相对路径**（前端挂载点 ``/playground``）。
#: 这里只登记真实存在的文件；不登记的 ``assetRef`` 一律按「无效资产」
#: 处理（页面显示 alt 文本 + 明确提示，不崩整份报表）。
IMAGE_ASSETS: dict[str, dict[str, Any]] = {
    "machine_room_layout": {
        "assetRef": "machine_room_layout",
        "label": "机房布局示意图",
        "src": "/playground/pages/assets/machine-room-layout.svg",
        "alt": "机房布局示意",
        "width": 640,
        "height": 320,
    },
    "machine_room_overview": {
        "assetRef": "machine_room_overview",
        "label": "机房总览示意图",
        "src": "/playground/pages/assets/machine-room-overview.svg",
        "alt": "机房总览示意",
        "width": 640,
        "height": 320,
    },
}

#: 默认图片资产（模型没指定时用哪个）。取**登记过的第一个**。
DEFAULT_IMAGE_ASSET_REF = "machine_room_layout"


def image_asset(asset_ref: Any) -> dict[str, Any] | None:
    """按 ``assetRef`` 取登记过的图片资产；没登记过返回 ``None``。

    **不接受文件路径**：只有登记表里的键算数。
    """
    key = str(asset_ref or "").strip()
    if not key:
        return None
    asset = IMAGE_ASSETS.get(key)
    return dict(asset) if asset else None


def image_asset_refs() -> list[str]:
    """已登记的图片资产键（给模型看清单用）。"""
    return sorted(IMAGE_ASSETS)


# --------------------------------------------------------------------------
# 图例符号登记
# --------------------------------------------------------------------------

#: 已登记的图例符号。``symbolRef`` 只能用这里登记过的键。
#:
#: 独立图例只**解释颜色与符号**，不承诺与图表联动 —— 协议里
#: ``LegendItem.symbolRef`` 是「注册符号」，没有联动语义。
LEGEND_SYMBOLS: dict[str, dict[str, Any]] = {
    "circle": {"symbolRef": "circle", "label": "实心圆", "shape": "circle"},
    "square": {"symbolRef": "square", "label": "方块", "shape": "square"},
    "triangle": {"symbolRef": "triangle", "label": "三角", "shape": "triangle"},
    "diamond": {"symbolRef": "diamond", "label": "菱形", "shape": "diamond"},
    "line": {"symbolRef": "line", "label": "线段", "shape": "line"},
}


def legend_symbol(symbol_ref: Any) -> dict[str, Any] | None:
    """按 ``symbolRef`` 取登记过的符号；没登记过返回 ``None``。"""
    key = str(symbol_ref or "").strip()
    if not key:
        return None
    symbol = LEGEND_SYMBOLS.get(key)
    return dict(symbol) if symbol else None


def legend_symbol_refs() -> list[str]:
    """已登记的符号键。"""
    return sorted(LEGEND_SYMBOLS)


# --------------------------------------------------------------------------
# 字段目录（类型 / 单位 / 可加性）
# --------------------------------------------------------------------------

#: 字段类型（协议 ``ExpectedField.dataType`` 的取值域）。
FIELD_DATA_TYPES = ("STRING", "INTEGER", "DECIMAL", "BOOLEAN", "DATETIME", "DATE", "JSON")


def _field(
    field_ref: str,
    label: str,
    data_type: str,
    *,
    unit: str = "",
    additive: bool = True,
    role: str = "",
) -> dict[str, Any]:
    """一条字段登记。

    ``additive`` 表示这个量**能不能相加**：比率、百分比这类量
    相加没有意义（协议 §8：百分比汇总必须回到明确的分子分母口径，
    不能直接平均 / 相加百分比）。不可加的字段**不进总计**。
    """
    return {
        "fieldRef": field_ref,
        "label": label,
        "dataType": data_type,
        "unit": unit,
        "additive": additive,
        "role": role,
    }


#: REPEATER 可用的字段（分组字段 + 组内可取值）。
REPEATER_FIELDS: dict[str, dict[str, Any]] = {
    "deviceName": _field("deviceName", "设备名称", "STRING", role="group"),
    "roomName": _field("roomName", "机房名称", "STRING", role="group"),
    "energyKwh": _field("energyKwh", "耗电量", "DECIMAL", unit="kWh"),
}

#: TIMELINE 可用的字段：时间、标签、分类。
TIMELINE_FIELDS: dict[str, dict[str, Any]] = {
    "eventTime": _field("eventTime", "事件时间", "DATETIME", role="time"),
    "eventName": _field("eventName", "事件名称", "STRING", role="label"),
    "eventCategory": _field("eventCategory", "事件分类", "STRING", role="category"),
}

#: MATRIX 可用的字段：行维度、列维度、值。
MATRIX_FIELDS: dict[str, dict[str, Any]] = {
    "deviceName": _field("deviceName", "设备名称", "STRING", role="row"),
    "timeSlot": _field("timeSlot", "时段", "STRING", role="column"),
    "energyKwh": _field("energyKwh", "耗电量", "DECIMAL", unit="kWh", role="value"),
}

#: PIVOT_TABLE 可用的字段：行维度、列维度、值字段。
PIVOT_FIELDS: dict[str, dict[str, Any]] = {
    "roomName": _field("roomName", "机房名称", "STRING", role="row"),
    "deviceName": _field("deviceName", "设备名称", "STRING", role="row"),
    "date": _field("date", "日期", "DATE", role="column"),
    "energyKwh": _field("energyKwh", "耗电量", "DECIMAL", unit="kWh", role="value"),
    "alarmCount": _field("alarmCount", "告警数", "INTEGER", unit="条", role="value"),
    # 比率**不可加**：它不进任何总计（协议 §8）。
    "loadRate": _field(
        "loadRate", "负载率", "DECIMAL", unit="", additive=False, role="value",
    ),
}


def field_of(catalog: dict[str, dict[str, Any]], field_ref: Any) -> dict[str, Any] | None:
    """按 ``fieldRef`` 取字段登记；没登记过返回 ``None``。"""
    key = str(field_ref or "").strip()
    if not key:
        return None
    entry = catalog.get(key)
    return dict(entry) if entry else None


def field_refs(catalog: dict[str, dict[str, Any]], role: str = "") -> list[str]:
    """按用途（role）取字段键；``role`` 为空时取全部。"""
    if not role:
        return sorted(catalog)
    return sorted(key for key, value in catalog.items() if value.get("role") == role)


# --------------------------------------------------------------------------
# 结构化样例（后台模拟数据服务的固定示意数据）
# --------------------------------------------------------------------------

#: 样例的统一标识：所有样例都带它，页面与载荷据此说明「这是示意数据」。
SAMPLE_MARKER = "示意数据"


def _sample_repeater() -> dict[str, Any]:
    """重复区域的分组结果（按设备名称分组）。

    至少两组、名称与值都不同 —— 组间不串值是这一类的核心判据。
    """
    return {
        "marker": SAMPLE_MARKER,
        "groupFields": ["deviceName"],
        "groups": [
            {
                "key": "空调1#",
                "values": {"deviceName": "空调1#", "roomName": "机房A", "energyKwh": 120.4},
            },
            {
                "key": "空调2#",
                "values": {"deviceName": "空调2#", "roomName": "机房A", "energyKwh": 96.8},
            },
            {
                "key": "UPS-01",
                "values": {"deviceName": "UPS-01", "roomName": "机房B", "energyKwh": 74.2},
            },
        ],
    }


def _sample_timeline() -> dict[str, Any]:
    """事件序列（时间 / 名称 / 分类）。

    有两条**同一时刻**的事件（排序必须稳定、都要出现）；
    事件时间是带时区的 ISO 串。
    """
    return {
        "marker": SAMPLE_MARKER,
        "events": [
            {
                "eventTime": "2026-11-11T01:20:00+08:00",
                "eventName": "空调1# 温控告警",
                "eventCategory": "告警",
            },
            {
                "eventTime": "2026-11-11T01:20:00+08:00",
                "eventName": "机房A 温感探头恢复",
                "eventCategory": "运行",
            },
            {
                "eventTime": "2026-11-11T03:05:00+08:00",
                "eventName": "UPS-01 电池切换",
                "eventCategory": "运行",
            },
            {
                "eventTime": "2026-11-11T05:40:00+08:00",
                "eventName": "空调2# 滤网提醒",
                "eventCategory": "维护",
            },
            {
                "eventTime": "2026-11-11T07:15:00+08:00",
                "eventName": "UPS-01 电量低于阈值",
                "eventCategory": "告警",
            },
        ],
    }


def _sample_matrix() -> dict[str, Any]:
    """交叉结果（设备名称 × 时段 → 耗电量）。

    **故意留一个明确的零值和一个缺失组合**：缺失是「没有这条结果」，
    不是 0。

    结果按**记录列表**给出（不是字典）：交叉键重复时能被查出来 ——
    重复的交叉键要**明确诊断**，不许静默求和或取第一行。
    """
    return {
        "marker": SAMPLE_MARKER,
        "rowField": "deviceName",
        "columnField": "timeSlot",
        "valueField": "energyKwh",
        "records": [
            {"deviceName": "空调1#", "timeSlot": "上午", "energyKwh": 62.5},
            {"deviceName": "空调1#", "timeSlot": "下午", "energyKwh": 57.9},
            {"deviceName": "空调2#", "timeSlot": "上午", "energyKwh": 48.0},
            {"deviceName": "空调2#", "timeSlot": "下午", "energyKwh": 48.8},
            # 明确的零值：不是缺失。
            {"deviceName": "UPS-01", "timeSlot": "上午", "energyKwh": 0.0},
            # 缺失组合：这一格**没有结果**，不是 0。
            {"deviceName": "UPS-01", "timeSlot": "下午", "energyKwh": None},
        ],
        "unit": "kWh",
    }


def _sample_pivot() -> dict[str, Any]:
    """透视结果（机房+设备 × 日期 → 耗电量 / 告警数 / 负载率）。

    **总计是随结果一起绑定的已算好的汇总值**，不是前端把明细再求一遍：

    * ``空调2#`` 的行总计 185.3 覆盖**完整口径**（含 2026-11-11），
      而当前可见明细里 2026-11-11 那一格**缺失**；
    * 因此「把可见明细加起来」得到的数与绑定总计**不相等** ——
      这正是协议 §8 要求的「总计来自引擎生成的口径输出」。

    ``loadRate`` 是比率：**不可加**，不进任何总计。
    """
    return {
        "marker": SAMPLE_MARKER,
        "rowDimensions": ["roomName", "deviceName"],
        "columnDimensions": ["date"],
        "valueFields": ["energyKwh", "alarmCount", "loadRate"],
        "rows": [
            {"key": "机房A|空调1#", "values": {"roomName": "机房A", "deviceName": "空调1#"}},
            {"key": "机房A|空调2#", "values": {"roomName": "机房A", "deviceName": "空调2#"}},
            {"key": "机房B|UPS-01", "values": {"roomName": "机房B", "deviceName": "UPS-01"}},
        ],
        "columns": ["2026-11-10", "2026-11-11"],
        "records": [
            {
                "roomName": "机房A", "deviceName": "空调1#", "date": "2026-11-10",
                "energyKwh": 120.4, "alarmCount": 2, "loadRate": 0.62,
            },
            {
                "roomName": "机房A", "deviceName": "空调1#", "date": "2026-11-11",
                "energyKwh": 118.9, "alarmCount": 1, "loadRate": 0.58,
            },
            {
                "roomName": "机房A", "deviceName": "空调2#", "date": "2026-11-10",
                "energyKwh": 96.8, "alarmCount": 0, "loadRate": 0.51,
            },
            {
                "roomName": "机房A", "deviceName": "空调2#", "date": "2026-11-11",
                "energyKwh": None, "alarmCount": 3, "loadRate": 0.49,
            },
            {
                "roomName": "机房B", "deviceName": "UPS-01", "date": "2026-11-10",
                "energyKwh": 74.2, "alarmCount": 1, "loadRate": 0.44,
            },
            {
                "roomName": "机房B", "deviceName": "UPS-01", "date": "2026-11-11",
                "energyKwh": 71.6, "alarmCount": 0, "loadRate": 0.41,
            },
        ],
        # 已算好的汇总输出（**绑定来的**，不是明细求和）。
        "rowTotals": {
            "机房A|空调1#": {"energyKwh": 239.3, "alarmCount": 3},
            "机房A|空调2#": {"energyKwh": 185.3, "alarmCount": 3},
            "机房B|UPS-01": {"energyKwh": 145.8, "alarmCount": 1},
        },
        "columnTotals": {
            "2026-11-10": {"energyKwh": 291.4, "alarmCount": 3},
            "2026-11-11": {"energyKwh": 190.5, "alarmCount": 4},
        },
        "totalsBasis": "FULL_RESULT",
        "totalsNote": "行/列总计来自后台已绑定的完整口径汇总，与当前可见明细可能不同。",
    }


REPEATER_SAMPLE: dict[str, Any] = _sample_repeater()
TIMELINE_SAMPLE: dict[str, Any] = _sample_timeline()
MATRIX_SAMPLE: dict[str, Any] = _sample_matrix()
PIVOT_SAMPLE: dict[str, Any] = _sample_pivot()


# --------------------------------------------------------------------------
# 模拟供数剖面
# --------------------------------------------------------------------------

#: **模拟供数剖面**：同一个组件在不同剖面下拿到不同的**固定**样例。
#:
#: 这是**供数侧**的开关，不是协议字段：产品路径不填它，永远走默认剖面，
#: 行为不变。用途是让「空数据 / 组内取值为空 / 无效时刻 / 交叉键重复」
#: 这几类**故障态**能被真实的渲染路径画出来（验收与故障注入用）。
#:
#: 剖面名**不进能力目录、不进提示词** —— 模型看不到它，也就不会自己乱填。
SAMPLE_PROFILES: dict[str, str] = {
    "EMPTY": "空数据",
    "NULL_GROUP_VALUE": "组内取值为空",
    "INVALID_TIME": "含无效时刻",
    "DUPLICATE_KEY": "交叉键重复",
}


def sample_profile(component: Any) -> str:
    """区域组件上的供数剖面（没有就是默认剖面 ``""``）。"""
    if not isinstance(component, dict):
        return ""
    return str(component.get("dataProfile") or "").strip().upper()


def repeater_sample(profile: str = "") -> dict[str, Any]:
    """重复区域的分组样例（副本）。

    * ``EMPTY``：一组都没有（空数据）；
    * ``NULL_GROUP_VALUE``：组内该字段没有值（**null**，不是 0）。
    """
    import copy

    sample = copy.deepcopy(REPEATER_SAMPLE)
    key = str(profile or "").strip().upper()
    if key == "EMPTY":
        sample["groups"] = []
    elif key == "NULL_GROUP_VALUE":
        for group in sample["groups"]:
            values = group.get("values")
            if isinstance(values, dict):
                values["energyKwh"] = None
    return sample


def timeline_sample(profile: str = "") -> dict[str, Any]:
    """时间线事件样例（副本）。

    * ``EMPTY``：一条事件都没有；
    * ``INVALID_TIME``：多一条**认不出来的时刻**（诊断用）。
    """
    import copy

    sample = copy.deepcopy(TIMELINE_SAMPLE)
    key = str(profile or "").strip().upper()
    if key == "EMPTY":
        sample["events"] = []
    elif key == "INVALID_TIME":
        events = sample.setdefault("events", [])
        events.insert(
            2,
            {
                # 小时 25、分钟 61 —— ISO 也解析不出来，只能进诊断。
                "eventTime": "2026-11-11T25:61:00+08:00",
                "eventName": "巡检记录仪时间字段异常",
                "eventCategory": "告警",
            },
        )
    return sample


def matrix_sample(profile: str = "") -> dict[str, Any]:
    """交叉结果样例（副本）。

    * ``DUPLICATE_KEY``：同一个交叉键出现两次（该格**不取数**，只诊断）。
    """
    import copy

    sample = copy.deepcopy(MATRIX_SAMPLE)
    key = str(profile or "").strip().upper()
    if key == "DUPLICATE_KEY":
        records = sample.setdefault("records", [])
        records.append(
            {"deviceName": "空调1#", "timeSlot": "上午", "energyKwh": 99.9},
        )
    return sample


def pivot_sample(profile: str = "") -> dict[str, Any]:
    """透视结果样例（副本）。

    * ``EMPTY``：一行都没有（空数据）。
    """
    import copy

    sample = copy.deepcopy(PIVOT_SAMPLE)
    key = str(profile or "").strip().upper()
    if key == "EMPTY":
        sample["rows"] = []
        sample["columns"] = []
        sample["records"] = []
        sample["rowTotals"] = {}
        sample["columnTotals"] = {}
    return sample


__all__ = [
    "DEFAULT_IMAGE_ASSET_REF",
    "FIELD_DATA_TYPES",
    "IMAGE_ASSETS",
    "LEGEND_SYMBOLS",
    "MATRIX_FIELDS",
    "MATRIX_SAMPLE",
    "PIVOT_FIELDS",
    "PIVOT_SAMPLE",
    "REPEATER_FIELDS",
    "REPEATER_SAMPLE",
    "SAMPLE_MARKER",
    "SAMPLE_PROFILES",
    "TIMELINE_FIELDS",
    "TIMELINE_SAMPLE",
    "field_of",
    "field_refs",
    "image_asset",
    "image_asset_refs",
    "legend_symbol",
    "legend_symbol_refs",
    "matrix_sample",
    "pivot_sample",
    "repeater_sample",
    "sample_profile",
    "timeline_sample",
]
