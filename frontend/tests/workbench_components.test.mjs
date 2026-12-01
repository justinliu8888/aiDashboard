// 第四批八类组件的前端渲染行为测试。
//
// 运行：node --test frontend/tests/workbench_components.test.mjs
// 不依赖任何第三方包（Node 内置 test runner + 手写 DOM 桩）。
//
// ── 被测的缝（seam）─────────────────────────────────────────────
// 1. WorkbenchComponents（frontend/pages/workbench_components.js）：
//    八类组件各自的渲染函数。**只画**，不取数、不改会话。
// 2. WorkbenchPresentation（frontend/pages/workbench_presentation.js）：
//    重复区的分组渲染（组内子模板按组换载荷）、长度读法（minHeight）。
//
// ── 这个文件钉死的三件事 ────────────────────────────────────────
// 1. **0、null、缺失是三件事**：矩阵里 0 显示 0，缺失显示「—」。
// 2. **图片加载失败显示 alt**：不画破图、也不崩整份报表。
// 3. **分隔线与留白没有数据**：不出现空表格、无数据提示。
//
// DOM 桩刻意做得很「笨」：没有 innerHTML 解析能力（写入只会清空子节点
// 并被记录），style 是普通对象 —— 这样「不写任意 CSS 文本」才有意义。
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const C = require("../pages/workbench_components.js");
const P = require("../pages/workbench_presentation.js");

// ---------------------------------------------------------------- DOM 桩

class FakeElement {
  constructor(tagName, ownerDocument) {
    this.tagName = String(tagName).toUpperCase();
    this.ownerDocument = ownerDocument;
    this.childNodes = [];
    this.parentNode = null;
    this.attributes = new Map();
    this.listeners = new Map();
    this.style = {};
    this._text = "";
  }

  get children() {
    return this.childNodes.filter((node) => node instanceof FakeElement);
  }

  get textContent() {
    let out = this._text;
    for (const child of this.childNodes) out += child.textContent;
    return out;
  }

  set textContent(value) {
    this._text = value === null || value === undefined ? "" : String(value);
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
  }

  get innerHTML() {
    return "";
  }

  set innerHTML(value) {
    this.ownerDocument.innerHTMLWrites.push({ node: this, value });
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
    this._text = "";
  }

  setAttribute(name, value) {
    this.attributes.set(String(name), String(value));
  }

  getAttribute(name) {
    return this.attributes.has(String(name)) ? this.attributes.get(String(name)) : null;
  }

  hasAttribute(name) {
    return this.attributes.has(String(name));
  }

  removeAttribute(name) {
    this.attributes.delete(String(name));
  }

  get classList() {
    const self = this;
    const read = () => String(self.getAttribute("class") || "").split(/\s+/).filter(Boolean);
    const write = (list) => self.setAttribute("class", list.join(" "));
    return {
      add(...names) {
        const list = read();
        for (const name of names) if (!list.includes(name)) list.push(name);
        write(list);
      },
      remove(...names) {
        write(read().filter((item) => !names.includes(item)));
      },
      contains(name) {
        return read().includes(name);
      },
    };
  }

  get dataset() {
    const self = this;
    const toAttr = (key) => "data-" + String(key).replace(/[A-Z]/g, (ch) => "-" + ch.toLowerCase());
    return new Proxy(
      {},
      {
        get(_target, key) {
          if (typeof key !== "string") return undefined;
          return self.getAttribute(toAttr(key));
        },
        set(_target, key, value) {
          self.setAttribute(toAttr(key), value);
          return true;
        },
        has(_target, key) {
          if (typeof key !== "string") return false;
          return self.hasAttribute(toAttr(key));
        },
      }
    );
  }

  appendChild(child) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    this.childNodes.push(child);
    return child;
  }

  removeChild(child) {
    const index = this.childNodes.indexOf(child);
    if (index >= 0) this.childNodes.splice(index, 1);
    child.parentNode = null;
    return child;
  }

  remove() {
    if (this.parentNode) this.parentNode.removeChild(this);
  }

  addEventListener(type, handler) {
    const key = String(type);
    if (!this.listeners.has(key)) this.listeners.set(key, []);
    this.listeners.get(key).push(handler);
  }

  removeEventListener(type, handler) {
    const key = String(type);
    const list = this.listeners.get(key);
    if (!list) return;
    const index = list.indexOf(handler);
    if (index >= 0) list.splice(index, 1);
  }

  dispatchEvent(event) {
    const list = this.listeners.get(String(event.type)) || [];
    for (const handler of list.slice()) handler.call(this, event);
    return true;
  }
}

