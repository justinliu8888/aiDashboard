"""文字方案的领域服务：把模型给的候选变成可提交的对象。

契约来源：`05. 并行分发/00. 协调与冻结契约.md` 的「A：领域与方案类型」。

    apply_candidate(candidate, previous=None, *, plan_id=None, expected_revision=None)
        -> ReportPlan

规则：

    - **新建**：调用方给 ``plan_id``，``expected_revision`` 为 null，
      revision 从 1 开始。
    - **修改**：基于 ``previous``，必须核对 ``expected_revision``；
      方案 ID 沿用上一版，已有板块 ID 尽量保留，revision 递增。
    - 原对象（上一版方案、候选）都不就地修改。
    - 结果只是一个**可提交对象**：不写库、不调用模型、不生成报表，
      也不决定一次提交是否最终成功。

ID 与版本的归属：模型不分配提交版本，也不改已有板块 ID；
板块 ID 由本模块生成或沿用，所以 ID 不会因为模型换了措辞而漂移。
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from app.schemas.report_plan import (
    ComponentType,
    DisplayIntent,
    GrainUnit,
    PlanCandidate,
    PlanClarificationRequired,
    PlanColumn,
    PlanColumnsUnresolvedError,
    PlanRevisionConflictError,
    PlanSection,
    PlanSectionCandidate,
    PlanSelectionEvidence,
    PlanValidationError,
    ReportPlan,
    validate_section_contract,
)
from app.services.simulated_field_semantics import (
    SEMANTIC_KIND_VALUES,
    VALUE_TYPE_VALUES,
)
from app.services.report_rule_library import (
    COMPONENT_TYPE_LABEL,
    RuleContext,
    RuleHit,
    explicit_hit_for_type,
    match_column_preset,
    match_display_intent,
    match_explicit_component_type,
    match_grain,
    rule_library_version,
    select_component_type,
    split_clauses,
)


# 板块 ID 的序号后缀：``section_3`` -> 3。用于继续往后发号，
# 而不是把删掉的板块 ID 回收给别的板块。
_SECTION_ID_PATTERN = re.compile(r"^section_(\d+)$")


def _coerce_candidate(candidate: Any) -> PlanCandidate:
    """把候选变成校验过的 ``PlanCandidate``。"""
    if isinstance(candidate, PlanCandidate):
        # 已是校验过的实例 → componentType 必然合法，直接返回（不做 model_dump 往返）。
        return candidate
    if isinstance(candidate, BaseModel):
        candidate = candidate.model_dump()
    if not isinstance(candidate, Mapping):
        raise PlanValidationError(
            "候选方案必须是 PlanCandidate 或映射",
            code="PLAN_CANDIDATE_INVALID",
        )
    payload = dict(candidate)
    # 板块级契约校验（组件类型 / 指标意图）**先于** pydantic：
    # pydantic 的报错只说「sections.0.componentType: ...」，没有板块标题；
    # 先跑这一层才能给出「板块 2「PUE 趋势」的组件类型非法」这种可定位的原因。
    _validate_candidate_sections(payload.get("sections"))
    return PlanCandidate.model_validate(payload)


def _validate_candidate_sections(sections: Any) -> None:
    """逐板块校验组件类型与指标意图。错误信息带板块标识。"""
    if not isinstance(sections, (list, tuple)):
        return
    for index, section in enumerate(sections):
        validate_section_contract(section, index=index)


def _coerce_previous(previous: Any) -> ReportPlan | None:
    """把上一版方案变成校验过的 ``ReportPlan``。"""
    if previous is None:
        return None
    if isinstance(previous, ReportPlan):
        return previous
    if isinstance(previous, BaseModel):
        previous = previous.model_dump()
    if not isinstance(previous, Mapping):
        raise PlanValidationError(
            "上一版方案必须是 ReportPlan 或映射",
            code="PLAN_PREVIOUS_INVALID",
        )
    return ReportPlan.model_validate(dict(previous))


def _next_section_index(section_ids: list[str]) -> int:
    """下一个可用板块序号：延续已有编号，不回收删掉的编号。"""
    highest = 0
    for section_id in section_ids:
        match = _SECTION_ID_PATTERN.match(section_id)
        if match:
            highest = max(highest, int(match.group(1)))
    return highest + 1


def _resolve_section_id(
    candidate_section: PlanSectionCandidate,
    *,
    previous_ids: list[str],
    previous_ids_by_title: dict[str, list[str]],
    used_ids: set[str],
    counter: int,
) -> tuple[str, int]:
    """决定一个板块最终用哪个 ID。

    顺序：显式且已存在的 ID > 标题唯一匹配的旧板块 > 新生成的 ID。
    """
    resolved: str | None = None

    if candidate_section.id and candidate_section.id in previous_ids:
        resolved = candidate_section.id
    elif not candidate_section.id:
        matches = previous_ids_by_title.get(candidate_section.title) or []
        if len(matches) == 1 and matches[0] not in used_ids:
            resolved = matches[0]

    if resolved is not None:
        if resolved in used_ids:
            raise PlanValidationError(
                f"板块 ID 重复：{resolved}",
                code="PLAN_DUPLICATE_SECTION_ID",
            )
        return resolved, counter

    while f"section_{counter}" in used_ids or f"section_{counter}" in previous_ids:
        counter += 1
    new_id = f"section_{counter}"
    return new_id, counter + 1


def _build_sections(
    candidate_sections: list[PlanSectionCandidate],
    previous_sections: list[PlanSection],
    resolution: PlanResolution,
) -> list[PlanSection]:
    """把候选板块变成带稳定 ID 的板块列表。"""
    previous_ids = [section.id for section in previous_sections]
    previous_ids_by_title: dict[str, list[str]] = {}
    for section in previous_sections:
        previous_ids_by_title.setdefault(section.title, []).append(section.id)
    previous_by_id = {section.id: section for section in previous_sections}

    used_ids: set[str] = set()
    counter = _next_section_index(previous_ids)
    sections: list[PlanSection] = []

    for index, candidate_section in enumerate(candidate_sections):
        section_id, counter = _resolve_section_id(
            candidate_section,
            previous_ids=previous_ids,
            previous_ids_by_title=previous_ids_by_title,
            used_ids=used_ids,
            counter=counter,
        )
        used_ids.add(section_id)
        selection = (
            resolution.selections[index] if index < len(resolution.selections) else None
        )
        component_type = selection.componentType if selection else candidate_section.componentType
        columns: list[PlanColumn] = []
        if component_type == ComponentType.TABLE:
            previous_section = previous_by_id.get(section_id)
            columns = finalize_columns(
                section_id,
                resolution.columns.get(index, ()),
                previous_section.columns if previous_section else [],
            )
        sections.append(
            PlanSection(
                id=section_id,
                title=candidate_section.title,
                metricIntents=list(candidate_section.metricIntents),
                componentType=component_type,
                displayIntent=selection.displayIntent if selection else None,
                explicitComponentType=(
                    selection.explicitComponentType if selection else None
                ),
                selectionReason=selection.selection_reason if selection else None,
                columns=columns,
                # 纯说明板块的正文原样带下来（用户写的那句话就是正文）。
                description=(
                    candidate_section.description
                    if isinstance(candidate_section.description, str)
                    and candidate_section.description.strip()
                    else None
                ),
                # **隐藏声明**原样带下来（定稿层不替用户决定露不露）。
                hidden=(
                    candidate_section.hidden
                    if isinstance(candidate_section.hidden, bool)
                    else None
                ),
                # 第四批新组件的字段绑定声明原样带下来（定稿层不猜、
                # 不改写 —— 转换层按登记处核对）。
                fieldBindings=(
                    dict(candidate_section.fieldBindings)
                    if isinstance(candidate_section.fieldBindings, dict)
                    else None
                ),
                # 第五批：参数定义与条件样式同样原样带下来。
                # 参数定义属于**模板**：定稿层不替用户改默认值、
                # 不替用户改类型 —— 转换层按协议核对。
                parameters=(
                    [dict(item) for item in candidate_section.parameters]
                    if isinstance(candidate_section.parameters, list)
                    else None
                ),
                conditionalStyles=(
                    [dict(item) for item in candidate_section.conditionalStyles]
                    if isinstance(candidate_section.conditionalStyles, list)
                    else None
                ),
                # 第五批：比较周期声明同样原样带下来（转换层按协议核对）。
                comparisons=(
                    [dict(item) for item in candidate_section.comparisons]
                    if isinstance(candidate_section.comparisons, list)
                    else None
                ),
            )
        )
    return sections


def _build_requirements(candidate: PlanCandidate):
    """复制需求块，避免结果与候选共享同一份对象。"""
    return candidate.requirements.model_copy(deep=True)


def _normalize_title(text: str | None) -> str:
    """标题归一：去掉所有空白，便于比较。"""
    return re.sub(r"\s+", "", text or "")


def _section_title(section: Any) -> str:
    """板块标题：候选对象与原始映射都能取。"""
    if isinstance(section, Mapping):
        return str(section.get("title") or "")
    return str(getattr(section, "title", "") or "")


def drop_unaccepted_suggestion_sections(
    candidate_sections: list[Any],
    suggestions: list[str],
) -> list[Any]:
    """剔除「同时出现在未接受建议里」的板块。

    冻结契约写明「额外建议未被接受前不得直接进入板块」，工单 01 的验收
    也写明「未接受建议不直接纳入」。提示词已经要求模型把用户没要的板块
    放进 ``suggestions``，但那只在模型守规矩时成立 —— 这里由服务端兜一道。

    判定用**完全相同**的标题，不做模糊匹配：模糊匹配会把用户明确要求
    的板块也误删，而少一个用户要的板块比多一个板块更糟。

    板块全被剔除时**不**产出空方案：那是候选本身有问题，抛校验错误让
    这一轮按失败收尾，不伪造一份「没有板块」的方案。

    模型适配层与领域层共用这一条：两边剔的是同一批板块，选型与栏目
    才对得上。
    """
    if not suggestions:
        return candidate_sections
    suggestion_titles = {
        _normalize_title(item) for item in suggestions if _normalize_title(item)
    }
    if not suggestion_titles:
        return candidate_sections
    kept = [
        section
        for section in candidate_sections
        if _normalize_title(_section_title(section)) not in suggestion_titles
    ]
    if len(kept) == len(candidate_sections):
        return candidate_sections
    if not kept:
        raise PlanValidationError(
            "候选里的板块全部只是未接受的建议，没有真正的板块",
            code="PLAN_ONLY_SUGGESTIONS",
        )
    return kept


# --------------------------------------------------------------------------
# 选型与栏目（20261029 规格「跨工单契约」）
#
# 这一段是**服务端**的确定性规则：模型给语义候选，服务端定稿。
# 模型适配层（report_plan_agent）与领域层（本模块）共用同一份规则，
# 两边不会各判各的。
#
# 规则本身住在 ``app.services.report_rule_library``（工单 #60）：每条规则
# 带稳定 ID、适用条件、建议展示、禁用条件、优先级与解释模板。本模块只负责
# **取用**命中结果，不自己再抄一份映射表 —— 优先级也不再靠元组顺序隐含。
# --------------------------------------------------------------------------

#: 服务端自己写的假设统一用这些前缀开头。下一版方案里按前缀整条替换，
#: 不跟模型写的假设混在一起，也不越滚越多。
SELECTION_REASON_PREFIX = "选型："
COLUMNS_NOTE_PREFIX = "栏目："
GRAIN_NOTE_PREFIX = "粒度："
_AUTO_NOTE_PREFIXES = (SELECTION_REASON_PREFIX, COLUMNS_NOTE_PREFIX, GRAIN_NOTE_PREFIX)

#: 「第一个」「第 2 块」这类序号指代。
_ORDINAL_RE = re.compile(r"第\s*([一二三四五六七八九十\d]+)\s*(?:个|块|项|条|部分|板块)?")
_ORDINAL_VALUES = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


# ---------- 解析结果 ----------

@dataclass(frozen=True)
class SectionSelection:
    """一个板块的选型结果（服务端定稿）。"""

    componentType: ComponentType
    displayIntent: DisplayIntent | None
    explicitComponentType: ComponentType | None
    #: 核心理由，进方案假设。
    reason: str
    #: 给用户看的完整理由，进板块的 ``selectionReason``。
    selection_reason: str
    #: 定稿这条的**规则 ID**（命中依据随方案一起持久化）。
    rule_id: str = ""
    #: 命中依据：具体是哪个词、哪个前提成立的。
    rule_detail: str = ""


@dataclass(frozen=True)
class ColumnSpec:
    """一个待定稿的栏目：模型给的，或系统补的。"""

    label: str
    id: str | None = None
    fieldRef: str | None = None
    #: 列的展示格式（精度、单位标注）。模型没声明就是 None。
    format: dict[str, Any] | None = None
    #: 列的**语义描述**（可选）。模型声明了就照着写进定稿列，
    #: 服务端据此写 ``previewSpec.columns[]`` 的语义类别 / 值形态
    #: （契约表 §3.1）。没声明就是 None，由服务端按兜底链解析。
    semanticKind: str | None = None
    valueType: str | None = None


@dataclass(frozen=True)
class ColumnResolution:
    """表格栏目解析结果。

    ``kind`` 取值：

    - ``model``：模型给了可用栏目，照用。
    - ``inferred``：模型没给（或给了坏的），系统补齐了。
    - ``clarification``：补不出来，且猜错会影响这张表用途 → 追问用户。
    - ``failure``：模型给的结构不合法，补齐也失败 → 明确失败允许重试。

    ``options`` 是追问时给用户**直接能懂**的候选项（这张表可以展示什么）；
    没有候选项时用户就用「其他」自己说。
    """

    kind: str
    specs: tuple[ColumnSpec, ...] = ()
    note: str | None = None
    question: str | None = None
    code: str | None = None
    message: str | None = None
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExplicitTypeResolution:
    """用户明确指定的组件类型 → 落到哪几块板块。"""

    by_index: dict[int, ComponentType] = field(default_factory=dict)
    #: 命中依据：每块板块是被哪条规则定下来的。
    hits_by_index: dict[int, RuleHit] = field(default_factory=dict)
    question: str | None = None
    #: 追问时给用户**直接能懂**的候选项（指哪一块板块）；空 = 用户自己说。
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanResolution:
    """一轮请求的选型与栏目解析结果。"""

    selections: tuple[SectionSelection, ...] = ()
    columns: dict[int, tuple[ColumnSpec, ...]] = field(default_factory=dict)
    column_notes: dict[int, str] = field(default_factory=dict)
    question: str | None = None
    failure_code: str | None = None
    failure_message: str | None = None
    #: 追问时给用户**直接能懂**的候选项（这块要展示什么 / 指哪一块）。
    #: 空 = 没有固定候选，用户用「其他」自己说。
    options: tuple[str, ...] = ()


# ---------- 文本工具 ----------

def _split_clauses(text: str) -> list[str]:
    """按标点切句，空白句子丢掉。切句规则住在规则库里，两边共用一份。"""
    return split_clauses(text)


def _bigrams(text: str) -> set[str]:
    norm = _normalize_title(text)
    return {norm[index : index + 2] for index in range(len(norm) - 1)}


def _mentions(text: str, phrase: str) -> bool:
    """句子里是否提到了这个词（忽略空白）。"""
    return bool(_normalize_title(phrase)) and _normalize_title(phrase) in _normalize_title(text)


def _section_matches_clause(section: Mapping[str, Any], clause: str) -> bool:
    """这句说的是不是这块板块。

    认板块靠三个信号：标题原文出现、指标意图出现、标题与句子的字面重合。
    """
    title = str(section.get("title") or "")
    if title and _normalize_title(title) in _normalize_title(clause):
        return True
    for intent in section.get("metricIntents") or []:
        if not isinstance(intent, str):
            continue
        if len(_normalize_title(intent)) >= 2 and _normalize_title(intent) in _normalize_title(clause):
            return True
    title_bigrams = _bigrams(title)
    clause_bigrams = _bigrams(clause)
    if not title_bigrams or not clause_bigrams:
        return False
    hits = len(title_bigrams & clause_bigrams)
    if hits < 2:
        return False
    return hits * 2 >= len(title_bigrams) or hits * 2 >= len(clause_bigrams)


def _find_ordinal(clause: str) -> int | None:
    match = _ORDINAL_RE.search(clause)
    if not match:
        return None
    token = match.group(1)
    if token.isdigit():
        return int(token)
    return _ORDINAL_VALUES.get(token)


def _find_explicit_type(clause: str) -> RuleHit | None:
    """句子里用户**明确指定**的组件类型（规则库命中）。

    只有类型词前面不远处有指令词才算 —— 「用柱状图」是明确指定，
    「能耗柱状图」是板块标题，不是指定。模型自己选的类型不算。
    被否定的写法（「不要柱状图」）也不算 —— 那是规则表里的禁用条件。
    """
    return match_explicit_component_type(clause)


def _infer_intent_from_text(
    text: str, *, context: RuleContext | None = None
) -> RuleHit | None:
    """从一段话里看出展示目的（规则库命中）。

    命中的是优先级最高的那条展示目的规则；命中多条时优先级高的赢。
    ``context`` 带着板块的模型候选类型 —— 纯说明板块由规则表里的禁用
    条件挡掉。
    """
    return match_display_intent(text, context=context)


#: 「改成 X」这类动词：指的是**已有**的那块板块，不是新加的。
_CHANGE_VERBS = ("改成", "换成", "改为", "修改成", "调整成", "变成")


def _target_pool(
    clause: str,
    sections: Sequence[Mapping[str, Any]],
    previous_sections: Sequence[Mapping[str, Any]],
) -> list[int]:
    """这句指令可能指向的板块范围。

    「改成柱状图」说的是**已有**的那块，所以范围只取上一版就有的板块；
    其余说法（「用柱状图」）可以在全部板块里找。
    """
    if previous_sections and any(verb in clause for verb in _CHANGE_VERBS):
        matched = match_previous_sections(sections, previous_sections)
        if matched:
            return sorted(matched)
    return list(range(len(sections)))


def _resolve_instruction_targets(
    clause: str,
    sections: Sequence[Mapping[str, Any]],
    pool: Sequence[int],
) -> list[int] | str | None:
    """这句指令指向哪几块板块。

    返回下标列表；``"all"`` 表示用户明说「都 / 全部 / 每个」；
    ``None`` 表示这句根本没指向某块板块。
    """
    ordinal = _find_ordinal(clause)
    if ordinal is not None:
        index = ordinal - 1
        return [index] if 0 <= index < len(sections) else None
    if any(_mentions(clause, marker) for marker in ("都", "全部", "每个", "所有")):
        return "all"
    hits = [
        index
        for index in pool
        if _section_matches_clause(sections[index], clause)
    ]
    if hits:
        return hits
    if len(pool) == 1:
        return [pool[0]]
    # 说了「用柱状图」却对不上任何一块板块：这是实质歧义，要问用户，
    # 不能悄悄丢掉用户的指令，也不能套给所有板块。
    return None


def _ambiguous_type_question(
    clause: str, sections: Sequence[Mapping[str, Any]], targets: Sequence[int] | None
) -> tuple[str, tuple[str, ...]]:
    """指令对不上板块时，问的那句具体问题 + 给用户选的候选项。

    候选项就是**当前方案里的板块标题** —— 用户看得懂、也答得上来；
    不给内部编号、不给规则 ID。
    """
    if targets:
        titles = [str(sections[index].get("title") or "") for index in targets]
    else:
        titles = [str(section.get("title") or "") for section in sections]
    listed = "、".join(title for title in titles if title) or "（当前方案没有板块）"
    options = tuple(title for title in titles if title)
    return f"你说的「{clause.strip()}」是指哪一块板块？当前方案的板块有：{listed}。", options


def resolve_explicit_component_types(
    sections: Sequence[Mapping[str, Any]],
    *,
    request_text: str = "",
    previous_sections: Sequence[Mapping[str, Any]] = (),
) -> ExplicitTypeResolution:
    """把用户明确指定的组件类型落到**对应**板块上。

    - 只有带指令词的类型词才算「明确指定」；模型自己选的类型不算。
    - 一条指令只覆盖它说清楚的那块板块；对不上就澄清，
      **绝不把一句全局指令套给所有板块**。
    - 用户明说「都 / 全部 / 每个」时才覆盖全部板块。
    """
    if not (request_text or "").strip():
        return ExplicitTypeResolution()

    by_index: dict[int, ComponentType] = {}
    hits_by_index: dict[int, RuleHit] = {}
    for clause in _split_clauses(request_text):
        hit = _find_explicit_type(clause)
        if hit is None:
            continue
        component_type = hit.payload
        pool = _target_pool(clause, sections, previous_sections)
        targets = _resolve_instruction_targets(clause, sections, pool)
        if targets is None:
            # 指令对不上板块：实质歧义 → 澄清，不偷偷改别的板块。
            question, options = _ambiguous_type_question(clause, sections, None)
            return ExplicitTypeResolution(question=question, options=options)
        if targets == "all":
            for index in range(len(sections)):
                by_index[index] = component_type
                hits_by_index[index] = hit
            continue
        if len(targets) == 1:
            by_index[targets[0]] = component_type
            hits_by_index[targets[0]] = hit
            continue
        question, options = _ambiguous_type_question(clause, sections, targets)
        return ExplicitTypeResolution(question=question, options=options)
    return ExplicitTypeResolution(by_index=by_index, hits_by_index=hits_by_index)


def match_previous_sections(
    candidate_sections: Sequence[Mapping[str, Any]],
    previous_sections: Sequence[Mapping[str, Any]],
) -> dict[int, int]:
    """候选板块下标 → 上一版板块下标。

    认人规则与板块 ID 的归属一致：显式且已存在的 id > 标题唯一匹配。
    """
    previous_ids = [str(section.get("id") or "") for section in previous_sections]
    by_title: dict[str, list[int]] = {}
    for index, section in enumerate(previous_sections):
        by_title.setdefault(str(section.get("title") or ""), []).append(index)

    used: set[int] = set()
    matched: dict[int, int] = {}
    for index, section in enumerate(candidate_sections):
        section_id = str(section.get("id") or "").strip()
        title = str(section.get("title") or "")
        found: int | None = None
        if section_id and section_id in previous_ids:
            position = previous_ids.index(section_id)
            if position not in used:
                found = position
        elif not section_id:
            matches = by_title.get(title) or []
            if len(matches) == 1 and matches[0] not in used:
                found = matches[0]
        if found is not None:
            used.add(found)
            matched[index] = found
    return matched


def _resolve_display_intent(
    section: Mapping[str, Any],
    *,
    sections: Sequence[Mapping[str, Any]],
    request_text: str,
) -> tuple[DisplayIntent | None, RuleHit | None]:
    """这块板块要看什么，以及是**哪条规则**判出来的。

    顺序：模型给的语义候选 → 请求里点到这块板块的那句话 → 整份方案只有
    一块板块时请求里唯一的展示目的。都看不出来就是 null（此时沿用模型
    选的组件类型）。

    模型给的 ``displayIntent`` 只是**语义候选** —— 它不决定用哪种图，
    那是服务端按规则定稿的事。
    """
    declared = section.get("displayIntent")
    if isinstance(declared, str) and declared.strip():
        try:
            return DisplayIntent(declared.strip()), None
        except ValueError:
            pass

    raw_type = section.get("componentType")
    try:
        model_type = ComponentType(str(getattr(raw_type, "value", raw_type)))
    except ValueError:
        model_type = ComponentType.TEXT
    # 纯说明板块不适用展示目的规则（规则表里的禁用条件）：不要拿请求里
    # 的话去猜它是哪张图。这里只把模型候选类型交给规则，由规则自己判。
    context = RuleContext(model_component_type=model_type)

    clauses = _split_clauses(request_text)
    mentioned = [
        clause
        for clause in clauses
        if _section_matches_clause(section, clause)
        and sum(1 for other in sections if _section_matches_clause(other, clause)) == 1
    ]
    for clause in mentioned:
        hit = _infer_intent_from_text(clause, context=context)
        if hit is not None:
            return hit.payload, hit

    if len(sections) == 1:
        hits: dict[DisplayIntent, RuleHit] = {}
        for clause in clauses:
            hit = _infer_intent_from_text(clause, context=context)
            if hit is not None:
                hits[hit.payload] = hit
        if len(hits) == 1:
            only = next(iter(hits))
            return only, hits[only]
    return None, None


def _intent_source(display_intent: DisplayIntent | None, intent_hit: RuleHit | None) -> str:
    """展示目的**是怎么来的** —— 命中依据要能一路追溯到真实命中。

    模型给的 ``displayIntent`` 是语义候选（写明「模型给的语义候选」），
    从请求里读出来的就写明是哪个关键词命中的。
    """
    if display_intent is None:
        return ""
    if intent_hit is not None:
        return intent_hit.detail
    return "模型给的语义候选"


def _select_component_type(
    *,
    explicit: RuleHit | None,
    display_intent: DisplayIntent | None,
    model_type: ComponentType,
    intent_source: str = "",
) -> RuleHit:
    """定稿组件类型，返回命中的那条规则。

    优先级是**显式**的：**用户明确指定 300 > 按展示目的映射 200 > 模型
    原选 100**。每一层都还要满足规则自己的前提条件 —— 被禁用的规则
    不参与定稿。理由由命中的规则渲染，不是事后编的。

    ``intent_source`` 记着展示目的是怎么来的，命中依据才能一路追溯到
    真实命中（哪个关键词 / 模型的哪个语义候选）。
    """
    return select_component_type(
        explicit_hit=explicit,
        display_intent=display_intent,
        model_component_type=model_type,
        context=RuleContext(
            intent_source=intent_source,
            # 映射规则的禁用条件（模型已选第七批扩展类型时不再改写）
            # 要在上下文里读模型类型 —— 不带的话那条禁用条件永远不成立。
            model_component_type=model_type,
        ),
    )


def _infer_columns(
    section: Mapping[str, Any], *, request_text: str = ""
) -> RuleHit | None:
    """系统补齐栏目的**依据**（规则库命中）：先按板块语义，再按用户点名的栏目。

    预设的列自带单位（数值列）；用户点名的列**不知道是什么量**，一律
    不带单位 —— 不写错的单位。

    补不出来（既没有预设命中，用户也没点名栏目）就返回 None，由调用方
    去追问用户 —— 不猜列。
    """
    title = str(section.get("title") or "")
    intents = [
        str(intent)
        for intent in section.get("metricIntents") or []
        if isinstance(intent, str)
    ]
    haystack = " ".join([title, *intents]).lower()
    return match_column_preset(
        haystack,
        context=RuleContext(section_title=title),
        request_text=request_text,
    )


def normalize_column_format(raw: Any) -> dict[str, Any] | None:
    """栏目声明的**展示格式**：只认已知键，认不出的丢掉。

    未知键不报错 —— 格式是可选的装饰，认不出就不给单位标注，不因为一个
    多写的键把整轮方案作废。
    """
    if not isinstance(raw, Mapping):
        return None
    out: dict[str, Any] = {}
    kind = raw.get("kind")
    if isinstance(kind, str) and kind.strip():
        out["kind"] = kind.strip()
    precision = raw.get("precision")
    if isinstance(precision, int) and not isinstance(precision, bool) and precision >= 0:
        out["precision"] = precision
    unit = raw.get("unitLabel")
    if isinstance(unit, str) and unit.strip():
        out["unitLabel"] = unit.strip()
    return out or None


def _declared_enum(raw: Any, allowed: tuple[str, ...]) -> str | None:
    """栏目声明的**可选语义字段**：域内取值照用，域外的当没声明。

    与 ``schemas.report_plan`` 的口径一致：模型写错一个枚举值不把整轮
    方案作废（这一列的语义允许「没声明」，契约表 §3.4 的 ⑤ 级）。
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip().lower()
    return text if text in allowed else None


