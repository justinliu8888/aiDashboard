// 第五批参数面板的前端行为测试。
//
// 运行：node --test frontend/tests/workbench_parameters.test.mjs
// 不依赖任何第三方包（Node 内置 test runner + 手写 DOM 桩）。
//
// ── 被测的缝（seam）─────────────────────────────────────────────
// WorkbenchParameters（frontend/pages/workbench_parameters.js）：
// 参数面板的**画**与**取值**。它只画、不发请求 —— 发请求是主工作台的事。
//
// ── 这个文件钉死的五件事 ────────────────────────────────────────
// 1. **面板显示的是服务端给的当前生效值**，不是用户正在敲的值。
//    用户敲的值在点「应用」之前**不生效**。
// 2. **值不合规就地报错，不发请求**：必填为空、整数填小数、
//    枚举填了不在允许范围里的值 —— 都拦在客户端。
// 3. **只读参数在面板上不可改**（前端先拦一道，服务端再拦一道）。
// 4. **ON_SUBMIT 才渲染「应用」按钮**；ON_CHANGE 不渲染按钮。
// 5. 面板**不写 innerHTML**、不注入未转义内容。
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const WP = require("../pages/workbench_parameters.js");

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
    this.disabled = false;
    this.hidden = false;
    this.type = "text";
    this.value = "";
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

  get className() {
    return this.getAttribute("class") || "";
  }

  set className(value) {
    this.setAttribute("class", value);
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

  /** 只支持一种选择器：``[attr="value"]`` —— 测试里够用。 */
  querySelector(selector) {
    const match = /^\[([\w-]+)="([^"]*)"\]$/.exec(String(selector).trim());
    if (!match) return null;
    const [, name, value] = match;
    const walk = (node) => {
      for (const child of node.childNodes) {
        if (!(child instanceof FakeElement)) continue;
        if (child.getAttribute(name) === value) return child;
        const found = walk(child);
        if (found) return found;
      }
      return null;
    };
    return walk(this);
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
  };
  return doc;
}

// ---------------------------------------------------------------- 工具

function withDocument(fn) {
  const previous = globalThis.document;
  const doc = makeFakeDocument();
  globalThis.document = doc;
  try {
    return fn(doc);
  } finally {
    globalThis.document = previous;
  }
}

function panelRegion(items, extra = {}) {
  return {
    regionId: "region_panel",
    payload: {
      parameters: items,
      applyMode: "ON_SUBMIT",
      targetRegionIds: [],
      ...extra,
    },
  };
}

// ---------------------------------------------------------------- 用例

test("参数面板把服务端给的当前生效值显示出来", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    WP.renderParameterPanel(
      container,
      panelRegion([
        {
          name: "统计粒度",
          label: "统计粒度",
          type: "ENUM",
          defaultValue: "DAY",
          currentValue: "HOUR",
          constraints: { allowedValues: ["DAY", "HOUR"] },
        },
      ]),
      {},
    );
    const input = container.querySelector('[data-wbc-param="统计粒度"]');
    assert.ok(input, "面板上应该有这个参数的输入框");
    assert.equal(input.value, "HOUR", "输入框里是**当前生效值**，不是模板默认值");
    const current = container.querySelector('[data-wbc-param-current="统计粒度"]');
    assert.match(current.textContent, /HOUR/, "当前生效值那一栏要写出来");
    const fallback = container.querySelector('[data-wbc-param-default="统计粒度"]');
    assert.match(fallback.textContent, /DAY/, "模板默认值要单独显示，不能和当前值混成一栏");
  });
});

test("没有当前生效值时退回模板默认值", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    WP.renderParameterPanel(
      container,
      panelRegion([
        { name: "阈值", label: "阈值", type: "NUMBER", defaultValue: 80 },
      ]),
      {},
    );
    const input = container.querySelector('[data-wbc-param="阈值"]');
    assert.equal(input.value, "80");
  });
});

test("没有默认值的参数不编一个假值出来", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    WP.renderParameterPanel(
      container,
      panelRegion([{ name: "机房", label: "机房", type: "STRING" }]),
      {},
    );
    const input = container.querySelector('[data-wbc-param="机房"]');
    assert.equal(input.value, "", "没有值就空着，不许编一个");
    const current = container.querySelector('[data-wbc-param-current="机房"]');
    assert.match(current.textContent, /当前无值/);
  });
});

