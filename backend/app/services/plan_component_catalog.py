"""方案提示词里的**组件能力块**（自动生成，不手抄）。

方案提示词（``app/agents/prompts/report_plan.md``）只讲流程与规则；
「有哪些组件类型、每个类型能绑哪些字段、有哪些已登记图片资产」这些
**取值域**由这里从真实登记项渲染出来，追加到提示词尾部。

这样取值域只定义一次：

* 组件类型取值域 → ``app.schemas.report_plan.ComponentType``；
* 图片资产 / 图例符号 / 字段目录 → ``app.services.report_component_registry``。

改了登记项，提示词里的清单跟着变（进程重载后生效）。
"""
from __future__ import annotations

from app.schemas.report_plan import ComponentType
from app.services.report_component_registry import (
    MATRIX_FIELDS,
    PIVOT_FIELDS,
    REPEATER_FIELDS,
    TIMELINE_FIELDS,
    field_refs,
    image_asset_refs,
    legend_symbol_refs,
)


#: 第四批组件在方案里的**中文名**与**一句话说明**。
#:
#: 说明文字写在这里（提示词要读人话），但**取值域**（哪些组件类型合法、
#: 哪些字段能绑）一律从登记处读 —— 这里不重复一份白名单。
_BATCH4_COMPONENT_HELP: dict[str, tuple[str, str]] = {
    "image": ("图片", "引用系统已登记的本地示意图片，可带替代文本、适配方式与图注。"),
    "legend": ("独立图例", "一组名称 + 颜色的图例项，只解释颜色与符号，不联动其他图表。"),
    "divider": ("分隔线", "一条水平或垂直的分隔线。"),
    "spacer": ("留白", "一段固定尺寸的空白，用于拉开两块之间的距离。"),
    "repeater": (
        "重复区",
        "按一个字段分组，每组重复显示同一套子模板；每组只给自己的数据。",
    ),
    "timeline": ("时间线", "按时间排列的事件序列：事件时间、事件名称、事件分类。"),
    "matrix": ("矩阵", "两个维度交叉的一张表：行维度、列维度、值。"),
    "pivot_table": (
        "透视表",
        "多级行维度、列维度与多个指标值的交叉表；总计来自后台已绑定的汇总结果。",
    ),
    # 第五批：参数面板消费的是**参数**，不是指标 —— 它放在同一张表里，
    # 是为了让「有哪些组件类型」只在一处取值。
    "parameter_panel": (
        "参数面板",
        "一块可设置参数的区域：用户改参数、选口径，点「应用」后报表按新口径重算。",
    ),
    # ---- 第七批：十种新增图型 ------------------------------------------
    # 说明文字写在这里（提示词要读人话），**通道要求**从
    # ``extended_contract`` 读（那里是唯一出处）。
    "stacked_area_chart": ("堆叠面积图", "两个以上系列按同一时间位置堆叠的面积图。"),
    "scatter_chart": ("散点图", "两个数值通道的散点关系图（横纵都是数值）。"),
    "bubble_chart": ("气泡图", "散点关系再加第三个数值通道，气泡大小表示该通道。"),
    "histogram_chart": ("直方图", "把一个数值字段按后台给出的分桶边界统计频数。"),
    "boxplot_chart": ("箱线图", "每个分类的五数概括与异常点（后台已算好的统计结果）。"),
    "heatmap_chart": ("热力图", "两个分类维度交叉的色阶图，色阶值是第三个数值通道。"),
    "radar_chart": ("雷达图", "多个命名维度上的多边形对比，各维度有明确范围。"),
    "gauge_chart": ("仪表盘", "一个比率值配明确的最小最大值，按百分比显示。"),
    "waterfall_chart": ("瀑布图", "期初 + 正负增减 + 期末，总计项单独标出。"),
    "combo_chart": ("组合图", "柱形与折线组合，两个轴分别对应不同单位。"),
    # ---- 第七批：四类新增组件 ------------------------------------------
    "map": ("地图", "已登记真实地理底图上的点位图或分区着色图。"),
    "gantt": ("甘特图", "任务时间条：开始、结束、进度与依赖关系。"),
    "diagram": ("关系图", "节点与连线构成的关系图，支持拓扑 / 流程 / 过程三种形式。"),
    "plugin": ("注册插件", "系统已登记的插件组件（带版本与参数 Schema），不执行用户脚本。"),
}


