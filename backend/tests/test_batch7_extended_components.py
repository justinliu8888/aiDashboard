"""第七批四类新组件（MAP / GANTT / DIAGRAM / PLUGIN）的**契约与诊断**断言。

为什么要有这个文件
------------------
第七批引入了四类新组件，每一类都有**自己的口径**：

* 地图 —— 底图必须是**已登记的真实 GeoJSON**；点位必须在经纬度范围内；
  分区代码必须**在底图里真实存在**；缺失是 ``null``（不是 0）。
* 甘特 —— 起止合法、进度在 [0,1]、依赖不悬空不成环；**反向日期被拒**。
* 关系图 —— 节点 id 唯一、边端点存在；重复 id / 悬空边 / 未知布局
  都要有**明确诊断**，不许静默。
* 插件 —— 版本与参数都要按登记处校验；未知版本被拒、非法参数被拒；
  参数里的标题**真的生效**。

这个文件把这些口径钉死，并且验证：

1. **载荷契约**：每一类组件的载荷都带齐契约 ``payloadFields`` 里的键；
2. **确定性**：同一个输入两次调用，载荷**逐字相同**；
3. **前端登记处不漂移**：前端镜像里的地图资产与布局登记项，
   与后端登记处**逐项对账**（防止两边各写一份）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_ROOT = _BACKEND_DIR.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.services.extended_component_service import (  # noqa: E402
    DEFAULT_DIAGRAM_LAYOUT_ID,
    DEFAULT_MAP_ASSET_REF,
    DEFAULT_PLUGIN_REF,
    DIAGRAM_LAYOUTS,
    MAP_ASSETS,
    PLUGIN_REGISTRY,
    build_extended_payload,
    build_extended_region,
    diagram_layout,
    diagram_layout_refs,
    map_asset,
    map_asset_refs,
    plugin,
    plugin_refs,
    validate_diagram_graph,
    validate_gantt_tasks,
    validate_plugin_config,
)
from app.services.extended_contract import EXTENDED_COMPONENT_TYPES  # noqa: E402

#: **真实的**底图资产（只读 —— 本测试只读它，不改它）。
GEOJSON_PATH = _ROOT / "frontend" / "pages" / "assets" / "geo" / "china-provinces.json"

#: 前端渲染模块（只读 —— 本测试只读它）。
FRONTEND_JS_PATH = _ROOT / "frontend" / "pages" / "workbench_extended_components.js"


# --------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def geojson() -> dict:
    """真实底图文件（读一次，全模块共用）。"""
    assert GEOJSON_PATH.exists(), f"真实底图资产不在：{GEOJSON_PATH}"
    return json.loads(GEOJSON_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def geojson_codes(geojson: dict) -> set[str]:
    """底图里**真实存在**的行政区代码集合。"""
    codes: set[str] = set()
    for feature in geojson.get("features") or []:
        properties = feature.get("properties") or {}
        code = properties.get("code")
        if code:
            codes.add(str(code))
    return codes


@pytest.fixture(scope="module")
def frontend_registries() -> dict:
    """前端模块里的两个登记块（抠出来解析，与后端对账）。"""
    text = FRONTEND_JS_PATH.read_text(encoding="utf-8")
    return {
        "mapAssets": _extract_json_literal(text, "const MAP_ASSETS = "),
        "diagramLayouts": _extract_json_literal(text, "const DIAGRAM_LAYOUTS = "),
    }


def _extract_json_literal(text: str, marker: str) -> dict:
    """从 JS 源码里抠出一个 JSON 形态的对象字面量。"""
    start = text.index(marker) + len(marker)
    depth = 0
    end = start
    for index in range(start, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                end = index + 1
                break
    return json.loads(text[start:end])


def _region(kind: str, title: str, bindings: dict | None = None) -> dict:
    region, _notes = build_extended_region(
        kind, title=title, region_id=f"r_{kind}", bindings=bindings or {}
    )
    return region


def _payload(kind: str, bindings: dict | None = None, **kwargs) -> dict:
    region = _region(kind, f"{kind} 标题", bindings)
    return build_extended_payload(
        region,
        timezone=kwargs.pop("timezone", "Asia/Shanghai"),
        logical_date=kwargs.pop("logical_date", "2026-11-11"),
    )


# --------------------------------------------------------------------------
# 一、地图
# --------------------------------------------------------------------------

def test_map_asset_is_registered_and_file_exists() -> None:
    """已登记的地图资产存在，且**真实文件存在**。"""
    assert MAP_ASSETS, "地图资产登记处不能是空的。"
    assert DEFAULT_MAP_ASSET_REF in MAP_ASSETS
    for ref, entry in MAP_ASSETS.items():
        assert entry["assetRef"] == ref
        assert entry["url"], f"{ref} 没有登记底图地址。"
        assert entry["source"].startswith("http"), f"{ref} 没有登记来源 URL。"
        assert entry["crs"] == "EPSG:4326", f"{ref} 的坐标系没写清楚。"
        assert entry["projection"] == "GEOGRAPHIC"
        assert entry["license"] and entry["attribution"]
    default = map_asset(DEFAULT_MAP_ASSET_REF)
    assert default is not None
    assert default["url"].endswith("china-provinces.json")
    # 登记项指向的**本地文件必须真的在**。
    local = _ROOT / "frontend" / "pages" / "assets" / "geo" / "china-provinces.json"
    assert local.exists(), "登记的底图文件不在工作区里。"


def test_unregistered_map_asset_returns_none() -> None:
    """未登记的资产返回 ``None``（不接受任意路径）。"""
    assert map_asset("not_registered_asset") is None
    assert map_asset("") is None
    assert map_asset("../../etc/passwd") is None
    assert map_asset("/playground/pages/assets/geo/china-provinces.json") is None
    assert map_asset_refs() == sorted(MAP_ASSETS)


def test_map_point_coordinates_are_inside_real_bounds(geojson: dict) -> None:
    """POINT 模式的坐标落在真实经纬度范围内。"""
    payload = _payload("map", {"mapMode": "POINT"})
    points = payload["map"]["points"]
    assert points, "点位样例不能是空的。"
    for point in points:
        assert -180.0 <= point["longitude"] <= 180.0
        assert -90.0 <= point["latitude"] <= 90.0
        # 任务书给的「中国境内合理范围」。
        assert 73.0 <= point["longitude"] <= 135.0, point
        assert 18.0 <= point["latitude"] <= 54.0, point
        assert point["objectId"], "点位必须带稳定身份（objectId）。"
        assert point["id"]
        assert point["name"]
        assert point["unit"]


def _point_in_ring(lng: float, lat: float, ring: list) -> bool:
    """射线法：点是否落在**一个环**里。"""
    inside = False
    count = len(ring)
    for index in range(count):
        x1, y1 = ring[index][0], ring[index][1]
        x2, y2 = ring[(index + 1) % count][0], ring[(index + 1) % count][1]
        if (y1 > lat) != (y2 > lat):
            slope = (x2 - x1) * (lat - y1) / ((y2 - y1) or 1e-12)
            if lng < x1 + slope:
                inside = not inside
    return inside


def _point_in_geometry(lng: float, lat: float, geometry: dict) -> bool:
    """点是否落在这个 Polygon / MultiPolygon 里。"""
    kind = str((geometry or {}).get("type") or "")
    coordinates = (geometry or {}).get("coordinates") or []
    if kind == "Polygon":
        polygons = [coordinates]
    elif kind == "MultiPolygon":
        polygons = coordinates
    else:
        return False
    for polygon in polygons:
        if not polygon:
            continue
        if _point_in_ring(lng, lat, polygon[0]):
            # 洞（内环）里算「不在里面」。
            in_hole = False
            for hole in polygon[1:]:
                if _point_in_ring(lng, lat, hole):
                    in_hole = True
                    break
            if not in_hole:
                return True
    return False


def test_map_points_are_inside_the_real_provinces(geojson: dict) -> None:
    """点位落在**底图里真实存在的行政区多边形**里。

    判据是「点在该行政区的**真实边界内**」，不是「离省会近」——
    海南省很大，三亚离海口 0.8 度以上，但它**确实在海南境内**。
    """
    payload = _payload("map", {"mapMode": "POINT"})
    by_code: dict[str, dict] = {}
    for feature in geojson.get("features") or []:
        properties = feature.get("properties") or {}
        code = properties.get("code")
        geometry = feature.get("geometry")
        if code and isinstance(geometry, dict):
            by_code[str(code)] = geometry
    assert by_code, "底图里没有可用的行政区几何。"
    for point in payload["map"]["points"]:
        code = point.get("regionCode")
        assert code in by_code, f"点位没有对应到底图里的真实行政区：{point}"
        inside = _point_in_geometry(
            float(point["longitude"]), float(point["latitude"]), by_code[code]
        )
        assert inside, f"点位落在行政区 {code} 的边界之外：{point}"


def test_choropleth_codes_exist_in_real_geojson(geojson_codes: set[str]) -> None:
    """CHOROPLETH 的代码**都能在真实底图文件里找到**。"""
    payload = _payload("map", {"mapMode": "CHOROPLETH"})
    regions = payload["map"]["regions"]
    assert regions, "分区样例不能是空的。"
    for region in regions:
        assert region["code"] in geojson_codes, (
            f"行政区代码「{region['code']}」不在真实底图里。"
        )
    assert not payload["map"]["diagnostics"], payload["map"]["diagnostics"]


def test_missing_region_value_is_null_not_zero(geojson_codes: set[str]) -> None:
    """缺失值用 ``null``，**不是 0**。"""
    payload = _payload("map", {"mapMode": "CHOROPLETH"})
    regions = payload["map"]["regions"]
    nulls = [item for item in regions if item["value"] is None]
    assert nulls, "分区样例里要有一个明确的缺失区域。"
    for item in nulls:
        assert item["value"] is None
        assert item["value"] != 0
    assert payload["map"]["nullRegionCodes"], "缺失区域必须能被前端识别出来。"
    for code in payload["map"]["nullRegionCodes"]:
        assert code in geojson_codes


def test_unknown_region_code_is_diagnosed_and_dropped(geojson_codes: set[str]) -> None:
    """未知行政区代码：**明确诊断 + 剔除**，不静默。"""
    region, notes = build_extended_region(
        "map",
        title="分区图",
        region_id="r_map",
        bindings={"mapMode": "CHOROPLETH", "dataProfile": "UNKNOWN_REGION_CODE"},
    )
    assert any("999999" in note for note in notes), notes
    payload = build_extended_payload(region, timezone="Asia/Shanghai", logical_date="2026-11-11")
    codes = [item["code"] for item in payload["map"]["regions"]]
    assert "999999" not in codes
    for code in codes:
        assert code in geojson_codes
    diagnostics = payload["map"]["diagnostics"]
    assert any(item["code"] == "MAP_REGION_CODE_UNKNOWN" for item in diagnostics), diagnostics
    assert any("999999" in item["message"] for item in diagnostics), diagnostics


def test_out_of_range_point_is_diagnosed_and_dropped() -> None:
    """越界坐标：**明确诊断 + 剔除**，不静默。"""
    region, notes = build_extended_region(
        "map",
        title="点位图",
        region_id="r_map",
        bindings={"mapMode": "POINT", "dataProfile": "OUT_OF_RANGE_POINT"},
    )
    assert any("越界" in note for note in notes), notes
    payload = build_extended_payload(region, timezone="Asia/Shanghai", logical_date="2026-11-11")
    points = payload["map"]["points"]
    assert points
    for point in points:
        assert 73.0 <= point["longitude"] <= 135.0
        assert 18.0 <= point["latitude"] <= 54.0
    diagnostics = payload["map"]["diagnostics"]
    assert any(item["code"] == "MAP_POINT_OUT_OF_RANGE" for item in diagnostics), diagnostics


def test_unregistered_asset_in_region_falls_back_with_note() -> None:
    """区域里指定了未登记资产 → 退回登记过的默认资产，**并说明**。"""
    region, notes = build_extended_region(
        "map",
        title="点位图",
        region_id="r_map",
        bindings={"mapMode": "POINT", "mapAssetRef": "no_such_asset"},
    )
    assert any("没有登记" in note for note in notes), notes
    payload = build_extended_payload(region, timezone="Asia/Shanghai", logical_date="2026-11-11")
    assert payload["map"]["assetRef"] == DEFAULT_MAP_ASSET_REF
    assert payload["map"]["assetUrl"].endswith("china-provinces.json")


def test_map_payload_carries_source_and_crs() -> None:
    """载荷里带得出来源与坐标系（页面上的「来源/坐标系」不是编的）。"""
    payload = _payload("map", {"mapMode": "POINT"})
    assert payload["map"]["source"].startswith("http")
    assert payload["map"]["crs"] == "EPSG:4326"
    assert payload["map"]["projection"] == "GEOGRAPHIC"
    assert payload["map"]["attribution"]
    assert payload["map"]["regionCodeField"] == "code"


# --------------------------------------------------------------------------
# 二、甘特
# --------------------------------------------------------------------------

def test_gantt_tasks_are_valid() -> None:
    """起止合法、进度合法、依赖不悬空。"""
    payload = _payload("gantt")
    tasks = payload["gantt"]["tasks"]
    assert len(tasks) >= 3, "甘特至少要有三项任务。"
    ids = {task["id"] for task in tasks}
    assert len(ids) == len(tasks), "任务 id 必须唯一。"
    for task in tasks:
        assert task["start"] < task["end"], task
        assert task["start"].endswith("+08:00") or "T" in task["start"], task
        assert 0.0 <= task["progress"] <= 1.0, task
        for dep in task["dependencies"]:
            assert dep in ids, f"依赖指向了不存在的任务：{dep}"
    assert payload["gantt"]["timezone"] == "Asia/Shanghai"


def test_gantt_dependencies_have_no_cycle() -> None:
    """依赖**无环**。"""
    payload = _payload("gantt")
    deps = {task["id"]: list(task["dependencies"]) for task in payload["gantt"]["tasks"]}

    def reaches(start: str, target: str, seen: set[str]) -> bool:
        if start == target:
            return True
        if start in seen:
            return False
        seen.add(start)
        return any(reaches(dep, target, seen) for dep in deps.get(start, []))

    for task_id in deps:
        for dep in deps[task_id]:
            assert not reaches(dep, task_id, set()), f"依赖成环：{task_id} → {dep}"


def test_reversed_dates_are_rejected() -> None:
    """反向日期（start > end）**明确拒绝**。"""
    region, notes = build_extended_region(
        "gantt",
        title="改造计划",
        region_id="r_gantt",
        bindings={"dataProfile": "REVERSED_DATES"},
    )
    assert any("反向日期" in note for note in notes), notes
    payload = build_extended_payload(region, timezone="Asia/Shanghai", logical_date="2026-11-11")
    tasks = payload["gantt"]["tasks"]
    assert tasks
    for task in tasks:
        assert task["start"] < task["end"], task
    diagnostics = payload["gantt"]["diagnostics"]
    assert any(item["code"] == "GANTT_TASK_TIME_REVERSED" for item in diagnostics), diagnostics
    # 被拒的任务**不进载荷**。
    assert all(task["id"] != "t_handover" for task in tasks)


def test_gantt_validator_rejects_bad_input() -> None:
    """校验器本身：反向日期 / 悬空依赖 / 成环 / 重复 id 都要拒。"""
    reversed_tasks = [
        {"id": "a", "name": "A", "start": "2026-11-11T10:00:00+08:00",
         "end": "2026-11-11T09:00:00+08:00", "progress": 0.5, "dependencies": []}
    ]
    valid, diagnostics = validate_gantt_tasks(reversed_tasks)
    assert valid == []
    assert any(item["code"] == "GANTT_TASK_TIME_REVERSED" for item in diagnostics)

    dangling = [
        {"id": "a", "name": "A", "start": "2026-11-11T09:00:00+08:00",
         "end": "2026-11-11T18:00:00+08:00", "progress": 0.5, "dependencies": ["ghost"]}
    ]
    valid, diagnostics = validate_gantt_tasks(dangling)
    assert len(valid) == 1
    assert valid[0]["dependencies"] == []
    assert any(item["code"] == "GANTT_DEPENDENCY_UNKNOWN" for item in diagnostics)

    cyclic = [
        {"id": "a", "name": "A", "start": "2026-11-11T09:00:00+08:00",
         "end": "2026-11-11T18:00:00+08:00", "progress": 0.5, "dependencies": ["b"]},
        {"id": "b", "name": "B", "start": "2026-11-11T09:00:00+08:00",
         "end": "2026-11-11T18:00:00+08:00", "progress": 0.5, "dependencies": ["a"]},
    ]
    valid, diagnostics = validate_gantt_tasks(cyclic)
    assert len(valid) == 2
    for task in valid:
        assert len(task["dependencies"]) <= 1
    assert any(item["code"] == "GANTT_DEPENDENCY_CYCLE" for item in diagnostics)

    duplicated = [
        {"id": "a", "name": "A1", "start": "2026-11-11T09:00:00+08:00",
         "end": "2026-11-11T18:00:00+08:00", "progress": 0.5, "dependencies": []},
        {"id": "a", "name": "A2", "start": "2026-11-11T09:00:00+08:00",
         "end": "2026-11-11T18:00:00+08:00", "progress": 0.5, "dependencies": []},
    ]
    valid, diagnostics = validate_gantt_tasks(duplicated)
    assert len(valid) == 1
    assert any(item["code"] == "GANTT_TASK_ID_DUPLICATE" for item in diagnostics)


def test_gantt_progress_out_of_range_is_corrected_and_diagnosed() -> None:
    """进度不在 [0,1] 内 → 明确诊断并纠正（载荷里的进度一定合法）。"""
    tasks = [
        {"id": "a", "name": "A", "start": "2026-11-11T09:00:00+08:00",
         "end": "2026-11-11T18:00:00+08:00", "progress": 1.8, "dependencies": []}
    ]
    valid, diagnostics = validate_gantt_tasks(tasks)
    assert valid[0]["progress"] == 1.0
    assert any(item["code"] == "GANTT_TASK_PROGRESS_INVALID" for item in diagnostics)


# --------------------------------------------------------------------------
# 三、关系图
# --------------------------------------------------------------------------

def test_diagram_nodes_and_edges_are_valid() -> None:
    """节点 id 唯一、边端点存在、孤立节点允许。"""
    payload = _payload("diagram")
    nodes = payload["diagram"]["nodes"]
    edges = payload["diagram"]["edges"]
    assert nodes and edges
    ids = [node["id"] for node in nodes]
    assert len(set(ids)) == len(ids), "节点 id 必须唯一。"
    for node in nodes:
        assert node["id"] and node["label"]
    for edge in edges:
        assert edge["from"] in ids, edge
        assert edge["to"] in ids, edge
        assert edge["direction"] in ("FORWARD", "BACKWARD")
    # 孤立节点：没有任何边指向它 —— 允许，但必须画出来。
    connected = {edge["from"] for edge in edges} | {edge["to"] for edge in edges}
    isolated = [node["id"] for node in nodes if node["id"] not in connected]
    assert isolated, "样例里要有一个孤立节点（验证它不会被丢掉）。"


def test_diagram_edge_direction_is_preserved() -> None:
    """边的方向要保留（BACKWARD 不被改成 FORWARD）。"""
    payload = _payload("diagram")
    backward = [edge for edge in payload["diagram"]["edges"] if edge["direction"] == "BACKWARD"]
    assert backward, "样例里要有一条反向边。"


def test_diagram_duplicate_id_and_dangling_edge_are_diagnosed() -> None:
    """重复 id / 悬空边：**明确诊断 + 剔除**。"""
    nodes = [
        {"id": "a", "label": "A", "kind": "DEVICE", "group": "G"},
        {"id": "a", "label": "A2", "kind": "DEVICE", "group": "G"},
        {"id": "b", "label": "B", "kind": "DEVICE", "group": "G"},
    ]
    edges = [
        {"from": "a", "to": "b", "label": "", "direction": "FORWARD"},
        {"from": "a", "to": "ghost", "label": "", "direction": "FORWARD"},
    ]
    valid_nodes, valid_edges, diagnostics = validate_diagram_graph(nodes, edges)
    assert [node["id"] for node in valid_nodes] == ["a", "b"]
    assert len(valid_edges) == 1
    codes = {item["code"] for item in diagnostics}
    assert "DIAGRAM_NODE_ID_DUPLICATE" in codes
    assert "DIAGRAM_EDGE_ENDPOINT_UNKNOWN" in codes


def test_unknown_layout_falls_back_with_diagnosis() -> None:
    """未知布局 → 退回**已登记的默认布局**，并说明。"""
    region, notes = build_extended_region(
        "diagram",
        title="关系图",
        region_id="r_diagram",
        bindings={"diagramLayout": "no_such_layout"},
    )
    assert any("没有登记" in note for note in notes), notes
    payload = build_extended_payload(region, timezone="Asia/Shanghai", logical_date="2026-11-11")
    assert payload["diagram"]["layout"] == DEFAULT_DIAGRAM_LAYOUT_ID
    assert payload["diagram"]["layoutFallback"] is True
    diagnostics = payload["diagram"]["diagnostics"]
    assert any(item["code"] == "DIAGRAM_LAYOUT_UNKNOWN" for item in diagnostics), diagnostics
    assert any("no_such_layout" in item["message"] for item in diagnostics)


def test_diagram_layouts_are_registered() -> None:
    """至少三个布局，每个带 layoutId 与中文名。"""
    assert len(DIAGRAM_LAYOUTS) >= 3
    for layout_id, entry in DIAGRAM_LAYOUTS.items():
        assert entry["layoutId"] == layout_id
        assert entry["label"], f"{layout_id} 没有中文名。"
        assert entry["algorithm"], f"{layout_id} 没有登记布局算法。"
        assert diagram_layout(layout_id) is not None
    assert diagram_layout("no_such_layout") is None
    assert diagram_layout_refs() == sorted(DIAGRAM_LAYOUTS)


def test_diagram_form_change_keeps_node_identity_and_edges() -> None:
    """换 form：**节点 id 与边不变**。"""
    seen: list[tuple[list[str], list[str]]] = []
    for form in ("TOPOLOGY", "FLOW", "PROCESS"):
        payload = _payload("diagram", {"diagramForm": form})
        nodes = [node["id"] for node in payload["diagram"]["nodes"]]
        edges = [f"{edge['from']}->{edge['to']}" for edge in payload["diagram"]["edges"]]
        seen.append((nodes, edges))
    assert seen[0] == seen[1] == seen[2]


# --------------------------------------------------------------------------
# 四、插件
# --------------------------------------------------------------------------

def test_registered_plugin_can_be_fetched() -> None:
    """已登记插件可取到（含版本与参数 Schema）。"""
    assert PLUGIN_REGISTRY
    for ref, entry in PLUGIN_REGISTRY.items():
        assert entry["pluginRef"] == ref
        assert entry["defaultVersion"] in entry["versions"]
        got = plugin(ref)
        assert got is not None
        assert got["pluginRef"] == ref
        assert got["version"] == entry["defaultVersion"]
        assert got["configSchema"], f"{ref} 没有登记参数 Schema。"
    assert plugin_refs() == sorted(PLUGIN_REGISTRY)


def test_unknown_plugin_and_unknown_version_are_rejected() -> None:
    """未登记插件 / 未知版本 → ``None``（**明确拒绝**）。"""
    assert plugin("no_such_plugin") is None
    assert plugin("extended_metric_panel", "9.9.9") is None
    assert plugin("extended_metric_panel", "") is not None  # 空版本 = 用默认版本


def test_unknown_plugin_version_in_region_is_diagnosed() -> None:
    """区域里写了未知版本 → **明确拒绝**（不退回别的版本）。"""
    region, notes = build_extended_region(
        "plugin",
        title="插件",
        region_id="r_plugin",
        bindings={"pluginRef": "extended_metric_panel", "pluginVersion": "9.9.9"},
    )
    assert any("9.9.9" in note for note in notes), notes
    payload = build_extended_payload(region, timezone="Asia/Shanghai", logical_date="2026-11-11")
    assert payload["plugin"]["valid"] is False
    diagnostics = payload["plugin"]["diagnostics"]
    assert any(item["code"] == "PLUGIN_VERSION_UNKNOWN" for item in diagnostics), diagnostics


def test_illegal_plugin_config_is_rejected() -> None:
    """非法参数 → **明确拒绝**（不静默忽略）。"""
    schema = plugin("extended_metric_panel", "1.0.0")["configSchema"]
    cleaned, errors = validate_plugin_config({"title": 123, "notAllowed": "x"}, schema)
    assert errors, "非法参数必须报错。"
    assert "notAllowed" not in cleaned
    assert "title" not in cleaned

    region, notes = build_extended_region(
        "plugin",
        title="插件",
        region_id="r_plugin",
        bindings={
            "pluginRef": "extended_metric_panel",
            "pluginVersion": "1.0.0",
            "pluginConfig": {"title": 123, "notAllowed": "x"},
        },
    )
    assert any("插件参数" in note for note in notes), notes
    payload = build_extended_payload(region, timezone="Asia/Shanghai", logical_date="2026-11-11")
    assert payload["plugin"]["valid"] is False
    assert payload["plugin"]["config"] == {}
    diagnostics = payload["plugin"]["diagnostics"]
    assert any(item["code"] == "PLUGIN_CONFIG_INVALID" for item in diagnostics), diagnostics


def test_plugin_config_title_really_takes_effect() -> None:
    """参数里的标题**真的生效**（载荷里带出去）。"""
    payload = _payload(
        "plugin",
        {
            "pluginRef": "extended_metric_panel",
            "pluginVersion": "1.0.0",
            "pluginConfig": {"title": "机房能效面板", "subtitle": "本周", "unit": "kWh"},
        },
    )
    plugin_block = payload["plugin"]
    assert plugin_block["valid"] is True
    assert plugin_block["title"] == "机房能效面板"
    assert plugin_block["subtitle"] == "本周"
    assert plugin_block["config"]["title"] == "机房能效面板"
    assert plugin_block["body"]["kind"] == "METRIC_PANEL"
    assert plugin_block["body"]["metrics"], "插件正文要有真实内容。"
    assert plugin_block["schema"], "载荷里要带得出登记的 Schema。"


def test_plugin_does_not_execute_user_code() -> None:
    """插件**不执行用户代码**：参数里塞脚本不会被当成脚本，只会被拒。"""
    schema = plugin("extended_metric_panel", "1.0.0")["configSchema"]
    cleaned, errors = validate_plugin_config({"title": "<script>alert(1)</script>"}, schema)
    assert cleaned["title"] == "<script>alert(1)</script>"  # 只是文本，不执行
    assert not errors
    cleaned, errors = validate_plugin_config({"onClick": "alert(1)"}, schema)
    assert errors, "Schema 之外的参数要被拒。"


def test_unregistered_plugin_ref_falls_back_to_registered_default() -> None:
    """插件标识**没登记** → 退回登记过的默认插件，并**说明**。

    实测踩到过：模型把「系统登记的一个插件」直译成占位标识
    ``registered_extension_plugin``，原先直接拒绝 → 整块区域空着，
    方案里其余 19 个区域都正常，就这一块出不来内容。
    """
    region, notes = build_extended_region(
        "plugin",
        title="注册扩展示例",
        region_id="r_plugin",
        bindings={"pluginRef": "registered_extension_plugin"},
    )
    assert any("没有登记" in note and "默认插件" in note for note in notes), notes
    payload = build_extended_payload(
        region, timezone="Asia/Shanghai", logical_date="2026-11-11"
    )
    plugin_block = payload["plugin"]
    assert plugin_block["valid"] is True, plugin_block
    assert plugin_block["pluginRef"] == DEFAULT_PLUGIN_REF
    assert plugin_block["body"], "回落的默认插件要有真实内容。"


def test_registered_plugin_with_unknown_version_is_still_rejected() -> None:
    """插件**登记过**但版本没登记 → 仍然**明确拒绝**（不退回其它版本）。"""
    region, notes = build_extended_region(
        "plugin",
        title="注册扩展示例",
        region_id="r_plugin",
        bindings={"pluginRef": "extended_metric_panel", "pluginVersion": "9.9.9"},
    )
    assert any("没有登记" in note and "版本" in note for note in notes), notes
    payload = build_extended_payload(
        region, timezone="Asia/Shanghai", logical_date="2026-11-11"
    )
    assert payload["plugin"]["valid"] is False


# --------------------------------------------------------------------------
# 五、载荷契约
# --------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["map", "gantt", "diagram", "plugin"])
def test_payload_carries_every_contract_field(kind: str) -> None:
    """每一类组件的载荷都带齐契约 ``payloadFields`` 里的键。"""
    contract = EXTENDED_COMPONENT_TYPES[kind.upper()]
    payload = _payload(kind)
    for field in contract["payloadFields"]:
        assert field in payload, f"{kind} 的载荷缺字段：{field}"
    assert payload["dataSource"] == "simulated"


def test_region_has_no_conversion_layer_fields() -> None:
    """区域里**不含** id / name / layout / templateBinding（转换层统一补）。"""
    for kind in ("map", "gantt", "diagram", "plugin"):
        region, notes = build_extended_region(
            kind, title="标题", region_id=f"r_{kind}", bindings={}
        )
        for key in ("id", "name", "layout", "templateBinding"):
            assert key not in region, f"{kind} 的区域不该带 {key}。"
        assert region["role"]
        assert region["component"]["type"] == kind.upper()
        assert region["children"] == []
        assert region["data"] and region["binding"]
        assert isinstance(notes, list)


def test_unknown_kind_is_rejected() -> None:
    """不是第七批的组件类型 → 明确拒绝。"""
    with pytest.raises(ValueError):
        build_extended_region("not_a_kind", title="x", region_id="r", bindings={})


# --------------------------------------------------------------------------
# 六、确定性
# --------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["map", "gantt", "diagram", "plugin"])
def test_payload_is_deterministic(kind: str) -> None:
    """同一个输入两次调用 → 载荷**逐字相同**。"""
    first = _payload(kind)
    second = _payload(kind)
    assert json.dumps(first, sort_keys=True, ensure_ascii=False) == json.dumps(
        second, sort_keys=True, ensure_ascii=False
    )


def test_payload_is_deterministic_across_timezones() -> None:
    """不同时区 → 时刻不同，但**结构一样**（甘特按登记时区出 ISO 串）。"""
    shanghai = _payload("gantt", timezone="Asia/Shanghai")
    tokyo = _payload("gantt", timezone="Asia/Tokyo")
    assert len(shanghai["gantt"]["tasks"]) == len(tokyo["gantt"]["tasks"])
    assert shanghai["gantt"]["tasks"][0]["start"].endswith("+08:00")
    assert tokyo["gantt"]["tasks"][0]["start"].endswith("+09:00")
    assert tokyo["gantt"]["tasks"][0]["start"] < tokyo["gantt"]["tasks"][0]["end"]


# --------------------------------------------------------------------------
# 七、前端登记处与后端对账（两边不许漂移）
# --------------------------------------------------------------------------

def test_frontend_map_assets_match_backend(frontend_registries: dict) -> None:
    """前端地图资产登记项与后端**逐项一致**。"""
    front = frontend_registries["mapAssets"]
    assert set(front) == set(MAP_ASSETS)
    for ref, entry in MAP_ASSETS.items():
        mirrored = front[ref]
        assert mirrored["assetRef"] == entry["assetRef"]
        assert mirrored["url"] == entry["url"]
        assert mirrored["crs"] == entry["crs"]
        assert mirrored["projection"] == entry["projection"]
        assert mirrored["source"] == entry["source"]
        assert mirrored["label"] == entry["label"]
        assert mirrored["regionCodeField"] == entry["regionCodeField"]


def test_frontend_diagram_layouts_match_backend(frontend_registries: dict) -> None:
    """前端布局登记项与后端**逐项一致**。"""
    front = frontend_registries["diagramLayouts"]
    assert set(front) == set(DIAGRAM_LAYOUTS)
    for layout_id, entry in DIAGRAM_LAYOUTS.items():
        mirrored = front[layout_id]
        assert mirrored["layoutId"] == entry["layoutId"]
        assert mirrored["label"] == entry["label"]
        assert mirrored["algorithm"] == entry["algorithm"]
        assert mirrored["direction"] == entry["direction"]
        assert mirrored["layerGap"] == entry["layerGap"]
        assert mirrored["nodeGap"] == entry["nodeGap"]