test("ON_SUBMIT 渲染「应用」按钮，ON_CHANGE 不渲染", () => {
  withDocument((doc) => {
    const onSubmit = doc.createElement("div");
    WP.renderParameterPanel(
      onSubmit,
      panelRegion([{ name: "a", label: "a", type: "STRING" }], { applyMode: "ON_SUBMIT" }),
      {},
    );
    assert.ok(onSubmit.querySelector('[data-wbc-params-apply="1"]'), "ON_SUBMIT 有应用按钮");

    const onChange = doc.createElement("div");
    WP.renderParameterPanel(
      onChange,
      panelRegion([{ name: "a", label: "a", type: "STRING" }], { applyMode: "ON_CHANGE" }),
      {},
    );
    assert.equal(onChange.querySelector('[data-wbc-params-apply="1"]'), null, "ON_CHANGE 没有应用按钮");
    assert.ok(onChange.querySelector('[data-wbc-params-auto="1"]'), "ON_CHANGE 有自动生效提示");
  });
});

test("点「应用」把面板上的取值交给主工作台", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    const seen = [];
    WP.renderParameterPanel(
      container,
      panelRegion([
        { name: "粒度", label: "粒度", type: "ENUM", defaultValue: "DAY", constraints: { allowedValues: ["DAY", "HOUR"] } },
        { name: "倍数", label: "倍数", type: "INTEGER", defaultValue: 2 },
        { name: "开关", label: "开关", type: "BOOLEAN", defaultValue: true },
        { name: "多个", label: "多个", type: "MULTI_ENUM", defaultValue: ["A"], constraints: { allowedValues: ["A", "B"] } },
      ]),
      {
        onApply(values, meta) {
          seen.push({ values, meta });
        },
      },
    );
    container.querySelector('[data-wbc-param="粒度"]').value = "HOUR";
    container.querySelector('[data-wbc-param="倍数"]').value = "5";
    container.querySelector('[data-wbc-param="开关"]').value = "false";
    container.querySelector('[data-wbc-param="多个"]').value = "A, B";
    container.querySelector('[data-wbc-params-apply="1"]').dispatchEvent({ type: "click" });

    assert.equal(seen.length, 1, "点一次应用回调一次");
    const { values, meta } = seen[0];
    assert.equal(values["粒度"], "HOUR");
    assert.equal(values["倍数"], 5, "INTEGER 取整");
    assert.equal(values["开关"], false);
    assert.deepEqual(values["多个"], ["A", "B"]);
    assert.equal(meta.regionId, "region_panel");
    assert.equal(meta.applyMode, "ON_SUBMIT");
  });
});

test("取值不合法就地报错，不回调主工作台", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    const seen = [];
    WP.renderParameterPanel(
      container,
      panelRegion([
        { name: "粒度", label: "粒度", type: "ENUM", defaultValue: "DAY", constraints: { allowedValues: ["DAY", "HOUR"] } },
      ]),
      { onApply: (values) => seen.push(values) },
    );
    container.querySelector('[data-wbc-param="粒度"]').value = "WEEK";
    container.querySelector('[data-wbc-params-apply="1"]').dispatchEvent({ type: "click" });

    assert.equal(seen.length, 0, "不合法的取值不能发出去");
    const error = container.querySelector('[data-wbc-param-error="粒度"]');
    assert.equal(error.hidden, false, "错误要就地显示");
    assert.match(error.textContent, /粒度/);
    assert.match(error.textContent, /DAY/);
  });
});

test("必填参数为空被拦下", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    const seen = [];
    WP.renderParameterPanel(
      container,
      panelRegion([
        { name: "机房", label: "机房", type: "STRING", required: true, defaultValue: "A" },
      ]),
      { onApply: (values) => seen.push(values) },
    );
    container.querySelector('[data-wbc-param="机房"]').value = "";
    container.querySelector('[data-wbc-params-apply="1"]').dispatchEvent({ type: "click" });
    assert.equal(seen.length, 0);
    const error = container.querySelector('[data-wbc-param-error="机房"]');
    assert.match(error.textContent, /必填/);
  });
});