function makeFakeDocument() {
  const doc = {
    innerHTMLWrites: [],
    createElement(tagName) {
      return new FakeElement(tagName, doc);
    },
    createTextNode(text) {
      return { nodeType: 3, textContent: String(text) };
    },
    defaultView: {
      ResizeObserver: class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
      addEventListener() {},
      removeEventListener() {},
    },
  };
  return doc;
}

/**
 * 造一个容器。
 *
 * 组件模块是**浏览器脚本**：它直接用全局 ``document`` 建元素。
 * Node 里没有全局 document，所以这里挂一个假的 —— 整个文件共用一个，
 * 每次测试用全新的容器（互不干扰）。
 */
const DOC = makeFakeDocument();
globalThis.document = DOC;

function newContainer() {
  return DOC.createElement("div");
}

/** 容器里带某个 data-* 标记的元素。 */
function marked(root, attr, value) {
  const out = [];
  const walk = (node) => {
    for (const child of node.childNodes) {
      if (child instanceof FakeElement) {
        if (value === undefined ? child.hasAttribute(attr) : child.getAttribute(attr) === value) {
          out.push(child);
        }
        walk(child);
      }
    }
  };
  walk(root);
  return out;
}

function walk(node, out = []) {
  for (const child of node.childNodes) {
    if (child instanceof FakeElement) out.push(child);
    walk(child, out);
  }
  return out;
}

// ---------------------------------------------------------------- 图片

test("图片：画 img，带 alt、显示框宽高与适配方式", () => {
  const container = newContainer();
  C.renderImage(container, {
    regionId: "region_2",
    payload: {
      src: "/playground/pages/assets/machine-room-layout.svg",
      alt: "机房布局示意",
      fit: "COVER",
      caption: "机房布局，仅供示意",
      width: 400,
      height: 160,
      assetValid: true,
    },
  });
  const img = marked(container, "data-wbc-image-img")[0];
  assert.ok(img, "应画出图片");
  assert.equal(img.getAttribute("alt"), "机房布局示意");
  // **图片地址必须真的设上**：不设的话 naturalWidth 恒为 0，
  // 图片永远加载不出来，页面上却还画着一个「看起来像图」的框。
  assert.equal(img.getAttribute("src"), "/playground/pages/assets/machine-room-layout.svg");
  assert.equal(img.style.width, "400px");
  assert.equal(img.style.height, "160px");
  assert.equal(img.style.objectFit, "cover");
  const caption = marked(container, "data-wbc-image-caption")[0];
  assert.equal(caption.textContent, "机房布局，仅供示意");
});

test("图片：加载失败显示 alt，不留破图", () => {
  const container = newContainer();
  C.renderImage(container, {
    regionId: "region_2",
    payload: { src: "/x.svg", alt: "机房布局示意", fit: "CONTAIN", width: 400, height: 160 },
  });
  const img = marked(container, "data-wbc-image-img")[0];
  img.dispatchEvent({ type: "error" });
  assert.equal(marked(container, "data-wbc-image-img").length, 0, "破图要被移除");
  const fallback = marked(container, "data-wbc-image-fallback")[0];
  assert.ok(fallback, "应显示替代文本");
  assert.equal(fallback.textContent, "机房布局示意");
  assert.equal(marked(container, "data-image-error")[0].getAttribute("data-image-error"), "true");
});

test("图片：资产没登记时直接给替代文本并说明资产无效", () => {
  const container = newContainer();
  C.renderImage(container, {
    regionId: "region_2",
    payload: { src: "", alt: "机房布局示意", assetValid: false },
  });
  const figure = marked(container, "data-wbc-image")[0];
  assert.equal(figure.getAttribute("data-asset-valid"), "false");
  assert.equal(marked(container, "data-wbc-image-fallback")[0].textContent, "机房布局示意");
});

// ---------------------------------------------------------------- 图例

test("图例：按顺序画名称与色块", () => {
  const container = newContainer();
  C.renderLegend(container, {
    regionId: "region_3",
    payload: {
      items: [
        { label: "正常", color: "#16a34a" },
        { label: "关注", color: "#d97706" },
        { label: "异常", color: "#dc2626" },
      ],
    },
  });
  const items = marked(container, "data-wbc-legend-item");
  assert.deepEqual(items.map((el) => el.getAttribute("data-wbc-legend-item")), [
    "正常", "关注", "异常",
  ]);
  const swatches = marked(container, "data-wbc-legend-swatch");
  assert.equal(swatches[0].style.backgroundColor, "#16a34a");
  assert.equal(swatches[2].style.backgroundColor, "#dc2626");
});

