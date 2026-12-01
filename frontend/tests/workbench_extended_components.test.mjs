// 第七批四类新组件（地图 / 甘特 / 关系图 / 注册插件）的前端断言。
//
// 运行：node --test frontend/tests/workbench_extended_components.test.mjs
// 不依赖任何第三方包（Node 内置 test runner + node:vm）。
//
// ── 被测的缝 ───────────────────────────────────────────────────
// 被测对象是 **源码原文**（frontend/pages/workbench_extended_components.js），
// 用 node:vm 把整个模块跑在假 DOM + 假 ECharts 上，拿到它真正渲染出来的
// DOM 与交给 ECharts 的 option，再对它们断言 —— 不是把实现抄一份到测试里。
//
// ── 断言口径 ───────────────────────────────────────────────────
//   1. **四个渲染函数存在**：renderMap / renderGantt / renderDiagram /
//      renderPlugin；
//   2. **空态**：没有数据时明确说明（不留空壳）；
//   3. **错误态**：诊断看得见（底图加载失败 / 插件被拒）；
//   4. **地图资产登记项结构合法**；
//   5. **布局登记项结构合法**（且布局**真的算出坐标**）；
//   6. **点中身份稳定**：点位带 objectId，元素上有 data-object-id；
//   7. **换 form 不改身份**：关系图换形式后节点 id 与边不变；
//   8. **底图是真的**：registerMap 收到的就是 fetch 回来的 GeoJSON。
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const MODULE_JS = readFileSync(
  new URL("../pages/workbench_extended_components.js", import.meta.url),
  "utf8"
);

// ---------------------------------------------------------------- 假 DOM

function makeFakeElement(tagName) {
  return {
    tagName: String(tagName).toUpperCase(),
    className: "",
    style: {},
    dataset: {},
    textContent: "",
    children: [],
    parentNode: null,
    firstChild: null,
    attributes: {},
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      child.parentNode = this;
      if (!this.firstChild) this.firstChild = child;
      return child;
    },
    insertBefore(child, ref) {
      const index = this.children.indexOf(ref);
      if (index < 0) this.children.push(child);
      else this.children.splice(index, 0, child);
      child.parentNode = this;
      if (!this.firstChild) this.firstChild = child;
      return child;
    },
    removeChild(child) {
      const index = this.children.indexOf(child);
      if (index >= 0) this.children.splice(index, 1);
      child.parentNode = null;
      return child;
    },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      this[name] = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name)
        ? this.attributes[name]
        : null;
    },
    addEventListener(type, handler) {
      this.listeners[type] = handler;
    },
    dispatchEvent(event) {
      const handler = this.listeners[event && event.type];
      if (handler) handler(event);
      return true;
    },
  };
}

function makeFakeDom() {
  return {
    createElement: (tagName) => makeFakeElement(tagName),
    createElementNS: (_ns, tagName) => makeFakeElement(tagName),
  };
}

function makeFakeEcharts(capture) {
  capture.handlers = {};
  return {
    registerMap(name, geo) {
      capture.registered = { name, geo };
    },
    init(el) {
      capture.el = el;
      return {
        setOption(option) {
          capture.option = option;
        },
        on(type, handler) {
          capture.handlers[type] = handler;
        },
        dispose() {},
      };
    },
  };
}

/** 递归收集 DOM 树。 */
function collect(node, out = []) {
  if (!node) return out;
  out.push(node);
  (node.children || []).forEach((child) => collect(child, out));
  return out;
}

/** 按属性名取值（找不到返回空数组）。 */
function byAttribute(root, name) {
  return collect(root).filter(
    (node) => node.attributes && Object.prototype.hasOwnProperty.call(node.attributes, name)
  );
}

/** 按类名找元素。 */
function byClass(root, className) {
  return collect(root).filter(
    (node) => typeof node.className === "string" && node.className.split(" ").includes(className)
  );
}

// ---------------------------------------------------------------- 加载模块