test("整数参数填小数被拦下", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    const seen = [];
    WP.renderParameterPanel(
      container,
      panelRegion([{ name: "台数", label: "台数", type: "INTEGER", defaultValue: 1 }]),
      { onApply: (values) => seen.push(values) },
    );
    container.querySelector('[data-wbc-param="台数"]').value = "2.5";
    container.querySelector('[data-wbc-params-apply="1"]').dispatchEvent({ type: "click" });
    assert.equal(seen.length, 0);
    const error = container.querySelector('[data-wbc-param-error="台数"]');
    assert.match(error.textContent, /整数/);
  });
});

test("越界的取值被拦下", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    const seen = [];
    WP.renderParameterPanel(
      container,
      panelRegion([
        { name: "阈值", label: "阈值", type: "NUMBER", defaultValue: 50, constraints: { minimum: 0, maximum: 100 } },
      ]),
      { onApply: (values) => seen.push(values) },
    );
    container.querySelector('[data-wbc-param="阈值"]').value = "200";
    container.querySelector('[data-wbc-params-apply="1"]').dispatchEvent({ type: "click" });
    assert.equal(seen.length, 0);
    const error = container.querySelector('[data-wbc-param-error="阈值"]');
    assert.match(error.textContent, /100/);
  });
});

test("只读参数不可改", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    WP.renderParameterPanel(
      container,
      panelRegion([
        { name: "来源", label: "来源", type: "STRING", defaultValue: "系统", editable: false },
      ]),
      {},
    );
    const input = container.querySelector('[data-wbc-param="来源"]');
    assert.equal(input.disabled, true, "只读参数要禁用");
    assert.equal(input.getAttribute("data-wbc-param-readonly"), "1");
  });
});

test("只读参数不随面板一起提交", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    const seen = [];
    WP.renderParameterPanel(
      container,
      panelRegion([
        { name: "来源", label: "来源", type: "STRING", defaultValue: "系统", editable: false },
        { name: "粒度", label: "粒度", type: "STRING", defaultValue: "DAY" },
      ]),
      { onApply: (values) => seen.push(values) },
    );
    container.querySelector('[data-wbc-params-apply="1"]').dispatchEvent({ type: "click" });
    assert.equal(seen.length, 1);
    assert.equal(
      Object.prototype.hasOwnProperty.call(seen[0], "来源"),
      false,
      "只读参数**不提交** —— 服务端对只读参数是直接拒绝的",
    );
    assert.equal(seen[0]["粒度"], "DAY", "可编辑的参数照常提交");
  });
});

test("面板不写 innerHTML", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    WP.renderParameterPanel(
      container,
      panelRegion([{ name: "机房", label: "<script>alert(1)</script>", type: "STRING" }]),
      {},
    );
    assert.equal(doc.innerHTMLWrites.length, 0, "面板不许用 innerHTML 拼内容");
    const label = container.querySelector('[data-wbc-param-row="机房"]');
    assert.ok(label);
    assert.match(label.textContent, /<script>/, "标签内容按纯文本显示，不解析成标签");
  });
});

test("没有登记任何参数时明说，不画空壳", () => {
  withDocument((doc) => {
    const container = doc.createElement("div");
    WP.renderParameterPanel(container, panelRegion([]), {});
    const empty = container.querySelector('[data-wbc-params-empty="1"]');
    assert.ok(empty, "要说清楚没有参数");
    assert.match(empty.textContent, /没有登记/);
  });
});

test("客户端预校验与取值解析是纯函数", () => {
  const item = {
    name: "台数",
    label: "台数",
    type: "INTEGER",
    defaultValue: 1,
    constraints: { minimum: 0, maximum: 10 },
  };
  assert.equal(WP.validateValue(item, "3"), "");
  assert.match(WP.validateValue(item, "3.5"), /整数/);
  assert.match(WP.validateValue(item, "30"), /范围/);
  assert.equal(WP.parseValue(item, "3"), 3);
  assert.equal(WP.parseValue(item, "abc"), null);
  assert.equal(WP.inputTextOf(item), "1");
  assert.equal(WP.currentValueOf({ defaultValue: "DAY" }), "DAY");
});
