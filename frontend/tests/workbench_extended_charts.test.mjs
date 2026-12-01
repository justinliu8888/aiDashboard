// 第七批 · T1：十种新增图型的前端渲染模块（workbench_extended_charts.js）。
//
// 运行：node --test frontend/tests/workbench_extended_charts.test.mjs
// 不依赖任何第三方包（Node 内置 test runner）。
//
// ── 断言口径 ───────────────────────────────────────────────────────
// 1) **十种图型各有各的渲染分支**：逐个图型断言它交给 ECharts 的
//    ``series.type`` —— 散点必须是 scatter、气泡必须是 scatter（且大小
//    随**第三个**通道变化）、直方必须是 bar（类目是桶边界）、
//    箱线必须是 custom、热力必须是 heatmap（带 visualMap）、
//    雷达必须是 radar、仪表必须是 gauge、瀑布必须是 bar（带透明占位）、
//    组合必须是 bar + line（**两个 yAxis**）、堆叠面积必须是 line
//    （带 areaStyle + stack:"total"）。**不许退回折线/普通柱图占位**。
// 2) **缺数据时的空态**：没有数据点就出空态，不画空壳。
// 3) **纯函数**：等宽分桶 / 五数概括 / 瀑布累计 / 仪表百分比的果正确。
//
// Node 里**没有 ECharts**：渲染分支靠 ``optionFor`` 直接断言（它就是
// 真正交给 ECharts 的那份 option），SVG 兜底靠 ``fallbackSvgMarkup``。
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const charts = require("../pages/workbench_extended_charts.js");

// ---------------------------------------------------------------- 载荷样本

const SCATTER_PAYLOAD = {
  chartKind: "SCATTER",
  points: [
    { x: 21.5, y: 320.4, label: "CRAC-01 空调", objectId: "crac_01" },
    { x: 25.1, y: 210.8, label: "CRAC-02 空调", objectId: "crac_02" },
    { x: 28.6, y: 111.4, label: "UPS-01 不间断", objectId: "ups_01" },
  ],
  xField: "temperatureC",
  yField: "energyKwh",
  xAxisTitle: "温度（°C）",
  yAxisTitle: "耗电量（kWh）",
  unit: "kWh",
  dataSource: "simulated",
};

const BUBBLE_PAYLOAD = {
  chartKind: "BUBBLE",
  points: [
    { x: 21.5, y: 320.4, size: 4, label: "A", objectId: "a" },
    { x: 25.1, y: 210.8, size: 12, label: "B", objectId: "b" },
    { x: 28.6, y: 111.4, size: 23, label: "C", objectId: "c" },
  ],
  xField: "temperatureC",
  yField: "energyKwh",
  sizeField: "runtimeHours",
  xAxisTitle: "温度（°C）",
  yAxisTitle: "耗电量（kWh）",
  sizeAxisTitle: "运行时长（h）",
  unit: "kWh",
  dataSource: "simulated",
};

const HISTOGRAM_PAYLOAD = {
  chartKind: "HISTOGRAM",
  buckets: [
    { index: 0, lower: 0, upper: 10, label: "0–10", count: 3 },
    { index: 1, lower: 10, upper: 20, label: "10–20", count: 7 },
    { index: 2, lower: 20, upper: 30, label: "20–30", count: 2 },
  ],
  total: 12,
  unit: "kWh",
  valueField: "energyKwh",
  dataSource: "simulated",
};

const BOXPLOT_PAYLOAD = {
  chartKind: "BOXPLOT",
  boxes: [
    {
      category: "CRAC-01 空调",
      label: "CRAC-01 空调",
      min: 10, q1: 20, median: 30, q3: 40, max: 50,
      lowerWhisker: 10, upperWhisker: 50,
      outliers: [62],
      count: 8,
    },
  ],
  categories: ["CRAC-01 空调"],
  unit: "kWh",
  valueField: "energyKwh",
  dataSource: "simulated",
};

const HEATMAP_PAYLOAD = {
  chartKind: "HEATMAP",
  cells: [
    { x: 0, y: 0, value: 12.5, xLabel: "00-06", yLabel: "CRAC-01 空调" },
    { x: 1, y: 0, value: null, xLabel: "06-12", yLabel: "CRAC-01 空调" },
    { x: 0, y: 1, value: 8.5, xLabel: "00-06", yLabel: "CRAC-02 空调" },
  ],
  xLabels: ["00-06", "06-12"],
  yLabels: ["CRAC-01 空调", "CRAC-02 空调"],
  minimum: 8.5,
  maximum: 12.5,
  unit: "kWh",
  dataSource: "simulated",
};