/** 把源码原文放进 vm 里跑（UMD 工厂：给了 module.exports 就挂在上面）。 */
function loadModule() {
  const sandbox = {
    console: { warn() {}, error() {}, log() {} },
    module: { exports: {} },
    window: {},
    document: makeFakeDom(),
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(MODULE_JS, sandbox);
  const api = sandbox.module.exports;
  assert.ok(api, "模块要导出 API。");
  return { api, sandbox };
}

// ---------------------------------------------------------------- 载荷

/** 地图载荷（POINT）。 */
function pointMapPayload(overrides = {}) {
  return {
    map: {
      mode: "POINT",
      assetRef: "china_provinces",
      assetUrl: "/playground/pages/assets/geo/china-provinces.json",
      mapName: "china_provinces",
      source: "https://geojson.cn/api/china/1.6.3/100000.json",
      crs: "EPSG:4326",
      projection: "GEOGRAPHIC",
      attribution: "边界数据：GeoJSON.CN 中国地图数据集 v1.6.3",
      center: [116.3683244, 39.915085],
      zoom: 4,
      title: "全国机房分布",
      points: [
        {
          id: "pt_bj_ac_01",
          name: "北京机房 精密空调1#",
          longitude: 116.404,
          latitude: 39.915,
          value: 128.6,
          unit: "kWh",
          objectId: "dev-ac-bj-01",
          regionCode: "110000",
        },
        {
          id: "pt_sh_ups_01",
          name: "上海机房 UPS-01",
          longitude: 121.469,
          latitude: 31.224,
          value: 74.2,
          unit: "kWh",
          objectId: "dev-ups-sh-01",
          regionCode: "310000",
        },
      ],
      regions: [],
      diagnostics: [],
      ...overrides,
    },
    dataSource: "simulated",
  };
}

/** 地图载荷（CHOROPLETH）。 */
function choroplethMapPayload() {
  return {
    map: {
      mode: "CHOROPLETH",
      assetRef: "china_provinces",
      assetUrl: "/playground/pages/assets/geo/china-provinces.json",
      mapName: "china_provinces",
      source: "https://geojson.cn/api/china/1.6.3/100000.json",
      crs: "EPSG:4326",
      projection: "GEOGRAPHIC",
      center: [116.3683244, 39.915085],
      zoom: 4,
      title: "各省机房分布",
      regions: [
        { code: "110000", name: "北京", value: 128.6, unit: "kWh" },
        { code: "310000", name: "上海", value: 274.5, unit: "kWh" },
        { code: "230000", name: "黑龙江", value: null, unit: "kWh" },
      ],
      nullRegionCodes: ["230000"],
      diagnostics: [],
    },
    dataSource: "simulated",
  };
}

/** 甘特载荷。 */
function ganttPayload() {
  return {
    gantt: {
      tasks: [
        {
          id: "t1",
          name: "现场勘察",
          start: "2026-11-11T09:00:00+08:00",
          end: "2026-11-13T18:00:00+08:00",
          progress: 1,
          dependencies: [],
        },
        {
          id: "t2",
          name: "设备进场",
          start: "2026-11-13T09:00:00+08:00",
          end: "2026-11-15T18:00:00+08:00",
          progress: 0.8,
          dependencies: ["t1"],
        },
        {
          id: "t3",
          name: "联调验收",
          start: "2026-11-15T09:00:00+08:00",
          end: "2026-11-16T12:00:00+08:00",
          progress: 0.2,
          dependencies: ["t2"],
        },
      ],
      timezone: "Asia/Shanghai",
      unit: "DAY",
      diagnostics: [],
    },
    dataSource: "simulated",
  };
}

/** 关系图载荷。 */
function diagramPayload(overrides = {}) {
  return {
    diagram: {
      form: "FLOW",
      layout: "flow_directed",
      layoutLabel: "有向分层流程",
      layoutParams: {
        algorithm: "LONGEST_PATH",
        direction: "LEFT_RIGHT",
        layerGap: 150,
        nodeGap: 80,
      },
      nodes: [
        { id: "n_grid", label: "市电进线", kind: "SYSTEM", group: "供配电" },
        { id: "n_ups", label: "UPS 主机", kind: "DEVICE", group: "供配电" },
        { id: "n_battery", label: "电池组", kind: "DEVICE", group: "供配电" },
        { id: "n_room", label: "机房A", kind: "ZONE", group: "末端" },
      ],
      edges: [
        { from: "n_grid", to: "n_ups", label: "供电", direction: "FORWARD" },
        { from: "n_battery", to: "n_ups", label: "回馈", direction: "BACKWARD" },
        { from: "n_ups", to: "n_room", label: "配电", direction: "FORWARD" },
      ],
      diagnostics: [],
      ...overrides,
    },
    dataSource: "simulated",
  };
}

/** 插件载荷。 */
function pluginPayload(overrides = {}) {
  return {
    plugin: {
      pluginRef: "extended_metric_panel",
      version: "1.0.0",
      config: { title: "机房能效面板", subtitle: "本周", unit: "kWh" },
      title: "机房能效面板",
      subtitle: "本周",
      unit: "kWh",
      body: {
        kind: "METRIC_PANEL",
        metrics: [
          { label: "PUE", value: 1.42, display: "1.42", unit: "" },
          { label: "制冷负载", value: 68.5, display: "68.5", unit: "%" },
        ],
        caption: "示意数据。",
      },
      schema: { type: "object", additionalProperties: false, properties: {} },
      valid: true,
      diagnostics: [],
      ...overrides,
    },
    dataSource: "simulated",
  };
}

// ---------------------------------------------------------------- 断言

test("四个渲染函数都在", () => {
  const { api } = loadModule();
  assert.equal(typeof api.renderMap, "function");
  assert.equal(typeof api.renderGantt, "function");
  assert.equal(typeof api.renderDiagram, "function");
  assert.equal(typeof api.renderPlugin, "function");
});

test("地图资产登记项结构合法", () => {
  const { api } = loadModule();
  const assets = api.MAP_ASSETS;
  assert.ok(assets && Object.keys(assets).length >= 1);
  for (const [ref, entry] of Object.entries(assets)) {
    assert.equal(entry.assetRef, ref);
    assert.ok(entry.label, `${ref} 缺中文名`);
    assert.ok(entry.url.startsWith("/"), `${ref} 的底图地址必须是静态挂载点下的路径`);
    assert.ok(entry.url.endsWith(".json"), `${ref} 的底图必须是 GeoJSON 文件`);
    assert.equal(entry.crs, "EPSG:4326");
    assert.equal(entry.projection, "GEOGRAPHIC");
    assert.ok(entry.source.startsWith("http"), `${ref} 缺来源 URL`);
    assert.ok(entry.attribution, `${ref} 缺来源说明`);
    assert.ok(entry.license, `${ref} 缺授权说明`);
    assert.equal(entry.regionCodeField, "code");
    assert.equal(entry.regionNameField, "name");
  }
});

test("布局登记项结构合法，且布局真的算出坐标", () => {
  const { api } = loadModule();
  const layouts = api.DIAGRAM_LAYOUTS;
  assert.ok(Object.keys(layouts).length >= 3);
  for (const [id, entry] of Object.entries(layouts)) {
    assert.equal(entry.layoutId, id);
    assert.ok(entry.label, `${id} 缺中文名`);
    assert.ok(entry.algorithm, `${id} 缺布局算法`);
    assert.ok(entry.direction, `${id} 缺方向`);
    assert.ok(entry.layerGap > 0 && entry.nodeGap > 0);
  }

  const nodes = diagramPayload().diagram.nodes;
  const edges = diagramPayload().diagram.edges;
  const flow = api.computeLayout("flow_directed", nodes, edges);
  const topology = api.computeLayout("topology_layered", nodes, edges);
  const grouped = api.computeLayout("process_grouped", nodes, edges);
  // **三个布局真的算出不同的坐标**（注册了却不生效的不算登记）。
  assert.notDeepEqual(
    flow.nodes.map((item) => [item.x, item.y]),
    topology.nodes.map((item) => [item.x, item.y])
  );
  assert.notDeepEqual(
    flow.nodes.map((item) => [item.x, item.y]),
    grouped.nodes.map((item) => [item.x, item.y])
  );
  // 节点身份在任何布局下都不变。
  assert.deepEqual(
    flow.nodes.map((item) => item.id),
    topology.nodes.map((item) => item.id)
  );
  assert.ok(flow.width > 0 && flow.height > 0);
});

test("缺数据时给出空态（不留空壳）", async () => {
  const { api, sandbox } = loadModule();
  const dom = sandbox.document;
  const container = dom.createElement("div");

  await api.renderMap(container, { payload: { map: { mode: "POINT", points: [] } } }, {});
  assert.equal(byAttribute(container, "data-wxc7-empty").length, 1);

  const ganttContainer = dom.createElement("div");
  api.renderGantt(ganttContainer, { payload: { gantt: { tasks: [] } } }, {});
  assert.equal(byAttribute(ganttContainer, "data-wxc7-empty").length, 1);

  const diagramContainer = dom.createElement("div");
  api.renderDiagram(diagramContainer, { payload: { diagram: { nodes: [], edges: [] } } }, {});
  assert.equal(byAttribute(diagramContainer, "data-wxc7-empty").length, 1);
});

test("底图加载失败：明确诊断 + alt 说明，且不拖垮整份报表", async () => {
  const { api, sandbox } = loadModule();
  const capture = {};
  sandbox.window.fetch = () => Promise.reject(new Error("HTTP 404"));
  sandbox.window.echarts = makeFakeEcharts(capture);
  const container = sandbox.document.createElement("div");

  await api.renderMap(container, { payload: pointMapPayload() }, {});

  const errors = byAttribute(container, "data-wxc7-error");
  assert.equal(errors.length, 1, "底图加载失败要有明确诊断。");
  assert.ok(errors[0].textContent.includes("地理底图"));
  assert.ok(errors[0].textContent.includes("EPSG:4326"), "诊断里要说明坐标系。");
  // **数据仍然看得见**（不拖垮整份报表）。
  const points = byAttribute(container, "data-object-id");
  assert.equal(points.length, 2);
  assert.equal(points[0].getAttribute("data-object-id"), "dev-ac-bj-01");
});

test("底图是真的：registerMap 收到的是 fetch 回来的 GeoJSON", async () => {
  const { api, sandbox } = loadModule();
  const capture = {};
  const geojson = {
    type: "FeatureCollection",
    features: [
      {
        type: "Feature",
        properties: { name: "北京", fullname: "北京市", code: "110000" },
        geometry: { type: "Polygon", coordinates: [[[116, 39], [117, 39], [117, 40], [116, 40]]] },
      },
    ],
  };
  sandbox.window.fetch = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(geojson) });
  sandbox.window.echarts = makeFakeEcharts(capture);
  const container = sandbox.document.createElement("div");

  await api.renderMap(container, { payload: pointMapPayload() }, {});

  assert.ok(capture.registered, "底图必须真的注册进 ECharts。");
  assert.equal(capture.registered.name, "china_provinces");
  assert.deepEqual(capture.registered.geo, geojson);
  assert.ok(capture.option, "必须真的建图。");
  assert.equal(capture.option.series[0].type, "effectScatter");
  assert.equal(capture.option.series[0].coordinateSystem, "geo");
  // 点位带稳定身份 —— 缩放悬停后点到的还是它。
  assert.equal(capture.option.series[0].data[0].objectId, "dev-ac-bj-01");
  // 数组是在 vm 里造的（原型不同），逐项比。
  assert.deepEqual(
    Array.from(capture.option.series[0].data[0].value),
    [116.404, 39.915, 128.6]
  );
});

