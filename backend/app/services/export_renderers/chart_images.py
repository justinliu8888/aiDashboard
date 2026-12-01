"""第六批：服务端图表出图（matplotlib → PNG）。

**为什么在服务端画**：页面上的图是浏览器用 ECharts 画的，**服务端拿不到
那一张图**。导出必须自带一份图，否则 PDF / DOCX 里的图表会空着 ——
「不能把空白算降级」。

**画的是同一份数据**：服务器载荷里的 ``xLabels`` / ``yValues`` / ``points``
（页面也是拿这同一份画的），所以**页面和导出的图说的是同一件事**。

**图型覆盖**：第二批六个图型 + 第七批十种新图型（堆叠面积 / 散点 / 气泡 /
直方 / 箱线 / 热力 / 雷达 / 仪表 / 瀑布 / 组合）—— 与页面支持的图型对齐；
其它图型按柱状处理并在诊断里说明。
"""
from __future__ import annotations

import io
import math
from typing import Any

from app.services.export_renderers.common import (
    matplotlib_cjk_font,
    text_of,
)

#: 图的宽高比（宽 / 高）。
CHART_ASPECT = 16.0 / 9.0

#: 图里几个颜色（与页面的默认色板接近）。
_SERIES_COLORS = ("#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#0891b2")

#: 第七批十种新图型（每种有自己的画法，不走折线/柱状占位）。
_EXTENDED_KINDS = frozenset(
    {
        "STACKED_AREA",
        "SCATTER",
        "BUBBLE",
        "HISTOGRAM",
        "BOXPLOT",
        "HEATMAP",
        "RADAR",
        "GAUGE",
        "WATERFALL",
        "COMBO",
    }
)


def _chart_kind(payload: dict[str, Any]) -> str:
    return str(payload.get("chartKind") or "LINE").strip().upper()


def _series(payload: dict[str, Any]) -> list[tuple[str, list[float]]]:
    """图表的序列：``[(系列名, 数值列表)]``。

    * 有 ``series``（多系列）就用它；
    * 否则用 ``yValues``（单系列）。
    """
    raw_series = payload.get("series")
    if isinstance(raw_series, list) and raw_series:
        out: list[tuple[str, list[float]]] = []
        for index, item in enumerate(raw_series):
            if not isinstance(item, dict):
                continue
            values = item.get("values") if isinstance(item.get("values"), list) else item.get("data")
            numeric = [_to_float(value) for value in (values or [])]
            name = text_of(item.get("name") or item.get("label") or f"系列{index + 1}")
            out.append((name, numeric))
        if out:
            return out
    values = payload.get("yValues")
    if isinstance(values, list) and values:
        return [(text_of(payload.get("unit") or "数值"), [_to_float(v) for v in values])]
    return []


def _to_float(value: Any) -> float:
    try:
        if value is None or isinstance(value, bool):
            return 0.0
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _labels(payload: dict[str, Any]) -> list[str]:
    labels = payload.get("xLabels")
    if isinstance(labels, list) and labels:
        return [text_of(item) for item in labels]
    points = payload.get("points")
    if isinstance(points, list) and points:
        out = []
        for item in points:
            if isinstance(item, dict):
                out.append(text_of(item.get("label") or item.get("x")))
            else:
                out.append(text_of(item))
        return out
    return []


# --------------------------------------------------------------------------
# 第七批：十种新图型的出图
# --------------------------------------------------------------------------
#
# 每种新图型有自己的画法 —— **不许拿柱状/折线占位**。
# 画不出真图时返回空字节（调用方按「不可用」处理），不给一张假图。