const RADAR_PAYLOAD = {
  chartKind: "RADAR",
  indicators: [
    { name: "耗电量（kWh）", min: 0, max: 400 },
    { name: "在线率（%）", min: 0, max: 1 },
  ],
  series: [{ name: "CRAC-01 空调", values: [320.4, 0.86] }],
  unit: "kWh",
  dataSource: "simulated",
};

const GAUGE_PAYLOAD = {
  chartKind: "GAUGE",
  value: 0.85,
  minimum: 0,
  maximum: 1,
  unit: "%",
  percentDisplay: true,
  label: "在线率",
  dataSource: "simulated",
};

const WATERFALL_PAYLOAD = {
  chartKind: "WATERFALL",
  steps: [
    { label: "00:00", role: "START", value: 60, cumulative: 60 },
    { label: "01:00", role: "CHANGE", value: 72.5, cumulative: 132.5 },
    { label: "02:00", role: "CHANGE", value: -12.5, cumulative: 120 },
    { label: "合计", role: "TOTAL", value: 120, cumulative: 120 },
  ],
  startValue: 60,
  endValue: 120,
  unit: "kWh",
  dataSource: "simulated",
};

const COMBO_PAYLOAD = {
  chartKind: "COMBO",
  categories: ["00:00", "01:00", "02:00"],
  barSeries: [
    { name: "耗电量（kWh）", values: [60, 72.5, 55], unit: "kWh", axisIndex: 0 },
  ],
  lineSeries: [
    { name: "在线率（%）", values: [0.82, 0.86, 0.79], unit: "%", axisIndex: 1 },
  ],
  axes: {
    x: { title: "时间", type: "category" },
    y0: { title: "耗电量（kWh）", type: "value", unit: "kWh" },
    y1: { title: "在线率（%）", type: "value", unit: "%" },
  },
  dataSource: "simulated",
};

const STACKED_AREA_PAYLOAD = {
  chartKind: "STACKED_AREA",
  grain: "HOUR",
  xLabels: ["00:00", "01:00", "02:00"],
  yValues: [120, 185, 240],
  series: [
    { metricKey: "energyKwh", label: "耗电量", unit: "kWh", yValues: [60, 72.5, 55] },
    { metricKey: "powerKw", label: "功率", unit: "kW", yValues: [60, 112.5, 185] },
  ],
  unit: "kWh",
  axes: { x: { title: "时间" }, y: { title: "耗电量（kWh）" } },
  legend: true,
  seriesColors: {},
  tooltipFields: [],
  dataSource: "simulated",
};

const ALL_PAYLOADS = {
  STACKED_AREA: STACKED_AREA_PAYLOAD,
  SCATTER: SCATTER_PAYLOAD,
  BUBBLE: BUBBLE_PAYLOAD,
  HISTOGRAM: HISTOGRAM_PAYLOAD,
  BOXPLOT: BOXPLOT_PAYLOAD,
  HEATMAP: HEATMAP_PAYLOAD,
  RADAR: RADAR_PAYLOAD,
  GAUGE: GAUGE_PAYLOAD,
  WATERFALL: WATERFALL_PAYLOAD,
  COMBO: COMBO_PAYLOAD,
};

// ---------------------------------------------------------------- 一、渲染分支

test("十种图型都认得（optionFor 不返回空）", () => {
  for (const [kind, payload] of Object.entries(ALL_PAYLOADS)) {
    const option = charts.optionFor(payload, "");
    assert.ok(option, kind + " 应该有对应的渲染分支");
    assert.ok(Array.isArray(option.series) && option.series.length, kind + " 必须有系列");
  }
});

test("堆叠面积：line + areaStyle + stack=total（不是普通折线）", () => {
  const option = charts.optionFor(STACKED_AREA_PAYLOAD, "");
  assert.equal(option.series.length, 2);
  for (const series of option.series) {
    assert.equal(series.type, "line");
    assert.equal(series.stack, "total");
    assert.ok(series.areaStyle, "堆叠面积必须有 areaStyle");
  }
  assert.deepEqual(option.series.map((s) => s.data), [[60, 72.5, 55], [60, 112.5, 185]]);
});

test("散点：series.type = scatter", () => {
  const option = charts.optionFor(SCATTER_PAYLOAD, "");
  assert.equal(option.series.length, 1);
  assert.equal(option.series[0].type, "scatter");
  assert.equal(option.series[0].data.length, 3);
  assert.equal(option.xAxis.type, "value");
  assert.equal(option.yAxis.type, "value");
});

