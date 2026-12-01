// 前端「点击交互」独立模块（第七批 · 交互动作）。
//
// 这个文件刻意做成不依赖主工作台的独立模块：
//   - 浏览器：window.WorkbenchInteractions（由 workbench.html 接入）
//   - Node 测试：require("../pages/workbench_interactions.js")
//
// 它做三件事：
//
// 1. **绑定**：区域声明了 ``interaction.enabled`` 且有动作时，把点击绑上去。
//    ``enabled=false`` 时**一个监听都不挂** —— 不能留隐藏的副作用。
// 2. **执行**：点中对象 → 调后端执行接口 → 处理三类动作的结果。
//    **迟到响应不覆盖新选择**（连续快速点击时，旧响应直接丢）。
// 3. **展示**：钻取 / 已注册链接的只读详情画在**原区域里**，
//    带「返回」入口 —— 返回后主报表、参数、滚动位置自然恢复
//    （不是新开页面，也不丢现场）。
//
// 它**不**改会话状态机、**不**改定义、**不**自己改参数：
// 参数与详情都由后端返回权威结果。
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.WorkbenchInteractions = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // ---------------------------------------------------------------- 状态

  /** 区域 id → ECharts 实例（图表模块登记进来）。 */
  const charts = new Map();

  /** 区域 id → 最近一次请求的序号（用来丢弃迟到响应）。 */
  const latest = new Map();

  /** 全局请求序号。 */
  let seq = 0;

  /** 由主工作台注入的钩子。 */
  const hooks = {
    /** 执行交互（发请求）。 */
    execute: null,
    /** 应用新的预览载荷（重新渲染报表）。 */
    applyPayload: null,
    /** 取某个区域的正文容器。 */
    regionBody: null,
  };

  function escapeHtml(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isObject(value) {
    return !!value && typeof value === "object" && !Array.isArray(value);
  }

  function asArray(value) {
    return Array.isArray(value) ? value : [];
  }

  // ---------------------------------------------------------------- 规格

  /**
   * 区域上的交互规格（归一）。
   *
   * 协议形状：``{enabled: bool, actions: [{type, targetRef, bindings}]}``。
   */
  function normalizeInteraction(raw) {
    const mapping = isObject(raw) ? raw : {};
    const actions = asArray(mapping.actions)
      .filter(isObject)
      .map((item) => ({
        type: String(item.type || "").toUpperCase(),
        targetRef: String(item.targetRef || ""),
        bindings: isObject(item.bindings) ? item.bindings : {},
      }))
      .filter((item) => !!item.type);
    const enabled =
      mapping.enabled === undefined || mapping.enabled === null
        ? actions.length > 0
        : !!mapping.enabled;
    return { enabled: enabled, actions: actions };
  }

  /** 区域当前该用的动作（第一个合法动作）。 */
  function pickAction(spec) {
    if (!spec || !spec.enabled) return null;
    for (const action of spec.actions) {
      if (
        action.type === "FILTER_PARAMETER" ||
        action.type === "DRILL_DOWN" ||
        action.type === "REGISTERED_LINK"
      ) {
        return action;
      }
    }
    return null;
  }

  // ---------------------------------------------------------------- 对象身份

  /**
   * 点中的对象是谁。
   *
   * **只取稳定身份**（``objectId`` / ``deviceId`` / 设备名）——
   * 不取行号、不取图例别名。值最终由**后端**从自己生成的载荷里核对，
   * 这里只是把「点了哪一个」告诉它。
   */
  function objectIdOf(region, params) {
    const payload = isObject(region) && isObject(region.payload) ? region.payload : {};
    const records = pickRecords(payload);
    const index = params && Number.isFinite(params.dataIndex) ? params.dataIndex : -1;
    const record = index >= 0 ? records[index] : null;
    if (record) {
      for (const key of ["objectId", "deviceId", "id"]) {
        if (record[key] != null && record[key] !== "") return String(record[key]);
      }
      for (const key of ["deviceName", "label", "name"]) {
        if (record[key] != null && record[key] !== "") return String(record[key]);
      }
    }
    if (params && params.name != null && params.name !== "") {
      return String(params.name);
    }
    return "";
  }

  /** 载荷里可能承载「对象记录」的容器。 */
  function pickRecords(payload) {
    const out = [];
    for (const key of ["points", "rows", "records", "items"]) {
      for (const item of asArray(payload[key])) {
        if (isObject(item)) out.push(item);
      }
    }
    const series = asArray(payload.series);
    for (const item of series) {
      if (!isObject(item)) continue;
      for (const row of asArray(item.points)) {
        if (isObject(row)) out.push(row);
      }
    }
    return out;
  }

  // ---------------------------------------------------------------- 绑定

  /**
   * 图表模块登记实例（区域 id → ECharts 实例）。
   *
   * 由 ``workbench_chart.js`` / ``workbench_extended_charts.js`` 调用。
   */
  function registerChart(regionId, chart) {
    const key = String(regionId || "");
    if (!key || !chart) return;
    charts.set(key, chart);
  }

  function unregisterChart(regionId) {
    charts.delete(String(regionId || ""));
  }

  /**
   * 给一个区域绑定点击交互。
   *
   * ``enabled=false`` → **一个监听都不挂**（不留隐藏副作用）。
   */
  function attach(body, region, ctx) {
    const context = isObject(ctx) ? ctx : {};
    const defRegion = isObject(context.defRegion) ? context.defRegion : null;
    const raw =
      (defRegion && defRegion.interaction) ||
      (isObject(region) ? region.interaction : null);
    const spec = normalizeInteraction(raw);
    const action = pickAction(spec);
    if (!action) return null;

    const regionId = String((isObject(region) && region.regionId) || "");
    if (!regionId) return null;

    // 图表：绑到 ECharts 实例上。
    const chart = charts.get(regionId);
    if (chart && typeof chart.on === "function") {
      const handler = (params) => {
        const current = pickAction(
          normalizeInteraction(
            (defRegion && defRegion.interaction) ||
              (isObject(region) ? region.interaction : null)
          )
        );
        // **再确认一次开关**：区域可能在渲染之后被关闭了交互。
        if (!current) return;
        const objectId = objectIdOf(region, params);
        run(regionId, current.type, objectId, action);
      };
      chart.on("click", handler);
      return { regionId: regionId, type: action.type, via: "chart" };
    }

    // 其它组件（地图等）：绑到带 ``data-object-id`` 的元素上。
    if (body && typeof body.querySelectorAll === "function") {
      const nodes = body.querySelectorAll("[data-object-id]");
      nodes.forEach((node) => {
        const handler = () => {
          const current = pickAction(
            normalizeInteraction(
              (defRegion && defRegion.interaction) ||
                (isObject(region) ? region.interaction : null)
            )
          );
          if (!current) return;
          const objectId = String(node.getAttribute("data-object-id") || "");
          run(regionId, current.type, objectId, action);
        };
        node.addEventListener("click", handler);
      });
      if (nodes.length) {
        return { regionId: regionId, type: action.type, via: "dom" };
      }
    }
    return null;
  }

  // ---------------------------------------------------------------- 执行

  /**
   * 执行一次交互。
   *
   * **迟到响应不覆盖新选择**：同一区域只有最后一次请求的结果会被采纳。
   */
  async function run(regionId, actionType, objectId, action) {
    if (typeof hooks.execute !== "function") {
      return { ok: false, message: "交互执行通道不可用。" };
    }
    const current = ++seq;
    latest.set(String(regionId), current);
    const requestId = String(current);
    let result;
    try {
      result = await hooks.execute({
        regionId: String(regionId),
        actionType: String(actionType),
        objectId: String(objectId || ""),
        requestId: requestId,
      });
    } catch (err) {
      if (latest.get(String(regionId)) !== current) return { ok: false, stale: true };
      return {
        ok: false,
        message: (err && err.message) || "交互执行失败。",
        reason: (err && err.reason) || "interaction_failed",
      };
    }
    if (latest.get(String(regionId)) !== current) {
      // 旧响应：直接丢，不碰页面。
      return { ok: false, stale: true };
    }
    return handleResult(regionId, result, action);
  }

  /** 处理后端返回的结果。 */
  function handleResult(regionId, result, action) {
    const payload = isObject(result) ? result : {};
    const kind = String(payload.kind || action.type || "");
    if (kind === "FILTER_PARAMETER") {
      if (typeof hooks.applyPayload === "function" && payload.reportPreviewPayload) {
        hooks.applyPayload(payload.reportPreviewPayload);
      }
      return {
        ok: true,
        kind: kind,
        message: `已按筛选更新${payload.parameterLabel || payload.parameter || "参数"}。`,
      };
    }
    if (kind === "DRILL_DOWN" || kind === "REGISTERED_LINK") {
      const detail = payload.detail || payload.interaction?.detail || null;
      if (detail) {
        showDetail(regionId, detail, {
          title: kind === "REGISTERED_LINK" ? payload.target?.label : "对象详情",
          note:
            kind === "REGISTERED_LINK"
              ? `已登记目标：${payload.target?.label || payload.target?.targetRef || ""}`
              : "",
        });
      }
      return { ok: true, kind: kind, message: "已打开只读详情。" };
    }
    return { ok: false, message: "交互没有返回可展示的结果。" };
  }

  // ---------------------------------------------------------------- 详情展示

  /**
   * 在**原区域里**展示只读详情，并给出「返回」入口。
   *
   * 返回时把区域正文恢复成原来的样子 —— 主报表、参数、滚动位置
   * 都不受影响（详情不是新草稿，也不新开页面）。
   */
  function showDetail(regionId, detail, options) {
    const opts = isObject(options) ? options : {};
    const body = typeof hooks.regionBody === "function" ? hooks.regionBody(regionId) : null;
    if (!body) return null;
    const previous = body.innerHTML;
    const fields = asArray(detail && detail.fields);
    const rows = fields
      .map(
        (field) =>
          `<div class="wxi-detail-row"><span class="wxi-detail-label">${escapeHtml(
            field.label || field.fieldRef || ""
          )}</span><span class="wxi-detail-value">${escapeHtml(
            field.value == null ? "—" : String(field.value)
          )}${field.unit ? " " + escapeHtml(field.unit) : ""}</span></div>`
      )
      .join("");
    body.innerHTML = `
      <div class="wxi-detail" data-wxi-detail="${escapeHtml(String(regionId))}">
        <div class="wxi-detail-head">
          <div>
            <div class="wxi-detail-title">${escapeHtml(
              (detail && detail.title) || "对象详情"
            )}</div>
            ${opts.note ? `<div class="wxi-detail-note">${escapeHtml(opts.note)}</div>` : ""}
          </div>
          <button type="button" class="wxi-back-btn" data-wxi-back="true">返回</button>
        </div>
        <div class="wxi-detail-fields">${rows || '<div class="wxi-detail-empty">没有可展示的字段。</div>'}</div>
        <div class="wxi-detail-foot">只读视图 · 不改变报表内容与参数</div>
      </div>`;
    const back = body.querySelector("[data-wxi-back]");
    if (back) {
      back.addEventListener("click", () => {
        body.innerHTML = previous;
      });
    }
    return body;
  }

  return {
    attach,
    registerChart,
    unregisterChart,
    run,
    showDetail,
    normalizeInteraction,
    pickAction,
    objectIdOf,
    hooks,
    escapeHtml,
  };
});
