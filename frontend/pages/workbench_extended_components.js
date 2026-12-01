// 前端「第七批新增组件渲染」独立模块（地图 / 甘特 / 关系图 / 注册插件）。
//
// 这个文件刻意做成不依赖主工作台的独立模块：
//   - 浏览器：window.WorkbenchExtendedComponents（由协调者接入 workbench.html）
//   - Node 测试：require("../pages/workbench_extended_components.js")
//
// 它**只负责画**这四类组件，不取数、不改会话状态、不碰主工作台的菜单。
//
// ── 几条硬纪律 ────────────────────────────────────────────────
//   1. **地图用真实底图**：按登记的 assetRef **真的 fetch** GeoJSON，
//      注册进 ECharts 再画点 / 分区色。**不许拿机房平面图冒充地理底图**，
//      也不许内联编造的坐标。底图加载失败 → 明确诊断 + alt 说明，
//      **不拖垮整份报表**（数据列表照常画出来）。
//   2. **0、null、缺失是三件事**：分区着色里 value 为 null 是「没测到」，
//      用**明确的空值样式**（浅灰），**不是最低色**（最低色会说「这里没有电」）。
//   3. **点中身份稳定**：点位带 objectId，元素上写 data-object-id；
//      缩放、悬停之后点到的还是同一个身份（身份来自数据，不来自像素位置）。
//   4. **关系图换形式不改身份**：换 form 只改画法，节点 id 与边不变。
//   5. **插件不执行用户代码**：只按登记的插件与参数画受控内容，
//      不加载外部脚本、不接受任意 HTML/JS。
//
// 本文件不使用 innerHTML 写入未经转义的内容、不使用 insertAdjacentHTML、
// 不执行 eval。
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.WorkbenchExtendedComponents = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // ---------------------------------------------------------------- 登记处
  //
  // **已登记地图资产**（与后端 `app/services/extended_component_service.py`
  // 的 `MAP_ASSETS` 同一份键）。这里只放**渲染**要用的参数与登记信息；
  // 键集合与登记字段由 `backend/tests/test_batch7_extended_components.py`
  // 与后端登记处对账，防止两边漂移。
  //
  // 下面两个登记块刻意写成**合法 JSON**（键全部带引号、没有尾逗号）——
  // 后端的对账测试要把它们抠出来解析。

  const MAP_ASSETS = {
    "china_provinces": {
      "assetRef": "china_provinces",
      "label": "中国省级行政区底图",
      "mapName": "china_provinces",
      "url": "/playground/pages/assets/geo/china-provinces.json",
      "source": "https://geojson.cn/api/china/1.6.3/100000.json",
      "sourceLabel": "GeoJSON.CN 中国地图数据集 v1.6.3（2025-12-14）",
      "crs": "EPSG:4326",
      "projection": "GEOGRAPHIC",
      "license": "公开可用的行政区划边界数据（GeoJSON.CN 中国地图数据集）",
      "attribution": "边界数据：GeoJSON.CN 中国地图数据集 v1.6.3",
      "regionCodeField": "code",
      "regionNameField": "name"
    }
  };

  /** **已登记关系图布局**（与后端 `DIAGRAM_LAYOUTS` 同一份键）。 */
  const DIAGRAM_LAYOUTS = {
    "topology_layered": {
      "layoutId": "topology_layered",
      "label": "拓扑分层",
      "algorithm": "BFS_LAYER",
      "direction": "TOP_DOWN",
      "layerGap": 90,
      "nodeGap": 130
    },
    "flow_directed": {
      "layoutId": "flow_directed",
      "label": "有向分层流程",
      "algorithm": "LONGEST_PATH",
      "direction": "LEFT_RIGHT",
      "layerGap": 150,
      "nodeGap": 80
    },
    "process_grouped": {
      "layoutId": "process_grouped",
      "label": "过程分组布局",
      "algorithm": "GROUP_COLUMN",
      "direction": "LEFT_RIGHT",
      "layerGap": 150,
      "nodeGap": 80
    }
  };

  /** 形式 → 自然布局（没登记布局时用哪个）。 */
  const FORM_NATURAL_LAYOUT = {
    TOPOLOGY: "topology_layered",
    FLOW: "flow_directed",
    PROCESS: "process_grouped"
  };

  /** 默认布局（与后端登记处一致）。 */
  const DEFAULT_LAYOUT_ID = "flow_directed";

  // ---------------------------------------------------------------- 常量

  /** 分区着色的**空值样式**（浅灰；**不在色阶里** —— 不是最低色）。 */
  const NO_DATA_COLOR = "#e2e8f0";

  /** 分区着色的色阶（**不含**空值色）。 */
  const CHOROPLETH_COLORS = ["#eff6ff", "#bfdbfe", "#60a5fa", "#2563eb", "#1e40af"];

  /** 点位标记色。 */
  const POINT_COLOR = "#d97706";

  /** 关系图节点尺寸（像素）。 */
  const NODE_WIDTH = 124;
  const NODE_HEIGHT = 38;

  /** 甘特行高（像素）—— CSS 与 SVG 箭头用的是同一个数，行才对得齐。 */
  const GANTT_ROW_HEIGHT = 34;

  /** 甘特条最小可见宽度（百分比）：短任务也要看得见。 */
  const GANTT_MIN_BAR_PERCENT = 1.5;

  /** 甘特时间轴的刻度数。 */
  const GANTT_TICKS = 5;

  /** 本模块创建的 ECharts 实例（协调者按它 resize / dispose）。 */
  const instances = [];

  // ---------------------------------------------------------------- 小工具

  /** HTML 转义（万一要拼字符串时用；正文一律走 textContent）。 */
  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isObject(value) {
    return Boolean(value) && typeof value === "object" && !Array.isArray(value);
  }

  function asArray(value) {
    return Array.isArray(value) ? value : [];
  }

  function ownString(value) {
    if (value == null) return "";
    if (typeof value === "boolean") return value ? "true" : "false";
    return String(value);
  }

  /** 缺失值的显示文本（**不是 0**）。 */
  const NULL_TEXT = "—";

  function valueText(value, unit) {
    if (value == null || value === "") return NULL_TEXT;
    const suffix = unit ? " " + unit : "";
    return String(value) + suffix;
  }

  /** 图表库可用性（CDN 挂了也不能让整条状态机卡住）。 */
  function hasEcharts() {
    return (
      typeof window !== "undefined" &&
      !!window.echarts &&
      typeof window.echarts.init === "function"
    );
  }

  /** 清空容器（真实 DOM 走 innerHTML；沙箱 DOM 走 children）。 */
  function clearContainer(container) {
    if (!container) return;
    try {
      container.innerHTML = "";
    } catch (err) {
      /* 忽略 */
    }
    try {
      if (Array.isArray(container.children)) container.children.length = 0;
    } catch (err) {
      /* 忽略 */
    }
  }

  /** 建一个元素（带类名与若干属性）。 */
  function makeElement(tag, className, attributes) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (isObject(attributes)) {
      Object.keys(attributes).forEach(function (key) {
        const value = attributes[key];
        if (value == null) return;
        node.setAttribute(key, String(value));
      });
    }
    return node;
  }

  /** 建一个 SVG 元素。 */
  function makeSvg(tag, attributes) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    if (isObject(attributes)) {
      Object.keys(attributes).forEach(function (key) {
        const value = attributes[key];
        if (value == null) return;
        node.setAttribute(key, String(value));
      });
    }
    return node;
  }

  /** 空态：没有数据时**明确说明**，不留空壳。 */
  function appendEmpty(container, text) {
    const box = makeElement("div", "wxc7-empty", { "data-wxc7-empty": "1" });
    box.textContent = ownString(text) || "这个组件没有取到数据。";
    container.appendChild(box);
    return box;
  }

  /** 错误态：诊断**看得见**。 */
  function appendError(container, text) {
    const box = makeElement("div", "wxc7-error", { "data-wxc7-error": "1" });
    box.textContent = ownString(text) || "这个组件出错了。";
    container.appendChild(box);
    return box;
  }

  /** 诊断清单（服务端给的 code / message）。 */
  function appendDiagnostics(container, diagnostics) {
    const list = asArray(diagnostics).filter(isObject);
    if (!list.length) return null;
    const box = makeElement("div", "wxc7-diagnostics", { "data-wxc7-diagnostics": "1" });
    list.forEach(function (item) {
      const line = makeElement("div", "wxc7-diagnostic", {
        "data-wxc7-diagnostic": ownString(item.code),
      });
      line.textContent = ownString(item.message);
      box.appendChild(line);
    });
    container.appendChild(box);
    return box;
  }

  /** 说明行（来源 / 坐标系 / 授权 / 模拟标记）。 */
  function appendNote(container, text) {
    const note = makeElement("div", "wxc7-note", { "data-wxc7-note": "1" });
    note.textContent = ownString(text);
    container.appendChild(note);
    return note;
  }

  /** 点中 / 悬停的稳定身份回调（集成者接到交互动作上）。 */
  function emitSelect(target, detail, ctx) {
    const payload = isObject(detail) ? detail : {};
    const targets = Array.isArray(target) ? target : [target];
    targets.forEach(function (node) {
      if (!node || typeof node.setAttribute !== "function") return;
      try {
        node.setAttribute("data-last-object-id", ownString(payload.objectId));
        node.setAttribute("data-last-region-code", ownString(payload.regionCode));
      } catch (err) {
        /* 忽略 */
      }
    });
    const context = isObject(ctx) ? ctx : {};
    const handler =
      typeof context.onObjectSelect === "function"
        ? context.onObjectSelect
        : typeof context.onSelect === "function"
          ? context.onSelect
          : null;
    if (handler) {
      try {
        handler.call(context, ownString(payload.objectId), payload);
      } catch (err) {
        /* 回调出错不影响渲染 */
      }
    }
    try {
      if (typeof window !== "undefined" && typeof window.CustomEvent === "function") {
        const event = new window.CustomEvent("wxc7:select", { detail: payload, bubbles: true });
        targets.forEach(function (node) {
          if (node && typeof node.dispatchEvent === "function") node.dispatchEvent(event);
        });
      }
    } catch (err) {
      /* 忽略 */
    }
  }

  // ---------------------------------------------------------------- 地图
  //
  // **底图是真的**：按登记的 assetUrl fetch GeoJSON → registerMap → 画。
  // 没有底图就不画（出诊断），**不画一张假的机房平面图**。

  /** 登记过的地图资产（前端视图）。 */
  function mapAssetOf(assetRef) {
    const key = ownString(assetRef);
    const entry = MAP_ASSETS[key];
    return entry ? entry : null;
  }

  /** 登记过的布局（前端视图）。 */
  function diagramLayoutOf(layoutId) {
    const key = ownString(layoutId);
    const entry = DIAGRAM_LAYOUTS[key];
    return entry ? entry : null;
  }

  /** 真的去取底图文件（失败就是失败，不兜一张假图）。 */
  function fetchBasemap(url) {
    const address = ownString(url);
    if (!address) {
      return Promise.resolve({ ok: false, reason: "地图资产没有登记底图地址。" });
    }
    let request = null;
    if (typeof window !== "undefined" && typeof window.fetch === "function") {
      request = window.fetch.bind(window);
    } else if (typeof fetch === "function") {
      request = fetch;
    }
    if (!request) {
      return Promise.resolve({ ok: false, reason: "当前环境不支持 fetch，底图没有加载。" });
    }
    return request(address, { cache: "no-store" })
      .then(function (response) {
        if (!response || response.ok === false) {
          throw new Error("HTTP " + ownString(response && response.status));
        }
        return response.json();
      })
      .then(function (geo) {
        if (!isObject(geo) || !Array.isArray(geo.features) || !geo.features.length) {
          throw new Error("底图内容不是 FeatureCollection");
        }
        return { ok: true, geo: geo };
      })
      .catch(function (err) {
        return {
          ok: false,
          reason: ownString(err && err.message) || "底图加载失败。",
        };
      });
  }

  /** 点位提示（悬停显示设备名与值）。 */
  function mapPointTooltip(params) {
    const data = isObject(params) ? params.data : null;
    if (!data) return "";
    const point = isObject(data.point) ? data.point : data;
    const name = ownString(point.name);
    const value = valueText(point.value, ownString(point.unit));
    const lines = [name];
    lines.push("值：" + value);
    if (ownString(point.objectId)) lines.push("标识：" + ownString(point.objectId));
    return lines.join("<br>");
  }

  /** 分区提示（悬停显示区域名与值；**缺失显示空值标识**）。 */
  function mapRegionTooltip(params) {
    const data = isObject(params) ? params.data : null;
    if (!data) return "";
    const name = ownString(data.name);
    const value = valueText(data.value, ownString(data.unit));
    const lines = [name];
    lines.push("值：" + value);
    if (ownString(data.code)) lines.push("行政区代码：" + ownString(data.code));
    return lines.join("<br>");
  }

  /** 点位模式的底图区域提示：区域名 + 该区域内的点位名与值。
   *
   * 悬停点位符号时 geo 底图区域会先命中提示链 —— 只显示区域名不够
   * （要能对上设备与值），所以把区域内点位也列出来；区域内没有点位
   * 时至少给出区域名。区域名 → 行政区代码的映射从**已加载的 GeoJSON**
   * 里取，不猜。
   */
  function geoRegionPointsTooltip(points, geo) {
    var codeByName = {};
    (geo && geo.features ? geo.features : []).forEach(function (feature) {
      var props = isObject(feature) ? feature.properties : null;
      if (props && props.name && props.code) {
        codeByName[String(props.name)] = String(props.code);
      }
    });
    return function (params) {
      var name = ownString(isObject(params) ? params.name : "");
      if (!name) return "";
      var code = codeByName[name];
      var lines = [name];
      var hits = (points || []).filter(function (point) {
        return code && ownString(point.regionCode) === code;
      });
      hits.slice(0, 3).forEach(function (point) {
        lines.push(
          ownString(point.name) + "：" + valueText(point.value, ownString(point.unit))
        );
      });
      if (hits.length > 3) lines.push("…共 " + hits.length + " 个点位");
      return lines.join("<br>");
    };
  }

  /**
   * 地图。
   *
   * * POINT —— 真实底图 + 散点标记；点中带出**稳定身份**（objectId）。
   * * CHOROPLETH —— 按真实行政区代码着色；**缺失（null）有明确的空值样式**。
   * * 底图加载失败 → 明确诊断 + alt 说明；数据列表照常画出来。
   */
  function renderMap(container, region, ctx) {
    if (!container) return Promise.resolve();
    clearContainer(container);
    const context = isObject(ctx) ? ctx : {};
    const payload = isObject(region) && isObject(region.payload) ? region.payload : {};
    const map = isObject(payload.map) ? payload.map : {};

    const root = makeElement("div", "wxc7-map", { "data-wxc7-map": "1" });
    container.appendChild(root);

    if (!isObject(payload.map)) {
      root.setAttribute("data-map-mode", "");
      appendError(root, "这个地图区域没有载荷。");
      return Promise.resolve();
    }

    const mode = ownString(map.mode).toUpperCase() || "POINT";
    const assetRef = ownString(map.assetRef);
    const registered = mapAssetOf(assetRef);
    root.setAttribute("data-map-mode", mode);
    root.setAttribute("data-asset-ref", assetRef);

    const points = asArray(map.points).filter(isObject);
    const regions = asArray(map.regions).filter(isObject);

    if (mode === "POINT" && !points.length) {
      appendEmpty(root, "这张地图没有取到点位数据。");
      appendDiagnostics(root, map.diagnostics);
      return Promise.resolve();
    }
    if (mode === "CHOROPLETH" && !regions.length) {
      appendEmpty(root, "这张地图没有取到分区数据。");
      appendDiagnostics(root, map.diagnostics);
      return Promise.resolve();
    }
    if (mode !== "POINT" && mode !== "CHOROPLETH") {
      appendError(root, "地图模式「" + mode + "」不认识。");
      appendDiagnostics(root, map.diagnostics);
      return Promise.resolve();
    }

    // ---- 底图登记信息：来源 / 坐标系 / 授权（页面看得见）----
    const meta = makeElement("div", "wxc7-map__meta", { "data-wxc7-map-meta": "1" });
    meta.setAttribute("data-crs", ownString(map.crs));
    meta.setAttribute("data-projection", ownString(map.projection));
    meta.setAttribute("data-source", ownString(map.source));
    meta.textContent =
      "底图：" +
      ownString(map.sourceLabel || (registered && registered.label) || assetRef || "未登记") +
      "｜坐标系：" +
      (ownString(map.crs) || "未登记") +
      "（" +
      (ownString(map.projection) || "未登记") +
      "）｜授权：" +
      (ownString(map.attribution) || ownString(map.license) || "未标注");
    root.appendChild(meta);

    // ---- 画布 ----
    const canvas = makeElement("div", "wxc7-map__canvas", { "data-wxc7-map-canvas": "1" });
    root.appendChild(canvas);

    // ---- 数据列表：底图挂了也看得见数据与**稳定身份键** ----
    const list = makeElement("ul", "wxc7-map__points", { "data-wxc7-map-points": "1" });
    list.setAttribute("data-count", String(mode === "POINT" ? points.length : regions.length));
    if (mode === "POINT") {
      points.forEach(function (point) {
        const item = makeElement("li", "wxc7-map__point", {
          "data-object-id": ownString(point.objectId),
          "data-point-id": ownString(point.id),
          "data-region-code": ownString(point.regionCode),
        });
        item.textContent =
          ownString(point.name) +
          "：" +
          valueText(point.value, ownString(point.unit)) +
          "（" +
          ownString(point.longitude) +
          ", " +
          ownString(point.latitude) +
          "）";
        item.setAttribute(
          "title",
          ownString(point.name) +
            "\n值：" +
            valueText(point.value, ownString(point.unit)) +
            "\n标识：" +
            ownString(point.objectId)
        );
        list.appendChild(item);
      });
    } else {
      regions.forEach(function (regionItem) {
        const item = makeElement("li", "wxc7-map__point", {
          "data-region-code": ownString(regionItem.code),
          "data-region-name": ownString(regionItem.name),
        });
        const isNull = regionItem.value == null;
        item.setAttribute("data-value-state", isNull ? "NULL" : "OK");
        item.textContent =
          ownString(regionItem.name) +
          "（" +
          ownString(regionItem.code) +
          "）：" +
          (isNull ? NULL_TEXT + "（无数据）" : valueText(regionItem.value, ownString(regionItem.unit)));
        list.appendChild(item);
      });
    }
    root.appendChild(list);

    // ---- 空值说明：浅灰是「无数据」，**不是最低色** ----
    if (mode === "CHOROPLETH") {
      const nullCodes = asArray(map.nullRegionCodes).map(ownString).filter(Boolean);
      if (nullCodes.length) {
        appendNote(
          root,
          "浅灰＝无数据（null）：" + nullCodes.join("、") + "。浅灰不在色阶里，不代表数值最低。"
        );
      }
    }

    appendDiagnostics(root, map.diagnostics);

    // ---- 真去加载底图 ----
    const assetUrl = ownString(map.assetUrl) || ownString(registered && registered.url);
    return fetchBasemap(assetUrl).then(function (result) {
      if (!result || result.ok !== true) {
        root.setAttribute("data-map-basemap", "failed");
        const reason = ownString(result && result.reason) || "底图加载失败。";
        appendError(
          root,
          "地理底图没有加载出来：" +
            reason +
            "｜来源：" +
            (ownString(map.source) || "未登记") +
            "｜坐标系：" +
            (ownString(map.crs) || "未登记") +
            "｜说明：" +
            (ownString(registered && registered.label) || assetRef || "无")
        );
        return;
      }
      root.setAttribute("data-map-basemap", "loaded");
      if (!hasEcharts()) {
        appendError(root, "图表库不可用，底图没有画出来（数据见下方列表）。");
        return;
      }
      try {
        drawMapChart(container, canvas, root, map, mode, points, regions, context, result.geo);
      } catch (err) {
        root.setAttribute("data-map-basemap", "failed");
        appendError(root, "地图绘制失败：" + ownString(err && err.message));
      }
    });
  }

  /** 真的画图（ECharts 路径：registerMap + geo / map series）。 */
  function drawMapChart(container, canvas, root, map, mode, points, regions, ctx, geo) {
    const echarts = window.echarts;
    const mapName = ownString(map.mapName) || ownString(map.assetRef) || "wxc7-map";
    if (typeof echarts.registerMap === "function") {
      // **真的把 fetch 到的 GeoJSON 注册进去** —— 不是内联的假坐标。
      echarts.registerMap(mapName, geo);
    }
    const chart = echarts.init(canvas);
    instances.push(chart);

    const option = { tooltip: { trigger: "item" } };
    if (mode === "POINT") {
      option.tooltip.formatter = mapPointTooltip;
      option.geo = {
        map: mapName,
        roam: true,
        center: asArray(map.center),
        zoom: Number(map.zoom) || 4,
        itemStyle: { areaColor: NO_DATA_COLOR, borderColor: "#cbd5e1" },
        // geo 区域提示会抢在系列前面（悬停点位时先命中底图区域），
        // 这里给底图提示配**带点位信息**的 formatter：悬停点或它所在的
        // 区域，都显示区域名 + 该区域内设备名与值 —— 两种命中都可用。
        // 注意不能设 ``show: false``：那会把整张图的系列提示一起关掉。
        tooltip: { show: true, formatter: geoRegionPointsTooltip(points, geo) },
      };
      option.series = [
        {
          type: "effectScatter",
          coordinateSystem: "geo",
          symbolSize: 12,
          itemStyle: { color: POINT_COLOR },
          label: { show: false },
          data: points.map(function (point) {
            return {
              name: ownString(point.name),
              value: [
                Number(point.longitude),
                Number(point.latitude),
                point.value == null ? null : Number(point.value),
              ],
              unit: ownString(point.unit),
              objectId: ownString(point.objectId),
              regionCode: ownString(point.regionCode),
              point: point,
            };
          }),
        },
      ];
    } else {
      option.tooltip.formatter = mapRegionTooltip;
      const values = regions
        .map(function (item) {
          const num = Number(item.value);
          return Number.isFinite(num) ? num : null;
        })
        .filter(function (num) {
          return num !== null;
        });
      const min = values.length ? Math.min.apply(null, values) : 0;
      const max = values.length ? Math.max.apply(null, values) : 1;
      // 定义里声明了数值色阶（payload.valueColors）就**按定义**画；
      // 没声明才用默认蓝阶 —— 用户的「从浅蓝到深蓝」编辑要真的生效。
      const declaredColors = asArray(map.valueColors)
        .map(function (item) { return ownString(item); })
        .filter(function (item) { return /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/.test(item); });
      option.visualMap = {
        min: min,
        max: max === min ? min + 1 : max,
        left: 12,
        bottom: 12,
        calculable: true,
        // **色阶里没有空值色** —— 浅灰只表示「无数据」。
        inRange: { color: declaredColors.length >= 2 ? declaredColors : CHOROPLETH_COLORS.slice() },
      };
      option.series = [
        {
          type: "map",
          map: mapName,
          roam: true,
          itemStyle: { areaColor: NO_DATA_COLOR, borderColor: "#cbd5e1" },
          label: { show: false },
          data: regions.map(function (item) {
            return {
              name: ownString(item.name),
              value: item.value == null ? null : Number(item.value),
              unit: ownString(item.unit),
              code: ownString(item.code),
              regionCode: ownString(item.code),
            };
          }),
        },
      ];
    }
    chart.setOption(option);
    if (typeof chart.on === "function") {
      chart.on("click", function (params) {
        const data = isObject(params) ? params.data : null;
        if (!data) return;
        const objectId = ownString(data.objectId);
        const regionCode = ownString(data.regionCode || data.code);
        if (!objectId && !regionCode) return;
        // 身份写到**区域容器**与地图根上：集成者按容器就能取到稳定键。
        emitSelect([container, root], { objectId: objectId, regionCode: regionCode }, ctx);
      });
    }
  }

  // ---------------------------------------------------------------- 甘特

  /** ISO 串 → 毫秒时间戳（解析不出来返回 ``NaN``）。 */
  function epochOf(value) {
    const text = ownString(value);
    if (!text) return NaN;
    const parsed = Date.parse(text);
    return Number.isFinite(parsed) ? parsed : NaN;
  }

  /** 时间戳 → 短显示串（与时区无关，按串里的墙上时间显示）。 */
  function wallClockOf(value) {
    const text = ownString(value);
    if (!text) return "";
    const match = text.match(/T(\d{2}:\d{2})/);
    return match ? match[1] : text;
  }

  /** 甘特：横向时间条、任务标签、进度、依赖箭头。 */
  function renderGantt(container, region, ctx) {
    if (!container) return;
    clearContainer(container);
    const context = isObject(ctx) ? ctx : {};
    const payload = isObject(region) && isObject(region.payload) ? region.payload : {};
    const gantt = isObject(payload.gantt) ? payload.gantt : {};

    const root = makeElement("div", "wxc7-gantt", { "data-wxc7-gantt": "1" });
    container.appendChild(root);
    if (!isObject(payload.gantt)) {
      appendError(root, "这个甘特区域没有载荷。");
      return;
    }

    const timezoneName = ownString(gantt.timezone);
    root.setAttribute("data-timezone", timezoneName);
    const tasks = asArray(gantt.tasks).filter(isObject);
    if (!tasks.length) {
      appendEmpty(root, "这张甘特图没有取到任务。");
      appendDiagnostics(root, gantt.diagnostics);
      return;
    }

    // ---- 时间范围 ----
    let min = Infinity;
    let max = -Infinity;
    tasks.forEach(function (task) {
      const start = epochOf(task.start);
      const end = epochOf(task.end);
      if (Number.isFinite(start) && start < min) min = start;
      if (Number.isFinite(end) && end > max) max = end;
    });
    if (!Number.isFinite(min) || !Number.isFinite(max) || max <= min) {
      min = 0;
      max = 1;
    }
    const span = max - min;
    const percentOf = function (stamp) {
      const value = epochOf(stamp);
      if (!Number.isFinite(value)) return 0;
      return ((value - min) / span) * 100;
    };

    const body = makeElement("div", "wxc7-gantt__body", { "data-wxc7-gantt-body": "1" });
    root.appendChild(body);

    // ---- 时间轴 ----
    const axis = makeElement("div", "wxc7-gantt__axis", { "data-wxc7-gantt-axis": "1" });
    for (let index = 0; index <= GANTT_TICKS; index += 1) {
      const ratio = index / GANTT_TICKS;
      const tick = makeElement("span", "wxc7-gantt__tick", {
        "data-wxc7-gantt-tick": String(index),
      });
      tick.style.left = ratio * 100 + "%";
      tick.textContent = wallClockOf(new Date(min + span * ratio).toISOString());
      axis.appendChild(tick);
    }
    body.appendChild(axis);

    // ---- 任务行 ----
    const rows = makeElement("div", "wxc7-gantt__rows", { "data-wxc7-gantt-rows": "1" });
    rows.setAttribute("data-count", String(tasks.length));
    const positions = {};
    tasks.forEach(function (task, index) {
      const taskId = ownString(task.id);
      const left = percentOf(task.start);
      const rawWidth = percentOf(task.end) - left;
      // 短任务也要看得见：给一个最小可见宽度。
      const width = rawWidth > 0 ? Math.max(rawWidth, GANTT_MIN_BAR_PERCENT) : GANTT_MIN_BAR_PERCENT;
      positions[taskId] = { left: left, width: width, index: index };

      const row = makeElement("div", "wxc7-gantt__row", {
        "data-wxc7-gantt-row": taskId,
      });
      row.setAttribute("data-task-id", taskId);

      const label = makeElement("div", "wxc7-gantt__label", {
        "data-wxc7-gantt-label": taskId,
      });
      label.textContent = ownString(task.name);
      label.setAttribute(
        "title",
        ownString(task.name) +
          "\n开始：" +
          ownString(task.start) +
          "\n结束：" +
          ownString(task.end) +
          "\n时区：" +
          (timezoneName || "未登记") +
          "\n进度：" +
          Math.round(Number(task.progress || 0) * 100) +
          "%"
      );
      row.appendChild(label);

      const meta = makeElement("div", "wxc7-gantt__meta", {
        "data-wxc7-gantt-meta": taskId,
      });
      meta.setAttribute("data-start", ownString(task.start));
      meta.setAttribute("data-end", ownString(task.end));
      meta.setAttribute("data-timezone", timezoneName);
      meta.setAttribute("data-progress", ownString(task.progress));
      meta.textContent =
        wallClockOf(task.start) + " → " + wallClockOf(task.end) + "（" + (timezoneName || "未登记") + "）";
      row.appendChild(meta);

      const track = makeElement("div", "wxc7-gantt__track", {
        "data-wxc7-gantt-track": taskId,
      });
      const bar = makeElement("div", "wxc7-gantt__bar", {
        "data-wxc7-gantt-bar": taskId,
      });
      bar.setAttribute("data-task-id", taskId);
      bar.setAttribute("data-start", ownString(task.start));
      bar.setAttribute("data-end", ownString(task.end));
      bar.setAttribute("data-timezone", timezoneName);
      bar.setAttribute("data-progress", ownString(task.progress));
      bar.style.left = left + "%";
      bar.style.width = width + "%";
      bar.setAttribute(
        "title",
        ownString(task.name) +
          "\n开始：" +
          ownString(task.start) +
          "\n结束：" +
          ownString(task.end) +
          "\n时区：" +
          (timezoneName || "未登记")
      );
      const progress = makeElement("div", "wxc7-gantt__progress", {
        "data-wxc7-gantt-progress": taskId,
      });
      const progressValue = Number(task.progress);
      progress.style.width =
        (Number.isFinite(progressValue) ? Math.min(1, Math.max(0, progressValue)) * 100 : 0) + "%";
      bar.appendChild(progress);
      track.appendChild(bar);
      row.appendChild(track);

      rows.appendChild(row);
    });
    body.appendChild(rows);

    // ---- 依赖箭头（叠在轨道区上；行高与 CSS 一致才对得齐）----
    const arrows = makeSvg("svg", {
      "class": "wxc7-gantt__arrows",
      "data-wxc7-gantt-arrows": "1",
      viewBox: "0 0 1000 " + Math.max(1, tasks.length * GANTT_ROW_HEIGHT),
      preserveAspectRatio: "none",
    });
    // 箭头层的高度 = 行高 × 行数（与 JS 里算的坐标同一口径，行才对得齐）。
    arrows.style.height = tasks.length * GANTT_ROW_HEIGHT + "px";
    const defs = makeSvg("defs");
    const marker = makeSvg("marker", {
      id: "wxc7-gantt-arrow",
      viewBox: "0 0 10 10",
      refX: "9",
      refY: "5",
      markerWidth: "6",
      markerHeight: "6",
      orient: "auto-start-reverse",
    });
    marker.appendChild(makeSvg("path", { d: "M 0 0 L 10 5 L 0 10 z", fill: "#64748b" }));
    defs.appendChild(marker);
    arrows.appendChild(defs);

    tasks.forEach(function (task) {
      asArray(task.dependencies).forEach(function (dep) {
        const from = positions[ownString(dep)];
        const to = positions[ownString(task.id)];
        if (!from || !to) return;
        const x1 = from.left + from.width;
        const y1 = from.index * GANTT_ROW_HEIGHT + GANTT_ROW_HEIGHT / 2;
        const x2 = to.left;
        const y2 = to.index * GANTT_ROW_HEIGHT + GANTT_ROW_HEIGHT / 2;
        const path = makeSvg("path", {
          "class": "wxc7-gantt__arrow",
          "data-wxc7-dependency": ownString(dep) + "→" + ownString(task.id),
          "data-from": ownString(dep),
          "data-to": ownString(task.id),
          d: "M " + x1 + " " + y1 + " L " + (x1 + 6) + " " + y1 + " L " + (x1 + 6) + " " + y2 + " L " + x2 + " " + y2,
          fill: "none",
          stroke: "#64748b",
          "stroke-width": "1",
          "marker-end": "url(#wxc7-gantt-arrow)",
        });
        const title = makeSvg("title");
        title.textContent = ownString(dep) + " → " + ownString(task.id);
        path.appendChild(title);
        arrows.appendChild(path);
      });
    });
    body.appendChild(arrows);

    appendDiagnostics(root, gantt.diagnostics);
    if (context.unit) appendNote(root, "单位：" + ownString(context.unit));
  }

  // ---------------------------------------------------------------- 关系图

  /**
   * 布局：按 ``layoutId`` **真的算坐标**。
   *
   * * ``BFS_LAYER``（拓扑分层）—— 所有边都参与分层，反向边只改箭头方向。
   * * ``LONGEST_PATH``（有向分层流程）—— 只沿正向边算最长路径。
   * * ``GROUP_COLUMN``（过程分组布局）—— 按过程组分列。
   */
  function computeLayout(layoutId, nodes, edges) {
    const nodeList = asArray(nodes).filter(isObject);
    const edgeList = asArray(edges).filter(isObject);
    const layout = diagramLayoutOf(layoutId) || diagramLayoutOf(DEFAULT_LAYOUT_ID);
    const algorithm = ownString(layout && layout.algorithm) || "LONGEST_PATH";
    const direction = ownString(layout && layout.direction) || "LEFT_RIGHT";
    const layerGap = Number(layout && layout.layerGap) || 90;
    const nodeGap = Number(layout && layout.nodeGap) || 80;

    const placed = [];
    if (algorithm === "GROUP_COLUMN") {
      const order = [];
      const groups = {};
      nodeList.forEach(function (node) {
        const group = ownString(node.group) || "（未分组）";
        if (!groups[group]) {
          groups[group] = [];
          order.push(group);
        }
        groups[group].push(node);
      });
      order.forEach(function (group, column) {
        groups[group].forEach(function (node, row) {
          placed.push({
            id: ownString(node.id),
            node: node,
            layer: column,
            order: row,
            x: column * layerGap,
            y: row * nodeGap,
            group: group,
          });
        });
      });
    } else {
      const followForwardOnly = algorithm === "LONGEST_PATH";
      const layers = computeLayers(nodeList, edgeList, followForwardOnly);
      const buckets = {};
      nodeList.forEach(function (node) {
        const layer = layers[ownString(node.id)] || 0;
        if (!buckets[layer]) buckets[layer] = [];
        buckets[layer].push(node);
      });
      Object.keys(buckets).forEach(function (key) {
        const layer = Number(key);
        buckets[key].forEach(function (node, order) {
          const horizontal = direction === "TOP_DOWN";
          placed.push({
            id: ownString(node.id),
            node: node,
            layer: layer,
            order: order,
            x: horizontal ? order * nodeGap : layer * layerGap,
            y: horizontal ? layer * layerGap : order * nodeGap,
            group: ownString(node.group),
          });
        });
      });
    }

    let maxX = 0;
    let maxY = 0;
    placed.forEach(function (item) {
      maxX = Math.max(maxX, item.x);
      maxY = Math.max(maxY, item.y);
    });
    return {
      layoutId: ownString(layout && layout.layoutId) || DEFAULT_LAYOUT_ID,
      label: ownString(layout && layout.label),
      algorithm: algorithm,
      direction: direction,
      layerGap: layerGap,
      nodeGap: nodeGap,
      nodes: placed,
      width: maxX + NODE_WIDTH + 24,
      height: maxY + NODE_HEIGHT + 24,
    };
  }

  /** 分层（松弛法：成环也不会死循环，最多迭代节点数次）。 */
  function computeLayers(nodes, edges, followForwardOnly) {
    const ids = asArray(nodes).map(function (node) {
      return ownString(node && node.id);
    });
    const layer = {};
    ids.forEach(function (id) {
      layer[id] = 0;
    });
    const predecessors = {};
    ids.forEach(function (id) {
      predecessors[id] = [];
    });
    asArray(edges).forEach(function (edge) {
      const from = ownString(edge && edge.from);
      const to = ownString(edge && edge.to);
      if (!(from in layer) || !(to in layer)) return;
      if (followForwardOnly && ownString(edge.direction).toUpperCase() !== "FORWARD") return;
      if (predecessors[to].indexOf(from) >= 0) return;
      predecessors[to].push(from);
    });
    for (let round = 0; round <= ids.length; round += 1) {
      let changed = false;
      ids.forEach(function (id) {
        predecessors[id].forEach(function (parent) {
          if (layer[parent] + 1 > layer[id]) {
            layer[id] = layer[parent] + 1;
            changed = true;
          }
        });
      });
      if (!changed) break;
    }
    return layer;
  }

  /** 关系图：按 form 与**已登记布局**画节点与有向边。 */
  function renderDiagram(container, region, ctx) {
    if (!container) return;
    clearContainer(container);
    const payload = isObject(region) && isObject(region.payload) ? region.payload : {};
    const diagram = isObject(payload.diagram) ? payload.diagram : {};

    const root = makeElement("div", "wxc7-diagram", { "data-wxc7-diagram": "1" });
    container.appendChild(root);
    if (!isObject(payload.diagram)) {
      appendError(root, "这个关系图区域没有载荷。");
      return;
    }

    const form = ownString(diagram.form).toUpperCase() || "FLOW";
    const nodes = asArray(diagram.nodes).filter(isObject);
    const edges = asArray(diagram.edges).filter(isObject);
    root.setAttribute("data-form", form);
    root.setAttribute("data-node-count", String(nodes.length));
    root.setAttribute("data-edge-count", String(edges.length));

    if (!nodes.length) {
      appendEmpty(root, "这张关系图没有取到节点。");
      appendDiagnostics(root, diagram.diagnostics);
      return;
    }

    // ---- 布局：登记过的布局优先；没登记就用形式的自然布局 ----
    const layoutId = ownString(diagram.layout);
    const layout = resolveLayout(diagram);
    root.setAttribute("data-layout", layout.layoutId);
    root.setAttribute("data-layout-algorithm", layout.algorithm);

    const svg = makeSvg("svg", {
      "class": "wxc7-diagram__canvas",
      "data-wxc7-diagram-canvas": "1",
      viewBox: "0 0 " + layout.width + " " + layout.height,
    });

    // ---- 边（先画，压在节点下面）----
    const edgeGroup = makeSvg("g", { "class": "wxc7-diagram__edges" });
    const byId = {};
    layout.nodes.forEach(function (item) {
      byId[item.id] = item;
    });
    edges.forEach(function (edge) {
      const from = byId[ownString(edge.from)];
      const to = byId[ownString(edge.to)];
      if (!from || !to) return;
      const direction = ownString(edge.direction).toUpperCase() || "FORWARD";
      const backward = direction === "BACKWARD";
      const source = backward ? to : from;
      const target = backward ? from : to;
      const vertical = layout.direction === "TOP_DOWN";
      const x1 = vertical
        ? source.x + NODE_WIDTH / 2
        : source.x + NODE_WIDTH;
      const y1 = vertical ? source.y + NODE_HEIGHT : source.y + NODE_HEIGHT / 2;
      const x2 = vertical ? target.x + NODE_WIDTH / 2 : target.x;
      const y2 = vertical ? target.y : target.y + NODE_HEIGHT / 2;
      const path = makeSvg("path", {
        "class": "wxc7-diagram__edge",
        "data-wxc7-edge": ownString(edge.from) + "→" + ownString(edge.to),
        "data-from": ownString(edge.from),
        "data-to": ownString(edge.to),
        "data-direction": direction,
        d: "M " + x1 + " " + y1 + " L " + x2 + " " + y2,
        fill: "none",
        stroke: backward ? "#d97706" : "#94a3b8",
        "stroke-width": backward ? "1.6" : "1.2",
        "marker-end": "url(#wxc7-diagram-arrow)",
      });
      const title = makeSvg("title");
      title.textContent =
        (ownString(edge.label) || ownString(edge.from) + " → " + ownString(edge.to)) +
        (backward ? "（反向）" : "");
      path.appendChild(title);
      edgeGroup.appendChild(path);
    });
    svg.appendChild(edgeGroup);

    // ---- 节点 ----
    const nodeGroup = makeSvg("g", { "class": "wxc7-diagram__nodes" });
    layout.nodes.forEach(function (item) {
      const node = item.node;
      const group = makeSvg("g", {
        "class": "wxc7-diagram__node",
        "data-wxc7-node": item.id,
        "data-node-id": item.id,
        "data-node-kind": ownString(node.kind),
        "data-node-group": item.group,
        "data-node-layer": String(item.layer),
        transform: "translate(" + item.x + "," + item.y + ")",
      });
      const rect = makeSvg("rect", {
        "class": "wxc7-diagram__node-box",
        x: "0",
        y: "0",
        width: String(NODE_WIDTH),
        height: String(NODE_HEIGHT),
        rx: "6",
        ry: "6",
      });
      group.appendChild(rect);
      const label = makeSvg("text", {
        "class": "wxc7-diagram__node-label",
        x: String(NODE_WIDTH / 2),
        y: String(NODE_HEIGHT / 2 + 4),
        "text-anchor": "middle",
      });
      label.textContent = ownString(node.label);
      group.appendChild(label);
      const title = makeSvg("title");
      title.textContent =
        ownString(node.label) +
        (ownString(node.kind) ? "（" + ownString(node.kind) + "）" : "") +
        (item.group ? "｜" + item.group : "");
      group.appendChild(title);
      nodeGroup.appendChild(group);
    });
    svg.appendChild(nodeGroup);

    const defs = makeSvg("defs");
    const marker = makeSvg("marker", {
      id: "wxc7-diagram-arrow",
      viewBox: "0 0 10 10",
      refX: "9",
      refY: "5",
      markerWidth: "6",
      markerHeight: "6",
      orient: "auto-start-reverse",
    });
    marker.appendChild(makeSvg("path", { d: "M 0 0 L 10 5 L 0 10 z", fill: "#94a3b8" }));
    defs.appendChild(marker);
    svg.insertBefore(defs, svg.firstChild);

    root.appendChild(svg);
    appendNote(
      root,
      "形式：" +
        form +
        "｜布局：" +
        (layout.label || layout.layoutId) +
        "｜节点 " +
        nodes.length +
        " 个，边 " +
        edges.length +
        " 条"
    );
    appendDiagnostics(root, diagram.diagnostics);
  }

  /** 布局解析：登记过的布局优先；否则用形式的自然布局。 */
  function resolveLayout(diagram) {
    const source = isObject(diagram) ? diagram : {};
    const registered = diagramLayoutOf(source.layout);
    if (registered) return computeLayout(registered.layoutId, source.nodes, source.edges);
    const form = ownString(source.form).toUpperCase();
    const natural = diagramLayoutOf(FORM_NATURAL_LAYOUT[form] || DEFAULT_LAYOUT_ID);
    return computeLayout(
      (natural && natural.layoutId) || DEFAULT_LAYOUT_ID,
      source.nodes,
      source.edges
    );
  }

  // ---------------------------------------------------------------- 插件

  /** 插件：按**已登记插件**与**校验过的参数**画受控内容。 */
  function renderPlugin(container, region, ctx) {
    if (!container) return;
    clearContainer(container);
    const payload = isObject(region) && isObject(region.payload) ? region.payload : {};
    const plugin = isObject(payload.plugin) ? payload.plugin : {};

    const root = makeElement("div", "wxc7-plugin", { "data-wxc7-plugin": "1" });
    container.appendChild(root);
    if (!isObject(payload.plugin)) {
      appendError(root, "这个插件区域没有载荷。");
      return;
    }

    const diagnostics = asArray(plugin.diagnostics).filter(isObject);
    if (plugin.valid === false) {
      root.setAttribute("data-plugin-valid", "false");
      appendError(
        root,
        "插件被明确拒绝：" +
          (diagnostics.length
            ? diagnostics
                .map(function (item) {
                  return ownString(item.message);
                })
                .join("；")
            : "插件没有登记。")
      );
      appendDiagnostics(root, diagnostics);
      return;
    }

    root.setAttribute("data-plugin-valid", "true");
    root.setAttribute("data-plugin-ref", ownString(plugin.pluginRef));
    root.setAttribute("data-plugin-version", ownString(plugin.version));

    const title = makeElement("h3", "wxc7-plugin__title", { "data-wxc7-plugin-title": "1" });
    title.textContent = ownString(plugin.title);
    root.appendChild(title);

    if (ownString(plugin.subtitle)) {
      const subtitle = makeElement("div", "wxc7-plugin__subtitle", {
        "data-wxc7-plugin-subtitle": "1",
      });
      subtitle.textContent = ownString(plugin.subtitle);
      root.appendChild(subtitle);
    }

    const body = isObject(plugin.body) ? plugin.body : {};
    const kind = ownString(body.kind);
    if (kind === "METRIC_PANEL") {
      const metrics = makeElement("ul", "wxc7-plugin__metrics", { "data-wxc7-plugin-metrics": "1" });
      metrics.setAttribute("data-count", String(asArray(body.metrics).length));
      asArray(body.metrics).forEach(function (metric) {
        if (!isObject(metric)) return;
        const item = makeElement("li", "wxc7-plugin__metric", {
          "data-wxc7-plugin-metric": ownString(metric.label),
        });
        const name = makeElement("span", "wxc7-plugin__metric-label");
        name.textContent = ownString(metric.label);
        const value = makeElement("span", "wxc7-plugin__metric-value");
        value.textContent = valueText(
          metric.display != null ? metric.display : metric.value,
          ownString(metric.unit) || ownString(plugin.unit)
        );
        item.appendChild(name);
        item.appendChild(value);
        metrics.appendChild(item);
      });
      root.appendChild(metrics);
    } else if (kind === "STATUS_BOARD") {
      const board = makeElement("ul", "wxc7-plugin__metrics", { "data-wxc7-plugin-items": "1" });
      board.setAttribute("data-count", String(asArray(body.items).length));
      asArray(body.items).forEach(function (item) {
        if (!isObject(item)) return;
        const row = makeElement("li", "wxc7-plugin__metric", {
          "data-wxc7-plugin-item": ownString(item.label),
          "data-state": ownString(item.state),
        });
        const name = makeElement("span", "wxc7-plugin__metric-label");
        name.textContent = ownString(item.label);
        const value = makeElement("span", "wxc7-plugin__metric-value");
        value.textContent = ownString(item.value);
        row.appendChild(name);
        row.appendChild(value);
        board.appendChild(row);
      });
      root.appendChild(board);
    } else if (kind) {
      appendError(root, "插件正文类型「" + kind + "」不认识。");
    }

    if (ownString(body.caption)) {
      const caption = makeElement("div", "wxc7-plugin__caption", {
        "data-wxc7-plugin-caption": "1",
      });
      caption.textContent = ownString(body.caption);
      root.appendChild(caption);
    }
    appendDiagnostics(root, diagnostics);
  }

  // ---------------------------------------------------------------- 清理

  /** 销毁本模块创建的图表实例（协调者从既有的 destroyCharts() 调用）。 */
  function destroy() {
    for (const chart of instances.splice(0)) {
      try {
        chart.dispose();
      } catch (err) {
        /* 忽略：实例可能已经被移除 */
      }
    }
  }

  return {
    renderMap,
    renderGantt,
    renderDiagram,
    renderPlugin,
    computeLayout,
    resolveLayout,
    fetchBasemap,
    destroy,
    instances,
    escapeHtml,
    MAP_ASSETS,
    DIAGRAM_LAYOUTS,
    FORM_NATURAL_LAYOUT,
    DEFAULT_LAYOUT_ID,
    NO_DATA_COLOR,
    CHOROPLETH_COLORS,
  };
});