// ---------------------------------------------------------------- 分隔线 / 留白

test("分隔线：水平与垂直分得清，没有数据内容", () => {
  const horizontal = newContainer();
  C.renderDivider(horizontal, { regionId: "region_4", payload: { orientation: "HORIZONTAL" } });
  const line = marked(horizontal, "data-wbc-divider")[0];
  assert.equal(line.getAttribute("data-orientation"), "HORIZONTAL");
  assert.equal(line.children.length, 0, "分隔线里不该有别的内容");

  const vertical = newContainer();
  C.renderDivider(vertical, { regionId: "region_4", payload: { orientation: "VERTICAL" } });
  assert.equal(
    marked(vertical, "data-wbc-divider")[0].getAttribute("data-orientation"),
    "VERTICAL",
  );
});

test("留白：按像素占位，没有内容", () => {
  const container = newContainer();
  C.renderSpacer(container, { regionId: "region_5", payload: { size: { value: 48, unit: "PX" }, pixels: 48 } });
  const spacer = marked(container, "data-wbc-spacer")[0];
  assert.equal(spacer.getAttribute("data-pixels"), "48");
  assert.equal(spacer.style.height, "48px");
  assert.equal(spacer.children.length, 0, "留白里不该有内容");
});

// ---------------------------------------------------------------- 时间线

test("时间线：按载荷顺序画事件，时间与标签都来自载荷", () => {
  const container = newContainer();
  C.renderTimeline(container, {
    regionId: "region_7",
    payload: {
      events: [
        { time: "2026-11-11T01:20:00+08:00", timeDisplay: "11-11 01:20", label: "温控告警", category: "告警" },
        { time: "2026-11-11T03:05:00+08:00", timeDisplay: "11-11 03:05", label: "电池切换", category: "运行" },
      ],
      diagnostics: [],
    },
  });
  const items = marked(container, "data-wbc-timeline-item");
  assert.equal(items.length, 2);
  assert.equal(marked(container, "data-wbc-timeline-time")[0].textContent, "11-11 01:20");
  assert.equal(marked(container, "data-wbc-timeline-label")[0].textContent, "温控告警");
  assert.equal(marked(container, "data-wbc-timeline-category")[0].textContent, "告警");
});

test("时间线：诊断单独显示，不混进事件序列", () => {
  const container = newContainer();
  C.renderTimeline(container, {
    regionId: "region_7",
    payload: {
      events: [{ timeDisplay: "11-11 01:20", label: "温控告警" }],
      diagnostics: [{ code: "TIMELINE_INVALID_TIME", message: "事件时间「不是时间」无法解析" }],
    },
  });
  assert.equal(marked(container, "data-wbc-timeline-item").length, 1);
  const diagnostic = marked(container, "data-wbc-diagnostic")[0];
  assert.equal(diagnostic.getAttribute("data-wbc-diagnostic"), "TIMELINE_INVALID_TIME");
  assert.ok(diagnostic.textContent.includes("无法解析"));
});

// ---------------------------------------------------------------- 矩阵

test("矩阵：0 显示 0，缺失显示空值标识（不是 0）", () => {
  const container = newContainer();
  C.renderMatrix(container, {
    regionId: "region_8",
    payload: {
      rowFieldRef: "deviceName",
      columns: ["上午", "下午"],
      format: { nullText: "—" },
      rows: [
        {
          row: "UPS-01",
          cells: [
            { row: "UPS-01", column: "上午", value: 0.0, display: "0.0 kWh", state: "OK" },
            { row: "UPS-01", column: "下午", value: null, display: "—", state: "MISSING" },
          ],
        },
      ],
      diagnostics: [],
    },
  });
  const cells = marked(container, "data-wbc-matrix-cell");
  assert.equal(cells[0].textContent, "0.0 kWh");
  assert.equal(cells[0].getAttribute("data-cell-state"), "OK");
  assert.equal(cells[1].textContent, "—");
  assert.equal(cells[1].getAttribute("data-cell-state"), "MISSING");
});