def resolve_table_columns(
    section: Mapping[str, Any], *, request_text: str = ""
) -> ColumnResolution:
    """表格板块的栏目：模型给了就用，没给就系统补，补不上才追问或报错。

    「没有真实数据」永远不是追问的理由 —— 这里只认**结构**。
    """
    title = str(section.get("title") or "") or "这张表"
    raw_columns = section.get("columns")
    declared = raw_columns is not None

    if declared and not isinstance(raw_columns, (list, tuple)):
        return ColumnResolution(
            kind="failure",
            code="PLAN_COLUMNS_UNRESOLVED",
            message=f"板块「{title}」的栏目结构不合法，方案生成失败，请重试。",
        )

    specs: list[ColumnSpec] = []
    malformed = False
    for item in raw_columns or []:
        if not isinstance(item, Mapping):
            malformed = True
            continue
        label = str(item.get("label") or "").strip()
        if not label:
            malformed = True
            continue
        specs.append(
            ColumnSpec(
                label=label,
                id=str(item.get("id")).strip() if isinstance(item.get("id"), str) else None,
                fieldRef=(
                    str(item.get("fieldRef")).strip()
                    if isinstance(item.get("fieldRef"), str)
                    else None
                ),
                format=normalize_column_format(item.get("format")),
                semanticKind=_declared_enum(
                    item.get("semanticKind"), SEMANTIC_KIND_VALUES
                ),
                valueType=_declared_enum(item.get("valueType"), VALUE_TYPE_VALUES),
            )
        )
    if specs:
        return ColumnResolution(kind="model", specs=tuple(specs))

    if malformed:
        # 模型写了栏目但结构是坏的：这是技术错误，不能变成「请你设计这张表」，
        # 更不能**悄悄换成系统补齐的栏目** —— 用户以为模型给的就是他看到的。
        # 判定放在「系统补齐」之前：模型给的栏目结构坏了就该明确报失败，
        # 让用户重试。
        return ColumnResolution(
            kind="failure",
            code="PLAN_COLUMNS_UNRESOLVED",
            message=f"板块「{title}」的栏目无法解析，方案生成失败，请重试。",
        )

    inferred = _infer_columns(section, request_text=request_text)
    if inferred is not None:
        columns = list(inferred.payload)
        return ColumnResolution(
            kind="inferred",
            specs=tuple(
                ColumnSpec(label=c.label, format=c.format()) for c in columns
            ),
            note=inferred.explain,
        )

    return ColumnResolution(
        kind="clarification",
        question=(
            f"「{title}」这张表要展示哪些栏目？"
            "说清楚列名就行（例如「设备名称、时间、告警级别」）。"
        ),
        # 候选项：这块板块**要展示的东西**（用户自己的说法）。
        # 用户选一个就等于定了稿；不在列表里就用「其他」自己写。
        options=_clarification_column_options(section),
    )


