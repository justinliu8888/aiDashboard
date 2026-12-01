// 前端「第五批参数面板」独立模块。
//
// 这个文件刻意做成不依赖主工作台的独立模块：
//   - 浏览器：window.WorkbenchParameters（由 workbench.html 引入）
//   - Node 测试：require("../pages/workbench_parameters.js")，用 node --test 跑
//
// 它**只负责画**参数面板与收集面板上的输入：
//   - 参数清单、类型、约束、当前生效值、模板默认值 —— 全部来自**服务端载荷**；
//   - 「应用」按钮把面板上的取值交给主工作台，由主工作台发请求；
//   - 「应用后自动生效」（ON_CHANGE）时，值一变就通知主工作台（带防抖）。
//
// ── 几条硬纪律 ────────────────────────────────────────────────
//   1. **服务端说，客户端画**：取值域、单位、当前值、允许范围都读载荷，
//      前端不猜、不硬编码。
//   2. **面板上的输入不是已生效的值**：未点「应用」前，页面显示的仍是
//      **上一次已提交**的快照（服务端给的 currentValue）。
//   3. **只读不靠前端禁用**：服务端会再校验一次；前端只是先提示。
//   4. 本文件不使用 innerHTML 写入未经转义的内容、不使用 insertAdjacentHTML、
//      不执行 eval。
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.WorkbenchParameters = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // ---------------------------------------------------------------- 工具

  function isPlainObject(value) {
    return Boolean(value) && typeof value === "object" && !Array.isArray(value);
  }

  function asArray(value) {
    return Array.isArray(value) ? value : [];
  }

  function ownString(value) {
    return String(value == null ? "" : value);
  }

  function ownNumber(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  /** 面板的应用方式。 */
  const APPLY_MODE_SUBMIT = "ON_SUBMIT";
  const APPLY_MODE_CHANGE = "ON_CHANGE";

  /** ON_CHANGE 的防抖间隔（毫秒）—— 连续输入不逐字发请求。 */
  const CHANGE_DEBOUNCE_MS = 400;

  /**
   * 一个参数的**显示值**：优先用当前生效值；没有就用模板默认值；
   * 都没有就按类型给空串（不编一个假值）。
   */
  function currentValueOf(item) {
    if (item.currentValue !== undefined && item.currentValue !== null) {
      return item.currentValue;
    }
    if (item.defaultValue !== undefined && item.defaultValue !== null) {
      return item.defaultValue;
    }
    return "";
  }

  /** 取值显示成输入框里的字符串。 */
  function inputTextOf(item) {
    const value = currentValueOf(item);
    if (Array.isArray(value)) return value.join(", ");
    if (value === true) return "true";
    if (value === false) return "false";
    return ownString(value);
  }

  /**
   * 客户端的**预校验**（服务端还会再校验一次）。
   *
   * 返回空串表示没问题；否则返回一句能直接显示的中文提示。
   */
  function validateValue(item, raw) {
    const type = ownString(item.type).toUpperCase();
    const label = ownString(item.label || item.name);
    const constraints = isPlainObject(item.constraints) ? item.constraints : {};
    const text = ownString(raw).trim();
    if (!text) {
      if (item.required) return `「${label}」是必填项，不能为空。`;
      return "";
    }
    if (type === "INTEGER" || type === "NUMBER") {
      const number = ownNumber(text);
      if (number === null) return `「${label}」要的是数字。`;
      if (type === "INTEGER" && number !== Math.trunc(number)) {
        return `「${label}」要的是整数。`;
      }
      const min = ownNumber(constraints.minimum);
      const max = ownNumber(constraints.maximum);
      const low = min === null ? "-∞" : String(min);
      const high = max === null ? "∞" : String(max);
      if (min !== null && number < min) {
        return `「${label}」的值 ${number} 小于允许范围 ${low} ~ ${high}。`;
      }
      if (max !== null && number > max) {
        return `「${label}」的值 ${number} 大于允许范围 ${low} ~ ${high}。`;
      }
      return "";
    }
    if (type === "ENUM") {
      const allowed = asArray(constraints.allowedValues).map(ownString);
      if (allowed.length && allowed.indexOf(text) < 0) {
        return `「${label}」的值必须是：${allowed.join("、")}。`;
      }
      return "";
    }
    if (type === "MULTI_ENUM") {
      const allowed = asArray(constraints.allowedValues).map(ownString);
      const picked = text.split(",").map(function (item) { return item.trim(); })
        .filter(function (item) { return item; });
      if (allowed.length) {
        const outside = picked.filter(function (item) { return allowed.indexOf(item) < 0; });
        if (outside.length) {
          return `「${label}」的值 ${outside.join("、")} 不在允许范围：${allowed.join("、")}。`;
        }
      }
      const maxItems = ownNumber(constraints.maxItems);
      if (maxItems !== null && picked.length > maxItems) {
        return `「${label}」选了 ${picked.length} 项，最多 ${maxItems} 项。`;
      }
      return "";
    }
    return "";
  }

  /** 把输入框里的字符串按参数类型转回值。 */
  function parseValue(item, raw) {
    const type = ownString(item.type).toUpperCase();
    const text = ownString(raw).trim();
    if (!text) return null;
    if (type === "INTEGER") {
      const number = ownNumber(text);
      return number === null ? null : Math.trunc(number);
    }
    if (type === "NUMBER") {
      const number = ownNumber(text);
      return number === null ? null : number;
    }
    if (type === "BOOLEAN") {
      const lowered = text.toLowerCase();
      if (lowered === "true" || lowered === "是" || lowered === "1") return true;
      if (lowered === "false" || lowered === "否" || lowered === "0") return false;
      return null;
    }
    if (type === "MULTI_ENUM") {
      return text.split(",").map(function (item) { return item.trim(); })
        .filter(function (item) { return item; });
    }
    if (type === "OBJECT_SET") {
      try {
        return JSON.parse(text);
      } catch (e) {
        return null;
      }
    }
    return text;
  }

  // ---------------------------------------------------------------- 面板

  /**
   * 画参数面板。
   *
   * * 参数清单来自载荷（``payload.parameters``）；
   * * 每个参数一行：标签 + 输入 + 当前生效值 + 模板默认值；
   * * 底部一个「应用」按钮（ON_SUBMIT）或自动生效提示（ON_CHANGE）；
   * * 错误提示就地显示（不弹 toast），失败时**保留用户输入**。
   *
   * ``ctx.onApply(values, meta)`` —— 主工作台给的回调：把取值发出去。
   * ``ctx.onStatus(text, isError)`` —— 状态回显（更新中 / 成功 / 失败）。
   */
  function renderParameterPanel(container, region, ctx) {
    if (!container) return;
    const options = isPlainObject(ctx) ? ctx : {};
    const payload = (region && region.payload) || {};
    const items = asArray(payload.parameters);
    const applyMode = ownString(payload.applyMode || APPLY_MODE_SUBMIT).toUpperCase();
    const targetRegionIds = asArray(payload.targetRegionIds).map(ownString);

    const root = document.createElement("div");
    root.className = "wbc-params";
    root.setAttribute("data-wbc-params", "1");
    root.setAttribute("data-wbc-params-apply-mode", applyMode);

    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "wbc-params__empty";
      empty.setAttribute("data-wbc-params-empty", "1");
      empty.textContent = "这份报表还没有登记任何参数。";
      root.appendChild(empty);
      container.appendChild(root);
      return;
    }

    const rows = document.createElement("div");
    rows.className = "wbc-params__rows";

    items.forEach(function (item) {
      if (!isPlainObject(item)) return;
      const name = ownString(item.name);
      const label = ownString(item.label || name);
      const type = ownString(item.type).toUpperCase();
      const editable = item.editable !== false;

      const row = document.createElement("div");
      row.className = "wbc-params__row";
      row.setAttribute("data-wbc-param-row", name);

      const labelNode = document.createElement("label");
      labelNode.className = "wbc-params__label";
      labelNode.setAttribute("for", "wbc-param-" + name);
      labelNode.textContent = label + (item.required ? " *" : "");
      row.appendChild(labelNode);

      let input;
      if (type === "ENUM" && asArray(item.optionValues).length) {
        input = document.createElement("select");
        asArray(item.optionValues).forEach(function (option) {
          const node = document.createElement("option");
          node.value = ownString(option);
          node.textContent = ownString(option);
          input.appendChild(node);
        });
        input.value = inputTextOf(item);
      } else if (type === "BOOLEAN") {
        input = document.createElement("select");
        [["true", "是"], ["false", "否"]].forEach(function (pair) {
          const node = document.createElement("option");
          node.value = pair[0];
          node.textContent = pair[1];
          input.appendChild(node);
        });
        input.value = ownString(currentValueOf(item)) === "true" ? "true" : "false";
      } else {
        input = document.createElement("input");
        input.type = type === "NUMBER" || type === "INTEGER" ? "number" : "text";
        input.value = inputTextOf(item);
      }
      input.className = "wbc-params__input";
      input.id = "wbc-param-" + name;
      input.setAttribute("data-wbc-param", name);
      input.setAttribute("data-wbc-param-type", type);
      if (!editable) {
        input.disabled = true;
        input.setAttribute("data-wbc-param-readonly", "1");
      }
      const constraints = isPlainObject(item.constraints) ? item.constraints : {};
      if (constraints.minimum !== undefined && constraints.minimum !== null) {
        input.setAttribute("min", ownString(constraints.minimum));
      }
      if (constraints.maximum !== undefined && constraints.maximum !== null) {
        input.setAttribute("max", ownString(constraints.maximum));
      }
      row.appendChild(input);

      const current = document.createElement("span");
      current.className = "wbc-params__current";
      current.setAttribute("data-wbc-param-current", name);
      const currentText = currentValueOf(item);
      current.textContent = currentText === "" ? "（当前无值）" : "当前：" + ownString(currentText);
      row.appendChild(current);

      if (item.defaultValue !== undefined && item.defaultValue !== null) {
        const fallback = document.createElement("span");
        fallback.className = "wbc-params__default";
        fallback.setAttribute("data-wbc-param-default", name);
        fallback.textContent = "默认：" + ownString(item.defaultValue);
        row.appendChild(fallback);
      }

      const error = document.createElement("div");
      error.className = "wbc-params__error";
      error.setAttribute("data-wbc-param-error", name);
      error.hidden = true;
      row.appendChild(error);

      rows.appendChild(row);
    });

    root.appendChild(rows);

    const foot = document.createElement("div");
    foot.className = "wbc-params__foot";

    if (applyMode === APPLY_MODE_SUBMIT) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "wbc-params__apply";
      button.setAttribute("data-wbc-params-apply", "1");
      button.textContent = "应用";
      button.addEventListener("click", function () { submit(); });
      foot.appendChild(button);
    } else {
      const hint = document.createElement("span");
      hint.className = "wbc-params__auto";
      hint.setAttribute("data-wbc-params-auto", "1");
      hint.textContent = "参数变化后自动生效。";
      foot.appendChild(hint);
    }

    if (targetRegionIds.length) {
      const targets = document.createElement("span");
      targets.className = "wbc-params__targets";
      targets.setAttribute("data-wbc-params-targets", targetRegionIds.join(","));
      targets.textContent = "作用区域：" + targetRegionIds.length + " 个";
      foot.appendChild(targets);
    }

    const status = document.createElement("span");
    status.className = "wbc-params__status";
    status.setAttribute("data-wbc-params-status", "1");
    foot.appendChild(status);
    root.appendChild(foot);

    container.appendChild(root);

    // ---- 收集与提交 ----

    function collect() {
      const values = {};
      const problems = [];
      items.forEach(function (item) {
        if (!isPlainObject(item)) return;
        const name = ownString(item.name);
        const node = root.querySelector('[data-wbc-param="' + name + '"]');
        if (!node) return;
        // **只读参数不提交**。
        //
        // 服务端对只读参数是**直接拒绝**的（不是忽略），所以把它一起
        // 提交上去，整次应用都会被拒 —— 面板就永远改不动别的参数。
        // 这里不提交，服务端那一侧仍然是第二道防线。
        if (item.editable === false) return;
        const raw = ownString(node.value);
        const message = validateValue(item, raw);
        const errorNode = root.querySelector('[data-wbc-param-error="' + name + '"]');
        if (errorNode) {
          errorNode.textContent = message;
          errorNode.hidden = !message;
        }
        if (message) {
          problems.push({ name: name, message: message });
          return;
        }
        if (!raw) return;
        values[name] = parseValue(item, raw);
      });
      return { values: values, problems: problems };
    }

    function setStatus(text, isError) {
      status.textContent = ownString(text);
      status.setAttribute("data-wbc-params-status-error", isError ? "1" : "0");
    }

    function submit() {
      const collected = collect();
      if (collected.problems.length) {
        setStatus(collected.problems[0].message, true);
        return;
      }
      setStatus("正在应用…", false);
      if (typeof options.onApply === "function") {
        options.onApply(collected.values, {
          regionId: region && region.regionId,
          applyMode: applyMode,
        });
      }
    }

    // ON_CHANGE：值一变就自动应用（**带防抖** —— 连续输入不逐字发请求）。
    let timer = null;
    items.forEach(function (item) {
      if (!isPlainObject(item)) return;
      const name = ownString(item.name);
      const node = root.querySelector('[data-wbc-param="' + name + '"]');
      if (!node) return;
      node.addEventListener("change", function () {
        if (applyMode !== APPLY_MODE_CHANGE) return;
        if (timer) clearTimeout(timer);
        timer = setTimeout(function () { submit(); }, CHANGE_DEBOUNCE_MS);
      });
    });
  }

  return {
    APPLY_MODE_CHANGE,
    APPLY_MODE_SUBMIT,
    CHANGE_DEBOUNCE_MS,
    currentValueOf,
    inputTextOf,
    parseValue,
    renderParameterPanel,
    validateValue,
  };
});
