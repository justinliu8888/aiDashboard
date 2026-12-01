"""编辑能力树 —— 把已注册的草稿编辑操作组织成「分组 → 操作 → 参数」的运行时树。

重构目标（20261123 后台重构 04工具.md）：模型沿树逐层选操作。
系统提示只带**编辑规则 + 第一层索引**；选中分支后由程序展开下一层，
选到具体操作才加载它的参数契约（``browse_edit_capabilities`` 工具）。

树的数据来自**现有注册表**（``edit_capabilities.base.all_capabilities``）：
分组和父子关系在这里登记，能力本身的参数契约与执行器仍以注册表为准。
``validate_tree_coverage()`` 自动核对：每个已注册的草稿编辑操作都能从
树上找到，树上的每个操作都指向有效的注册项。
"""
from __future__ import annotations

from typing import Any

from app.services.edit_capabilities.base import (
    all_capabilities,
    get_capability,
)


# --------------------------------------------------------------------------
# 树定义：分组与父子关系
# --------------------------------------------------------------------------
#
# 每个分支登记：本层候选（操作名）、什么时候用、什么时候不用。
# 「每层的索引只放足够区分相邻选项的说明和例句」—— 不复制参数契约。


class TreeBranch:
    """能力树的一个分支（第一层分组）。"""

    __slots__ = ("id", "title", "ops", "use_when", "avoid_when")

    def __init__(
        self,
        branch_id: str,
        title: str,
        ops: tuple[str, ...],
        use_when: str,
        avoid_when: str = "",
    ) -> None:
        self.id = branch_id
        self.title = title
        self.ops = tuple(op.strip().upper() for op in ops)
        self.use_when = use_when
        self.avoid_when = avoid_when