test("点中点位带出稳定身份（objectId）", async () => {
  const { api, sandbox } = loadModule();
  const capture = {};
  const geojson = { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: {} }] };
  sandbox.window.fetch = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(geojson) });
  sandbox.window.echarts = makeFakeEcharts(capture);
  const container = sandbox.document.createElement("div");
  const selected = [];
  const ctx = { onObjectSelect: (objectId) => selected.push(objectId) };

  await api.renderMap(container, { payload: pointMapPayload() }, ctx);
  assert.ok(capture.handlers.click, "地图必须接住点选。");
  capture.handlers.click({ data: capture.option.series[0].data[1] });

  assert.deepEqual(selected, ["dev-ups-sh-01"]);
  assert.equal(
    container.getAttribute("data-last-object-id"),
    "dev-ups-sh-01",
    "元素上要带稳定身份键。"
  );
});

test("分区着色：色阶不含空值色，缺失区域有明确的空值样式", async () => {
  const { api, sandbox } = loadModule();
  const capture = {};
  const geojson = { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: {} }] };
  sandbox.window.fetch = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(geojson) });
  sandbox.window.echarts = makeFakeEcharts(capture);
  const container = sandbox.document.createElement("div");

  await api.renderMap(container, { payload: choroplethMapPayload() }, {});

  const series = capture.option.series[0];
  assert.equal(series.type, "map");
  assert.equal(series.itemStyle.areaColor, api.NO_DATA_COLOR, "空值样式是明确的浅灰。");
  // **空值色不在色阶里** —— 不是最低色。
  assert.ok(!capture.option.visualMap.inRange.color.includes(api.NO_DATA_COLOR));
  assert.equal(series.data.length, 3);
  assert.equal(series.data[2].value, null, "缺失是 null，不是 0。");
  assert.equal(series.data[2].code, "230000");
  // 页面上的元素带稳定的行政区代码键。
  const codes = byAttribute(container, "data-region-code").map((node) => node.getAttribute("data-region-code"));
  assert.ok(codes.includes("230000"));
  // 缺失区域在列表里被标成 NULL。
  const nullItems = byAttribute(container, "data-value-state").filter(
    (node) => node.getAttribute("data-value-state") === "NULL"
  );
  assert.equal(nullItems.length, 1);
});