test("气泡：scatter 且大小真的随第三个通道变化", () => {
  const option = charts.optionFor(BUBBLE_PAYLOAD, "");
  assert.equal(option.series[0].type, "scatter");
  const symbolSize = option.series[0].symbolSize;
  assert.equal(typeof symbolSize, "function", "气泡大小必须是按通道计算的函数");
  const small = symbolSize([21.5, 320.4, 4]);
  const middle = symbolSize([25.1, 210.8, 12]);
  const large = symbolSize([28.6, 111.4, 23]);
  assert.ok(small < middle && middle < large, `气泡大小必须随第三通道变化：${small}/${middle}/${large}`);
  assert.ok(large > small + 5, "大小差异要看得出来");
});

test("直方：bar，类目是桶边界，柱宽=桶宽", () => {
  const option = charts.optionFor(HISTOGRAM_PAYLOAD, "");
  assert.equal(option.series[0].type, "bar");
  assert.deepEqual(option.xAxis.data, ["0–10", "10–20", "20–30"]);
  assert.deepEqual(option.series[0].data, [3, 7, 2]);
  assert.equal(option.series[0].barCategoryGap, "0%", "一根柱必须正好是一个桶");
});

test("箱线：custom（画下须/箱体/中位数/上须/离群点）", () => {
  const option = charts.optionFor(BOXPLOT_PAYLOAD, "");
  assert.equal(option.series[0].type, "custom");
  assert.equal(typeof option.series[0].renderItem, "function");
  assert.deepEqual(option.xAxis.data, ["CRAC-01 空调"]);
});

test("箱线：五数位置必须正确（renderItem 用 q1/q3/中位数定位）", () => {
  const option = charts.optionFor(BOXPLOT_PAYLOAD, "");
  const renderItem = option.series[0].renderItem;
  // 假 api：coord 把数值线性映射成 y 坐标（值越大 y 越小）。
  const api = {
    value: (index) => [0, 10, 20, 30, 40, 50][index],
    size: () => [40, 0],
    coord: (pair) => [100, 200 - pair[1]],
  };
  const group = renderItem({}, api);
  const children = group.children;
  const rect = children.find((child) => child.type === "rect");
  assert.ok(rect, "必须有箱体");
  // 箱体从 Q3（40）到 Q1（20）：上沿 y=160，下沿 y=180。
  assert.equal(rect.shape.y, 160);
  assert.equal(rect.shape.height, 20);
  // 中位数（30）在 y=170。
  const median = children.find(
    (child) => child.type === "line" && child.style && child.style.lineWidth === 2
  );
  assert.ok(median, "必须有中位数线");
  assert.equal(median.shape.y1, 170);
  // 离群点单独画成圆点。
  const circles = children.filter((child) => child.type === "circle");
  assert.equal(circles.length, 1, "离群点必须单独画出来");
});

test("热力：heatmap + visualMap，缺失格不涂成 0", () => {
  const option = charts.optionFor(HEATMAP_PAYLOAD, "");
  assert.equal(option.series[0].type, "heatmap");
  assert.ok(option.visualMap, "热力图必须有 visualMap");
  // 缺失格（value=null）**不在**数值系列里，而是单独归类。
  const present = option.series[0].data;
  assert.equal(present.length, 2);
  assert.ok(present.every((item) => Number.isFinite(item[2])));
  const missing = option.series[1].data;
  assert.equal(missing.length, 1, "缺失格必须单独归类");
  assert.equal(missing[0][2], undefined, "缺失格不能带数值（不是 0）");
  // 缺失格自己画成灰色格子（ECharts 5.4 没有 visualMap.nullColor）。
  assert.equal(option.series[1].type, "custom");
  const rect = option.series[1].renderItem({}, {
    value: (index) => [0, 0][index],
    coord: () => [100, 100],
    size: () => [30, 20],
  });
  assert.equal(rect.type, "rect");
  assert.equal(rect.style.fill, "#e2e8f0", "缺失格是灰色，不是色阶上的 0");
  assert.equal(rect.shape.width, 28);
  assert.equal(rect.shape.height, 18);
});

test("雷达：radar + radar.indicator，系列长度等于指标数", () => {
  const option = charts.optionFor(RADAR_PAYLOAD, "");
  assert.equal(option.series[0].type, "radar");
  assert.equal(option.radar.indicator.length, 2);
  assert.equal(option.radar.indicator[0].max, 400);
  assert.equal(option.series[0].data[0].value.length, option.radar.indicator.length);
});