def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _draw_extended(
    figure: Any,
    axes: Any,
    kind: str,
    payload: dict[str, Any],
    unit: str,
) -> bool:
    """画第七批的十种新图型。返回 ``True`` 表示画成了。"""
    if kind == "STACKED_AREA":
        series = payload.get("series")
        labels = _labels(payload)
        if not isinstance(series, list) or not series:
            return False
        x_values = list(range(len(labels)))
        if not x_values:
            return False
        bottoms = [0.0] * len(x_values)
        for index, item in enumerate(series):
            values = [
                _num(v) or 0.0
                for v in (item.get("yValues") if isinstance(item, dict) else None) or []
            ]
            if len(values) < len(x_values):
                values = values + [0.0] * (len(x_values) - len(values))
            axes.fill_between(
                x_values,
                bottoms,
                [b + v for b, v in zip(bottoms, values)],
                alpha=0.45,
                color=_SERIES_COLORS[index % len(_SERIES_COLORS)],
                label=text_of(item.get("label") if isinstance(item, dict) else ""),
            )
            bottoms = [b + v for b, v in zip(bottoms, values)]
        axes.set_xticks(x_values)
        axes.set_xticklabels(labels)
        axes.legend(loc="best", fontsize=8)
        return True

    if kind in ("SCATTER", "BUBBLE"):
        points = payload.get("points")
        if not isinstance(points, list) or not points:
            return False
        xs: list[float] = []
        ys: list[float] = []
        sizes: list[float] = []
        for item in points:
            if not isinstance(item, dict):
                continue
            x = _num(item.get("x"))
            y = _num(item.get("y"))
            if x is None or y is None:
                continue
            xs.append(x)
            ys.append(y)
            sizes.append(_num(item.get("size")) or 1.0)
        if not xs:
            return False
        if kind == "BUBBLE":
            top = max(sizes) or 1.0
            scaled = [40.0 + 260.0 * (value / top) for value in sizes]
            axes.scatter(xs, ys, s=scaled, alpha=0.65, color=_SERIES_COLORS[0])
            axes.set_xlabel(text_of(payload.get("sizeAxisTitle")))
        else:
            axes.scatter(xs, ys, s=36, alpha=0.75, color=_SERIES_COLORS[0])
        axes.set_xlabel(text_of(payload.get("xAxisTitle")))
        axes.set_ylabel(text_of(payload.get("yAxisTitle")))
        axes.grid(True, linestyle="--", linewidth=0.4, alpha=0.5)
        return True

    if kind == "HISTOGRAM":
        buckets = payload.get("buckets")
        if not isinstance(buckets, list) or not buckets:
            return False
        labels: list[str] = []
        counts: list[float] = []
        for item in buckets:
            if not isinstance(item, dict):
                continue
            labels.append(text_of(item.get("label")))
            counts.append(_num(item.get("count")) or 0.0)
        if not labels:
            return False
        axes.bar(range(len(labels)), counts, color=_SERIES_COLORS[0], width=0.85)
        axes.set_xticks(range(len(labels)))
        axes.set_xticklabels(labels, rotation=20, ha="right")
        axes.set_ylabel(text_of(payload.get("unit")) or "频数")
        axes.grid(True, axis="y", linestyle="--", linewidth=0.4, alpha=0.5)
        return True

    if kind == "BOXPLOT":
        boxes = payload.get("boxes")
        if not isinstance(boxes, list) or not boxes:
            return False
        stats: list[dict[str, float]] = []
        for item in boxes:
            if not isinstance(item, dict):
                continue
            q1 = _num(item.get("q1"))
            median = _num(item.get("median"))
            q3 = _num(item.get("q3"))
            low = _num(item.get("lowerWhisker"))
            high = _num(item.get("upperWhisker"))
            if None in (q1, median, q3):
                continue
            stats.append(
                {
                    "label": text_of(item.get("label") or item.get("category")),
                    "med": median,
                    "q1": q1,
                    "q3": q3,
                    "whislo": low if low is not None else q1,
                    "whishi": high if high is not None else q3,
                    "fliers": [
                        value
                        for value in (_num(v) for v in (item.get("outliers") or []))
                        if value is not None
                    ],
                    "mean": median,
                    "cilo": q1,
                    "cihi": q3,
                    "showfliers": True,
                }
            )
        if not stats:
            return False
        # ``bxp`` 收的是**已算好的五数概括** —— 这一批要画的就是后台给的那份
        # 统计结果，不能让 matplotlib 自己重算（重算 = 换了个口径）。
        #
        # 不同 matplotlib 版本的 ``bxp`` 参数名不一样（``tick_labels`` /
        # ``labels`` / 都没有）—— **一律画完自己设刻度标签**，
        # 不因为版本差异就画不出图。
        axes.bxp(stats, showfliers=True)
        axes.set_xticks(range(1, len(stats) + 1))
        axes.set_xticklabels([entry["label"] for entry in stats])
        axes.set_ylabel(text_of(payload.get("unit")) or "数值")
        axes.grid(True, axis="y", linestyle="--", linewidth=0.4, alpha=0.5)
        return True

    if kind == "HEATMAP":
        cells = payload.get("cells")
        x_labels = payload.get("xLabels")
        y_labels = payload.get("yLabels")
        if not isinstance(cells, list) or not cells:
            return False
        if not isinstance(x_labels, list) or not isinstance(y_labels, list):
            return False
        matrix = [[None] * len(x_labels) for _ in range(len(y_labels))]
        for item in cells:
            if not isinstance(item, dict):
                continue
            try:
                xi = x_labels.index(item.get("x"))
                yi = y_labels.index(item.get("y"))
            except ValueError:
                continue
            matrix[yi][xi] = _num(item.get("value"))
        values = [v for row in matrix for v in row if v is not None]
        if not values:
            return False
        masked = [[(v if v is not None else float("nan")) for v in row] for row in matrix]
        image = axes.imshow(
            masked,
            cmap="YlGnBu",
            aspect="auto",
            vmin=min(values),
            vmax=max(values),
        )
        axes.set_xticks(range(len(x_labels)))
        axes.set_xticklabels([text_of(v) for v in x_labels], rotation=20, ha="right")
        axes.set_yticks(range(len(y_labels)))
        axes.set_yticklabels([text_of(v) for v in y_labels])
        figure.colorbar(image, ax=axes)
        return True

    if kind == "RADAR":
        indicators = payload.get("indicators")
        series = payload.get("series")
        if not isinstance(indicators, list) or not indicators:
            return False
        if not isinstance(series, list) or not series:
            return False
        names = [text_of(item.get("name")) for item in indicators if isinstance(item, dict)]
        if not names:
            return False
        angles = [n / len(names) * 2 * math.pi for n in range(len(names))]
        angles += angles[:1]
        # 雷达要极坐标轴：把默认直角轴换成极坐标轴（不叠两张图）。
        try:
            figure.delaxes(axes)
        except Exception:  # noqa: BLE001
            pass
        polar = figure.add_subplot(111, polar=True)
        for index, item in enumerate(series):
            if not isinstance(item, dict):
                continue
            values = [_num(v) for v in (item.get("values") or [])]
            if len(values) < len(names):
                continue
            closed = values[: len(names)] + [values[0]]
            polar.plot(
                angles,
                closed,
                color=_SERIES_COLORS[index % len(_SERIES_COLORS)],
                linewidth=1.8,
                label=text_of(item.get("name")),
            )
            polar.fill(angles, closed, alpha=0.15)
        polar.set_xticks(angles[:-1])
        polar.set_xticklabels(names)
        polar.legend(loc="upper right", bbox_to_anchor=(1.25, 1.1), fontsize=8)
        return True

    if kind == "GAUGE":
        value = _num(payload.get("value"))
        minimum = _num(payload.get("minimum"))
        maximum = _num(payload.get("maximum"))
        if value is None or minimum is None or maximum is None or maximum <= minimum:
            return False
        ratio = (value - minimum) / (maximum - minimum)
        ratio = max(0.0, min(1.0, ratio))
        percent = bool(payload.get("percentDisplay"))
        axes.barh(
            [0],
            [ratio],
            height=0.5,
            color=_SERIES_COLORS[0],
        )
        axes.set_xlim(0, 1)
        axes.set_yticks([])
        axes.set_xticks([])
        for spine in axes.spines.values():
            spine.set_visible(False)
        axes.set_title(text_of(payload.get("label")) or "")
        axes.text(
            0.5,
            -0.12,
            f"{value * 100:.1f}%" if percent else f"{value:g} {unit}".strip(),
            transform=axes.transAxes,
            ha="center",
            fontsize=12,
        )
        return True

    if kind == "WATERFALL":
        steps = payload.get("steps")
        if not isinstance(steps, list) or not steps:
            return False
        labels: list[str] = []
        bottoms: list[float] = []
        heights: list[float] = []
        colors: list[str] = []
        running = 0.0
        for item in steps:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").upper()
            value = _num(item.get("value")) or 0.0
            labels.append(text_of(item.get("label")))
            if role == "TOTAL":
                bottoms.append(0.0)
                heights.append(value)
                colors.append("#475569")
                running = value
            else:
                bottoms.append(running if value >= 0 else running + value)
                heights.append(abs(value))
                colors.append("#16a34a" if value >= 0 else "#dc2626")
                running += value
        if not labels:
            return False
        axes.bar(range(len(labels)), heights, bottom=bottoms, color=colors, width=0.6)
        axes.set_xticks(range(len(labels)))
        axes.set_xticklabels(labels, rotation=20, ha="right")
        axes.set_ylabel(unit or "数值")
        axes.grid(True, axis="y", linestyle="--", linewidth=0.4, alpha=0.5)
        return True

    if kind == "COMBO":
        categories = payload.get("categories")
        bar_series = payload.get("barSeries")
        line_series = payload.get("lineSeries")
        if not isinstance(categories, list) or not categories:
            return False
        x_values = list(range(len(categories)))
        axes2 = None
        for index, item in enumerate(bar_series or []):
            if not isinstance(item, dict):
                continue
            values = [_num(v) or 0.0 for v in (item.get("values") or [])]
            axes.bar(
                x_values[: len(values)],
                values,
                color=_SERIES_COLORS[index % len(_SERIES_COLORS)],
                width=0.5,
                label=text_of(item.get("name")),
            )
        for index, item in enumerate(line_series or []):
            if not isinstance(item, dict):
                continue
            values = [_num(v) or 0.0 for v in (item.get("values") or [])]
            if axes2 is None:
                axes2 = axes.twinx()
            axes2.plot(
                x_values[: len(values)],
                values,
                color="#dc2626",
                marker="o",
                linewidth=1.8,
                label=text_of(item.get("name")),
            )
        axes.set_xticks(x_values)
        axes.set_xticklabels([text_of(c) for c in categories], rotation=20, ha="right")
        handles, labels_ = axes.get_legend_handles_labels()
        if axes2 is not None:
            extra_handles, extra_labels = axes2.get_legend_handles_labels()
            handles += extra_handles
            labels_ += extra_labels
        if handles:
            axes.legend(handles, labels_, loc="best", fontsize=8)
        axes.grid(True, axis="y", linestyle="--", linewidth=0.4, alpha=0.5)
        return True

    return False