test("甘特：横向时间条、进度、依赖箭头", () => {
  const { api, sandbox } = loadModule();
  const container = sandbox.document.createElement("div");
  api.renderGantt(container, { payload: ganttPayload() }, {});

  const bars = byAttribute(container, "data-wxc7-gantt-bar");
  assert.equal(bars.length, 3);
  assert.ok(bars[0].style.left.endsWith("%"), "时间条要按百分比定位。");
  assert.ok(bars[0].style.width.endsWith("%"));
  const progress = byAttribute(container, "data-wxc7-gantt-progress");
  assert.equal(progress[1].style.width, "80%", "进度条要按 progress 画。");
  // 悬停能看到实际起止与时区。
  assert.ok(bars[0].getAttribute("title").includes("2026-11-11T09:00:00+08:00"));
  assert.ok(bars[0].getAttribute("title").includes("Asia/Shanghai"));
  assert.equal(bars[0].getAttribute("data-timezone"), "Asia/Shanghai");
  // 依赖箭头（两条依赖）。
  const arrows = byAttribute(container, "data-wxc7-dependency");
  assert.equal(arrows.length, 2);
  assert.ok(arrows[0].getAttribute("data-wxc7-dependency").includes("→"));
});

test("关系图：节点 id 唯一、边有方向；换 form 身份不变", () => {
  const { api, sandbox } = loadModule();
  const container = sandbox.document.createElement("div");
  api.renderDiagram(container, { payload: diagramPayload() }, {});

  const nodes = byAttribute(container, "data-wxc7-node");
  const ids = nodes.map((node) => node.getAttribute("data-wxc7-node"));
  assert.equal(ids.length, 4);
  assert.equal(new Set(ids).size, ids.length, "节点 id 必须唯一。");

  const edges = byAttribute(container, "data-wxc7-edge");
  assert.equal(edges.length, 3);
  const backward = edges.filter((edge) => edge.getAttribute("data-direction") === "BACKWARD");
  assert.equal(backward.length, 1, "反向边的方向要保留。");

  // 换形式：节点 id 与边不变。
  const other = sandbox.document.createElement("div");
  api.renderDiagram(other, { payload: diagramPayload({ form: "TOPOLOGY" }) }, {});
  const otherIds = byAttribute(other, "data-wxc7-node").map((node) => node.getAttribute("data-wxc7-node"));
  assert.deepEqual(otherIds, ids);
  const otherEdges = byAttribute(other, "data-wxc7-edge").map((edge) => edge.getAttribute("data-wxc7-edge"));
  assert.deepEqual(otherEdges, edges.map((edge) => edge.getAttribute("data-wxc7-edge")));
});

