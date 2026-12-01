// 前端「第四批组件渲染」独立模块（图片 / 图例 / 分隔线 / 留白 /
// 重复区 / 时间线 / 矩阵 / 透视表）。
//
// 这个文件刻意做成不依赖主工作台的独立模块：
//   - 浏览器：window.WorkbenchComponents（由协调者接入 workbench.html）
//   - Node 测试：require("../pages/workbench_components.js")，用 node --test 跑
//
// 它**只负责画**这八类组件，不取数、不改会话状态、不碰主工作台的菜单。
//
// ── 几条硬纪律 ────────────────────────────────────────────────
//   1. **0、null、缺失是三件事**：值为 0 显示 0；缺失显示服务端给的空值
//      标识（默认「—」），**绝不**拿 0 冒充「没测到」。
//   2. **图片加载失败显示 alt**，不画破图图标、也不崩整份报表。
//   3. **分隔线与留白没有卡片边框**：它们是布局元素，不是数据卡。
//   4. **透视总计来自服务端已绑定的汇总结果**：前端只画，不自己求和。
//
// 本文件不使用 innerHTML 写入未经转义的内容、不使用 insertAdjacentHTML、
// 不执行 eval。
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.WorkbenchComponents = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // ---------------------------------------------------------------- 工具

  /** HTML 转义。 */
  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isPlainObject(value) {
    return Boolean(value) && typeof value === "object" && !Array.isArray(value);
  }

  function asArray(value) {
    return Array.isArray(value) ? value : [];
  }

  function ownString(value) {
    return String(value == null ? "" : value);
  }

  /** 缺失值的显示文本（服务端没给就用默认的「—」）。 */
  const NULL_TEXT = "—";

  function nullTextOf(format) {
    if (!isPlainObject(format)) return NULL_TEXT;
    const text = ownString(format.nullText).trim();
    return text || NULL_TEXT;
  }

  /** 一格的显示串：服务端给了就用它的，否则按缺失处理。 */
  function cellText(display, format) {
    if (display == null || display === "") return nullTextOf(format);
    return ownString(display);
  }

  // ---------------------------------------------------------------- 图片

  /**
   * 图片。
   *
   * * 显示框的宽高来自载荷（服务端按区域定位算出来的）；
   * * ``fit`` → CSS ``object-fit``（CONTAIN 完整显示 / COVER 填满裁切）；
   * * **加载失败显示 alt**，其余板块不受影响。
   */
  function renderImage(container, region, ctx) {
    if (!container) return;
    const payload = (region && region.payload) || {};
    const alt = ownString(payload.alt);
    const fit = ownString(payload.fit).toUpperCase() === "COVER" ? "COVER" : "CONTAIN";
    const src = ownString(payload.src);
    const width = Number(payload.width) > 0 ? Number(payload.width) : "";
    const height = Number(payload.height) > 0 ? Number(payload.height) : "";
    const caption = ownString(payload.caption);

    const styleBits = [];
    if (width !== "") styleBits.push("width:" + width + "px");
    if (height !== "") styleBits.push("height:" + height + "px");
    styleBits.push("object-fit:" + (fit === "COVER" ? "cover" : "contain"));

    const figure = document.createElement("figure");
    figure.className = "wbc-image";
    figure.setAttribute("data-wbc-image", "1");
    figure.setAttribute("data-fit", fit);
    if (payload.assetValid === false) figure.setAttribute("data-asset-valid", "false");

    if (src) {
      const img = document.createElement("img");
      img.className = "wbc-image__img";
      img.setAttribute("alt", alt);
      img.setAttribute("data-wbc-image-img", "1");
      // **图片地址**：``src`` 必须真的设上 —— 不设的话
      // ``naturalWidth`` 恒为 0，图片**永远加载不出来**，
      // 而页面上还画着一个「看起来像图」的框。
      img.setAttribute("src", src);
      if (width !== "") img.style.width = width + "px";
      if (height !== "") img.style.height = height + "px";
      img.style.objectFit = fit === "COVER" ? "cover" : "contain";
      img.addEventListener("error", function () {
        // 加载失败：**显示 alt**，不画破图、不崩整份报表。
        figure.setAttribute("data-image-error", "true");
        if (img.parentNode) img.parentNode.removeChild(img);
        const fallback = document.createElement("div");
        fallback.className = "wbc-image__fallback";
        fallback.setAttribute("data-wbc-image-fallback", "1");
        fallback.textContent = alt || "图片暂时无法显示";
        if (figure.firstChild) figure.insertBefore(fallback, figure.firstChild);
        else figure.appendChild(fallback);
      });
      figure.appendChild(img);
    } else {
      // 资产没登记：直接画替代文本 + 明确提示。
      figure.setAttribute("data-asset-valid", "false");
      const fallback = document.createElement("div");
      fallback.className = "wbc-image__fallback";
      fallback.setAttribute("data-wbc-image-fallback", "1");
      fallback.textContent = alt || "图片暂时无法显示";
      figure.appendChild(fallback);
    }

    if (caption) {
      const captionEl = document.createElement("figcaption");
      captionEl.className = "wbc-image__caption";
      captionEl.setAttribute("data-wbc-image-caption", "1");
      captionEl.textContent = caption;
      figure.appendChild(captionEl);
    }
    container.appendChild(figure);
  }

  // ---------------------------------------------------------------- 图例

  /**
   * 独立图例。
   *
   * 只解释颜色与符号 —— **不联动**其它图表（协议：symbolRef 是注册符号）。
   */
  function renderLegend(container, region, ctx) {
    if (!container) return;
    const payload = (region && region.payload) || {};
    const items = asArray(payload.items).filter(isPlainObject);
    const list = document.createElement("ul");
    list.className = "wbc-legend";
    list.setAttribute("data-wbc-legend", "1");
    items.forEach(function (item, index) {
      const li = document.createElement("li");
      li.className = "wbc-legend__item";
      li.setAttribute("data-wbc-legend-item", ownString(item.label));
      li.setAttribute("data-legend-index", String(index));
      const swatch = document.createElement("span");
      swatch.className = "wbc-legend__swatch";
      swatch.setAttribute("data-wbc-legend-swatch", "1");
      const color = ownString(item.color).trim();
      if (color) swatch.style.backgroundColor = color;
      const symbol = ownString(item.symbolRef).trim();
      if (symbol) swatch.setAttribute("data-symbol", symbol);
      const label = document.createElement("span");
      label.className = "wbc-legend__label";
      label.textContent = ownString(item.label);
      li.appendChild(swatch);
      li.appendChild(label);
      list.appendChild(li);
    });
    container.appendChild(list);
  }

  // ---------------------------------------------------------------- 分隔线

  /**
   * 分隔线：水平或垂直。
   *
   * **没有数据、也没有卡片边框** —— 它是布局元素。
   */
  function renderDivider(container, region, ctx) {
    if (!container) return;
    const payload = (region && region.payload) || {};
    const orientation = ownString(payload.orientation).toUpperCase() === "VERTICAL"
      ? "VERTICAL" : "HORIZONTAL";
    const line = document.createElement("div");
    line.className = "wbc-divider" + (orientation === "VERTICAL" ? " wbc-divider--vertical" : "");
    line.setAttribute("data-wbc-divider", "1");
    line.setAttribute("data-orientation", orientation);
    container.appendChild(line);
  }

  // ---------------------------------------------------------------- 留白

  /**
   * 留白：真实占位。
   *
   * **没有边框、没有无数据说明** —— 它不是一张卡片。
   */
  function renderSpacer(container, region, ctx) {
    if (!container) return;
    const payload = (region && region.payload) || {};
    const size = isPlainObject(payload.size) ? payload.size : {};
    const pixels = Number(payload.pixels != null ? payload.pixels : size.value) || 0;
    const spacer = document.createElement("div");
    spacer.className = "wbc-spacer";
    spacer.setAttribute("data-wbc-spacer", "1");
    spacer.setAttribute("data-pixels", String(pixels));
    spacer.style.height = Math.max(0, pixels) + "px";
    container.appendChild(spacer);
  }

  // ---------------------------------------------------------------- 重复区

  /**
   * 重复区**自身**的正文（**兜底路径**）。
   *
   * 正常路径由展示模块（workbench_presentation.js）按组渲染子模板 ——
   * 组内子模板需要按组换载荷、还要跟别的叶子一样参与排版，
   * 只有展示模块做得到。
   *
   * 这里画的是**兜底**：展示模块没加载时，至少把「分了几组、每组是谁」
   * 说清楚，不留一个空盒子。
   */
  function renderRepeater(container, region, ctx) {
    if (!container) return;
    const payload = (region && region.payload) || {};
    const groups = asArray(payload.groups).filter(isPlainObject);
    const groupFields = asArray(payload.groupFields).map(ownString);
    const holder = document.createElement("div");
    holder.className = "wbc-repeater";
    holder.setAttribute("data-wbc-repeater", "1");
    holder.setAttribute("data-group-count", String(groups.length));
    holder.setAttribute("data-group-fields", groupFields.join(","));
    groups.forEach(function (group, index) {
      const groupEl = document.createElement("section");
      groupEl.className = "wbc-repeater-group";
      groupEl.setAttribute("data-wbc-repeater-group", "1");
      groupEl.setAttribute("data-group-index", String(index));
      groupEl.setAttribute("data-group-key", ownString(group.key));
      const values = isPlainObject(group.values) ? group.values : {};
      const parts = groupFields
        .map(function (field) { return ownString(values[field]).trim(); })
        .filter(Boolean);
      const label = parts.length ? parts.join(" / ") : ownString(group.key).trim();
      if (label) {
        const labelEl = document.createElement("div");
        labelEl.className = "wbc-repeater-group__label";
        labelEl.setAttribute("data-wbc-repeater-group-label", "1");
        labelEl.textContent = label;
        groupEl.appendChild(labelEl);
      }
      holder.appendChild(groupEl);
    });
    if (!groups.length) {
      const empty = document.createElement("div");
      empty.className = "wbc-diagnostics";
      empty.setAttribute("data-wbc-repeater-empty", "1");
      empty.textContent = "重复区没有取到分组数据。";
      holder.appendChild(empty);
    }
    container.appendChild(holder);
  }

  // ---------------------------------------------------------------- 时间线

  /**
   * 时间线：按时间排列的事件序列。
   *
   * 同一时刻的事件**都保留**；认不出来的时间走服务端给的诊断，
   * 这里只把诊断显示出来（不按字符串排序）。
   */
  function renderTimeline(container, region, ctx) {
    if (!container) return;
    const payload = (region && region.payload) || {};
    const events = asArray(payload.events).filter(isPlainObject);
    const list = document.createElement("ol");
    list.className = "wbc-timeline";
    list.setAttribute("data-wbc-timeline", "1");
    list.setAttribute("data-event-count", String(events.length));
    events.forEach(function (event, index) {
      const li = document.createElement("li");
      li.className = "wbc-timeline__item";
      li.setAttribute("data-wbc-timeline-item", "1");
      li.setAttribute("data-event-index", String(index));
      const time = document.createElement("div");
      time.className = "wbc-timeline__time";
      time.setAttribute("data-wbc-timeline-time", "1");
      time.textContent = ownString(event.timeDisplay || event.time);
      const label = document.createElement("div");
      label.className = "wbc-timeline__label";
      label.setAttribute("data-wbc-timeline-label", "1");
      label.textContent = ownString(event.label);
      li.appendChild(time);
      li.appendChild(label);
      if (ownString(event.category)) {
        const category = document.createElement("div");
        category.className = "wbc-timeline__category";
        category.setAttribute("data-wbc-timeline-category", "1");
        category.textContent = ownString(event.category);
        li.appendChild(category);
      }
      list.appendChild(li);
    });
    container.appendChild(list);

    const diagnostics = asArray(payload.diagnostics).filter(isPlainObject);
    if (diagnostics.length) {
      const box = document.createElement("div");
      box.className = "wbc-diagnostics";
      box.setAttribute("data-wbc-diagnostics", "1");
      diagnostics.forEach(function (item) {
        const line = document.createElement("div");
        line.setAttribute("data-wbc-diagnostic", ownString(item.code));
        line.textContent = ownString(item.message);
        box.appendChild(line);
      });
      container.appendChild(box);
    }
  }

  // ---------------------------------------------------------------- 矩阵

  /**
   * 矩阵：两个维度交叉。
   *
   * 0 显示 0；缺失显示空值标识（**不显示 0**）。
   */
  function renderMatrix(container, region, ctx) {
    if (!container) return;
    const payload = (region && region.payload) || {};
    const format = isPlainObject(payload.format) ? payload.format : {};
    const columns = asArray(payload.columns).map(ownString);
    const rows = asArray(payload.rows).filter(isPlainObject);

    const table = document.createElement("table");
    table.className = "wbc-matrix";
    table.setAttribute("data-wbc-matrix", "1");
    table.setAttribute("data-row-count", String(rows.length));
    table.setAttribute("data-column-count", String(columns.length));

    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    const corner = document.createElement("th");
    corner.className = "wbc-matrix__corner";
    corner.textContent = ownString(payload.rowFieldRef || "行");
    headRow.appendChild(corner);
    columns.forEach(function (column) {
      const th = document.createElement("th");
      th.className = "wbc-matrix__head";
      th.setAttribute("data-wbc-matrix-column", column);
      th.textContent = column;
      headRow.appendChild(th);
    });
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    rows.forEach(function (row) {
      const tr = document.createElement("tr");
      tr.setAttribute("data-wbc-matrix-row", ownString(row.row));
      const rowHead = document.createElement("th");
      rowHead.className = "wbc-matrix__row-head";
      rowHead.textContent = ownString(row.row);
      tr.appendChild(rowHead);
      asArray(row.cells).forEach(function (cell) {
        const td = document.createElement("td");
        td.className = "wbc-matrix__cell";
        td.setAttribute("data-wbc-matrix-cell", ownString(cell.row) + "|" + ownString(cell.column));
        td.setAttribute("data-cell-state", ownString(cell.state || "OK"));
        td.textContent = cellText(cell.display, format);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    container.appendChild(table);

    const diagnostics = asArray(payload.diagnostics).filter(isPlainObject);
    if (diagnostics.length) {
      const box = document.createElement("div");
      box.className = "wbc-diagnostics";
      box.setAttribute("data-wbc-diagnostics", "1");
      diagnostics.forEach(function (item) {
        const line = document.createElement("div");
        line.setAttribute("data-wbc-diagnostic", ownString(item.code));
        line.textContent = ownString(item.message);
        box.appendChild(line);
      });
      container.appendChild(box);
    }
  }

  // ---------------------------------------------------------------- 透视表

  /**
   * 透视表：多级行维度、列维度、多个指标值。
   *
   * **总计来自服务端已绑定的汇总结果** —— 前端只画服务端给的数，
   * 绝不自己把明细加起来。
   */
  function renderPivotTable(container, region, ctx) {
    if (!container) return;
    const payload = (region && region.payload) || {};
    const formats = isPlainObject(payload.formats) ? payload.formats : {};
    const valueFields = asArray(payload.valueFields).map(ownString);
    const rowDimensions = asArray(payload.rowDimensions).map(ownString);
    const columns = asArray(payload.columns).filter(isPlainObject);
    const rows = asArray(payload.rows).filter(isPlainObject);
    const showRowTotals = payload.showRowTotals === true;
    const showColumnTotals = payload.showColumnTotals === true;

    const table = document.createElement("table");
    table.className = "wbc-pivot";
    table.setAttribute("data-wbc-pivot", "1");
    table.setAttribute("data-row-count", String(rows.length));
    table.setAttribute("data-show-row-totals", showRowTotals ? "1" : "0");
    table.setAttribute("data-show-column-totals", showColumnTotals ? "1" : "0");

    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    const corner = document.createElement("th");
    corner.className = "wbc-pivot__corner";
    corner.textContent = rowDimensions.join(" / ") || "行";
    headRow.appendChild(corner);
    columns.forEach(function (column) {
      const th = document.createElement("th");
      th.className = "wbc-pivot__head";
      th.setAttribute("data-wbc-pivot-column", ownString(column.column));
      th.textContent = ownString(column.column);
      headRow.appendChild(th);
    });
    if (showRowTotals) {
      const th = document.createElement("th");
      th.className = "wbc-pivot__head wbc-pivot__head--total";
      th.setAttribute("data-wbc-pivot-total-head", "row");
      th.textContent = "行总计";
      headRow.appendChild(th);
    }
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    rows.forEach(function (row) {
      const tr = document.createElement("tr");
      tr.setAttribute("data-wbc-pivot-row", ownString(row.key));
      const rowHead = document.createElement("th");
      rowHead.className = "wbc-pivot__row-head";
      const values = isPlainObject(row.values) ? row.values : {};
      rowHead.textContent = rowDimensions
        .map(function (dim) { return ownString(values[dim]); })
        .filter(Boolean)
        .join(" / ");
      tr.appendChild(rowHead);
      asArray(row.cells).forEach(function (cell) {
        const td = document.createElement("td");
        td.className = "wbc-pivot__cell";
        td.setAttribute("data-wbc-pivot-cell", ownString(row.key) + "|" + ownString(cell.column));
        const cellValues = isPlainObject(cell.values) ? cell.values : {};
        const displays = isPlainObject(cell.displayValues) ? cell.displayValues : {};
        const states = isPlainObject(cell.states) ? cell.states : {};
        valueFields.forEach(function (field) {
          const wrap = document.createElement("div");
          wrap.className = "wbc-pivot__value";
          wrap.setAttribute("data-wbc-pivot-value", field);
          wrap.setAttribute("data-cell-state", ownString(states[field] || "OK"));
          wrap.textContent = cellText(displays[field], formats[field]);
          td.appendChild(wrap);
        });
        tr.appendChild(td);
      });
      if (showRowTotals) {
        const td = document.createElement("td");
        td.className = "wbc-pivot__cell wbc-pivot__cell--total";
        td.setAttribute("data-wbc-pivot-row-total", ownString(row.key));
        const totals = isPlainObject(row.totals) ? row.totals : {};
        const totalsDisplay = isPlainObject(totals.displayValues) ? totals.displayValues : {};
        valueFields.forEach(function (field) {
          const wrap = document.createElement("div");
          wrap.className = "wbc-pivot__value";
          wrap.setAttribute("data-wbc-pivot-total-value", field);
          wrap.textContent = cellText(totalsDisplay[field], formats[field]);
          td.appendChild(wrap);
        });
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    });

    if (showColumnTotals) {
      const tr = document.createElement("tr");
      tr.className = "wbc-pivot__total-row";
      tr.setAttribute("data-wbc-pivot-total-row", "1");
      const th = document.createElement("th");
      th.className = "wbc-pivot__row-head";
      th.textContent = "列总计";
      tr.appendChild(th);
      columns.forEach(function (column) {
        const td = document.createElement("td");
        td.className = "wbc-pivot__cell wbc-pivot__cell--total";
        td.setAttribute("data-wbc-pivot-column-total", ownString(column.column));
        const totals = isPlainObject(column.totals) ? column.totals : {};
        const totalsDisplay = isPlainObject(totals.displayValues) ? totals.displayValues : {};
        valueFields.forEach(function (field) {
          const wrap = document.createElement("div");
          wrap.className = "wbc-pivot__value";
          wrap.setAttribute("data-wbc-pivot-total-value", field);
          wrap.textContent = cellText(totalsDisplay[field], formats[field]);
          td.appendChild(wrap);
        });
        tr.appendChild(td);
      });
      if (showRowTotals) {
        const td = document.createElement("td");
        td.className = "wbc-pivot__cell wbc-pivot__cell--total";
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }

    table.appendChild(tbody);
    container.appendChild(table);

    const notes = asArray(payload.notes).filter(function (item) {
      return ownString(item).trim();
    });
    if (notes.length) {
      const box = document.createElement("div");
      box.className = "wbc-pivot__notes";
      box.setAttribute("data-wbc-pivot-notes", "1");
      notes.forEach(function (note) {
        const line = document.createElement("div");
        line.textContent = ownString(note);
        box.appendChild(line);
      });
      container.appendChild(box);
    }
  }

  return {
    renderImage,
    renderLegend,
    renderDivider,
    renderSpacer,
    renderRepeater,
    renderTimeline,
    renderMatrix,
    renderPivotTable,
    escapeHtml,
    nullTextOf,
  };
});