def render_chart_png(
    payload: dict[str, Any], *, width_px: int = 1200, title: str = ""
) -> bytes:
    """把图表载荷画成 PNG 字节。

    画不出来（没有数据 / 类型不认识）时返回 **空字节** —— 调用方按
    「该组件在此格式不可用」处理，不塞一张空白图冒充成功。
    """
    series = _series(payload)
    labels = _labels(payload)
    kind = _chart_kind(payload)
    extended = kind in _EXTENDED_KINDS
    if not series and not extended:
        return b""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:  # noqa: BLE001 — 没有 matplotlib 就出不了图
        return b""

    height_px = max(int(width_px / CHART_ASPECT), 200)
    figure, axes = plt.subplots(
        figsize=(width_px / 100.0, height_px / 100.0), dpi=100
    )
    try:
        font_name = matplotlib_cjk_font()
        plt.rcParams["font.sans-serif"] = [font_name]
        plt.rcParams["axes.unicode_minus"] = False

        unit = text_of(payload.get("unit"))
        if extended:
            # 第七批：十种新图型各走各的画法 —— **不用折线/柱状占位**。
            if not _draw_extended(figure, axes, kind, payload, unit):
                return b""
        else:
            x_values = list(range(len(labels))) if labels else list(range(len(series[0][1])))
            if kind == "PIE":
                values = series[0][1]
                names = labels[: len(values)] or [f"系列{i + 1}" for i in range(len(values))]
                axes.pie(values, labels=names, autopct="%1.1f%%", startangle=90)
            elif kind == "BAR":
                width = 0.8 / max(len(series), 1)
                for index, (name, values) in enumerate(series):
                    offsets = [value + index * width for value in x_values]
                    axes.bar(offsets, values, width=width, label=name)
                axes.set_xticks([value + width * (len(series) - 1) / 2 for value in x_values])
                axes.set_xticklabels(labels[: len(x_values)] or [str(v) for v in x_values], rotation=0)
            else:
                for index, (name, values) in enumerate(series):
                    axes.plot(
                        x_values[: len(values)],
                        values[: len(x_values)],
                        marker="o",
                        linewidth=1.8,
                        markersize=3,
                        label=name,
                        color=_SERIES_COLORS[index % len(_SERIES_COLORS)],
                    )
                axes.set_xticks(x_values)
                axes.set_xticklabels(labels[: len(x_values)] or [str(v) for v in x_values], rotation=0)

        if title:
            axes.set_title(title, fontsize=12)
        if unit and kind != "PIE" and not extended:
            axes.set_ylabel(unit, fontsize=9)
        if len(series) > 1 or kind == "BAR":
            if axes.get_legend_handles_labels()[0]:
                axes.legend(loc="best", fontsize=8)
        if not extended:
            axes.grid(True, linestyle="--", linewidth=0.4, alpha=0.5)
        axes.tick_params(labelsize=8)
        for spine in ("top", "right"):
            if spine in axes.spines:
                axes.spines[spine].set_visible(False)
        figure.tight_layout()
        buffer = io.BytesIO()
        figure.savefig(buffer, format="png", dpi=120, bbox_inches="tight")
        return buffer.getvalue()
    except Exception:  # noqa: BLE001 — 画不出来就不给图，不给半张坏图
        return b""
    finally:
        try:
            plt.close(figure)
        except Exception:  # noqa: BLE001
            pass