def _clarification_column_options(section: Mapping[str, Any]) -> tuple[str, ...]:
    """追问表格栏目时给用户的候选项。

    候选项取**这块板块自己的指标意图**（用户原话）—— 那正是「这一列要
    展示什么」的最贴近的答案。模型给的栏目说明也一并带上：那是它已经
    理解到的展示内容。

    不给内部编号、不给字段名：用户看不懂，也不该让他照抄。
    """
    options: list[str] = []
    for intent in section.get("metricIntents") or []:
        text = str(intent or "").strip()
        if text and text not in options:
            options.append(text)
    raw_columns = section.get("columns")
    if isinstance(raw_columns, (list, tuple)):
        for item in raw_columns:
            if not isinstance(item, Mapping):
                continue
            label = str(item.get("label") or "").strip()
            if label and label not in options:
                options.append(label)
    return tuple(options)


def _previous_explicit_type(previous: Mapping[str, Any]) -> ComponentType | None:
    raw = previous.get("explicitComponentType")
    if not raw:
        return None
    try:
        return ComponentType(str(getattr(raw, "value", raw)).strip())
    except ValueError:
        return None


def resolve_plan(
    candidate_sections: Sequence[Mapping[str, Any]],
    *,
    request_text: str = "",
    previous_sections: Sequence[Mapping[str, Any]] = (),
) -> PlanResolution:
    """把一轮请求的选型与栏目一次性解析出来。

    模型适配层用它决定「要不要追问用户」，领域层用它定稿方案。
    两边共用同一份规则，结果必然一致。
    """
    sections = [dict(section) for section in candidate_sections]
    if not sections:
        return PlanResolution()

    explicit = resolve_explicit_component_types(
        sections,
        request_text=request_text,
        previous_sections=previous_sections,
    )
    if explicit.question:
        return PlanResolution(question=explicit.question, options=explicit.options)

    previous_by_index = match_previous_sections(sections, previous_sections)

    selections: list[SectionSelection] = []
    columns: dict[int, tuple[ColumnSpec, ...]] = {}
    notes: dict[int, str] = {}

    for index, section in enumerate(sections):
        previous = (
            previous_sections[previous_by_index[index]]
            if index in previous_by_index
            else None
        )
        explicit_type = explicit.by_index.get(index)
        explicit_hit = explicit.hits_by_index.get(index)
        if explicit_type is None and previous is not None:
            # 修改未涉及的板块：保留上一版用户明确指定过的类型。
            explicit_type = _previous_explicit_type(previous)
            if explicit_type is not None:
                explicit_hit = explicit_hit_for_type(
                    explicit_type, detail="沿用上一版用户明确指定的类型"
                )

        raw_model_type = section.get("componentType")
        try:
            model_type = ComponentType(str(getattr(raw_model_type, "value", raw_model_type)))
        except ValueError:
            model_type = ComponentType.TEXT

        display_intent, intent_hit = _resolve_display_intent(
            section, sections=sections, request_text=request_text
        )
        hit = _select_component_type(
            explicit=explicit_hit,
            display_intent=display_intent,
            model_type=model_type,
            intent_source=_intent_source(display_intent, intent_hit),
        )
        component_type = hit.payload
        selections.append(
            SectionSelection(
                componentType=component_type,
                displayIntent=display_intent,
                explicitComponentType=explicit_type,
                reason=hit.reason,
                selection_reason=hit.explain,
                rule_id=hit.rule_id,
                rule_detail=hit.detail,
            )
        )

        if component_type != ComponentType.TABLE:
            continue
        resolution = resolve_table_columns(section, request_text=request_text)
        if resolution.kind == "clarification":
            return PlanResolution(
                question=resolution.question, options=resolution.options
            )
        if resolution.kind == "failure":
            return PlanResolution(
                failure_code=resolution.code or "PLAN_COLUMNS_UNRESOLVED",
                failure_message=resolution.message or "方案生成失败，请重试。",
            )
        columns[index] = resolution.specs
        if resolution.note:
            notes[index] = resolution.note

    return PlanResolution(
        selections=tuple(selections),
        columns=columns,
        column_notes=notes,
    )


