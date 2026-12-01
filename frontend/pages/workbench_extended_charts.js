// 前端「第七批新增图型」渲染模块（T1 · 十种新图型）。
//
// 这个文件刻意做成不依赖主工作台的独立模块：
//   - 浏览器：window.WorkbenchExtendedCharts（由协调者接入 workbench.html）
//   - Node 测试：require("../pages/workbench_extended_charts.js")
//
// 它只做一件事：**按第七批契约把十种新图型的载荷画出来** ——
// 堆叠面积、散点、气泡、直方、箱线、热力、雷达、仪表、瀑布、组合。
//
// ── 每种图型都**真的**用它自己的形状渲染（不许拿折线/柱图占位）────────
//   STACKED_AREA → line + areaStyle + stack:"total"
//   SCATTER      → scatter
//   BUBBLE       → scatter + symbolSize（大小随**第三个**通道变化）
//   HISTOGRAM    → bar（类目是**桶边界**，柱宽 = 桶宽）
//   BOXPLOT      → custom（下须/箱体/中位数/上须/离群点，五数位置正确）
//   HEATMAP      → heatmap + visualMap（缺失格是 null，不涂成 0）
//   RADAR        → radar + radar.indicator
//   GAUGE        → gauge（0.85 显示 85%）
//   WATERFALL    → bar + 透明占位堆叠（正负增减与总计位置正确）
//   COMBO        → bar + line + **两个 yAxis**（kWh 与 % 各一条）
//
// ── 两条渲染后端 ──────────────────────────────────────────────────────
//   - ECharts 可用 → 真图表；
//   - ECharts 不可用（CDN 挂了 / 断网）→ **按图型区分**的 SVG 兜底
//     （散点画点、直方画桶、箱线画五数、热力画格子……），不留空壳；
//   - 连数据都没有 → 空态，说清楚「没有数据」，不画一根线。
//
// 它**不**取数、不发请求、不改会话状态。
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.WorkbenchExtendedCharts = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // ---------------------------------------------------------------- 常量

  /** 系列配色（按顺序取）—— 与既有图表模块同一张表。 */
  const PALETTE = ["#2563eb", "#16a34a", "#d97706", "#9333ea", "#0891b2", "#db2777"];

  /** 缺数据时的颜色（热力图的缺失格）。 */
  const MISSING_COLOR = "#e2e8f0";

  /** 轴标题的字号。 */
  const AXIS_NAME_FONT_SIZE = 10;

  /** 画布四边的留白。 */
  const GRID = { left: 66, right: 58, top: 34, bottom: 56 };

  /** SVG 兜底的画布尺寸。 */
  const FALLBACK_WIDTH = 640;
  const FALLBACK_HEIGHT = 320;

  /** 本模块创建的 ECharts 实例（协调者按它 resize / dispose）。 */
  const instances = [];

  /** 区域 id → ECharts 实例（第七批交互模块按区域取实例）。 */
  const chartByRegion = new Map();

  /** 本模块挂的尺寸观察者（销毁时一起断开）。 */
  const observers = [];

  // ---------------------------------------------------------------- 小工具

  function isObject(value) {
    return !!value && typeof value === "object" && !Array.isArray(value);
  }

  function asArray(value) {
    return Array.isArray(value) ? value : [];
  }

  /**
   * ECharts 的 ``params.value``：**单值系列**是数字，**多维系列**是数组。
   *
   * 直接 ``asArray(params.value)[0]`` 在单值系列上取到 ``undefined`` ——
   * 提示就显示成「—」（实测：堆叠面积图与组合图的提示全是「—」，
   * 数据明明在载荷里）。这里两种形态都取得到。
   */
  function firstValue(value) {
    if (Array.isArray(value)) return value.length ? value[0] : undefined;
    return value;
  }

  function num(value, fallback) {
    const parsed = typeof value === "number" ? value : Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  }

  function escapeHtml(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function hasEcharts() {
    return (
      typeof window !== "undefined" &&
      !!window.echarts &&
      typeof window.echarts.init === "function"
    );
  }

  function themeTextColor() {
    try {
      if (typeof session === "undefined" || !session) return "";
      const color = session.resolvedTheme?.tokens?.colorText;
      return typeof color === "string" ? color : "";
    } catch (err) {
      return "";
    }
  }

  function colorOf(index) {
    return PALETTE[index % PALETTE.length];
  }

  /** 定义里声明的系列配色（``payload.seriesColors``，键 = 指标键或显示名）。
   *
   * 匹配口径：先**精确**匹配系列名 / 指标键；再按**前缀**匹配（系列名
   * 常带单位，如「耗电量（kWh）」 vs 定义里的「耗电量」）。都取不到就
   * 用调色板兜底 —— 没声明配色的图表维持原样。
   */
  function declaredColor(colors, name, key, index) {
    const map = isObject(colors) ? colors : {};
    const candidates = [String(key || ""), String(name || "")].filter(Boolean);
    for (const candidate of candidates) {
      if (candidate && Object.prototype.hasOwnProperty.call(map, candidate)) {
        const color = String(map[candidate] || "").trim();
        if (color) return color;
      }
    }
    for (const candidate of candidates) {
      if (!candidate) continue;
      for (const mapKey of Object.keys(map)) {
        if (mapKey && (candidate.startsWith(mapKey) || mapKey.startsWith(candidate))) {
          const color = String(map[mapKey] || "").trim();
          if (color) return color;
        }
      }
    }
    return colorOf(index);
  }

  function formatNumber(value, digits) {
    if (value == null || !Number.isFinite(Number(value))) return "—";
    const places = digits == null ? 2 : digits;
    const text = Number(value).toFixed(places);
    return places > 0 ? text.replace(/\.?0+$/, "") : text;
  }

  // ---------------------------------------------------------------- 纯函数
  //
  // 这些函数**没有副作用**，Node 单测直接断言它们的结果。

  /**
   * 仪表百分比：0.85（上下界 0–1）→ 0.85（比例）。
   * 显示时用 :func:`gaugePercentText` → "85%"。
   */
  function gaugePercent(value, minimum, maximum) {
    const low = num(minimum, 0);
    const high = num(maximum, 1);
    const span = high - low;
    if (!Number.isFinite(span) || span === 0) return 0;
    const ratio = (num(value, low) - low) / span;
    if (!Number.isFinite(ratio)) return 0;
    return Math.max(0, Math.min(1, ratio));
  }

  /** 仪表百分比文案：0.85 → "85%"。 */
  function gaugePercentText(value, minimum, maximum, digits) {
    const ratio = gaugePercent(value, minimum, maximum);
    const places = digits == null ? 1 : digits;
    return (ratio * 100).toFixed(places).replace(/\.0$/, "") + "%";
  }

  /**
   * 等宽分桶（与后端同一套口径）：桶边界明确、桶宽一致、首尾相接。
   *
   * @param {number[]} values 原始取值
   * @param {number} [binCount] 桶数（不给就按 √n 取）
   * @returns {{index:number,lower:number,upper:number,label:string,count:number}[]}
   */
  function histogramBuckets(values, binCount) {
    const list = asArray(values)
      .map((item) => num(item, NaN))
      .filter((item) => Number.isFinite(item));
    if (!list.length) return [];
    const low = Math.min.apply(null, list);
    const high = Math.max.apply(null, list);
    const top = high <= low ? low + 1 : high;
    const count =
      binCount && binCount > 1
        ? Math.floor(binCount)
        : Math.max(3, Math.min(10, Math.round(Math.sqrt(list.length))));
    const base = round4(low);
    const width = round4((top - low) / count);
    const buckets = [];
    for (let index = 0; index < count; index += 1) {
      const lower = round4(base + index * width);
      const upper = round4(base + (index + 1) * width);
      buckets.push({
        index: index,
        lower: lower,
        upper: upper,
        label: lower.toFixed(2) + "–" + upper.toFixed(2),
        count: 0,
      });
    }
    for (const value of list) {
      let position = width > 0 ? Math.floor((value - base) / width) : 0;
      if (position >= count) position = count - 1;
      if (position < 0) position = 0;
      buckets[position].count += 1;
    }
    return buckets;
  }

  function round4(value) {
    return Math.round(num(value, 0) * 10000) / 10000;
  }

  function percentile(sorted, ratio) {
    if (!sorted.length) return 0;
    if (sorted.length === 1) return sorted[0];
    const position = ratio * (sorted.length - 1);
    const low = Math.floor(position);
    const high = Math.ceil(position);
    if (low === high) return sorted[position];
    const weight = position - low;
    return sorted[low] * (1 - weight) + sorted[high] * weight;
  }

  /**
   * 箱线图的五数概括（有序）+ 须 + 离群点。
   *
   * 须**盖住极值**（``lowerWhisker <= min``、``upperWhisker >= max``），
   * 离群点按经典的 1.5×IQR 口径单独列出。
   */
  function boxStats(values) {
    const list = asArray(values)
      .map((item) => num(item, NaN))
      .filter((item) => Number.isFinite(item))
      .sort((a, b) => a - b);
    if (!list.length) {
      return {
        min: 0, q1: 0, median: 0, q3: 0, max: 0,
        lowerWhisker: 0, upperWhisker: 0, outliers: [], count: 0,
      };
    }
    const q1 = percentile(list, 0.25);
    const median = percentile(list, 0.5);
    const q3 = percentile(list, 0.75);
    const iqr = q3 - q1;
    const lowerFence = q1 - 1.5 * iqr;
    const upperFence = q3 + 1.5 * iqr;
    const outliers = list.filter((v) => v < lowerFence || v > upperFence);
    return {
      min: list[0],
      q1: q1,
      median: median,
      q3: q3,
      max: list[list.length - 1],
      lowerWhisker: list[0],
      upperWhisker: list[list.length - 1],
      lowerFence: lowerFence,
      upperFence: upperFence,
      outliers: outliers.slice(),
      count: list.length,
    };
  }

  /**
   * 瀑布图的累计序列。
   *
   * 累计 = 之前累计 + 本项 value（``START`` / ``CHANGE``）；
   * ``TOTAL`` 项**不参与**累计，它的累计直接等于当前累计（= 期末值）。
   */
  function waterfallCumulative(steps) {
    const list = asArray(steps);
    const result = [];
    let cumulative = 0;
    for (const step of list) {
      const role = String((step && step.role) || "CHANGE").toUpperCase();
      if (role === "TOTAL") {
        result.push(cumulative);
        continue;
      }
      cumulative = cumulative + num(step && step.value, 0);
      result.push(cumulative);
    }
    return result;
  }

  /**
   * 气泡大小映射：**第三个通道**的值 → 像素直径。
   *
   * 返回一个 ``symbolSize`` 函数（ECharts 的用法），
   * 最小 10px、最大 44px；通道值全相等时给固定 18px。
   */
  function bubbleSymbolSize(sizes) {
    const list = asArray(sizes)
      .map((item) => num(item, NaN))
      .filter((item) => Number.isFinite(item));
    const min = list.length ? Math.min.apply(null, list) : 0;
    const max = list.length ? Math.max.apply(null, list) : 0;
    return function (value) {
      const raw = asArray(value)[2];
      const size = num(raw, NaN);
      if (!Number.isFinite(size)) return 12;
      if (max === min) return 18;
      const ratio = (size - min) / (max - min);
      return Math.round(10 + 34 * ratio);
    };
  }

  // ---------------------------------------------------------------- 载荷读取

  function payloadOf(region, ctx) {
    const r = isObject(region) ? region : {};
    if (isObject(r.payload)) return r.payload;
    const context = isObject(ctx) ? ctx : {};
    if (isObject(context.payload)) return context.payload;
    return {};
  }

  function kindOf(payload) {
    return String((payload && payload.chartKind) || "").trim().toUpperCase();
  }

  /** 载荷里有没有数据（没有 → 空态，不画空壳）。 */
  function hasData(payload) {
    if (!isObject(payload)) return false;
    switch (kindOf(payload)) {
      case "STACKED_AREA":
        return asArray(payload.xLabels).length > 0 && asArray(payload.series).length > 0;
      case "SCATTER":
      case "BUBBLE":
        return asArray(payload.points).length > 0;
      case "HISTOGRAM":
        return asArray(payload.buckets).length > 0;
      case "BOXPLOT":
        return asArray(payload.boxes).length > 0;
      case "HEATMAP":
        return asArray(payload.cells).length > 0;
      case "RADAR":
        return asArray(payload.indicators).length > 0 && asArray(payload.series).length > 0;
      case "GAUGE":
        return Number.isFinite(num(payload.value, NaN));
      case "WATERFALL":
        return asArray(payload.steps).length > 0;
      case "COMBO":
        return asArray(payload.categories).length > 0;
      default:
        return false;
    }
  }

  // ---------------------------------------------------------------- 轴与提示

  function axisName(text) {
    return String(text == null ? "" : text);
  }

  function categoryAxis(data, title, themeColor) {
    const axis = {
      type: "category",
      data: asArray(data).slice(),
      name: axisName(title),
      nameLocation: "middle",
      nameGap: 30,
      nameTextStyle: { fontSize: AXIS_NAME_FONT_SIZE, color: themeColor || "#64748b" },
      axisLabel: { fontSize: 11, color: themeColor || undefined },
    };
    return axis;
  }

  function valueAxis(title, themeColor, extra) {
    const axis = {
      type: "value",
      name: axisName(title),
      nameLocation: "middle",
      nameRotate: 90,
      nameGap: 44,
      nameTextStyle: { fontSize: AXIS_NAME_FONT_SIZE, color: themeColor || "#64748b" },
      axisLabel: { fontSize: 11, color: themeColor || undefined },
      splitLine: { lineStyle: { type: "dashed", color: "#e2e8f0" } },
    };
    return Object.assign(axis, extra || {});
  }

  function legendOption(names) {
    return { show: true, data: asArray(names).slice(), top: 4, textStyle: { fontSize: 11 } };
  }

  // ---------------------------------------------------------------- 各图型 option

  function stackedAreaOption(payload, themeColor) {
    const series = asArray(payload.series);
    const names = series.map((item, index) => String(item.label || item.metricKey || "系列" + (index + 1)));
    return {
      tooltip: {
        trigger: "axis",
        formatter: function (params) {
          const rows = asArray(params);
          if (!rows.length) return "";
          const title = rows[0].axisValueLabel != null ? rows[0].axisValueLabel : rows[0].name;
          const lines = [String(title)];
          for (const row of rows) {
            const value = firstValue(row.value);
            lines.push(
              row.marker + " " + row.seriesName + "：" + formatNumber(value) + " " + String(payload.unit || "")
            );
          }
          return lines.join("<br/>");
        },
      },
      legend: legendOption(names),
      grid: GRID,
      xAxis: categoryAxis(payload.xLabels, (payload.axes && payload.axes.x && payload.axes.x.title) || "时间", themeColor),
      yAxis: valueAxis((payload.axes && payload.axes.y && payload.axes.y.title) || payload.unit, themeColor),
      series: series.map((item, index) => ({
        name: names[index],
        type: "line",
        stack: "total",
        areaStyle: { opacity: 0.55 },
        lineStyle: { width: 2 },
        symbol: "circle",
        symbolSize: 5,
        data: asArray(item.yValues),
        itemStyle: { color: declaredColor(payload.seriesColors, names[index], item.metricKey, index) },
      })),
    };
  }

  function scatterOption(payload, themeColor) {
    const points = asArray(payload.points);
    const name = String(payload.yAxisTitle || payload.yField || "数值");
    const xName = String(payload.xAxisTitle || payload.xField || "X");
    const yName = String(payload.yAxisTitle || payload.yField || "Y");
    return {
      tooltip: {
        trigger: "item",
        formatter: function (params) {
          const point = points[params.dataIndex] || {};
          const lines = [];
          if (point.label) lines.push(escapeHtml(point.label));
          lines.push(escapeHtml(xName) + "：" + formatNumber(point.x));
          lines.push(escapeHtml(yName) + "：" + formatNumber(point.y));
          return lines.join("<br/>");
        },
      },
      legend: legendOption([name]),
      grid: GRID,
      xAxis: valueAxis(payload.xAxisTitle, themeColor),
      yAxis: valueAxis(payload.yAxisTitle || payload.unit, themeColor),
      series: [
        {
          name: name,
          type: "scatter",
          symbolSize: 11,
          itemStyle: { color: "#2563eb", opacity: 0.85 },
          data: points.map((point) => ({ value: [num(point.x, 0), num(point.y, 0)], name: point.label || "" })),
        },
      ],
    };
  }

  function bubbleOption(payload, themeColor) {
    const points = asArray(payload.points);
    const name = String(payload.yAxisTitle || payload.yField || "数值");
    const xName = String(payload.xAxisTitle || payload.xField || "X");
    const yName = String(payload.yAxisTitle || payload.yField || "Y");
    const sizeName = String(payload.sizeAxisTitle || payload.sizeField || "SIZE");
    const sizes = points.map((point) => num(point.size, 0));
    return {
      tooltip: {
        trigger: "item",
        formatter: function (params) {
          const point = points[params.dataIndex] || {};
          const lines = [];
          if (point.label) lines.push(escapeHtml(point.label));
          lines.push(escapeHtml(xName) + "：" + formatNumber(point.x));
          lines.push(escapeHtml(yName) + "：" + formatNumber(point.y));
          lines.push(escapeHtml(sizeName) + "：" + formatNumber(point.size));
          return lines.join("<br/>");
        },
      },
      legend: legendOption([name]),
      grid: GRID,
      xAxis: valueAxis(payload.xAxisTitle, themeColor),
      yAxis: valueAxis(payload.yAxisTitle || payload.unit, themeColor),
      series: [
        {
          name: name,
          type: "scatter",
          // **大小真的随第三个通道变化**（不是固定大小）。
          symbolSize: bubbleSymbolSize(sizes),
          itemStyle: { color: "rgba(37,99,235,0.55)", borderColor: "#2563eb", borderWidth: 1 },
          data: points.map((point) => ({
            value: [num(point.x, 0), num(point.y, 0), num(point.size, 0)],
            name: point.label || "",
          })),
        },
      ],
    };
  }

  function histogramOption(payload, themeColor) {
    const buckets = asArray(payload.buckets);
    return {
      tooltip: {
        trigger: "axis",
        formatter: function (params) {
          const row = asArray(params)[0];
          const bucket = buckets[row ? row.dataIndex : 0] || {};
          return (
            escapeHtml(String(bucket.label || "")) +
            "<br/>区间：" + formatNumber(bucket.lower) + " – " + formatNumber(bucket.upper) +
            "<br/>频数：" + formatNumber(bucket.count, 0)
          );
        },
      },
      legend: legendOption(["频数"]),
      grid: GRID,
      xAxis: categoryAxis(
        buckets.map((bucket) => bucket.label),
        String(payload.valueField || "") + "（" + String(payload.unit || "") + "）",
        themeColor
      ),
      yAxis: valueAxis("频数", themeColor),
      series: [
        {
          name: "频数",
          type: "bar",
          // 类目就是**桶边界**：一根柱 = 一个桶，柱宽 = 桶宽。
          barCategoryGap: "0%",
          itemStyle: { color: "#2563eb" },
          data: buckets.map((bucket) => num(bucket.count, 0)),
        },
      ],
    };
  }

  function boxplotOption(payload, themeColor) {
    const boxes = asArray(payload.boxes);
    const categories = asArray(payload.categories);
    const name = String(payload.valueField || "数值");
    return {
      tooltip: {
        trigger: "item",
        formatter: function (params) {
          const box = boxes[params.dataIndex] || {};
          const unit = String(payload.unit || "");
          const lines = [escapeHtml(String(box.label || box.category || ""))];
          lines.push("最小值：" + formatNumber(box.min) + " " + unit);
          lines.push("下四分位：" + formatNumber(box.q1) + " " + unit);
          lines.push("中位数：" + formatNumber(box.median) + " " + unit);
          lines.push("上四分位：" + formatNumber(box.q3) + " " + unit);
          lines.push("最大值：" + formatNumber(box.max) + " " + unit);
          lines.push("样本数：" + formatNumber(box.count, 0));
          const outliers = asArray(box.outliers);
          if (outliers.length) {
            lines.push("离群点：" + outliers.map((v) => formatNumber(v)).join("、"));
          }
          return lines.join("<br/>");
        },
      },
      legend: legendOption([name]),
      grid: GRID,
      xAxis: categoryAxis(categories, String(payload.valueField || ""), themeColor),
      yAxis: valueAxis(String(payload.valueField || "") + "（" + String(payload.unit || "") + "）", themeColor),
      series: [
        {
          name: name,
          type: "custom",
          data: boxes.map((box, index) => [
            index,
            num(box.lowerWhisker, 0),
            num(box.q1, 0),
            num(box.median, 0),
            num(box.q3, 0),
            num(box.upperWhisker, 0),
          ]),
          renderItem: function (params, api) {
            const index = api.value(0);
            const box = boxes[index];
            if (!box) return { type: "group", children: [] };
            const band = api.size([1, 0]);
            const width = Math.max(10, Math.min(46, (band[0] || 40) * 0.5));
            const low = api.coord([index, num(box.lowerWhisker, 0)]);
            const q1 = api.coord([index, num(box.q1, 0)]);
            const median = api.coord([index, num(box.median, 0)]);
            const q3 = api.coord([index, num(box.q3, 0)]);
            const high = api.coord([index, num(box.upperWhisker, 0)]);
            const children = [
              // 下须
              {
                type: "line",
                shape: { x1: low[0], y1: low[1], x2: low[0], y2: q1[1] },
                style: { stroke: "#475569", lineWidth: 1 },
              },
              // 上须
              {
                type: "line",
                shape: { x1: high[0], y1: q3[1], x2: high[0], y2: high[1] },
                style: { stroke: "#475569", lineWidth: 1 },
              },
              // 须端横线
              {
                type: "line",
                shape: { x1: low[0] - width / 4, y1: low[1], x2: low[0] + width / 4, y2: low[1] },
                style: { stroke: "#475569", lineWidth: 1 },
              },
              {
                type: "line",
                shape: { x1: high[0] - width / 4, y1: high[1], x2: high[0] + width / 4, y2: high[1] },
                style: { stroke: "#475569", lineWidth: 1 },
              },
              // 箱体（Q1 – Q3）
              {
                type: "rect",
                shape: {
                  x: q1[0] - width / 2,
                  y: q3[1],
                  width: width,
                  height: Math.max(1, q1[1] - q3[1]),
                },
                style: { fill: "rgba(37,99,235,0.18)", stroke: "#2563eb", lineWidth: 1 },
              },
              // 中位数
              {
                type: "line",
                shape: { x1: q1[0] - width / 2, y1: median[1], x2: q1[0] + width / 2, y2: median[1] },
                style: { stroke: "#2563eb", lineWidth: 2 },
              },
            ];
            for (const value of asArray(box.outliers)) {
              const point = api.coord([index, num(value, 0)]);
              children.push({
                type: "circle",
                shape: { cx: point[0], cy: point[1], r: 3 },
                style: { fill: "#d97706", stroke: "#b45309", lineWidth: 1 },
              });
            }
            return { type: "group", children: children };
          },
        },
      ],
    };
  }

  function heatmapOption(payload, themeColor) {
    const cells = asArray(payload.cells);
    const present = [];
    const missing = [];
    for (const cell of cells) {
      const item = [num(cell.x, 0), num(cell.y, 0)];
      if (cell.value == null || !Number.isFinite(num(cell.value, NaN))) {
        missing.push(item);
      } else {
        present.push(item.concat([num(cell.value, 0)]));
      }
    }
    return {
      tooltip: {
        trigger: "item",
        formatter: function (params) {
          // 按**坐标**找格子（缺失系列的数据下标与 cells 不是一一对应）。
          const value = asArray(params.value);
          const cell =
            cells.find(
              (item) =>
                num(item.x, 0) === num(value[0], 0) && num(item.y, 0) === num(value[1], 0)
            ) || cells[params.dataIndex];
          const label = cell
            ? escapeHtml(String(cell.yLabel || "")) + " / " + escapeHtml(String(cell.xLabel || ""))
            : "";
          const valueText =
            cell && cell.value != null
              ? formatNumber(cell.value) + " " + String(payload.unit || "")
              : "无数据（不是 0）";
          return label + "<br/>" + valueText;
        },
      },
      legend: legendOption(["数值", "缺失（无数据）"]),
      grid: { left: GRID.left, right: GRID.right, top: GRID.top, bottom: 76 },
      xAxis: categoryAxis(payload.xLabels, String((payload.axes && payload.axes.x && payload.axes.x.title) || "时段"), themeColor),
      yAxis: categoryAxis(payload.yLabels, String((payload.axes && payload.axes.y && payload.axes.y.title) || "对象"), themeColor),
      visualMap: {
        min: num(payload.minimum, 0),
        max: num(payload.maximum, 1),
        calculable: true,
        orient: "horizontal",
        left: "center",
        bottom: 4,
        text: [String(payload.unit || ""), ""],
        seriesIndex: [0],
      },
      series: [
        {
          name: "数值",
          type: "heatmap",
          data: present,
          label: { show: true, fontSize: 10 },
          emphasis: { itemStyle: { shadowBlur: 6, shadowColor: "rgba(0,0,0,0.2)" } },
        },
        {
          name: "缺失（无数据）",
          type: "custom",
          // 缺失格**不是 0**：画成灰色格子（ECharts 5.4 没有 visualMap.nullColor，
          // 所以自己画，颜色与数值色阶分开）。
          data: missing.map((item) => [item[0], item[1]]),
          renderItem: function (params, api) {
            const center = api.coord([api.value(0), api.value(1)]);
            const width = Math.max(2, (api.size([1, 0])[0] || 20) - 2);
            const height = Math.max(2, (api.size([0, 1])[1] || 20) - 2);
            return {
              type: "rect",
              shape: {
                x: center[0] - width / 2,
                y: center[1] - height / 2,
                width: width,
                height: height,
              },
              style: { fill: MISSING_COLOR, stroke: "#cbd5e1", lineWidth: 1 },
            };
          },
        },
      ],
    };
  }

  function radarOption(payload, themeColor) {
    const indicators = asArray(payload.indicators);
    const series = asArray(payload.series);
    return {
      tooltip: { trigger: "item" },
      legend: legendOption(series.map((item) => String(item.name || ""))),
      radar: {
        radius: "62%",
        indicator: indicators.map((item) => ({
          name: String(item.name || ""),
          min: num(item.min, 0),
          max: num(item.max, 1),
        })),
        axisName: { fontSize: 10, color: themeColor || "#64748b" },
        splitArea: { areaStyle: { color: ["#f8fafc", "#ffffff"] } },
      },
      series: [
        {
          type: "radar",
          data: series.map((item, index) => ({
            name: String(item.name || ""),
            value: asArray(item.values),
            itemStyle: { color: colorOf(index) },
          })),
          areaStyle: { opacity: 0.18 },
        },
      ],
    };
  }

  function gaugeOption(payload, themeColor) {
    const percentDisplay = payload.percentDisplay === true;
    const value = num(payload.value, 0);
    const minimum = num(payload.minimum, 0);
    const maximum = num(payload.maximum, 100);
    const detail = percentDisplay
      ? function () { return gaugePercentText(value, minimum, maximum); }
      : function () { return formatNumber(value) + " " + String(payload.unit || ""); };
    // 提示里也按**百分比**给值：0.68 的比率要读成 68%，不能读成 0.68。
    const tipText = percentDisplay
      ? gaugePercentText(value, minimum, maximum)
      : formatNumber(value) + " " + String(payload.unit || "");
    return {
      tooltip: {
        trigger: "item",
        formatter: function (params) {
          const name = String((params && params.name) || payload.label || "");
          return escapeHtml(name) + "<br/>" + escapeHtml(tipText);
        },
      },
      series: [
        {
          type: "gauge",
          min: minimum,
          max: maximum,
          progress: { show: true, width: 14 },
          axisLine: { lineStyle: { width: 14, color: [[1, "#e2e8f0"]] } },
          axisTick: { show: false },
          splitLine: { length: 10, lineStyle: { color: "#94a3b8" } },
          axisLabel: { fontSize: 10, color: themeColor || undefined },
          title: { show: true, fontSize: 12, offsetCenter: [0, "70%"], color: themeColor || undefined },
          detail: { valueAnimation: true, fontSize: 22, offsetCenter: [0, "38%"], formatter: detail },
          data: [{ value: value, name: String(payload.label || "") }],
        },
      ],
    };
  }

  function waterfallOption(payload, themeColor) {
    const steps = asArray(payload.steps);
    const unit = String(payload.unit || "");
    const bases = [];
    const heights = [];
    const colors = [];
    let cumulative = 0;
    for (const step of steps) {
      const role = String(step.role || "CHANGE").toUpperCase();
      if (role === "TOTAL") {
        bases.push(0);
        heights.push(num(step.value, 0));
        colors.push("#9333ea");
        continue;
      }
      const previous = cumulative;
      const next = previous + num(step.value, 0);
      bases.push(Math.min(previous, next));
      heights.push(Math.abs(num(step.value, 0)));
      colors.push(
        role === "START" ? "#2563eb" : num(step.value, 0) >= 0 ? "#16a34a" : "#dc2626"
      );
      cumulative = next;
    }
    return {
      tooltip: {
        trigger: "axis",
        formatter: function (params) {
          const rows = asArray(params);
          const row = rows.find((item) => item.seriesName !== "占位") || rows[0];
          const step = steps[row ? row.dataIndex : 0] || {};
          const lines = [escapeHtml(String(step.label || ""))];
          lines.push("角色：" + String(step.role || ""));
          lines.push("数值：" + formatNumber(step.value) + " " + unit);
          lines.push("累计：" + formatNumber(step.cumulative) + " " + unit);
          return lines.join("<br/>");
        },
      },
      legend: legendOption(["增减"]),
      grid: GRID,
      xAxis: categoryAxis(
        steps.map((step) => String(step.label || "")),
        String((payload.axes && payload.axes.x && payload.axes.x.title) || ""),
        themeColor
      ),
      yAxis: valueAxis(unit || "数值", themeColor),
      series: [
        {
          name: "占位",
          type: "bar",
          stack: "waterfall",
          silent: true,
          itemStyle: { opacity: 0 },
          emphasis: { itemStyle: { opacity: 0 } },
          data: bases,
        },
        {
          name: "增减",
          type: "bar",
          stack: "waterfall",
          data: heights.map((height, index) => ({
            value: height,
            itemStyle: { color: colors[index] },
          })),
        },
      ],
    };
  }

  function comboOption(payload, themeColor) {
    const bar = asArray(payload.barSeries)[0] || { name: "柱系列", values: [], unit: "" };
    const line = asArray(payload.lineSeries)[0] || { name: "线系列", values: [], unit: "" };
    const axes = isObject(payload.axes) ? payload.axes : {};
    // 定义里声明了系列配色就**按定义**画（「耗电量改橙色」这类编辑要生效），
    // 没声明才用默认蓝橙 —— 不许把颜色写死在渲染器里。
    const barColor = declaredColor(payload.seriesColors, bar.name, bar.metricKey, 0);
    const lineColor = declaredColor(payload.seriesColors, line.name, line.metricKey, 1);
    return {
      tooltip: {
        trigger: "axis",
        formatter: function (params) {
          const rows = asArray(params);
          const lines = [escapeHtml(String(rows[0] ? rows[0].axisValueLabel : ""))];
          for (const row of rows) {
            if (row.seriesName === "占位") continue;
            lines.push(
              row.marker + " " + row.seriesName + "：" + formatNumber(firstValue(row.value)) +
              " " + String(row.seriesIndex === 0 ? bar.unit : line.unit)
            );
          }
          return lines.join("<br/>");
        },
      },
      legend: legendOption([String(bar.name || ""), String(line.name || "")]),
      grid: GRID,
      xAxis: categoryAxis(payload.categories, String((axes.x && axes.x.title) || ""), themeColor),
      // **两个纵轴**：左轴 kWh、右轴 %。
      yAxis: [
        valueAxis(String((axes.y0 && axes.y0.title) || bar.unit || ""), themeColor, { position: "left" }),
        valueAxis(String((axes.y1 && axes.y1.title) || line.unit || ""), themeColor, {
          position: "right",
          splitLine: { show: false },
        }),
      ],
      series: [
        {
          name: String(bar.name || ""),
          type: "bar",
          yAxisIndex: 0,
          itemStyle: { color: barColor },
          data: asArray(bar.values),
        },
        {
          name: String(line.name || ""),
          type: "line",
          yAxisIndex: 1,
          symbol: "circle",
          symbolSize: 6,
          itemStyle: { color: lineColor },
          data: asArray(line.values),
        },
      ],
    };
  }

  /**
   * 载荷 → ECharts option（**十种图型各有各的分支**）。
   *
   * 抽出来是为了 Node 单测能直接断言「散点真是 scatter、热力真是 heatmap」。
   */
  function optionFor(payload, themeColor) {
    const color = themeColor || "";
    switch (kindOf(payload)) {
      case "STACKED_AREA": return stackedAreaOption(payload, color);
      case "SCATTER": return scatterOption(payload, color);
      case "BUBBLE": return bubbleOption(payload, color);
      case "HISTOGRAM": return histogramOption(payload, color);
      case "BOXPLOT": return boxplotOption(payload, color);
      case "HEATMAP": return heatmapOption(payload, color);
      case "RADAR": return radarOption(payload, color);
      case "GAUGE": return gaugeOption(payload, color);
      case "WATERFALL": return waterfallOption(payload, color);
      case "COMBO": return comboOption(payload, color);
      default: return null;
    }
  }

  // ---------------------------------------------------------------- SVG 兜底
  //
  // ECharts 不可用时**照样把图画出来**（按图型区分，不是同一张壳）。

  function svgOpen(width, height) {
    return (
      '<svg class="wxc7-fallback-svg" viewBox="0 0 ' + width + " " + height +
      '" width="100%" height="' + height + '" xmlns="http://www.w3.org/2000/svg" role="img">'
    );
  }

  function svgText(x, y, text, extra) {
    return (
      '<text x="' + x + '" y="' + y + '" font-size="11" fill="#64748b" ' +
      (extra || "") + ">" + escapeHtml(text) + "</text>"
    );
  }

  function scaleLinear(domainMin, domainMax, rangeMin, rangeMax) {
    const span = domainMax - domainMin;
    if (!Number.isFinite(span) || span === 0) {
      return function () { return (rangeMin + rangeMax) / 2; };
    }
    return function (value) {
      const ratio = (value - domainMin) / span;
      return rangeMin + ratio * (rangeMax - rangeMin);
    };
  }

  function fallbackStackedArea(payload) {
    const series = asArray(payload.series);
    const labels = asArray(payload.xLabels);
    const count = labels.length;
    const left = 64, right = 20, top = 24, bottom = 40;
    const plotWidth = FALLBACK_WIDTH - left - right;
    const plotHeight = FALLBACK_HEIGHT - top - bottom;
    const totals = labels.map((_, index) =>
      series.reduce((sum, item) => sum + num(asArray(item.yValues)[index], 0), 0)
    );
    const maxTotal = Math.max.apply(null, totals.concat([0])) || 1;
    const y = scaleLinear(0, maxTotal, top + plotHeight, top);
    const step = count > 1 ? plotWidth / (count - 1) : 0;
    let markup = svgOpen(FALLBACK_WIDTH, FALLBACK_HEIGHT);
    series.forEach((item, index) => {
      // 每个系列的面积 = 「累计顶边」与「累计底边」围成的带（**堆叠**的）。
      const top = [];
      const bottom = [];
      labels.forEach((_, position) => {
        const base = series
          .slice(0, index)
          .reduce((sum, other) => sum + num(asArray(other.yValues)[position], 0), 0);
        const value = base + num(asArray(item.yValues)[position], 0);
        const x = (left + position * step).toFixed(1);
        top.push(x + "," + y(value).toFixed(1));
        bottom.push(x + "," + y(base).toFixed(1));
      });
      markup +=
        '<polygon points="' + top.concat(bottom.reverse()).join(" ") + '" fill="' + colorOf(index) +
        '" fill-opacity="0.35" stroke="' + colorOf(index) + '" stroke-width="1.5"/>';
      markup +=
        '<polyline points="' + top.join(" ") + '" fill="none" stroke="' + colorOf(index) +
        '" stroke-width="2"/>';
    });
    markup += svgText(left, FALLBACK_HEIGHT - 12, labels[0] || "");
    markup += svgText(FALLBACK_WIDTH - right, FALLBACK_HEIGHT - 12, labels[count - 1] || "", 'text-anchor="end"');
    markup += svgText(left - 52, top + 10, formatNumber(maxTotal, 1));
    markup += "</svg>";
    return markup;
  }

  function fallbackScatter(payload, bubble) {
    const points = asArray(payload.points);
    const left = 64, right = 24, top = 24, bottom = 44;
    const plotWidth = FALLBACK_WIDTH - left - right;
    const plotHeight = FALLBACK_HEIGHT - top - bottom;
    const xs = points.map((point) => num(point.x, 0));
    const ys = points.map((point) => num(point.y, 0));
    const xScale = scaleLinear(Math.min.apply(null, xs.concat([0])), Math.max.apply(null, xs.concat([0])), left, left + plotWidth);
    const yScale = scaleLinear(Math.min.apply(null, ys.concat([0])), Math.max.apply(null, ys.concat([0])), top + plotHeight, top);
    const sizes = points.map((point) => num(point.size, 0));
    const symbolSize = bubbleSymbolSize(sizes);
    let markup = svgOpen(FALLBACK_WIDTH, FALLBACK_HEIGHT);
    markup +=
      '<line x1="' + left + '" y1="' + (top + plotHeight) + '" x2="' + (left + plotWidth) +
      '" y2="' + (top + plotHeight) + '" stroke="#cbd5e1"/>';
    markup +=
      '<line x1="' + left + '" y1="' + top + '" x2="' + left + '" y2="' + (top + plotHeight) +
      '" stroke="#cbd5e1"/>';
    for (const point of points) {
      const cx = xScale(num(point.x, 0)).toFixed(1);
      const cy = yScale(num(point.y, 0)).toFixed(1);
      const radius = bubble ? symbolSize([point.x, point.y, point.size]) / 2 : 5;
      markup +=
        '<circle class="wxc7-fallback-point" cx="' + cx + '" cy="' + cy + '" r="' + radius +
        '" fill="rgba(37,99,235,0.55)" stroke="#2563eb"><title>' + escapeHtml(point.label || "") +
        "：" + formatNumber(point.x) + " / " + formatNumber(point.y) +
        (bubble ? " / " + formatNumber(point.size) : "") + "</title></circle>";
    }
    markup += svgText(left, FALLBACK_HEIGHT - 12, String(payload.xAxisTitle || payload.xField || ""));
    markup += svgText(left - 52, top + 10, String(payload.yAxisTitle || payload.unit || ""));
    markup += "</svg>";
    return markup;
  }

  function fallbackHistogram(payload) {
    const buckets = asArray(payload.buckets);
    const left = 64, right = 20, top = 24, bottom = 44;
    const plotWidth = FALLBACK_WIDTH - left - right;
    const plotHeight = FALLBACK_HEIGHT - top - bottom;
    const maxCount = Math.max.apply(null, buckets.map((bucket) => num(bucket.count, 0)).concat([0])) || 1;
    const band = buckets.length ? plotWidth / buckets.length : plotWidth;
    const yScale = scaleLinear(0, maxCount, top + plotHeight, top);
    let markup = svgOpen(FALLBACK_WIDTH, FALLBACK_HEIGHT);
    buckets.forEach((bucket, index) => {
      const count = num(bucket.count, 0);
      const height = top + plotHeight - yScale(count);
      markup +=
        '<rect class="wxc7-fallback-bucket" x="' + (left + index * band).toFixed(1) +
        '" y="' + yScale(count).toFixed(1) + '" width="' + (band * 0.92).toFixed(1) +
        '" height="' + Math.max(0, height).toFixed(1) + '" fill="#2563eb"><title>' +
        escapeHtml(String(bucket.label || "")) + "：" + count + "</title></rect>";
    });
    markup +=
      '<line x1="' + left + '" y1="' + (top + plotHeight) + '" x2="' + (left + plotWidth) +
      '" y2="' + (top + plotHeight) + '" stroke="#cbd5e1"/>';
    if (buckets.length) {
      markup += svgText(left, FALLBACK_HEIGHT - 12, String(buckets[0].label || ""));
      markup += svgText(
        FALLBACK_WIDTH - right,
        FALLBACK_HEIGHT - 12,
        String(buckets[buckets.length - 1].label || ""),
        'text-anchor="end"'
      );
    }
    markup += svgText(left - 52, top + 10, "频数 " + maxCount);
    markup += "</svg>";
    return markup;
  }

  function fallbackBoxplot(payload) {
    const boxes = asArray(payload.boxes);
    const left = 64, right = 20, top = 24, bottom = 44;
    const plotWidth = FALLBACK_WIDTH - left - right;
    const plotHeight = FALLBACK_HEIGHT - top - bottom;
    const values = [];
    for (const box of boxes) {
      values.push(num(box.lowerWhisker, 0), num(box.upperWhisker, 0));
    }
    const minValue = Math.min.apply(null, values.concat([0]));
    const maxValue = Math.max.apply(null, values.concat([0]));
    const yScale = scaleLinear(minValue, maxValue === minValue ? minValue + 1 : maxValue, top + plotHeight, top);
    const band = boxes.length ? plotWidth / boxes.length : plotWidth;
    let markup = svgOpen(FALLBACK_WIDTH, FALLBACK_HEIGHT);
    boxes.forEach((box, index) => {
      const center = left + band * (index + 0.5);
      const width = Math.max(10, Math.min(46, band * 0.5));
      const low = yScale(num(box.lowerWhisker, 0));
      const q1 = yScale(num(box.q1, 0));
      const median = yScale(num(box.median, 0));
      const q3 = yScale(num(box.q3, 0));
      const high = yScale(num(box.upperWhisker, 0));
      markup +=
        '<line x1="' + center.toFixed(1) + '" y1="' + low.toFixed(1) + '" x2="' + center.toFixed(1) +
        '" y2="' + q1.toFixed(1) + '" stroke="#475569"/>';
      markup +=
        '<line x1="' + center.toFixed(1) + '" y1="' + q3.toFixed(1) + '" x2="' + center.toFixed(1) +
        '" y2="' + high.toFixed(1) + '" stroke="#475569"/>';
      markup +=
        '<line x1="' + (center - width / 4).toFixed(1) + '" y1="' + low.toFixed(1) + '" x2="' +
        (center + width / 4).toFixed(1) + '" y2="' + low.toFixed(1) + '" stroke="#475569"/>';
      markup +=
        '<line x1="' + (center - width / 4).toFixed(1) + '" y1="' + high.toFixed(1) + '" x2="' +
        (center + width / 4).toFixed(1) + '" y2="' + high.toFixed(1) + '" stroke="#475569"/>';
      markup +=
        '<rect class="wxc7-fallback-box" x="' + (center - width / 2).toFixed(1) + '" y="' +
        q3.toFixed(1) + '" width="' + width.toFixed(1) + '" height="' +
        Math.max(1, q1 - q3).toFixed(1) + '" fill="rgba(37,99,235,0.18)" stroke="#2563eb"/>';
      markup +=
        '<line x1="' + (center - width / 2).toFixed(1) + '" y1="' + median.toFixed(1) + '" x2="' +
        (center + width / 2).toFixed(1) + '" y2="' + median.toFixed(1) + '" stroke="#2563eb" stroke-width="2"/>';
      for (const value of asArray(box.outliers)) {
        markup +=
          '<circle cx="' + center.toFixed(1) + '" cy="' + yScale(num(value, 0)).toFixed(1) +
          '" r="3" fill="#d97706"><title>离群点 ' + formatNumber(value) + "</title></circle>";
      }
    });
    markup +=
      '<line x1="' + left + '" y1="' + (top + plotHeight) + '" x2="' + (left + plotWidth) +
      '" y2="' + (top + plotHeight) + '" stroke="#cbd5e1"/>';
    if (boxes.length) {
      markup += svgText(left, FALLBACK_HEIGHT - 12, String(boxes[0].label || ""));
      markup += svgText(
        FALLBACK_WIDTH - right,
        FALLBACK_HEIGHT - 12,
        String(boxes[boxes.length - 1].label || ""),
        'text-anchor="end"'
      );
    }
    markup += svgText(left - 52, top + 10, formatNumber(maxValue, 1));
    markup += "</svg>";
    return markup;
  }

  function fallbackHeatmap(payload) {
    const cells = asArray(payload.cells);
    const xLabels = asArray(payload.xLabels);
    const yLabels = asArray(payload.yLabels);
    const left = 90, right = 20, top = 30, bottom = 40;
    const plotWidth = FALLBACK_WIDTH - left - right;
    const plotHeight = FALLBACK_HEIGHT - top - bottom;
    const cellWidth = xLabels.length ? plotWidth / xLabels.length : plotWidth;
    const cellHeight = yLabels.length ? plotHeight / yLabels.length : plotHeight;
    const values = cells
      .filter((cell) => cell.value != null)
      .map((cell) => num(cell.value, 0));
    const minValue = values.length ? Math.min.apply(null, values) : 0;
    const maxValue = values.length ? Math.max.apply(null, values) : 1;
    let markup = svgOpen(FALLBACK_WIDTH, FALLBACK_HEIGHT);
    for (const cell of cells) {
      const x = left + num(cell.x, 0) * cellWidth;
      const y = top + num(cell.y, 0) * cellHeight;
      const missing = cell.value == null || !Number.isFinite(num(cell.value, NaN));
      const ratio = missing ? 0 : (num(cell.value, 0) - minValue) / (maxValue - minValue || 1);
      const shade = Math.round(255 - 150 * ratio);
      markup +=
        '<rect class="wxc7-fallback-cell' + (missing ? " is-missing" : "") + '" x="' +
        x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + (cellWidth - 2).toFixed(1) +
        '" height="' + (cellHeight - 2).toFixed(1) + '" fill="' +
        (missing ? MISSING_COLOR : "rgb(" + shade + "," + Math.min(255, shade + 40) + ",255)") +
        '" stroke="#cbd5e1"><title>' + escapeHtml(String(cell.yLabel || "")) + " / " +
        escapeHtml(String(cell.xLabel || "")) + "：" +
        (missing ? "无数据" : formatNumber(cell.value)) + "</title></rect>";
    }
    xLabels.forEach((label, index) => {
      markup += svgText(left + index * cellWidth + cellWidth / 2, FALLBACK_HEIGHT - 16, label, 'text-anchor="middle"');
    });
    yLabels.forEach((label, index) => {
      markup += svgText(left - 6, top + index * cellHeight + cellHeight / 2 + 4, label, 'text-anchor="end"');
    });
    markup += "</svg>";
    return markup;
  }

  function fallbackRadar(payload) {
    const indicators = asArray(payload.indicators);
    const series = asArray(payload.series);
    const centerX = FALLBACK_WIDTH / 2;
    const centerY = FALLBACK_HEIGHT / 2 + 6;
    const radius = 96;
    const count = indicators.length;
    function pointAt(index, ratio) {
      const angle = (Math.PI * 2 * index) / (count || 1) - Math.PI / 2;
      return [
        (centerX + Math.cos(angle) * radius * ratio).toFixed(1),
        (centerY + Math.sin(angle) * radius * ratio).toFixed(1),
      ];
    }
    let markup = svgOpen(FALLBACK_WIDTH, FALLBACK_HEIGHT);
    for (let ring = 1; ring <= 4; ring += 1) {
      const ratio = ring / 4;
      const points = [];
      for (let index = 0; index < count; index += 1) points.push(pointAt(index, ratio).join(","));
      markup += '<polygon points="' + points.join(" ") + '" fill="none" stroke="#e2e8f0"/>';
    }
    indicators.forEach((indicator, index) => {
      const [x, y] = pointAt(index, 1);
      markup += '<line x1="' + centerX + '" y1="' + centerY + '" x2="' + x + '" y2="' + y +
        '" stroke="#e2e8f0"/>';
      markup += svgText(x, y - 4, String(indicator.name || ""), 'text-anchor="middle"');
    });
    series.forEach((item, index) => {
      const values = asArray(item.values);
      const points = [];
      indicators.forEach((indicator, position) => {
        const minValue = num(indicator.min, 0);
        const maxValue = num(indicator.max, 1);
        const value = num(values[position], minValue);
        const ratio = maxValue === minValue ? 0 : (value - minValue) / (maxValue - minValue);
        points.push(pointAt(position, Math.max(0, Math.min(1, ratio))).join(","));
      });
      markup += '<polygon class="wxc7-fallback-radar" points="' + points.join(" ") +
        '" fill="' + colorOf(index) + '" fill-opacity="0.18" stroke="' + colorOf(index) +
        '" stroke-width="2"><title>' + escapeHtml(String(item.name || "")) + "</title></polygon>";
    });
    markup += "</svg>";
    return markup;
  }

  function fallbackGauge(payload) {
    const value = num(payload.value, 0);
    const minimum = num(payload.minimum, 0);
    const maximum = num(payload.maximum, 100);
    const ratio = gaugePercent(value, minimum, maximum);
    const centerX = FALLBACK_WIDTH / 2;
    const centerY = FALLBACK_HEIGHT - 56;
    const radius = 96;
    const start = Math.PI * 0.75;
    const end = Math.PI * 2.25;
    function polar(angle, distance) {
      return [
        (centerX + Math.cos(angle) * distance).toFixed(1),
        (centerY + Math.sin(angle) * distance).toFixed(1),
      ];
    }
    const [sx, sy] = polar(start, radius);
    const [ex, ey] = polar(end, radius);
    const [nx, ny] = polar(start + (end - start) * ratio, radius - 14);
    const percentDisplay = payload.percentDisplay === true;
    const text = percentDisplay
      ? gaugePercentText(value, minimum, maximum)
      : formatNumber(value) + " " + String(payload.unit || "");
    let markup = svgOpen(FALLBACK_WIDTH, FALLBACK_HEIGHT);
    markup +=
      '<path d="M ' + sx + " " + sy + " A " + radius + " " + radius + " 0 1 1 " + ex + " " + ey +
      '" fill="none" stroke="#e2e8f0" stroke-width="16"/>';
    markup +=
      '<path d="M ' + sx + " " + sy + " A " + radius + " " + radius + " 0 0 1 " + nx + " " + ny +
      '" fill="none" stroke="#2563eb" stroke-width="16"/>';
    markup +=
      '<line x1="' + centerX + '" y1="' + centerY + '" x2="' + nx + '" y2="' + ny +
      '" stroke="#334155" stroke-width="2"/>';
    markup += '<circle cx="' + centerX + '" cy="' + centerY + '" r="4" fill="#334155"/>';
    markup +=
      '<text x="' + centerX + '" y="' + (centerY - 28) + '" font-size="22" fill="#0f172a" ' +
      'text-anchor="middle">' + escapeHtml(text) + "</text>";
    markup +=
      '<text x="' + centerX + '" y="' + (centerY + 28) + '" font-size="12" fill="#64748b" ' +
      'text-anchor="middle">' + escapeHtml(String(payload.label || "")) + "</text>";
    markup += "</svg>";
    return markup;
  }

  function fallbackWaterfall(payload) {
    const steps = asArray(payload.steps);
    const left = 64, right = 20, top = 24, bottom = 44;
    const plotWidth = FALLBACK_WIDTH - left - right;
    const plotHeight = FALLBACK_HEIGHT - top - bottom;
    const cumulative = waterfallCumulative(steps);
    const maxValue = Math.max.apply(null, cumulative.concat([0]).concat(steps.map((step) => num(step.value, 0))));
    const yScale = scaleLinear(0, maxValue || 1, top + plotHeight, top);
    const band = steps.length ? plotWidth / steps.length : plotWidth;
    let markup = svgOpen(FALLBACK_WIDTH, FALLBACK_HEIGHT);
    steps.forEach((step, index) => {
      const role = String(step.role || "CHANGE").toUpperCase();
      const value = num(step.value, 0);
      const previous = index > 0 ? cumulative[index - 1] : 0;
      const current = cumulative[index];
      const base = role === "TOTAL" ? 0 : Math.min(previous, current);
      const height = role === "TOTAL" ? current : Math.abs(value);
      const x = left + index * band;
      const yTop = yScale(base + height);
      const yBottom = yScale(base);
      const color =
        role === "TOTAL" ? "#9333ea" : role === "START" ? "#2563eb" : value >= 0 ? "#16a34a" : "#dc2626";
      markup +=
        '<rect class="wxc7-fallback-step" x="' + (x + band * 0.12).toFixed(1) + '" y="' +
        yTop.toFixed(1) + '" width="' + (band * 0.76).toFixed(1) + '" height="' +
        Math.max(0, yBottom - yTop).toFixed(1) + '" fill="' + color + '"><title>' +
        escapeHtml(String(step.label || "")) + "：" + formatNumber(value) + "（累计 " +
        formatNumber(current) + "）</title></rect>";
    });
    markup +=
      '<line x1="' + left + '" y1="' + (top + plotHeight) + '" x2="' + (left + plotWidth) +
      '" y2="' + (top + plotHeight) + '" stroke="#cbd5e1"/>';
    markup += svgText(left - 52, top + 10, formatNumber(maxValue, 1));
    markup += "</svg>";
    return markup;
  }

  function fallbackCombo(payload) {
    const bar = asArray(payload.barSeries)[0] || { values: [] };
    const line = asArray(payload.lineSeries)[0] || { values: [] };
    const categories = asArray(payload.categories);
    const axes = isObject(payload.axes) ? payload.axes : {};
    // 与 ECharts 路径同一口径：声明了配色就按定义画，没声明才用默认蓝橙。
    const barColor = declaredColor(payload.seriesColors, bar.name, bar.metricKey, 0);
    const lineColor = declaredColor(payload.seriesColors, line.name, line.metricKey, 1);
    const left = 64, right = 56, top = 24, bottom = 44;
    const plotWidth = FALLBACK_WIDTH - left - right;
    const plotHeight = FALLBACK_HEIGHT - top - bottom;
    const barValues = asArray(bar.values).map((value) => num(value, 0));
    const lineValues = asArray(line.values).map((value) => num(value, 0));
    const maxBar = Math.max.apply(null, barValues.concat([0])) || 1;
    const maxLine = Math.max.apply(null, lineValues.concat([0])) || 1;
    const band = categories.length ? plotWidth / categories.length : plotWidth;
    const yBar = scaleLinear(0, maxBar, top + plotHeight, top);
    const yLine = scaleLinear(0, maxLine, top + plotHeight, top);
    let markup = svgOpen(FALLBACK_WIDTH, FALLBACK_HEIGHT);
    barValues.forEach((value, index) => {
      const height = top + plotHeight - yBar(value);
      markup +=
        '<rect class="wxc7-fallback-bar" x="' + (left + index * band + band * 0.18).toFixed(1) +
        '" y="' + yBar(value).toFixed(1) + '" width="' + (band * 0.5).toFixed(1) + '" height="' +
        Math.max(0, height).toFixed(1) + '" fill="' + barColor + '"><title>' +
        escapeHtml(String(categories[index] || "")) + "：" + formatNumber(value) + " " +
        escapeHtml(String(bar.unit || "")) + "</title></rect>";
    });
    const points = lineValues.map((value, index) => {
      const x = (left + index * band + band * 0.5).toFixed(1);
      const y = yLine(value).toFixed(1);
      return x + "," + y;
    });
    markup += '<polyline class="wxc7-fallback-line" points="' + points.join(" ") +
      '" fill="none" stroke="' + lineColor + '" stroke-width="2"/>';
    for (const point of points) {
      const [x, y] = point.split(",");
      markup += '<circle cx="' + x + '" cy="' + y + '" r="3" fill="' + lineColor + '"/>';
    }
    markup +=
      '<line x1="' + left + '" y1="' + (top + plotHeight) + '" x2="' + (left + plotWidth) +
      '" y2="' + (top + plotHeight) + '" stroke="#cbd5e1"/>';
    markup += svgText(left - 52, top + 10, formatNumber(maxBar, 1));
    markup += svgText(
      FALLBACK_WIDTH - right + 6,
      top + 10,
      formatNumber(maxLine, 1),
      'text-anchor="start" fill="' + lineColor + '"'
    );
    markup += svgText(left, FALLBACK_HEIGHT - 12, String((axes.x && axes.x.title) || ""));
    markup += "</svg>";
    return markup;
  }

  /** 载荷 → SVG 兜底（**按图型区分**，不留空壳）。 */
  function fallbackSvgMarkup(payload) {
    switch (kindOf(payload)) {
      case "STACKED_AREA": return fallbackStackedArea(payload);
      case "SCATTER": return fallbackScatter(payload, false);
      case "BUBBLE": return fallbackScatter(payload, true);
      case "HISTOGRAM": return fallbackHistogram(payload);
      case "BOXPLOT": return fallbackBoxplot(payload);
      case "HEATMAP": return fallbackHeatmap(payload);
      case "RADAR": return fallbackRadar(payload);
      case "GAUGE": return fallbackGauge(payload);
      case "WATERFALL": return fallbackWaterfall(payload);
      case "COMBO": return fallbackCombo(payload);
      default: return "";
    }
  }

  // ---------------------------------------------------------------- 页面片段

  function diagnosticsHtml(payload) {
    const items = asArray(payload && payload.diagnostics);
    if (!items.length) return "";
    const rows = items
      .map((item) => {
        const level = String((item && item.level) || "info");
        const message = String((item && item.message) || "");
        return (
          '<div class="wxc7-diagnostic is-' + escapeHtml(level) + '">' + escapeHtml(message) + "</div>"
        );
      })
      .join("");
    return '<div class="wxc7-diagnostics">' + rows + "</div>";
  }

  function noteHtml(payload) {
    const unit = String((payload && payload.unit) || "");
    const parts = [];
    if (unit) parts.push("单位：" + escapeHtml(unit));
    parts.push("数据来源：模拟数据");
    return '<div class="wxc7-note">' + parts.join("　") + "</div>";
  }

  function emptyStateHtml(payload) {
    const kind = kindOf(payload);
    return (
      '<div class="wxc7-empty">这个' +
      escapeHtml(kind || "图表") +
      "还没有数据点。</div>"
    );
  }

  // ---------------------------------------------------------------- 渲染入口

  function scheduleResize(chart, holder) {
    const resize = function () {
      try { chart.resize(); } catch (err) { /* 画布还没量出尺寸 */ }
    };
    if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
      try { window.requestAnimationFrame(resize); } catch (err) { /* 忽略 */ }
    }
    if (typeof setTimeout === "function") {
      // 长报表里画布初始不可见，滚动后才量得出尺寸 —— 延后补一次。
      setTimeout(resize, 80);
    }
    if (typeof window !== "undefined" && typeof window.ResizeObserver === "function") {
      try {
        const observer = new window.ResizeObserver(resize);
        observer.observe(holder);
        observers.push(observer);
      } catch (err) { /* 忽略：观察器不可用 */ }
    }
  }

  /**
   * 渲染一个第七批新图型（按 ``payload.chartKind`` 分派）。
   *
   * @param {HTMLElement} container 画布容器
   * @param {object} region 区域定义（载荷在 ``region.payload``）
   * @param {object} ctx 渲染上下文
   */
  function renderExtendedChart(container, region, ctx) {
    if (!container) return null;
    const payload = payloadOf(region, ctx);
    const kind = kindOf(payload);
    container.innerHTML = "";
    if (!kind) {
      container.innerHTML = emptyStateHtml(payload);
      return null;
    }
    if (!hasData(payload)) {
      container.innerHTML = emptyStateHtml(payload) + diagnosticsHtml(payload);
      return null;
    }

    const themeColor = themeTextColor();
    if (hasEcharts()) {
      try {
        const holder = document.createElement("div");
        holder.className = "wxc7-canvas";
        container.appendChild(holder);
        const chart = window.echarts.init(holder);
        instances.push(chart);
        // 登记给交互模块：点选要拿到**这个区域**的实例，
        // 才能把「点了哪个点」换算成「点了哪个对象」。
        registerChartForInteraction(region, chart);
        const option = optionFor(payload, themeColor);
        if (!option) throw new Error("未知图型：" + kind);
        chart.setOption(option);
        scheduleResize(chart, holder);
        container.insertAdjacentHTML("beforeend", diagnosticsHtml(payload) + noteHtml(payload));
        return chart;
      } catch (err) {
        console.error("[AI Report] 第七批图表初始化失败", err);
        container.innerHTML = "";
      }
    }

    // ECharts 不可用 → 按图型区分的 SVG 兜底。
    container.innerHTML =
      '<div class="wxc7-fallback">' + fallbackSvgMarkup(payload) + "</div>" +
      diagnosticsHtml(payload) + noteHtml(payload);
    return null;
  }

  /**
   * 把实例登记给交互模块。
   *
   * 交互模块没加载时**什么都不做** —— 那不是功能降级。
   */
  function registerChartForInteraction(region, chart) {
    const regionId = String((region && region.regionId) || "");
    if (!regionId || !chart) return;
    chartByRegion.set(regionId, chart);
    try {
      if (
        typeof window !== "undefined" &&
        window.WorkbenchInteractions &&
        typeof window.WorkbenchInteractions.registerChart === "function"
      ) {
        window.WorkbenchInteractions.registerChart(regionId, chart);
      }
    } catch (err) {
      /* 交互模块的问题不能拖垮图表渲染 */
    }
  }

  /** 取某个区域的图表实例（第七批交互模块用）。 */
  function getChart(regionId) {
    return chartByRegion.get(String(regionId || "")) || null;
  }

  /** 销毁本模块创建的图表实例（协调者从既有的 destroyCharts() 调用）。 */
  function destroy() {
    for (const observer of observers.splice(0)) {
      try { observer.disconnect(); } catch (err) { /* 忽略 */ }
    }
    for (const chart of instances.splice(0)) {
      try { chart.dispose(); } catch (err) { /* 忽略：实例可能已经被移除 */ }
    }
    chartByRegion.clear();
  }

  return {
    renderExtendedChart,
    destroy,
    instances,
    getChart,
    // 纯函数（Node 单测直接断言它们）
    optionFor,
    fallbackSvgMarkup,
    hasData,
    emptyStateHtml,
    diagnosticsHtml,
    histogramBuckets,
    boxStats,
    waterfallCumulative,
    gaugePercent,
    gaugePercentText,
    bubbleSymbolSize,
    // 供复用的小工具
    kindOf,
    payloadOf,
    escapeHtml,
  };
});
