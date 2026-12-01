"""第三批验收用的**隔离模拟载荷**（固定样例 + 可切换的运行状态）。

**为什么有这一层**：第三批验收要判的是「条件样式 / 条件显示 / 空态失败 /
窗口质量」这一批**呈现规则**，判据必须**可复现**：同一个阈值在两次运行里
必须命中同一条记录。所以本轮不能靠通用造数器随机的值 —— 它给的是
哈希派生的示意值（765.0 / 750.8 / …），没法断言「600 这一条标红」。

**它是什么**：一份**固定的**样例载荷 + 一份**可切换**的运行状态，
按区域 id 覆盖通用造数器的产出。

**它不是什么**：

* 不是生产数据接入 —— 值全是写死的样例，**带明显的模拟标识**；
* 不是面向普通业务用户的功能 —— 只有载荷里带
  ``simulationState.profile = "batch3_acceptance"`` 时才生效，
  而那个键只能由**验收专用入口**写入；
* 不改定义 —— 切换只改**运行状态**，草稿 id、定义版本、已接受规则与
  撤销历史一律不动。

**切换的是运行状态**（不是编辑）：

``regions.<regionId>.mode``
    ``normal`` / ``empty``（无记录）/ ``failed``（该区域失败）/ ``null``（有结果但值为空）
``regions.<regionId>.value``
    覆盖某个单值（例如异常计数 0 → 2）
``parameters.<name>``
    覆盖某个已登记参数的**当前值**（不改默认值、不建参数面板）
``windowQuality``
    ``unknown`` → 窗口与质量显示为未知
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


#: 验收载荷档案名。只有载荷里的 ``simulationState.profile`` 等于它才生效。
ACCEPTANCE_PROFILE = "batch3_acceptance"

#: 第三批验收草稿里的区域 id → 区域名（**稳定 id**，不随改标题变）。
REGION_ONLINE_RATE = "region_b3_online_rate"
REGION_ENERGY_DETAIL = "region_b3_energy_detail"
REGION_ENERGY_RANK = "region_b3_energy_rank"
REGION_ENERGY_TREND = "region_b3_energy_trend"
REGION_ANOMALY_NOTE = "region_b3_anomaly_note"
REGION_STATUS_CHECK = "region_b3_status_check"
REGION_ZERO_CHECK = "region_b3_zero_check"
REGION_DATA_QUALITY = "region_b3_data_quality"

#: 区域名（给人看的；准备脚本与说明书按这个名字核对）。
REGION_NAMES: dict[str, str] = {
    REGION_ONLINE_RATE: "在线率",
    REGION_ENERGY_DETAIL: "设备耗电明细",
    REGION_ENERGY_RANK: "设备耗电排名",
    REGION_ENERGY_TREND: "耗电趋势",
    REGION_ANOMALY_NOTE: "异常说明",
    REGION_STATUS_CHECK: "状态检查表",
    REGION_ZERO_CHECK: "零值检查",
    REGION_DATA_QUALITY: "数据质量",
}

#: 参数名（已登记参数的**当前值**可被验收入口切换）。
PARAM_SHOW_TREND = "showTrend"


# --------------------------------------------------------------------------
# 固定样例数据
# --------------------------------------------------------------------------

#: 明细表四行：A=400 / B=500 / C=600 / D=空；B、C 的状态是异常。
DETAIL_ROWS: list[dict[str, Any]] = [
    {"deviceName": "设备A", "energyKwh": 400, "status": "正常"},
    {"deviceName": "设备B", "energyKwh": 500, "status": "异常"},
    {"deviceName": "设备C", "energyKwh": 600, "status": "异常"},
    {"deviceName": "设备D", "energyKwh": None, "status": "正常"},
]

#: 状态检查表：一行正常记录。
STATUS_CHECK_ROWS: list[dict[str, Any]] = [
    {"checkName": "设备在线检查", "result": "正常", "checkedAt": "2026-11-09 08:00"},
]

#: 排名柱状图：设备A/B/C = 400/500/600（起点统一蓝色）。
RANK_CATEGORIES: list[str] = ["设备A", "设备B", "设备C"]
RANK_VALUES: list[float] = [400.0, 500.0, 600.0]

#: 趋势图：两条稳定系列（设备A / 设备B），七个自然日。
TREND_CATEGORIES: list[str] = [
    "2026-11-03",
    "2026-11-04",
    "2026-11-05",
    "2026-11-06",
    "2026-11-07",
    "2026-11-08",
    "2026-11-09",
]
TREND_SERIES_A: list[float] = [320.0, 360.0, 400.0, 450.0, 500.0, 550.0, 600.0]
TREND_SERIES_B: list[float] = [200.0, 240.0, 280.0, 320.0, 360.0, 400.0, 440.0]

#: 质量载荷（覆盖率 0.8 / 缺失 2 / 重复 1 / 非法 1 / 新鲜度 60 秒）。
QUALITY_PAYLOAD: dict[str, Any] = {
    "coverage": 0.8,
    "missing": 2,
    "duplicates": 1,
    "invalid": 1,
    "freshnessSeconds": 60,
    "sourceStatusCode": "MOCK_SNAPSHOT",
    "sourceStatus": "模拟数据源（能耗 Mock 源，非生产事实表）",
}

#: 在线率原始比率（0.85 → 显示 85.0%）。
ONLINE_RATE_VALUE = 0.85

#: 零值检查的正常值。
ZERO_VALUE = 0

#: 异常说明的正常样例计数（说明书第2节：正常样例为 0）。
DEFAULT_ANOMALY_COUNT = 0


# --------------------------------------------------------------------------
# 状态
# --------------------------------------------------------------------------

def default_state() -> dict[str, Any]:
    """验收状态的**正常样例**（起点那一版）。"""
    return {
        "profile": ACCEPTANCE_PROFILE,
        "parameters": {PARAM_SHOW_TREND: True},
        "regions": {},
        "windowQuality": "known",
    }


def normalize_state(raw: Any) -> dict[str, Any]:
    """把外部写进来的状态**校验成**合法形状（不认识的一律丢掉）。"""
    state = default_state()
    if not isinstance(raw, dict):
        return state
    if str(raw.get("profile") or "") != ACCEPTANCE_PROFILE:
        return state
    params = raw.get("parameters")
    if isinstance(params, dict):
        for name, value in params.items():
            state["parameters"][str(name)] = value
    regions = raw.get("regions")
    if isinstance(regions, dict):
        for region_id, item in regions.items():
            if not isinstance(item, dict):
                continue
            entry: dict[str, Any] = {}
            mode = str(item.get("mode") or "").strip().lower()
            if mode in ("normal", "empty", "failed", "null"):
                entry["mode"] = mode
            if "value" in item:
                entry["value"] = item.get("value")
            if entry:
                state["regions"][str(region_id)] = entry
    window_quality = str(raw.get("windowQuality") or "known").strip().lower()
    state["windowQuality"] = "unknown" if window_quality == "unknown" else "known"
    return state


def is_acceptance_state(raw: Any) -> bool:
    """这份状态是不是**验收档案**（别的状态一律忽略）。"""
    return isinstance(raw, dict) and str(raw.get("profile") or "") == ACCEPTANCE_PROFILE


# --------------------------------------------------------------------------
# 应用
# --------------------------------------------------------------------------

def _rows_with_override(
    rows: list[dict[str, Any]], region_id: str, state: dict[str, Any]
) -> list[dict[str, Any]]:
    """明细表的值覆盖（X03：C 从 600 改成 450）。"""
    entry = (state.get("regions") or {}).get(region_id) or {}
    value = entry.get("value")
    if value is None or not isinstance(value, (int, float)):
        return [dict(row) for row in rows]
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if item.get("deviceName") == "设备C":
            item["energyKwh"] = value
        out.append(item)
    return out


def _apply_table(
    region_id: str,
    payload: dict[str, Any],
    rows: list[dict[str, Any]],
    state: dict[str, Any],
    region: dict[str, Any] | None = None,
) -> None:
    """表格载荷换成固定样例行（并按**区域权威格式 + 列格式**重算显示串）。

    ``region`` 是这个区域的**真实定义** —— 区域级 ``format``（``SET_FORMAT``
    写下的那一份）必须参与显示串计算，不能用空壳，否则显示与权威格式脱节。

    **展示裁剪也要走同一条链**：固定样例替换的是**源记录**，
    「别名 → 过滤 → 排序 → 前 N 项」是**展示层**的语义 —— 覆盖之后
    仍要按区域绑定跑一遍展示管道，否则「按耗电量降序排列」这类修改
    在验收草稿上看不出效果（实测：第 9 步排序不生效，页面仍是原顺序）。

    分页不在这里做：每页几行是**网页展示**（``component.pageSize``），
    前端按它切页。
    """
    from app.services.display_binding_service import apply_presentation_pipeline
    from app.services.table_payload_service import build_display_rows

    entry = (state.get("regions") or {}).get(region_id) or {}
    mode = str(entry.get("mode") or "normal")
    effective = [] if mode == "empty" else [dict(row) for row in rows]
    if mode == "failed":
        payload["failed"] = True
        payload["status"] = "FAILED"
        payload["error"] = "该区域取数失败（验收隔离样例）。"
        payload["rows"] = []
        payload["visibleRows"] = []
        payload["displayRows"] = []
        return
    if region_id == REGION_ENERGY_DETAIL:
        effective = _rows_with_override(effective, region_id, state)
    region_dict = region if isinstance(region, dict) else {}
    binding = region_dict.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    visible = apply_presentation_pipeline(
        effective,
        field_aliases=binding.get("fieldAliases"),
        presentation_filters=binding.get("presentationFilters"),
        sort=binding.get("sort"),
        top_n=binding.get("topN"),
    )
    payload["rows"] = effective
    payload["visibleRows"] = [dict(row) for row in visible]
    columns = payload.get("columns") or []
    payload["displayRows"] = build_display_rows(region_dict, columns, visible)


def _apply_metric_card(
    region_id: str, payload: dict[str, Any], value: Any, state: dict[str, Any]
) -> None:
    """指标卡载荷换成固定值。

    ``mode`` 的含义（**互不相同**，验收表里逐条核对）：

    * ``normal`` —— 正常值（例如在线率 0.85、零值检查 0）；
    * ``null`` —— **有结果但值为空**：区域仍是 ``OK``，只是值与显示串为空；
    * ``empty`` —— **无结果**：区域状态是 ``EMPTY``（走无数据策略）；
    * ``failed`` —— 取数失败：区域状态是 ``FAILED``（走失败策略）。
    """
    from app.services.report_presentation_service import format_display_value

    entry = (state.get("regions") or {}).get(region_id) or {}
    mode = str(entry.get("mode") or "normal")
    if mode == "failed":
        payload["failed"] = True
        payload["status"] = "FAILED"
        payload["error"] = "该区域取数失败（验收隔离样例）。"
        return
    if mode == "empty":
        # 无结果：没有指标项，也没有值 —— 区域状态由 EMPTY 决定。
        payload["value"] = None
        payload["displayValue"] = None
        payload["metrics"] = []
        payload["status"] = "EMPTY"
        return
    if mode == "null":
        # 「有结果但值为空」：值与显示串都空，**指标项本身还在**
        # （区域仍是 OK —— 空值不是空数据，也不是失败）。
        payload["value"] = None
        payload["displayValue"] = None
        metrics = payload.get("metrics")
        if isinstance(metrics, list) and metrics:
            first = dict(metrics[0])
            first["value"] = None
            first["displayValue"] = None
            payload["metrics"] = [first, *[dict(item) for item in metrics[1:]]]
        return
    payload["value"] = value
    metrics = payload.get("metrics")
    if isinstance(metrics, list) and metrics:
        first = dict(metrics[0])
        first["value"] = value
        fmt = first.get("format") if isinstance(first.get("format"), dict) else {}
        if fmt:
            first["displayValue"] = format_display_value(
                value, fmt, unit=str(first.get("unit") or "")
            )
        metrics = [first, *[dict(item) for item in metrics[1:]]]
        payload["metrics"] = metrics
    fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    if fmt:
        payload["displayValue"] = format_display_value(
            value, fmt, unit=str(payload.get("unit") or "")
        )


def _apply_chart(payload: dict[str, Any], state: dict[str, Any]) -> None:
    """图表载荷换成固定样例（分类、系列、配色）。"""
    entry = (state.get("regions") or {}).get(REGION_ENERGY_RANK) or {}
    mode = str(entry.get("mode") or "normal")
    if mode == "failed":
        payload["failed"] = True
        payload["status"] = "FAILED"
        payload["error"] = "该区域取数失败（验收隔离样例）。"
        return
    if mode == "empty":
        payload["xLabels"] = []
        payload["displayXLabels"] = []
        payload["yValues"] = []
        payload["points"] = []
        payload["series"] = []
        payload["seriesKeys"] = []
        payload["status"] = "EMPTY"
        return
    payload["xLabels"] = list(RANK_CATEGORIES)
    payload["yValues"] = list(RANK_VALUES)
    payload["displayXLabels"] = list(RANK_CATEGORIES)
    payload["points"] = [
        {"deviceName": label, "energyKwh": value}
        for label, value in zip(RANK_CATEGORIES, RANK_VALUES)
    ]
    payload["series"] = [
        {
            "metricKey": "metric.b3.energy",
            "label": "耗电量",
            "kind": "energy",
            "unit": "kWh",
            "yField": "energyKwh",
            "yValues": list(RANK_VALUES),
            "points": list(payload["points"]),
        }
    ]
    payload["seriesColors"] = {"metric.b3.energy": "#1F77B4"}
    payload["seriesKeys"] = ["metric.b3.energy"]
    payload["xField"] = "deviceName"
    payload["yField"] = "energyKwh"
    payload["unit"] = "kWh"


def _apply_trend(payload: dict[str, Any], state: dict[str, Any]) -> None:
    """趋势图载荷换成两条稳定系列（七个自然日）。"""
    entry = (state.get("regions") or {}).get(REGION_ENERGY_TREND) or {}
    mode = str(entry.get("mode") or "normal")
    if mode == "failed":
        payload["failed"] = True
        payload["status"] = "FAILED"
        payload["error"] = "该区域取数失败（验收隔离样例）。"
        return
    if mode == "empty":
        payload["xLabels"] = []
        payload["displayXLabels"] = []
        payload["yValues"] = []
        payload["points"] = []
        payload["series"] = []
        payload["seriesKeys"] = []
        payload["status"] = "EMPTY"
        return
    payload["xLabels"] = list(TREND_CATEGORIES)
    payload["displayXLabels"] = list(TREND_CATEGORIES)
    payload["yValues"] = list(TREND_SERIES_A)
    payload["points"] = [
        {"timestamp": label, "energyKwh": value}
        for label, value in zip(TREND_CATEGORIES, TREND_SERIES_A)
    ]
    payload["series"] = [
        {
            "metricKey": "metric.b3.trend.a",
            "label": "设备A",
            "kind": "energy",
            "unit": "kWh",
            "yField": "energyKwh",
            "yValues": list(TREND_SERIES_A),
            "points": list(payload["points"]),
        },
        {
            "metricKey": "metric.b3.trend.b",
            "label": "设备B",
            "kind": "energy",
            "unit": "kWh",
            "yField": "energyKwh",
            "yValues": list(TREND_SERIES_B),
            "points": [
                {"timestamp": label, "energyKwh": value}
                for label, value in zip(TREND_CATEGORIES, TREND_SERIES_B)
            ],
        },
    ]
    payload["seriesColors"] = {
        "metric.b3.trend.a": "#1F77B4",
        "metric.b3.trend.b": "#2CA02C",
    }
    payload["seriesKeys"] = ["metric.b3.trend.a", "metric.b3.trend.b"]
    payload["xField"] = "timestamp"
    payload["yField"] = "energyKwh"
    payload["unit"] = "kWh"


def _apply_text(payload: dict[str, Any], state: dict[str, Any]) -> None:
    """文字区：异常计数的**当前值**可切换（0 → 2）。"""
    entry = (state.get("regions") or {}).get(REGION_ANOMALY_NOTE) or {}
    mode = str(entry.get("mode") or "normal")
    if mode == "failed":
        payload["failed"] = True
        payload["status"] = "FAILED"
        payload["error"] = "该区域取数失败（验收隔离样例）。"
        payload["rendered"] = ""
        return
    if mode == "empty":
        payload["rendered"] = ""
        payload["status"] = "EMPTY"
        return
    value = entry.get("value")
    if value is None:
        # 验收档案的**正常样例**异常计数是 0（说明书第2节），
        # 不是通用造数器算出来的哈希值 —— 这里显式落到 0。
        value = DEFAULT_ANOMALY_COUNT
    payload.setdefault("fieldValues", {})
    if isinstance(payload.get("fieldValues"), dict):
        payload["fieldValues"]["totalAlarmCount"] = value
    bindings = payload.get("bindings")
    if not isinstance(bindings, list):
        return
    updated: list[Any] = []
    for binding in bindings:
        if not isinstance(binding, dict):
            updated.append(binding)
            continue
        item = dict(binding)
        if str(item.get("fieldRef") or "") == "totalAlarmCount":
            item["value"] = value
            item["resolved"] = True
        updated.append(item)
    payload["bindings"] = updated


def _apply_quality(payload: dict[str, Any], state: dict[str, Any]) -> None:
    """质量载荷：固定样例，或「窗口与质量未知」时全部置空。"""
    if str(state.get("windowQuality") or "known") == "unknown":
        for key in (
            "coverage",
            "missing",
            "duplicates",
            "invalid",
            "freshnessSeconds",
            "sourceStatus",
            "sourceStatusCode",
        ):
            payload[key] = None
        payload["qualityKnown"] = False
        return
    payload.update(QUALITY_PAYLOAD)
    payload["qualityKnown"] = True


def _blank_window(payload: dict[str, Any]) -> None:
    """「窗口与质量未知」时：窗口也**取不到**，不显示编出来的日期。

    只把 ``known`` 置成 ``False`` 并清空起止与标签 —— **不编一个假窗口**
    （协议：窗口与质量取不到就显示未知，不拿报表默认窗口冒充）。
    """
    window = payload.get("window")
    if isinstance(window, dict):
        payload["window"] = {
            "known": False,
            "label": "",
            "start": "",
            "end": "",
            "timezone": "",
        }


def apply_acceptance_profile(
    definition: dict[str, Any],
    payloads: dict[str, dict[str, Any]],
    state: dict[str, Any] | None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """把**验收样例**覆盖到已生成的载荷上。

    返回 ``(覆盖后的载荷, 生效的参数当前值)``。

    **只改载荷，不改定义**：草稿 id、定义版本、已接受规则与撤销历史一律不动。
    """
    if not is_acceptance_state(state):
        return payloads, {}
    normalized = normalize_state(state)
    regions_by_id: dict[str, dict[str, Any]] = {}
    for region in (definition.get("regions") or []):
        if isinstance(region, dict) and region.get("id"):
            regions_by_id[str(region.get("id"))] = region
    out: dict[str, dict[str, Any]] = {}
    for region_id, payload in payloads.items():
        item = dict(payload) if isinstance(payload, dict) else {}
        region = regions_by_id.get(region_id)
        try:
            if region_id == REGION_ONLINE_RATE:
                _apply_metric_card(region_id, item, ONLINE_RATE_VALUE, normalized)
            elif region_id == REGION_ENERGY_DETAIL:
                _apply_table(region_id, item, DETAIL_ROWS, normalized, region)
            elif region_id == REGION_STATUS_CHECK:
                _apply_table(region_id, item, STATUS_CHECK_ROWS, normalized, region)
            elif region_id == REGION_ZERO_CHECK:
                _apply_metric_card(region_id, item, ZERO_VALUE, normalized)
            elif region_id == REGION_ENERGY_RANK:
                _apply_chart(item, normalized)
            elif region_id == REGION_ENERGY_TREND:
                _apply_trend(item, normalized)
            elif region_id == REGION_ANOMALY_NOTE:
                _apply_text(item, normalized)
            elif region_id == REGION_DATA_QUALITY:
                _apply_quality(item, normalized)
        except Exception as exc:  # noqa: BLE001 — 覆盖失败就保留通用造数器的产出
            logger.warning("验收样例覆盖失败（保留通用载荷）：region=%s error=%s", region_id, exc)
            out[region_id] = payload
            continue
        out[region_id] = item
    # 「窗口与质量未知」：窗口**也**取不到 —— 质量空着、窗口还显示真实起止，
    # 那是自相矛盾（实测：第 18 步切未知后质量显示未知、窗口标签仍显示
    # 七天起止）。
    if str(normalized.get("windowQuality") or "known") == "unknown":
        for item in out.values():
            if isinstance(item, dict):
                _blank_window(item)
    return out, dict(normalized.get("parameters") or {})


__all__ = [
    "ACCEPTANCE_PROFILE",
    "DEFAULT_ANOMALY_COUNT",
    "DETAIL_ROWS",
    "ONLINE_RATE_VALUE",
    "PARAM_SHOW_TREND",
    "QUALITY_PAYLOAD",
    "RANK_CATEGORIES",
    "RANK_VALUES",
    "REGION_ANOMALY_NOTE",
    "REGION_DATA_QUALITY",
    "REGION_ENERGY_DETAIL",
    "REGION_ENERGY_RANK",
    "REGION_ENERGY_TREND",
    "REGION_NAMES",
    "REGION_ONLINE_RATE",
    "REGION_STATUS_CHECK",
    "REGION_ZERO_CHECK",
    "STATUS_CHECK_ROWS",
    "TREND_CATEGORIES",
    "TREND_SERIES_A",
    "TREND_SERIES_B",
    "apply_acceptance_profile",
    "default_state",
    "is_acceptance_state",
    "normalize_state",
]