# ---------- 栏目定稿 ----------

def _next_column_id(used_ids: set[str]) -> str:
    index = 1
    while f"col_{index}" in used_ids:
        index += 1
    return f"col_{index}"


def _make_field_ref(section_id: str, column_id: str, used_refs: set[str]) -> str:
    """取值键：按板块 ID 与栏目 ID 确定性生成。"""
    base = f"{section_id}.{column_id}"
    candidate = base
    index = 2
    while candidate in used_refs:
        candidate = f"{base}_{index}"
        index += 1
    return candidate


def _match_previous_column(
    spec: ColumnSpec,
    previous_by_id: Mapping[str, PlanColumn],
    previous_by_label: Mapping[str, list[PlanColumn]],
    used_ids: set[str],
) -> PlanColumn | None:
    """认出一个栏目是不是上一版的那一个。

    顺序：显式 id > 显示名唯一匹配。改显示名时靠 id 认人（模型在修改方案
    时会沿用已有栏目 id），所以**改列名不改变栏目身份**。
    """
    if spec.id and spec.id in previous_by_id:
        matched = previous_by_id[spec.id]
        if matched.id not in used_ids:
            return matched
    matches = previous_by_label.get(spec.label) or []
    if len(matches) == 1 and matches[0].id not in used_ids:
        return matches[0]
    return None


