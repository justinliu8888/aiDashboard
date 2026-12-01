"""预览服务（节点 9 PREVIEWING）。

真实版由 Java 预览引擎跑真实 SQL/ClickHouse 查询。本模块：
    - 读取 saved definition；
    - 为每个 region 根据组件类型从 mock_data_service 拿对应数据；
    - 产出 ReportRunPreview + resultRef（指向内存里的真实数据）。

**预览必须服从定义**：草稿里写了过滤 / TopN / 派生列 / 条件样式 / 时间窗，
预览就按它出数。否则用户看到的和草稿承诺的不是一回事。

数据协议说明：
    - 每个 region 的实际渲染数据存在 _preview_results 字典里，key = reportRunId；
    - 前端拿到 reportRunId 后，调 GET /api/report/preview/{reportRunId} 读详细数据渲染。
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

from app.schemas.agent import QualitySummary, ReportRunPreview
from app.services.acceptance_simulation_service import apply_acceptance_profile
from app.services.conditional_style_service import (
    REGION_STATUS_FAILED,
    REPORT_STATUS_FAILED,
    evaluate_region,
    report_status,
)
from app.services.edit_time_resolver import DEFAULT_TIMEZONE
from app.services.extended_contract import STATISTICS_GRAINS
from app.services.parameter_service import effective_parameter_values
from app.services.mock_data_service import (
    HourlyPoint,
    RoomEnergySnapshot,
    build_snapshot,
    definition_timezone,
    resolve_room_name,
    snapshot_to_dict,
)
from app.services.simulated_data_service import (
    GENERATOR_VERSION,
    SimulatedDataError,
    generate_simulated_data,
)
from app.services.template_definition_service import adapt_preview_spec


logger = logging.getLogger(__name__)


@dataclass
class PreviewRecord:
    reportRunId: str
    definitionId: str
    snapshot: RoomEnergySnapshot
    regions: list[dict[str, Any]]
    qualitySummary: QualitySummary
    logicalDate: str
    reportName: str
    anomalies: list[dict[str, Any]]
    # 报表口径下的总量与环比（可能是过滤后/多日窗口的，和原始房间快照不同）
    scopeTotalKwh: float | None = None
    scopeYoyPercent: float | None = None


def _region_window(region: dict[str, Any]) -> dict[str, Any]:
    """取区域声明的相对时间窗（没有就按昨日）。"""
    context = region.get("context") if isinstance(region.get("context"), dict) else {}
    window = context.get("timeWindow") or {}
    value = window.get("value") if isinstance(window.get("value"), dict) else window
    if value.get("type") == "CALENDAR":
        return {
            "unit": str(value.get("unit", "DAY")).upper(),
            "count": int(value.get("count", 1) or 1),
            "offset": int(value.get("offset", -1) if value.get("offset") is not None else -1),
        }
    return {"unit": "DAY", "count": 1, "offset": -1}


def _window_dates(snap: RoomEnergySnapshot, region: dict[str, Any]) -> list[str]:
    """窗口覆盖的自然日列表。

    快照的 logicalDate 代表「昨天」（offset = -1）。窗口从
    ``D + offset`` 开始、覆盖 ``count`` 天，D = logicalDate + 1 天。
    """
    window = _region_window(region)
    if window["unit"] != "DAY":
        return [snap.logicalDate]
    base = date.fromisoformat(snap.logicalDate)
    start = base + timedelta(days=1 + window["offset"])
    return [
        (start + timedelta(days=index)).isoformat()
        for index in range(max(1, window["count"]))
    ]


def _previous_period_dates(
    snap: RoomEnergySnapshot, region: dict[str, Any]
) -> list[str]:
    """上一周期的自然日列表（用于「前一日耗电」）。"""
    window = _region_window(region)
    current = _window_dates(snap, region)
    if window["unit"] != "DAY" or len(current) <= 1:
        base = date.fromisoformat(current[-1])
        return [(base - timedelta(days=1)).isoformat()]
    span = len(current)
    base = date.fromisoformat(current[0])
    return [
        (base - timedelta(days=span) + timedelta(days=index)).isoformat()
        for index in range(span)
    ]


def _region_filters(region: dict[str, Any]) -> list[dict[str, Any]]:
    """取区域 pipeline 里的过滤条件。"""
    nodes = (((region.get("data") or {}).get("pipeline") or {}).get("nodes") or [])
    for node in nodes:
        if node.get("type") == "FILTER":
            return list(node.get("conditions") or [])
    return []


def _match_condition(row: dict[str, Any], condition: dict[str, Any]) -> bool:
    field_ref = condition.get("fieldRef")
    if not field_ref:
        return True
    values = condition.get("values") or []
    op = str(condition.get("op") or "IN").upper().replace(" ", "_").replace("-", "_")
    actual = row.get(field_ref)
    if op in ("IN",):
        return str(actual) in {str(v) for v in values}
    if op in ("NOT_IN",):
        return str(actual) not in {str(v) for v in values}
    if op in ("EQ",):
        return str(actual) == str(values[0] if values else "")
    if op in ("NE",):
        return str(actual) != str(values[0] if values else "")
    try:
        left = float(actual)
        right = float(values[0] if values else 0)
    except (TypeError, ValueError):
        return True
    if op == "GT":
        return left > right
    if op == "GTE":
        return left >= right
    if op == "LT":
        return left < right
    if op == "LTE":
        return left <= right
    return True


def _apply_filters(
    rows: list[dict[str, Any]], conditions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """按过滤条件筛行。"""
    if not conditions:
        return rows
    return [
        row
        for row in rows
        if all(_match_condition(row, condition) for condition in conditions)
    ]


def _device_rows(snap: RoomEnergySnapshot) -> list[dict[str, Any]]:
    return [
        {
            "deviceId": d.deviceId,
            "deviceName": d.deviceName,
            "deviceType": d.deviceType,
            "energyKwh": d.energyKwh,
        }
        for d in snap.deviceRanking
    ]


def _daily_total(
    room_id: str,
    room_name: str,
    logical_date: str,
    timezone: str = DEFAULT_TIMEZONE,
) -> float:
    return build_snapshot(
        room_id=room_id,
        room_name=room_name,
        logical_date=logical_date,
        timezone=timezone,
    ).totalEnergyKwh


def _scope_total(
    region: dict[str, Any],
    snap: RoomEnergySnapshot,
    *,
    room_id: str,
    room_name: str,
    timezone: str = DEFAULT_TIMEZONE,
) -> float:
    """报表口径的总量：当前时间窗 + 当前过滤条件下的总耗电。

    指标卡、页面摘要、环比分母、分析段全部走这一个函数，
    保证同一份报表里不会出现两种总量口径。
    """
    dates = _window_dates(snap, region)
    conditions = _region_filters(region)
    device_metric = any(
        node.get("metricRef") == "metric.machine_room.device_energy"
        for node in ((region.get("data") or {}).get("pipeline") or {}).get("nodes", [])
    )
    if conditions or device_metric:
        # 有过滤时，总耗电只算被选中的设备，口径和表格保持一致。
        total = 0.0
        for logical_date in dates:
            day_snapshot = build_snapshot(
                room_id=room_id,
                room_name=room_name,
                logical_date=logical_date,
                timezone=timezone,
            )
            total += sum(
                row.get("energyKwh", 0)
                for row in _apply_filters(_device_rows(day_snapshot), conditions)
            )
        return round(total, 1)
    if len(dates) > 1:
        return round(
            sum(_daily_total(room_id, room_name, d, timezone) for d in dates), 1
        )
    return snap.totalEnergyKwh


def _previous_scope_total(
    region: dict[str, Any],
    snap: RoomEnergySnapshot,
    *,
    room_id: str,
    room_name: str,
    timezone: str = DEFAULT_TIMEZONE,
) -> float | None:
    """上一周期、**同一过滤条件**下的总耗电（环比的分母）。

    没有上一周期数据时返回 None——调用方要如实说明「无法比较」，
    不能拿全机房数据兜底。
    """
    dates = _previous_period_dates(snap, region)
    if not dates:
        return None
    conditions = _region_filters(region)
    total = 0.0
    for logical_date in dates:
        day_snapshot = build_snapshot(
            room_id=room_id,
            room_name=room_name,
            logical_date=logical_date,
            timezone=timezone,
        )
        total += sum(
            row.get("energyKwh", 0)
            for row in _apply_filters(_device_rows(day_snapshot), conditions)
        )
    return round(total, 1)


def _scope_comparison(
    region: dict[str, Any],
    snap: RoomEnergySnapshot,
    *,
    room_id: str,
    room_name: str,
    timezone: str = DEFAULT_TIMEZONE,
) -> dict[str, Any]:
    """同口径环比：当前窗口总量 vs 上一周期同过滤条件总量。

    ``percent`` 为 None 表示无法比较（上一周期无数据或分母为 0），
    调用方必须显式说明，不得退回全机房口径。
    """
    current = _scope_total(
        region, snap, room_id=room_id, room_name=room_name, timezone=timezone
    )
    previous = _previous_scope_total(
        region, snap, room_id=room_id, room_name=room_name, timezone=timezone
    )
    days = len(_window_dates(snap, region))
    percent: float | None = None
    if previous is not None and previous > 0:
        percent = round((current - previous) / previous * 100, 1)
    return {
        "current": current,
        "previous": previous,
        "percent": percent,
        "days": days,
        "available": percent is not None,
    }


def _region_id_from_ref(output_ref: str | None) -> str | None:
    """从 ``region:<regionId>/output:main`` 里取区域 id。"""
    text = str(output_ref or "")
    if not text.startswith("region:"):
        return None
    return text[len("region:") :].split("/", 1)[0] or None


def _scope_region(regions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """挑一个代表报表口径（过滤 + 时间窗）的区域。

    优先用指标卡：它同时承载过滤条件和时间窗，是报表口径的权威来源。
    """
    for wanted in ("METRIC_CARD", "TABLE", "CHART"):
        for region in regions:
            if (region.get("component") or {}).get("type") == wanted:
                return region
    for region in regions:
        if _region_filters(region):
            return region
    return None


def _window_scope_label(dates: list[str]) -> str:
    """分析段用的窗口标签：单日就是那一天，多日给区间。"""
    if not dates:
        return "—"
    if len(dates) == 1:
        return dates[0]
    return f"{dates[0]} ~ {dates[-1]}（{len(dates)} 天）"


def _trend_peak_label(payload: dict[str, Any] | None) -> str | None:
    """从趋势区**已经算好**的数据里取峰值所在的横轴标签。"""
    if not payload:
        return None
    labels = payload.get("xLabels")
    values = payload.get("yValues")
    if labels and values and len(labels) == len(values):
        best = max(range(len(values)), key=lambda i: values[i])
        return str(labels[best])
    rows = payload.get("rows") or []
    if rows:
        best = max(rows, key=lambda r: r.get("energyKwh") or 0)
        timestamp = str(best.get("timestamp") or "")
        return timestamp[11:16] if len(timestamp) >= 16 else timestamp
    return None


def _device_rows_for_window(
    region: dict[str, Any],
    snap: RoomEnergySnapshot,
    *,
    room_id: str,
    room_name: str,
    timezone: str = DEFAULT_TIMEZONE,
) -> list[dict[str, Any]]:
    """窗口覆盖多天时，按设备把各天的耗电累加；单日就是当天明细。

    否则多日窗口的排名表会停留在单日数值，和卡片总量、趋势图不同窗口。
    """
    dates = _window_dates(snap, region)
    if len(dates) <= 1:
        return _device_rows(snap)
    totals: dict[str, dict[str, Any]] = {}
    for logical_date in dates:
        day_snapshot = build_snapshot(
            room_id=room_id,
            room_name=room_name,
            logical_date=logical_date,
            timezone=timezone,
        )
        for row in _device_rows(day_snapshot):
            acc = totals.setdefault(row["deviceId"], {**row, "energyKwh": 0.0})
            acc["energyKwh"] = acc["energyKwh"] + row.get("energyKwh", 0)
    return [
        {**row, "energyKwh": round(row["energyKwh"], 1)} for row in totals.values()
    ]


def _previous_device_rows(
    room_id: str,
    room_name: str,
    dates: list[str],
    timezone: str = DEFAULT_TIMEZONE,
) -> dict[str, float]:
    """上一周期每台设备的耗电（按 deviceId 索引）。"""
    totals: dict[str, float] = {}
    for logical_date in dates:
        snapshot = build_snapshot(
            room_id=room_id,
            room_name=room_name,
            logical_date=logical_date,
            timezone=timezone,
        )
        for device in snapshot.deviceRanking:
            totals[device.deviceId] = totals.get(device.deviceId, 0.0) + device.energyKwh
    return totals


def _derive_columns(
    rows: list[dict[str, Any]],
    region: dict[str, Any],
    snap: RoomEnergySnapshot,
    *,
    room_id: str,
    room_name: str,
    total_energy: float,
    timezone: str = DEFAULT_TIMEZONE,
) -> None:
    """就地补齐派生列的值。"""
    derived = (region.get("binding") or {}).get("derivedColumns") or []
    if not derived:
        return
    previous = _previous_device_rows(
        room_id,
        room_name,
        _previous_period_dates(snap, region),
        timezone,
    )
    for row in rows:
        prev_value = previous.get(row.get("deviceId"))
        for column in derived:
            kind = str(column.get("kind") or "").upper()
            field_ref = column.get("fieldRef")
            if not field_ref:
                continue
            if kind == "PREVIOUS_PERIOD":
                row[field_ref] = round(prev_value, 1) if prev_value is not None else None
            elif kind == "GROWTH_RATE":
                if prev_value:
                    row[field_ref] = round(
                        (row.get("energyKwh", 0) - prev_value) / prev_value * 100, 1
                    )
                else:
                    row[field_ref] = None
            elif kind == "SHARE_OF_TOTAL":
                if total_energy:
                    row[field_ref] = round(
                        row.get("energyKwh", 0) / total_energy * 100, 1
                    )
                else:
                    row[field_ref] = None


def _style_rows(rows: list[dict[str, Any]], hints: list[dict[str, Any]]) -> None:
    """就地补上行级条件样式标记。

    只处理"高亮"类规则（``HIGHLIGHT_*``）；``SORT`` 是排序指令，
    不是行样式，不能当成高亮条件。
    """
    if not hints:
        return
    highlight_hints = [
        hint
        for hint in hints
        if str(hint.get("rule") or "HIGHLIGHT_ABOVE_THRESHOLD").upper().startswith(
            "HIGHLIGHT"
        )
    ]
    if not highlight_hints:
        return
    for row in rows:
        matched: list[dict[str, Any]] = []
        for hint in highlight_hints:
            field_ref = hint.get("fieldRef")
            if not field_ref:
                continue
            value = row.get(field_ref)
            if value is None:
                continue
            threshold = hint.get("threshold")
            comparison = str(hint.get("comparison") or "GT").upper()
            try:
                left = float(value)
                right = float(threshold if threshold is not None else 0)
            except (TypeError, ValueError):
                continue
            hit = (
                left > right
                if comparison == "GT"
                else left >= right
                if comparison == "GTE"
                else left < right
                if comparison == "LT"
                else left <= right
                if comparison == "LTE"
                else left == right
                if comparison == "EQ"
                else left != right
            )
            if hit:
                matched.append(
                    {
                        "style": hint.get("style", "RED"),
                        "fieldRef": field_ref,
                        "value": left,
                        "threshold": right,
                        "comparison": comparison,
                    }
                )
        if matched:
            row["styleHints"] = matched
            row["rowStyle"] = {"class": matched[0]["style"].lower()}


class PreviewService:
    def __init__(self) -> None:
        self._store: dict[str, PreviewRecord] = {}
        self._lock = Lock()

    def run_preview(
        self,
        *,
        definitionId: str,
        definitionDraft: dict[str, Any],
    ) -> tuple[ReportRunPreview, PreviewRecord]:
        """根据报表定义跑一次预览。"""
        scope = (definitionDraft.get("defaults") or {}).get("scope") or {}
        selectors = scope.get("selectors") or {}
        room_ids = selectors.get("machineRoomId") or ["room_a"]
        room_id = room_ids[0]
        room_name = resolve_room_name(room_id)

        # 预览层按**定义里声明的时区**取数：数据侧的时间戳必须和
        # defaults.timeWindow.timezone 是同一个时区（A1-P3-02）。
        timezone = definition_timezone(definitionDraft)
        snapshot = build_snapshot(
            room_id=room_id, room_name=room_name, timezone=timezone
        )
        regions = self._build_region_results(
            definitionDraft,
            snapshot,
            room_id=room_id,
            room_name=room_name,
            timezone=timezone,
        )

        quality_summary = QualitySummary(
            coverage=snapshot.quality.get("coverage"),
            missing=snapshot.quality.get("missing"),
            duplicates=snapshot.quality.get("duplicates"),
            freshnessSeconds=snapshot.quality.get("freshnessSeconds"),
        )

        report_name = (definitionDraft.get("metadata") or {}).get("name") or "报表"
        run_id = f"run_{uuid.uuid4().hex[:8]}"
        logical_time = f"{snapshot.logicalDate}T00:00:00+08:00"

        # 报表口径（过滤条件 + 时间窗）由指标卡 / 排名表 / 趋势图共同承载，
        # 页面摘要必须和它们一致：带设备过滤的报表不能显示全机房总量。
        scope_region = _scope_region(definitionDraft.get("regions") or [])
        scope_total: float | None = None
        scope_yoy: float | None = None
        window_label = f"{snapshot.logicalDate} 全天"
        if scope_region is not None:
            comparison = _scope_comparison(
                scope_region,
                snapshot,
                room_id=room_id,
                room_name=room_name,
                timezone=timezone,
            )
            scope_total = comparison["current"]
            scope_yoy = comparison["percent"]
            window_label = self._window_label(_window_dates(snapshot, scope_region))

        status = "SUCCEEDED"
        if snapshot.anomalies:
            status = "PARTIAL"

        preview = ReportRunPreview(
            reportRunId=run_id,
            status=status,
            logicalTime=logical_time,
            windowLabel=window_label,
            qualitySummary=quality_summary,
            resultRef=f"inmemory://report_runs/{run_id}",
        )

        record = PreviewRecord(
            reportRunId=run_id,
            definitionId=definitionId,
            snapshot=snapshot,
            regions=regions,
            qualitySummary=quality_summary,
            logicalDate=snapshot.logicalDate,
            reportName=report_name,
            anomalies=snapshot.anomalies,
            scopeTotalKwh=scope_total,
            scopeYoyPercent=scope_yoy,
        )
        with self._lock:
            self._store[run_id] = record

        logger.info(
            "[preview_service] run_preview definitionId=%s runId=%s status=%s regions=%d",
            definitionId,
            run_id,
            status,
            len(regions),
        )
        return preview, record

    def get(self, run_id: str) -> PreviewRecord | None:
        return self._store.get(run_id)

    def get_result_payload(self, run_id: str) -> dict[str, Any] | None:
        record = self.get(run_id)
        if record is None:
            return None
        snapshot = snapshot_to_dict(record.snapshot)
        # 摘要里的总量/环比要和报表口径一致：
        # 带设备过滤或多日窗口的报表不能显示全机房单日总量。
        if record.scopeTotalKwh is not None:
            snapshot["totalEnergyKwh"] = record.scopeTotalKwh
        if record.scopeYoyPercent is not None:
            snapshot["yoyPercent"] = record.scopeYoyPercent
        return {
            "reportRunId": record.reportRunId,
            "definitionId": record.definitionId,
            "reportName": record.reportName,
            "logicalDate": record.logicalDate,
            "snapshot": snapshot,
            "regions": record.regions,
            "qualitySummary": {
                "coverage": record.qualitySummary.coverage,
                "missing": record.qualitySummary.missing,
                "duplicates": record.qualitySummary.duplicates,
                "freshnessSeconds": record.qualitySummary.freshnessSeconds,
            },
            "anomalies": record.anomalies,
        }

    # ---------- 内部：按组件类型拼区域数据 ----------

    def _build_region_results(
        self,
        definitionDraft: dict[str, Any],
        snapshot: RoomEnergySnapshot,
        *,
        room_id: str = "room_a",
        room_name: str = "A 机房",
        timezone: str = DEFAULT_TIMEZONE,
    ) -> list[dict[str, Any]]:
        regions = definitionDraft.get("regions") or []
        region_map = {r.get("id"): r for r in regions if r.get("id")}
        payload_map: dict[str, dict[str, Any]] = {}
        prepared: list[tuple[dict[str, Any], dict[str, Any] | None]] = []

        # 第一遍：先算非分析区，分析段才有「同报表已算好的结果」可引用。
        for region in regions:
            ctype = (region.get("component") or {}).get("type")
            if ctype == "ANALYSIS":
                prepared.append((region, None))
                continue
            payload = self._payload_for(
                region,
                ctype,
                snapshot,
                room_id=room_id,
                room_name=room_name,
                timezone=timezone,
            )
            payload_map[region.get("id")] = payload
            prepared.append((region, payload))

        results: list[dict[str, Any]] = []
        for region, payload in prepared:
            ctype = (region.get("component") or {}).get("type")
            if payload is None:
                payload = self._analysis_payload(
                    region,
                    snapshot,
                    region_map=region_map,
                    payload_map=payload_map,
                    room_id=room_id,
                    room_name=room_name,
                    timezone=timezone,
                )
            results.append(
                {
                    "regionId": region.get("id"),
                    "name": region.get("name"),
                    "role": region.get("role"),
                    "componentType": ctype,
                    "payload": payload,
                }
            )
        return results

    def _analysis_payload(
        self,
        region: dict[str, Any],
        snap: RoomEnergySnapshot,
        *,
        region_map: dict[str, dict[str, Any]],
        payload_map: dict[str, dict[str, Any]],
        room_id: str,
        room_name: str,
        timezone: str = DEFAULT_TIMEZONE,
    ) -> dict[str, Any]:
        """分析段：事实只引用**同一份报表里已经算好**的结果。

        绝不直接读未过滤的房间快照——否则带设备过滤的报表会在分析段里
        说出全机房的总量，还会点名用户明确排除的设备。
        取不到事实时如实说明「无法给出」，不回退到全机房数据。
        """
        component = region.get("component") or {}
        facts = component.get("facts") or []

        def _fact(name: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
            for fact in facts:
                if str(fact.get("name")) != name:
                    continue
                region_id = _region_id_from_ref(fact.get("outputRef"))
                if not region_id:
                    return None, None
                return region_map.get(region_id), payload_map.get(region_id)
            return None, None

        total_region, total_payload = _fact("total_energy")
        ranking_region, ranking_payload = _fact("device_ranking")
        trend_region, trend_payload = _fact("energy_trend")

        # 口径基准：优先指标卡（它同时承载过滤条件与时间窗）
        scope_region = total_region or ranking_region or trend_region
        dates = (
            _window_dates(snap, scope_region) if scope_region else [snap.logicalDate]
        )
        days = len(dates)
        period = "当日" if days == 1 else "该周期"
        if scope_region is not None:
            comparison = _scope_comparison(
                scope_region,
                snap,
                room_id=room_id,
                room_name=room_name,
                timezone=timezone,
            )
        else:
            comparison = {
                "current": None,
                "previous": None,
                "percent": None,
                "days": days,
                "available": False,
            }

        parts: list[str] = []

        # 1) 总量：取指标卡已经算好的值（同一窗口 + 同一过滤条件）
        total_value = (total_payload or {}).get("value")
        if total_region is not None and total_value is not None:
            sentence = (
                f"{room_name} 在 {_window_scope_label(dates)} 的总耗电为 {total_value} kWh"
            )
            if comparison["available"]:
                direction = "上升" if comparison["percent"] >= 0 else "下降"
                base = "前一日" if days == 1 else f"前 {days} 天"
                sentence += f"，较{base}{direction} {abs(comparison['percent'])}%。"
            else:
                sentence += "。前一期同口径数据缺失，未计算变化幅度。"
            parts.append(sentence)
        elif total_region is not None:
            parts.append("本次报表的总耗电指标没有算出数值，无法给出总耗电量。")
        else:
            parts.append("本次报表未包含总耗电指标，无法给出总耗电量。")

        # 2) 用电量最高的设备：取排名表已经算好的行
        rows = (ranking_payload or {}).get("rows") or []
        if ranking_region is not None and rows:
            top = rows[0]
            parts.append(
                f"用电量最高的是「{top.get('deviceName')}」，"
                f"{period}耗电 {top.get('energyKwh')} kWh。"
            )
        elif ranking_region is not None:
            parts.append("设备排名结果为空，无法给出用电量最高的设备。")
        else:
            parts.append("本次报表未包含设备排名，无法给出用电量最高的设备。")

        # 3) 峰值时间：取趋势区已经算好的点
        peak = _trend_peak_label(trend_payload)
        if trend_region is not None and peak:
            parts.append(f"{period}耗电峰值出现在 {peak}，需关注高负载设备。")
        elif trend_region is not None:
            parts.append("趋势数据为空，无法给出耗电峰值时间。")
        else:
            parts.append("本次报表未包含趋势数据，无法给出耗电峰值时间。")

        # 4) 数据质量：数据源本身的质量情况，不随设备过滤变化
        if snap.anomalies:
            parts.append(
                f"注意：{period}记录到 {len(snap.anomalies)} 处数据质量异常，"
                "相关时段数值可能偏低。"
            )

        return {
            "goal": component.get("goal", "基于数据给出一段解读"),
            "analysis": " ".join(parts),
            "evidenceRefs": [
                {"name": f.get("name"), "outputRef": f.get("outputRef")}
                for f in facts
            ],
        }

    def _payload_for(
        self,
        region: dict[str, Any],
        ctype: str | None,
        snap: RoomEnergySnapshot,
        *,
        room_id: str = "room_a",
        room_name: str = "A 机房",
        timezone: str = DEFAULT_TIMEZONE,
    ) -> dict[str, Any]:
        component = region.get("component") or {}
        # 没有可执行绑定 = 占位区域（#39）：只回占位原因，**不编数值**。
        # 占位板块保留方案声明的组件类型（空壳卡片），预览若照常算数就会把
        # 总耗电贴在「PUE 总览」这种标签下面 —— 那就是编造。
        bound = (((region.get("data") or {}).get("pipeline") or {}).get("nodes") or [])
        if ctype in {"METRIC_CARD", "TABLE", "CHART"} and not bound:
            reason = ((region.get("templateBinding") or {}).get("placeholderReason")
                      or "能力待接通：当前已接通的能力里没有对应指标。")
            return {"placeholder": True, "reason": reason,
                    "chartKind": component.get("chartKind", "LINE"),
                    "columns": component.get("columns") or [], "rows": []}
        if ctype == "TEXT":
            tpl = (component.get("content") or {}).get("template", "")
            return {
                "rendered": tpl.replace("{{roomName}}", snap.roomName).replace(
                    "{{logicalDate}}", snap.logicalDate
                ),
                "template": tpl,
            }

        if ctype == "METRIC_CARD":
            m = component.get("metric") or {}
            dates = _window_dates(snap, region)
            # 总量与环比都按「本区域的时间窗 + 过滤条件」算，
            # 和排名表、趋势图、分析段是同一口径。
            value = _scope_total(
                region,
                snap,
                room_id=room_id,
                room_name=room_name,
                timezone=timezone,
            )
            comparison = _scope_comparison(
                region,
                snap,
                room_id=room_id,
                room_name=room_name,
                timezone=timezone,
            )
            return {
                "label": m.get("label", "指标"),
                "value": value,
                "unit": (m.get("format") or {}).get("unitLabel", "kWh"),
                "precision": (m.get("format") or {}).get("precision", 1),
                "yoyPercent": comparison["percent"],
                "comparisonAvailable": comparison["available"],
                "windowLabel": self._window_label(dates),
            }

        if ctype == "TABLE":
            cols = component.get("columns") or []
            if region.get("role") == "TREND":
                trend_points, _grain = self._trend_points(
                    region,
                    snap,
                    room_id=room_id,
                    room_name=room_name,
                    timezone=timezone,
                )
                rows = [
                    {"timestamp": p.timestamp, "energyKwh": p.energyKwh}
                    for p in trend_points
                ]
            else:
                rows = self._detail_rows(
                    region,
                    snap,
                    room_id=room_id,
                    room_name=room_name,
                    timezone=timezone,
                )
            return {
                "columns": [
                    {
                        "id": c.get("id"),
                        "label": c.get("label"),
                        "fieldRef": c.get("fieldRef"),
                        "format": c.get("format"),
                    }
                    for c in cols
                ],
                "rowNumber": component.get("rowNumber", False),
                "rows": rows,
            }

        if ctype == "CHART":
            encodings = component.get("encodings") or []
            x_field = next(
                (e.get("fieldRef") for e in encodings if e.get("channel") == "X"),
                "timestamp",
            )
            y_field = next(
                (e.get("fieldRef") for e in encodings if e.get("channel") == "Y"),
                "energyKwh",
            )
            if region.get("role") == "DETAIL":
                rows = self._detail_rows(
                    region,
                    snap,
                    room_id=room_id,
                    room_name=room_name,
                    timezone=timezone,
                )
                points = [
                    {x_field: r.get("deviceName"), y_field: r.get("energyKwh")}
                    for r in rows
                ]
                x_labels = [r.get("deviceName") for r in rows]
                y_values = [r.get("energyKwh") for r in rows]
                grain = ""
            else:
                trend_points, grain = self._trend_points(
                    region,
                    snap,
                    room_id=room_id,
                    room_name=room_name,
                    timezone=timezone,
                )
                points = [
                    {x_field: p.timestamp, y_field: p.energyKwh}
                    for p in trend_points
                ]
                x_labels = [self._axis_label(p.timestamp, grain) for p in trend_points]
                y_values = [p.energyKwh for p in trend_points]
            return {
                "chartKind": component.get("chartKind", "LINE"),
                "grain": grain,
                "xField": x_field,
                "yField": y_field,
                "xLabels": x_labels,
                "yValues": y_values,
                "points": points,
            }

        if ctype == "DATA_QUALITY":
            return {
                "coverage": snap.quality.get("coverage"),
                "missing": snap.quality.get("missing"),
                "duplicates": snap.quality.get("duplicates", 0),
                "freshnessSeconds": snap.quality.get("freshnessSeconds"),
            }

        if ctype == "ANALYSIS":
            # 分析段要引用**同报表里已经算好**的结果，
            # 需要拿到兄弟区域的 payload，由 _analysis_payload 处理。
            return {"raw": component}

        return {"raw": component}

    @staticmethod
    def _window_label(dates: list[str]) -> str:
        if len(dates) <= 1:
            return f"{dates[0]} 全天" if dates else ""
        return f"{dates[0]} ~ {dates[-1]}（{len(dates)} 天）"

    @staticmethod
    def _axis_label(timestamp: str, grain: str) -> str:
        if grain == "DAY":
            return timestamp[5:10] if len(timestamp) >= 10 else timestamp
        return timestamp[11:16] if len(timestamp) >= 16 else timestamp

    def _detail_rows(
        self,
        region: dict[str, Any],
        snap: RoomEnergySnapshot,
        *,
        room_id: str,
        room_name: str,
        timezone: str = DEFAULT_TIMEZONE,
    ) -> list[dict[str, Any]]:
        """设备明细行：过滤 → 排序 → TopN → 派生列 → 条件样式。"""
        rows = _apply_filters(
            _device_rows_for_window(
                region,
                snap,
                room_id=room_id,
                room_name=room_name,
                timezone=timezone,
            ),
            _region_filters(region),
        )
        rows.sort(key=lambda r: r.get("energyKwh", 0), reverse=True)

        top_n = (region.get("binding") or {}).get("topN")
        if isinstance(top_n, int) and top_n > 0:
            rows = rows[:top_n]

        # 占比分母与指标卡、摘要、分析段同口径（同窗口 + 同过滤条件）
        total_energy = _scope_total(
            region, snap, room_id=room_id, room_name=room_name, timezone=timezone
        )

        _derive_columns(
            rows,
            region,
            snap,
            room_id=room_id,
            room_name=room_name,
            total_energy=total_energy,
            timezone=timezone,
        )
        _style_rows(rows, (region.get("component") or {}).get("styleHints") or [])
        return rows

    def _trend_points(
        self,
        region: dict[str, Any],
        snap: RoomEnergySnapshot,
        *,
        room_id: str = "room_a",
        room_name: str = "A 机房",
        timezone: str = DEFAULT_TIMEZONE,
    ) -> tuple[list[Any], str]:
        context = region.get("context") if isinstance(region.get("context"), dict) else {}
        grain = ((context.get("grain") or {}).get("value") or {}).get("unit") or "HOUR"
        if grain == "MINUTE":
            points: list[Any] = list(snap.minuteTrend)
        elif grain == "DAY":
            tz = ZoneInfo(timezone)
            points = [
                HourlyPoint(
                    timestamp=datetime.combine(
                        date.fromisoformat(d), time(0, 0), tzinfo=tz
                    ).isoformat(),
                    energyKwh=_daily_total(room_id, room_name, d, timezone),
                )
                for d in _window_dates(snap, region)
            ]
        else:
            points = list(snap.hourlyTrend)
        return self._scale_trend_to_scope(
            points,
            region,
            snap,
            room_id=room_id,
            room_name=room_name,
            timezone=timezone,
        ), grain

    def _scale_trend_to_scope(
        self,
        points: list[Any],
        region: dict[str, Any],
        snap: RoomEnergySnapshot,
        *,
        room_id: str,
        room_name: str,
        timezone: str = DEFAULT_TIMEZONE,
    ) -> list[Any]:
        """趋势曲线也要服从本区域的过滤条件。

        Mock 的小时/分钟曲线是按机房总量铺形状的，没有设备级明细；
        这里保留曲线形状，按「过滤后总量 / 机房总量」整体缩放，
        让趋势与指标卡、排名表落在同一口径上。
        """
        if not points or not _region_filters(region):
            return points
        scope_total = _scope_total(
            region, snap, room_id=room_id, room_name=room_name, timezone=timezone
        )
        room_total = sum(point.energyKwh for point in points)
        if room_total <= 0:
            return points
        ratio = scope_total / room_total
        if abs(ratio - 1.0) < 1e-9:
            return points
        return [
            HourlyPoint(
                timestamp=point.timestamp,
                energyKwh=round(point.energyKwh * ratio, 3),
            )
            for point in points
        ]


preview_service = PreviewService()


# --------------------------------------------------------------------------
# 报表示意载荷（#51）
#
# ADR 0004：草稿阶段就用**模拟业务数据**把报表定义渲染出来，不再画空壳。
# 本段是「载荷的生成入口」——**只有这一处**。将来接真实数据时复用同一处，
# 载荷形状不变，只换数据来源。
#
# 两条硬约束：
#   1. 模拟业务数据只在响应与内存里，**不落库**（落库侧见 session_service
#      的快照允许列表）；
#   2. 同一定义版本 + 同一时间窗 → 数字恒定（预览上下文按
#      ``definitionId + definitionVersion`` 冻结并复用）。
# --------------------------------------------------------------------------

#: ``previewContext`` 的固定字段（规格「固定时间与造数」）。
PREVIEW_CONTEXT_FIELDS: tuple[str, ...] = (
    "definitionId",
    "definitionVersion",
    "timezone",
    "anchorTime",
    "windowStart",
    "windowEnd",
    "grainUnit",
    "generatorVersion",
)

#: ``previewContext.grainUnit`` 的合法取值。
#:
#: **取值域只从契约读**（``extended_contract.STATISTICS_GRAINS``）——
#: 第七批起是**九种**粒度：RAW / SECOND / MINUTE / HOUR / DAY / WEEK /
#: MONTH / QUARTER / YEAR。这里不另抄一份。
PREVIEW_CONTEXT_GRAINS: tuple[str, ...] = tuple(STATISTICS_GRAINS.keys())

#: ``previewContext`` 里**不属于上下文身份**的附加键。
#:
#: 验收用的隔离运行状态（``simulationState``）走这里：它**不是**上下文身份
#: （换了它不重建时间窗），但要跟着上下文一起落库、一起复用 —— 否则
#: 「切到异常计数 2 → 刷新」就丢了状态。
#:
#: 它的内容**只是运行状态**（测试载荷 / 运行参数），不是业务数值：
#: 状态切换不改定义、不改草稿版本、不进撤销历史。
SIMULATION_STATE_KEY = "simulationState"

#: 预览载荷里**回填**的「实际生效口径」键（第七批 G07）。
#:
#: 页面要显示「实际窗口及粒度」—— 不是定义里写了什么，而是**解析出来**的
#: 粒度单位 / 步长 / 对齐、窗口类型与事件锚点。
PREVIEW_CONTEXT_RESOLVED_FIELDS: tuple[str, ...] = (
    "grain",
    "grainStep",
    "grainAlignment",
    "windowType",
    "eventAnchor",
    "eventAnchorSource",
)

#: ``previewContext`` 里**运行参数**的键（第五批 P01）。
#:
#: 运行参数是「本次查看所用的值」，**不是模板默认值** —— 它跟着预览
#: 上下文一起走（刷新 / 重开都保留），但不进撤销历史、不改定义。
PARAMETER_VALUES_KEY = "parameterValues"

#: ``previewContext`` 里可以跟着上下文一起复用的附加键。
PREVIEW_CONTEXT_EXTRA_FIELDS: tuple[str, ...] = (SIMULATION_STATE_KEY, PARAMETER_VALUES_KEY)

#: 标题区域不出数、不进 ``regions[]``（前端靠 ``role`` 跳过它）。
TITLE_ROLES: tuple[str, ...] = ("REPORT_TITLE",)

#: 数值型组件：载荷必须带 ``unit``（前端照它标注单位）。
UNIT_BEARING_COMPONENT_TYPES: tuple[str, ...] = ("METRIC_CARD", "CHART")


class PreviewContextError(ValueError):
    """示意上下文建不起来。

    时区非法、粒度越界、窗口推不出来 —— 这些都要**明确报错**，
    不能静默按 UTC 或按当天兜底。
    """


def _definition_binding(definition: dict[str, Any]) -> dict[str, Any]:
    """定义里登记的方案身份与版本（票 03 写在 metadata 上）。"""
    metadata = definition.get("metadata") or {}
    binding = metadata.get("templateBinding") or {}
    if not isinstance(binding, dict):
        binding = {}
    return binding


def _definition_window_value(definition: dict[str, Any]) -> dict[str, Any]:
    """定义里的日历时间窗取值。"""
    defaults = definition.get("defaults") or {}
    window = defaults.get("timeWindow") or {}
    value = window.get("value") if isinstance(window.get("value"), dict) else window
    return value if isinstance(value, dict) else {}


def _definition_grain_unit(definition: dict[str, Any]) -> str | None:
    """定义里的默认粒度（区域粒度与它同源）。"""
    defaults = definition.get("defaults") or {}
    grain = defaults.get("grain") or {}
    value = grain.get("value") if isinstance(grain.get("value"), dict) else grain
    unit = str(value.get("unit") or "").strip().upper()
    return unit or None


def _resolve_report_timezone(definition: dict[str, Any]) -> str:
    """报表时区：定义里声明的优先；声明了但非法就**明确报错**。"""
    declared = str(
        _definition_window_value(definition).get("timezone") or ""
    ).strip()
    if not declared:
        return DEFAULT_TIMEZONE
    try:
        ZoneInfo(declared)
    except Exception as exc:  # noqa: BLE001
        raise PreviewContextError(
            f"报表声明的时区 {declared!r} 无法解析，请改成合法的 IANA 时区名。"
        ) from exc
    return declared


def _window_from_definition(
    definition: dict[str, Any], anchor: datetime, tz: ZoneInfo
) -> tuple[datetime, datetime]:
    """按定义里的统计窗口推导**左闭右开**的时间窗。

    口径与造数器一致：``offset = -1`` 是「昨天」，``offset = -7,
    count = 7`` 是「过去 7 个完整自然日」。

    第五批：自然周期 / 滚动窗口 / 绝对窗口**都走统一解析**
    （``report_context_service.resolve_window``）—— 报表默认窗口改成
    滚动或绝对时，取数窗口必须跟着变，不能还落在「锚点所在的那一个
    自然日」上。解析不了（规格不合法 / 老定义没有窗口）时，落到锚点
    所在的那一个自然日 —— 仍然是一个确定的、跨天不变的窗口。
    """
    value = _definition_window_value(definition)
    if value:
        from app.services.report_context_service import ReportContextError, resolve_window

        spec = dict(value)
        spec.setdefault("timezone", tz.key)
        try:
            resolved = resolve_window(
                spec,
                anchor=anchor,
                timezone=tz.key,
                field_path="defaults.timeWindow",
            )
            return resolved.start, resolved.end
        except ReportContextError:
            pass  # 规格不合法 → 落回锚点所在自然日
    anchor_date = anchor.astimezone(tz).date()
    return (
        datetime.combine(anchor_date, time(0, 0), tzinfo=tz),
        datetime.combine(anchor_date + timedelta(days=1), time(0, 0), tzinfo=tz),
    )


def build_preview_context(
    definition: dict[str, Any],
    *,
    definition_id: str | None = None,
    definition_version: int | str | None = None,
    timezone: str | None = None,
    grain_unit: str | None = None,
    anchor_time: datetime | None = None,
) -> dict[str, Any]:
    """建一份**示意上下文**（只放上下文，不放业务数值）。

    八个字段：``definitionId`` / ``definitionVersion`` / ``timezone`` /
    ``anchorTime`` / ``windowStart`` / ``windowEnd`` / ``grainUnit`` /
    ``generatorVersion``。

    - 时间窗**左闭右开**；
    - ``anchorTime`` 默认取「此刻」（报表时区），第一次确认时冻结下来，
      此后一直复用；
    - ``grainUnit`` 越界 → 明确报错，不静默改成别的粒度。
    """
    if not isinstance(definition, dict):
        raise PreviewContextError("报表定义必须是对象。")

    binding = _definition_binding(definition)
    resolved_id = str(
        definition_id or binding.get("definitionId") or "definition"
    ).strip() or "definition"
    resolved_version = (
        definition_version
        if definition_version is not None
        else binding.get("definitionVersion")
    )
    resolved_version = (
        int(resolved_version) if resolved_version is not None else 1
    )

    resolved_tz = str(timezone or "").strip() or _resolve_report_timezone(definition)
    try:
        tz = ZoneInfo(resolved_tz)
    except Exception as exc:  # noqa: BLE001
        raise PreviewContextError(
            f"报表时区 {resolved_tz!r} 无法解析，请改成合法的 IANA 时区名。"
        ) from exc

    resolved_grain = str(
        grain_unit or _definition_grain_unit(definition) or "DAY"
    ).strip().upper()
    if resolved_grain not in PREVIEW_CONTEXT_GRAINS:
        raise PreviewContextError(
            f"无法解析的时间粒度：{resolved_grain!r}；"
            f"合法取值为 {' / '.join(PREVIEW_CONTEXT_GRAINS)}。"
        )

    anchor = anchor_time or datetime.now(tz)
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=tz)
    else:
        anchor = anchor.astimezone(tz)
    start, end = _window_from_definition(definition, anchor, tz)
    if end <= start:
        raise PreviewContextError(
            f"时间窗非法：windowStart={start.isoformat()} 不早于 windowEnd={end.isoformat()}。"
        )

    return {
        "definitionId": resolved_id,
        "definitionVersion": resolved_version,
        "timezone": resolved_tz,
        "anchorTime": anchor.isoformat(),
        "windowStart": start.isoformat(),
        "windowEnd": end.isoformat(),
        "grainUnit": resolved_grain,
        "generatorVersion": GENERATOR_VERSION,
    }


def preview_context_matches(
    context: dict[str, Any] | None,
    definition_id: str,
    definition_version: int | str,
) -> bool:
    """这份上下文是不是**同一个定义版本**留下来的。

    同一定义版本跨天、刷新、重启都必须复用同一份上下文；定义版本变了
    才作废（防止旧载荷覆盖新模板）。
    """
    if not isinstance(context, dict):
        return False
    # 八个字段都得在 —— 缺一个就重建，别拿半份上下文接着用。
    if any(key not in context for key in PREVIEW_CONTEXT_FIELDS):
        return False
    if str(context.get("definitionId") or "") != str(definition_id):
        return False
    try:
        same_version = int(context.get("definitionVersion")) == int(definition_version)
    except (TypeError, ValueError):
        return False
    return same_version


def _context_anchor_time(context: dict[str, Any]) -> datetime | None:
    """上下文里冻结的锚点（重建上下文时沿用它，数据不因重建而漂移）。"""
    raw = str((context or {}).get("anchorTime") or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _context_matches_definition_window(
    context: dict[str, Any], definition: dict[str, Any]
) -> bool:
    """这份上下文里的窗口 / 粒度，还跟定义**现在**的默认一致吗？

    报表默认窗口 / 粒度改了之后，旧上下文的窗口就不作数了 —— 复用它会让
    「把报表默认统计窗口改为最近 3 个完整自然日」在页面上**完全看不出来**
    （实测第五批主链第 9 步：默认窗口确实改成 3 天了，表格数值仍是 1 天的数，
    页头时间范围也没变）。

    上下文身份（定义 id / 版本）只认**方案绑定**，草稿改了不会变 —— 所以这里
    额外按**实际解析出来的窗口与粒度**核对一次。
    """
    if not isinstance(context, dict) or not isinstance(definition, dict):
        return True
    grain = _definition_grain_unit(definition)
    if grain and str(context.get("grainUnit") or "").strip().upper() != grain:
        return False
    anchor = _context_anchor_time(context)
    if anchor is None:
        return True
    timezone = str(
        context.get("timezone") or _resolve_report_timezone(definition)
    ).strip()
    try:
        tz = ZoneInfo(timezone)
    except Exception:  # noqa: BLE001 — 时区不合法时按「一致」处理，不改上下文
        return True
    try:
        start, end = _window_from_definition(definition, anchor, tz)
    except Exception:  # noqa: BLE001 — 解析不出来时沿用旧上下文
        return True
    if str(context.get("windowStart") or "") != start.isoformat():
        return False
    if str(context.get("windowEnd") or "") != end.isoformat():
        return False
    return True


def resolve_preview_context(
    definition: dict[str, Any],
    *,
    plan: dict[str, Any] | None = None,
    existing: dict[str, Any] | None = None,
    anchor_time: datetime | None = None,
) -> dict[str, Any]:
    """**复用**同一定义版本的既有上下文，没有才新建一份。

    ``existing`` 通常来自会话快照里的 ``previewContext``。已经存在且
    定义版本对得上就原样复用 —— 不重新生成、不随日期变化。

    上下文身份取**定义自己**的那一套：

    - 新定义 → ``metadata.templateBinding`` 里登记的（方案 id + 方案 revision）；
    - 历史定义（没有 ``templateBinding``）→ 定义自身的 ``metadata.id`` /
      ``metadata.revision``。

    这与前端「先读 templateBinding、读不到再回退 ``metadata.id`` /
    ``metadata.revision``」是**同一套口径**：两边算出同一个身份，
    前端才不会把这份载荷当成过期版本丢掉（ADR 0004 §5.10：结构完整的
    旧会话同样按模拟数据渲染）。这里**不再**退回字面量
    ``"definition"`` / ``1`` —— 那与前端的回退值永远对不上。
    """
    binding = _definition_binding(definition)
    metadata = definition.get("metadata") if isinstance(definition, dict) else {}
    if not isinstance(metadata, dict):
        metadata = {}
    definition_id = str(
        binding.get("definitionId")
        or metadata.get("id")
        or (plan or {}).get("id")
        or "definition"
    ).strip() or "definition"
    definition_version = binding.get("definitionVersion")
    if definition_version is None:
        definition_version = metadata.get("revision")
    if definition_version is None:
        definition_version = (plan or {}).get("revision")
    if definition_version is None:
        definition_version = 1

    if preview_context_matches(existing, definition_id, definition_version):
        reused = {key: existing[key] for key in PREVIEW_CONTEXT_FIELDS if key in existing}
        # 隔离运行状态（验收用）跟着上下文一起复用 —— 它不是上下文身份，
        # 但刷新 / 重开要保持住「切到了哪个状态」。
        for key in PREVIEW_CONTEXT_EXTRA_FIELDS:
            if key in existing:
                reused[key] = existing[key]
        # **报表默认窗口 / 粒度改了** → 旧上下文的窗口不作数了，重建一份。
        # 锚点沿用旧的：数据不因重建而漂移，只是窗口按新默认重新解析。
        if not _context_matches_definition_window(reused, definition):
            fresh = build_preview_context(
                definition,
                definition_id=definition_id,
                definition_version=definition_version,
                grain_unit=_definition_grain_unit(definition),
                anchor_time=anchor_time or _context_anchor_time(reused),
            )
            if isinstance(existing, dict) and PARAMETER_VALUES_KEY in existing:
                values = existing.get(PARAMETER_VALUES_KEY)
                if isinstance(values, dict):
                    fresh[PARAMETER_VALUES_KEY] = dict(values)
            return fresh
        return reused

    fresh = build_preview_context(
        definition,
        definition_id=definition_id,
        definition_version=definition_version,
        # 粒度跟定义走：定义里的默认粒度就是方案定稿的那一份，
        # 预览上下文必须原样带着（不在这里临时收窄成天）。
        grain_unit=_definition_grain_unit(definition),
        anchor_time=anchor_time,
    )
    # 第五批：**运行参数跨定义版本继续有效**。
    #
    # 定义改了（方案重定稿、参数定义调整）之后，运行参数**不是**就丢了 ——
    # 它是「用户显式改过什么」，与上下文身份无关。仍然存在的参数继续按
    # 运行值走；已经被删掉的参数在 ``effective_parameter_values`` 那里
    # 自然被忽略（那里只认已登记的参数）。
    if isinstance(existing, dict) and PARAMETER_VALUES_KEY in existing:
        values = existing.get(PARAMETER_VALUES_KEY)
        if isinstance(values, dict):
            fresh[PARAMETER_VALUES_KEY] = dict(values)
    return fresh


def _is_container_region(region: dict[str, Any]) -> bool:
    """这个区域是不是**容器**（分组）。

    容器只管排列与阅读顺序：没有数据、没有统计口径，
    因此造数与载荷两层都**跳过它**。
    """
    component = region.get("component") or {}
    if not isinstance(component, dict):
        return False
    return str(component.get("type") or "").upper() == "CONTAINER"


def _iter_leaf_regions(regions: Any) -> Any:
    """按**阅读顺序**递归提取叶子区域（跳过容器本身）。

    容器（分组）自己不造数、不进载荷；它里面的子卡片才要。
    老平面定义没有 ``children`` 时，产出结果与改造前**逐条一致**。

    **重复区（REPEATER）自己是一个叶子**（它产出一组载荷）；
    它的 ``children`` 是子模板 —— 每组各渲染一次，不是独立区域。
    """
    if not isinstance(regions, list):
        return
    for region in regions:
        if not isinstance(region, dict):
            continue
        if _is_container_region(region):
            yield from _iter_leaf_regions(region.get("children"))
            continue
        yield region


def _prepare_definition_for_simulation(
    definition: dict[str, Any], *, plan: dict[str, Any] | None = None
) -> dict[str, Any]:
    """给**历史定义**补上示意语义描述（只读，不回写原定义）。

    票 03 之后落库的定义自带 ``templateBinding.previewSpec``；更早的
    定义没有 —— 这里按跨工单契约的顺序（方案指标意图 → 既有指标引用 →
    既有结构化列信息）只读适配一份，认不出来就给明确标注的 generic。

    **容器（分组）会被摊平**（契约 0002 §4）：造数器与载荷组装只认
    「顶层区域列表」这一种形状，把容器树原样传进去会让组内子卡**整批丢失**。
    这里先递归把叶子按阅读顺序取出来、逐个适配 previewSpec，再摊平成
    一份扁平定义交给造数器。摊平只发生在**给造数器的那一份副本**上，
    原始定义（带容器树）不受影响。
    """
    regions = definition.get("regions")
    if not isinstance(regions, list):
        return definition
    prepared_regions: list[Any] = []
    for region in _iter_leaf_regions(regions):
        binding = region.get("templateBinding")
        binding = dict(binding) if isinstance(binding, dict) else {}
        binding["previewSpec"] = adapt_preview_spec(region, plan=plan)
        prepared_regions.append({**region, "templateBinding": binding})
    return {**definition, "regions": prepared_regions}


def _payload_with_unit(
    payload: dict[str, Any],
    *,
    component_type: str,
    spec: dict[str, Any],
) -> dict[str, Any]:
    """数值型组件的载荷**一定带单位**。

    图表的 ``unit`` 由并行的 04b 补丁补上；这里对它**容忍缺失**，
    并兜底从 ``previewSpec.unit`` 取 —— 载荷层保证 ``payload.unit``
    一定有值（无量纲就是空串，不写错的单位）。
    """
    if component_type not in UNIT_BEARING_COMPONENT_TYPES:
        return payload
    if payload.get("unit") is None:
        payload["unit"] = str(spec.get("unit") or "")
    return payload


#: 区域级来源标记的兜底值：草稿阶段一律用**模拟业务数据**渲染（ADR 0004）。
_REGION_DATA_SOURCE_FALLBACK = "simulated"


def _region_data_source(payload: dict[str, Any]) -> str:
    """区域级来源标记：与载荷自己说的来源保持一致。

    载荷没带就按草稿阶段的默认口径给 ``simulated``（ADR 0004：草稿阶段
    一律用系统生成的模拟业务数据渲染，接入真实数据后才换）。
    """
    return str(payload.get("dataSource") or _REGION_DATA_SOURCE_FALLBACK)


def _region_capability_pending(
    payload: dict[str, Any], spec: dict[str, Any]
) -> bool:
    """区域级能力标记 = **各项指标的逻辑或**（规格 #46）。

    不是「这个区域是不是占位区」：区域里只要**有一项**指标还没接通，
    这一块就要标「能力待接通」；全部接通了才是 False。

    取值顺序：载荷里造数时真正用到的 ``metrics[]`` → 区域的示意语义
    描述 ``previewSpec.metrics[]``（它本身就是各项的逻辑或）→
    ``previewSpec.capabilityPending``。表格 / 图表 / 文字区的载荷里
    没有 ``metrics[]``，走第二条。
    """
    metrics = payload.get("metrics")
    if not isinstance(metrics, list) or not metrics:
        metrics = spec.get("metrics")
    if isinstance(metrics, list) and metrics:
        return any(
            bool(item.get("capabilityPending"))
            for item in metrics
            if isinstance(item, dict)
        )
    return bool(spec.get("capabilityPending"))


def _resolved_context_facts(
    definition: dict[str, Any],
    preview_context: dict[str, Any],
    payloads: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """预览上下文里**实际生效**的口径（第七批 G07）。

    页面要显示「实际窗口及粒度」：

    * ``grain`` / ``grainStep`` / ``grainAlignment`` —— 报表默认粒度
      **解析出来**的单位 / 步长 / 对齐；
    * ``windowType`` / ``eventAnchor`` / ``eventAnchorSource`` ——
      **实际**窗口的类型与事件锚点（事件相对窗口才有锚点）。

    取不到就**不写**这个键（不编一个值上去）。
    """
    from app.services.report_context_service import ReportContextError, resolve_grain_spec

    facts: dict[str, Any] = {}
    try:
        grain = resolve_grain_spec(definition, None)
    except ReportContextError:
        grain = None
    if grain is not None:
        facts["grain"] = grain.unit
        facts["grainStep"] = grain.step
        facts["grainAlignment"] = grain.alignment
    window_type = ""
    event_anchor = ""
    event_anchor_source = ""
    for payload in (payloads or {}).values():
        if not isinstance(payload, dict):
            continue
        window = payload.get("window")
        if not isinstance(window, dict):
            continue
        window_type = window_type or str(window.get("type") or "")
        event_anchor = event_anchor or str(window.get("eventAnchor") or "")
        event_anchor_source = event_anchor_source or str(
            window.get("eventAnchorSource") or ""
        )
    facts["windowType"] = window_type
    facts["eventAnchor"] = event_anchor
    facts["eventAnchorSource"] = event_anchor_source
    return facts


def build_report_preview_payload(
    definition: dict[str, Any],
    preview_context: dict[str, Any],
    *,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按定义生成**报表示意载荷**（草稿阶段就带数字的那一份）。

    结构::

        {
          "previewContext": {...8 个字段...},
          "regions": [
            {"regionId", "name", "role", "componentType",
             "dataSource", "capabilityPending", "payload"}, ...
          ]
        }

    - ``regions[]`` 与既有公开预览载荷**逐字段同构**，前端复用同一套
      渲染逻辑；
    - ``role`` 必须带 —— 前端靠它跳过标题区；
    - ``role == "REPORT_TITLE"`` 的区域**不出数、不进 regions**；
    - 数值型组件的 ``payload`` 一定带 ``unit``；
    - 每个区域额外带 ``dataSource``（来源标记）与 ``capabilityPending``
      （能力标记，= 各项指标的逻辑或）。载荷里的 ``payload.dataSource``
      与 ``payload.metrics[].capabilityPending`` **照旧保留** —— 前端
      区域级优先、载荷级回退，两边都要用。

    造数失败（定义非法 / 时间窗推不出来 / 粒度解析不了 / 表格没有列）
    时抛 :class:`SimulatedDataError` —— **不退回空表、不给半份载荷**。
    """
    if not isinstance(definition, dict):
        raise SimulatedDataError("INVALID_DEFINITION", "报表定义必须是对象。")
    if not isinstance(preview_context, dict):
        raise SimulatedDataError("INVALID_CONTEXT", "示意上下文必须是对象。")

    prepared = _prepare_definition_for_simulation(definition, plan=plan)
    payloads = generate_simulated_data(prepared, preview_context)

    # -- 第三批：验收用的隔离运行状态 ------------------------------------
    #
    # 只有载荷里带 ``simulationState.profile = "batch3_acceptance"`` 时才生效。
    # 它只改**运行状态**（测试载荷 / 运行参数），不改定义、不改草稿版本、
    # 不进撤销历史。
    simulation_state = preview_context.get(SIMULATION_STATE_KEY)
    parameter_values: dict[str, Any] = {}
    if simulation_state is not None:
        payloads, parameter_values = apply_acceptance_profile(
            prepared, payloads, simulation_state
        )
    # -- 第五批：运行参数 ------------------------------------------------
    #
    # 「本次查看所用的参数值」：模板默认值 + 面板应用过的运行值。
    # **不改模板默认值**（那是定义层的另一件事）。
    if not parameter_values:
        runtime_values = preview_context.get(PARAMETER_VALUES_KEY)
        if isinstance(runtime_values, dict):
            parameter_values = effective_parameter_values(prepared, runtime_values)
        else:
            parameter_values = effective_parameter_values(prepared, {})

    regions: list[dict[str, Any]] = []
    region_statuses: list[str] = []
    fail_report = False
    for region in prepared.get("regions") or []:
        if not isinstance(region, dict):
            continue
        if _is_container_region(region):
            # 容器不进载荷：它没有数据，只负责排版与阅读顺序。
            # （正常路径上这里已经是摊平后的叶子，这行是防御。）
            continue
        role = str(region.get("role") or "").upper()
        if role in TITLE_ROLES:
            # 标题区不出数、不进 regions。
            continue
        region_id = str(region.get("id") or "")
        payload = payloads.get(region_id)
        if payload is None:
            raise SimulatedDataError(
                "INVALID_DEFINITION",
                f"区域 {region_id!r} 没有生成出模拟数据载荷。",
            )
        component_type = str((region.get("component") or {}).get("type") or "")
        spec = ((region.get("templateBinding") or {}).get("previewSpec")) or {}
        final_payload = _payload_with_unit(
            payload, component_type=component_type, spec=spec
        )
        # -- 第三批：条件样式 / 条件显示 / 空态失败 / 窗口与质量 -------------
        #
        # 这一层**只读**载荷、只写呈现事实：数值、分类、来源、全量合计与
        # 计算计划一律不动（协议 §5.2：样式只影响呈现）。
        evaluated = evaluate_region(
            region, final_payload, definition=prepared, parameters=parameter_values
        )
        final_payload["presentation"] = evaluated["presentation"]
        final_payload["visibility"] = evaluated["visibility"]
        final_payload["status"] = evaluated["status"]
        final_payload["renderPolicy"] = evaluated["renderPolicy"]
        # 第七批：区域**实际窗口**的「类型」与「事件锚点」是**口径事实** ——
        # 呈现层只算「窗口事实」（起止 / 标签 / 时区），不能把它覆盖掉，
        # 否则页面显示不出「这是事件相对窗口、锚点是哪一刻」。
        #
        # 先把口径事实**取出来**（载荷对象就地改，`window` 会被换掉）。
        source_window = payload.get("window") if isinstance(payload, dict) else None
        source_window_facts = (
            {
                key: source_window[key]
                for key in ("type", "eventAnchor", "eventAnchorSource")
                if isinstance(source_window, dict) and key in source_window
            }
            if isinstance(source_window, dict)
            else {}
        )
        final_payload["window"] = evaluated["window"]
        if source_window_facts and isinstance(final_payload.get("window"), dict):
            final_payload["window"].update(source_window_facts)
        if component_type == "DATA_QUALITY":
            final_payload["quality"] = evaluated["quality"]
        region_statuses.append(evaluated["status"])
        if (
            evaluated["status"] == REGION_STATUS_FAILED
            and str(evaluated["renderPolicy"].get("onFailure") or "").upper()
            == "FAIL_REPORT"
        ):
            fail_report = True
        regions.append(
            {
                "regionId": region_id,
                "name": region.get("name"),
                "role": role,
                "componentType": component_type,
                # 区域级来源标记：草稿阶段一律是模拟业务数据。
                "dataSource": _region_data_source(final_payload),
                # 区域级能力标记 = 各项指标的逻辑或（不是「是不是占位区」）。
                "capabilityPending": _region_capability_pending(final_payload, spec),
                "payload": final_payload,
            }
        )

    return {
        "previewContext": {
            **{
                key: preview_context[key]
                for key in (*PREVIEW_CONTEXT_FIELDS, *PREVIEW_CONTEXT_EXTRA_FIELDS)
                if key in preview_context
            },
            # 第七批：回填**实际解析出来**的粒度与窗口口径。
            **_resolved_context_facts(prepared, preview_context, payloads),
        },
        "regions": regions,
        # 报表级状态：任一区域按 FAIL_REPORT 失败 → 整份报表失败；
        # 否则按区域状态汇总（部分完成 / 完整）。
        "reportStatus": (
            REPORT_STATUS_FAILED
            if fail_report
            else report_status(region_statuses)
        ),
    }
