// 旧格式变更卡（AI 变更确认）的应用行为测试。
//
// 运行：node --test frontend/tests/workbench_change_set.test.mjs
// 不依赖任何第三方包（Node 内置 test runner + node:vm）。
//
// ── 为什么要有这个文件 ──────────────────────────────────────────
// 第四批专项 X05 / X06 / X07 实测（真实浏览器 + 真实模型）暴露了一条死路：
// 模型用旧格式提交「复制」「隐藏」，代理回「已把 X 设为隐藏」，
// **页面上一个字节没变** —— 因为旧格式的改动是前端应用的，
// 而前端只认「删除整块卡片」「改时间窗口」两种形状，其余**静默丢弃**，
// 界面却照样写「变更已应用」。
//
// 这里钉死两件事：
// 1. **不支持的改动不能谎报成功**：一条都没落上 → 不加版本号、
//    界面明说「系统不支持，没有应用」。
// 2. **能落上的照旧落上**：删除 / 改时间窗口仍然生效，版本号 +1。
//
// 被测的函数是 workbench.js 里的**同一份文本**（原样抽出来跑），
// 不是复制品：抽不出来直接测试失败。
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const WORKBENCH_JS = readFileSync(new URL("../pages/workbench.js", import.meta.url), "utf8");

/** 抽出一个函数定义：先跳过参数表（可能有默认值 {}），再对函数体配平大括号。 */
function extractFunctionDeep(name) {
  const marker = `function ${name}(`;
  const start = WORKBENCH_JS.indexOf(marker);
  assert.ok(start >= 0, `源码里找不到函数 ${name}`);
  let parens = 0;
  let i = start + marker.length - 1;
  for (; i < WORKBENCH_JS.length; i += 1) {
    const ch = WORKBENCH_JS[i];
    if (ch === "(") parens += 1;
    else if (ch === ")") {
      parens -= 1;
      if (parens === 0) break;
    }
  }
  assert.ok(i < WORKBENCH_JS.length, `函数 ${name} 的参数表没有收口`);
  let braces = 0;
  let opened = false;
  for (let j = i + 1; j < WORKBENCH_JS.length; j += 1) {
    const ch = WORKBENCH_JS[j];
    if (ch === "{") {
      braces += 1;
      opened = true;
    } else if (ch === "}") {
      braces -= 1;
      if (opened && braces === 0) return WORKBENCH_JS.slice(start, j + 1);
    }
  }
  throw new Error(`函数 ${name} 的大括号没有配平`);
}

/** 造一个假的「变更确认」气泡：只需要 .btn-accept 与它的父容器。 */
function fakeBubble() {
  const row = {
    innerHTML: "",
    querySelector(selector) {
      if (selector === ".btn-accept") return { parentElement: row };
      return null;
    },
  };
  return row;
}

/** 在沙箱里跑 applyChangeSet，返回 { session, toasts }。 */
function runApplyChangeSet(changeSet, definition) {
  const source = extractFunctionDeep("applyChangeSet");
  const toasts = [];
  const sandbox = {
    session: { definition, baseDefinitionRevision: definition?.metadata?.revision ?? 0 },
    setState() {},
    renderReportPanel() {},
    updateMeta() {},
    toast(message) {
      toasts.push(String(message));
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(`${source}\nthis.__apply = applyChangeSet;`, sandbox);
  const bubble = fakeBubble();
  sandbox.__apply(changeSet, bubble);
  return { session: sandbox.session, bubble, toasts };
}

// ---------------------------------------------------------------- 用例

test("旧格式：改时间窗口照旧落上，版本号 +1", () => {
  const definition = {
    metadata: { revision: 4 },
    regions: [{ id: "region_1", name: "机房示意图", context: {} }],
  };
  const { session, bubble, toasts } = runApplyChangeSet(
    {
      changed: [
        {
          regionId: "region_1",
          path: "/regions/region_1/context/timeWindow",
          after: { unit: "DAY" },
        },
      ],
    },
    definition
  );

  assert.equal(session.definition.regions[0].context.timeWindow.unit, "DAY");
  assert.equal(session.definition.metadata.revision, 5);
  assert.match(bubble.innerHTML, /变更已应用/);
  assert.equal(toasts.length, 1);
});

test("旧格式：删除整块卡片照旧落上", () => {
  const definition = {
    metadata: { revision: 7 },
    regions: [
      { id: "region_1", name: "机房示意图" },
      { id: "region_2", name: "状态图例" },
    ],
  };
  const { session, bubble } = runApplyChangeSet(
    { changed: [{ regionId: "region_2", path: "/regions/region_2", after: null }] },
    definition
  );

  assert.deepEqual(
    session.definition.regions.map((r) => r.id),
    ["region_1"]
  );
  assert.equal(session.definition.metadata.revision, 8);
  assert.match(bubble.innerHTML, /变更已应用/);
});

test("旧格式：不支持的改动不能谎报成功（复制）", () => {
  const definition = {
    metadata: { revision: 3 },
    regions: [{ id: "region_1", name: "重复区-空数据" }],
  };
  const { session, bubble, toasts } = runApplyChangeSet(
    {
      changed: [
        {
          regionId: "region_1",
          path: "regions[].copy",
          after: { sourceRegionId: "region_1", name: "副本" },
        },
      ],
    },
    definition
  );

  // 定义一个字节没变。
  assert.equal(session.definition.regions.length, 1);
  assert.equal(session.definition.regions[0].name, "重复区-空数据");
  // 版本号没有因为「什么都没改」而 +1。
  assert.equal(session.definition.metadata.revision, 3);
  // 界面明说「不支持，没有应用」。
  assert.match(bubble.innerHTML, /系统不支持/);
  assert.doesNotMatch(bubble.innerHTML, /变更已应用/);
  assert.match(toasts[0], /不支持/);
});

test("旧格式：不支持的改动不能谎报成功（隐藏）", () => {
  const definition = {
    metadata: { revision: 2 },
    regions: [{ id: "region_7", name: "水平分隔线" }],
  };
  const { session, bubble } = runApplyChangeSet(
    { changed: [{ regionId: "region_7", path: "visible", after: false }] },
    definition
  );

  assert.equal(session.definition.regions[0].hidden, undefined);
  assert.equal(session.definition.metadata.revision, 2);
  assert.match(bubble.innerHTML, /系统不支持/);
});

test("旧格式：一半能落一半不能 → 如实说清各几条", () => {
  const definition = {
    metadata: { revision: 5 },
    regions: [
      { id: "region_1", name: "机房示意图", context: {} },
      { id: "region_2", name: "状态图例" },
    ],
  };
  const { session, bubble } = runApplyChangeSet(
    {
      changed: [
        {
          regionId: "region_1",
          path: "/regions/region_1/context/timeWindow",
          after: { unit: "HOUR" },
        },
        { regionId: "region_2", path: "visible", after: false },
      ],
    },
    definition
  );

  assert.equal(session.definition.regions[0].context.timeWindow.unit, "HOUR");
  assert.equal(session.definition.regions[1].hidden, undefined);
  assert.equal(session.definition.metadata.revision, 6);
  assert.match(bubble.innerHTML, /已应用 1 条/);
  assert.match(bubble.innerHTML, /1 条不支持/);
});