test("矩阵：交叉键重复必须显式诊断，不静默取数", () => {
  const container = newContainer();
  C.renderMatrix(container, {
    regionId: "region_8",
    payload: {
      rowFieldRef: "deviceName",
      columns: ["上午"],
      format: {},
      rows: [],
      diagnostics: [{ code: "MATRIX_DUPLICATE_KEY", message: "交叉键重复：空调1# × 上午 出现多次" }],
    },
  });
  const diagnostic = marked(container, "data-wbc-diagnostic")[0];
  assert.equal(diagnostic.getAttribute("data-wbc-diagnostic"), "MATRIX_DUPLICATE_KEY");
});

// ---------------------------------------------------------------- 透视表

test("透视表：两个值字段各有格式，缺失不是 0", () => {
  const container = newContainer();
  C.renderPivotTable(container, {
    regionId: "region_9",
    payload: {
      rowDimensions: ["roomName", "deviceName"],
      columnDimensions: ["date"],
      valueFields: ["energyKwh", "alarmCount"],
      formats: {
        energyKwh: { precision: 2, unitLabel: "kWh", nullText: "—" },
        alarmCount: { precision: 0, unitLabel: "条", nullText: "—" },
      },
      showRowTotals: false,
      showColumnTotals: false,
      rows: [
        {
          key: "机房A|空调2#",
          values: { roomName: "机房A", deviceName: "空调2#" },
          cells: [
            {
              column: "2026-11-11",
              values: { energyKwh: null, alarmCount: 3 },
              displayValues: { energyKwh: "—", alarmCount: "3 条" },
              states: { energyKwh: "MISSING", alarmCount: "OK" },
            },
          ],
        },
      ],
      columns: [{ column: "2026-11-11" }],
      notes: [],
    },
  });
  const values = marked(container, "data-wbc-pivot-value");
  assert.equal(values.length, 2);
  const missing = values.find((el) => el.getAttribute("data-wbc-pivot-value") === "energyKwh");
  assert.equal(missing.textContent, "—");
  assert.equal(missing.getAttribute("data-cell-state"), "MISSING");
  const alarm = values.find((el) => el.getAttribute("data-wbc-pivot-value") === "alarmCount");
  assert.equal(alarm.textContent, "3 条");
  // 关闭总计时不画总计列。
  assert.equal(marked(container, "data-wbc-pivot-row-total").length, 0);
});

test("透视表：打开总计时画的是服务端给的总计值", () => {
  const container = newContainer();
  C.renderPivotTable(container, {
    regionId: "region_9",
    payload: {
      rowDimensions: ["deviceName"],
      columnDimensions: ["date"],
      valueFields: ["energyKwh"],
      formats: { energyKwh: { precision: 1, unitLabel: "kWh", nullText: "—" } },
      showRowTotals: true,
      showColumnTotals: true,
      rows: [
        {
          key: "空调2#",
          values: { deviceName: "空调2#" },
          cells: [{ column: "2026-11-10", values: { energyKwh: 96.8 }, displayValues: { energyKwh: "96.8 kWh" }, states: { energyKwh: "OK" } }],
          totals: { values: { energyKwh: 185.3 }, displayValues: { energyKwh: "185.3 kWh" } },
        },
      ],
      columns: [
        { column: "2026-11-10", totals: { values: { energyKwh: 291.4 }, displayValues: { energyKwh: "291.4 kWh" } } },
      ],
      notes: ["行/列总计来自后台已绑定的完整口径汇总，与当前可见明细可能不同。"],
    },
  });
  const rowTotal = marked(container, "data-wbc-pivot-row-total")[0];
  assert.equal(
    marked(rowTotal, "data-wbc-pivot-total-value")[0].textContent,
    "185.3 kWh",
    "行总计必须是服务端给的值（185.3），不是可见明细之和（96.8）",
  );
  const columnTotal = marked(container, "data-wbc-pivot-column-total")[0];
  assert.equal(marked(columnTotal, "data-wbc-pivot-total-value")[0].textContent, "291.4 kWh");
  const notes = marked(container, "data-wbc-pivot-notes")[0];
  assert.ok(notes.textContent.includes("完整口径"));
});

// ---------------------------------------------------------------- 重复区（组件模块兜底）