def _extended_chart_lines() -> list[str]:
    """第七批新增图型的**通道要求** —— 从契约读，不手抄一份。

    散点要两个数值通道、气泡要第三个 —— 这条规则只定义一次
    （``extended_contract``）；提示词这里只说「有哪些」。
    """
    from app.services.extended_contract import EXTENDED_CHART_KINDS

    lines = ["### 新增图型需要哪些字段通道", ""]
    lines.append(
        "选上面那批新图型时，**指标意图要按通道给**："
        "通道名与图型的对应关系如下（同一行里的通道都要有对应的数值/维度意图）。"
    )
    lines.append("")
    lines.append("| componentType | 通道 | 通道要什么 |")
    lines.append("| --- | --- | --- |")
    role_text = {
        "numeric": "数值",
        "dimension": "分类/维度",
        "category": "固定分类维度",
    }
    for entry in EXTENDED_CHART_KINDS.values():
        roles = entry.get("channelRoles") or {}
        for channel in entry["requiredChannels"]:
            role = str(roles.get(channel, "numeric"))
            lines.append(
                f"| `{entry['planComponentType']}` | `{channel}` | {role_text.get(role, role)} |"
            )
    lines.append("")
    lines.append(
        "第七批的新组件（`map` / `gantt` / `diagram` / `plugin`）"
        "**不用** `displayIntent`、**不用** `metricIntents`："
        "它们消费的是已登记的结构化结果，绑定写在 `fieldBindings` 里。"
    )
    return lines


def _registered_extended_assets_lines() -> list[str]:
    """第七批新组件**已登记的取值域**（底图 / 布局 / 插件）。

    这些键**只能取登记处有的**。模型看不到这份清单时，会把「已注册的真实
    地理底图」直译成 ``registered_real_geographic_basemap`` 这种**占位标识**
    —— 方案能生成，转草稿时却因为标识没登记而失败（实测踩到过）。
    这里从登记处渲染真实键，清单跟着登记项变，不手抄。
    """
    from app.services.extended_component_service import (
        DEFAULT_MAP_ASSET_REF,
        DEFAULT_PLUGIN_REF,
        map_asset,
        map_asset_refs,
        diagram_layout,
        diagram_layout_refs,
        plugin,
        plugin_refs,
    )

    lines = ["### 已登记的底图 / 布局 / 插件（只能取这些键）", ""]
    lines.append("**地图底图**（`map` 的 `mapAssetRef`）：")
    lines.append("")
    for ref in map_asset_refs():
        asset = map_asset(ref) or {}
        lines.append(
            "- `{}`：{}（坐标系 {} / {}）".format(
                ref,
                asset.get("label") or ref,
                asset.get("crs") or "（未登记）",
                asset.get("projection") or "（未登记）",
            )
        )
    lines.append(
        "- 省略 `mapAssetRef` 时用默认底图 `{}`。".format(DEFAULT_MAP_ASSET_REF)
    )
    lines.append("")
    lines.append("**关系图布局**（`diagram` 的 `diagramLayout`）：")
    lines.append("")
    for ref in diagram_layout_refs():
        layout = diagram_layout(ref) or {}
        lines.append("- `{}`：{}".format(ref, layout.get("label") or ref))
    lines.append("")
    lines.append("**插件**（`plugin` 的 `pluginRef`，版本用已登记的版本号）：")
    lines.append("")
    for ref in plugin_refs():
        entry = plugin(ref) or {}
        versions = "、".join(entry.get("versions") or []) or "（未登记）"
        lines.append(
            "- `{}`：{}（已登记版本：{}）".format(
                ref, entry.get("label") or ref, versions
            )
        )
    lines.append(
        "- 省略 `pluginVersion` 时用该插件的默认版本；"
        "默认插件是 `{}`。".format(DEFAULT_PLUGIN_REF)
    )
    lines.append("")
    lines.append(
        "**这些键只能用上面列的**：不要自己编标识"
        "（如「已注册底图」直译成的占位词）。编出来的键会被明确拒绝，"
        "板块就出不来内容。"
    )
    return lines