def finalize_columns(
    section_id: str,
    specs: Sequence[ColumnSpec],
    previous: Sequence[PlanColumn] = (),
) -> list[PlanColumn]:
    """把栏目定稿：稳定 id + 显示名 + 行对象取值键。

    - 已有栏目的 id 与取值键保留（改显示名、重排都不影响身份）。
    - 新栏目按板块 ID 与栏目 ID 确定性生成取值键。
    - 取值键重复必须修正；显示名可以重复，取值键不能重复。
    """
    previous_by_id = {column.id: column for column in previous}
    previous_by_label: dict[str, list[PlanColumn]] = {}
    for column in previous:
        previous_by_label.setdefault(column.label, []).append(column)

    used_ids: set[str] = set()
    used_refs: set[str] = set()
    columns: list[PlanColumn] = []

    for spec in specs:
        matched = _match_previous_column(
            spec, previous_by_id, previous_by_label, used_ids
        )
        if matched is not None:
            column_id = matched.id
            field_ref = matched.fieldRef
            label = spec.label
        else:
            column_id = (
                spec.id
                if spec.id and spec.id not in used_ids
                else _next_column_id(used_ids)
            )
            field_ref = spec.fieldRef
            label = spec.label
        if not field_ref or field_ref in used_refs:
            field_ref = _make_field_ref(section_id, column_id, used_refs)
        used_ids.add(column_id)
        used_refs.add(field_ref)
        # 格式跟着栏目走：模型这次声明了就用这次的；没声明就沿用上一版的
        # （改列名不换身份，单位标注也不该跟着改）。
        column_format = spec.format
        if column_format is None and matched is not None:
            column_format = (
                matched.format.model_dump(mode="json") if matched.format else None
            )
        # 语义描述同理：模型这次声明了就用这次的；没声明就沿用上一版的
        # （列的身份没换，语义就不该自己变）。
        semantic_kind = spec.semanticKind
        if semantic_kind is None and matched is not None:
            semantic_kind = matched.semanticKind
        value_type = spec.valueType
        if value_type is None and matched is not None:
            value_type = matched.valueType
        columns.append(
            PlanColumn(
                id=column_id,
                label=label,
                fieldRef=field_ref,
                format=column_format,
                semanticKind=semantic_kind,
                valueType=value_type,
            )
        )

    return columns