#: 顶层分支。顺序即模型看到的候选顺序。
_TREE: tuple[TreeBranch, ...] = (
    TreeBranch(
        "structure",
        "卡片增删与内容",
        (
            "ADD_SECTION",
            "ADD_SECTION_WITH_METRIC",
            "DELETE_SECTION",
            "SET_DISPLAY",
            "SET_CATEGORY_DATA",
            "SET_REGION_NAME",
        ),
        use_when=(
            "新增卡片/板块、删除整张卡片、改统计与显示形态（含换图表类型）、"
            "改分类维度的数据、改某张卡片的名称"
            "（整份报表的名称走 SET_PRESENTATION → SET_METADATA）"
        ),
        avoid_when=(
            "只是暂时不显示卡片（走 SET_PRESENTATION → HIDE_REGION）；"
            "只改样式不走删除"
        ),
    ),
    TreeBranch(
        "binding_chart",
        "数据绑定与图表设置",
        (
            "SET_DATA_BINDING",
            "SET_CHART_KIND",
            "SET_CHART_ENCODINGS",
            "SET_CHART_AXES",
            "SET_CHART_LEGEND",
            "SET_CHART_TOOLTIP",
            "SET_CHART_REFERENCE_LINES",
        ),
        use_when=(
            "换数据源或指标字段绑定、换图表类型（柱/线/饼等）、"
            "改 X/Y 通道、坐标轴、图例、悬浮提示、参考线"
        ),
        avoid_when="新增或删除整张卡片（走 structure 分支）",
    ),
    TreeBranch(
        "appearance",
        "外观、样式与可见性",
        (
            "SET_PRESENTATION",
            "SET_CONDITIONAL_STYLE",
            "REMOVE_CONDITIONAL_STYLE",
            "CLEAR_CONDITIONAL_STYLES",
            "SET_VISIBILITY",
            "SET_RENDER_POLICY",
            "SET_DATA_QUALITY_FIELDS",
        ),
        use_when=(
            "分组/排列/移动/复制/删除/隐藏/恢复显示卡片、调位置尺寸、"
            "改样式与显示格式、改页面样式、改报表元信息、应用主题"
            "（这些都包在 SET_PRESENTATION 里）；"
            "按数值条件改样式、条件显隐、渲染策略、数据质量标注"
        ),
        avoid_when=(
            "永久删除一张卡片并腾出位置（走 structure 的 DELETE_SECTION，"
            "或 SET_PRESENTATION → DELETE_REGION 时说清是哪种）；"
            "改图表的数据通道（走 binding_chart）"
        ),
    ),
    TreeBranch(
        "statistics",
        "统计口径与参数",
        (
            "SET_SCOPE",
            "SET_TIME_WINDOW",
            "SET_GRAIN",
            "SET_COMPARISON",
            "CLEAR_COMPARISON",
            "SET_FILTER",
            "SET_METRIC_SELECTION",
            "ADD_METRICS",
            "DELETE_METRICS",
            "CHANGE_METRIC",
            "SET_DATA_SOURCE",
            "SET_UNIT_CONVERT",
            "CLEAR_UNIT_CONVERT",
            "SET_FORMULA",
            "SET_QUALITY_POLICY",
            "SET_COMPUTATION_DEFAULTS",
            "SET_PARAMETER",
            "DELETE_PARAMETER",
            "SET_PARAMETER_PANEL",
        ),
        use_when=(
            "改统计范围、时间窗（最近7天等）、统计粒度（按天/小时）、"
            "同比环比、过滤条件、指标选择、单位换算、计算公式、"
            "质量策略、默认计算口径，以及报表参数及其面板"
        ),
        avoid_when="改卡片上显示的格式（走 appearance 的 SET_FORMAT）",
    ),
    TreeBranch(
        "extended",
        "扩展组件与交互",
        (
            "SET_MAP_STYLE",
            "SET_GANTT_TASK_DISPLAY",
            "SET_DIAGRAM_FORM",
            "SET_PLUGIN_CONFIG",
            "SET_INTERACTION",
        ),
        use_when="地图样式、甘特任务展示、关系图形态、注册插件配置、卡片点击交互",
        avoid_when="普通图表的样式（走 appearance / binding_chart）",
    ),
    TreeBranch(
        "layout_components",
        "布局与展示组件",
        (
            "SET_IMAGE",
            "SET_LEGEND",
            "SET_DIVIDER",
            "SET_SPACER",
            "SET_REPEATER",
            "SET_TIMELINE",
            "SET_MATRIX",
            "SET_PIVOT_TABLE",
        ),
        use_when="新增或修改图片、图例、分隔线、留白、重复区、时间线、矩阵、透视表组件",
        avoid_when="改普通图表/文本/指标卡（走各自分支）",
    ),
    TreeBranch(
        "print_export",
        "打印与导出",
        (
            "SET_PAGE_LAYOUT",
            "SET_PRINT_PLACEMENT",
            "SET_PAGE_HEADER",
            "SET_PAGE_FOOTER",
            "SET_TOC",
            "SET_TABLE_EXPORT",
            "SET_SHEET_PLACEMENT",
            "SET_OUTPUT_PROFILE",
            "SET_REPEATER_PAGE_BREAK",
        ),
        use_when="打印页边距、打印排版、页眉页脚、目录、表格导出、分页与输出配置",
        avoid_when="页面内排版（走 appearance 的 SET_PLACEMENT）",
    ),
    TreeBranch(
        "table",
        "表格",
        ("SET_TABLE_COLUMNS", "SET_TABLE_DISPLAY", "SET_TABLE_SUMMARIES"),
        use_when="表格列配置、表格展示、表格汇总行",
        avoid_when="卡片级样式（走 appearance）",
    ),
    TreeBranch(
        "text_metric",
        "文字与指标卡",
        ("SET_TEXT_CONTENT", "SET_METRIC_ITEM", "SET_METRIC_GROUP"),
        use_when="改文本内容、指标卡单项、指标组",
        avoid_when="改卡片标题名称（走 structure 的 SET_REGION_NAME）",
    ),
)

#: SET_PRESENTATION 的展示子操作（第二层）。与
#: ``report_presentation_service.ALLOWED_OPERATIONS`` 同一份白名单 ——
#: 这里只放名字与说明，执行仍由展示服务把关。
PRESENTATION_SUBOPS: tuple[tuple[str, str], ...] = (
    ("CREATE_GROUP", "把几张卡片建成一个分组"),
    ("SET_GROUP_ARRANGEMENT", "改分组内排列（网格/流式、横竖向）"),
    ("MOVE_REGION", "移动卡片位置"),
    ("UNGROUP", "解散分组"),
    ("DELETE_GROUP", "删除分组"),
    ("COPY_REGION", "复制一张卡片"),
    ("DELETE_REGION", "删除区块"),
    ("HIDE_REGION", "暂时隐藏卡片（不删除）"),
    ("SHOW_REGION", "恢复显示已隐藏的卡片"),
    ("SET_PLACEMENT", "调整卡片位置和尺寸"),
    ("SET_STYLE", "改样式（字号、颜色、圆角等）"),
    ("SET_FORMAT", "改数值显示格式（小数位、千分位、单位等）"),
    ("SET_PAGE", "改页面样式"),
    ("SET_METADATA", "改报表名称、描述或标签"),
    ("SET_THEME", "应用已有主题"),
)


