// 前端「第六批打印排版与导出」独立模块。
//
// 这个文件刻意做成不依赖主工作台的独立模块：
//   - 浏览器：window.WorkbenchExport（由 workbench.html 引入）
//   - Node 测试：require("../pages/workbench_export.js")，用 node --test 跑
//
// 它负责两件事：
//   1. **画打印专属组件**（页眉 / 页脚 / 目录 / 分页）—— 网页编辑区要能
//      认出这些区域的用途，**不把它们当成普通数据空卡片**。
//   2. **画打印预览与导出面板** —— 格式选择、任务状态、下载入口。
//
// ── 几条硬纪律 ────────────────────────────────────────────────
//   1. **服务端说，客户端画**：支持哪些格式、哪些组件会降级，全部读
//      服务端给的能力矩阵（/api/export-capabilities），前端不硬编码。
//   2. **页面上的输入不是已生效的值**：未点「导出」前不建任务。
//   3. **失败要说清原因并给重试入口**：不吞错误、不假装成功。
//   4. 本文件不使用 innerHTML 写入未经转义的内容、不使用 insertAdjacentHTML、
//      不执行 eval。
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.WorkbenchExport = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // ---------------------------------------------------------------- 工具

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function ownString(value) {
    return String(value == null ? "" : value);
  }

  function asArray(value) {
    return Array.isArray(value) ? value : [];
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = ownString(text);
    return node;
  }

  // ---------------------------------------------------------------- 打印组件

  /**
   * 页眉区域：网页里显示成「打印页眉」条，**标清它的用途**。
   */
  function renderPageHeader(container, region, ctx) {
    const payload = (region && region.payload) || {};
    const title = ownString(payload.title || (region && region.name) || "页眉");
    container.innerHTML = "";
    const bar = el("div", "wbe-print-bar wbe-print-header");
    bar.appendChild(el("span", "wbe-print-tag", "打印页眉"));
    bar.appendChild(el("span", "wbe-print-text", title));
    container.appendChild(bar);
    if (payload.logoAssetRef) {
      container.appendChild(el("div", "wbe-print-note", "企业标识：" + payload.logoAssetRef));
    }
  }

  /**
   * 页脚区域：标清用途 + 是否带页码。
   */
  function renderPageFooter(container, region, ctx) {
    const payload = (region && region.payload) || {};
    const content = ownString(payload.content || "");
    container.innerHTML = "";
    const bar = el("div", "wbe-print-bar wbe-print-footer");
    bar.appendChild(el("span", "wbe-print-tag", "打印页脚"));
    bar.appendChild(el("span", "wbe-print-text", content || "（未设置内容）"));
    if (payload.showPageNumber) {
      bar.appendChild(el("span", "wbe-print-note", "显示页码"));
    }
    container.appendChild(bar);
  }

  /**
   * 目录区域：网页里显示**章节清单**（页码由分页结果算出，网页预览里
   * 还没有分页结果，所以这里不写页码 —— 不编一个假页码）。
   */
  function renderToc(container, region, ctx) {
    const payload = (region && region.payload) || {};
    container.innerHTML = "";
    const wrap = el("div", "wbe-print-bar wbe-print-toc");
    wrap.appendChild(el("span", "wbe-print-tag", "自动目录"));
    const ids = asArray(payload.includedRegionIds);
    const roles = asArray(payload.includedRoles);
    const note = el(
      "div",
      "wbe-print-note",
      ids.length
        ? "已登记章节：" + ids.length + " 个区域（页码按分页结果生成）"
        : roles.length
          ? "按区域角色收录：" + roles.join("、") + "（页码按分页结果生成）"
          : "按章节标题层级自动收录（页码按分页结果生成）",
    );
    wrap.appendChild(note);
    container.appendChild(wrap);
  }

  /**
   * 独立分页组件：网页里显示成一条「分页」标记。
   */
  function renderPageBreak(container, region, ctx) {
    container.innerHTML = "";
    const bar = el("div", "wbe-print-bar wbe-print-break");
    bar.appendChild(el("span", "wbe-print-tag", "分页"));
    bar.appendChild(el("span", "wbe-print-text", "从这里开始新的一页"));
    container.appendChild(bar);
  }

  // ---------------------------------------------------------------- 导出面板

  const DEFAULT_FORMATS = ["PDF", "XLSX", "HTML", "DOCX"];

  /**
   * 逐格式能力矩阵 → 每个格式的支持说明（**读服务端给的矩阵**，不硬编码）。
   */
  function formatSummary(matrix, fmt) {
    if (!Array.isArray(matrix) || !matrix.length) return "";
    const rows = matrix.filter((row) => row && row[fmt]);
    const native = rows.filter((row) => row[fmt] === "NATIVE").length;
    const fallback = rows.filter((row) => row[fmt] === "STATIC_FALLBACK");
    const unsupported = rows.filter((row) => row[fmt] === "UNSUPPORTED");
    const parts = [];
    parts.push("原生支持 " + native + " 类组件");
    if (fallback.length) {
      parts.push(
        "登记降级 " +
          fallback.length +
          " 类（" +
          fallback.map((row) => row.componentType).join("、") +
          "）",
      );
    }
    if (unsupported.length) {
      parts.push(
        "不支持 " +
          unsupported.length +
          " 类（" +
          unsupported.map((row) => row.componentType).join("、") +
          "）",
      );
    }
    return parts.join("；");
  }

  /**
   * 画导出面板。
   *
   * ctx = {
   *   capabilities: {formats, matrix},
   *   draftId, sessionId,
   *   createTask(payload) -> Promise<task>,
   *   getTask(taskId) -> Promise<task>,
   *   listTasks() -> Promise<{tasks}>,
   *   retryTask(taskId) -> Promise<task>,
   *   downloadUrl(taskId) -> string,
   *   onStatus(text, isError) -> void,
   * }
   */
  function renderExportPanel(container, ctx) {
    const options = ctx || {};
    container.innerHTML = "";
    const capabilities = options.capabilities || {};
    const formats = asArray(capabilities.formats).length
      ? asArray(capabilities.formats)
      : DEFAULT_FORMATS;

    // -- 格式 ---------------------------------------------------------
    const formatRow = el("div", "wbe-export-row");
    formatRow.appendChild(el("label", "wbe-export-label", "输出格式"));
    const formatSelect = el("select", "wbe-export-select");
    formatSelect.id = "wbe-export-format";
    formats.forEach((fmt) => {
      const option = el("option", "", fmt);
      option.value = fmt;
      formatSelect.appendChild(option);
    });
    formatSelect.value = formats.indexOf("PDF") >= 0 ? "PDF" : formats[0];
    formatRow.appendChild(formatSelect);
    container.appendChild(formatRow);

    const matrixNote = el("div", "wbe-export-note");
    matrixNote.id = "wbe-export-matrix-note";
    container.appendChild(matrixNote);

    function refreshMatrixNote() {
      const fmt = formatSelect.value;
      matrixNote.textContent = formatSummary(capabilities.matrix, fmt);
    }
    formatSelect.addEventListener("change", refreshMatrixNote);
    refreshMatrixNote();

    // -- 文件名模板 ----------------------------------------------------
    const nameRow = el("div", "wbe-export-row");
    nameRow.appendChild(el("label", "wbe-export-label", "文件名模板"));
    const nameInput = el("input", "wbe-export-input");
    nameInput.id = "wbe-export-filename";
    nameInput.type = "text";
    nameInput.placeholder = "例如：机房日报-{date}";
    nameRow.appendChild(nameInput);
    container.appendChild(nameRow);

    // -- 隐藏区域 ------------------------------------------------------
    const hiddenRow = el("div", "wbe-export-row");
    const hiddenLabel = el("label", "wbe-export-check");
    const hiddenInput = el("input", "");
    hiddenInput.type = "checkbox";
    hiddenInput.id = "wbe-export-include-hidden";
    hiddenLabel.appendChild(hiddenInput);
    hiddenLabel.appendChild(el("span", "", "包含隐藏区域"));
    hiddenRow.appendChild(hiddenLabel);
    container.appendChild(hiddenRow);

    // -- 不支持组件策略 ------------------------------------------------
    const policyRow = el("div", "wbe-export-row");
    policyRow.appendChild(el("label", "wbe-export-label", "不支持的组件"));
    const policySelect = el("select", "wbe-export-select");
    policySelect.id = "wbe-export-policy";
    [
      { value: "ERROR", label: "报错（不静默丢弃）" },
      { value: "REGISTERED_STATIC_FALLBACK", label: "用登记过的静态降级" },
    ].forEach((item) => {
      const option = el("option", "", item.label);
      option.value = item.value;
      policySelect.appendChild(option);
    });
    policySelect.value = "ERROR";
    policyRow.appendChild(policySelect);
    container.appendChild(policyRow);

    // -- 动作 ----------------------------------------------------------
    const actionRow = el("div", "wbe-export-row");
    const exportButton = el("button", "wbe-export-button", "开始导出");
    exportButton.id = "wbe-export-start";
    exportButton.type = "button";
    actionRow.appendChild(exportButton);
    container.appendChild(actionRow);

    const status = el("div", "wbe-export-status");
    status.id = "wbe-export-status";
    container.appendChild(status);

    const list = el("div", "wbe-export-list");
    list.id = "wbe-export-list";
    container.appendChild(list);

    function setStatus(text, isError) {
      status.textContent = ownString(text);
      status.className = "wbe-export-status" + (isError ? " is-error" : "");
      if (typeof options.onStatus === "function") options.onStatus(text, !!isError);
    }

    function renderTasks(tasks) {
      list.innerHTML = "";
      let pending = false;
      asArray(tasks).forEach((task) => {
        if (!task || !task.taskId) return;
        const state = ownString(task.state);
        if (state === "PENDING" || state === "RUNNING") pending = true;
        const row = el("div", "wbe-export-task");
        row.setAttribute("data-wbe-task", task.taskId);
        row.setAttribute("data-wbe-state", ownString(task.state));
        row.appendChild(
          el(
            "span",
            "wbe-export-task-title",
            ownString(task.format) + " · " + ownString(task.fileName || "（生成中）"),
          ),
        );
        row.appendChild(el("span", "wbe-export-task-state", ownString(task.state)));
        if (task.state === "SUCCEEDED") {
          const link = el("a", "wbe-export-download", "下载");
          link.href =
            typeof options.downloadUrl === "function"
              ? options.downloadUrl(task.taskId)
              : "#";
          link.setAttribute("data-wbe-download", task.taskId);
          link.setAttribute("download", ownString(task.fileName || ""));
          row.appendChild(link);
        }
        if (task.state === "FAILED" && typeof options.retryTask === "function") {
          const retry = el("button", "wbe-export-retry", "重试");
          retry.type = "button";
          retry.setAttribute("data-wbe-retry", task.taskId);
          retry.addEventListener("click", () => {
            setStatus("正在重试…");
            options
              .retryTask(task.taskId)
              .then(() => {
                setStatus("已重新发起导出。");
                return refresh();
              })
              .catch((error) => setStatus("重试失败：" + errorText(error), true));
          });
          row.appendChild(retry);
          if (task.error && task.error.message) {
            row.appendChild(el("span", "wbe-export-task-error", task.error.message));
          }
        }
        list.appendChild(row);
      });
      // **有界轮询**：任务在跑的时候要能看到状态变化，跑到终态才有下载 / 重试入口。
      //
      // 只刷新一次的话，任务建好后列表停在 PENDING/RUNNING，用户既看不到
      // 「完成」，也拿不到下载链接（说明书第 9 步要求「等待任务完成」）。
      // 轮询**有上限**：到时间就停，不变成后台常驻请求。
      if (pending) {
        startPolling();
      } else {
        stopPolling();
      }
    }

    // -- 轮询（只在有任务在跑时开，到终态就停） --------------------------

    const POLL_INTERVAL_MS = 1500;
    const POLL_LIMIT_MS = 300000;
    let pollTimer = null;
    let pollStartedAt = 0;

    function startPolling() {
      if (pollTimer) return;
      pollStartedAt = Date.now();
      pollTimer = setInterval(() => {
        // 面板被关掉（对话框移除）就别再发请求了。
        if (!container.isConnected) {
          stopPolling();
          return;
        }
        if (Date.now() - pollStartedAt > POLL_LIMIT_MS) {
          stopPolling();
          setStatus("任务状态刷新已停止，请重新打开导出面板查看最新状态。");
          return;
        }
        refresh();
      }, POLL_INTERVAL_MS);
    }

    function stopPolling() {
      if (!pollTimer) return;
      clearInterval(pollTimer);
      pollTimer = null;
    }

    function errorText(error) {
      if (!error) return "未知错误";
      return ownString(error.message || error);
    }

    function refresh() {
      if (typeof options.listTasks !== "function") return Promise.resolve();
      return options
        .listTasks()
        .then((result) => {
          const tasks = result && Array.isArray(result.tasks) ? result.tasks : [];
          renderTasks(tasks);
          return tasks;
        })
        .catch(() => null);
    }

    exportButton.addEventListener("click", () => {
      if (typeof options.createTask !== "function") return;
      const payload = {
        format: formatSelect.value,
        fileNameTemplate: nameInput.value.trim(),
        includeHiddenRegions: hiddenInput.checked ? true : null,
        unsupportedComponent: policySelect.value,
      };
      exportButton.disabled = true;
      setStatus("正在创建导出任务…");
      options
        .createTask(payload)
        .then((task) => {
          setStatus("任务已创建：" + ownString(task && task.taskId));
          return refresh();
        })
        .catch((error) => setStatus("创建任务失败：" + errorText(error), true))
        .finally(() => {
          exportButton.disabled = false;
        });
    });

    refresh();
    return { refresh, renderTasks };
  }

  // ---------------------------------------------------------------- 打印预览

  /**
   * 画打印预览面板：把服务端返回的**逐页预览**放进 iframe。
   */
  function renderPrintPreview(container, ctx) {
    const options = ctx || {};
    container.innerHTML = "";
    const bar = el("div", "wbe-preview-bar");
    const title = el("span", "wbe-preview-title", "打印预览");
    bar.appendChild(title);
    const meta = el("span", "wbe-preview-meta");
    meta.id = "wbe-preview-meta";
    bar.appendChild(meta);
    container.appendChild(bar);

    const frame = el("iframe", "wbe-preview-frame");
    frame.id = "wbe-preview-frame";
    frame.setAttribute("title", "打印预览");
    container.appendChild(frame);

    function show(result) {
      if (!result) return;
      meta.textContent = "共 " + ownString(result.pageCount) + " 页";
      if (result.html) frame.srcdoc = result.html;
    }

    if (typeof options.load === "function") {
      options
        .load()
        .then(show)
        .catch((error) => {
          meta.textContent = "预览失败：" + ownString((error && error.message) || error);
        });
    }
    return { show };
  }

  return {
    renderPageHeader,
    renderPageFooter,
    renderToc,
    renderPageBreak,
    renderExportPanel,
    renderPrintPreview,
    formatSummary,
    escapeHtml,
  };
});
