"""第七批新增组件（MAP / GANTT / DIAGRAM / PLUGIN）的**登记处**与载荷构造。

这一份模块是四类新组件唯一的「事实来源」：

* **地图资产**（``MAP_ASSETS``）—— 已登记的真实地理底图。``assetRef``
  只能取这里登记过的键；登记项写清来源 URL、坐标系（``crs``）与投影
  （``projection``）。**没有登记就不给底图** —— 不编一份坐标糊弄。
* **关系图布局**（``DIAGRAM_LAYOUTS``）—— 已登记的布局算法（拓扑分层 /
  有向分层流程 / 过程分组布局）。每个布局带 ``layoutId`` 与中文名；
  渲染器按 ``layoutId`` **真的算坐标**（注册了却不生效的不算登记）。
* **注册插件**（``PLUGIN_REGISTRY``）—— 系统登记的插件、版本与 config
  Schema。插件**不执行用户代码**：不加载外部脚本、不接受任意 HTML/JS，
  参数一律按登记的 Schema 校验（非法即拒，不静默忽略）。
* **固定样例**（地图点位 / 行政区数值、甘特任务、关系图节点与边）——
  后台模拟数据服务用它们出**确定性**载荷（同一输入两次调用逐字相同，
  不使用无种子随机）。

纪律：

* **0、null、缺失是三件事**：地图上「这个区域没有数据」是 ``null``，
  **不是 0**（0 会被画成最低色，等于说「这里没有电」）。
* **未登记就是未登记**：未登记的资产 / 布局 / 插件 / 插件版本一律
  **明确拒绝**，并留下诊断 —— 不静默换成别的东西。
  * 地图资产与关系图布局：退回**已登记的默认项**，但把「退回了什么、
    为什么」写进诊断与 notes（页面看得见）。
  * 插件与插件版本：**不退回** —— 未知版本直接判为非法，插件块标成
    ``valid: false``，页面显示错误态。
"""
from __future__ import annotations

import copy
import json
import re
from datetime import date, datetime, timedelta, timezone as _dt_timezone
from typing import Any, Mapping

from app.services.report_component_registry import SAMPLE_MARKER

#: 四类新组件（方案侧的小写类型 → 定义侧的大写类型）。
EXTENDED_COMPONENT_KINDS: dict[str, str] = {
    "map": "MAP",
    "gantt": "GANTT",
    "diagram": "DIAGRAM",
    "plugin": "PLUGIN",
}

#: 模拟数据统一标记（与既有登记处同一个词）。
SIMULATED_DATA_SOURCE = "simulated"

#: 甘特样例的基准日期（拿不到逻辑日期时的固定兜底 —— 确定性）。
DEFAULT_GANTT_BASE_DATE = "2026-11-09"

#: 没有时区库时的固定偏移（分钟）。
_FALLBACK_UTC_OFFSET_MINUTES = {
    "Asia/Shanghai": 480,
    "Asia/Hong_Kong": 480,
    "Asia/Macau": 480,
    "Asia/Taipei": 480,
    "Asia/Singapore": 480,
    "Asia/Tokyo": 540,
    "Asia/Seoul": 540,
    "UTC": 0,
}


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------