test("重复区兜底：说清分了几组、每组是谁", () => {
  const container = newContainer();
  C.renderRepeater(container, {
    regionId: "region_6",
    payload: {
      groupFields: ["deviceName"],
      groups: [
        { key: "空调1#", values: { deviceName: "空调1#" }, children: {} },
        { key: "空调2#", values: { deviceName: "空调2#" }, children: {} },
      ],
    },
  });
  assert.equal(marked(container, "data-wbc-repeater")[0].getAttribute("data-group-count"), "2");
  const labels = marked(container, "data-wbc-repeater-group-label");
  assert.deepEqual(labels.map((el) => el.textContent), ["空调1#", "空调2#"]);
});

test("重复区兜底：没有分组时说清楚，不留空盒子", () => {
  const container = newContainer();
  C.renderRepeater(container, { regionId: "region_6", payload: { groupFields: [], groups: [] } });
  const empty = marked(container, "data-wbc-repeater-empty")[0];
  assert.ok(empty);
  assert.ok(empty.textContent.includes("没有取到分组数据"));
});

// ---------------------------------------------------------------- 展示模块：重复区分组

const REPEATER_DEFINITION = {
  schemaVersion: "1.0",
  metadata: { name: "第四批" },
  regions: [
    {
      id: "region_6",
      name: "逐设备概览",
      role: "DETAIL",
      component: {
        type: "REPEATER",
        groupFields: ["deviceName"],
        arrangement: { mode: "FLOW", direction: "HORIZONTAL", gap: 12 },
      },
      children: [
        {
          id: "region_6_child_1",
          name: "设备名称",
          role: "DESCRIPTION",
          component: { type: "TEXT", content: { format: "PLAIN", template: "{{deviceName}}" } },
        },
        {
          id: "region_6_child_2",
          name: "耗电量",
          role: "SUMMARY",
          component: {
            type: "METRIC_CARD",
            metric: { label: "耗电量", fieldRef: "energyKwh", format: { kind: "NUMBER", precision: 1, unitLabel: "kWh" } },
          },
        },
      ],
    },
  ],
};

const REPEATER_PAYLOAD = {
  regions: [
    {
      regionId: "region_6",
      name: "逐设备概览",
      role: "DETAIL",
      componentType: "REPEATER",
      payload: {
        groupFields: ["deviceName"],
        groups: [
          {
            key: "空调1#",
            values: { deviceName: "空调1#", energyKwh: 120.4 },
            children: {
              region_6_child_1: { rendered: "空调1#", status: "OK", dataSource: "simulated" },
              region_6_child_2: { displayValue: "120.4 kWh", value: 120.4, unit: "kWh", status: "OK", metrics: [] },
            },
          },
          {
            key: "空调2#",
            values: { deviceName: "空调2#", energyKwh: 96.8 },
            children: {
              region_6_child_1: { rendered: "空调2#", status: "OK", dataSource: "simulated" },
              region_6_child_2: { displayValue: "96.8 kWh", value: 96.8, unit: "kWh", status: "OK", metrics: [] },
            },
          },
        ],
      },
    },
  ],
};

test("展示模块：重复区是叶子，组内子模板不是独立叶子", () => {
  const tree = P.buildTree(REPEATER_DEFINITION);
  assert.equal(tree.length, 1);
  assert.equal(tree[0].isRepeater, true);
  assert.equal(tree[0].isContainer, false);
  assert.equal(tree[0].children.length, 2, "子模板挂在重复区下面");
});

test("展示模块：识别重复区与组内排列", () => {
  assert.equal(P.isRepeaterRegion({ component: { type: "REPEATER" } }), true);
  assert.equal(P.isRepeaterRegion({ component: { type: "CONTAINER" } }), false);
  assert.equal(P.isRepeaterRegion(null), false);
  const arrangement = P.resolveRepeaterArrangement(REPEATER_DEFINITION.regions[0]);
  assert.equal(arrangement.mode, "FLOW");
  assert.equal(arrangement.direction, "HORIZONTAL");
  assert.equal(arrangement.gap, 12);
});