def infer_grain_unit(
    *, declared: str | None = None, request_text: str = ""
) -> tuple[GrainUnit, str | None]:
    """时间粒度：用户说了就用，用户没说就推定，并把推定写明。

    返回 (粒度, 假设文案)。文案为 None 表示用户明确说过，不用写假设。
    粒度由规则库判定，文案是命中规则的解释 —— 不是事后编的。
    """
    if declared:
        try:
            return GrainUnit(declared.strip().upper()), None
        except ValueError:
            pass
    hit = match_grain(request_text or "", context=RuleContext())
    if hit is None:
        return GrainUnit.DAY, f"未指定时间粒度，按 {GrainUnit.DAY.value} 处理。"
    return hit.payload, hit.explain


def _request_text(original_request: str | None, current_request: str | None) -> str:
    """这一轮能看到的用户原话。

    当前轮的话在前：新一轮的指令覆盖旧指令。没给当前轮就用原始请求。
    """
    parts: list[str] = []
    for text in (current_request, original_request):
        if text and text.strip() and text not in parts:
            parts.append(text)
    return "\n".join(parts)


def _build_assumptions(
    candidate_assumptions: list[str],
    sections: list[PlanSection],
    resolution: PlanResolution,
    grain_note: str | None,
) -> list[str]:
    """方案的假设：模型写的原样留着，服务端自己写的按板块重新生成。

    服务端写的假设带固定前缀，下一版方案里按前缀整条替换 ——
    不会越滚越多，也不会和模型写的混在一起。
    """
    kept = [
        text
        for text in candidate_assumptions
        if not text.startswith(SELECTION_REASON_PREFIX)
        and not text.startswith(GRAIN_NOTE_PREFIX)
    ]
    for section, selection in zip(sections, resolution.selections):
        label = COMPONENT_TYPE_LABEL.get(
            selection.componentType, selection.componentType.value,
        )
        kept.append(
            f"{SELECTION_REASON_PREFIX}「{section.title}」采用{label}（{selection.reason}）。"
        )
    for index in sorted(resolution.column_notes):
        kept.append(f"{COLUMNS_NOTE_PREFIX}{resolution.column_notes[index]}")
    if grain_note:
        kept.append(f"{GRAIN_NOTE_PREFIX}{grain_note}")

    unique: list[str] = []
    for text in kept:
        if text not in unique:
            unique.append(text)
    return unique