test("仪表：gauge，0.85 显示 85%", () => {
  const option = charts.optionFor(GAUGE_PAYLOAD, "");
  assert.equal(option.series[0].type, "gauge");
  assert.equal(option.series[0].min, 0);
  assert.equal(option.series[0].max, 1);
  const detail = option.series[0].detail.formatter;
  assert.equal(typeof detail, "function");
  assert.equal(detail(), "85%");
});

test("瀑布：bar + 透明占位堆叠，增减与总计位置正确", () => {
  const option = charts.optionFor(WATERFALL_PAYLOAD, "");
  assert.equal(option.series.length, 2);
  assert.ok(option.series.every((series) => series.type === "bar"));
  assert.equal(option.series[0].name, "占位");
  assert.equal(option.series[0].itemStyle.opacity, 0, "占位必须透明");
  assert.equal(option.series[1].stack, option.series[0].stack, "两组必须堆在一起");
  // 占位底：START 从 0 起；正数从原累计起；负数从下降后的累计起；总计从 0 起。
  assert.deepEqual(option.series[0].data, [0, 60, 120, 0]);
  // 柱高：|value|。
  assert.deepEqual(option.series[1].data.map((item) => item.value), [60, 72.5, 12.5, 120]);
  // 总计柱：底为 0、高为期末值。
  assert.equal(option.series[0].data[3], 0);
  assert.equal(option.series[1].data[3].value, 120);
});

test("组合：bar + line + 两个 yAxis（kWh 与 %）", () => {
  const option = charts.optionFor(COMBO_PAYLOAD, "");
  assert.equal(option.series[0].type, "bar");
  assert.equal(option.series[1].type, "line");
  assert.equal(option.series[0].yAxisIndex, 0);
  assert.equal(option.series[1].yAxisIndex, 1);
  assert.equal(option.yAxis.length, 2, "组合图必须有两条纵轴");
  assert.ok(option.yAxis[0].name.includes("kWh"));
  assert.ok(option.yAxis[1].name.includes("%"));
  assert.notEqual(option.yAxis[0].name, option.yAxis[1].name);
});

test("十种图型互不串（每种有自己的 series.type 组合）", () => {
  const signatures = Object.entries(ALL_PAYLOADS).map(([kind, payload]) => {
    const option = charts.optionFor(payload, "");
    return kind + ":" + option.series.map((s) => s.type).join("+");
  });
  assert.equal(new Set(signatures).size, signatures.length, "图型的渲染分支不能重样");
});

// ---------------------------------------------------------------- 二、空态

test("缺数据：空态（不画空壳）", () => {
  const container = { innerHTML: "" };
  charts.renderExtendedChart(container, { payload: { chartKind: "SCATTER" } }, {});
  assert.ok(container.innerHTML.includes("wxc7-empty"), "没有数据时要出空态");
  assert.ok(!container.innerHTML.includes("<svg"), "没有数据时不许画兜底图");
});

test("缺数据：每种图型都判得出「没有数据」", () => {
  for (const kind of Object.keys(ALL_PAYLOADS)) {
    assert.equal(charts.hasData({ chartKind: kind }), false, kind + " 的空载荷必须判为无数据");
  }
});

test("有数据：hasData 为真", () => {
  for (const [kind, payload] of Object.entries(ALL_PAYLOADS)) {
    assert.equal(charts.hasData(payload), true, kind + " 必须判为有数据");
  }
});

test("SVG 兜底：按图型区分，不是同一张壳", () => {
  const marks = {
    STACKED_AREA: "<polygon",
    SCATTER: "wxc7-fallback-point",
    BUBBLE: "wxc7-fallback-point",
    HISTOGRAM: "wxc7-fallback-bucket",
    BOXPLOT: "wxc7-fallback-box",
    HEATMAP: "wxc7-fallback-cell",
    RADAR: "wxc7-fallback-radar",
    GAUGE: "<path",
    WATERFALL: "wxc7-fallback-step",
    COMBO: "wxc7-fallback-bar",
  };
  const seen = [];
  for (const [kind, payload] of Object.entries(ALL_PAYLOADS)) {
    const markup = charts.fallbackSvgMarkup(payload);
    assert.ok(markup.startsWith("<svg"), kind + " 的兜底必须是 SVG");
    assert.ok(markup.includes(marks[kind]), kind + " 的兜底必须画自己的图形");
    seen.push(markup);
  }
  assert.equal(new Set(seen).size, seen.length, "兜底不能十种图型一个样");
});