def _field_rows(catalog: dict[str, dict], roles: tuple[str, ...]) -> str:
    lines: list[str] = []
    for key in sorted(catalog):
        entry = catalog[key]
        if roles and entry.get("role") not in roles:
            continue
        unit = entry.get("unit") or ""
        additive = "" if entry.get("additive", True) else "（不可相加，不进总计）"
        lines.append(
            f"- `{key}`：{entry.get('label', key)}"
            f"（{entry.get('dataType', 'STRING')}"
            f"{'，单位 ' + unit if unit else ''}）{additive}"
        )
    return "\n".join(lines)


def render_component_catalog() -> str:
    """渲染方案提示词尾部的「组件与字段」清单。"""
    types = list(ComponentType)
    lines: list[str] = ["", "## 可用的组件类型（`componentType` 取值）", ""]
    lines.append("| componentType | 名称 | 说明 |")
    lines.append("| --- | --- | --- |")
    for item in types:
        value = item.value
        label, note = _BATCH4_COMPONENT_HELP.get(value, (value, ""))
        lines.append(f"| `{value}` | {label} | {note} |")
    lines.append("")
    lines.append(
        "第四批的新组件（image / legend / divider / spacer / repeater / timeline / "
        "matrix / pivot_table）**不用** `displayIntent`，也**不用** `metricIntents`："
        "它们消费的是已有结构化结果里的字段，绑定写在 `fieldBindings` 里。"
    )
    lines.append("")
    lines.append(
        "第五批的 `parameter_panel`（参数面板）同样**不用** `displayIntent`、"
        "**不用** `metricIntents`：它消费的是**参数**，参数定义写在板块的 "
        "`parameters` 里，绑定写在 `fieldBindings` 里。"
    )
    lines.append("")
    lines.append("### `fieldBindings` 能填什么")
    lines.append("")
    lines.append(
        "`fieldBindings` 是个对象，**按组件类型填对应的键**；"
        "多余的键会被忽略。取值域见下面几张表 —— **只能取这些值**。"
    )
    lines.append("")
    lines.append("**已登记的图片资产**（`image` 的 `assetRef` 只能取这些）：")
    lines.append("")
    for ref in image_asset_refs():
        lines.append(f"- `{ref}`")
    lines.append("")
    lines.append("**已登记的图例符号**（`legendItems[].symbolRef` 只能取这些，或留空）：")
    lines.append("")
    for ref in legend_symbol_refs():
        lines.append(f"- `{ref}`")
    lines.append("")
    lines.append("**`repeater` 的 `groupFields` / 组内可用字段：**")
    lines.append("")
    lines.append(_field_rows(REPEATER_FIELDS, ()))
    lines.append("")
    lines.append("**`timeline` 的可用字段：**")
    lines.append("")
    lines.append(_field_rows(TIMELINE_FIELDS, ()))
    lines.append("")
    lines.append("**`matrix` 的可用字段：**")
    lines.append("")
    lines.append(_field_rows(MATRIX_FIELDS, ()))
    lines.append("")
    lines.append("**`pivot_table` 的可用字段：**")
    lines.append("")
    lines.append(_field_rows(PIVOT_FIELDS, ()))
    lines.append("")
    lines.append("### `fieldBindings` 的键")
    lines.append("")
    lines.append(
        "| 组件 | 键 | 说明 |\n"
        "| --- | --- | --- |\n"
        "| `image` | `assetRef` | 已登记的图片资产标识 |\n"
        "| `image` | `alt` | 替代文本（图片加载失败时显示它） |\n"
        "| `image` | `fit` | `CONTAIN`（完整显示）或 `COVER`（填满裁切） |\n"
        "| `image` | `caption` | 图注文本 |\n"
        "| `legend` | `legendItems` | 图例项数组，每项 `{\"label\": \"名称\", \"color\": \"#十六进制色值\"}` |\n"
        "| `divider` | `dividerOrientation` | `HORIZONTAL` 或 `VERTICAL` |\n"
        "| `spacer` | `spacerSize` | 留白像素数（**写数字**，不要写单位） |\n"
        "| `repeater` | `groupFields` | 分组字段数组，例如 `[\"deviceName\"]` |\n"
        "| `repeater` | `repeaterChildren` | 子模板数组，每项 `{\"type\": \"text\" \\| \"metric_card\", \"title\": \"...\", ...}` |\n"
        "| `timeline` | `timeFieldRef` | 事件时间字段 |\n"
        "| `timeline` | `labelFieldRef` | 事件标签字段 |\n"
        "| `timeline` | `categoryFieldRef` | 事件分类字段（可省） |\n"
        "| `matrix` | `rowFieldRef` | 行维度字段 |\n"
        "| `matrix` | `columnFieldRef` | 列维度字段 |\n"
        "| `matrix` | `valueFieldRef` | 值字段 |\n"
        "| `matrix` | `format` | 值格式 `{\"kind\": \"NUMBER\", \"precision\": 1, \"unitLabel\": \"kWh\"}` |\n"
        "| `pivot_table` | `rowDimensions` | 行维度字段数组 |\n"
        "| `pivot_table` | `columnDimensions` | 列维度字段数组 |\n"
        "| `pivot_table` | `valueFields` | 值字段数组 |\n"
        "| `pivot_table` | `formats` | 每个值字段一份格式 |\n"
        "| `parameter_panel` | `parameterRefs` | 面板上展示哪些参数（参数名数组） |\n"
        "| `parameter_panel` | `targetRegionIds` | 参数作用的目标区域 id 数组 |\n"
        "| `parameter_panel` | `applyMode` | `ON_SUBMIT`（点「应用」才生效）或 `ON_CHANGE`（变化后自动生效） |\n"
        "| `map` | `mapMode` | `POINT`（点位）或 `CHOROPLETH`（分区着色） |\n"
        "| `map` | `mapAssetRef` | 已登记的地理底图标识（省略则用默认底图） |\n"
        "| `map` | `mapProjection` | `GEOGRAPHIC`（经纬度）或 `MERCATOR`（投影坐标） |\n"
        "| `map` | `mapValueField` | 点位/区域上显示的数值字段 |\n"
        "| `gantt` | `ganttTimezone` | 任务时间所用时区（省略则用报表时区） |\n"
        "| `diagram` | `diagramForm` | `TOPOLOGY`（拓扑）/ `FLOW`（流程）/ `PROCESS`（过程） |\n"
        "| `diagram` | `diagramLayout` | 已登记的布局算法标识 |\n"
        "| `plugin` | `pluginRef` | 已登记的插件标识 |\n"
        "| `plugin` | `pluginVersion` | 插件版本（省略则用已登记的最新版） |\n"
        "| `plugin` | `pluginConfig` | 插件自己 Schema 允许的配置对象 |\n"
    )
    lines.append("")
    lines.extend(_extended_chart_lines())
    lines.append("")
    lines.extend(_registered_extended_assets_lines())
    lines.append(
        "`repeater` 的 `repeaterChildren` 每项可以带："
        "`type`（`text` 或 `metric_card`）、`title`、`text`（文字内容，"
        "可以用 `{{字段名}}` 占位）、`fieldRef`、`label`、`unit`、`precision`。"
    )
    lines.append("")
    lines.extend(_conditional_style_lines())
    lines.append("")
    lines.extend(_comparison_lines())
    return "\n".join(lines)