def _text(value: Any) -> str:
    """转字符串（``None`` → 空串；``0`` 仍然是 ``"0"``）。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _diag(code: str, message: str) -> dict[str, str]:
    """一条诊断（前端按 ``code`` / ``message`` 展示）。"""
    return {"code": str(code), "message": str(message)}


def _notes(values: list[str]) -> list[str]:
    """去空 + 去重（保持顺序）。"""
    result: list[str] = []
    for value in values:
        text = _text(value)
        if text and text not in result:
            result.append(text)
    return result


def _generic_binding() -> tuple[dict[str, Any], dict[str, Any]]:
    """数据型新组件通用的 ``data`` / ``binding``（与既有登记处同一口径）。"""
    data = {
        "inputs": {"main": {"type": "SIMULATED", "periodRef": "CURRENT"}},
        "pipeline": {
            "nodes": [
                {"id": "n_main", "type": "TEXT", "inputs": ["input:main"]},
            ],
            "outputs": {"main": {"nodeRef": "node:n_main"}},
        },
    }
    binding = {"outputRef": "output:main"}
    return data, binding


# --------------------------------------------------------------------------
# 一、地图资产登记
# --------------------------------------------------------------------------

#: 已登记的省级行政区代码与名称（**逐个来自真实底图文件**）。
#: 键 = 行政区代码（字符串），值 = 底图里的短名。
_CHINA_PROVINCE_CODES: dict[str, str] = {
    "110000": "北京",
    "120000": "天津",
    "130000": "河北",
    "140000": "山西",
    "150000": "内蒙古",
    "210000": "辽宁",
    "220000": "吉林",
    "230000": "黑龙江",
    "310000": "上海",
    "320000": "江苏",
    "330000": "浙江",
    "340000": "安徽",
    "350000": "福建",
    "360000": "江西",
    "370000": "山东",
    "410000": "河南",
    "420000": "湖北",
    "430000": "湖南",
    "440000": "广东",
    "450000": "广西",
    "460000": "海南",
    "500000": "重庆",
    "510000": "四川",
    "520000": "贵州",
    "530000": "云南",
    "540000": "西藏",
    "610000": "陕西",
    "620000": "甘肃",
    "630000": "青海",
    "640000": "宁夏",
    "650000": "新疆",
    "710000": "台湾",
    "810000": "香港",
    "820000": "澳门",
}

#: 已登记的地图资产。键 = ``assetRef``。
#:
#: 这里的每一条都指向**真实存在的底图文件**，并写清来源与坐标系 ——
#: 页面上的「来源 / 坐标系 / 授权」是登记项里抄出来的，不是猜的。
MAP_ASSETS: dict[str, dict[str, Any]] = {
    "china_provinces": {
        "assetRef": "china_provinces",
        "label": "中国省级行政区底图",
        # 工作台静态挂载点是 ``/playground``，前端按这个地址 **真的 fetch**。
        "url": "/playground/pages/assets/geo/china-provinces.json",
        "source": "https://geojson.cn/api/china/1.6.3/100000.json",
        "sourceLabel": "GeoJSON.CN 中国地图数据集 v1.6.3（2025-12-14）",
        "publisher": "GeoJSON.CN",
        "crs": "EPSG:4326",
        "projection": "GEOGRAPHIC",
        "license": "公开可用的行政区划边界数据（GeoJSON.CN 中国地图数据集）",
        "attribution": "边界数据：GeoJSON.CN 中国地图数据集 v1.6.3",
        # 底图要素属性名（**以真实文件为准**：该文件的行政区代码字段是
        # ``code``，不是 ``adcode``）。
        "regionCodeField": "code",
        "regionNameField": "name",
        "centerField": "center",
        "adminLevel": "PROVINCE",
        "featureCount": 35,
        "codedFeatureCount": len(_CHINA_PROVINCE_CODES),
        "center": [116.3683244, 39.915085],
        "zoom": 4,
        "bounds": {
            "minLongitude": 73.0,
            "maxLongitude": 135.0,
            "minLatitude": 18.0,
            "maxLatitude": 54.0,
        },
        "regionCodes": dict(_CHINA_PROVINCE_CODES),
    },
}

#: 默认地图资产（模型没指定时用哪个）—— 取**登记过的第一个**。
DEFAULT_MAP_ASSET_REF = "china_provinces"


def map_asset(asset_ref: Any) -> dict[str, Any] | None:
    """按 ``assetRef`` 取登记过的地图资产；没登记过返回 ``None``。

    **不接受文件路径**：只有登记表里的键算数。
    """
    key = _text(asset_ref)
    if not key:
        return None
    asset = MAP_ASSETS.get(key)
    return copy.deepcopy(asset) if asset else None


def map_asset_refs() -> list[str]:
    """已登记的地图资产键。"""
    return sorted(MAP_ASSETS)


# --------------------------------------------------------------------------
# 二、关系图布局登记
# --------------------------------------------------------------------------

#: 已登记的关系图布局算法。键 = ``layoutId``。
#:
#: ``algorithm`` 是渲染器**认账**的算法名：渲染器按它算坐标，
#: 注册了却不生效的布局不算登记。
DIAGRAM_LAYOUTS: dict[str, dict[str, Any]] = {
    "topology_layered": {
        "layoutId": "topology_layered",
        "label": "拓扑分层",
        "description": "按连通深度分层：没有入边的节点在最上层，反向边只改箭头方向、不改分层。",
        "algorithm": "BFS_LAYER",
        "direction": "TOP_DOWN",
        "layerGap": 90,
        "nodeGap": 130,
    },
    "flow_directed": {
        "layoutId": "flow_directed",
        "label": "有向分层流程",
        "description": "沿正向边做最长路径分层：上游永远在上游，下游永远在下游。",
        "algorithm": "LONGEST_PATH",
        "direction": "LEFT_RIGHT",
        "layerGap": 150,
        "nodeGap": 80,
    },
    "process_grouped": {
        "layoutId": "process_grouped",
        "label": "过程分组布局",
        "description": "按过程分组分列：同一过程组在同一列，组内按登记顺序排。",
        "algorithm": "GROUP_COLUMN",
        "direction": "LEFT_RIGHT",
        "layerGap": 150,
        "nodeGap": 80,
    },
}

#: 默认关系图布局（模型没指定 / 指定了没登记的布局时用这个）。
DEFAULT_DIAGRAM_LAYOUT_ID = "flow_directed"

#: 默认注册插件（模型给的 ``pluginRef`` 没登记过时用这个）——
#: 取**登记过的第一个**。用户要的是「系统登记的一个插件组件」，
#: 方案里写错标识时退回登记过的示例插件并**说明**，而不是让整块空着。
DEFAULT_PLUGIN_REF = "extended_metric_panel"


def diagram_layout(layout_id: Any) -> dict[str, Any] | None:
    """按 ``layoutId`` 取登记过的布局；没登记过返回 ``None``。"""
    key = _text(layout_id)
    if not key:
        return None
    layout = DIAGRAM_LAYOUTS.get(key)
    return copy.deepcopy(layout) if layout else None


def diagram_layout_refs() -> list[str]:
    """已登记的布局键。"""
    return sorted(DIAGRAM_LAYOUTS)


# --------------------------------------------------------------------------
# 三、注册插件登记
# --------------------------------------------------------------------------

#: 已登记的插件。键 = ``pluginRef``。
#:
#: 每个版本带一份 ``configSchema``：插件参数**按这份 Schema 校验**，
#: 非法参数直接拒绝（不静默忽略，也不「猜」用户想干嘛）。
PLUGIN_REGISTRY: dict[str, dict[str, Any]] = {
    "extended_metric_panel": {
        "pluginRef": "extended_metric_panel",
        "label": "扩展指标面板",
        "description": "受控的指标面板插件：标题、副标题与单位由 config 决定，正文是登记处给出的固定内容。",
        "defaultVersion": "1.0.0",
        "versions": {
            "1.0.0": {
                "version": "1.0.0",
                "titleField": "title",
                "subtitleField": "subtitle",
                "unitField": "unit",
                "configSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {"type": "string", "maxLength": 40},
                        "subtitle": {"type": "string", "maxLength": 80},
                        "unit": {"type": "string", "maxLength": 16},
                    },
                },
                "body": {
                    "kind": "METRIC_PANEL",
                    "metrics": [
                        {"label": "PUE", "value": 1.42, "display": "1.42", "unit": ""},
                        {"label": "制冷负载", "value": 68.5, "display": "68.5", "unit": "%"},
                        {"label": "UPS 负载", "value": 41.2, "display": "41.2", "unit": "%"},
                    ],
                    "caption": "由系统登记的插件组件渲染；数值来自后台固定样例（示意数据）。",
                },
            },
        },
    },
    "extended_status_board": {
        "pluginRef": "extended_status_board",
        "label": "扩展状态看板",
        "description": "受控的状态看板插件：标题与图例开关由 config 决定，正文是登记处给出的固定内容。",
        "defaultVersion": "1.1.0",
        "versions": {
            "1.0.0": {
                "version": "1.0.0",
                "titleField": "title",
                "configSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {"type": "string", "maxLength": 40},
                    },
                },
                "body": {
                    "kind": "STATUS_BOARD",
                    "items": [
                        {"label": "在线设备", "value": "24", "state": "OK"},
                        {"label": "告警设备", "value": "2", "state": "WARN"},
                        {"label": "离线设备", "value": "1", "state": "ERROR"},
                    ],
                    "caption": "由系统登记的插件组件渲染；数值为后台固定样例（示意数据）。",
                },
            },
            "1.1.0": {
                "version": "1.1.0",
                "titleField": "title",
                "configSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {"type": "string", "maxLength": 40},
                        "showLegend": {"type": "boolean"},
                    },
                },
                "body": {
                    "kind": "STATUS_BOARD",
                    "items": [
                        {"label": "在线设备", "value": "24", "state": "OK"},
                        {"label": "告警设备", "value": "2", "state": "WARN"},
                        {"label": "离线设备", "value": "1", "state": "ERROR"},
                    ],
                    "caption": "由系统登记的插件组件渲染；数值为后台固定样例（示意数据）。",
                },
            },
        },
    },
}


def plugin(plugin_ref: Any, version: Any = None) -> dict[str, Any] | None:
    """按 ``pluginRef``（可选 ``version``）取登记过的插件。

    * 没登记过 → ``None``；
    * 版本不在登记版本里 → ``None``（**明确拒绝**，不退回默认版本）。
    """
    key = _text(plugin_ref)
    entry = PLUGIN_REGISTRY.get(key)
    if entry is None:
        return None
    version_key = _text(version) or str(entry.get("defaultVersion") or "")
    version_entry = (entry.get("versions") or {}).get(version_key)
    if version_entry is None:
        return None
    return {
        "pluginRef": str(entry.get("pluginRef") or key),
        "label": str(entry.get("label") or ""),
        "description": str(entry.get("description") or ""),
        "defaultVersion": str(entry.get("defaultVersion") or ""),
        "versions": sorted((entry.get("versions") or {}).keys()),
        "version": str(version_entry.get("version") or version_key),
        "titleField": str(version_entry.get("titleField") or ""),
        "subtitleField": str(version_entry.get("subtitleField") or ""),
        "unitField": str(version_entry.get("unitField") or ""),
        "configSchema": copy.deepcopy(version_entry.get("configSchema") or {}),
        "body": copy.deepcopy(version_entry.get("body") or {}),
    }


def plugin_refs() -> list[str]:
    """已登记的插件键。"""
    return sorted(PLUGIN_REGISTRY)


# --------------------------------------------------------------------------
# 四、固定样例（确定性 —— 同一输入两次调用逐字相同）
# --------------------------------------------------------------------------

#: 地图点位样例（真实经纬度；每个点都落在境内合理范围内）。
MAP_POINT_SAMPLE: tuple[dict[str, Any], ...] = (
    {
        "id": "pt_bj_ac_01",
        "name": "北京机房 精密空调1#",
        "longitude": 116.404,
        "latitude": 39.915,
        "value": 128.6,
        "unit": "kWh",
        "objectId": "dev-ac-bj-01",
        "regionCode": "110000",
    },
    {
        "id": "pt_sh_ups_01",
        "name": "上海机房 UPS-01",
        "longitude": 121.469,
        "latitude": 31.224,
        "value": 74.2,
        "unit": "kWh",
        "objectId": "dev-ups-sh-01",
        "regionCode": "310000",
    },
    {
        "id": "pt_gz_chiller_01",
        "name": "广州机房 冷水机组-01",
        "longitude": 113.271,
        "latitude": 23.135,
        "value": 356.8,
        "unit": "kWh",
        "objectId": "dev-chl-gz-01",
        "regionCode": "440000",
    },
    {
        "id": "pt_cd_ac_02",
        "name": "成都机房 精密空调2#",
        "longitude": 104.072,
        "latitude": 30.663,
        "value": 96.8,
        "unit": "kWh",
        "objectId": "dev-ac-cd-02",
        "regionCode": "510000",
    },
    {
        "id": "pt_hr_ahu_01",
        "name": "哈尔滨机房 新风机-01",
        "longitude": 126.535,
        "latitude": 45.802,
        "value": 142.3,
        "unit": "kWh",
        "objectId": "dev-ahu-hr-01",
        "regionCode": "230000",
    },
    {
        "id": "pt_sy_ac_01",
        "name": "三亚机房 末端空调-01",
        "longitude": 109.508,
        "latitude": 18.247,
        "value": 45.9,
        "unit": "kWh",
        "objectId": "dev-ac-sy-01",
        "regionCode": "460000",
    },
    {
        "id": "pt_ur_pdu_01",
        "name": "乌鲁木齐机房 配电柜-01",
        "longitude": 87.617,
        "latitude": 43.793,
        "value": 58.4,
        "unit": "kWh",
        "objectId": "dev-pdu-ur-01",
        "regionCode": "650000",
    },
    {
        "id": "pt_ls_ups_02",
        "name": "拉萨机房 UPS-02",
        "longitude": 91.132,
        "latitude": 29.66,
        "value": 63.1,
        "unit": "kWh",
        "objectId": "dev-ups-ls-02",
        "regionCode": "540000",
    },
)

#: 分区着色样例。**代码必须真实存在于底图里**；缺失是 ``null``（不是 0）。
MAP_REGION_SAMPLE: tuple[dict[str, Any], ...] = (
    {"code": "110000", "name": "北京", "value": 128.6, "unit": "kWh"},
    {"code": "310000", "name": "上海", "value": 274.5, "unit": "kWh"},
    {"code": "320000", "name": "江苏", "value": 351.4, "unit": "kWh"},
    {"code": "420000", "name": "湖北", "value": 168.9, "unit": "kWh"},
    {"code": "440000", "name": "广东", "value": 486.2, "unit": "kWh"},
    {"code": "460000", "name": "海南", "value": 45.9, "unit": "kWh"},
    {"code": "510000", "name": "四川", "value": 213.7, "unit": "kWh"},
    # 明确的缺失：**null**，不是 0（0 会被画成最低色，等于说「这里没有电」）。
    {"code": "230000", "name": "黑龙江", "value": None, "unit": "kWh"},
)

#: 甘特任务样例（相对基准日期的偏移；依赖指向**存在**的任务 id）。
GANTT_TASK_SAMPLE: tuple[dict[str, Any], ...] = (
    {
        "id": "t_site_survey",
        "name": "现场勘察与方案确认",
        "startDay": 0,
        "startHour": 9,
        "endDay": 2,
        "endHour": 18,
        "progress": 1.0,
        "dependencies": (),
    },
    {
        "id": "t_delivery",
        "name": "设备进场与验收",
        "startDay": 2,
        "startHour": 9,
        "endDay": 4,
        "endHour": 18,
        "progress": 0.8,
        "dependencies": ("t_site_survey",),
    },
    {
        "id": "t_power_works",
        "name": "配电系统改造",
        "startDay": 3,
        "startHour": 9,
        "endDay": 7,
        "endHour": 18,
        "progress": 0.55,
        "dependencies": ("t_delivery",),
    },
    {
        "id": "t_commissioning",
        "name": "制冷系统联调",
        "startDay": 6,
        "startHour": 9,
        "endDay": 9,
        "endHour": 12,
        "progress": 0.3,
        "dependencies": ("t_power_works",),
    },
    {
        "id": "t_handover",
        "name": "验收与交付",
        "startDay": 9,
        "startHour": 9,
        "endDay": 11,
        "endHour": 18,
        "progress": 0.0,
        "dependencies": ("t_commissioning",),
    },
)

#: 关系图节点样例（**节点 id 唯一**；孤立节点是允许的）。
DIAGRAM_NODE_SAMPLE: tuple[dict[str, Any], ...] = (
    {"id": "n_grid", "label": "市电进线", "kind": "SYSTEM", "group": "供配电"},
    {"id": "n_ups", "label": "UPS 主机", "kind": "DEVICE", "group": "供配电"},
    {"id": "n_battery", "label": "电池组", "kind": "DEVICE", "group": "供配电"},
    {"id": "n_switch", "label": "配电柜", "kind": "DEVICE", "group": "供配电"},
    {"id": "n_chiller", "label": "冷水机组", "kind": "DEVICE", "group": "制冷"},
    {"id": "n_cold", "label": "冷冻水系统", "kind": "SYSTEM", "group": "制冷"},
    {"id": "n_pump", "label": "冷却水泵", "kind": "DEVICE", "group": "制冷"},
    {"id": "n_air", "label": "精密空调", "kind": "DEVICE", "group": "末端"},
    {"id": "n_room", "label": "机房A", "kind": "ZONE", "group": "末端"},
    # 孤立节点：没有任何边指向它 —— 允许，必须照样画出来。
    {"id": "n_monitor", "label": "动环监控", "kind": "SYSTEM", "group": "监控"},
)

#: 关系图边样例（``direction`` 保留：``BACKWARD`` 的箭头方向相反）。
DIAGRAM_EDGE_SAMPLE: tuple[dict[str, Any], ...] = (
    {"from": "n_grid", "to": "n_ups", "label": "供电", "direction": "FORWARD"},
    {"from": "n_grid", "to": "n_battery", "label": "充电", "direction": "FORWARD"},
    {"from": "n_battery", "to": "n_ups", "label": "回馈", "direction": "BACKWARD"},
    {"from": "n_ups", "to": "n_switch", "label": "配电", "direction": "FORWARD"},
    {"from": "n_chiller", "to": "n_cold", "label": "制冷", "direction": "FORWARD"},
    {"from": "n_cold", "to": "n_air", "label": "送风", "direction": "FORWARD"},
    {"from": "n_air", "to": "n_room", "label": "降温", "direction": "FORWARD"},
    {"from": "n_pump", "to": "n_chiller", "label": "冷却水", "direction": "FORWARD"},
    {"from": "n_switch", "to": "n_room", "label": "供电", "direction": "FORWARD"},
)


# --------------------------------------------------------------------------
# 五、模拟供数剖面（故障态用 —— 不进能力目录、不进提示词）
# --------------------------------------------------------------------------

#: 第七批新组件的**模拟供数剖面**（同一个组件在不同剖面下拿不同的固定样例）。
EXTENDED_SAMPLE_PROFILES: dict[str, str] = {
    "EMPTY": "空数据",
    "UNKNOWN_REGION_CODE": "含未知行政区代码",
    "OUT_OF_RANGE_POINT": "含越界坐标",
    "REVERSED_DATES": "含反向日期",
    "INVALID_PLUGIN_CONFIG": "非法插件配置",
    "UNKNOWN_PLUGIN_VERSION": "未知插件版本",
}


def sample_profile(component: Any) -> str:
    """区域组件上的供数剖面（没有就是默认剖面 ``""``）。"""
    if not isinstance(component, Mapping):
        return ""
    return _text(component.get("dataProfile")).upper()


# --------------------------------------------------------------------------
# 六、校验（不合法就明确拒绝，并留下诊断）
# --------------------------------------------------------------------------

def _parse_iso(value: Any) -> datetime | None:
    """解析带时区的 ISO 串；解析不出来返回 ``None``。"""
    text = _text(value)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def validate_gantt_tasks(tasks: Any) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """校验甘特任务：起止合法、进度合法、依赖不悬空、无环。

    返回 ``(合法任务, 诊断)``。**不合法的任务不进载荷** ——
    载荷里的任务一定是能画的（有起止、进度在 [0,1]、依赖存在且无环）。
    """
    diagnostics: list[dict[str, str]] = []
    valid: list[dict[str, Any]] = []
    seen: set[str] = set()
    raw_tasks = list(tasks) if isinstance(tasks, (list, tuple)) else []

    for raw in raw_tasks:
        if not isinstance(raw, Mapping):
            diagnostics.append(_diag("GANTT_TASK_INVALID", "有一条甘特任务不是对象，已剔除。"))
            continue
        task_id = _text(raw.get("id"))
        name = _text(raw.get("name"))
        if not task_id:
            diagnostics.append(_diag("GANTT_TASK_ID_MISSING", "有一条甘特任务没有 id，已剔除。"))
            continue
        if task_id in seen:
            diagnostics.append(
                _diag("GANTT_TASK_ID_DUPLICATE", f"甘特任务 id「{task_id}」重复，已保留第一条、剔除重复的一条。")
            )
            continue
        start = _parse_iso(raw.get("start"))
        end = _parse_iso(raw.get("end"))
        if start is None or end is None:
            diagnostics.append(
                _diag("GANTT_TASK_TIME_INVALID", f"甘特任务「{name or task_id}」的起止时刻不是合法的 ISO 串，已剔除。")
            )
            continue
        if start >= end:
            diagnostics.append(
                _diag(
                    "GANTT_TASK_TIME_REVERSED",
                    f"甘特任务「{name or task_id}」的结束时刻早于开始时刻（反向日期），已剔除。",
                )
            )
            continue
        progress = raw.get("progress")
        try:
            progress_value = float(progress)
        except (TypeError, ValueError):
            progress_value = -1.0
        if not (0.0 <= progress_value <= 1.0):
            clamped = 0.0 if progress_value < 0.0 else 1.0
            diagnostics.append(
                _diag(
                    "GANTT_TASK_PROGRESS_INVALID",
                    f"甘特任务「{name or task_id}」的进度 {progress} 不在 [0,1] 内，已按 {clamped} 处理。",
                )
            )
            progress_value = clamped
        seen.add(task_id)
        valid.append(
            {
                "id": task_id,
                "name": name or task_id,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "progress": progress_value,
                "dependencies": [
                    _text(item) for item in (raw.get("dependencies") or []) if _text(item)
                ],
            }
        )

    # ---- 依赖：不悬空、不成环 ----
    ids = {task["id"] for task in valid}
    for task in valid:
        kept: list[str] = []
        for dep in task["dependencies"]:
            if dep == task["id"]:
                diagnostics.append(
                    _diag("GANTT_DEPENDENCY_SELF", f"甘特任务「{task['name']}」依赖自己，已去掉这条依赖。")
                )
                continue
            if dep not in ids:
                diagnostics.append(
                    _diag(
                        "GANTT_DEPENDENCY_UNKNOWN",
                        f"甘特任务「{task['name']}」依赖的任务「{dep}」不存在，已去掉这条依赖。",
                    )
                )
                continue
            kept.append(dep)
        task["dependencies"] = kept

    deps_by_id = {task["id"]: list(task["dependencies"]) for task in valid}
    while True:
        cycle = _find_cycle(deps_by_id)
        if not cycle:
            break
        closing_from = cycle[-1]
        closing_to = cycle[0]
        deps_by_id[closing_from] = [
            dep for dep in deps_by_id[closing_from] if dep != closing_to
        ]
        diagnostics.append(
            _diag(
                "GANTT_DEPENDENCY_CYCLE",
                "甘特任务的依赖成环（{}），已去掉「{} → {}」这一条依赖。".format(
                    " → ".join(cycle), closing_from, closing_to
                ),
            )
        )
    for task in valid:
        task["dependencies"] = deps_by_id.get(task["id"], [])
    return valid, diagnostics


def _find_cycle(deps_by_id: Mapping[str, list[str]]) -> list[str] | None:
    """在依赖图里找一条环（找不到返回 ``None``）。"""
    visiting: set[str] = set()
    visited: set[str] = set()
    path: list[str] = []

    def walk(node: str) -> list[str] | None:
        visiting.add(node)
        path.append(node)
        for dep in deps_by_id.get(node, []):
            if dep in visiting:
                index = path.index(dep)
                return path[index:] + [dep]
            if dep in visited:
                continue
            found = walk(dep)
            if found:
                return found
        path.pop()
        visiting.discard(node)
        visited.add(node)
        return None

    for node in deps_by_id:
        if node in visited:
            continue
        found = walk(node)
        if found:
            return found
    return None


def validate_diagram_graph(
    nodes: Any, edges: Any
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, str]]]:
    """校验关系图：节点 id 唯一、边端点存在。

    返回 ``(节点, 边, 诊断)``。孤立节点**允许**（照样画出来）。
    """
    diagnostics: list[dict[str, str]] = []
    valid_nodes: list[dict[str, Any]] = []
    node_ids: set[str] = set()
    raw_nodes = list(nodes) if isinstance(nodes, (list, tuple)) else []

    for raw in raw_nodes:
        if not isinstance(raw, Mapping):
            diagnostics.append(_diag("DIAGRAM_NODE_INVALID", "有一条关系图节点不是对象，已剔除。"))
            continue
        node_id = _text(raw.get("id"))
        if not node_id:
            diagnostics.append(_diag("DIAGRAM_NODE_ID_MISSING", "有一条关系图节点没有 id，已剔除。"))
            continue
        if node_id in node_ids:
            diagnostics.append(
                _diag("DIAGRAM_NODE_ID_DUPLICATE", f"关系图节点 id「{node_id}」重复，已保留第一条、剔除重复的一条。")
            )
            continue
        node_ids.add(node_id)
        valid_nodes.append(
            {
                "id": node_id,
                "label": _text(raw.get("label")) or node_id,
                "kind": _text(raw.get("kind")) or "NODE",
                "group": _text(raw.get("group")),
            }
        )

    valid_edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str]] = set()
    raw_edges = list(edges) if isinstance(edges, (list, tuple)) else []

    for raw in raw_edges:
        if not isinstance(raw, Mapping):
            diagnostics.append(_diag("DIAGRAM_EDGE_INVALID", "有一条关系图边不是对象，已剔除。"))
            continue
        source = _text(raw.get("from"))
        target = _text(raw.get("to"))
        if not source or not target:
            diagnostics.append(_diag("DIAGRAM_EDGE_ENDPOINT_MISSING", "有一条关系图边缺端点，已剔除。"))
            continue
        if source not in node_ids or target not in node_ids:
            missing = source if source not in node_ids else target
            diagnostics.append(
                _diag(
                    "DIAGRAM_EDGE_ENDPOINT_UNKNOWN",
                    f"关系图边指向不存在的节点「{missing}」，已剔除这条边。",
                )
            )
            continue
        if source == target:
            diagnostics.append(
                _diag("DIAGRAM_EDGE_SELF_LOOP", f"关系图边「{source}」指向自己，已剔除这条边。")
            )
            continue
        if (source, target) in seen_edges:
            diagnostics.append(
                _diag("DIAGRAM_EDGE_DUPLICATE", f"关系图边「{source} → {target}」重复，已保留第一条。")
            )
            continue
        seen_edges.add((source, target))
        direction = _text(raw.get("direction")).upper()
        if direction not in ("FORWARD", "BACKWARD"):
            diagnostics.append(
                _diag(
                    "DIAGRAM_EDGE_DIRECTION_INVALID",
                    f"关系图边「{source} → {target}」的方向「{direction or '（空）'}」不合法，已按 FORWARD 处理。",
                )
            )
            direction = "FORWARD"
        valid_edges.append(
            {
                "from": source,
                "to": target,
                "label": _text(raw.get("label")),
                "direction": direction,
            }
        )
    return valid_nodes, valid_edges, diagnostics


def validate_map_points(
    points: Any, bounds: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """校验地图点位：坐标必须落在登记底图的经纬度范围内。

    返回 ``(合法点位, 诊断)``。越界坐标**剔除**并明确报出来。
    """
    diagnostics: list[dict[str, str]] = []
    valid: list[dict[str, Any]] = []
    min_lon = float(bounds.get("minLongitude", -180.0))
    max_lon = float(bounds.get("maxLongitude", 180.0))
    min_lat = float(bounds.get("minLatitude", -90.0))
    max_lat = float(bounds.get("maxLatitude", 90.0))
    raw_points = list(points) if isinstance(points, (list, tuple)) else []

    for raw in raw_points:
        if not isinstance(raw, Mapping):
            diagnostics.append(_diag("MAP_POINT_INVALID", "有一条地图点位不是对象，已剔除。"))
            continue
        point_id = _text(raw.get("id"))
        name = _text(raw.get("name")) or point_id
        if not point_id:
            diagnostics.append(_diag("MAP_POINT_ID_MISSING", "有一条地图点位没有 id，已剔除。"))
            continue
        try:
            longitude = float(raw.get("longitude"))
            latitude = float(raw.get("latitude"))
        except (TypeError, ValueError):
            diagnostics.append(
                _diag("MAP_POINT_COORD_INVALID", f"地图点位「{name}」的经纬度不是数值，已剔除。")
            )
            continue
        if not (min_lon <= longitude <= max_lon and min_lat <= latitude <= max_lat):
            diagnostics.append(
                _diag(
                    "MAP_POINT_OUT_OF_RANGE",
                    "地图点位「{}」的坐标 ({}, {}) 落在底图范围之外（经度 {}–{}、纬度 {}–{}），已剔除。".format(
                        name, longitude, latitude, min_lon, max_lon, min_lat, max_lat
                    ),
                )
            )
            continue
        value = raw.get("value")
        valid.append(
            {
                "id": point_id,
                "name": name,
                "longitude": longitude,
                "latitude": latitude,
                "value": value,
                "unit": _text(raw.get("unit")),
                "objectId": _text(raw.get("objectId")) or point_id,
                "regionCode": _text(raw.get("regionCode")),
            }
        )
    return valid, diagnostics


def validate_map_regions(
    regions: Any, known_codes: Any
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """校验分区着色：``code`` 必须是底图里**真实存在**的行政区代码。

    返回 ``(合法区域, 诊断)``。未知代码**剔除**并明确报出来；
    ``value`` 为 ``None`` 的区域**保留**（缺失 ≠ 0）。
    """
    diagnostics: list[dict[str, str]] = []
    valid: list[dict[str, Any]] = []
    known = {str(code) for code in (known_codes or [])}
    raw_regions = list(regions) if isinstance(regions, (list, tuple)) else []

    for raw in raw_regions:
        if not isinstance(raw, Mapping):
            diagnostics.append(_diag("MAP_REGION_INVALID", "有一条地图区域不是对象，已剔除。"))
            continue
        code = _text(raw.get("code"))
        name = _text(raw.get("name")) or code
        if not code:
            diagnostics.append(_diag("MAP_REGION_CODE_MISSING", "有一条地图区域没有行政区代码，已剔除。"))
            continue
        if code not in known:
            diagnostics.append(
                _diag(
                    "MAP_REGION_CODE_UNKNOWN",
                    f"行政区代码「{code}」不在已登记底图里，已剔除该区域。",
                )
            )
            continue
        value = raw.get("value")
        valid.append(
            {
                "code": code,
                "name": name,
                "value": value,
                "unit": _text(raw.get("unit")),
            }
        )
    return valid, diagnostics


def validate_plugin_config(
    config: Any, schema: Mapping[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """按登记的 Schema 校验插件参数。

    返回 ``(规范化参数, 错误)``。**有错误就不该用这份参数** ——
    非法配置要明确拒绝，不能静默忽略。
    """
    errors: list[str] = []
    if config is None:
        config = {}
    if not isinstance(config, Mapping):
        return {}, ["插件参数必须是一个对象。"]
    schema = schema if isinstance(schema, Mapping) else {}
    properties = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
    additional = schema.get("additionalProperties", True)

    for key in schema.get("required") or []:
        name = _text(key)
        if name and name not in config:
            errors.append(f"插件参数缺少必填项「{name}」。")

    cleaned: dict[str, Any] = {}
    for key, value in config.items():
        name = _text(key)
        if not name:
            errors.append("插件参数里有空的参数名，已忽略。")
            continue
        if name not in properties:
            if additional is False:
                errors.append(f"插件参数「{name}」不在登记的 Schema 里。")
                continue
            cleaned[name] = value
            continue
        spec = properties.get(name)
        spec = spec if isinstance(spec, Mapping) else {}
        ok, message = _check_config_value(value, spec, name)
        if not ok:
            errors.append(message)
            continue
        cleaned[name] = value
    return cleaned, errors


def _check_config_value(value: Any, spec: Mapping[str, Any], path: str) -> tuple[bool, str]:
    """校验单个参数值（支持的 Schema 关键字见模块说明）。"""
    expected = _text(spec.get("type"))
    if expected:
        if expected == "string" and not isinstance(value, str):
            return False, f"插件参数「{path}」必须是字符串。"
        if expected == "boolean" and not isinstance(value, bool):
            return False, f"插件参数「{path}」必须是布尔值。"
        if expected in ("number", "integer"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return False, f"插件参数「{path}」必须是数值。"
            if expected == "integer" and int(value) != value:
                return False, f"插件参数「{path}」必须是整数。"
    if "enum" in spec and isinstance(spec.get("enum"), (list, tuple)):
        allowed = list(spec["enum"])
        if value not in allowed:
            return False, f"插件参数「{path}」只能是 {allowed} 之一。"
    if isinstance(value, str):
        max_length = spec.get("maxLength")
        min_length = spec.get("minLength")
        if isinstance(max_length, int) and len(value) > max_length:
            return False, f"插件参数「{path}」超过最长 {max_length} 个字符。"
        if isinstance(min_length, int) and len(value) < min_length:
            return False, f"插件参数「{path}」不足最短 {min_length} 个字符。"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        maximum = spec.get("maximum")
        minimum = spec.get("minimum")
        if isinstance(maximum, (int, float)) and value > maximum:
            return False, f"插件参数「{path}」超过最大值 {maximum}。"
        if isinstance(minimum, (int, float)) and value < minimum:
            return False, f"插件参数「{path}」小于最小值 {minimum}。"
    return True, ""


# --------------------------------------------------------------------------
# 七、区域构造（定义层）
# --------------------------------------------------------------------------

def build_extended_region(
    kind: str,
    *,
    title: str,
    region_id: str,
    bindings: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    """构造第七批新组件的定义区域。

    返回 ``(region, notes)``：``region`` 里有 ``role`` / ``component`` /
    ``data`` / ``binding`` / ``children``，**不含** ``id`` / ``name`` /
    ``layout`` / ``templateBinding`` —— 那几样由转换层统一补。
    """
    kind_text = _text(kind).lower()
    component_type = EXTENDED_COMPONENT_KINDS.get(kind_text)
    if component_type is None:
        raise ValueError(f"第七批没有这个组件类型：{kind}")
    binding_map: Mapping[str, Any] = bindings if isinstance(bindings, Mapping) else {}
    notes: list[str] = []
    data, binding = _generic_binding()

    if component_type == "MAP":
        component, role, notes = _map_component(title, binding_map)
    elif component_type == "GANTT":
        component, role, notes = _gantt_component(title, binding_map)
    elif component_type == "DIAGRAM":
        component, role, notes = _diagram_component(title, binding_map)
    else:
        component, role, notes = _plugin_component(title, binding_map)

    profile = _text(binding_map.get("dataProfile")).upper()
    if profile:
        component["dataProfile"] = profile
        # 定义层先把该剖面的样例数据过一遍同一套校验，把诊断提前说清楚 ——
        # 不然页面上要等载荷出来才看到「代码不在底图里」这类问题。
        notes.extend(_profile_sample_notes(component, profile))

    region = {
        "role": role,
        "component": component,
        "children": [],
        "data": data,
        "binding": binding,
        "notes": _notes(notes),
    }
    return region, list(region["notes"])


def _profile_sample_notes(component: Mapping[str, Any], profile: str) -> list[str]:
    """把该供数剖面的样例数据先跑一遍校验，诊断提前进「说明」区。

    载荷构建时同一套校验还会再算一遍（数据相同、结论相同）；这里
    在定义层先说一遍，页面不用等载荷出来才看到问题。
    """
    component_type = str(component.get("type") or "")
    if component_type == "MAP":
        asset = map_asset(
            _text(component.get("mapAssetRef")) or DEFAULT_MAP_ASSET_REF
        ) or {}
        if str(component.get("mapMode") or "").upper() == "CHOROPLETH":
            _, diagnostics = validate_map_regions(
                _map_regions_for(profile), asset.get("regionCodes") or []
            )
        else:
            bounds = asset.get("bounds") if isinstance(asset.get("bounds"), Mapping) else {}
            _, diagnostics = validate_map_points(_map_points_for(profile), bounds)
        return [item["message"] for item in diagnostics]
    if component_type == "GANTT":
        # 反向日期是样例内部 start/end 互换，与具体日期无关 —— 用默认日期即可。
        base_date = date.fromisoformat(DEFAULT_GANTT_BASE_DATE)
        tz_name = _text(component.get("ganttTimezone")) or "Asia/Shanghai"
        _, diagnostics = validate_gantt_tasks(
            _gantt_tasks_for(profile, base_date, tz_name)
        )
        return [item["message"] for item in diagnostics]
    return []


def _map_component(
    title: str, bindings: Mapping[str, Any]
) -> tuple[dict[str, Any], str, list[str]]:
    """地图组件（点位 / 分区着色）。"""
    notes: list[str] = []
    mode = _text(bindings.get("mapMode")).upper()
    if mode not in ("POINT", "CHOROPLETH"):
        notes.append(
            f"地图模式「{mode or '（空）'}」不合法，已按 POINT（点位图）处理。"
        )
        mode = "POINT"

    asset_ref = _text(bindings.get("mapAssetRef")) or DEFAULT_MAP_ASSET_REF
    asset = map_asset(asset_ref)
    if asset is None:
        notes.append(
            f"地图资产「{asset_ref}」没有登记，已改用登记过的默认资产「{DEFAULT_MAP_ASSET_REF}」。"
        )
        asset_ref = DEFAULT_MAP_ASSET_REF
        asset = map_asset(DEFAULT_MAP_ASSET_REF) or {}
    # 回落后 asset_ref 必须同步成生效后的 ref：否则组件里记的还是没登记的名字，
    # 载荷层拿它查资产查不到，地图会没有底图（说明却写着「已改用默认资产」）。
    asset_ref = str(asset.get("assetRef") or asset_ref)

    projection = _text(bindings.get("mapProjection")).upper() or str(asset.get("projection") or "GEOGRAPHIC")
    if projection != str(asset.get("projection") or "").upper():
        notes.append(
            "底图坐标系是 {}（{}），不支持 {} 投影，已按 {} 绘制。".format(
                asset.get("crs"), asset.get("projection"), projection, asset.get("projection")
            )
        )
        projection = str(asset.get("projection") or "GEOGRAPHIC").upper()

    map_title = _text(bindings.get("mapTitle")) or _text(title)
    value_field = _text(bindings.get("mapValueField"))
    component = {
        "type": "MAP",
        "mapMode": mode,
        "mapAssetRef": asset_ref,
        "mapProjection": projection,
        "mapTitle": map_title,
        "mapValueField": value_field,
        "title": map_title,
    }
    return component, "DETAIL", notes


def _gantt_component(
    title: str, bindings: Mapping[str, Any]
) -> tuple[dict[str, Any], str, list[str]]:
    """甘特组件。"""
    notes: list[str] = []
    timezone_name = _text(bindings.get("ganttTimezone")) or "Asia/Shanghai"
    task_field = _text(bindings.get("ganttTaskField"))
    progress_field = _text(bindings.get("ganttProgressField"))
    component = {
        "type": "GANTT",
        "ganttTimezone": timezone_name,
        "ganttTaskField": task_field,
        "ganttProgressField": progress_field,
        "title": _text(title),
    }
    return component, "DETAIL", notes


def _diagram_component(
    title: str, bindings: Mapping[str, Any]
) -> tuple[dict[str, Any], str, list[str]]:
    """关系图组件（拓扑 / 流程 / 过程）。"""
    notes: list[str] = []
    form = _text(bindings.get("diagramForm")).upper()
    if form not in ("TOPOLOGY", "FLOW", "PROCESS"):
        notes.append(
            f"关系图形式「{form or '（空）'}」不合法，已按 FLOW（有向流程）处理。"
        )
        form = "FLOW"

    layout_id = _text(bindings.get("diagramLayout"))
    layout = diagram_layout(layout_id)
    if layout is None:
        if layout_id:
            notes.append(
                "关系图布局「{}」没有登记，已退回登记过的默认布局「{}」。".format(
                    layout_id, DEFAULT_DIAGRAM_LAYOUT_ID
                )
            )
        layout = diagram_layout(DEFAULT_DIAGRAM_LAYOUT_ID) or {}
        layout_id = str(layout.get("layoutId") or DEFAULT_DIAGRAM_LAYOUT_ID)
    else:
        layout_id = str(layout.get("layoutId") or layout_id)

    component = {
        "type": "DIAGRAM",
        "diagramForm": form,
        "diagramLayout": layout_id,
        "title": _text(title),
    }
    return component, "DESCRIPTION", notes


def _plugin_component(
    title: str, bindings: Mapping[str, Any]
) -> tuple[dict[str, Any], str, list[str]]:
    """注册插件组件。"""
    notes: list[str] = []
    plugin_ref = _text(bindings.get("pluginRef"))
    version = _text(bindings.get("pluginVersion"))

    raw_config = bindings.get("pluginConfig")
    if isinstance(raw_config, str) and raw_config.strip():
        try:
            raw_config = json.loads(raw_config)
        except ValueError:
            notes.append("插件参数不是合法的 JSON，已按未配置处理（插件会被明确拒绝）。")
            raw_config = None
    if raw_config is not None and not isinstance(raw_config, Mapping):
        notes.append("插件参数必须是一个对象，已按未配置处理（插件会被明确拒绝）。")
        raw_config = None

    entry = plugin(plugin_ref, version or None)
    if entry is None and plugin_ref:
        if _text(plugin_ref) in PLUGIN_REGISTRY:
            # 插件**登记过**，但版本没登记 —— 明确拒绝，不退回其它版本。
            notes.append(
                "插件「{}」的版本「{}」没有登记，已明确拒绝该插件（不退回其它版本）。".format(
                    plugin_ref, version
                )
            )
        else:
            # 插件标识**根本没登记**（模型把「已注册插件」直译成了占位标识）——
            # 退回登记过的默认插件并说明。这与地图底图、关系图布局的回落
            # 是同一套口径：用户要的是「系统登记的插件组件」，标识写错时
            # 应该给出登记过的那个，而不是让整块空着。
            notes.append(
                "插件「{}」没有登记，已改用登记过的默认插件「{}」。".format(
                    plugin_ref, DEFAULT_PLUGIN_REF
                )
            )
            plugin_ref = DEFAULT_PLUGIN_REF
            version = ""
            entry = plugin(DEFAULT_PLUGIN_REF)

    component = {
        "type": "PLUGIN",
        "pluginRef": plugin_ref,
        "pluginVersion": version,
        "pluginConfig": dict(raw_config) if isinstance(raw_config, Mapping) else {},
        "title": _text(title),
    }
    return component, "DESCRIPTION", notes


# --------------------------------------------------------------------------
# 八、载荷构造（后台模拟数据服务调用）
# --------------------------------------------------------------------------

def build_extended_payload(
    region: Mapping[str, Any],
    *,
    timezone: str,
    logical_date: str,
) -> dict[str, Any]:
    """构造第七批新组件的载荷（契约 ``payloadFields`` 里的键一个不缺）。

    ``region`` 是定义区域；``timezone`` / ``logical_date`` 来自报表上下文。
    """
    region_map = region if isinstance(region, Mapping) else {}
    component = region_map.get("component")
    component = component if isinstance(component, Mapping) else {}
    component_type = _text(component.get("type")).upper()
    profile = sample_profile(component)

    #: 契约 ``payloadFields`` 里那一类组件的载荷键。
    payload_key = {
        "MAP": "map",
        "GANTT": "gantt",
        "DIAGRAM": "diagram",
        "PLUGIN": "plugin",
    }.get(component_type)
    if payload_key is None:
        return {
            "dataSource": SIMULATED_DATA_SOURCE,
            "marker": SAMPLE_MARKER,
            "diagnostics": [
                _diag(
                    "EXTENDED_COMPONENT_UNKNOWN",
                    f"第七批没有这个组件类型：{component_type or '（空）'}。",
                )
            ],
        }
    if component_type == "MAP":
        inner = _map_payload(component, profile)
    elif component_type == "GANTT":
        inner = _gantt_payload(component, profile, timezone, logical_date)
    elif component_type == "DIAGRAM":
        inner = _diagram_payload(component, profile)
    else:
        inner = _plugin_payload(component, profile)
    return {
        payload_key: inner,
        "dataSource": SIMULATED_DATA_SOURCE,
        "marker": SAMPLE_MARKER,
    }


def _map_payload(component: Mapping[str, Any], profile: str) -> dict[str, Any]:
    """地图载荷：真实底图 + 点位 / 分区数值。"""
    diagnostics: list[dict[str, str]] = []
    asset_ref = _text(component.get("mapAssetRef")) or DEFAULT_MAP_ASSET_REF
    asset = map_asset(asset_ref)
    if asset is None:
        diagnostics.append(
            _diag("MAP_ASSET_UNKNOWN", f"地图资产「{asset_ref}」没有登记，没有底图可用。")
        )
        asset = {}

    mode = _text(component.get("mapMode")).upper() or "POINT"
    projection = _text(component.get("mapProjection")).upper() or str(asset.get("projection") or "GEOGRAPHIC")
    if asset and projection != str(asset.get("projection") or "").upper():
        diagnostics.append(
            _diag(
                "MAP_PROJECTION_MISMATCH",
                "底图坐标系是 {}（{}），不支持 {} 投影，已按 {} 绘制。".format(
                    asset.get("crs"), asset.get("projection"), projection, asset.get("projection")
                ),
            )
        )
        projection = str(asset.get("projection") or "GEOGRAPHIC").upper()

    points: list[dict[str, Any]] = []
    regions: list[dict[str, Any]] = []
    bounds = asset.get("bounds") if isinstance(asset.get("bounds"), Mapping) else {}
    if mode == "POINT":
        points, point_diagnostics = validate_map_points(_map_points_for(profile), bounds)
        diagnostics.extend(point_diagnostics)
    else:
        regions, region_diagnostics = validate_map_regions(
            _map_regions_for(profile), asset.get("regionCodes") or []
        )
        diagnostics.extend(region_diagnostics)

    null_region_codes = [
        str(region["code"]) for region in regions if region.get("value") is None
    ]
    return {
        "mode": mode,
        "assetRef": asset_ref,
        "assetUrl": str(asset.get("url") or ""),
        "mapName": asset_ref,
        "source": str(asset.get("source") or ""),
        "sourceLabel": str(asset.get("sourceLabel") or ""),
        "publisher": str(asset.get("publisher") or ""),
        "crs": str(asset.get("crs") or ""),
        "projection": projection,
        "license": str(asset.get("license") or ""),
        "attribution": str(asset.get("attribution") or ""),
        "regionCodeField": str(asset.get("regionCodeField") or "code"),
        "regionNameField": str(asset.get("regionNameField") or "name"),
        "adminLevel": str(asset.get("adminLevel") or ""),
        "featureCount": int(asset.get("featureCount") or 0),
        "center": list(asset.get("center") or [116.3683244, 39.915085]),
        "zoom": int(asset.get("zoom") or 4),
        "bounds": dict(bounds) if bounds else {},
        # 显示标题：**通用 title 优先**（改名操作改的就是它），再退回地图
        # 专有的 mapTitle —— 只认 mapTitle 的话，改名后画布上的标题还是旧名。
        "title": _text(component.get("title")) or _text(component.get("mapTitle")),
        "valueField": _text(component.get("mapValueField")),
        # 定义里声明的数值色阶（编辑能力 ``SET_MAP_STYLE`` 写进定义）；
        # 只接受「至少两个十六进制颜色」的清单，不合法就忽略并给默认。
        "valueColors": _declared_value_colors(component),
        "unit": "kWh",
        "points": points,
        "regions": regions,
        "nullRegionCodes": null_region_codes,
        "diagnostics": diagnostics,
    }


def _map_points_for(profile: str) -> list[dict[str, Any]]:
    """点位样例（按供数剖面取副本）。"""
    if profile == "EMPTY":
        return []
    points = [dict(point) for point in MAP_POINT_SAMPLE]
    if profile == "OUT_OF_RANGE_POINT":
        # 经度 200 —— 落在底图范围之外，必须被剔除并报出来。
        points.append(
            {
                "id": "pt_bad_range",
                "name": "越界探针点位",
                "longitude": 200.0,
                "latitude": 35.0,
                "value": 10.0,
                "unit": "kWh",
                "objectId": "dev-bad-range-01",
                "regionCode": "",
            }
        )
    return points


def _map_regions_for(profile: str) -> list[dict[str, Any]]:
    """分区样例（按供数剖面取副本）。"""
    if profile == "EMPTY":
        return []
    regions = [dict(region) for region in MAP_REGION_SAMPLE]
    if profile == "UNKNOWN_REGION_CODE":
        # 999999 不在底图里 —— 必须被剔除并报出来。
        regions.append({"code": "999999", "name": "不存在省", "value": 12.3, "unit": "kWh"})
    return regions


_HEX_COLOR_CHARS = set("0123456789abcdefABCDEF")


def _declared_value_colors(component: Mapping[str, Any]) -> list[str]:
    """定义里声明的分区色阶（非法清单整体忽略，返回空表 = 用前端默认）。"""
    raw = component.get("mapValueColors")
    if not isinstance(raw, (list, tuple)):
        return []
    colors: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if not text.startswith("#") or len(text) not in (4, 7, 9):
            return []
        if any(ch not in _HEX_COLOR_CHARS for ch in text[1:]):
            return []
        colors.append(text)
    return colors if len(colors) >= 2 else []


def _gantt_payload(
    component: Mapping[str, Any],
    profile: str,
    timezone: str,
    logical_date: str,
) -> dict[str, Any]:
    """甘特载荷：任务、时区与进度。"""
    diagnostics: list[dict[str, str]] = []
    tz_name = _text(timezone) or "Asia/Shanghai"
    base_date = _base_date_of(logical_date)
    tasks = _gantt_tasks_for(profile, base_date, tz_name)
    valid, task_diagnostics = validate_gantt_tasks(tasks)
    diagnostics.extend(task_diagnostics)
    # 显示名模板（编辑能力 ``SET_GANTT_TASK_DISPLAY`` 写进定义）：
    # 只改**显示名** —— 任务 ID、起止、进度与依赖一律不动。
    template = _text(component.get("ganttTaskNameTemplate"))
    if template and "{name}" in template:
        for task in valid:
            task["name"] = template.replace("{name}", str(task.get("name") or ""))
    return {
        "tasks": valid,
        "timezone": tz_name,
        "unit": "DAY",
        "baseDate": base_date.isoformat(),
        "title": _text(component.get("title")),
        "diagnostics": diagnostics,
    }


def _base_date_of(logical_date: Any) -> date:
    """从逻辑日期串里取日期（取不到就用固定兜底 —— 确定性）。"""
    text = _text(logical_date)
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            pass
    return date.fromisoformat(DEFAULT_GANTT_BASE_DATE)


def _zone_of(timezone_name: str):
    """取时区（有 ``zoneinfo`` 用它；没有就按固定偏移兜底）。"""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(timezone_name)
    except Exception:  # pragma: no cover - 没有时区库的环境
        minutes = _FALLBACK_UTC_OFFSET_MINUTES.get(timezone_name, 480)
        return _dt_timezone(timedelta(minutes=minutes))


def _iso_at(base_date: date, day_offset: int, hour: int, tz_name: str) -> str:
    """某个相对日 + 时刻的 ISO 串（带时区偏移）。"""
    naive = datetime(
        base_date.year,
        base_date.month,
        base_date.day,
        hour,
        0,
        tzinfo=_zone_of(tz_name),
    ) + timedelta(days=day_offset)
    return naive.isoformat()


def _gantt_tasks_for(profile: str, base_date: date, tz_name: str) -> list[dict[str, Any]]:
    """甘特任务样例（按供数剖面取副本）。"""
    if profile == "EMPTY":
        return []
    tasks: list[dict[str, Any]] = []
    for raw in GANTT_TASK_SAMPLE:
        start_day = int(raw["startDay"])
        end_day = int(raw["endDay"])
        if profile == "REVERSED_DATES" and raw["id"] == "t_handover":
            # 结束早于开始 —— 明确的反向日期，必须被拒绝。
            start_day, end_day = end_day, start_day
        tasks.append(
            {
                "id": raw["id"],
                "name": raw["name"],
                "start": _iso_at(base_date, start_day, int(raw["startHour"]), tz_name),
                "end": _iso_at(base_date, end_day, int(raw["endHour"]), tz_name),
                "progress": float(raw["progress"]),
                "dependencies": list(raw["dependencies"]),
            }
        )
    return tasks


def _diagram_payload(component: Mapping[str, Any], profile: str) -> dict[str, Any]:
    """关系图载荷：节点与有向边（**换形式不改节点 id、不改边**）。"""
    diagnostics: list[dict[str, str]] = []
    form = _text(component.get("diagramForm")).upper() or "FLOW"
    if form not in ("TOPOLOGY", "FLOW", "PROCESS"):
        diagnostics.append(
            _diag("DIAGRAM_FORM_INVALID", f"关系图形式「{form}」不合法，已按 FLOW 处理。")
        )
        form = "FLOW"

    layout_id = _text(component.get("diagramLayout"))
    layout = diagram_layout(layout_id)
    layout_fallback = False
    if layout is None:
        layout_fallback = True
        diagnostics.append(
            _diag(
                "DIAGRAM_LAYOUT_UNKNOWN",
                "关系图布局「{}」没有登记，已退回登记过的默认布局「{}」。".format(
                    layout_id or "（空）", DEFAULT_DIAGRAM_LAYOUT_ID
                ),
            )
        )
        layout = diagram_layout(DEFAULT_DIAGRAM_LAYOUT_ID) or {}
        layout_id = str(layout.get("layoutId") or DEFAULT_DIAGRAM_LAYOUT_ID)
    else:
        layout_id = str(layout.get("layoutId") or layout_id)

    nodes = [dict(node) for node in DIAGRAM_NODE_SAMPLE]
    edges = [dict(edge) for edge in DIAGRAM_EDGE_SAMPLE]
    if profile == "EMPTY":
        nodes = []
        edges = []
    valid_nodes, valid_edges, graph_diagnostics = validate_diagram_graph(nodes, edges)
    diagnostics.extend(graph_diagnostics)
    return {
        "form": form,
        "layout": layout_id,
        "layoutLabel": str(layout.get("label") or ""),
        "layoutParams": {
            "algorithm": str(layout.get("algorithm") or ""),
            "direction": str(layout.get("direction") or ""),
            "layerGap": int(layout.get("layerGap") or 90),
            "nodeGap": int(layout.get("nodeGap") or 80),
        },
        "layoutFallback": layout_fallback,
        "nodes": valid_nodes,
        "edges": valid_edges,
        "title": _text(component.get("title")),
        "diagnostics": diagnostics,
    }


def _plugin_payload(component: Mapping[str, Any], profile: str) -> dict[str, Any]:
    """插件载荷：登记的插件 + 校验过的参数 + 受控正文。"""
    diagnostics: list[dict[str, str]] = []
    plugin_ref = _text(component.get("pluginRef"))
    version = _text(component.get("pluginVersion"))
    config = component.get("pluginConfig")
    config = dict(config) if isinstance(config, Mapping) else {}

    if profile == "UNKNOWN_PLUGIN_VERSION":
        version = "9.9.9"
        diagnostics.append(
            _diag(
                "PLUGIN_VERSION_UNKNOWN",
                "插件「{}」的版本「9.9.9」没有登记，已明确拒绝该插件。".format(plugin_ref),
            )
        )
    if profile == "INVALID_PLUGIN_CONFIG":
        config = {"title": 12345, "notAllowed": "x"}
        diagnostics.append(
            _diag("PLUGIN_CONFIG_INVALID", "插件参数不符合登记的 Schema，已明确拒绝这份参数。")
        )

    entry = plugin(plugin_ref, version or None)
    if entry is None:
        if plugin_ref and not version and not any(
            item["code"] == "PLUGIN_VERSION_UNKNOWN" for item in diagnostics
        ):
            diagnostics.append(
                _diag("PLUGIN_UNKNOWN", f"插件「{plugin_ref}」没有登记，已明确拒绝该插件。")
            )
        elif not plugin_ref:
            diagnostics.append(
                _diag("PLUGIN_UNKNOWN", "没有指定插件，已明确拒绝该插件。")
            )
        return {
            "pluginRef": plugin_ref,
            "version": version,
            "config": {},
            "title": "",
            "subtitle": "",
            "body": {},
            "schema": {},
            "valid": False,
            "diagnostics": diagnostics,
        }

    cleaned, errors = validate_plugin_config(config, entry.get("configSchema") or {})
    if errors:
        diagnostics.append(
            _diag(
                "PLUGIN_CONFIG_INVALID",
                "插件参数不符合登记的 Schema：{}。已明确拒绝这份参数。".format("；".join(errors)),
            )
        )
        return {
            "pluginRef": entry["pluginRef"],
            "version": entry["version"],
            "config": {},
            "title": "",
            "subtitle": "",
            "body": {},
            "schema": copy.deepcopy(entry.get("configSchema") or {}),
            "valid": False,
            "diagnostics": diagnostics,
        }

    body = copy.deepcopy(entry.get("body") or {})
    title_field = entry.get("titleField")
    subtitle_field = entry.get("subtitleField")
    unit_field = entry.get("unitField")
    title = _text(cleaned.get(title_field)) if title_field else ""
    subtitle = _text(cleaned.get(subtitle_field)) if subtitle_field else ""
    unit = _text(cleaned.get(unit_field)) if unit_field else ""
    if not title:
        title = _text(component.get("title")) or entry["label"]
    if unit:
        for metric in body.get("metrics") or []:
            if isinstance(metric, dict) and not _text(metric.get("unit")):
                metric["unit"] = unit
    return {
        "pluginRef": entry["pluginRef"],
        "version": entry["version"],
        "config": cleaned,
        "title": title,
        "subtitle": subtitle,
        "unit": unit,
        "body": body,
        "schema": copy.deepcopy(entry.get("configSchema") or {}),
        "valid": True,
        "diagnostics": diagnostics,
    }


__all__ = [
    "DEFAULT_DIAGRAM_LAYOUT_ID",
    "DEFAULT_GANTT_BASE_DATE",
    "DEFAULT_MAP_ASSET_REF",
    "DIAGRAM_EDGE_SAMPLE",
    "DIAGRAM_LAYOUTS",
    "DIAGRAM_NODE_SAMPLE",
    "EXTENDED_COMPONENT_KINDS",
    "EXTENDED_SAMPLE_PROFILES",
    "GANTT_TASK_SAMPLE",
    "MAP_ASSETS",
    "MAP_POINT_SAMPLE",
    "MAP_REGION_SAMPLE",
    "PLUGIN_REGISTRY",
    "SAMPLE_MARKER",
    "SIMULATED_DATA_SOURCE",
    "build_extended_payload",
    "build_extended_region",
    "diagram_layout",
    "diagram_layout_refs",
    "map_asset",
    "map_asset_refs",
    "plugin",
    "plugin_refs",
    "sample_profile",
    "validate_diagram_graph",
    "validate_gantt_tasks",
    "validate_map_points",
    "validate_map_regions",
    "validate_plugin_config",
]