test("ECharts 不可用时走 SVG 兜底（不留空壳）", () => {
  const container = { innerHTML: "" };
  charts.renderExtendedChart(container, { payload: SCATTER_PAYLOAD }, {});
  assert.ok(container.innerHTML.includes("<svg"), "没有 ECharts 时要出 SVG 兜底");
  assert.ok(container.innerHTML.includes("wxc7-fallback-point"), "散点的兜底要画点");
  assert.ok(container.innerHTML.includes("数据来源：模拟数据"), "兜底也要说清楚数据来源");
});

test("诊断条：通道问题会显示出来", () => {
  const container = { innerHTML: "" };
  const payload = {
    chartKind: "SCATTER",
    points: SCATTER_PAYLOAD.points,
    diagnostics: [{ level: "warning", message: "通道 Y 绑定的字段没有登记" }],
  };
  charts.renderExtendedChart(container, { payload }, {});
  assert.ok(container.innerHTML.includes("wxc7-diagnostics"));
  assert.ok(container.innerHTML.includes("通道 Y 绑定的字段没有登记"));
});

// ---------------------------------------------------------------- 三、纯函数

test("纯函数 · histogramBuckets：等宽、首尾相接、计数正确", () => {
  const buckets = charts.histogramBuckets([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  assert.ok(buckets.length >= 3);
  const widths = buckets.map((bucket) => Math.round((bucket.upper - bucket.lower) * 1e6) / 1e6);
  assert.equal(new Set(widths).size, 1, "桶宽必须一致：" + widths.join(","));
  for (let index = 1; index < buckets.length; index += 1) {
    assert.equal(buckets[index - 1].upper, buckets[index].lower, "桶必须首尾相接");
  }
  const total = buckets.reduce((sum, bucket) => sum + bucket.count, 0);
  assert.equal(total, 10);
});

test("纯函数 · histogramBuckets：空输入不炸", () => {
  assert.deepEqual(charts.histogramBuckets([]), []);
});

test("纯函数 · boxStats：五数有序、须盖住极值、离群点单列", () => {
  const stats = charts.boxStats([1, 2, 3, 4, 5, 6, 7, 8, 9, 100]);
  assert.ok(stats.min <= stats.q1, "min<=q1");
  assert.ok(stats.q1 <= stats.median, "q1<=median");
  assert.ok(stats.median <= stats.q3, "median<=q3");
  assert.ok(stats.q3 <= stats.max, "q3<=max");
  assert.ok(stats.lowerWhisker <= stats.min, "下须不能越界");
  assert.ok(stats.upperWhisker >= stats.max, "上须不能越界");
  assert.equal(stats.count, 10);
  assert.deepEqual(stats.outliers, [100], "离群点必须单列");
});

test("纯函数 · boxStats：空输入不炸", () => {
  const stats = charts.boxStats([]);
  assert.equal(stats.count, 0);
  assert.deepEqual(stats.outliers, []);
});

test("纯函数 · waterfallCumulative：累计自洽且 TOTAL 不重复累计", () => {
  const cumulative = charts.waterfallCumulative(WATERFALL_PAYLOAD.steps);
  assert.deepEqual(cumulative, [60, 132.5, 120, 120]);
  // TOTAL 不参与累计：最后一项等于前一项。
  assert.equal(cumulative[3], cumulative[2]);
});

test("纯函数 · gaugePercent：0.85 → 85%", () => {
  assert.equal(charts.gaugePercent(0.85, 0, 1), 0.85);
  assert.equal(charts.gaugePercentText(0.85, 0, 1), "85%");
  assert.equal(charts.gaugePercentText(1, 0, 1), "100%");
  assert.equal(charts.gaugePercentText(50, 0, 200), "25%");
});

test("纯函数 · gaugePercent：上下界相等时返回 0（不炸）", () => {
  assert.equal(charts.gaugePercent(5, 5, 5), 0);
});

test("纯函数 · bubbleSymbolSize：大小随第三通道单调变化", () => {
  const mapper = charts.bubbleSymbolSize([1, 5, 9]);
  const sizes = [mapper([0, 0, 1]), mapper([0, 0, 5]), mapper([0, 0, 9])];
  assert.ok(sizes[0] < sizes[1] && sizes[1] < sizes[2], "大小必须随通道单调变化");
});