def _comparison_lines() -> list[str]:
    """比较周期的取值域 —— **从真实登记处读**，不手抄一份。

    比较方式、边界对齐与两期对象口径都在 ``report_context_service`` 里
    定义（那是唯一的口径出处）；这里只说「有哪些」。
    """
    from app.services.report_context_service import (
        COMPARISON_ALIGNMENTS,
        COMPARISON_COHORTS,
        COMPARISON_KINDS,
    )

    lines = ["### `comparisons` 能填什么", ""]
    lines.append(
        "比较周期是**板块级**声明：写在板块的 `comparisons` 数组里，"
        "每项一条比较。形状是 "
        "`{\"kind\": ..., \"unit\": ..., \"offset\": ..., \"alignment\": ..., \"cohort\": ...}`。"
    )
    lines.append("")
    lines.append(f"- `kind`（比较方式）：{' / '.join(COMPARISON_KINDS)}")
    lines.append(f"- `alignment`（边界对齐）：{' / '.join(COMPARISON_ALIGNMENTS)}")
    lines.append(f"- `cohort`（两期对象口径）：{' / '.join(COMPARISON_COHORTS)}")
    lines.append(
        "- `unit` / `offset`：自然周期单位（DAY / WEEK / MONTH）与偏移"
        "（往回数几期，默认 -1）"
    )
    lines.append("")
    lines.append(
        "例（和前一个自然日比，两期用同一批设备）："
        "`{\"kind\": \"PREVIOUS_CALENDAR_PERIOD\", \"unit\": \"DAY\", \"offset\": -1, "
        "\"alignment\": \"CALENDAR_BOUNDARY\", \"cohort\": \"SAME_OBJECT_SET\"}`"
    )
    return lines