# --------------------------------------------------------------------------
# 运行时展开
# --------------------------------------------------------------------------

def tree_branches() -> list[dict[str, Any]]:
    """第一层：所有分支的候选（不含参数契约）。"""
    return [
        {
            "branchId": branch.id,
            "title": branch.title,
            "useWhen": branch.use_when,
            "avoidWhen": branch.avoid_when,
            "operations": list(branch.ops),
        }
        for branch in _TREE
    ]


def branch_of(op: str) -> TreeBranch | None:
    """这个操作属于哪个分支。"""
    op = str(op or "").strip().upper()
    for branch in _TREE:
        if op in branch.ops:
            return branch
    return None


def is_presentation_subop(op: str) -> bool:
    op = str(op or "").strip().upper()
    return any(name == op for name, _ in PRESENTATION_SUBOPS)


#: 分支层的**下一步指引**（20261130 第二次手动验收 04）：分支里只有
#: 操作名清单，看不到参数 —— 提交前必须继续读具体操作的参数契约，
#: 否则浏览闸门会拒收。目录、提示词与提交校验用同一套字段口径。
BRANCH_NEXT_STEP_HINT = (
    "这一层只有操作名清单，还看不到参数。提交前必须对每个要用的操作"
    "继续调用 browse_edit_capabilities(branchId=本分支, op=操作名) 读取"
    "它的参数契约与提交位置；没有读过参数契约的操作会被浏览闸门拒绝。"
)


def branch_detail(branch_id: str) -> dict[str, Any] | None:
    """第二层：一个分支里的操作候选与用法说明。

    ``SET_PRESENTATION`` 返回它的展示子操作清单。
    """
    branch_id = str(branch_id or "").strip()
    if branch_id == "SET_PRESENTATION" or branch_id == "appearance":
        branch = next((b for b in _TREE if b.id == "appearance"), None)
        if branch is None:
            return None
        return {
            "branchId": branch.id,
            "title": branch.title,
            "useWhen": branch.use_when,
            "avoidWhen": branch.avoid_when,
            "nextStep": BRANCH_NEXT_STEP_HINT,
            "wrapper": {
                "op": "SET_PRESENTATION",
                "note": (
                    "分组/排列/移动/复制/删除/隐藏/显示/位置/样式/格式/"
                    "页面/元信息/主题这批操作包在 SET_PRESENTATION 的 "
                    "params.operations[] 里提交，每项写 op + params。"
                ),
                "subOperations": [
                    {"op": name, "useWhen": hint}
                    for name, hint in PRESENTATION_SUBOPS
                ],
                "nextStep": (
                    "子操作也一样：提交前要对 SET_PRESENTATION 和要用的每个"
                    "子操作（op=子操作名）读参数契约。例如调位置就先读 "
                    "SET_PLACEMENT 的参数。"
                ),
            },
            "operations": [
                op for op in branch.ops if op != "SET_PRESENTATION"
            ],
        }
    branch = next((b for b in _TREE if b.id == branch_id), None)
    if branch is None:
        return None
    return {
        "branchId": branch.id,
        "title": branch.title,
        "useWhen": branch.use_when,
        "avoidWhen": branch.avoid_when,
        "nextStep": BRANCH_NEXT_STEP_HINT,
        "operations": list(branch.ops),
    }


def _field_lines(schema: Any) -> list[dict[str, Any]]:
    """参数契约的字段清单（名字、类型、必填、说明）。"""
    fields = getattr(schema, "model_fields", None)
    if not isinstance(fields, dict):
        return []
    out: list[dict[str, Any]] = []
    for name, field_info in fields.items():
        annotation = getattr(field_info, "annotation", None)
        required = getattr(field_info, "is_required", lambda: True)()
        description = str(getattr(field_info, "description", "") or "")
        out.append(
            {
                "name": name,
                "type": _type_name(annotation),
                "required": bool(required),
                "description": description,
            }
        )
    return out


def _type_name(annotation: Any) -> str:
    text = str(annotation or "")
    for marker in ("typing.", "<class '"):
        text = text.replace(marker, "")
    return text.replace("'>", "").replace("'", "")


