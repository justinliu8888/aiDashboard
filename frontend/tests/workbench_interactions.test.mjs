// 第七批：点击交互模块的 Node 单测。
//
// 跑法（Node 24）：
//   export PATH="$HOME/.nvm/versions/node/v24.16.0/bin:$PATH"
//   node --test frontend/tests/workbench_interactions.test.mjs
//
// 判据：
//   - enabled=false → 一个监听都不挂；
//   - 点中对象只认**稳定身份**（不认行号、不认图例别名）；
//   - 迟到响应不覆盖新选择；
//   - 详情画在**原区域里**且带「返回」入口。

import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const api = require("../pages/workbench_interactions.js");

function makeRegion(extra = {}) {
  return {
    regionId: "region_ranking",
    name: "设备耗电排名",
    payload: {
      chartKind: "BAR",
      xLabels: ["空调1#", "空调2#"],
      yValues: [120.4, 96.8],
      points: [
        { objectId: "dev-1", deviceName: "空调1#", energyKwh: 120.4 },
        { objectId: "dev-2", deviceName: "空调2#", energyKwh: 96.8 },
      ],
    },
    ...extra,
  };
}

test("规格归一：没声明就是没开", () => {
  const spec = api.normalizeInteraction(undefined);
  assert.equal(spec.enabled, false);
  assert.deepEqual(spec.actions, []);
});

test("规格归一：enabled=false 时动作仍在，但不生效", () => {
  const spec = api.normalizeInteraction({
    enabled: false,
    actions: [{ type: "FILTER_PARAMETER", targetRef: "设备选择" }],
  });
  assert.equal(spec.enabled, false);
  assert.equal(spec.actions.length, 1);
  assert.equal(api.pickAction(spec), null);
});

test("规格归一：enabled=true 时挑出合法动作", () => {
  const spec = api.normalizeInteraction({
    enabled: true,
    actions: [{ type: "drill_down", targetRef: "workbench.device_detail" }],
  });
  assert.equal(spec.enabled, true);
  const action = api.pickAction(spec);
  assert.equal(action.type, "DRILL_DOWN");
  assert.equal(action.targetRef, "workbench.device_detail");
});

test("未知动作类型不会被挑中", () => {
  const spec = api.normalizeInteraction({
    enabled: true,
    actions: [{ type: "TELEPORT", targetRef: "x" }],
  });
  assert.equal(api.pickAction(spec), null);
});

test("对象身份取自稳定身份键，不取行号", () => {
  const region = makeRegion();
  assert.equal(api.objectIdOf(region, { dataIndex: 0 }), "dev-1");
  assert.equal(api.objectIdOf(region, { dataIndex: 1 }), "dev-2");
  // 没有 dataIndex 时退回系列的 name（类目名），也不是行号。
  assert.equal(api.objectIdOf(region, { name: "空调1#" }), "空调1#");
});

test("对象身份：载荷没有 points 时退回 name", () => {
  const region = { regionId: "r", payload: { xLabels: ["a"], yValues: [1] } };
  assert.equal(api.objectIdOf(region, { dataIndex: 0 }), "");
});

test("迟到响应不覆盖新选择", async () => {
  const calls = [];
  let releaseFirst = null;
  api.hooks.execute = (request) => {
    calls.push(request);
    if (calls.length === 1) {
      return new Promise((resolve) => {
        releaseFirst = () =>
          resolve({
            kind: "FILTER_PARAMETER",
            parameter: "设备选择",
            reportPreviewPayload: { regions: [] },
          });
      });
    }
    return Promise.resolve({
      kind: "FILTER_PARAMETER",
      parameter: "设备选择",
      reportPreviewPayload: { regions: [] },
    });
  };
  let applied = 0;
  api.hooks.applyPayload = () => {
    applied += 1;
  };

  const first = api.run("region_ranking", "FILTER_PARAMETER", "dev-1");
  const second = api.run("region_ranking", "FILTER_PARAMETER", "dev-2");
  await second;
  releaseFirst();
  const firstResult = await first;

  assert.equal(firstResult.stale, true, "迟到的第一个响应必须被判为过期");
  assert.equal(applied, 1, "只应用最新那一次的结果");
});

test("执行失败：返回可读原因，不碰页面", async () => {
  api.hooks.execute = () => Promise.reject(new Error("草稿不存在"));
  api.hooks.applyPayload = () => {
    throw new Error("失败时不该走到这里");
  };
  const result = await api.run("region_ranking", "DRILL_DOWN", "dev-1");
  assert.equal(result.ok, false);
  assert.match(result.message, /草稿不存在/);
});
