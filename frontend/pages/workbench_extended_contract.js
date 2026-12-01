// 前端扩展契约镜像（**自动生成，不要手改**）。
//
// 生成器：backend/scripts/gen_extended_contract_js.py
// 权威源：backend/app/services/extended_contract.py
// 同步校验：backend/tests/test_batch7_contract_sync.py
//
// 改动契约的流程：先改 Python 契约 → 重新生成本文件 → 跑同步测试。
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.WorkbenchExtendedContract = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const CONTRACT = {
  "channels": [
    "X",
    "Y",
    "SERIES",
    "COLOR",
    "LABEL",
    "SIZE"
  ],
  "chartKinds": {
    "BOXPLOT": {
      "channelRoles": {
        "Y": "numeric"
      },
      "chartKind": "BOXPLOT",
      "defaultChannels": {
        "Y": "energyKwh"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "箱线图",
      "optionalChannels": [
        "X",
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "boxes",
        "categories",
        "unit",
        "valueField",
        "dataSource"
      ],
      "planComponentType": "boxplot_chart",
      "requiredChannels": [
        "Y"
      ],
      "shape": "BOXPLOT",
      "xAxisKind": "category",
      "yAxisKind": "value"
    },
    "BUBBLE": {
      "channelRoles": {
        "SIZE": "numeric",
        "X": "numeric",
        "Y": "numeric"
      },
      "chartKind": "BUBBLE",
      "defaultChannels": {
        "SIZE": "runtimeHours",
        "X": "temperatureC",
        "Y": "energyKwh"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "气泡图",
      "optionalChannels": [
        "COLOR",
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "points",
        "xField",
        "yField",
        "sizeField",
        "xAxisTitle",
        "yAxisTitle",
        "sizeAxisTitle",
        "unit",
        "dataSource"
      ],
      "planComponentType": "bubble_chart",
      "requiredChannels": [
        "X",
        "Y",
        "SIZE"
      ],
      "shape": "BUBBLE",
      "xAxisKind": "value",
      "yAxisKind": "value"
    },
    "COMBO": {
      "channelRoles": {
        "X": "dimension",
        "Y": "numeric"
      },
      "chartKind": "COMBO",
      "defaultChannels": {
        "X": "timestamp",
        "Y": "energyKwh"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "组合图",
      "optionalChannels": [
        "Y",
        "COLOR",
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "categories",
        "barSeries",
        "lineSeries",
        "axes",
        "dataSource"
      ],
      "planComponentType": "combo_chart",
      "requiredChannels": [
        "X",
        "Y"
      ],
      "shape": "COMBO",
      "xAxisKind": "category",
      "yAxisKind": "value"
    },
    "GAUGE": {
      "channelRoles": {
        "Y": "numeric"
      },
      "chartKind": "GAUGE",
      "defaultChannels": {
        "Y": "onlineRate"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "仪表盘",
      "optionalChannels": [
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "value",
        "minimum",
        "maximum",
        "unit",
        "percentDisplay",
        "label",
        "dataSource"
      ],
      "planComponentType": "gauge_chart",
      "requiredChannels": [
        "Y"
      ],
      "shape": "GAUGE"
    },
    "HEATMAP": {
      "channelRoles": {
        "COLOR": "numeric",
        "X": "category",
        "Y": "category"
      },
      "chartKind": "HEATMAP",
      "defaultChannels": {
        "COLOR": "energyKwh",
        "X": "timeSlot",
        "Y": "deviceName"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "热力图",
      "optionalChannels": [
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "cells",
        "xLabels",
        "yLabels",
        "minimum",
        "maximum",
        "unit",
        "dataSource"
      ],
      "planComponentType": "heatmap_chart",
      "requiredChannels": [
        "X",
        "Y",
        "COLOR"
      ],
      "shape": "HEATMAP",
      "xAxisKind": "category",
      "yAxisKind": "category"
    },
    "HISTOGRAM": {
      "channelRoles": {
        "Y": "numeric"
      },
      "chartKind": "HISTOGRAM",
      "defaultChannels": {
        "Y": "energyKwh"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "直方图",
      "optionalChannels": [
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "buckets",
        "total",
        "unit",
        "valueField",
        "dataSource"
      ],
      "planComponentType": "histogram_chart",
      "requiredChannels": [
        "Y"
      ],
      "shape": "HISTOGRAM",
      "xAxisKind": "category",
      "yAxisKind": "value"
    },
    "RADAR": {
      "channelRoles": {
        "Y": "numeric"
      },
      "chartKind": "RADAR",
      "defaultChannels": {
        "Y": "energyKwh"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "雷达图",
      "optionalChannels": [
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "indicators",
        "series",
        "unit",
        "dataSource"
      ],
      "planComponentType": "radar_chart",
      "requiredChannels": [
        "Y"
      ],
      "shape": "RADAR"
    },
    "SCATTER": {
      "channelRoles": {
        "X": "numeric",
        "Y": "numeric"
      },
      "chartKind": "SCATTER",
      "defaultChannels": {
        "X": "temperatureC",
        "Y": "energyKwh"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "散点图",
      "optionalChannels": [
        "COLOR",
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "points",
        "xField",
        "yField",
        "xAxisTitle",
        "yAxisTitle",
        "unit",
        "dataSource"
      ],
      "planComponentType": "scatter_chart",
      "requiredChannels": [
        "X",
        "Y"
      ],
      "shape": "SCATTER",
      "xAxisKind": "value",
      "yAxisKind": "value"
    },
    "STACKED_AREA": {
      "channelRoles": {
        "X": "dimension",
        "Y": "numeric"
      },
      "chartKind": "STACKED_AREA",
      "defaultChannels": {
        "X": "timestamp",
        "Y": "energyKwh"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "堆叠面积图",
      "optionalChannels": [
        "Y",
        "COLOR",
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "grain",
        "xLabels",
        "yValues",
        "series",
        "unit",
        "axes",
        "legend",
        "seriesColors",
        "tooltipFields",
        "dataSource"
      ],
      "planComponentType": "stacked_area_chart",
      "requiredChannels": [
        "X"
      ],
      "shape": "TIME_SERIES",
      "stacked": true,
      "xAxisKind": "category",
      "yAxisKind": "value"
    },
    "WATERFALL": {
      "channelRoles": {
        "Y": "numeric"
      },
      "chartKind": "WATERFALL",
      "defaultChannels": {
        "Y": "energyKwh"
      },
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "瀑布图",
      "optionalChannels": [
        "LABEL"
      ],
      "payloadFields": [
        "chartKind",
        "steps",
        "startValue",
        "endValue",
        "unit",
        "dataSource"
      ],
      "planComponentType": "waterfall_chart",
      "requiredChannels": [
        "Y"
      ],
      "shape": "WATERFALL",
      "xAxisKind": "category",
      "yAxisKind": "value"
    }
  },
  "comparisonCohorts": [
    "SAME_OBJECT_SET",
    "PER_PERIOD_OBJECT_SET"
  ],
  "componentTypes": {
    "DIAGRAM": {
      "componentType": "DIAGRAM",
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "关系图",
      "optionalBindings": [
        "diagramForm",
        "diagramLayout"
      ],
      "payloadFields": [
        "diagram",
        "dataSource"
      ],
      "payloadShape": "DIAGRAM",
      "planComponentType": "diagram",
      "requiredBindings": []
    },
    "GANTT": {
      "componentType": "GANTT",
      "exportSupport": {
        "DOCX": "NATIVE",
        "HTML": "NATIVE",
        "PDF": "NATIVE",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "甘特图",
      "optionalBindings": [
        "ganttTimezone",
        "ganttTaskField",
        "ganttProgressField"
      ],
      "payloadFields": [
        "gantt",
        "dataSource"
      ],
      "payloadShape": "GANTT",
      "planComponentType": "gantt",
      "requiredBindings": []
    },
    "MAP": {
      "componentType": "MAP",
      "exportSupport": {
        "DOCX": "STATIC_FALLBACK",
        "HTML": "NATIVE",
        "PDF": "STATIC_FALLBACK",
        "XLSX": "STATIC_FALLBACK"
      },
      "label": "地图",
      "optionalBindings": [
        "mapAssetRef",
        "mapProjection",
        "mapTitle",
        "mapValueField"
      ],
      "payloadFields": [
        "map",
        "dataSource"
      ],
      "payloadShape": "MAP",
      "planComponentType": "map",
      "requiredBindings": [
        "mapMode"
      ]
    },
    "PLUGIN": {
      "componentType": "PLUGIN",
      "exportSupport": {
        "DOCX": "STATIC_FALLBACK",
        "HTML": "NATIVE",
        "PDF": "STATIC_FALLBACK",
        "XLSX": "UNSUPPORTED"
      },
      "label": "注册插件",
      "optionalBindings": [
        "pluginVersion",
        "pluginConfig"
      ],
      "payloadFields": [
        "plugin",
        "dataSource"
      ],
      "payloadShape": "PLUGIN",
      "planComponentType": "plugin",
      "requiredBindings": [
        "pluginRef"
      ]
    }
  },
  "grainAlignments": [
    "CALENDAR",
    "WINDOW_START"
  ],
  "grains": {
    "DAY": {
      "calendar": true,
      "label": "日",
      "stepAllowed": true,
      "stepDefault": 1,
      "unit": "DAY"
    },
    "HOUR": {
      "calendar": false,
      "label": "小时",
      "stepAllowed": true,
      "stepDefault": 1,
      "unit": "HOUR"
    },
    "MINUTE": {
      "calendar": false,
      "label": "分钟",
      "stepAllowed": true,
      "stepDefault": 1,
      "unit": "MINUTE"
    },
    "MONTH": {
      "calendar": true,
      "label": "自然月",
      "stepAllowed": true,
      "stepDefault": 1,
      "unit": "MONTH"
    },
    "QUARTER": {
      "calendar": true,
      "label": "自然季度",
      "stepAllowed": true,
      "stepDefault": 1,
      "unit": "QUARTER"
    },
    "RAW": {
      "calendar": false,
      "label": "原始记录",
      "stepAllowed": false,
      "stepDefault": 1,
      "unit": "RAW"
    },
    "SECOND": {
      "calendar": false,
      "label": "秒",
      "stepAllowed": true,
      "stepDefault": 1,
      "unit": "SECOND"
    },
    "WEEK": {
      "calendar": true,
      "label": "自然周",
      "stepAllowed": true,
      "stepDefault": 1,
      "unit": "WEEK"
    },
    "YEAR": {
      "calendar": true,
      "label": "自然年",
      "stepAllowed": true,
      "stepDefault": 1,
      "unit": "YEAR"
    }
  },
  "interactionActions": {
    "DRILL_DOWN": {
      "label": "钻取详情",
      "note": "点选后在本工作台内查看只读对象详情，可返回。",
      "optionalBindings": [
        "objectId"
      ],
      "requiredBindings": [],
      "requiredTarget": true,
      "targetKind": "REGISTERED_DETAIL",
      "type": "DRILL_DOWN"
    },
    "FILTER_PARAMETER": {
      "label": "筛选参数",
      "note": "点选后更新已登记的业务参数，后台重新解析受影响区域。",
      "optionalBindings": [
        "value"
      ],
      "requiredBindings": [],
      "requiredTarget": true,
      "targetKind": "PARAMETER",
      "type": "FILTER_PARAMETER"
    },
    "REGISTERED_LINK": {
      "label": "已登记链接",
      "note": "点选后打开系统已登记的只读目标，不跳任意地址。",
      "optionalBindings": [
        "objectId"
      ],
      "requiredBindings": [],
      "requiredTarget": true,
      "targetKind": "REGISTERED_ROUTE",
      "type": "REGISTERED_LINK"
    }
  },
  "version": "batch7-2026-11-23"
};

  return {
    CONTRACT,
    version: CONTRACT.version,
    chartKinds: CONTRACT.chartKinds,
    componentTypes: CONTRACT.componentTypes,
    interactionActions: CONTRACT.interactionActions,
    grains: CONTRACT.grains,
    grainAlignments: CONTRACT.grainAlignments,
    comparisonCohorts: CONTRACT.comparisonCohorts,
    channels: CONTRACT.channels,

    /** 图型 → 载荷必须有的键。 */
    payloadFields: function (chartKind) {
      const entry = CONTRACT.chartKinds[String(chartKind || "").toUpperCase()];
      return entry ? entry.payloadFields.slice() : [];
    },

    /** 图型 → 必填通道。 */
    requiredChannels: function (chartKind) {
      const entry = CONTRACT.chartKinds[String(chartKind || "").toUpperCase()];
      return entry ? entry.requiredChannels.slice() : [];
    },

    /** 载荷形状（前端渲染器分派键）。 */
    shapeOf: function (chartKind) {
      const entry = CONTRACT.chartKinds[String(chartKind || "").toUpperCase()];
      return entry ? entry.shape : "";
    },

    /** 组件类型 → 载荷形状。 */
    componentShapeOf: function (componentType) {
      const entry = CONTRACT.componentTypes[String(componentType || "").toUpperCase()];
      return entry ? entry.payloadShape : "";
    },
  };
});
