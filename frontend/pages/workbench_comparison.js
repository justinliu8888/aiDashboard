// 前端「第五批比较周期」独立模块。
//
// 这个文件刻意做成不依赖主工作台的独立模块：
//   - 浏览器：window.WorkbenchComparison（由 workbench.html 引入）
//   - Node 测试：require("../pages/workbench_comparison.js")，用 node --test 跑
//
// 它**只负责画**比较块（当前期 / 比较期 / 差值 / 变化率）：
//   - 两段窗口、两期数值、差值、变化率 —— 全部来自**服务端载荷**
//     （``payload.comparison``）；
//   - 比较值缺失或为 0 时，**如实说算不出来**（照载荷里的 note 写），
//     绝不补一个 0% 或 100%。
//
// ── 几条硬纪律 ────────────────────────────────────────────────
//   1. **服务端说，客户端画**：前端不推窗口、不算差值、不猜变化率。
//   2. **变化率可为「算不出来」**：载荷给 `changeRateAvailable: false`
//      时，这里显示那句话，不显示数字。
//   3. 本文件不使用 innerHTML 写入未经转义的内容、不使用 insertAdjacentHTML、
//      不执行 eval。
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.WorkbenchComparison = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // ---------------------------------------------------------------- 工具

  function isPlainObject(value) {
    return Boolean(value) && typeof value === "object" && !Array.isArray(value);
  }

  function ownString(value) {
    return String(value == null ? "" : value);
  }

  function ownNumber(value) {
    if (value === null || value === undefined || value === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  /** 一段窗口的说明文字（起止 + 时区），服务端给的窗口没标签时就说清起止。 */
  function windowText(window) {
    if (!isPlainObject(window)) return "";
    const label = ownString(window.label).trim();
    const start = ownString(window.start).trim();
    const end = ownString(window.end).trim();
    const timezone = ownString(window.timezone).trim();
    if (label) {
      return timezone ? `${label}（${timezone}）` : label;
    }
    const range = start && end ? `${start} ~ ${end}` : (start || end);
    if (!range) return "";
    return timezone ? `${range}（${timezone}）` : range;
  }

  /** 数值 + 单位。单位为空就不写单位（不编一个）。 */
  function valueText(value, unit) {
    if (value === null || value === undefined || value === "") return "—";
    const number = ownNumber(value);
    const text = number === null ? ownString(value) : String(number);
    const suffix = ownString(unit).trim();
    return suffix ? `${text} ${suffix}` : text;
  }

  // ---------------------------------------------------------------- 比较块

  /**
   * 画比较块。
   *
   * ``ctx.unit`` —— 这块区域的单位（用来给两期数值标单位）。
   *
   * **载荷里没有 ``comparison`` 就什么都不画**：区域没有比较口径时，
   * 页面上不该出现一个空的比较框（那会让人以为比较没算出来）。
   */
  function renderComparison(container, comparison, ctx) {
    if (!container || !isPlainObject(comparison)) return false;
    const options = isPlainObject(ctx) ? ctx : {};
    const unit = ownString(options.unit).trim();

    const root = document.createElement("div");
    root.className = "wbc-comparison";
    root.setAttribute("data-wbc-comparison", "1");
    root.setAttribute("data-wbc-comparison-kind", ownString(comparison.kind));
    root.setAttribute("data-wbc-comparison-alignment", ownString(comparison.alignment));
    root.setAttribute("data-wbc-comparison-cohort", ownString(comparison.cohort));

    const title = document.createElement("div");
    title.className = "wbc-comparison__title";
    title.setAttribute("data-wbc-comparison-label", "1");
    title.textContent = ownString(comparison.label) || "比较";
    root.appendChild(title);

    const rows = [
      { key: "current", label: "当前窗口", window: comparison.currentWindow, value: comparison.currentValue },
      { key: "comparison", label: "比较窗口", window: comparison.comparisonWindow, value: comparison.comparisonValue },
    ];
    rows.forEach(function (row) {
      const line = document.createElement("div");
      line.className = "wbc-comparison__row";
      line.setAttribute("data-wbc-comparison-" + row.key, "1");

      const name = document.createElement("span");
      name.className = "wbc-comparison__name";
      name.textContent = row.label;
      line.appendChild(name);

      const win = document.createElement("span");
      win.className = "wbc-comparison__window";
      win.setAttribute("data-wbc-comparison-" + row.key + "-window", "1");
      win.textContent = windowText(row.window);
      line.appendChild(win);

      const value = document.createElement("span");
      value.className = "wbc-comparison__value";
      value.setAttribute("data-wbc-comparison-" + row.key + "-value", "1");
      value.textContent = valueText(row.value, unit);
      line.appendChild(value);

      root.appendChild(line);
    });

    const diff = document.createElement("div");
    diff.className = "wbc-comparison__row";
    diff.setAttribute("data-wbc-comparison-difference", "1");
    const diffName = document.createElement("span");
    diffName.className = "wbc-comparison__name";
    diffName.textContent = "差值";
    diff.appendChild(diffName);
    const diffValue = document.createElement("span");
    diffValue.className = "wbc-comparison__value";
    diffValue.textContent = valueText(comparison.difference, unit);
    diff.appendChild(diffValue);
    root.appendChild(diff);

    // 变化率：**能算才给数字**。
    //
    // 载荷说 `changeRateAvailable: false` 时，这里显示它给的解释
    // （比如「比较期为 0，无法计算变化率。」），不补 0%、不补 100%。
    const rate = document.createElement("div");
    rate.className = "wbc-comparison__row";
    rate.setAttribute("data-wbc-comparison-rate", "1");
    const rateName = document.createElement("span");
    rateName.className = "wbc-comparison__name";
    rateName.textContent = "变化率";
    rate.appendChild(rateName);
    const rateValue = document.createElement("span");
    rateValue.className = "wbc-comparison__value";
    const available = comparison.changeRateAvailable !== false
      && ownNumber(comparison.changeRate) !== null;
    if (available) {
      const number = ownNumber(comparison.changeRate);
      rateValue.textContent = `${number}%`;
      rate.setAttribute("data-wbc-comparison-rate-available", "1");
    } else {
      rateValue.textContent = ownString(comparison.note) || "算不出来";
      rateValue.classList.add("wbc-comparison__value--missing");
      rate.setAttribute("data-wbc-comparison-rate-available", "0");
    }
    rate.appendChild(rateValue);
    root.appendChild(rate);

    if (comparison.note) {
      const note = document.createElement("div");
      note.className = "wbc-comparison__note";
      note.setAttribute("data-wbc-comparison-note", "1");
      note.textContent = ownString(comparison.note);
      root.appendChild(note);
    }

    container.appendChild(root);
    return true;
  }

  return {
    renderComparison,
    valueText,
    windowText,
  };
});