test("关系图：没有登记的布局退回已登记的默认布局", () => {
  const { api, sandbox } = loadModule();
  const container = sandbox.document.createElement("div");
  api.renderDiagram(container, { payload: diagramPayload({ layout: "no_such_layout" }) }, {});
  const root = byAttribute(container, "data-wxc7-diagram")[0];
  assert.equal(root.getAttribute("data-layout"), api.DEFAULT_LAYOUT_ID);
});

test("插件：按登记插件与参数画受控内容（标题真的生效）", () => {
  const { api, sandbox } = loadModule();
  const container = sandbox.document.createElement("div");
  api.renderPlugin(container, { payload: pluginPayload() }, {});

  const title = byAttribute(container, "data-wxc7-plugin-title")[0];
  assert.equal(title.textContent, "机房能效面板");
  const root = byAttribute(container, "data-wxc7-plugin")[0];
  assert.equal(root.getAttribute("data-plugin-ref"), "extended_metric_panel");
  assert.equal(root.getAttribute("data-plugin-version"), "1.0.0");
  const metrics = byAttribute(container, "data-wxc7-plugin-metric");
  assert.equal(metrics.length, 2);
});

test("插件被拒时给出错误态（不静默）", () => {
  const { api, sandbox } = loadModule();
  const container = sandbox.document.createElement("div");
  api.renderPlugin(
    container,
    {
      payload: pluginPayload({
        valid: false,
        diagnostics: [{ code: "PLUGIN_VERSION_UNKNOWN", message: "版本 9.9.9 没有登记。" }],
      }),
    },
    {}
  );
  const errors = byAttribute(container, "data-wxc7-error");
  assert.equal(errors.length, 1);
  assert.ok(errors[0].textContent.includes("9.9.9"));
});