def _presentation_sub_contract(op: str) -> dict[str, Any] | None:
    """展示子操作的真实参数契约（来自共享契约，与执行同一份字段定义）。"""
    try:
        from app.services.edit_capabilities.contract import build_contract

        contract = build_contract()
    except Exception:  # noqa: BLE001 — 契约生成失败退回占位描述
        return None
    for package in contract.packages:
        for member in package.members:
            if str(member.op or "").strip().upper() != op:
                continue
            fields = [
                {
                    "name": field.name,
                    "type": field.type,
                    "required": bool(field.required),
                    "description": field.description,
                    **(
                        {
                            "properties": [
                                {
                                    "name": p.name,
                                    "type": p.type,
                                    "required": bool(p.required),
                                }
                                for p in (field.properties or [])
                            ]
                        }
                        if field.properties
                        else {}
                    ),
                }
                for field in member.fields
            ]
            return {
                "op": op,
                "isPresentationSubOp": True,
                "title": member.title or op,
                "description": member.description,
                "params": fields,
                "references": [str(r) for r in (member.references or [])],
                "envelope": dict(member.envelope or {}),
                "submission": {
                    "location": "SET_PRESENTATION.params.operations[]",
                    "shape": dict(member.envelope or {"op": op, "params": "…"}),
                    "note": (
                        "外层写 SET_PRESENTATION 并带目标卡片，"
                        "子操作写在 params.operations[] 里，每项 op + params。"
                    ),
                },
            }
    return None


def leaf_contract(op: str) -> dict[str, Any] | None:
    """第三层：一个具体操作的参数契约与提交位置。

    展示子操作的契约来自**共享契约**（``edit_capabilities.contract``）——
    与试做/执行同一份字段定义，不再是占位描述（验收 R07）。
    """
    op = str(op or "").strip().upper()
    if is_presentation_subop(op):
        sub = _presentation_sub_contract(op)
        if sub is not None:
            return sub
        return {
            "op": op,
            "isPresentationSubOp": True,
            "submission": {
                "location": "SET_PRESENTATION.params.operations[]",
                "shape": {"op": op, "params": "按展示服务的参数约定填写"},
                "note": (
                    "外层写 SET_PRESENTATION 并带目标卡片，"
                    "子操作写在 params.operations[] 里，每项 op + params。"
                ),
            },
        }
    capability = get_capability(op)
    if capability is None:
        return None
    branch = branch_of(op)
    fields = _field_lines(capability.params_schema)
    return {
        "op": capability.id,
        "branchId": branch.id if branch else "",
        "title": capability.title,
        "isPresentationSubOp": False,
        "needsTarget": capability.needs_target,
        "createsTarget": capability.creates_target,
        "description": capability.description,
        "params": fields,
        "submission": {
            "location": "submit_edit_plan 的 operations[]",
            "shape": {
                "op": capability.id,
                "target": (
                    {"regionId": "目标卡片 ID（get_current_draft 查到）"}
                    if capability.needs_target and not capability.creates_target
                    else {"ref": "新建卡片的名字引用"}
                    if capability.creates_target
                    else {}
                ),
                "params": {f["name"]: "…" for f in fields[:4]},
            },
        },
    }


def validate_tree_coverage() -> list[str]:
    """核对树与注册表互相覆盖。返回问题清单（空 = 通过）。

    - 每个已注册的草稿编辑操作都能从树上找到（含展示子操作白名单之外
      的注册项）；
    - 树上每个操作都指向有效注册项（展示子操作除外）；
    - 一个操作不出现在两个分支里。
    """
    problems: list[str] = []
    seen: dict[str, str] = {}
    for branch in _TREE:
        for op in branch.ops:
            if op in seen:
                problems.append(f"{op} 同时出现在 {seen[op]} 与 {branch.id}")
                continue
            seen[op] = branch.id
            if op == "SET_PRESENTATION":
                continue
            if is_presentation_subop(op) and get_capability(op) is None:
                continue  # 展示子操作允许不在注册表
            if get_capability(op) is None:
                problems.append(f"{op} 在分支 {branch.id} 上，但没有注册")
    registered = {cap.id for cap in all_capabilities()}
    for op in sorted(registered - set(seen)):
        problems.append(f"已注册操作 {op} 不在能力树上")
    return problems


def first_layer_index_text() -> str:
    """给系统提示用的**第一层索引**（只有分组名与一句话用途）。"""
    lines = ["可用操作分组（用 browse_edit_capabilities 展开再选）："]
    for branch in _TREE:
        lines.append(f"- {branch.title}（branchId={branch.id}）：{branch.use_when}")
    return "\n".join(lines)