def _conditional_style_lines() -> list[str]:
    """条件样式的取值域 —— **从真实登记处读**，不手抄一份。

    条件样式是第三批已登记的契约（``conditional_style_service``）：
    作用范围、运算符、表达式类型与样式属性都在那里定义。
    方案提示词只说「有哪些」，**取值域由那一份说了算**。
    """
    from app.services.conditional_style_service import (
        CONDITIONAL_TARGETS,
        CONDITION_GROUP_LOGIC,
        CONDITION_OPERATORS,
        EXPRESSION_TYPES,
        STYLE_SPEC_KEYS,
    )

    lines = ["### `conditionalStyles` 能填什么", ""]
    lines.append(
        "条件样式是**板块级**声明：写在板块的 `conditionalStyles` 数组里，"
        "每项一条规则。形状是 "
        "`{\"target\": ..., \"fieldRef\": ..., \"condition\": ..., \"style\": ...}`。"
    )
    lines.append("")
    lines.append(f"- `target`（作用范围）：{' / '.join(CONDITIONAL_TARGETS)}"
                 "（`CELL` / `POINT` / `SERIES` 还要写 `fieldRef`）")
    lines.append(f"- `condition.operator`（运算符）：{' / '.join(CONDITION_OPERATORS)}")
    lines.append(f"- 条件组 `logic`：`{' / '.join(CONDITION_GROUP_LOGIC)}`")
    lines.append(f"- 表达式 `type`：`{' / '.join(EXPRESSION_TYPES)}`")
    lines.append(f"- `style` 的键：{' / '.join(STYLE_SPEC_KEYS)}")
    lines.append("")
    lines.append(
        "**引用参数**：`{\"type\": \"PARAMETER\", \"parameterRef\": \"参数名\"}`。"
        "参数在面板上改了，条件重新求值 —— 这就是「超过阈值就标红」那种写法。"
    )
    lines.append("")
    lines.append(
        "**`style` 里要有能直接生效的属性**（`textColor` / `backgroundColor` / "
        "`fontWeight` / `fontSize` / `borderRadius` / `opacity` …）。"
        "`styleRefs` 里**只写样式字典**（`{\"textColor\": \"#dc2626\"}`）—— "
        "只写一个字符串引用名（如 `\"interactive-select\"`）**无处可查**，"
        "规则会「成立但不显示」，服务端会**明确拒绝**。"
    )
    lines.append("")
    lines.append(
        "**表格里的 `fieldRef` 写「列是什么」**：写列的**显示名**"
        "（如「设备耗电」）或**产品口径名**（如 `energyKwh`）—— "
        "服务端会解析成这一列真正的取值键（形如 `section_4.col_2`）。"
        "引用了本表没有的列会被**明确拒绝**，不会静默不生效。"
    )
    lines.append("")
    lines.append(
        "例（耗电量超过参数阈值时把单元格文字标红）："
        "`{\"target\": \"CELL\", \"fieldRef\": \"设备耗电\", "
        "\"condition\": {\"operator\": \"GT\", "
        "\"left\": {\"type\": \"FIELD\", \"fieldRef\": \"设备耗电\"}, "
        "\"operands\": [{\"type\": \"PARAMETER\", \"parameterRef\": \"耗电提醒阈值\"}]}, "
        "\"style\": {\"textColor\": \"#dc2626\"}}`"
    )
    return lines


__all__ = ["render_component_catalog"]