def _build_selection_evidence(
    sections: list[PlanSection],
    resolution: PlanResolution,
) -> list[PlanSelectionEvidence]:
    """命中依据：每个板块是被**哪条规则**、按**什么前提**定稿的。

    它跟方案一起持久化。下次打开同一份方案时，靠它就能看出当时的理由
    来自哪一版规则，而不是重新猜一次。
    """
    evidence: list[PlanSelectionEvidence] = []
    for section, selection in zip(sections, resolution.selections):
        evidence.append(
            PlanSelectionEvidence(
                sectionId=section.id,
                ruleId=selection.rule_id,
                componentType=selection.componentType,
                detail=selection.rule_detail,
            )
        )
    return evidence


def apply_candidate(
    candidate: PlanCandidate | Mapping[str, Any],
    previous: ReportPlan | Mapping[str, Any] | None = None,
    *,
    plan_id: str | None = None,
    expected_revision: int | None = None,
    original_request: str | None = None,
    current_request: str | None = None,
) -> ReportPlan:
    """把候选方案变成一份可提交的 ``ReportPlan``。

    新建（``previous`` 为 None）：
        调用方必须给 ``plan_id``，``expected_revision`` 必须为 null，
        revision 从 1 开始，板块 ID 全部由本模块生成。

    修改（``previous`` 不为 None）：
        ``expected_revision`` 必须与上一版的 revision 一致，否则抛版本冲突；
        方案 ID 沿用上一版，已有板块 ID 保留，revision 递增。

    方案服务要拿到三样输入（20261029 规格「跨工单契约」）：

    - ``original_request``：原始请求。
    - ``current_request``：当前这一轮的修改。
    - ``previous``：已有方案。

    有了这三样，服务端才能逐板块判断「用户明确指定的是哪一块」，
    也能把缺的栏目补齐或问清楚。

    异常：
        - ``PlanValidationError``：候选结构非法，或调用方式不对。
        - ``PlanContentRejectedError``：候选里混进了执行性内容。
        - ``PlanRevisionConflictError``：基础版本与当前方案不一致。
        - ``PlanClarificationRequired``：有一处必须由用户拍板（``question``
          就是给用户的那句具体问题，编排层据此走澄清追问通道）。
        - ``PlanColumnsUnresolvedError``：表格栏目修不了，明确失败允许重试。
    """
    candidate_plan = _coerce_candidate(candidate)
    previous_plan = _coerce_previous(previous)
    request_text = _request_text(original_request, current_request)

    # 调用方式先对不对（版本与方案 ID），再看内容对不对：
    # 版本冲突要报成版本冲突，不能被一句澄清问题盖过去。
    if previous_plan is None:
        if expected_revision is not None:
            raise PlanValidationError(
                "新建方案时 expected_revision 必须为 null",
                code="PLAN_EXPECTED_REVISION_INVALID",
            )
        if plan_id is None or not str(plan_id).strip():
            raise PlanValidationError(
                "新建方案必须由调用方提供 plan_id",
                code="PLAN_ID_REQUIRED",
            )
    else:
        if expected_revision is None:
            raise PlanValidationError(
                "修改方案必须提供 expected_revision",
                code="PLAN_EXPECTED_REVISION_REQUIRED",
            )
        if expected_revision != previous_plan.revision:
            raise PlanRevisionConflictError(
                f"方案版本冲突：期望 revision {expected_revision}，"
                f"当前方案是 revision {previous_plan.revision}",
                expected_revision=expected_revision,
                actual_revision=previous_plan.revision,
            )
        if plan_id is not None and str(plan_id).strip() != previous_plan.id:
            raise PlanValidationError(
                f"修改方案时 plan_id 必须沿用原方案：{previous_plan.id}",
                code="PLAN_ID_MISMATCH",
            )

    # 未接受的建议先剔掉：后面选型与栏目都按**留下来的**板块算。
    kept_sections = drop_unaccepted_suggestion_sections(
        list(candidate_plan.sections), list(candidate_plan.suggestions)
    )
    previous_sections = list(previous_plan.sections) if previous_plan else []

    resolution = resolve_plan(
        [section.model_dump() for section in kept_sections],
        request_text=request_text,
        previous_sections=[section.model_dump() for section in previous_sections],
    )
    if resolution.question:
        error = PlanClarificationRequired(
            resolution.question, question=resolution.question
        )
        # 候选项（用户直接能懂的几个选项）随异常带上去：编排层据此渲染
        # 追问卡片。异常对象上挂一个属性，不改既有异常的签名与契约。
        error.options = tuple(resolution.options)
        raise error
    if resolution.failure_code:
        raise PlanColumnsUnresolvedError(
            resolution.failure_message or "方案生成失败，请重试。",
            code=resolution.failure_code,
        )

    grain_unit, grain_note = infer_grain_unit(
        declared=(
            candidate_plan.requirements.grainUnit.value
            if candidate_plan.requirements.grainUnit
            else None
        ),
        request_text=request_text,
    )
    requirements = _build_requirements(candidate_plan)
    requirements.grainUnit = grain_unit

    if previous_plan is None:
        sections = _build_sections(kept_sections, [], resolution)
        return ReportPlan(
            id=str(plan_id).strip(),
            revision=1,
            topic=candidate_plan.topic,
            requirements=requirements,
            sections=sections,
            assumptions=_build_assumptions(
                list(candidate_plan.assumptions), sections, resolution, grain_note
            ),
            suggestions=list(candidate_plan.suggestions),
            referenceTemplates=[
                template.model_copy(deep=True)
                for template in candidate_plan.referenceTemplates
            ],
            ruleVersion=rule_library_version(),
            selectionEvidence=_build_selection_evidence(sections, resolution),
        )

    sections = _build_sections(kept_sections, previous_sections, resolution)
    return ReportPlan(
        id=previous_plan.id,
        revision=previous_plan.revision + 1,
        topic=candidate_plan.topic,
        requirements=requirements,
        sections=sections,
        assumptions=_build_assumptions(
            list(candidate_plan.assumptions), sections, resolution, grain_note
        ),
        suggestions=list(candidate_plan.suggestions),
        referenceTemplates=[
            template.model_copy(deep=True)
            for template in candidate_plan.referenceTemplates
        ],
        ruleVersion=rule_library_version(),
        selectionEvidence=_build_selection_evidence(sections, resolution),
    )