test("展示模块：每组渲染一份子模板，组内值不串组", () => {
  const doc = makeFakeDocument();
  const root = doc.createElement("div");
  const seen = [];
  P.render(
    root,
    { definition: REPEATER_DEFINITION, previewPayload: REPEATER_PAYLOAD },
    {
      renderLeaf: (leafRegion, payloadRegion) => {
        seen.push({ id: leafRegion.id, payload: payloadRegion });
        const card = doc.createElement("div");
        card.setAttribute("data-leaf-id", leafRegion.id);
        card.setAttribute("data-leaf-text", String(payloadRegion?.rendered ?? payloadRegion?.displayValue ?? ""));
        return card;
      },
    },
  );
  const groups = marked(root, "data-wbc-repeater-group");
  assert.equal(groups.length, 2, "两组");
  // 每组两个子模板：共 4 次叶子渲染。
  assert.equal(seen.length, 4);
  assert.deepEqual(seen.map((item) => item.id), [
    "region_6_child_1", "region_6_child_2",
    "region_6_child_1", "region_6_child_2",
  ]);
  // 组内的值对应自己那台设备（不串组）。
  assert.equal(seen[0].payload.rendered, "空调1#");
  assert.equal(seen[2].payload.rendered, "空调2#");
  assert.equal(seen[1].payload.displayValue, "120.4 kWh");
  assert.equal(seen[3].payload.displayValue, "96.8 kWh");
  // 组标签说的是分组字段的原值。
  const labels = marked(root, "data-wbc-repeater-group-label");
  assert.deepEqual(labels.map((el) => el.textContent), ["空调1#", "空调2#"]);
  // 组内排列：横向。
  assert.equal(groups[0].style.flexDirection, "row");
});

test("展示模块：重复区自己带标题（用户看得见这一块叫什么）", () => {
  const doc = makeFakeDocument();
  const root = doc.createElement("div");
  P.render(
    root,
    { definition: REPEATER_DEFINITION, previewPayload: REPEATER_PAYLOAD },
    { renderLeaf: () => doc.createElement("div") },
  );
  const title = marked(root, "data-wbc-repeater-title")[0];
  assert.ok(title, "重复区应有标题");
  assert.equal(title.textContent, "逐设备概览");
});

test("展示模块：长度对象能读成像素（minHeight 以前从不生效）", () => {
  assert.equal(P.lengthPx({ value: 160, unit: "PX" }), 160);
  assert.equal(P.lengthPx({ value: 50, unit: "PERCENT" }), null, "百分比不能当像素用");
  assert.equal(P.lengthPx(160), 160);
  assert.equal(P.lengthPx("nope"), null);
  const placement = P.resolvePlacement({
    layout: { placement: { type: "FLOW", width: { value: 400, unit: "PX" }, minHeight: { value: 160, unit: "PX" } } },
  });
  assert.equal(placement.minHeight, 160);
  assert.deepEqual(placement.width, { value: 400, unit: "PX" });
});

// ---------------------------------------------------------------- 主工作台接线

test("主工作台：八类组件都有渲染分支与中文标签", () => {
  const fs = require("node:fs");
  const workbench = fs.readFileSync(
    new URL("../pages/workbench.js", import.meta.url), "utf8",
  );
  for (const name of ["renderImage", "renderLegend", "renderDivider", "renderSpacer", "renderRepeater", "renderTimeline", "renderMatrix", "renderPivotTable"]) {
    assert.ok(workbench.includes(name), `主工作台应调用 ${name}`);
  }
  for (const label of ["图片", "图例", "分隔线", "留白", "重复区", "时间线", "矩阵", "透视表"]) {
    assert.ok(workbench.includes(`"${label}"`), `类型标签应有「${label}」`);
  }
});

test("页面：第四批模块在主工作台之前加载", () => {
  const fs = require("node:fs");
  const html = fs.readFileSync(
    new URL("../pages/workbench.html", import.meta.url), "utf8",
  );
  const componentsAt = html.indexOf('src="./workbench_components.js');
  const mainAt = html.indexOf('src="./workbench.js');
  assert.ok(componentsAt > 0, "页面应加载第四批渲染模块");
  assert.ok(mainAt > 0, "页面应加载主工作台");
  assert.ok(componentsAt < mainAt, "第四批模块要先于主工作台加载");
  assert.ok(html.includes("workbench_components.css"), "页面应加载第四批样式");
});

test("组件模块：不用 innerHTML 写内容", () => {
  const fs = require("node:fs");
  const source = fs.readFileSync(
    new URL("../pages/workbench_components.js", import.meta.url), "utf8",
  );
  // 去掉注释再查 —— 注释里说明「不写 innerHTML」不算违规。
  const code = source
    .split("\n")
    .filter((line) => !line.trim().startsWith("//"))
    .join("\n");
  assert.ok(!/\.innerHTML\s*=/.test(code), "组件模块不写 innerHTML");
  assert.ok(!code.includes("insertAdjacentHTML"), "组件模块不写 insertAdjacentHTML");
  assert.ok(!/\beval\s*\(/.test(code), "组件模块不 eval");
});
