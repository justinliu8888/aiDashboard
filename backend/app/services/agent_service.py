"""Agent 服务层：ContextEngine 全局路由 + 调用业务 Agent + 协议错误包装。

支持两种 Agent 实现（通过 AGENT_IMPL 环境变量切换）：
    - fake:        FakeReportAgent（默认，关键词规则）
    - agentscope:  AgentScopeReportAgent（火山方舟 LLM，Q4 阶段只处理样例 1）

所有用户消息先经过 ContextEngine.route()：
    - 判断是否打断当前流程；
    - 判断是否需要二次确认；
    - 判断当前 state 所需信息是否足够；
    - 决定是原地回答、追问、跳状态，还是交给业务 Agent。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from datetime import datetime
from time import perf_counter
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from app.agents.fake_report_agent import FakeReportAgent
from app.config import get_settings
from app.schemas.agent import (
    ADVANCE_MESSAGE,
    ALLOWED_TRANSITIONS,
    AGENT_PROTOCOL_VERSION,
    DESIGN_ACTION_CONFIRM_PLAN,
    DESIGN_ACTION_CONFIRM_TEMPLATE,
    DESIGN_ACTION_RESTART,
    LOCK_SCOPE_INPUT_AND_MENU,
    LOCK_SCOPE_MENU_ONLY,
    LOCK_SCOPE_NONE,
    LOCKED_INPUT_MENU_QUESTION_ID,
    STEP_KIND_EDIT_REQUEST,
    STEP_KIND_MENU,
    STEP_REF_MISMATCH_CODE,
    STEP_REF_REQUIRED_CODE,
    STEP_SUBMISSION_EDIT_TEXT,
    AgentBlock,
    AgentError,
    AgentQuestion,
    AgentRequest,
    AgentResponse,
    AgentResponseDomainObjects,
    AgentRequestSnapshots,
    AgentState,
    QuestionOption,
    ToolRequest,
    TURN_KIND_QUERY_ANSWER,
)
from app.schemas.edit_plan import DISPLAY_MODE_PLACEHOLDER_ONLY, EditIntent, EditPlan
from app.schemas.fact import RECORDED_STAGE_DISCLOSURE, SessionFacts
from app.schemas.report_definition import ReportDefinitionDraft
from app.schemas.report_policy import ReportPolicyDraft
from app.storage.report_design_repository import DESIGN_PHASE_DRAFT_READY
from app.schemas.session import MAX_CLARIFICATION_ROUNDS, PendingEditPlan
from app.services import routing_rules
from app.services import edit_trace_service
from app.services.catalog_mock_service import get_catalog
from app.services.internal_id_sanitizer import (
    metric_display_label,
    sanitize_internal_ids,
    source_display_label,
)
from app.services.context_engine import (
    RouteDecision,
    RoutingAction,
    UserIntent,
    classify_message_intent,
    context_engine,
)
from app.services.definition_save_service import definition_save_service
from app.services.draft_workspace import draft_workspace
from app.services.preview_service import preview_service
# 边界口径改用共用层（app.schemas.fact），不再从 recorded_progress_service
# 转述模型自己写的 limitations —— 那仍取决于模型有没有声明边界。
from app.services.report_design_service import (
    is_pure_confirmation,
    is_vague_approval,
    placeholder_reply,
    report_design_service,
)
from app.services.report_issue_analysis import IssueAnalysis, analyze_region
from app.services.report_presentation_service import find_region, iter_regions
# 判定与兜底策略放在 query_answer_service（回答文本策略的家）。
from app.services.query_answer_service import (
    claims_live_progress,
    recorded_stage_disclosed,
    recorded_stage_fallback,
)
from app.services.request_timeline import log_timeline_step
from app.services.session_context import bind_session_key, current_session_key
from app.services.session_fact_service import session_fact_service
from app.services.session_service import (
    CLARIFICATION_KEY_UPDATED,
    normalize_plan_number as session_service_normalize_plan_number,
    session_service,
)
from app.services.edit_reference_resolver import resolve_visible_reference
from app.services.edit_time_resolver import extract_change_value, resolve_time_expression
from app.services.metric_mock_service import list_metrics
from app.services.out_of_catalog_candidate import ambiguous_caliber_menu
from app.services.scope_service import filter_visible
from app.services.execution_guard import execution_current
from app.services.legacy_operations_translation import translate_edit_plan
from app.services.template_edit_engine import EditResult, template_edit_engine
from app.tools.context import ToolScope
from app.services.template_preview_flow import template_preview_flow
from app.services.user_json_service import user_json_service
from app.services.validation_service import summarize_issues_for_user, validate_definition


# 等待用户确认阶段的三个按钮：同意 / 修改 / 重新开始
CONFIRM_BUTTON_VALUE = "同意"
MODIFY_BUTTON_VALUE = "修改"
RESTART_BUTTON_VALUE = "重新开始"
EDIT_ACCEPT = "接受修改"
EDIT_ADJUST = "继续修改"
EDIT_CANCEL = "撤回上一步"
#: 待确认卡片上「先占位」的显式选项（这次改的是往卡片里加指标时才有）。
EDIT_PLACEHOLDER = "先占位，只显示名称"
EDIT_CHOICE_ID = "pending_edit_plan_confirm"

#: 这些词是**别的流程的入口**，不是对当前待办的纠正：卡片待答时它们照旧
#: 走既有那条路（不放行）。
EDIT_COMMAND_VALUES = frozenset({
    CONFIRM_BUTTON_VALUE, MODIFY_BUTTON_VALUE, RESTART_BUTTON_VALUE,
    "继续修改", "发布", "导出 PDF",
})

# 可能触发模板编辑意图识别的粗关键词；仅用于判断“是否进入 TemplateEditEngine”，
# 真正的意图拆解由 TemplateEditEngine.parse() 负责。
#
# 工单 #58：**不收裸时间词**。卡片名里带「昨日」「最近 7 天」很常见
# （「昨日能耗趋势」「最近 7 天总耗电」），收进来会让整句因为出现一个
# 时间词就被送进编辑快路 —— 那正是「一个点」误判的入口之一。
TEMPLATE_EDIT_HINT_WORDS = (
    "删", "删除", "去掉", "不要", "移除",
    "改成", "改为", "重命名", "叫做", "标题", "名字",
    "加一个", "新增", "增加", "补充",
    "数据源", "数据能力",
    "柱状图", "折线图", "饼图", "面积图", "表格", "明细表",
    "粒度", "分钟", "小时", "按天",
    "指标", "能耗成本", "pue",
    "前 ", "降序", "升序", "排序",
    "怎么展示", "展示方式", "展示形式", "可以展示",
    "section", "区域", "面板", "卡片", "模块",
)

# 只读能力查询的疑问词与「要改这块卡」的动词，**由 routing_rules 独家持有**：
# 见 ``routing_rules.READONLY_QUESTION_WORDS`` / ``routing_rules.EDIT_COMMAND_WORDS``。
# 这两张表与意图门那一套**故意不同**（各判各的），理由写在 routing_rules 里。

# 「你自己决定 / 别问了」：用户把选择权交回给系统。
#
# 规格第 16 条：这时**停止阻塞追问**，改为以可见假设继续，
# **不代用户接受** —— 不自动接受计划、不替用户确认修改。
DELEGATION_WORDS = (
    "你自己决定", "你看着办", "你自己看着办", "你来决定", "你决定",
    "别问了", "不用问了", "不要问了", "别再问了", "不用再问",
    "随便你", "随便吧", "自行决定", "你随便",
)

# 交给用户「不再追问」之后的非阻塞说明里给出的可选替代（规格第 18 条）。
DELEGATION_ALTERNATIVES = (
    "① 把要改的对象和改法一次说完整（例如「把第 2 张卡片标题改成 X」），我直接出候选计划；",
    "② 保持当前报表不变，先问别的问题；",
    "③ 换一个对象重新提一次修改要求。",
)

# 目标定位依赖「用户实际看到的可见顺序」的解析方式。
# 序数和指代词必须靠可见顺序定位；精确名称和选中卡片本身就是可靠锚点，
# 不要求前端回传 visibleRegionIds。
ORDER_DEPENDENT_REASONS = frozenset({
    "ordinal", "relative_previous", "demonstrative_without_selection",
})

#: **口径相关**的编辑意图 —— 只有模型这一轮声明的是这些，才允许把澄清
#: 菜单接管成口径菜单（工单 #66 独立复核 F-7）。
#:
#: 模型的**所有**澄清都用同一个 ``question.id``，光看 id 区分不出口径与
#: 粒度 / 时间窗 / 参考对象 → 只能看模型自己声明的意图。
CALIBER_INTENTS = frozenset({"ADD_SECTION", "CHANGE_METRIC"})

logger = logging.getLogger(__name__)

#: 答案里编了实时进度、又没法用会话事实换掉时的安全兜底。
#:
#: 不给用户看假数字，也不把编造的内容留在屏幕上。
QUERY_UNSAFE_ANSWER = (
    "这次查询没有完成，暂时无法确认当前对话的情况。"
    "草稿和待确认操作都没有变化，可以稍后再问一次。"
)
EmitEvent = Callable[[str, dict[str, Any]], Awaitable[None]]


def _question_from_pending(raw: dict[str, Any]) -> AgentQuestion:
    """从 ``sessions.pending_choice`` 里读回那份有效菜单。

    老会话的菜单**没有** ``lockScope`` 这个键（它是本轮新增的键）：
    按契约表 §5.3「旧数据的默认行为」一律当成 ``"menu_only"`` 处理 ——
    等于今天的行为（不锁输入）。

    这里必须显式补上这个键，不能让模型按阶段判据推导：否则老会话里那份
    「模板已生成、等待下一步操作」的菜单会在刷新后突然把输入锁住，
    与「老数据按 menu_only 处理」的规定相反。
    """
    data = dict(raw)
    data.setdefault("lockScope", LOCK_SCOPE_MENU_ONLY)
    return AgentQuestion(**data)


async def _emit(
    emit: EmitEvent | None, event: str, data: dict[str, Any]
) -> None:
    if emit is not None:
        await emit(event, data)


#: 连要改什么都说不清时的固定额度键（仍然只问一轮）。
UNRESOLVED_CLARIFICATION_KEY = "edit:unresolved"


def _derive_clarification_key(
    *,
    intent: str,
    target: str,
    prior_key: str | None,
    prior_pending: bool,
) -> str:
    """澄清额度的键怎么来（契约表 §7.4）。

    键 = 「意图:目标卡片」，额度按**事项**计：同一件事只问一轮，换一件事
    轮次从 0 起。

    规则（判定只有这一份）：

    1. 键**由当前这一轮**的「意图 + 目标卡片」推导，**不沿用**上一轮的旧键
       —— 否则一轮澄清用完后，用户换任何一件新的修改都会被挡住
       （契约表 §7.4 v1.4.1；那是 v1.4.1 之前的老 bug）。
    2. **例外之一**：这一轮认不出意图与目标（多半是用户在**回答上一轮的
       追问**，例如只回了一个指代词）→ 沿用上一轮的键。
    3. **例外之二**（契约表 §7.4 v1.11.0 统筹裁定）：上一轮存在针对
       **同一意图**的待澄清追问，且这一轮把目标补上了 → **目标由「未知」
       变成「已知」是同一事项的延续，不是新事项** → 沿用上一轮的键，
       轮次接着算。
    4. 意图变了、或目标换了**另一张卡片** → 仍是新事项，轮次从 0 起。

    ``prior_pending`` 表示「上一轮确实抛出过一个待澄清追问，用户正在
    续接它」；``prior_key`` 是那一轮记下的键。两个条件一起成立，才谈得上
    「同一事项的延续」。
    """
    derived = f"{intent}:{target}" if intent != "UNKNOWN" or target else ""
    if not derived:
        # 这一轮认不出「意图 + 目标卡片」：多半是用户在**回答上一轮的追问**
        # （例如只回了一个指代词）。事项还没换，沿用上一轮的键，
        # 免得同一件事被反复追问。
        if prior_key and prior_pending:
            return prior_key
        # 连要改什么都说不清 → 固定的「未定位」键，仍然只问一轮。
        return UNRESOLVED_CLARIFICATION_KEY
    if prior_key and prior_pending and intent != "UNKNOWN":
        prior_intent, _, prior_target = prior_key.partition(":")
        if prior_intent == intent and not prior_target and target:
            # 目标由「未知」变成「已知」：用户在**补全上一轮的追问**，
            # 不是提出新要求 —— 同一事项的延续，额度键沿用上一轮，
            # 轮次接着算（契约表 §7.4 v1.11.0）。
            return prior_key
    return derived


# --------------------------------------------------------------------------
# 面向用户的建议文字（业务语言）
# --------------------------------------------------------------------------

#: 展示形式 → 用户听得懂的说法。
_DISPLAY_FORM_LABELS: dict[str, str] = {
    "METRIC_CARD": "指标卡",
    "TABLE": "表格",
    "DATA_QUALITY": "数据质量卡",
    "ANALYSIS": "文字解读",
    "TEXT": "文字说明",
}

#: 图形种类 → 用户听得懂的说法。
_CHART_FORM_LABELS: dict[str, str] = {
    "LINE": "折线图",
    "BAR": "柱状图",
    "PIE": "饼图",
    "AREA": "面积图",
}

#: 编译粒度 → 用户听得懂的说法。
_GRAIN_LABELS: dict[str, str] = {
    "MINUTE": "分钟",
    "HOUR": "小时",
    "DAY": "天",
}


def _metric_display_label(metric_ref: str | None) -> str:
    """指标的业务说法（**不点内部标识**）。

    目录里登记的指标带一个用户看得懂的名字（「总耗电」）；查不到就返回
    空串 —— 那就不显示这一项，**不把 ``metricRef`` 摆给用户看**。

    实现放在 ``internal_id_sanitizer``：模型那条路径也要用同一套口径，
    两边各写一份迟早对不上。
    """
    return metric_display_label(metric_ref)


def _source_display_label(source_ref: str | None) -> str:
    """数据源的业务说法（**不点内部标识**）。"""
    return source_display_label(source_ref)


def _sanitize_internal_ids(text: str) -> str:
    """把用户可见文字里的**内部标识**换成业务说法。"""
    return sanitize_internal_ids(text)


def _plan_targets_report_only(plan: Any) -> bool:
    """这份计划是不是**只改报表默认**（不针对任何一张卡片）。

    报表默认级的改动（默认对象范围 / 默认统计窗口 / 默认粒度 / 默认过滤 /
    质量策略 / 计算策略）**不针对卡片**：句子里点到的卡片只是「保持原样」
    的参照，不是动作目标。

    实测（第五批主链 run6，第 9 步）：「把报表默认统计窗口改为最近 3 个
    完整自然日……；「耗电趋势」保持自己的 7 日窗口和日粒度」—— 计划改的是
    报表默认，模型却把目标写成了某张卡片，服务端按「名字对不上」把它
    变成「你要改的是哪一张卡片？」的澄清，**用户要的那件事一步都没做**。

    所以：**全部步骤都是报表默认级**时，不按「名字对不上」拦。
    """
    steps = [
        step
        for step in (getattr(plan, "operations", None) or [])
        if str(getattr(step, "op", "") or "").strip()
    ]
    if not steps:
        return False
    for step in steps:
        params = getattr(step, "params", None)
        params = params if isinstance(params, dict) else {}
        scope = str(params.get("scope") or "").strip().upper()
        if scope != "REPORT":
            return False
    return True


def _display_form_label(region: dict[str, Any]) -> str:
    """这张卡片现在是什么展示形式（业务语言）。"""
    component = region.get("component") if isinstance(region.get("component"), dict) else {}
    component_type = str(component.get("type") or "")
    if component_type == "CHART":
        return _CHART_FORM_LABELS.get(
            str(component.get("chartKind") or ""), "图表",
        )
    return _DISPLAY_FORM_LABELS.get(component_type, "卡片")


def _time_range_label(definition: ReportDefinitionDraft, region_id: str) -> str:
    """这张卡片统计的是哪一段时间（业务语言）。

    优先看**这张卡片自己**的时间窗；卡片没单独声明就用报表的。
    """
    window: dict[str, Any] = {}
    for region in definition.regions or []:
        if region.get("id") != region_id:
            continue
        context = region.get("context") if isinstance(region.get("context"), dict) else {}
        candidate = context.get("timeWindow")
        if isinstance(candidate, dict):
            window = candidate
        break
    if not window:
        defaults = definition.defaults if isinstance(definition.defaults, dict) else {}
        candidate = defaults.get("timeWindow")
        window = candidate if isinstance(candidate, dict) else {}
    value = window.get("value") if isinstance(window.get("value"), dict) else window
    if not isinstance(value, dict) or not value:
        return "当前报表的时间范围"
    kind = str(value.get("type") or "")
    if kind == "CALENDAR":
        unit = str(value.get("unit") or "DAY").upper()
        offset = int(value.get("offset") or 0)
        count = int(value.get("count") or 1)
        if unit == "DAY":
            if count == 1:
                return {
                    0: "今天", -1: "昨日", -2: "前天",
                }.get(offset, f"最近 {abs(offset) + count} 天")
            return f"最近 {count} 天"
        if unit == "HOUR":
            return "最近一小时" if count == 1 else f"最近 {count} 小时"
        if unit == "MINUTE":
            return "最近一分钟" if count == 1 else f"最近 {count} 分钟"
        if unit == "MONTH":
            return "本月" if count == 1 else f"最近 {count} 个月"
        if unit == "WEEK":
            return "最近一周" if count == 1 else f"最近 {count} 周"
    if kind == "FIXED_INTERVAL":
        start = str(value.get("start") or "")[:16]
        end = str(value.get("end") or "")[:16]
        if start and end:
            return f"{start} 到 {end}"
    if kind == "ROLLING":
        return "最近一段时间"
    return "当前报表的时间范围"


def _build_agent():
    """按配置选择 Agent 实现。

    ``agentscope`` 是**真实模型模式**：构造失败就让它失败，不降级 FakeAgent。
    降级下去用户拿到的是规则拼出来的回复，看着像正常结果，
    实际上模型根本没跑 —— 配置漏了却看不出来（契约表 §6.5 的诚实失败要求）。

    ``fake`` 是显式测试模式：用 FakeReportAgent，不碰模型。
    """
    impl = get_settings().agent_impl
    if impl == "agentscope":
        settings = get_settings()
        logger.info(
            "使用 AgentScopeReportAgent（provider=%s model=%s）",
            settings.provider_name,
            settings.active_model,
        )
        try:
            from app.agents.agentscope_report_agent import AgentScopeReportAgent

            return AgentScopeReportAgent()
        except Exception as e:  # noqa: BLE001
            # 异常原文不进日志（#61）：异常对象换成 None —— 调用栈还在，
            # 异常消息没了。只留原因类型。
            logger.exception(
                "AgentScopeReportAgent 初始化失败，真实模型模式不降级 FakeAgent "
                "errorType=%s",
                type(e).__name__,
                exc_info=(type(e), None, e.__traceback__),
            )
            # 原样抛出去：真实模型模式宁可启动失败，也不要装作正常。
            raise
    logger.info("使用 FakeReportAgent")
    return FakeReportAgent()


class AgentService:
    def __init__(self) -> None:
        self._agent = _build_agent()

    def _remember_choice(self, response: AgentResponse) -> AgentResponse:
        if response.turnKind == TURN_KIND_QUERY_ANSWER and not (response.debug or {}).get("queryReturnedToDraft"):
            # 只读咨询轮：原菜单、pendingChoice、待确认修改计划、澄清轮次
            # 一律不动（ADR 0002 §6.1）。咨询不是决定，不能顺手「恢复」
            # 出一个选择锁。
            return response
        if response.state == AgentState.WAITING_USER_CONFIRM:
            # 所有生成路径共用同一确认协议；旧 Agent 的 confirm_draft 不能绕过选项锁。
            response.questions = self._editing_confirm_questions()
        questions = [q for q in (response.questions or []) if q]
        # **受限修改输入步骤**优先于菜单：这一步在一步里要一直有效
        # （说不清 / 技术失败之后还在），不能被同一轮里的澄清菜单顶掉 ——
        # 顶掉就等于普通聊天被放开，而用户还没说完这一步的事。
        choice = next(
            (q for q in questions if q.stepKind == STEP_KIND_EDIT_REQUEST), None,
        ) or next(
            (q for q in questions if q.selectionOnly and q.options), None,
        )
        session_key = current_session_key() or response.conversationId
        if choice is not None:
            # 步骤身份：这一轮菜单 / 步骤的**权威身份**。
            #
            # 同一个步骤在刷新 / 重连之后必须还是同一个 id：前端拿它关联
            # 下一次提交，后端拿它核对。已经带身份的不改（受限步骤在澄清
            # 之后要**沿用**同一个身份，不能每轮换一张）。
            if not choice.stepId:
                choice.stepId = f"step_{uuid.uuid4().hex}"
            if choice.stepVersion is None:
                choice.stepVersion = 1
            if not choice.stepKind:
                choice.stepKind = STEP_KIND_MENU
            # 同一轮里的其它卡片（澄清菜单、粒度选项）也是**这一步**的一部分：
            # 它们带同一个身份，用户答哪张卡都不会变成「另一个步骤的答案」。
            for question in questions:
                if question is choice or question.stepId:
                    continue
                question.stepId = choice.stepId
                question.stepVersion = choice.stepVersion
            # 选择锁存库（不是进程内存）：后端重启后恢复历史会话仍能拿到锁，
            # 不会出现「前端放行自由输入、后端拒收」的前后端不一致。
            #
            # 但**不在这里落库**：这一轮的菜单是「这一轮的待决状态」，它
            # 必须与这一轮的消息、草稿、候选消费**一起成败**。提前写的话，
            # 最终提交事务失败时菜单已经变了 —— 用户看到的是「菜单被清掉
            # / 换掉了，但修改没生效」（契约 0002 §6/§7）。
            # 真正落库在路由层那一笔事务里（``commit_staged_pending_choice``）。
            session_service.stage_pending_choice(
                session_key,
                {
                    "state": response.state.value,
                    "question": choice.model_dump(mode="json"),
                },
            )
        return response

    # ---------- 权威步骤契约（本次新增） ----------

    @staticmethod
    def _new_step_id() -> str:
        """一个新的步骤身份。

        步骤 id 的作用是「区分这一步和上一步」：旧卡片的答案不能被当成
        新菜单的答案，靠的就是它对不上。
        """
        return f"step_{uuid.uuid4().hex}"

    @staticmethod
    def _step_ref_matches(request: AgentRequest, question: AgentQuestion) -> bool:
        """请求带的步骤关联，是不是**这一步**的关联。"""
        if not question.stepId:
            # 权威记录里没有身份（老数据 / 库里没写过）→ 没有可比的东西。
            return False
        if str(request.context.stepId or "") != str(question.stepId):
            return False
        expected = question.stepVersion
        actual = request.context.stepVersion
        if expected is None or actual is None:
            return True
        return int(actual) == int(expected)

    def _step_ref_rejected(
        self, request: AgentRequest, question: AgentQuestion, *,
        code: str, message: str,
    ) -> AgentResponse:
        """步骤关联对不上：**什么都不改**，只把当前的权威入口带回去。

        定义、待确认计划、菜单、工作区 revision、已保存版、撤销游标
        一个都不动 —— 拒绝不是「业务转换」，聊天里可以说一句，但不能
        伪装成已经改了东西。
        """
        return AgentResponse(
            conversationId=request.conversationId,
            state=request.state,
            reply=message,
            designSessionId=request.context.designSessionId,
            questions=[question],
            uiActions=["template_editing"],
            error=AgentError(code=code, message=message),
        )

    def _check_step_ref(
        self, request: AgentRequest, question: AgentQuestion,
    ) -> AgentResponse | None:
        """核对「当前这一步」的权威记录与请求带的关联。

        返回 ``None`` = 放行；返回响应 = 拒绝（**什么都不改**）。

        两种拒绝：

        - **缺关联**：受限步骤一律拒（老客户端 / 直接调接口绕过）；
        - **对不上**：别的卡片、上一版步骤、伪造的关联，一律拒。
        """
        kind = question.stepKind
        if kind == STEP_KIND_EDIT_REQUEST:
            if not request.context.stepId:
                return self._step_ref_rejected(
                    request, question, code=STEP_REF_REQUIRED_CODE,
                    message=(
                        "这一步要在修改要求输入框里提交。"
                        "页面可能已经刷新过，请从当前卡片重新提交。"
                    ),
                )
            if not self._step_ref_matches(request, question):
                return self._step_ref_rejected(
                    request, question, code=STEP_REF_MISMATCH_CODE,
                    message="这一步已经变了，请从当前卡片重新提交修改要求。",
                )
            return None
        if kind == STEP_KIND_MENU and request.context.stepId:
            # 菜单步骤：带了关联就必须对上（旧卡片 / 过期步骤不能当新菜单
            # 的答案）。没带关联的旧客户端照旧放行 —— 菜单本身还有选项
            # 与后续校验兜底，受限步骤那侧才是硬边界。
            if not self._step_ref_matches(request, question):
                return self._step_ref_rejected(
                    request, question, code=STEP_REF_MISMATCH_CODE,
                    message="这个菜单已经换了，请从当前卡片重新选择。",
                )
        return None

    def _current_draft_id(self, session_key: str) -> str | None:
        """当前会话的草稿 id（步骤归属用）。"""
        try:
            snapshot = session_service.load_snapshot(session_key)
        except Exception:  # noqa: BLE001 - 归属信息读不到不该掀翻整轮
            return None
        draft_id = (snapshot or {}).get("draftId")
        return str(draft_id) if draft_id else None

    def _saved_draft_scene(self, session_key: str) -> dict[str, Any] | None:
        """当前会话绑着的草稿，是不是一份**已经保存过**的草稿。

        现场实证（说明书第 20 步c，第 5 次主链 ``mainchain-final6``）：
        第 20 步a 选「同意」把草稿存下来之后，会话状态落到 ``ANALYZING``，
        设计流程随之复位；紧接着用户提「恢复「在线率提醒」规则：……」，这一轮
        本该是**改现有草稿**，却被发到「生成报表」那条链上 —— 模型交了
        「修改方案」，服务端回一张框架阶段的「请对修改方案做出选择」，
        **没有可接受、可撤销的候选**（接受 / 撤回 / 撤销 / 重做一个都没有）。

        根因有两条：

        1. 设计流程复位那一段把 ``request.snapshots`` 清空了 —— 这一轮连
           「当前草稿是什么」都不知道；
        2. 编辑类工具只在 ``USER_EDITING_TEMPLATE`` / ``WAITING_USER_CONFIRM``
           可用（``EDIT_PLAN_STATES``），``ANALYZING`` 下模型根本调不到
           ``submit_edit_plan``，只能交「修改方案」。

        **「已经保存过」是这里的关键判据**：正在生成的那条流程里草稿还没保存
        （``savedRevision`` 为空），不能劫持；保存之后再提修改要求，说的就是
        对这份草稿的修改。

        返回草稿的现场（定义 / 策略 / 版本号），不是已保存草稿时返回 ``None``。
        """
        try:
            snapshot = session_service.load_snapshot(session_key) or {}
        except Exception:  # noqa: BLE001 - 现场读不到就不改节点
            return None
        draft_id = str(snapshot.get("draftId") or "")
        definition = snapshot.get("definition")
        if not draft_id or not isinstance(definition, dict) or not definition:
            return None
        try:
            workspace = draft_workspace.load_draft(draft_id)
        except Exception:  # noqa: BLE001 - 草稿读不到就不改节点
            return None
        if workspace is None or workspace.savedRevision is None:
            # 没保存过 = 还在「生成」那条流程里，不归编辑节点管。
            return None
        return {
            "draftId": draft_id,
            "definition": definition,
            "policy": snapshot.get("policy"),
            "lastReportRun": snapshot.get("lastReportRun"),
            "revision": (definition.get("metadata") or {}).get("revision"),
        }

    def _edit_request_step_question(self, draft_id: str | None = None) -> AgentQuestion:
        """**受限修改输入**这一步的权威菜单对象。

        这一步的语义：用户正在「专用输入」里写修改要求。普通聊天与新任务
        在这一步**锁着**（``lockScope=input_and_menu``），只有这张卡里的
        提交算数 —— 所以它必须带**步骤身份**，后端才认得出「这段文字确实
        来自当前这一步的输入」。
        """
        return AgentQuestion(
            id="template_edit_request",
            prompt="请描述你想怎样修改当前草稿：",
            expects="TEXT",
            # 受限步骤：输入框与发送按钮一起锁住，只有这张卡的专用输入能提交。
            lockScope=LOCK_SCOPE_INPUT_AND_MENU,
            allowsOther=True,
            otherLabel="修改要求",
            otherPlaceholder="直接输入修改要求",
            stepId=self._new_step_id(),
            stepVersion=1,
            stepKind=STEP_KIND_EDIT_REQUEST,
            stepDraftId=draft_id,
            allowedSubmissions=[STEP_SUBMISSION_EDIT_TEXT],
        )

    def _current_edit_step(self, session_key: str) -> AgentQuestion | None:
        """当前这一步是不是**受限修改输入**步骤。

        先看暂存（这一轮刚写的那份），再看库里持久的那份 —— 暂存优先：
        「其他」那条路就是这一轮才把步骤建起来的。
        """
        staged, value = session_service.staged_pending_choice(session_key)
        raw: Any = value if staged else session_service.load_pending_choice(session_key)
        if not isinstance(raw, dict):
            return None
        question = raw.get("question")
        if not isinstance(question, dict):
            return None
        if question.get("stepKind") != STEP_KIND_EDIT_REQUEST:
            return None
        try:
            return AgentQuestion(**question)
        except (TypeError, ValueError):
            return None

    def _edit_request_step_response(
        self, request: AgentRequest, session_key: str, *, reply: str,
    ) -> AgentResponse:
        """进入**受限修改输入**这一步。

        步骤身份（id / 版本 / 归属草稿 / 允许提交什么）随这一轮的菜单
        一起**持久**记在 ``pending_choice`` 里 —— 它是这一步的权威记录。
        前端下一次提交要带上这份关联，后端拿它核对，不靠前端的布尔来源标志。
        """
        step = self._edit_request_step_question(self._current_draft_id(session_key))
        response = AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.USER_EDITING_TEMPLATE,
            reply=reply,
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportPolicyDraft=request.snapshots.reportPolicy,
                reportDefinitionDraft=request.snapshots.reportDefinition,
            ),
            questions=[step],
            uiActions=["template_editing", "ask_template_edit_detail"],
            debug={
                "editingIntent": "UNKNOWN",
                # 点「修改」= 开启**新一轮草稿级**编辑，上一轮的临时卡片
                # 目标到此结束（与既有语义一致）。
                "editingTargetRegionId": None,
            },
        )
        return self._remember_choice(response)

    def _keep_choice_untouched(self, response: AgentResponse) -> AgentResponse:
        """只读查询轮：菜单照原样带回，但**不落库**。

        查询不是决定，不能替用户接受、取消或替换计划，也不能顺手
        「恢复」出一个原本不存在的选择锁（ADR 0002 §6.1：
        「查询回答后：原菜单、pendingChoice、待确认修改计划、澄清轮次全部不变」）。

        业务轮用 ``_remember_choice`` 落库选择锁；查询轮只把菜单放进响应，
        让前端照常渲染，剩下的事等用户真的选一项再说。
        """
        return response

    # ---------- 只读查询轮（工单 #13 / #14） ----------

    @staticmethod
    def _pending_choice_required(
        request: AgentRequest,
        state: AgentState,
        question: AgentQuestion,
    ) -> AgentResponse:
        """待确认期间收到非只读提问的输入：仍然必须从原菜单里选。

        菜单原样带回，草稿和待确认计划都不动。
        说不清是提问还是操作时，给一句针对性的澄清，而不是让用户重述。
        """
        if routing_rules.has_operation_command(request.message):
            reply = (
                "请先从下拉框选择一项再继续操作。"
                "如果只是想问当前对话的情况（草稿、进度、能力），直接问就行。"
            )
        elif question.allowsOther:
            # 这张卡片提供「其他」：没看懂就直接在卡片里写要怎么改。
            reply = (
                "这句我没太明白要怎么改这次修改。"
                "可以在上面这张卡片里直接写要怎么改，或者从下拉框里选一项。"
            )
        else:
            reply = (
                "这句我没太明白：你是想修改这份报表（说清楚改哪一处），"
                "还是想先问当前对话的情况？"
                "原来的选择我给你留着，也可以直接从下拉框选。"
            )
        return AgentResponse(
            conversationId=request.conversationId,
            state=state,
            reply=reply,
            designSessionId=request.context.designSessionId,
            questions=[question],
            uiActions=["selection_required"],
        )

    def _is_readonly_query_turn(
        self,
        request: AgentRequest,
        route: RouteDecision,
        pending_guard: tuple[AgentState, AgentQuestion] | None,
    ) -> bool:
        """本轮是不是只读查询（查事实、只回答，不推进业务）。"""
        if request.message == ADVANCE_MESSAGE:
            # 内部控制消息，永远不是用户提问。
            return False
        if route.userIntent is UserIntent.ASK_QUESTION:
            return True
        if route.userIntent is UserIntent.ISSUE_FEEDBACK:
            # 问题反馈与咨询走同一套只读事实查证与回答契约
            # （规格第 52 条）：只解释与建议，不改定义、不产生待接受计划。
            return True
        if pending_guard is not None:
            # 待确认入口：模型没能给出可判定意图时，只有**明确的只读提问**
            # 才进查询链路；其它输入（操作指令、填选项、含糊话）仍然被拒，
            # 不能绕过菜单确认约束。
            return route.userIntent is UserIntent.UNKNOWN and (
                routing_rules.is_readonly_question(request.message)
            )
        if (
            request.state is AgentState.USER_EDITING_TEMPLATE
            and request.snapshots.reportDefinition is not None
        ):
            # 编辑态跳过了通用路由（避免把模糊编辑误判成闲聊），
            # 这里用规则层的只读提问判定兜底。
            return routing_rules.is_readonly_question(request.message)
        return False

    async def _handle_readonly_query(
        self,
        request: AgentRequest,
        route: RouteDecision,
        pending_guard: tuple[AgentState, AgentQuestion] | None,
    ) -> AgentResponse:
        """只读查询轮：查事实、回答，本轮不推进业务。"""
        request.queryMode = True
        handle = getattr(self._agent, "ahandle", None)
        try:
            if handle is not None:
                response = await handle(request)
            else:
                response = self._agent.handle(request)
        except Exception as exc:  # noqa: BLE001
            # 异常原文不进日志（#61）：留栈不留原文。
            logger.exception(
                "[agent.chat] step=readonly_query_failed conversationId=%s errorType=%s",
                request.conversationId,
                type(exc).__name__,
                exc_info=(type(exc), None, exc.__traceback__),
            )
            response = self._query_failure_response(request)
        response.debug = {
            **(response.debug or {}),
            "contextEngineStage": route.engineStage or "unknown",
            "contextEngineIntent": route.userIntent.value,
            "contextEngineReason": route.reason,
        }
        return self._keep_choice_untouched(
            self._normalize_query_answer(request, response, pending_guard)
        )

    def _normalize_query_answer(
        self,
        request: AgentRequest,
        response: AgentResponse,
        pending_guard: tuple[AgentState, AgentQuestion] | None,
    ) -> AgentResponse:
        """把查询轮收敛成「不推进业务」的契约。

        这里做的是**服务端强制**，不依赖模型自觉，也不只靠 Prompt：
            - 状态回到本轮进入时的状态；
            - 业务对象用服务端可信记录，不回写请求快照；
            - 原待确认菜单保留，不出现无关生成选项；
            - 不发起任何执行类工具请求。
        """
        response.state = request.state
        response.turnKind = TURN_KIND_QUERY_ANSWER
        response.toolRequests = []
        response.uiActions = ["query_answer"]

        facts = session_fact_service.load(
            session_id=current_session_key() or request.conversationId,
            project_id=request.context.projectId,
            subject_ref=request.context.subjectRef,
            subject_id=request.context.subjectId,
            request_has_draft=request.snapshots.reportDefinition is not None,
        )
        response.domainObjects = AgentResponseDomainObjects(
            reportDefinitionDraft=(
                facts.definition or request.snapshots.reportDefinition
            ),
            reportPolicyDraft=facts.policy or request.snapshots.reportPolicy,
        )
        model_questions = [q for q in (response.questions or []) if q]
        response.questions = self._preserved_menu(request, pending_guard)
        if not response.questions:
            # 查询轮**不丢弃**模型这一轮给出的澄清菜单。
            #
            # 原来只有「原来就有的」菜单会被带回：模型刚生成的那张澄清卡
            # 被整包丢掉，用户看到的是「有回复、没 Dropdown、输入又锁着」
            # —— 正文里的编号问题不等于可点击的 Dropdown（反馈 F02-01）。
            #
            # 模型给的菜单优先于兜底菜单：它知道该问什么、该给哪几个目标。
            model_menu = self._model_menu(model_questions)
            if model_menu is not None:
                response.questions = [model_menu]
                self._stage_actionable_menu(request, response, model_menu)
        response.debug = {
            **(response.debug or {}),
            "queryMode": True,
            "factStatus": facts.status.value,
        }
        query_step = next((q for q in response.questions if q.stepKind == STEP_KIND_EDIT_REQUEST), None)
        if (
            request.state == AgentState.USER_EDITING_TEMPLATE
            and query_step is not None
            and response.domainObjects.reportDefinitionDraft is not None
            and response.error is None
            and not response.debug.get("needsClarification")
            and response.debug.get("queryOutcome") not in {"clarification", "technical_failure"}
            and re.search(r"位置|尺寸|样式|属性", request.message)
            and session_service.load_pending_plan(current_session_key() or request.conversationId) is None
        ):
            # A completed property lookup is not an unfinished edit request.
            response.questions = self._editing_confirm_questions()
            response.debug.update(queryReturnedToDraft=True, editingTargetRegionId=None)
            request.collectedInfo.pop("pendingEditRequest", None)
            request.collectedInfo.pop("pendingEditTimeAnchor", None)
            self._remember_choice(response)
        self._ensure_recorded_stage_disclosure(request, response, facts)
        return response

    @staticmethod
    def _ensure_recorded_stage_disclosure(
        request: AgentRequest,
        response: AgentResponse,
        facts: SessionFacts,
    ) -> None:
        """只读答案的边界校正：不说假话，也不漏掉必须说的边界。

        工单 #03：「回答明确是已记录状态，不冒充实时任务监控」；
        父规格 #12：「数据可能不是实时的，应以用户可理解的方式说明」。

        这条要求不能只靠模型自觉：模型可能把边界写进 ``limitations``
        （结构化字段，页面不渲染），也可能干脆没写。这里由服务端用
        **共用层的口径**处理：

            - 编了实时进度（百分比 / 正在跑）：任何查询回答都不能把假数字
              给用户，也不能靠再补一句否认来抵消 —— 两句话会打架；
              问进度时用服务端事实换掉整句回答，其它问题走安全兜底；
            - 问进度时：答案没同时说清「已记录」与「不是实时」，补上共用层
              的口径句；澄清轮与技术失败轮不补（那不是进度回答）；
            - 问草稿、问能力不补这条边界（口径不能加错地方）。
        """
        reply = response.reply or ""
        if claims_live_progress(reply):
            response.reply = (
                recorded_stage_fallback(facts)
                if routing_rules.is_progress_question(request.message)
                else QUERY_UNSAFE_ANSWER
            )
            return
        if not routing_rules.is_progress_question(request.message):
            return
        outcome = (response.debug or {}).get("queryOutcome")
        if outcome in {"clarification", "technical_failure"}:
            return
        if recorded_stage_disclosed(reply):
            return
        response.reply = (
            f"{reply.strip()}\n{RECORDED_STAGE_DISCLOSURE}"
        ).strip()

    def _preserved_menu(
        self,
        request: AgentRequest,
        pending_guard: tuple[AgentState, AgentQuestion] | None,
    ) -> list[AgentQuestion]:
        """查询回答之后仍然要能用的原业务菜单。

        只有**原来就有**的菜单才带回。库里没有就不给：
        ADR 0002 §4.2「questions = 原有待确认菜单；没有菜单时为空」，
        规格「查询前后保持…待确认选项…不变」。

        凭空造一个 template_edit_confirm 出来，前端会把它渲染成可点的
        确认按钮，但服务端并没有这把锁 —— 用户点了会落空，
        而且 pendingChoice 也被查询轮改掉了。
        """
        if pending_guard is not None:
            return [pending_guard[1]]
        raw = session_service.load_pending_choice(
            current_session_key() or request.conversationId
        )
        if isinstance(raw, dict):
            try:
                AgentState(raw["state"])
                question = _question_from_pending(raw["question"])
                # 反序列化失败（字段变了 / 旧记录）时**不给**半张卡：
                # ``[None]`` 会让前端拿到一个空壳，待决步骤等于凭空消失。
                return [question] if question is not None else []
            except (KeyError, TypeError, ValueError):
                # 待确认菜单的原文（题干 / 选项）可能带用户原话与模型文本，
                # 整包不进日志（#61 AC#1）：只留容器类型这个派生信息。
                logger.warning(
                    "[agent.chat] step=pending_choice_invalid conversationId=%s rawType=%s",
                    request.conversationId,
                    type(raw).__name__,
                )
        return []

    @staticmethod
    def _query_failure_response(request: AgentRequest) -> AgentResponse:
        """查询失败：如实说失败，不降级成「请补充生成条件」的引导。"""
        message = (
            "这次查询没有完成，暂时无法确认当前对话的情况。"
            "草稿和待确认操作都没有变化，可以稍后再问一次。"
        )
        return AgentResponse(
            conversationId=request.conversationId,
            state=request.state,
            reply=message,
            designSessionId=request.context.designSessionId,
            error=AgentError(code="QUERY_UNAVAILABLE", message=message),
            debug={"queryMode": True, "queryOutcome": "technical_failure"},
        )

    async def chat(
        self, request: AgentRequest, emit: EmitEvent | None = None
    ) -> AgentResponse:
        """本轮对话入口。

        **追踪订阅在这里建立** —— 覆盖**所有**分支：

        * 普通编辑轮；
        * **同一修改事项的补充 / 纠正**（这条路径早于业务 Agent 的
          包装调用，原来绕过了订阅，逐轮摘要推不出去）；
        * 接受路径（不走模型，只走既有事务）。

        订阅者是**请求作用域**的（ContextVar）：并行请求各自一份，
        不会串线。逐轮摘要与最终摘要**同一份数据**
        （同一个 ``build_round_summaries``），不存在第二个来源。
        """
        trace_tasks: list[asyncio.Task] = []

        def _on_trace_round(payload: dict[str, Any]) -> None:
            """把「ReAct 第 N 轮」转成 SSE 事件（不打断主流程）。"""
            if emit is None:
                return
            round_summary = payload.get("round")
            if not isinstance(round_summary, dict):
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            data = dict(round_summary)
            # 五步工作摘要随轮次一起推（验收 07-手动验收v1）：流式阶段
            # 默认摘要区就能随轮更新，final 再收口一次。
            steps = payload.get("workflowSteps")
            if steps is not None:
                data["workflowSteps"] = steps
            trace_tasks.append(
                loop.create_task(_emit(emit, "trace_round", data))
            )

        unsubscribe_trace = edit_trace_service.subscribe(_on_trace_round)
        try:
            # 本次用户要求的**脱敏**摘要与来源：排障时第一眼要知道
            # 「这一轮到底是被要求做什么」。只记长度受控的摘要，
            # 不落盘原话全文。
            edit_trace_service.record(
                edit_trace_service.STAGE_AGENT_REPLY,
                name="request_source",
                replyIndex=0,
                params={
                    "state": request.state.value,
                    "messageId": str(request.messageId or ""),
                    "conversationId": str(request.conversationId or ""),
                    "queryMode": bool(getattr(request, "queryMode", False)),
                },
                result={
                    "requestSummary": edit_trace_service.redact(
                        str(request.message or ""), limit=200
                    ),
                    "requestChars": len(request.message or ""),
                },
            )
            response = await self._chat_inner(request, emit=emit)
            # **统一出口**（反馈 F02-01）：普通响应与流式响应唯一共同经过的
            # 出口。每一轮用户可见回复结束，都要有一张当前状态允许、
            # 实际可执行的 Dropdown —— 不能再出现「有回复、没有 Dropdown、
            # 输入又锁着」的死路。
            response = self._ensure_actionable_menu(request, response)
        finally:
            # 本轮结束：退订，并把还没发出去的逐轮事件**发完** ——
            # 不让「最后几轮」比 final 先到或干脆丢掉。
            unsubscribe_trace()
            if trace_tasks:
                await asyncio.gather(*trace_tasks, return_exceptions=True)
        # 失败 notice 也**保留本次 Trace**：排查时不能因为这一轮
        # 没成功就看不到它到底做了什么。
        return self._attach_trace_debug(response)

    @staticmethod
    def _attach_trace_debug(response: AgentResponse) -> AgentResponse:
        """给响应挂上本轮追踪标识与摘要（**成功轮与失败轮都挂**）。"""
        summary = edit_trace_service.trace_summary()
        trace_id = str(summary.get("traceId") or "")
        if not trace_id:
            return response
        debug = dict(response.debug or {})
        debug.setdefault("traceId", trace_id)
        debug.setdefault("traceSummary", summary)
        response.debug = debug
        return response

    # ---------- 统一出口：每轮结束都有可执行的 Dropdown ----------

    def _ensure_actionable_menu(
        self, request: AgentRequest, response: AgentResponse
    ) -> AgentResponse:
        """**统一出口**：每轮用户可见回复结束，都有一张可执行的 Dropdown。

        为什么落在这一层：``chat()`` 是普通响应（``/api/agent/chat``）与
        流式响应（``/api/agent/chat/stream``）**唯一**共同经过的出口。
        在更靠里的分支上补菜单只能覆盖其中一条路；模型漏菜单、只读查询轮、
        预执行失败轮、流式与普通响应的差异都会从缝里漏出去 —— 用户看到的
        就是「有回复、没有 Dropdown、输入又锁着」的死路（反馈 F02-01）。

        四条底线：

        1. **已经有可执行菜单** → 原样返回。模型给的澄清菜单比兜底菜单准，
           不换掉它。
        2. **有待接受候选** → 候选卡本身就是那张菜单（接受修改 / 继续调整 /
           取消），不另加一张：两张「请选择」会让用户不知道该点哪张。
        3. **补出来的菜单必须服务端真的能执行**：选项值命中既有分支，
           并与本轮消息、草稿**同事务**落库（``stage_pending_choice``）。
           凭空造一张服务端不接的卡，用户点了会落空 —— 那比没有菜单更糟。
        4. **明确说「不再阻塞、请自由输入」的轮次不补菜单**（见
           :meth:`_is_free_text_continuation`）。那几轮本来就该让用户打字，
           补一张会锁住输入，反而把「别问了，你继续说」变成「先选一个」。
           这几轮**不锁输入**（不落 pendingChoice），所以它们不是死路。
        """
        questions = [q for q in (response.questions or []) if q]
        if any(self._is_actionable_question(q) for q in questions):
            return response
        domain = getattr(response, "domainObjects", None)
        if getattr(domain, "pendingEditPlan", None):
            return response
        if self._is_free_text_continuation(response):
            return response
        # 4) **输入锁着、屏上却没有菜单** → 把**当前待决的那张**带回来。
        #
        #    它本来就是权威菜单（服务端 ``pending_choice`` 里那一份），带回来
        #    只是让屏幕与锁重新对上 —— pendingChoice **一个字节都不动**
        #    （ADR 0002 §6.1：查询回答后原菜单与 pendingChoice 全部不变）。
        #    这正是反馈 F02-01 的现场：「回复出来后 Dropdown 又没有了；
        #    自由输入仍被锁定」。
        session_key = current_session_key() or request.conversationId
        staged, staged_choice = session_service.staged_pending_choice(session_key)
        pending_raw = (
            staged_choice if staged else session_service.load_pending_choice(session_key)
        )
        if pending_raw:
            question = _question_from_pending(pending_raw.get("question") or {})
            if question is not None and self._is_actionable_question(question):
                response.questions = [question]
                return response
        menu = self._next_step_menu(request, response)
        if menu is None:
            return response
        response.questions = [menu]
        self._stage_actionable_menu(request, response, menu)
        return response

    @staticmethod
    def _is_free_text_continuation(response: AgentResponse) -> bool:
        """这一轮是不是**明说「不再追问，请直接打字」**的轮次。

        有两类：

        - ``template_edit_clarification_limit``：同一件事追问额度用尽，
          回复里已经列了三条自由输入的替代走法（:data:`DELEGATION_ALTERNATIVES`）；
        - ``delegated_assumption``：用户说「你自己决定 / 别问了」之后，
          同样把假设写在明面上、列出自由输入的替代走法。

        这两类轮次契约上就是「**不阻塞**」：``questions`` 故意是空的、
        不落 pendingChoice → 输入是自由的。补一张 Dropdown 只会把
        「你继续说」变成「先点一个」，与契约相反（契约表 §7.4 追问额度、
        §8 不变量 8「宁可少说，不许说假话」）。
        """
        actions = set(response.uiActions or [])
        return bool(
            actions & {"template_edit_clarification_limit", "delegated_assumption"}
        )

    @staticmethod
    def _is_actionable_question(question: AgentQuestion) -> bool:
        """这张卡是不是**用户现在就能用**的入口。

        三种都算：

        - **有选项** → 可点的 Dropdown；
        - **带步骤身份** → 受限修改输入那一步（``stepKind="edit_request"``），
          它在页面上是卡片里的**专用输入**，没有选项，但同样是一个能走通的
          入口（漏判它会把这一步顶掉 —— 用户就既没有下拉框、也没有输入框）；
        - **纯文字题**（``expects=TEXT``）→ 「直接填写」那一步。
        """
        if question.options:
            return True
        if question.stepKind:
            return True
        if question.allowsOther:
            return True
        return str(question.expects or "").strip().upper() == "TEXT"

    @staticmethod
    def _model_menu(questions: list[AgentQuestion]) -> AgentQuestion | None:
        """模型这一轮给出的**可执行**菜单。

        优先带选项的那张（可点的 Dropdown）；没有带选项的，就取受限输入
        那一步（卡片里的专用输入）。两种都是用户能走通的入口。

        优先带步骤身份的那张 —— 同一轮里的澄清菜单与专用输入卡常共用同一个
        ``stepId``，它们是**同一步**的两张卡。
        """
        usable = [q for q in questions if AgentService._is_actionable_question(q)]
        if not usable:
            return None
        with_options = [q for q in usable if q.options]
        pool = with_options or usable
        return next((q for q in pool if q.stepId), pool[0])

    def _next_step_menu(
        self, request: AgentRequest, response: AgentResponse
    ) -> AgentQuestion | None:
        """当前状态**允许**的下一步菜单（没有就诚实不给）。

        只给服务端真的会执行的那一张：

        - READY → 「继续修改 / 发布 / 导出 PDF」。
        - 编辑态 / 待确认态（20261123 重构 05 §1）→ **不再补**「同意 / 修改 /
          重新开始」菜单：草稿出来就能直接聊，修改要求从输入框直接提；
          待确认候选自带确认卡。补一张旧下拉只会把「直接打字」变成
          「先选一个」。
        """
        if request.snapshots.reportDefinition is None:
            return None
        state = response.state
        if state == AgentState.READY:
            return self._ready_questions()[0]
        return None

    @staticmethod
    def _stage_actionable_menu(
        request: AgentRequest, response: AgentResponse, menu: AgentQuestion
    ) -> None:
        """把兜底菜单落成**权威步骤**（与本轮同事务）。

        不落库的话前端画出来的那张卡点了会落空 —— 服务端并没有这把锁，
        用户按一次没反应，再按一次还是没反应。落库走
        ``stage_pending_choice``：真正写库发生在路由层那一笔事务里，
        与本轮消息、草稿、候选消费一起成败（契约 0002 §6/§7）。

        **不覆盖已有菜单**：已经有权威菜单时本方法不会被调用（见
        :meth:`_ensure_actionable_menu` 的第 1 条底线）。

        与 ADR 0002 §6.1「查询回答后 pendingChoice 不变」的关系：
        §6.1 保护的是**不要替用户做决定**（不要顺手接受 / 取消 / 替换已有
        的待确认项）。这里**不碰**已有的待确认项 —— 有菜单时压根不会走到
        本方法；只有「本来一张菜单都没有」的轮次才会补一张**下一步**菜单。
        那张菜单不是决定，是「你现在可以做什么」的入口；选哪一项仍然是
        用户的事。
        """
        if not menu.stepId:
            menu.stepId = f"step_{uuid.uuid4().hex}"
        if menu.stepVersion is None:
            menu.stepVersion = 1
        if not menu.stepKind:
            menu.stepKind = STEP_KIND_MENU
        session_key = current_session_key() or request.conversationId
        session_service.stage_pending_choice(
            session_key,
            {
                "state": response.state.value,
                "question": menu.model_dump(mode="json"),
            },
        )

    async def _chat_inner(
        self,
        request: AgentRequest,
        emit: EmitEvent | None = None,
    ) -> AgentResponse:
        """本轮对话的**实际实现**（订阅与收尾在 :meth:`chat` 里）。"""
        total_started = perf_counter()
        log_timeline_step("service_start")
        await _emit(
            emit,
            "stage",
            {"stage": "service_start", "state": request.state.value},
        )
        logger.info(
            "[agent.chat] step=service_start conversationId=%s state=%s impl=%s",
            request.conversationId,
            request.state.value,
            self._agent.__class__.__name__,
        )

        # 协议版本检查
        if request.agentProtocolVersion != AGENT_PROTOCOL_VERSION:
            logger.warning(
                "[agent.chat] step=protocol_version_invalid conversationId=%s expected=%s actual=%s",
                request.conversationId,
                AGENT_PROTOCOL_VERSION,
                request.agentProtocolVersion,
            )
            return self._protocol_error(
                request,
                code="INVALID_REQUEST",
                message=(
                    f"agentProtocolVersion 必须是 {AGENT_PROTOCOL_VERSION}，"
                    f"当前是 {request.agentProtocolVersion}"
                ),
            )

        session_key = bind_session_key(request)
        design_state = report_design_service.load_state(request)
        # 顶部「重新生成」（20261123 重构 05 §1）：按钮明确带 RESTART 动作，
        # 服务端复位到 PLAN_NEEDED —— 作废候选/排队/旧菜单，保留旧草稿与
        # 历史。复位在候选/步骤核对之前：它本来就是要清掉这些现场。
        if (
            design_state is not None
            and (request.context.designAction or "").strip().upper()
            == DESIGN_ACTION_RESTART
        ):
            return report_design_service.restart_design(request, state=design_state)
        if design_state is not None:
            record = session_service.repository.get_session(session_key)
            snapshot = (record.snapshot if record else None) or {}
            scope = snapshot.get("scope") or {}
            if any(scope.get(key) not in (None, getattr(request.context, key))
                   for key in ("projectId", "subjectRef", "subjectId")):
                response = self._protocol_error(request, code="SESSION_SCOPE_MISMATCH",
                                                message="请求范围与当前会话不一致，未执行操作。")
                response.state = AgentState(record.state) if record else request.state
                # Read-only refusal must not write the mismatched scope into the session.
                response.turnKind = TURN_KIND_QUERY_ANSWER
                return response
            if design_state.get("designPhase") == DESIGN_PHASE_DRAFT_READY:
                request.state = AgentState(record.state) if record else request.state
                request.snapshots = AgentRequestSnapshots(
                    reportDefinition=ReportDefinitionDraft(**snapshot["definition"]) if snapshot.get("definition") else None,
                    reportPolicy=ReportPolicyDraft(**snapshot["policy"]) if snapshot.get("policy") else None,
                    lastReportRun=snapshot.get("lastReportRun"),
                )
                request.context.reportDefinitionId = record.reportDefinitionId if record else None
                request.context.baseDefinitionRevision = (
                    (snapshot.get("definition") or {}).get("metadata", {}).get("revision")
                )
                if (request.context.designAction or "").strip().upper() == DESIGN_ACTION_CONFIRM_PLAN:
                    # 重复点「确认方案」：仍然从**「确认方案」入口**发起，
                    # 走既有确认路径复用同一份草稿（幂等），不产生第二份。
                    #
                    # 只有带 designAction 的请求能走到这里；自由输入没有
                    # designAction，仍由下面的待确认菜单挡住。
                    if request.message.strip() and not is_pure_confirmation(request.message):
                        return self._protocol_error(request, code="PLAN_ALREADY_CONFIRMED",
                                                    message="方案已经确认成草稿，请从当前草稿的下一步操作继续。")
                    return report_design_service.confirm_plan(request, state=design_state)
                if (request.context.designAction or "").strip().upper() == DESIGN_ACTION_CONFIRM_TEMPLATE:
                    if request.message.strip() and not is_pure_confirmation(request.message):
                        return self._protocol_error(request, code="TEMPLATE_ALREADY_CONFIRMED",
                                                    message="模板已确认，请从当前草稿的修改入口继续。")
                    return report_design_service.confirm_template(request, state=design_state)
            else:
                # Template confirmation never accepts executable client snapshots.
                request.snapshots = AgentRequestSnapshots()
                if request.message == ADVANCE_MESSAGE:
                    return report_design_service.keep_state_response(request, design_state)
        # ---------- 第三批：已保存草稿上的「改现有草稿」 ----------
        #
        # 见 ``_saved_draft_scene`` 的现场说明：草稿**保存之后**用户再提修改
        # 要求，这一轮必须按**模板编辑**节点处理。
        #
        # 这里先把草稿的现场装回请求 —— 上面那段「模板已确认」的分支把
        # ``request.snapshots`` 清空了，不装回来，这一轮连「当前草稿是什么」
        # 都不知道（模型只能凭会话里的话猜）。
        #
        # **只填客户端没带回来的那份**：客户端带了就以客户端的为准。
        saved_draft_scene = self._saved_draft_scene(session_key)
        if saved_draft_scene is not None and request.snapshots.reportDefinition is None:
            scene_definition = saved_draft_scene.get("definition") or {}
            scene_policy = saved_draft_scene.get("policy")
            try:
                report_definition = ReportDefinitionDraft(**scene_definition)
            except Exception:  # noqa: BLE001 - 定义装不回来就不装
                report_definition = None
                logger.warning(
                    "[agent.chat] step=saved_draft_definition_invalid sessionId=%s",
                    session_key,
                )
            try:
                report_policy = (
                    ReportPolicyDraft(**scene_policy)
                    if isinstance(scene_policy, dict) and scene_policy
                    else None
                )
            except Exception:  # noqa: BLE001 - 策略装不回来不影响定义
                report_policy = None
            if report_definition is not None:
                request.snapshots = AgentRequestSnapshots(
                    reportDefinition=report_definition,
                    reportPolicy=report_policy,
                    lastReportRun=saved_draft_scene.get("lastReportRun"),
                )
                request.context.reportDefinitionId = saved_draft_scene.get("draftId")
                request.context.baseDefinitionRevision = saved_draft_scene.get("revision")
        # ---------- 统一读取草稿（验收：版本与候选确认共用链路）----------
        #
        # 会话**绑定草稿**时，本轮执行的「当前草稿」以**工作区的一次一致性
        # 读取**为准：draftId、当前编辑版本、当前生效的原始定义同源 ——
        # 定位、规则解析、工具查询、试做、候选登记全用这一份。客户端带回
        # 的快照与会话快照都可能带着**另一个口径**的版本号（页面展示戳
        # metadata.revision vs 工作区编辑版本），混着比会把同一份草稿
        # 误判成「变了」（实测 trace_da494a1de54043cd：候选带 1、试做读 0）。
        #
        # 绑定但读不到 → 明确失败，**不**拿旧快照继续写。
        from app.services.edit_item_service import (
            DraftReadError,
            read_bound_draft,
        )

        try:
            bound = read_bound_draft(session_key)
        except DraftReadError as exc:
            return self._edit_notice(
                request,
                f"{exc}本轮修改没有执行。",
                code=DraftReadError.code,
            )
        if bound is not None:
            request.snapshots = AgentRequestSnapshots(
                reportDefinition=bound.definition,
                reportPolicy=request.snapshots.reportPolicy,
                lastReportRun=request.snapshots.lastReportRun,
            )
            # **版本口径统一**：baseDefinitionRevision 从这里开始就是
            # 工作区编辑版本（并发检查用它），不再是快照里的展示戳。
            request.context.baseDefinitionRevision = bound.revision
        # 恢复上一轮路由层收集到的槽位：本轮路由在它基础上继续补全，
        # 不会重新问用户已经答过的问题。
        loaded_collected = session_service.load_collected_info(session_key)
        # resolvedInputs / systemDefaults 是上一轮路由算出来的派生结果，
        # 下一轮要重算，不能当作「用户说过的槽位」继承。
        for reserved in ("resolvedInputs", "systemDefaults"):
            loaded_collected.pop(reserved, None)
        request.collectedInfo = loaded_collected
        pending_raw = session_service.load_pending_choice(session_key)
        pending = None
        if pending_raw:
            try:
                pending_state = AgentState(pending_raw["state"])
                pending_question = _question_from_pending(pending_raw["question"])
                # 旧「请选择下一步操作」菜单在草稿就绪会话上已经作废
                # （20261123 重构 05 §1：统一编辑状态）。恢复仍卡在旧下拉的
                # 可编辑草稿时，清掉这把旧锁 —— 有效的修改确认卡按原候选恢复。
                if (
                    pending_question is not None
                    and pending_question.id == LOCKED_INPUT_MENU_QUESTION_ID
                    and (session_service.load_snapshot(session_key) or {}).get("designPhase")
                    == DESIGN_PHASE_DRAFT_READY
                ):
                    try:
                        session_service.save_pending_choice(session_key, None)
                    except Exception:  # noqa: BLE001 — 清锁尽力而为
                        pass
                    pending_question = None
                if pending_question is not None:
                    pending = (pending_state, pending_question)
            except (KeyError, ValueError):
                # 待确认菜单的原文（题干 / 选项）可能带用户原话与模型文本，
                # 整包不进日志（#61 AC#1）：只留容器类型这个派生信息。
                logger.warning(
                    "[agent.chat] step=pending_choice_invalid conversationId=%s rawType=%s",
                    request.conversationId,
                    type(pending_raw).__name__,
                )
                # 清这张已经损坏的菜单：**尽力而为**。这里没有要掩盖的
                # 原始错误（不是在处理别的失败），清不掉不该掀翻整轮 ——
                # 它只影响「下一次还能不能从菜单里选」。
                try:
                    session_service.save_pending_choice(session_key, None)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[agent.chat] 清损坏菜单失败 conversationId=%s errorType=%s",
                        request.conversationId,
                        type(exc).__name__,
                        exc_info=(type(exc), None, exc.__traceback__),
                    )
        pending_plan = session_service.load_pending_plan(session_key)
        if pending_plan:
            # 待决计划比旧的其他选择锁更权威；确认不能被迟到的题目覆盖。
            #
            # 用**库里那一份**菜单（它带步骤身份），不要重新造一份：
            # 重新造的那份没有 stepId，前端无从关联、后端无从核对，
            # 「旧卡片的答案不能当新菜单的答案」这条就落空了。
            pending_question = None
            if pending is not None and pending[1].id == EDIT_CHOICE_ID:
                pending_question = pending[1]
            else:
                pending_question = self._pending_edit_question(
                    placeholder=self._pending_plan_appends_metrics(pending_plan)
                )
            pending = (AgentState.USER_EDITING_TEMPLATE, pending_question)
        if (
            pending is not None
            and pending_plan is None
            and pending[1].id == EDIT_CHOICE_ID
        ):
            # **残留的不一致现场**：确认卡菜单在、候选计划已经不在了
            # （被清掉 / 被别的执行替换）。按**无待决**处理 —— 新的修改
            # 走正常编辑流程；选择锁**原样保留**（只读轮不改状态，
            # 契约 test_readonly_query_contract），下面的候选分支不会再
            # 对空计划取字段。
            pending = None

        # ---------- 排队要求的处理标记（20261123 重构）----------
        self._consume_queued_request(request, session_key)
        if request.collectedInfo.pop("_queueResendOnly", None):
            # 同一排队请求的重发：原样返回上次处理摘要（幂等，验收 R03）。
            return self._edit_notice(
                request,
                str(request.collectedInfo.get("_queueResend") or "这条排队修改已经处理过了。"),
                ui_actions=["template_editing", "queue_resend_acknowledged"],
            )

        # ---------- 确认卡上的两行纠正（20261123 重构 05 §修改确认卡）----------
        correction_target = str(getattr(request.context, "correctionTarget", "") or "").strip()
        correction_change = str(getattr(request.context, "correctionChange", "") or "").strip()
        if pending_plan is None and bool(getattr(request.context, "cardAsk", False)):
            # 过期卡的提问：候选已经不在待确认状态 —— 不回答、不改任何东西。
            return self._edit_notice(
                request,
                "这张修改卡已经不在待确认状态（已确认、取消或被替换），"
                "提问不生效。请看页面上最新的状态。",
                code="EDIT_PLAN_NOT_CURRENT",
            )
        if pending_plan is not None and (correction_target or correction_change):
            # **卡身份先核对**（验收 R05）：纠正必须对着当前那张卡；
            # 旧卡的纠正不改当前候选（旧卡自己已失效）。
            submitted_plan_id = str(getattr(request.context, "pendingPlanId", "") or "").strip()
            if submitted_plan_id and submitted_plan_id != pending_plan.planId:
                return self._edit_notice(
                    request,
                    "这张卡对应的修改已经不是当前待确认的那份（旧卡操作不生效），"
                    "草稿没有变化。请看页面上最新的确认卡。",
                    code="EDIT_PLAN_NOT_CURRENT",
                )
            return await self._handle_candidate_correction(
                request, session_key, pending_plan,
                correction_target=correction_target,
                correction_change=correction_change,
            )

        # ---------- 权威步骤核对（本次新增） ----------
        #
        # 「当前这一步」由服务端说了算（``pending_choice`` 里那一份）。
        # 前端请求要带**步骤关联**，后端拿它核对 —— 不是相信前端的布尔来源
        # 标志（``fromChoice`` / ``fromOther`` / ``fromInline`` 只是本地
        # 参数，HTTP 请求里根本没有，校验不了）。
        #
        # 拒绝时**什么都不改**：定义、待确认计划、菜单、工作区 revision、
        # 已保存版、撤销游标一个都不动。
        if pending is not None:
            refusal = self._check_step_ref(request, pending[1])
            if refusal is not None:
                return refusal

        # 待确认入口（工单 #14）：
        #
        #   - 选项值 -> 走原来的确认流程，一行不改；
        #   - 其它自由输入 -> 先不拒绝，交给路由判定这是不是**只读提问**。
        #     是只读提问就放行进查询链路，问完原菜单和待确认计划照旧；
        #     不是只读提问，仍然按原来的「必须从菜单里选」拒绝。
        #
        # pending_guard 非空时，本轮**不允许**触发任何执行动作
        # （接受修改 / 确认报表 / 保存 / 校验 / 预览 / 生成草稿）。
        pending_guard: tuple[AgentState, AgentQuestion] | None = None
        if pending:
            pending_state, question = pending
            if question.id == EDIT_CHOICE_ID:
                request.message = {"继续调整": EDIT_ADJUST, "取消": EDIT_CANCEL}.get(
                    request.message, request.message
                )
            if question.id == "template_edit_confirm" and request.message == EDIT_ACCEPT:
                return self._remember_choice(self._edit_notice(
                    request, "当前没有待确认的修改计划，草稿没有重复修改；请选择下一步操作。",
                    questions=[question], ui_actions=["template_editing"],
                ))
            if (
                question.id == "template_edit_confirm"
                and question.allowsOther
                and request.state == pending_state
                and request.message.strip()
                and request.message not in EDIT_COMMAND_VALUES
                and request.message not in {EDIT_ACCEPT, EDIT_CANCEL, "取消", "继续调整"}
                and not routing_rules.is_readonly_question(request.message)
            ):
                # NEXT_ACTION 的「其他」进入编辑，不代表同意或保存草稿。
                #
                # **先走规则**：用户在「其他」里写的是一句**完整的修改要求**
                # （用户原话：「把『昨日能耗总览』的文字调大，右对齐，圆角调小一点」）。
                # 规则能确定就直接出候选 —— 与「普通聊天里发同一句话」**同一条路**，
                # 同一句话必须得到同一个候选，不能因为入口不同就退化成追问。
                #
                # 规则认不出来（「改一下」这种只说了意图、没说怎么改的），
                # 才进入**受限修改输入**这一步：步骤身份持久记在
                # ``pending_choice`` 里（这一轮的文字就是这一步的提交）。
                # 说不清 / 技术失败时这一步原样留着，普通聊天继续锁着。
                rule_edit = await self._try_handle_template_edit(request)
                if rule_edit is not None:
                    return self._remember_choice(
                        self._finalize_template_edit(request, rule_edit)
                    )
                step = self._edit_request_step_question(
                    self._current_draft_id(session_key)
                )
                session_service.stage_pending_choice(
                    session_key,
                    {
                        "state": pending_state.value,
                        "question": step.model_dump(mode="json"),
                    },
                )
                pending = None
            elif question.stepKind == STEP_KIND_EDIT_REQUEST:
                # 受限修改输入：这一轮的文字就是**这一步**的提交
                # （步骤关联已在上面对过）。
                #
                # 步骤**不消费**：候选产生后由候选菜单接管；说不清 / 技术
                # 失败时步骤原样留着（同一张专用输入里还能补充）。
                pending = None
        if pending:
            pending_state, question = pending
            allowed_values = {option.value for option in question.options} | (
                {"重新开始"} if question.allowRestart else set()
            )
            # 「其他」：用户在**这张卡片里**写的自由文本 —— 它是这张卡片的
            # 答案（对当前问题的纠正），承接上下文、**同一个待办**，不是
            # 无关的新消息。卡片提供了「其他」才走这条路。
            #
            # 两条排除：
            #   - **提问**照旧走只读查询（咨询不是决定）；
            #   - **指令**（「重新开始」「同意」）是别的流程的入口，不放行。
            if (
                question.allowsOther
                and request.message.strip()
                and request.message not in allowed_values
                and request.message not in EDIT_COMMAND_VALUES
                and question.id == EDIT_CHOICE_ID
            ):
                # 按钮提示优先（「就这样吧」「保存草稿」这类：提示点卡/按钮，
                # 不入队、不产生候选）。
                button_prompt = self._button_request_prompt(
                    request, request.message, session_key=session_key,
                )
                if button_prompt is not None:
                    return button_prompt
                # ---- 有效候选锁住普通聊天（20261130 第二次手动验收 03）----
                #
                # 待确认期间**不再接新修改、不再排队**：底部普通聊天（含
                # API 直发的只读提问）一律先处理上方的修改卡。提问走卡上的
                # 「提问」入口（context.cardAsk + 候选 ID），纠正走两行纠正
                # 字段（前面已分发），确认 / 取消走菜单选项（allowed_values）。
                # 拒绝发生在咨询 / 修改路由**之前**，候选状态和队列保持原样。
                if bool(getattr(request.context, "cardAsk", False)):
                    return await self._handle_candidate_question(
                        request, session_key, pending_plan
                    )
                if request.message == EDIT_PLACEHOLDER:
                    # 「先占位，只显示名称」= 对当前候选的一句纠正（历史入口），
                    # 按卡内纠正处理，不当成新需求拒掉。
                    return self._handle_pending_edit_choice(request, session_key)
                from_queue = bool(request.collectedInfo.pop("_fromQueue", None))
                return self._candidate_lock_notice(
                    request, session_key, pending_plan, from_queue=from_queue
                )
            if request.state != pending_state:
                # 客户端状态与服务端的待确认状态不符（客户端过期 / 不同步）。
                #
                # 原来是直接拒绝，让客户端回去按菜单选。但「菜单在」这件事
                # 由服务端说了算，客户端状态过期不该让**只读提问**也被拒：
                # 只读提问没有任何可绕过的执行权限，放行进查询链路，
                # 问完原菜单和待确认计划照旧（查询轮不落库选择锁、
                # 不重建业务对象）。
                #
                # 操作指令仍然照旧拒绝 —— 这个口子不能变成绕过确认的入口。
                if routing_rules.is_readonly_question(request.message):
                    pending_guard = (pending_state, question)
                else:
                    return self._pending_choice_required(
                        request, pending_state, question
                    )
            else:
                if request.message not in allowed_values:
                    pending_guard = (pending_state, question)
                else:
                    # **接受入口**：用户从菜单里选了一项。
                    #
                    # 旧菜单作废 → **暂存**清锁。它不在这里落库：清锁必须
                    # 与这一轮的消息、草稿、候选消费**一起成败**（契约 0002
                    # §6/§7）。提前清的话，最终事务失败时菜单已经没了，
                    # 用户看到的是「菜单被清掉，但修改没生效」。
                    session_service.stage_pending_choice(session_key, None)
                    if question.id == EDIT_CHOICE_ID:
                        return self._handle_pending_edit_choice(request, session_key)
                    if question.id.startswith("template_preview_"):
                        result = template_preview_flow.answer(request, question.id)
                        await _emit(emit, "stage", {
                            "stage": "template_preview_choice",
                            "choice": question.id,
                            "responseState": result.state.value,
                        })
                        return self._remember_choice(result)
                    if question.id == "template_edit_confirm":
                        if request.message == CONFIRM_BUTTON_VALUE:
                            return self._save_placeholder(request, RouteDecision())
                        if request.message == RESTART_BUTTON_VALUE:
                            # 「重新开始」要**落库**地把设计阶段复位回
                            # 「需要生成方案」（工单 #44）：不复位的话这个
                            # 会话会永远停在 DRAFT_READY，再也拿不到新的
                            # 文字方案。复位由设计服务做，阶段与这一轮
                            # 的消息同事务提交。
                            return report_design_service.restart_design(
                                request, state=design_state
                            )
                        # 「修改」进入**受限修改输入**这一步：步骤身份持久记在
                        # ``pending_choice`` 里，普通聊天在这一步锁着，
                        # 只有这张卡的专用输入能提交。
                        return self._edit_request_step_response(
                            request, session_key,
                            reply="好的，请描述你想怎样修改当前草稿。",
                        )
                    if question.id == "ready_action":
                        if request.message == "继续修改":
                            if request.snapshots.reportDefinition is None:
                                return self._remember_choice(AgentResponse(
                                    conversationId=request.conversationId,
                                    state=AgentState.READY,
                                    reply="当前报表草稿未随请求带回，无法继续修改。请恢复草稿后重试。",
                                    designSessionId=request.context.designSessionId,
                                    questions=self._ready_questions(),
                                    uiActions=["show_ready_actions"],
                                ))
                            return self._editing_prompt_response(
                                request,
                                reply="好的，请描述你想怎样修改当前报表。",
                            )
                        action = "发布" if request.message == "发布" else "导出 PDF"
                        return self._remember_choice(AgentResponse(
                            conversationId=request.conversationId,
                            state=AgentState.READY,
                            reply=f"{action}流程尚未接入（Mock），请继续从下拉框选择。",
                            designSessionId=request.context.designSessionId,
                            questions=self._ready_questions(),
                            uiActions=["show_ready_actions"],
                        ))

        if pending_guard is None and request.message.strip() in {
            EDIT_ACCEPT, EDIT_ADJUST, EDIT_CANCEL,
        }:
            # 没有待确认的计划：照实说清楚，并且把**当前**草稿带回去
            # （不要把请求里那份旧快照当成现状）。
            return self._edit_notice(
                request, "当前没有待确认的修改计划，请重新说明要修改什么。"
            )

        if pending_guard is None and request.state == AgentState.READY:
            # 单进程重启后待选项可能丢失；仍先恢复必选题，不允许直接路由自由文本。
            return self._remember_choice(AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.READY,
                reply="报表已就绪，请先从下拉框选择下一步操作。",
                designSessionId=request.context.designSessionId,
                questions=self._ready_questions(),
                uiActions=["show_ready_actions"],
            ))

        if pending_guard is None and request.message.strip() in {
            "继续工作", "继续上一条", "继续刚才",
        }:
            logger.info(
                "[agent.chat] step=resume_unavailable conversationId=%s state=%s",
                request.conversationId,
                request.state.value,
            )
            return AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.ANALYZING,
                reply="当前没有可恢复的上一条请求，请重新描述要处理的内容。",
                uiActions=["resume_unavailable"],
            )

        # 设计流（#19）：新建流程先给文字方案。
        #
        # 这里只做两件事：认出「这一轮归设计流程管」，
        # 以及把「先看模板」提前分流挡在设计流程外面。
        #
        #   - 模板流在旧流程里跑在路由之前，所以它会先抢走「先看模板」。
        #     规格写明这类提前分流必须进入新建流程，所以设计轮不走模板流。
        #   - 只读提问不能被模板流抢走：模板流遇到表达不了的条件会直接
        #     BLOCKED_OR_UNSUPPORTED —— 那是用一句提问触发一条执行分支
        #     （ADR 0002 §6.1 / 规格 #12）。
        design_turn = (
            (design_state is not None and design_state.get("designPhase") != DESIGN_PHASE_DRAFT_READY)
            or (design_state is None and report_design_service.is_new_build(request))
        )
        readonly_rule = routing_rules.is_readonly_question(request.message)
        # 「纯确认」与「模糊认可」这两类消息：都不是提问，也不走查询链路。
        # 服务端自己能认出来（规格 #18），不需要再问一次路由层。
        design_acknowledgement = is_pure_confirmation(
            request.message
        ) or is_vague_approval(request.message)
        # 这些设计轮**不跑**旧路由：
        #   - 新建轮：路由结果没有人消费；
        #   - 纯确认 / 模糊认可：都不是提问，不走查询链路；
        #   - 没有疑问语气：这一轮是要求，不是提问，路由判定用不上。
        #
        # 旧路由是一次真实模型往返（实测 60~150 秒）。在这些轮次里，
        # 用户要先等一个用不上的结果才看到自己的方案。
        #
        # 有疑问语气的轮次仍然跑旧路由：规则层只覆盖「指向报表业务对象」
        # 的提问，「你能做什么？」这类元问题要靠路由层再判一次，
        # 免得一句提问平白多出一版方案。
        design_skips_router = design_turn and (
            (design_state is None and not readonly_rule)
            or design_acknowledgement
            or not routing_rules.looks_like_question(request.message)
        )

        # 用户 JSON 输入（工单 #64）。
        #
        # 这一轮做三件事，**顺序不能换**：
        #   1. 服务端确定性校验（语法、数组位置、规模上限、字段类型与缺失）；
        #   2. 通过则把原始数组**存一份**（会话输入记录），不通过则什么都不存；
        #   3. 把本轮消息换成**安全摘要与引用** —— 落库的聊天消息里
        #      不留完整数组（规格第 21 条）。
        #
        # 校验通过后**不自己出报表**：交给设计流程出方案（模型看的是字段
        # 结构与有上限的样本），方案确认后才把输入、映射与规则原子切生效。
        #
        # ``json_input_marker`` 是这一轮的出参：本轮消费了用户 JSON 输入
        # 时，来源标记写进去，由设计轮把响应带上（工单 #66E 缺口一）。
        json_input_marker: dict[str, Any] = {}
        if pending_guard is None:
            json_response = await self._handle_json_input_turn(
                request,
                session_key,
                design_turn=design_turn,
                json_input_marker=json_input_marker,
            )
            if json_response is not None:
                return json_response

        if (
            pending_guard is None
            and not design_turn
            and not readonly_rule
            and template_preview_flow.is_request(request)
        ):
            result = template_preview_flow.start(request)
            await _emit(emit, "stage", {
                "stage": "template_preview_start",
                "responseState": result.state.value,
                "questionIds": [question.id for question in result.questions],
            })
            return self._remember_choice(result)

        # 节点 6-11 的自动推进：前端收到上一个状态后再发一次 __advance__
        # 跳过 ContextEngine，直接按 state 走对应 handler。
        if pending_guard is None and request.message == ADVANCE_MESSAGE:
            auto_started = perf_counter()
            start_stage_by_state = {
                AgentState.SAVE_DEFINITION_DRAFT: "auto_advance_start",
                AgentState.VALIDATING: "validation_start",
                AgentState.PREVIEWING: "preview_start",
                AgentState.PREVIEW_READY: "render_prepare_start",
                AgentState.RENDERING: "render_done",
            }
            done_stage_by_state = {
                AgentState.SAVE_DEFINITION_DRAFT: "auto_advance_done",
                AgentState.VALIDATING: "validation_done",
                AgentState.PREVIEWING: "preview_done",
                AgentState.PREVIEW_READY: "render_prepare_done",
                AgentState.RENDERING: "render_done",
            }
            await _emit(
                emit,
                "stage",
                {
                    "stage": start_stage_by_state.get(request.state, "auto_advance_start"),
                    "state": request.state.value,
                    "message": request.message,
                },
            )
            auto = self._auto_advance(request)
            if auto is not None:
                log_timeline_step("auto_advance")
                await _emit(
                    emit,
                    "stage",
                    {
                        "stage": "auto_advance",
                        "fromState": request.state.value,
                        "toState": auto.state.value,
                    },
                )
                await _emit(
                    emit,
                    "stage",
                    {
                        "stage": done_stage_by_state.get(request.state, "auto_advance_done"),
                        "state": request.state.value,
                        "responseState": auto.state.value,
                        "stepElapsedMs": round((perf_counter() - auto_started) * 1000),
                    },
                )
                return self._remember_choice(auto)

        # 待确认期间不接受自由输入触发的编辑动作：编辑只能从原菜单走。
        #
        # 工单 #58：意图识别排在**任何会产生编辑候选的规则之前**。
        # 这一道门同时覆盖确定性编辑快路（下面这一行）与模型编辑支路
        # （后面的 template_edit_react）：咨询与问题反馈两类**只追加聊天**，
        # 不产生待接受的修改计划，也不改定义。
        #
        # 工单 #65：目录外新增**也走**确定性编辑快路 —— 目录外候选层
        # （template_edit_engine → out_of_catalog_candidate）就长在编辑
        # 引擎里，挡住快路等于让候选层永远走不到。
        #
        # 快路是**追加**一次尝试，不是替换原有分支：它认不出来时返回
        # ``None``，流程照旧落到模型支路（下面那段）。
        template_edit = None
        classified_intent: UserIntent | None = None
        # 工单 #66：规则快路**已经解析好的**那份编辑计划留一份给装配层
        # （口径澄清的选项要来自规则层）。**不重新 parse** —— 两处各解析
        # 一次，口径就会漂。
        rule_holder: dict[str, Any] = {}
        if pending_guard is None:
            # ---- 跨轮方案选择（20261130 第二次手动验收 05）----
            #
            # 位置在**有效候选与既有交互锁校验之后、通用修改推断之前**：
            # 「好 用方案2」在这里按上一轮实际给出的编号选项解析 ——
            # 编号不存在 / 有歧义 / 选项已失效时当场追问，草稿保持原样；
            # 唯一命中则保留用户原话，把选项完整含义交给编辑子 Agent
            # （collectedInfo.pendingEditRequest），沿用统一的试做与确认链。
            # 不能让模型从截断到 120 字的历史里猜编号。
            plan_selection = self._resolve_plan_option_selection(request, session_key)
            if isinstance(plan_selection, AgentResponse):
                return plan_selection
            if isinstance(plan_selection, dict):
                request.collectedInfo["pendingEditRequest"] = str(
                    plan_selection.get("text") or ""
                )
                request.collectedInfo["selectedPlanOption"] = {
                    "number": plan_selection.get("number"),
                    "sourceMessageId": str(plan_selection.get("sourceMessageId") or ""),
                }
                logger.info(
                    "[agent.chat] step=plan_option_selected conversationId=%s number=%s",
                    request.conversationId,
                    plan_selection.get("number"),
                )
            intent = self._classify_intent(request)
            classified_intent = intent
            logger.info(
                "[agent.chat] step=intent_classified conversationId=%s state=%s intent=%s",
                request.conversationId,
                request.state.value,
                intent.value,
            )
            intent_response = await self._handle_intent_before_edit(request, intent)
            if intent_response is not None:
                await _emit(
                    emit,
                    "stage",
                    {
                        "stage": "intent_handled",
                        "state": request.state.value,
                        "intent": intent.value,
                        "responseState": intent_response.state.value,
                    },
                )
                return intent_response
            template_edit = await self._try_handle_template_edit(
                request, rule_holder=rule_holder
            )
        if template_edit is not None:
            await _emit(
                emit,
                "stage",
                {
                    "stage": "template_edit_done",
                    "state": request.state.value,
                    "responseState": template_edit.state.value,
                    "editingTargetRegionId": template_edit.debug.get("editingTargetRegionId"),
                    "editingIntent": template_edit.debug.get("editingIntent"),
                },
            )
            return self._remember_choice(
                self._finalize_template_edit(request, template_edit)
            )

        route_started = perf_counter()
        log_timeline_step("context_route_start")
        await _emit(
            emit,
            "stage",
            {"stage": "context_route_start", "state": request.state.value},
        )
        logger.info(
            "[agent.chat] step=context_route_start conversationId=%s state=%s",
            request.conversationId,
            request.state.value,
        )
        # 模糊编辑已经由规则分流确认；通用路由可能把它误判为闲聊或重新生成。
        if request.state == AgentState.USER_EDITING_TEMPLATE and request.snapshots.reportDefinition:
            route = RouteDecision(
                # 工单 #58：把规则层判出的意图带进路由决策，观测时能看出
                # 这一轮到底是「明确修改」还是「目录外新增」等。
                userIntent=classified_intent or UserIntent.UNKNOWN,
                routingAction=RoutingAction.CONTINUE_CURRENT,
                isTemplateEdit=True,
                engineStage="template_edit_react",
                reason="规则无法确定编辑计划，交给受约束 ReAct 查证",
                collectedInfo=dict(request.collectedInfo),
            )
        elif design_skips_router:
            # 这些设计轮**不跑**旧路由。
            #
            # 旧路由是一次真实模型往返，实测 60~150 秒；在这些轮次里它的
            # 结果没有人消费 —— 等于让用户先等一个用不上的结果，才看到
            # 自己要的答案。
            #
            # 顺带的好处：旧路由会把「昨日」「默认能耗指标」这类默认值
            # 写进 collectedInfo 落进快照 —— 设计流程没有让用户指定这些，
            # 不该由默认值无声替代。
            route = RouteDecision(
                userIntent=UserIntent.NEW_TASK,
                routingAction=RoutingAction.CONTINUE_CURRENT,
                engineStage="design_direct",
                reason="设计流程：这一轮直接进设计流程，不跑旧路由",
                collectedInfo=dict(request.collectedInfo),
            )
        else:
            route = await context_engine.route(request, emit=emit)
        # 路由层已经把「历史已收集」和「本轮新收集」合并好了。
        # 写回请求对象：业务 Agent 要用它，落库也要靠它跨轮保留。
        request.collectedInfo = dict(route.collectedInfo or {})
        # resolvedInputs：定义组装层真正要消费的结构化结果（用户指定 > 系统暂选）。
        # 单独放一个键，避免系统默认值被当成「用户说过的」在下一轮压住新值。
        if route.resolvedInputs:
            request.collectedInfo["resolvedInputs"] = dict(route.resolvedInputs)
            request.collectedInfo["systemDefaults"] = {
                key: route.resolvedInputs[key]
                for key in route.defaultInputKeys
                if key in route.resolvedInputs
            }
        log_timeline_step("context_route_done")
        await _emit(
            emit,
            "stage",
            {
                "stage": "context_route_done",
                "intent": route.userIntent.value,
                "action": route.routingAction.value,
                "targetState": route.targetState.value if route.targetState else None,
                "engineStage": route.engineStage,
                "isReadyForNextStep": route.isReadyForNextStep,
                "missingInfo": route.missingInfo,
                "reason": route.reason,
            },
        )
        logger.info(
            "[agent.chat] step=context_route_done conversationId=%s elapsed_ms=%.1f state=%s intent=%s action=%s target=%s ready=%s missing=%s reasonLength=%d",
            request.conversationId,
            (perf_counter() - route_started) * 1000,
            request.state.value,
            route.userIntent.value,
            route.routingAction.value,
            route.targetState.value if route.targetState else None,
            route.isReadyForNextStep,
            route.missingInfo,
            # 路由原因可能夹带用户原话（规则层阻断时点名的指标）与模型原文
            # （Concierge 给的 reason）—— 整句不进日志（#61 AC#1），只留长度。
            len(route.reason or ""),
        )

        state_before_apply = request.state.value
        # ---------- 第三批：已保存草稿上的「改现有草稿」按模板编辑处理 ----------
        #
        # 现场实证（说明书第 20 步c，第 5 次主链 ``mainchain-final6``）：
        # 第 20 步a 选「同意」把草稿存下来之后，会话状态落到 ANALYZING、
        # 设计流程随之复位；紧接着用户提「恢复「在线率提醒」规则：……」，这一轮
        # 本该是**改现有草稿**，却被发到「生成报表」那条链上 —— 模型交了
        # 「修改方案」，服务端回一张框架阶段的「请对修改方案做出选择」，
        # **没有可接受、可撤销的候选**。
        #
        # 判据（三条都要成立）：
        #   1. 会话绑着的草稿**已经保存过**（见 ``_saved_draft_scene``）；
        #   2. 路由层把这一轮判成「修改当前草稿」（MODIFY / isTemplateEdit）；
        #   3. 当前状态不是编辑态（本来就在编辑态的不用管）。
        #
        # 满足时这一轮按**模板编辑**节点处理：编辑类工具（submit_edit_plan）
        # 与编辑态提示词都到位，出来的就是「接受修改 / 撤回上一步 / 继续修改」
        # 那张候选卡 —— 一次接受 = 一个撤销单位。
        saved_draft_edit_turn = (
            saved_draft_scene is not None
            and request.state not in {
                AgentState.USER_EDITING_TEMPLATE,
                AgentState.WAITING_USER_CONFIRM,
            }
            and (route.isTemplateEdit or route.userIntent is UserIntent.MODIFY)
        )
        if saved_draft_edit_turn:
            logger.info(
                "[agent.chat] step=saved_draft_edit_turn conversationId=%s intent=%s draftId=%s",
                request.conversationId,
                route.userIntent.value,
                saved_draft_scene.get("draftId"),
            )
        # 设计流（#19）：这一轮归设计流程管。
        #
        # 「提问不改设计版本」是硬要求，所以这里要把**提问**和**修改**分开：
        #
        #   - 规则层判定为只读提问 → 直接走旧查询链路；
        #   - 已经有方案在等确认，而规则层没认出来（规则层只覆盖
        #     「问当前对话 / 当前产品的事」）→ 问路由层，用与旧流程
        #     同一套判定，避免一句元问题平白多出一版方案；
        #   - 其余 → 设计轮（新建或修改）。
        #
        # **已保存草稿上的修改让路**：设计流程管的是「先出文字方案、再生成」，
        # 不是「改这份已经存在的草稿」—— 改错了地方用户就在已保存的草稿上
        # 改不了东西了。
        if design_turn and not saved_draft_edit_turn:
            if request.message == ADVANCE_MESSAGE:
                # 设计流程不走旧的自动推进。
                # __advance__ 是旧状态机的内部控制消息，在设计流程里必须
                # 原样返回 —— 掉下去会被业务 Agent 当成一次生成请求，
                # 平白生成一份草稿，绕开了「先确认，再生成」。
                return report_design_service.keep_state_response(
                    request, design_state
                )
            is_question = readonly_rule
            if (
                not is_question
                and design_state is not None
                # 纯确认 / 模糊认可不是提问，别再问一次路由层。
                and not design_acknowledgement
                # 这一轮没跑旧路由（没有疑问语气），路由判定用不上。
                and not design_skips_router
            ):
                is_question = self._is_readonly_query_turn(
                    request, route, pending_guard
                )
            if is_question:
                response = await self._handle_readonly_query(
                    request, route, pending_guard
                )
                # 查询轮不改设计对象，但要把设计阶段与方案带回响应：
                # 前端要据此继续显示那份待确认的方案。
                report_design_service.attach_design_state(response, design_state)
                self._attach_json_input_marker(response, json_input_marker)
                return response
            # 设计轮不把旧路由的收集结果带进快照。
            #
            # 旧路由是旧流程的槽位采集器，它会把「昨日」「默认能耗指标」
            # 这类**系统暂选**写进 collectedInfo。设计会话里方案才是需求的
            # 权威记录，把这些默认值写进快照，等于让用户没指定的条件
            # 悄悄顶替 —— 工单 01 验收明确要求「未指定的条件注明假设，
            # 不被默认值无声替代」。
            #
            # 只在这一条（设计轮）清：查询轮的回答要用会话事实，
            # 旧流程的轮次一个字都不动。
            request.collectedInfo = {}
            design_response = await report_design_service.handle(
                request, emit=emit, state=design_state
            )
            if design_response is not None:
                # 出方案的这一轮也要带上「用户 JSON 模式」——
                # 以前这里把来源标记丢掉了，前端在这一轮看不出数据是
                # 用户给的（工单 #66E 缺口一）。
                self._attach_json_input_marker(design_response, json_input_marker)
                return design_response

        # 只读查询轮：查事实、回答，不推进业务。
        # 必须在 _apply_context_route 之前判定 —— 那里的 JUMP_STATE 会真的
        # 保存草稿，等于绕过待确认菜单。
        if self._is_readonly_query_turn(request, route, pending_guard):
            return await self._handle_readonly_query(request, route, pending_guard)
        if pending_guard is not None:
            # 不是只读提问：维持原来的约束，必须从菜单里选。
            return self._pending_choice_required(
                request, pending_guard[0], pending_guard[1]
            )
        intercepted = self._apply_context_route(request, route)
        await _emit(
            emit,
            "stage",
            {
                "stage": "apply_context_route",
                "state": state_before_apply,
                "action": route.routingAction.value,
                "targetState": route.targetState.value if route.targetState else None,
                "debugParams": {
                    "路由判定": {
                        "intent": route.userIntent.value,
                        "action": route.routingAction.value,
                        "targetState": route.targetState.value if route.targetState else None,
                        "confidence": route.confidence,
                        "ready": route.isReadyForNextStep,
                        "requiresUserConfirm": route.requiresUserConfirm,
                        "requiredInfo": route.requiredInfo,
                        "collectedInfoKeys": list(route.collectedInfo),
                        "missingInfo": route.missingInfo,
                        "nextQuestion": route.nextQuestion,
                        "reason": route.reason,
                    },
                    "执行结果": {
                        "fromState": state_before_apply,
                        "effectiveState": request.state.value,
                        "outcome": "INTERCEPTED" if intercepted else "CONTINUE_TO_BUSINESS_AGENT",
                        "responseState": intercepted.state.value if intercepted else None,
                    },
                },
            },
        )
        if intercepted is not None:
            intercepted.debug = {**self._build_debug(route), **(intercepted.debug or {})}
            log_timeline_step("context_route_intercepted")
            await _emit(
                emit,
                "stage",
                {
                    "stage": "context_route_intercepted",
                    "responseState": intercepted.state.value,
                },
            )
            logger.info(
                "[agent.chat] step=context_route_intercepted conversationId=%s elapsed_total_ms=%.1f response_state=%s uiActions=%s",
                request.conversationId,
                (perf_counter() - total_started) * 1000,
                intercepted.state.value,
                intercepted.uiActions,
            )
            return self._remember_choice(intercepted)

        if request.state == AgentState.USER_EDITING_TEMPLATE and isinstance(
            self._agent, FakeReportAgent
        ):
            notice = self._edit_notice(
                request,
                "当前模型不可用，无法查证这项编辑问题；草稿没有变化，请稍后重试。",
                code="EDIT_VERIFICATION_UNAVAILABLE",
            )
            # 工单 #58：把这一轮判出的意图带进调试信息，观测时能看出
            # 这一轮判成了什么意图。工单 #65 之后，目录外新增**不再**被
            # 意图门分流到通用路径 —— 它走确定性编辑快路出候选；快路认不
            # 出来时才落到下面这段通用路径。
            notice.debug = {**self._build_debug(route), **(notice.debug or {})}
            return notice

        handle = getattr(self._agent, "ahandle", None)
        if saved_draft_edit_turn:
            # 放在**路由应用之后**：路由可能把状态跳回 ANALYZING
            # （JUMP_STATE），那会把这一轮重新推回「生成报表」那条链。
            # 这里改回编辑态，模型这一轮拿到的就是编辑类工具与编辑态提示词。
            request.state = AgentState.USER_EDITING_TEMPLATE
        agent_started = perf_counter()
        log_timeline_step("business_agent_start")
        await _emit(
            emit,
            "stage",
            {
                "stage": "business_agent_start",
                "impl": self._agent.__class__.__name__,
                "state": request.state.value,
                "debugParams": {
                    "Agent 配置": {
                        "impl": self._agent.__class__.__name__,
                        "execution": "async" if handle is not None else "sync",
                        "configuredModel": (
                            get_settings().active_model if self._agent.__class__.__name__ == "AgentScopeReportAgent"
                            else "local_rules"
                        ),
                    },
                    "输入上下文": {
                        "state": request.state.value,
                        "message": request.message,
                        "projectId": request.context.projectId,
                        "subjectRef": request.context.subjectRef,
                        "subjectId": request.context.subjectId,
                        "designSessionId": request.context.designSessionId,
                        "selectedRegionId": request.context.selectedRegionId,
                        "baseDefinitionRevision": request.context.baseDefinitionRevision,
                        "hasPolicy": request.snapshots.reportPolicy is not None,
                        "hasDefinition": request.snapshots.reportDefinition is not None,
                        "hasPreview": request.snapshots.lastReportRun is not None,
                    },
                },
            },
        )
        logger.info(
            "[agent.chat] step=business_agent_start conversationId=%s impl=%s async=%s state=%s",
            request.conversationId,
            self._agent.__class__.__name__,
            handle is not None,
            request.state.value,
        )
        # ---- 逐轮人话摘要 → SSE ----
        #
        # 订阅与收尾在 :meth:`chat` 里（覆盖**所有**分支，含同一修改事项
        # 的补充路径）。这里只负责**调用**业务 Agent。
        if handle is not None:
            response = await handle(request)
        else:
            response = self._agent.handle(request)
        # 工单 #66：**口径澄清**的选项一律来自规则层候选 —— 模型自造的
        # slug 选项既过不了菜单闸门，也命中不了规则层的口径匹配。
        # 只在规则层判定该指标确实 ambiguous、且问题就是口径澄清时替换；
        # 其余澄清路径（粒度 / 范围 / 参考对象）不动。
        response = self._apply_rule_caliber_menu(
            request, response, rule_holder.get("plan")
        )
        log_timeline_step("business_agent_done")
        await _emit(
            emit,
            "stage",
            {
                "stage": "business_agent_done",
                "responseState": response.state.value,
                "toolRequests": [tool.type for tool in response.toolRequests],
                "uiActions": response.uiActions,
                "stepElapsedMs": round((perf_counter() - agent_started) * 1000),
                "debugParams": {
                    "响应": {
                        "fromState": request.state.value,
                        "responseState": response.state.value,
                        "reply": response.reply,
                        "errorCode": response.error.code if response.error else None,
                    },
                    "草稿与变更": {
                        "policyName": (
                            response.domainObjects.reportPolicyDraft.name
                            if response.domainObjects.reportPolicyDraft else None
                        ),
                        "regionIds": (
                            [region.get("id") for region in response.domainObjects.reportDefinitionDraft.regions]
                            if response.domainObjects.reportDefinitionDraft else []
                        ),
                        "hasChangeSet": response.domainObjects.changeSet is not None,
                        "changePaths": (
                            [entry.path for entry in response.domainObjects.changeSet.changed]
                            if response.domainObjects.changeSet else []
                        ),
                        "hasPreview": response.domainObjects.reportRunPreview is not None,
                    },
                    "交互": {
                        "toolRequests": [
                            {"type": tool.type, "target": tool.target}
                            for tool in response.toolRequests
                        ],
                        "uiActions": response.uiActions,
                        "questions": [
                            {"id": question.id, "expects": question.expects}
                            for question in response.questions
                        ],
                        "blocks": [block.code for block in response.blocks],
                    },
                },
            },
        )
        logger.info(
            "[agent.chat] step=business_agent_done conversationId=%s elapsed_ms=%.1f response_state=%s uiActions=%s toolRequests=%s",
            request.conversationId,
            (perf_counter() - agent_started) * 1000,
            response.state.value,
            response.uiActions,
            [tool.type for tool in response.toolRequests],
        )

        # 状态转移校验（不含初始调用从外部传入的 state 本身）
        allowed = ALLOWED_TRANSITIONS.get(request.state, set())
        if response.state != request.state and response.state not in allowed:
            # Fake 阶段把不合法转移视作内部错误；真实接入时应避免发生
            logger.warning(
                "[agent.chat] step=state_transition_invalid conversationId=%s from_state=%s to_state=%s allowed=%s",
                request.conversationId,
                request.state.value,
                response.state.value,
                [state.value for state in allowed],
            )
            return self._protocol_error(
                request,
                code="INVALID_STATE_TRANSITION",
                message=(
                    f"不允许从 {request.state.value} 转移到 "
                    f"{response.state.value}"
                ),
            )

        response.debug = {**self._build_debug(route), **(response.debug or {})}
        log_timeline_step("service_return")
        await _emit(
            emit,
            "stage",
            {"stage": "service_return", "responseState": response.state.value},
        )
        logger.info(
            "[agent.chat] step=service_return conversationId=%s elapsed_total_ms=%.1f response_state=%s",
            request.conversationId,
            (perf_counter() - total_started) * 1000,
            response.state.value,
        )
        return self._remember_choice(self._finalize_template_edit(request, response))

    @staticmethod
    def _build_debug(route: RouteDecision) -> dict[str, Any]:
        return {
            "contextEngineStage": route.engineStage or "unknown",
            "contextEngineIntent": route.userIntent.value,
            "contextEngineAction": route.routingAction.value,
            "contextEngineReason": route.reason,
            "contextEngineIsTemplateEdit": route.isTemplateEdit,
        }

    @staticmethod
    def _pending_edit_question(*, placeholder: bool = False) -> AgentQuestion:
        # 补充只更新提案，不能作为批准选项；必须点卡上的「确认修改」。
        #
        # **有效候选锁住普通聊天**（20261130 第二次手动验收 03）：底部输入
        # 与发送在服务端按当前有效候选拒绝（edit_card_pending）——提问走
        # 卡上的「提问」入口，纠正走两行纠正字段，都在卡内完成。这张
        # 问题对象只承载确认 / 取消 / 继续调整三个选项与服务端步骤身份；
        # 输入锁由前端按服务端返回的有效候选状态渲染。
        options = [
            QuestionOption(value=value, label=value)
            for value in (EDIT_ACCEPT, EDIT_CANCEL, EDIT_ADJUST)
        ]
        return AgentQuestion(
            id=EDIT_CHOICE_ID,
            prompt="确认这次修改：",
            expects="SINGLE_CHOICE",
            selectionOnly=True,
            lockScope=LOCK_SCOPE_NONE,
            allowsOther=True,
            otherLabel="其他",
            otherPlaceholder="也可以直接在这里写要怎么改，比如「先占位，只显示名称」",
            options=options,
        )

    @staticmethod
    def _pending_plan_appends_metrics(pending: PendingEditPlan) -> bool:
        """这份待确认计划是不是「往卡片里加指标」。"""
        raw = (pending.model_extra or {}).get("editPlan")
        if not isinstance(raw, dict):
            return False
        return str(raw.get("intent") or "") == EditIntent.ADD_METRIC.value

    def _bound_draft_identity(self) -> dict[str, Any] | None:
        """统一读取的草稿身份（draftId / workspaceRevision / basisFingerprint）。

        会话没绑定草稿时返回 ``None`` —— 调用方走既有兼容口径。
        """
        try:
            from app.services.edit_item_service import read_bound_draft

            bound = read_bound_draft(current_session_key())
        except Exception:  # noqa: BLE001 — 读不到就按未绑定处理
            return None
        if bound is None:
            return None
        return {
            "draftId": bound.draft_id,
            "workspaceRevision": int(bound.revision),
            "basisFingerprint": bound.basis_fingerprint,
        }

    def _candidate_draft_revision(self, definition: ReportDefinitionDraft) -> int:
        """候选的 ``draftRevision``：**工作区编辑版本**优先。

        定义里的 ``metadata.revision`` 是页面展示戳，与工作区编辑版本是
        两个口径 —— 混用会把「同一份草稿」误判成变了
        （实测 trace_da494a1de54043cd）。
        """
        identity = self._bound_draft_identity()
        if identity is not None:
            return int(identity["workspaceRevision"])
        return self._draft_revision(definition)

    def _apply_candidate_identity(self, candidate: dict[str, Any]) -> None:
        """把试做的草稿身份随候选带上的（登记 / 纠正 / 接受都核对它）。"""
        identity = self._bound_draft_identity()
        if identity is not None:
            candidate["draftId"] = identity["draftId"]
            candidate["workspaceRevision"] = identity["workspaceRevision"]
            candidate["basisFingerprint"] = identity["basisFingerprint"]

    @staticmethod
    def _definition_fingerprint(definition: Any) -> str:
        """定义的**内容指纹**（排除版本号）：候选绑定核对用。

        排除 ``metadata.revision``：基线落库时会盖工作区版本号，
        内容没变的话指纹不变 —— 版本对不上但内容一致时不误伤。
        算法只有一份，在 ``edit_item_service.definition_fingerprint``
        （统一读取链共用）。
        """
        from app.services.edit_item_service import definition_fingerprint

        return definition_fingerprint(definition)

    @staticmethod
    def _draft_revision(definition: ReportDefinitionDraft) -> int:
        return int((definition.metadata or {}).get("revision") or 0)

    @staticmethod
    def _is_delegated_decision(message: str) -> bool:
        """用户是不是把选择权交回给系统（规格第 16 条）。

        「你自己决定」「别问了」这类话出现时，继续追问就是**阻塞**用户：
        他已经说过了不要再问。
        """
        text = (message or "").strip()
        if not text:
            return False
        return any(word in text for word in DELEGATION_WORDS)

    @staticmethod
    def _is_pure_delegation(message: str) -> bool:
        """整句只有「你自己决定」这类交代，别的什么都没说。

        「你自己决定吧」是纯交代 → 立刻停止阻塞。
        「把标题改成 X，你看着办」是**带着要求的交代** → 仍要出候选，
        只是不再追问。
        """
        text = (message or "").strip()
        if not AgentService._is_delegated_decision(text):
            return False
        rest = text
        for word in DELEGATION_WORDS:
            rest = rest.replace(word, "")
        rest = re.sub(r"[\s,，。.!！?？~、;；:：的了吧呀啊]", "", rest)
        return not rest

    def _delegated_assumption(
        self, request: AgentRequest, definition: ReportDefinitionDraft | None
    ) -> str:
        """写在明面上的假设（规格第 16、18 条）。

        可假设的是**模拟示例的主题、栏目与布局**；不是权限、实际字段，
        更不是用户的接受动作 —— 所以这里只说「沿用什么」，不说「替你定了什么」。
        """
        parts: list[str] = []
        if definition is not None:
            name = (definition.metadata or {}).get("name") or "当前报表"
            regions = definition.regions or []
            parts.append(f"沿用「{name}」现有的栏目、口径与时间窗")
            parts.append(f"共 {len(regions)} 张卡片都不动")
        else:
            parts.append("沿用当前报表现有的栏目与口径")
        parts.append("不替你接受任何改动")
        return "；".join(parts) + "。"

    def _delegated_response(
        self,
        request: AgentRequest,
        definition: ReportDefinitionDraft | None,
    ) -> AgentResponse:
        """「你自己决定 / 别问了」之后：**停止阻塞**，给可见假设。

        三条硬边界（规格第 16、18 条）：

        1. 不再抛问题（``questions`` 为空）—— 不阻塞用户；
        2. 假设写在明面上，用户能看见、能推翻；
        3. **不代用户接受** —— 不生成待接受计划、不改草稿、不自动接受。
        """
        assumption = self._delegated_assumption(request, definition)
        reply = (
            "好，不再追问了。我按下面的假设继续："
            f"{assumption}"
            "这份报表没有变化，也没有生成待接受的修改计划。"
            "你可以选一种继续方式："
            + "".join(DELEGATION_ALTERNATIVES)
        )
        return AgentResponse(
            conversationId=request.conversationId,
            state=request.state,
            reply=reply,
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportPolicyDraft=request.snapshots.reportPolicy,
                reportDefinitionDraft=definition or request.snapshots.reportDefinition,
            ),
            questions=[],
            uiActions=["template_editing", "delegated_assumption"],
            debug={
                "editOutcome": "delegated_assumption",
                "editingIntent": "UNKNOWN",
            },
        )

    def _clarification_or_delegated(
        self,
        request: AgentRequest,
        definition: ReportDefinitionDraft | None,
        question: str,
        *,
        choices: list[QuestionOption] | None = None,
        intent: str = "UNKNOWN",
        region_id: str = "",
        delegated: bool = False,
        question_id: str = "",
    ) -> AgentResponse:
        """要追问的地方，先看用户是不是已经说了「别问了」。"""
        if delegated:
            return self._delegated_response(request, definition)
        return self._edit_clarification_response(
            request, question, choices=choices, intent=intent, region_id=region_id,
            question_id=question_id,
        )

    @staticmethod
    def _is_continuation_phrase(message: str) -> bool:
        """这句是不是**承接上一次修改**的比较级说法（「再大一点」）。

        收窄匹配：没有点名对象、没有新的改动动词、只是对上一次修改
        「更大 / 更小 / 更高 / 更低」的量级调整。宽泛的「改一下」不算
        （那是一次新的要求，按既有澄清纪律走）。
        """
        text = str(message or "").strip()
        if not text or len(text) > 12:
            return False
        if any(word in text for word in ("改成", "改为", "换成", "删除", "删掉", "新增", "追加", "改名")):
            return False
        return bool(re.fullmatch(r"(再|稍微|略)?(调)?(大|小|高|低|深|浅)(一)?(点|些|点点)?[的吧呀哦啊嘛]?", text))

    def _anchor_continuation_target(
        self, request: AgentRequest, definition: ReportDefinitionDraft
    ) -> str | None:
        """取**可承接**的上一次修改目标（20261123 重构 02 §2/§3）。

        核对：读得到最近一次成功修改的卡片、它仍存在于**当前草稿**里。
        不看卡片可不可见 —— 标题字号这类修改对隐藏卡片同样成立。
        任何一条不满足就返回 None（照旧走澄清），不猜。
        """
        session_key = current_session_key() or request.conversationId
        history_region_id = self._history_region_id(request)
        if not history_region_id:
            return None
        for region in definition.regions or []:
            if str(region.get("id") or "") == str(history_region_id):
                return history_region_id
        return None

    @staticmethod
    def _explicit_region_choice(request: AgentRequest, definition: Any) -> str:
        """这一轮的消息是不是**从下拉里选出来的稳定区域 ID**。

        「改哪一张卡片」的菜单选项值就是当前草稿的**稳定区域 ID**
        （契约：选项绑定稳定区域 ID，不能按数组位置或名称猜目标）。
        前端把选中项的 ``value`` 原样发回来（``sendMessage(select.value)``），
        所以这里拿到的是一串区域 ID。

        区域 ID 是**最硬的锚点**：它在草稿里唯一、不随可见顺序变、
        也不受句子里其它卡片名干扰。认出来就直接用它当目标。
        """
        message = str(request.message or "").strip()
        if not message:
            return ""
        for region in (definition.regions or []) if definition is not None else []:
            if not isinstance(region, dict):
                continue
            region_id = str(region.get("id") or "")
            if region_id and region_id == message:
                return region_id
        return ""

    @staticmethod
    def _region_choice_options(reference: Any) -> list[QuestionOption] | None:
        """「指的是哪一张卡片」的可点选项（**值 = 稳定区域 ID**）。

        正文里的「第 2 个」不是接口参数（反馈 F02-01 / F02-07）：选项必须
        绑定当前草稿的**稳定区域 ID**，用户点完回传的就是它，服务端按 ID
        认目标，不再按位置或名称猜。

        没有候选就返回 ``None``（那就不给菜单，改为自由输入的澄清卡）。
        """
        choices: list[QuestionOption] = []
        for option in getattr(reference, "options", None) or []:
            value = str(getattr(option, "value", "") or "")
            if not value:
                continue
            choices.append(QuestionOption(
                value=value,
                label=str(getattr(option, "label", "") or value),
                description=str(getattr(option, "description", "") or ""),
            ))
        return choices or None

    @staticmethod
    def _target_is_named_in_message(
        target_region_id: str, draft: Any, text: str,
    ) -> bool:
        """候选的**动作目标**是不是在用户这句话里被点名了。

        名字 / id / 组件标题 / 主指标名，任意一个出现在句子里就算点名。

        为什么需要它：「把『设备耗电排名』移入『能耗概览』」这句话里
        点了**两个**对象 —— 动作目标是「设备耗电排名」，参照对象是分组
        「能耗概览」。按"解析出来的参照对象必须等于动作目标"去判，
        这类操作会被整个堵死。

        名字是**可靠锚点**：只要动作目标被点名，它就是用户真的指的那张，
        不需要再和另一个被点名的对象比。

        **区分性片段**也算点名：「在说明中引用『总告警数』」里没有出现
        「交接说明」这四个字，但「说明」是它的片段，而且**当前草稿里没有
        第二张卡片叫「说明」** —— 那它就是用户指的那张（反馈 F02-03）。
        片段必须同时满足三条才算数：够长、在句子里出现、**别的卡片没有**
        （不区分的片段不算点名）。
        """
        if not target_region_id or not text:
            return False
        region = find_region(draft, str(target_region_id))
        if region is None:
            return False
        component = region.get("component") or {}
        metric = component.get("metric") or {}
        names = (
            region.get("id"), region.get("name"),
            component.get("title"), metric.get("label"),
        )
        haystack = str(text)
        for name in names:
            if name and len(str(name).strip()) >= 2 and str(name).strip() in haystack:
                return True
        return AgentService._named_by_distinctive_fragment(
            region, draft, haystack
        )

    @staticmethod
    def _named_by_distinctive_fragment(region: dict, draft: Any, text: str) -> bool:
        """目标的卡片名是不是靠**区分性片段**被点名的。

        片段要同时满足三条：

        1. **够长**：至少 2 个字，且不短于卡片名的一半 —— 「说明」能认出
           「交接说明」，但「卡」认不出任何一张卡片；
        2. **在句子里出现**；
        3. **别的卡片没有**：当前草稿里没有第二张卡片的任何一个名字含这个
           片段 —— 有的话它就不区分，认出来也是猜。

        判据就地写成表达式：这个函数会被既有单测单独抽进沙箱跑，
        沙箱里只有它原有的依赖 —— 少一个符号就直接抛错。
        """
        component = region.get("component") or {}
        metric = component.get("metric") or {}
        own_names = [
            str(item).strip()
            for item in (
                region.get("id"), region.get("name"),
                component.get("title"), metric.get("label"),
            )
            if item and str(item).strip()
        ]
        other_names: list[str] = []
        for other, _ancestors in iter_regions(draft):
            if not isinstance(other, dict):
                continue
            if str(other.get("id") or "") == str(region.get("id") or ""):
                continue
            other_component = other.get("component") or {}
            other_metric = other_component.get("metric") or {}
            for item in (
                other.get("id"), other.get("name"),
                other_component.get("title"), other_metric.get("label"),
            ):
                if item and str(item).strip():
                    other_names.append(str(item).strip())
        for name in own_names:
            name_len = len(name)
            for start in range(name_len):
                for end in range(name_len, start, -1):
                    fragment = name[start:end]
                    if len(fragment) < 2 or len(fragment) * 2 < name_len:
                        continue
                    if fragment not in text:
                        continue
                    if any(fragment in other for other in other_names):
                        continue
                    return True
        return False

    @staticmethod
    def _reference_is_reliable(reference, context) -> bool:
        """这次解析出来的目标是否可信到可以直接执行修改。

        * 序数 / 指代词：必须依赖「用户实际看到的可见顺序」，
          所以要求前端回传了 visibleRegionIds，且里面没有失效 ID
          （草稿变过，顺序对不上，得重新核对）。
        * 精确名称 / 选中卡片：名字和选中项本身就是可靠锚点，
          不要求前端回传可见顺序。
        """
        if reference.status != "RESOLVED":
            return False
        if reference.reason in ORDER_DEPENDENT_REASONS:
            return bool(context.visibleRegionIds) and not reference.staleRegionIds
        return True

    def _apply_rule_caliber_menu(
        self, request: AgentRequest, response: AgentResponse, rule_plan: Any | None,
    ) -> AgentResponse:
        """把**口径澄清**的选项换成**规则层**的候选（工单 #66）。

        模型自造的选项（比如 ``pc_energy_abs`` 这种 slug）既过不了菜单
        闸门（闸门只认 ``value``），也命中不了规则层的口径匹配（按候选
        **显示名**子串匹配）—— 用户无论选 ``value`` 还是 ``label`` 都
        解不开这一轮。

        **四个条件同时成立才替换**：

        1. 规则层这份计划的目录外候选确实是 ``ambiguous``（含义不清）；
        2. 这个问题就是**口径澄清**（``template_edit_clarification``）；
        3. 这个问题确实带选项（没有选项就不该凭空造一个菜单）；
        4. **模型这一轮问的就是口径** —— 模型自己声明的意图
           （``debug.editingIntent``）是 ``ADD_SECTION`` 或 ``CHANGE_METRIC``。

        **为什么要有第 4 条**（独立复核 F-7）：模型的**所有**澄清都用
        同一个 ``question.id``（``agentscope_report_agent.ask()``），
        光看 id **区分不出**口径与粒度 / 时间窗 / 参考对象 / 展示形式
        → 曾经出现过「请选择这张卡片的时间粒度：」配着「耗电量 / 占比 /
        功率」，用户点下去被当成口径答案、**粒度丢失**。模型问什么由
        模型决定，服务端**不可预先假定**。

        其余澄清路径（粒度 / 范围 / 参考对象等）**一律不动** —— 选项、
        问句、回复都保持模型给的。

        **接管时问句与选项同源成对替换**（F-7）：只换选项会让问句与选项
        打架 → 选项与**问句**（``question.prompt`` 与 ``response.reply``）
        一起换成规则层那一句口径问句，两者出自同一份规则候选。
        """
        if rule_plan is None:
            return response
        operation = getattr(rule_plan, "operation", None)
        metric_candidate = getattr(operation, "metricCandidate", None) or {}
        if not isinstance(metric_candidate, dict):
            return response
        if str(metric_candidate.get("status") or "") != "ambiguous":
            return response
        intent = str(getattr(operation, "metricIntent", "") or "").strip()
        # 口径问句与口径选项**成对**、**同出一源**（F-7）。
        menu = ambiguous_caliber_menu(intent)
        options = list(menu.get("options") or [])
        question_text = str(menu.get("question") or "")
        if not options or not question_text:
            return response
        # 条件 4：模型这一轮问的是不是**口径**。
        editing_intent = str(
            ((response.debug or {}).get("editingIntent") or "")
        ).strip()
        if editing_intent not in CALIBER_INTENTS:
            return response
        replaced = False
        for question in response.questions:
            if question.id != "template_edit_clarification" or not question.options:
                continue
            question.options = [
                QuestionOption.model_validate(item) for item in options
            ]
            # 问句与选项**同源**：一起换，永不打架（F-7）。
            question.prompt = question_text
            replaced = True
        if replaced:
            response.reply = question_text
            logger.info(
                "[agent.chat] step=caliber_menu_replaced conversationId=%s "
                "intentLength=%d options=%s",
                request.conversationId,
                # 指标意图是**从用户原话里摘出来的词**，不进日志（#61 AC#1）：
                # 只留长度；选项值是规则层的封闭词表（耗电量 / 占比 / 功率），
                # 不是用户原话，可以记。
                len(intent),
                [item["value"] for item in options],
            )
            response.debug = {
                **(response.debug or {}),
                "caliberMenuSource": "rule_candidates",
            }
        return response

    def _attach_edit_step(self, session_key: str, response: AgentResponse) -> None:
        """这一步还在的话，把它**带回**响应。

        说不清 / 技术失败之后，这一步**不能**悄悄结束：用户还没说完，
        普通聊天也不能因此被放开。把这张卡带回响应 → 前端继续锁着、
        还能在同一张输入里补充；``_remember_choice`` 也会把它重新落成
        权威记录（刷新后仍然受限）。
        """
        step = self._current_edit_step(session_key)
        if step is None:
            return
        if any(
            question.stepId == step.stepId
            for question in (response.questions or [])
        ):
            return
        menu = next((q for q in (response.questions or []) if q.selectionOnly and q.options), None)
        if menu is not None:
            # Keep one answer surface and persist the same authoritative step.
            combined = step.model_copy(update={
                "prompt": menu.prompt,
                "expects": menu.expects,
                "options": menu.options,
                "selectionOnly": True,
                "allowRestart": menu.allowRestart,
                "allowsOther": True,
                "otherLabel": "其他",
            })
            response.questions = [combined if q is menu else q for q in response.questions]
            return
        response.questions = [*(response.questions or []), step]

    def _target_conflict_response(
        self,
        request: AgentRequest,
        candidate_region_id: str,
        reference_region_id: str,
        *,
        reference_text: str,
        options: list[Any] | None = None,
    ) -> AgentResponse:
        """候选目标与**用户指到的对象**对不上 → 给一张「改哪一张」的 Dropdown。

        反馈 F02-03：原来这里直接抛「可见卡片顺序或目标尚未确认」，
        用户只拿到一句笼统失败、页面上没有可点的入口，只能干等。

        现在给的是一张**可执行**的下拉：

        • 选项值 = 当前草稿的**稳定区域 ID**（契约：选项绑定稳定区域 ID，
          不能按旧数组位置或名称猜目标）；
        • 用户选中后前端把 ``value`` 原样发回来（``sendMessage(select.value)``），
          服务端按 ID 认目标，不再按句子猜（见 :meth:`_explicit_region_choice`）；
        • 原始要求留在 ``collectedInfo.pendingEditRequest``：下一轮按**用户
          选定的目标**重新推这份修改；
        • **草稿一个字节都没动**，候选也没有落库 —— 失败保护照旧。
        """
        labels: dict[str, str] = {}
        for option in options or []:
            value = str(getattr(option, "value", "") or "")
            if value:
                labels[value] = str(getattr(option, "label", "") or value)
        ordered: list[str] = []
        for region_id in (candidate_region_id, reference_region_id):
            if region_id and region_id not in ordered:
                ordered.append(region_id)
        if not ordered:
            ordered = [candidate_region_id or reference_region_id]
        choice_options = [
            QuestionOption(
                value=region_id,
                label=labels.get(region_id, region_id),
                description=region_id,
            )
            for region_id in ordered if region_id
        ]
        if not choice_options:
            return self._edit_notice(
                request, "这句话的目标没能确定，草稿没有变化；请重新说明要改哪一块。"
            )
        # 原始要求留到下一轮：用户选完目标，按这个要求重新推修改。
        if reference_text:
            request.collectedInfo["pendingEditRequest"] = reference_text
        names = "、".join(
            labels.get(region_id, region_id) for region_id in ordered
        )
        question = AgentQuestion(
            id="edit_target_clarification",
            prompt="你要改的是哪一张卡片？",
            expects="SINGLE_CHOICE",
            options=choice_options,
            selectionOnly=True,
        )
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.USER_EDITING_TEMPLATE,
            reply=(
                f"这句话里有两个可能的目标（{names}），我还没法确定你要改哪一张。"
                "草稿没有变化，也没有生成待接受的修改计划。"
                "请从下面的下拉框选一张，选完我按你的原话重新出一份候选。"
            ),
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportDefinitionDraft=request.snapshots.reportDefinition,
                reportPolicyDraft=request.snapshots.reportPolicy,
            ),
            questions=[question],
            uiActions=["ask_template_edit_detail"],
            debug={
                "editOutcome": "clarification",
                "editingIntent": (request.collectedInfo or {}).get("editingIntent")
                or "UNKNOWN",
                "editingTargetRegionId": candidate_region_id or None,
                "targetConflict": {
                    "candidateRegionId": candidate_region_id or None,
                    "referenceRegionId": reference_region_id or None,
                },
            },
        )

    def _finalize_template_edit(
        self, request: AgentRequest, response: AgentResponse
    ) -> AgentResponse:
        """把业务 Agent 的候选落到服务端，并限制同一项修改的追问次数。"""
        if response.state != AgentState.USER_EDITING_TEMPLATE:
            return response
        session_key = current_session_key() or request.conversationId
        raw = (response.debug or {}).get("pendingEditPlan")
        if raw is not None:
            # **统一读取**：候选登记核对的草稿现场 = 试做的同一份工作区
            # 读取。绑定但读不到 → 明确失败，草稿一字不动。
            from app.services.edit_item_service import (
                DraftReadError,
                read_bound_draft,
            )

            try:
                bound = read_bound_draft(session_key)
            except DraftReadError as exc:
                notice = self._edit_notice(
                    request, f"{exc}本轮修改没有执行。", code=DraftReadError.code
                )
                self._attach_edit_step(session_key, notice)
                return notice
            try:
                candidate = PendingEditPlan.model_validate({
                    **raw,
                    "projectId": request.context.projectId,
                    "subjectRef": request.context.subjectRef,
                    "subjectId": request.context.subjectId,
                })
                if bound is not None:
                    # **工作区即权威**：版本核对只对**工作区编辑版本** ——
                    # 快照/客户端带的 ``metadata.revision`` 是页面展示戳，
                    # 与工作区版本是两个口径（实测 trace_da494a1de54043cd：
                    # 候选带 1、快照停 0，被误判「草稿变了」）。
                    draft = bound.definition
                    current_revision = bound.revision
                    stored = None
                else:
                    # 未绑定草稿的老会话：既有兼容口径（快照定义 + 它的
                    # metadata.revision），一个字不改。
                    draft = request.snapshots.reportDefinition
                    current_revision = self._draft_revision(draft)
                    record = session_service.repository.get_session(session_key)
                    stored = (record.snapshot or {}).get("definition") if record else None
                plan = EditPlan.model_validate(raw["editPlan"])
                # 能力格式的计划：intent 是 UNKNOWN（它不是某一种旧意图），
                # 目标由「这一件事的主目标」给出 —— 按能力格式的口径校验。
                capability_plan = getattr(plan, "is_capability_plan", False)
                if (
                    draft is None
                    or candidate.draftRevision != current_revision
                    or (
                        bound is None
                        and isinstance(stored, dict)
                        and candidate.draftRevision != self._draft_revision(
                            ReportDefinitionDraft.model_validate(stored)
                        )
                    )
                    or candidate.targetRegionId != plan.target.regionId
                    or plan.needsClarification
                    or (plan.intent == EditIntent.UNKNOWN and not capability_plan)
                ):
                    raise ValueError("候选计划与当前草稿不一致")
                reference_text = request.collectedInfo.get("pendingEditRequest") or request.message
                reference = resolve_visible_reference(
                    reference_text, draft.regions,
                    visible_region_ids=request.context.visibleRegionIds,
                    selected_region_id=request.context.selectedRegionId,
                    history_region_id=self._history_region_id(request),
                )
                if reference.status != "NOT_FOUND" and (
                    reference.regionId != candidate.targetRegionId
                    or not self._reference_is_reliable(reference, request.context)
                ):
                    # **消息里点了名**的对象，和候选的**动作目标**可以不是同一个：
                    # 「把『设备耗电排名』移入『能耗概览』」点了**两个**对象 ——
                    # 动作目标是前者，参照对象是后者。按"名字对不上"就拒，
                    # 等于把这类操作整个堵死（T06）。
                    #
                    # 所以：**候选的目标本身被点名**时，候选说了算
                    # （名字是可靠锚点）；只有"序数 / 指代"这类
                    # **顺序型**参照对不上才拒 —— 那才是"顺序变了、
                    # 目标可能选错"的真实风险。
                    #
                    # 候选**没有目标区域**时不是冲突：它要改的是**新建**的那一块
                    # （能力格式的 ``target.ref``），不碰任何已有卡片 ——
                    # 「单独增加一个总告警数指标」就是这一类，句子里出现的
                    # 「总告警数」是**要新建的指标**，不是要改的卡片（反馈 F02-05）。
                    if (
                        candidate.targetRegionId
                        and not self._target_is_named_in_message(
                            candidate.targetRegionId, draft, reference_text
                        )
                        and not _plan_targets_report_only(plan)
                    ):
                        # 目标对不上：**不要**只回一句笼统失败（反馈 F02-03）。
                        # 给一张「改哪一张」的 Dropdown：选项值 = 当前草稿的
                        # 稳定区域 ID，用户选完下一轮就按那个 ID 认目标。
                        # 草稿一个字节都没动，候选也没有落库。
                        return self._target_conflict_response(
                            request,
                            candidate.targetRegionId,
                            reference.regionId,
                            reference_text=reference_text,
                            options=reference.options,
                        )
            except (KeyError, TypeError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else "计划字段不完整"
                notice = self._edit_notice(
                    request, f"{reason}，草稿没有变化；请重新说明可执行的修改。"
                )
                # 候选没能落库 = 这一步**还没结束**：把这一步带回响应，
                # 用户还能在同一张专用输入里补充（普通聊天继续锁着）。
                self._attach_edit_step(session_key, notice)
                return notice
            # **纠正 / 补充**同一件事：旧候选**立即失效**，新候选顶上来。
            #
            # 这里用「保存并替换」而不是「保留首份」：纠正后的候选是
            # 这一件事的**新**结论，旧 planId 不再存在 → 旧候选不可再接受
            # （接受时按 planId 比对，对不上直接拒绝）。
            is_continuation = bool(
                request.collectedInfo.get("editItemContinuation")
            )
            if not execution_current(request.messageId):
                # 本轮已被新执行（续跑）取代：候选、现场一个字节都不写。
                return self._edit_notice(
                    request,
                    "这一轮已经被新的执行接手，这次的结果没有写入；"
                    "请看当前页面上的待确认卡。",
                    code="EXECUTION_SUPERSEDED",
                )
            # **绑定权威草稿**（验收 R01 + 版本/候选共用链路）：候选记录它
            # 属于哪份草稿对象、基于工作区的哪个版本、哪份内容指纹生成 ——
            # 这些值**来自试做时刻**（随已校验的操作清单传递），这里只核对
            # 「试做之后工作区没变」，**不再重读**工作区来盖新版本。
            candidate_draft_id = self._current_draft_id(session_key)
            candidate_workspace_revision = None
            candidate_ws_definition = None
            recorded_ws_revision = candidate.workspaceRevision
            if bound is not None:
                candidate_draft_id = bound.draft_id
                candidate_workspace_revision = bound.revision
                candidate_ws_definition = bound.definition.model_dump(mode="json")
                recorded_ws_value = (
                    int(recorded_ws_revision) if recorded_ws_revision is not None else None
                )
                if (
                    recorded_ws_value is not None
                    and recorded_ws_value != candidate_workspace_revision
                ):
                    # 试做之后工作区变了（并发提交 / 撤销 / 重做 / 换草稿）：
                    # 旧结果按**冲突**处理 —— 即使内容被撤销回相同，也尊重
                    # 已变化的版本，不把旧计划重绑到最新版本上。
                    notice = self._edit_notice(
                        request,
                        "试做之后草稿又变化了（版本 "
                        f"{recorded_ws_value} → {candidate_workspace_revision}），"
                        "这次候选没有登记；请看当前页面上的最新草稿，"
                        "把要改的地方再说一次。",
                        code="DRAFT_REVISION_CONFLICT",
                    )
                    self._attach_edit_step(session_key, notice)
                    return notice
            elif candidate_draft_id:
                ws_state = draft_workspace.load_draft(candidate_draft_id)
                if ws_state is not None:
                    candidate_workspace_revision = ws_state.revision
                    candidate_ws_definition = ws_state.definition
            candidate.draftId = candidate_draft_id or ""
            candidate.workspaceRevision = candidate_workspace_revision
            # **内容指纹**：候选基于哪份定义生成（排除版本号）。绑定草稿时
            # 用**统一读取**的那份（与试做同一份）；未绑定的首轮候选沿用
            # 请求快照的定义作为基线内容指纹。指纹对基线盖号免疫，
            # 接受时精确检测「别的窗口改过内容」。
            basis_definition = candidate_ws_definition or draft
            candidate.basisFingerprint = (
                self._definition_fingerprint(basis_definition)
                if basis_definition is not None
                else ""
            )
            if is_continuation:
                active = session_service.save_pending_plan(session_key, candidate)
            else:
                active = session_service.save_pending_plan_if_absent(
                    session_key, candidate
                )
            if active.planId != candidate.planId:
                # 已有一张待确认卡（20261123 重构 01：当前会话一次只有一张）：
                # 这条新要求**排队**，等当前卡确认或取消后接着处理。
                queued = session_service.enqueue_edit_request(
                    session_key,
                    text=str(
                        request.collectedInfo.get("pendingEditRequest")
                        or request.message or ""
                    ),
                    draft_id=self._current_draft_id(session_key) or "",
                    message_id=str(request.messageId or ""),
                )
                response.reply = (
                    "已有一份待确认的修改。这条要求我先记下"
                    f"（第 {len(session_service.list_queued_requests(session_key))} 条排队），"
                    "当前卡确认或取消后接着处理。"
                )
                response.debug["editingTargetRegionId"] = active.targetRegionId or None
                response = self._attach_queue_info(response, session_key)
                request.collectedInfo.pop("pendingEditRequest", None)
                request.collectedInfo.pop("pendingEditTimeAnchor", None)
                request.collectedInfo.pop("editItemContinuation", None)
                response.uiActions = list(response.uiActions or []) + [
                    "queued_edits_pending"
                ]
                return response
            # 这里**不**清澄清计数（契约表 §7.2、规格第 19 条）：
            # 候选计划落库不是新任务，随后的**局部调整**不重置额度。
            # 换一件事（额度键变了）才由 record_clarification 自然重开。
            #
            # 顺手记住这件事的**用户原话**：接受是另一次请求，那时
            # ``collectedInfo`` 已经被清掉，原话取不回来了。
            session_service.remember_edit_request_text(
                session_key,
                str(request.collectedInfo.get("pendingEditRequest") or request.message or ""),
            )
            request.collectedInfo.pop("pendingEditRequest", None)
            request.collectedInfo.pop("pendingEditTimeAnchor", None)
            request.collectedInfo.pop("editItemContinuation", None)
            # **候选登记事实进追踪**（验收 08）：规则路径的候选在这里落库，
            # 不经过 ReAct 的 submit_edit_plan 工具 —— 不记这条事件，
            # 五步摘要的「处理结果」就会对一张真实待确认的卡写「未生成」。
            try:
                edit_trace_service.record(
                    edit_trace_service.STAGE_CANDIDATE,
                    name="candidate_registered",
                    candidateRegistered=True,
                    planId=str(active.planId or ""),
                    phase=edit_trace_service.PHASE_CANDIDATE,
                    params={
                        "targetRegionId": str(active.targetRegionId or ""),
                        "draftRevision": int(active.draftRevision or 0),
                    },
                )
            except Exception:  # noqa: BLE001 — 记录失败不影响候选落库
                pass
            response.domainObjects.pendingEditPlan = PendingEditPlan(
                planId=active.planId,
                draftRevision=active.draftRevision,
                targetRegionId=active.targetRegionId,
                operations=active.operations,
                summary=active.summary,
                createdAt=active.createdAt,
                # 统一确认卡字段随候选透传（20261123 重构 05）。
                targetLabel=(active.model_extra or {}).get("targetLabel", ""),
                changeSummary=(active.model_extra or {}).get("changeSummary", ""),
                planFormat=(active.model_extra or {}).get("planFormat", ""),
                # **草稿身份**随响应公开（版本与候选确认共用链路）。
                draftId=active.draftId,
                workspaceRevision=active.workspaceRevision,
                basisFingerprint=active.basisFingerprint,
            )
            response.questions = [self._pending_edit_question(
                placeholder=plan.intent == EditIntent.ADD_METRIC,
            )]
            response.debug.pop("pendingEditPlan", None)
            return response

        if (response.debug or {}).get("editOutcome") == "answer":
            # 工单 #58（规格第 14、19 条）：咨询与普通回复**不重置**澄清额度。
            # 额度按「事项」计，同一件事的补充回答接着上一轮算；
            # 换一件事才由键的变化重新计数，这里不再替它清零。
            request.collectedInfo.pop("pendingEditRequest", None)
            request.collectedInfo.pop("pendingEditTimeAnchor", None)
            # 这一轮**只回答、没有候选** —— 但这一步**还没结束**：
            # 用户在受限输入里提的是一句话，服务端查证后回了一段说明，
            # 没有产生修改计划，也没有替用户接受任何东西。
            #
            # 所以要把这张卡带回响应（用户还在同一张专用输入里，
            # 普通聊天继续锁着）。不带回的话，响应里就没有这张卡，
            # 前端只好自己去问服务端要 —— 拿到后**再画一张**，
            # 用户看到的就是「回答完了又跳出一张『请描述你想怎样修改
            # 当前草稿』」（用户现场截图）。
            self._attach_edit_step(session_key, response)
            return response

        if response.error is not None:
            # 技术失败（验收 R 修正，20261125）：**不再重建受限输入卡**。
            # 旧路径失败后重新挂一张 input_and_menu 的步骤卡 —— 聊天与
            # 顶部按钮全被锁死（实测：试做失败后「重新生成」点不动），
            # 与「草稿出来就能直接聊」冲突。新契约：失败回复说清原因，
            # 聊天保持可用，用户直接再说一次要改什么；顶部按钮照常可点。
            # 本轮开始前的候选现场照旧由路由层恢复（可重试）。
            response.questions = [
                question
                for question in (response.questions or [])
                if question.stepKind != STEP_KIND_EDIT_REQUEST
            ]
            return response
        is_clarification = (
            (response.debug or {}).get("editOutcome") == "clarification"
            or bool(((response.debug or {}).get("editPlan") or {}).get("needsClarification"))
            or any(
                question.id in {"template_edit_clarification",
                                "compilation_grain", "edit_time_clarification",
                                "edit_reference_clarification"}
                for question in response.questions
            )
        )
        if not is_clarification:
            return response
        prior = request.collectedInfo.get("pendingEditRequest")
        intent = (response.debug or {}).get("editingIntent") or "UNKNOWN"
        target = (response.debug or {}).get("editingTargetRegionId") or ""
        current = session_service.load_clarification(session_key)
        key = _derive_clarification_key(
            intent=intent,
            target=target,
            prior_key=current.key if current else None,
            prior_pending=bool(prior),
        )
        if not session_service.can_ask_clarification(session_key, key=key):
            # 一轮之后仍缺安全目标（规格第 18 条）：保留当前报告，给**非阻塞**
            # 说明与可选替代 —— 不猜目标、不造空计划、不继续循环强制询问。
            #
            # 文案**按事实分两种**（契约表 §8 不变量 8「宁可少说，不许说假话」）：
            #   - 目标**还没定下来** → 说「还是没能确定」；
            #   - 目标**已经定下来**、只是这个改法行不通 → 说实话：额度用完了，
            #     这一轮不再追问，真正的原因就是下面那句原因（照原样引用，
            #     不改写、不总结）—— 用户明明点名了卡片，同一条回复里再说
            #     「还是没能确定」是自相矛盾。
            if target:
                head = (
                    f"这项修改我已经追问过 {MAX_CLARIFICATION_ROUNDS} 轮，"
                    "澄清额度用完了，这一轮不再追问："
                )
            else:
                head = (
                    f"这项修改我已经追问过 {MAX_CLARIFICATION_ROUNDS} 轮，"
                    "还是没能确定："
                )
            response.reply = (
                head
                + f"{response.reply}"
                + "当前报表保持原样，草稿没有修改，也没有替你接受任何改动。"
                + "你可以选一种继续方式："
                + "".join(DELEGATION_ALTERNATIVES)
            )
            response.questions = []
            response.uiActions = ["template_edit_clarification_limit"]
            # 这一步**结束**了 → 这一步的锁也要跟着结束。
            #
            # 额度用尽时「普通聊天可以重新开」（契约表 §7.4）—— 那就得
            # **真的把锁解开**：旧的追问卡还挂在 ``pending_choice`` 上的话，
            # 下一条修改请求会被「必须在菜单里选」挡住（实测：追问额度用尽
            # 之后，后面所有修改请求都被当成「不在菜单里」拒绝，用户完全
            # 走不下去）。
            session_service.stage_pending_choice(session_key, None)
            # 这一件事的额度已经用尽：**不要**把「上一轮在追问什么」继续留在
            # collectedInfo 里，否则下一轮的「继续接上一句」会一直贴着
            # 这件已经结束的事，新事项反而被旧事项的上下文缠住。
            request.collectedInfo.pop("pendingEditRequest", None)
            request.collectedInfo.pop("pendingEditTimeAnchor", None)
            # 这一轮把目标解析出来了 → **把已解析的目标写回额度键**
            # （契约表 §7.4）：键从「意图:」变成「意图:目标卡片」。
            # 轮次**照旧带着**（这一轮没有真的把追问抛出去，不该 +1；
            # 契约表 §7.4「只有真的问出去了才算消耗」），也不因换键归零。
            # 效果：同一件事再说一遍 → 派生出的键与库里的键一致 → 轮次已是 1
            # → 被挡住，不再被追问第二轮；换另一张卡片 → 键不同 → 轮次从 0 起
            # → 仍能重新追问一轮。
            resolved_key = (
                f"{intent}:{target}" if target and intent != "UNKNOWN" else key
            )
            session_service.record_clarification(
                session_key,
                key=resolved_key,
                outcome=CLARIFICATION_KEY_UPDATED,
            )
            # 额度用完 = 这一件事**结束**了：这一步不再是「同一步的补充」，
            # 普通聊天可以重新开（步骤不带走）。
            return response
        session_service.record_clarification(
            session_key, key=key, question=response.reply
        )
        if not prior:
            request.collectedInfo["pendingEditRequest"] = request.message
        # 说不清 = 这一步**还没结束**：把受限输入那张卡带回响应，
        # 用户在同一张专用输入里补充，普通聊天继续锁着。
        self._attach_edit_step(session_key, response)
        return response

    def _button_request_prompt(
        self, request: AgentRequest, message: str, *, session_key: str
    ) -> AgentResponse | None:
        """聊天里的按钮请求与「就这样吧」：只提示入口，不代替操作。

        20261123 重构 05 §1：保存、重新开始由顶部按钮触发，聊天收到这两个
        请求时提示按钮位置；「就这样吧」提示点击当前确认卡；继续校验提示
        暂未开放。这类轮次**不改业务状态**、不动待确认候选。
        """
        text = str(message or "").strip()
        if not text:
            return None
        compact = text.replace(" ", "").replace("。", "").replace("！", "")
        pending_plan = None
        try:
            pending_plan = session_service.load_pending_plan(session_key)
        except Exception:  # noqa: BLE001 — 读不到当没有
            pending_plan = None
        has_candidate = pending_plan is not None
        # 保存草稿
        if compact in {"保存草稿", "保存", "保存一下", "保存报表"} or (
            compact.startswith("保存") and "草稿" in compact
        ):
            return self._button_hint_response(
                request,
                "请点击报表上方的「保存草稿」按钮，由你确认后才会保存。"
                "聊天里说保存不会直接保存，草稿内容也没有变化。",
                ui_actions=["template_editing", "prompt_save_button"],
            )
        # 重新开始 / 重新生成
        if compact in {"重新开始", "重新生成", "重做", "从头再来"}:
            return self._button_hint_response(
                request,
                "请点击报表上方的「重新生成」按钮：它会作废当前的待确认修改"
                "和排队的要求，回到可以输入新需求的状态。"
                "已生成的草稿和历史会保留。",
                ui_actions=["template_editing", "prompt_regenerate_button"],
            )
        # 继续校验（占位）
        if "校验" in compact and any(
            word in compact for word in ("继续", "进入", "开始", "下一步", "发起")
        ):
            return self._button_hint_response(
                request,
                "「进入后续校验」功能暂未开放：目前草稿确认后还不能发起校验"
                "与预览。你可以继续用对话修改草稿。",
                ui_actions=["template_editing", "prompt_validation_unavailable"],
            )
        # 就这样吧 → 提示点确认卡
        if has_candidate and compact in {
            "就这样吧", "就这么吧", "就这样", "可以了", "行", "好的",
            "确认", "确认吧", "行就这样吧", "就这样",
        }:
            return self._button_hint_response(
                request,
                "好的 —— 请点击上方修改确认卡里的「确认修改」，"
                "我才会把这份改动应用到右侧草稿。聊天里说确认不会代替你点击。",
                ui_actions=["template_editing", "pending_edit_plan"],
            )
        return None

    def _button_hint_response(
        self, request: AgentRequest, message: str, *, ui_actions: list[str]
    ) -> AgentResponse:
        record = session_service.repository.get_session(
            current_session_key() or request.conversationId
        )
        state = AgentState(record.state) if record else None
        stored_snapshot = record.snapshot or {} if record else {}
        stored_draft = stored_snapshot.get("definition")
        return AgentResponse(
            conversationId=request.conversationId,
            state=state or AgentState.USER_EDITING_TEMPLATE,
            reply=message,
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportDefinitionDraft=(
                    ReportDefinitionDraft.model_validate(stored_draft)
                    if isinstance(stored_draft, dict)
                    else request.snapshots.reportDefinition
                ),
            ),
            uiActions=list(ui_actions),
            turnKind=TURN_KIND_QUERY_ANSWER,
        )

    # ---------- 排队修改要求（20261123 重构 01）----------

    #: 「好用方案2」「好 用方案2」「方案 3」「就用方案一」这类**短**编号
    #: 选择。前缀词可连用（「好」「用」分开说很常见）；整句匹配（不超过
    #: 20 字）：长句里出现「方案2」不是编号选择。
    _PLAN_SELECT_PATTERN = re.compile(
        r"^(?:(?:好的?|好呀|好啊|行|可以|嗯+|对|是的?|ok|OK|就要|就要用|用|选用|选|按|就按|同意|我选|我要)"
        r"[，,、。！!～~\s]*)*"
        r"方案\s*([0-9０-９]+|[一二三四五六七八九十]+)"
        r"[。！!～~\s]*$"
    )

    def _resolve_plan_option_selection(
        self, request: AgentRequest, session_key: str
    ) -> AgentResponse | dict[str, Any] | None:
        """解析「好 用方案2」这类**跨轮编号选择**（05 整改 1 / 2）。

        返回：
        - ``None``：这句不是编号选择（交给通用流程）；
        - ``AgentResponse``：编号不存在 / 有歧义 / 选项已失效 —— 当场追问，
          草稿保持原样，不生成候选；
        - ``dict``：唯一命中 —— 带编号、完整含义与相关草稿对象。
        """
        message = str(request.message or "").strip()
        if not message or len(message) > 20:
            return None
        match = self._PLAN_SELECT_PATTERN.match(message)
        if match is None:
            return None
        if (
            request.snapshots.reportDefinition is None
            and not self._current_draft_id(session_key)
        ):
            return None
        number = session_service_normalize_plan_number(match.group(1))
        if number is None:
            return None
        options_doc = session_service.load_plan_options(session_key)
        if options_doc is None:
            # 没有可用方案：不是编号选择场景，交给通用流程。
            return None
        # **有效性**：草稿内容（指纹优先，版本兜底）与选项给出时不一致
        # = 选项已失效 —— 追问，不拿旧选项硬编。
        stale = False
        identity = self._bound_draft_identity()
        recorded_fingerprint = str(options_doc.get("basisFingerprint") or "")
        recorded_revision = options_doc.get("workspaceRevision")
        if identity is not None:
            if (
                recorded_fingerprint
                and str(identity.get("basisFingerprint") or "") != recorded_fingerprint
            ):
                stale = True
            elif (
                not recorded_fingerprint
                and recorded_revision is not None
                and int(recorded_revision) != int(identity.get("workspaceRevision") or 0)
            ):
                stale = True
        options = [
            dict(item) for item in (options_doc.get("options") or [])
            if isinstance(item, dict)
        ]
        valid_numbers = sorted({
            int(item.get("number") or 0) for item in options
            if int(item.get("number") or 0) > 0
        })
        if stale:
            return self._plan_option_followup(
                request,
                "之前给出的那组方案已经随草稿变化失效了，不能再按编号直接选。"
                "请重新说明想怎么改，我会先出新的待确认候选。",
                options=None,
            )
        matching = [
            item for item in options
            if int(item.get("number") or 0) == number
        ]
        if not matching:
            listing = "、".join(f"方案{n}" for n in valid_numbers) or "没有可用方案"
            return self._plan_option_followup(
                request,
                f"上一轮给出的编号是{listing}，没有「方案{number}」。"
                "请告诉我要用哪一个方案，或者直接说想怎么改。",
                options=[
                    item for item in options
                    if int(item.get("number") or 0) > 0
                ] or None,
            )
        if len(matching) > 1:
            # 编号重复（理论不应发生）：按歧义处理，追问。
            return self._plan_option_followup(
                request,
                f"「方案{number}」对上了不止一项，请说明你指的是哪一个。",
                options=matching,
            )
        selected = matching[0]
        selected["sourceMessageId"] = str(options_doc.get("sourceMessageId") or "")
        return selected

    def _plan_option_followup(
        self, request: AgentRequest, reply: str,
        *, options: list[dict[str, Any]] | None,
    ) -> AgentResponse:
        """编号选择解不开时的**当场追问**（05）：草稿保持原样，不出候选。

        带上一轮仍然有效的选项作为可点选项（值就是可解析的「用方案N」），
        让用户一次点选就能回到解析链。
        """
        questions: list[AgentQuestion] = []
        if options:
            questions = [
                AgentQuestion(
                    id="plan_option_clarification",
                    prompt="请选择要用的方案：",
                    expects="SINGLE_CHOICE",
                    selectionOnly=False,
                    lockScope=LOCK_SCOPE_NONE,
                    options=[
                        QuestionOption(
                            value=f"用方案{int(item.get('number') or 0)}",
                            label=(
                                f"方案{int(item.get('number') or 0)}："
                                f"{str(item.get('text') or '')[:60]}"
                            ),
                        )
                        for item in options
                        if int(item.get("number") or 0) > 0
                    ],
                )
            ]
        response = self._edit_notice(
            request, reply,
            ui_actions=["plan_option_clarification"],
            questions=questions,
        )
        return response

    def _candidate_lock_notice(
        self,
        request: AgentRequest,
        session_key: str,
        pending_plan: PendingEditPlan,
        *,
        from_queue: bool = False,
    ) -> AgentResponse:
        """有效候选待确认时，**拒绝**底部普通聊天（20261130 第二次手动验收 03）。

        - 拒绝发生在咨询 / 修改路由**之前**：不入队、不产生候选、不改草稿；
        - 队列保持原样（旧队列不再自动接续，确认 / 取消后由用户手动发下一条）；
        - 原卡随响应带回：页面据此保持这张卡和输入锁。
        """
        target_label = str((pending_plan.model_extra or {}).get("targetLabel") or "").strip()
        card_desc = target_label or "待确认的修改"
        reply = (
            "请先处理上方的修改卡：当前有一份待确认的修改"
            f"（{card_desc}）。确认、取消、纠正和提问都在那张卡上；"
            "处理完这张卡就能继续在这里输入。"
        )
        if from_queue:
            reply = (
                "这条是之前排队的要求；现在排队的要求不再自动执行，"
                "请先处理上方的修改卡，之后再手动发送。" + "\n" + reply
            )
        response = self._edit_notice(
            request,
            reply,
            code="EDIT_CARD_PENDING",
            ui_actions=["pending_edit_plan", "edit_card_pending"],
        )
        response.domainObjects.pendingEditPlan = PendingEditPlan(
            planId=pending_plan.planId, draftRevision=pending_plan.draftRevision,
            targetRegionId=pending_plan.targetRegionId, operations=pending_plan.operations,
            summary=pending_plan.summary, createdAt=pending_plan.createdAt,
            targetLabel=(pending_plan.model_extra or {}).get("targetLabel", ""),
            changeSummary=(pending_plan.model_extra or {}).get("changeSummary", ""),
            draftId=pending_plan.draftId,
            workspaceRevision=pending_plan.workspaceRevision,
            basisFingerprint=pending_plan.basisFingerprint,
        )
        return response

    async def _handle_candidate_question(
        self,
        request: AgentRequest,
        session_key: str,
        pending_plan: PendingEditPlan,
    ) -> AgentResponse:
        """确认卡上的「提问」：按**这份候选**和当前草稿回答（03 整改 2）。

        - 卡身份先核对：旧卡的提问不回答当前候选（旧卡已失效）；
        - 只依据**已核验的试做事实**与当前草稿回答 —— 走只读查询链
          （queryMode），草稿、候选内容与待确认状态保持原样；
        - 答复关联回同一张卡（``cardAskPlanId``），候选继续等待确认。
        """
        submitted_plan_id = str(getattr(request.context, "pendingPlanId", "") or "").strip()
        if submitted_plan_id and submitted_plan_id != str(pending_plan.planId):
            return self._edit_notice(
                request,
                "这张卡对应的修改已经不是当前待确认的那份（旧卡提问不生效），"
                "草稿没有变化。请看页面上最新的确认卡。",
                code="EDIT_PLAN_NOT_CURRENT",
            )
        # **版本核对**：候选基于的草稿已经变化（别的窗口确认 / 撤销）时，
        # 这张卡已过期 —— 不再按旧候选回答，也不改任何东西。
        try:
            from app.services.edit_item_service import read_bound_draft

            bound = read_bound_draft(session_key)
        except Exception:  # noqa: BLE001 — 读不到就按未绑定口径
            bound = None
        if (
            bound is not None
            and pending_plan.workspaceRevision is not None
            and int(pending_plan.workspaceRevision) != int(bound.revision)
        ):
            return self._edit_notice(
                request,
                "这份候选基于的草稿已经是旧版本"
                f"（版本 {int(pending_plan.workspaceRevision)} → 当前 {int(bound.revision)}），"
                "这张卡已过期，提问不生效；请看页面上最新的确认卡。",
                code="STALE_EDIT_PLAN",
            )
        question_text = request.message.strip()
        change_summary = str(
            (pending_plan.model_extra or {}).get("changeSummary")
            or pending_plan.summary or ""
        )
        target_label = str(
            (pending_plan.model_extra or {}).get("targetLabel") or ""
        ).strip() or pending_plan.targetRegionId
        step_lines = []
        for index, step in enumerate(pending_plan.operations or []):
            if not isinstance(step, dict):
                continue
            op = str(step.get("op") or "").strip()
            summary = str(step.get("summary") or "").strip()
            step_lines.append(f"  {index + 1}. {op or '（操作）'}：{summary or '（无补充说明）'}")
        prompt = "\n".join(
            [
                "【候选提问】用户正在看一张待确认的修改卡，就**这份候选**提问。"
                "回答只依据下面这些已核验的事实与当前草稿；不要提出新的修改、"
                "不要提交任何操作清单、不要说修改已经生效（它还在等用户确认）。",
                f"候选「改哪儿」：{target_label}",
                f"候选「怎么改」（已按副本试做核验）：{change_summary}",
                "操作步骤：",
                *step_lines,
                f"用户的问题：{question_text}",
            ]
        )
        query_request = request.model_copy(deep=True)
        query_request.message = prompt
        query_request.queryMode = True
        handler = getattr(self._agent, "ahandle", None)
        try:
            if handler is not None:
                answer_response = await handler(query_request)
            else:
                answer_response = self._agent.handle(query_request)
        except Exception as exc:  # noqa: BLE001 — 提问失败也要保住原卡
            logger.exception(
                "[agent.chat] step=candidate_question_failed conversationId=%s errorType=%s",
                request.conversationId,
                type(exc).__name__,
            )
            answer_response = None
        answer = str((answer_response.reply if answer_response else "") or "").strip()
        if not answer:
            # 模型没答上来：把已核验的事实直接给用户，不让提问落空。
            answer = (
                f"按这份候选：{change_summary}"
                f"（目标：{target_label}）。它还在等待你确认，确认前草稿不会变化。"
            )
        response = self._edit_notice(
            request,
            answer,
            ui_actions=["pending_edit_plan", "candidate_answer"],
        )
        # 答复关联回**同一张卡**：候选原样带回（内容与待确认状态不变），
        # 卡操作入口照旧（确认 / 取消 / 纠正 / 提问）。
        response.domainObjects.pendingEditPlan = PendingEditPlan(
            planId=pending_plan.planId, draftRevision=pending_plan.draftRevision,
            targetRegionId=pending_plan.targetRegionId, operations=pending_plan.operations,
            summary=pending_plan.summary, createdAt=pending_plan.createdAt,
            targetLabel=(pending_plan.model_extra or {}).get("targetLabel", ""),
            changeSummary=(pending_plan.model_extra or {}).get("changeSummary", ""),
            draftId=pending_plan.draftId,
            workspaceRevision=pending_plan.workspaceRevision,
            basisFingerprint=pending_plan.basisFingerprint,
        )
        response.questions = [self._pending_edit_question()]
        debug = dict(response.debug or {})
        debug["cardAskPlanId"] = str(pending_plan.planId)
        debug["candidateQuestion"] = question_text
        if answer_response is not None and (answer_response.debug or {}):
            # 事实与边界留在 Debug Trace（02）：不进卡片正文。
            debug["candidateAnswerDebug"] = {
                key: value
                for key, value in (answer_response.debug or {}).items()
                if key in ("verifiedFacts", "limitations", "factStatus")
            }
        response.debug = debug
        return response

    def _attach_queue_info(
        self, response: AgentResponse, session_key: str
    ) -> AgentResponse:
        """把排队中的修改要求随响应带给前端（**只报清单，不再催接续**）。

        20261130 第二次手动验收 03：待确认期间不排队、旧队列不自动执行 ——
        排队项只作为历史信息随响应可见；接续由用户在底部手动发送。

        幂等：同一响应上重复调用只追加一次标记（实测 T03：guard 分支与
        收尾路径各调一次会把 uiActions 弄重）。"""
        queued = session_service.list_queued_requests(session_key)
        if not queued:
            return response
        if "queued_edits_pending" in (response.uiActions or []) and (
            response.debug or {}
        ).get("queuedEditRequests"):
            return response
        debug = dict(response.debug or {})
        debug["queuedEditRequests"] = queued
        response.debug = debug
        response.uiActions = list(response.uiActions or []) + ["queued_edits_pending"]
        return response

    def _consume_queued_request(
        self, request: AgentRequest, session_key: str
    ) -> None:
        """处理**队头**的排队要求：领取（不删除）并把原文变成本轮消息。

        验收 R03 语义：
        - 请求 id 不是队头 → 标记丢弃，按普通消息走（过期/乱序不处理）；
        - **领取制**：队头标记 ``claimedBy``/``claimedByMessageId``，
          处理结果持久化后由路由事务消费队头 —— 取走后失败原请求可续接；
        - **同请求重发幂等**：队头已被同一 (requestId, messageId) 领取且
          已有处理摘要 → 恢复上次的消息文本，不重复处理（不产生第二份候选）。
        """
        queued_id = str(getattr(request.context, "queuedRequestId", "") or "").strip()
        if not queued_id:
            return
        mid = str(request.messageId or "").strip()
        claimed = session_service.claim_queued_request(
            session_key, queued_id, message_id=mid
        )
        if claimed is None:
            # 不是队头（已被处理或顺序变了）：丢弃这个标记，按普通消息走。
            request.context.queuedRequestId = None
            return
        text = str(claimed.get("text") or "").strip()
        if claimed.get("alreadyProcessed"):
            # 重发已处理过的请求：返回原结果（上次处理摘要），不再执行。
            request.context.queuedRequestId = None
            request.message = ""
            request.collectedInfo["_queueResend"] = str(
                claimed.get("lastReply") or "这条排队修改已经处理过了。"
            )
            request.collectedInfo["_queueResendOnly"] = True
            return
        if text:
            request.message = text
            request.collectedInfo["_fromQueue"] = True
            request.collectedInfo["_fromQueueId"] = queued_id

    def _edit_notice(
        self, request: AgentRequest, message: str, *, code: str | None = None,
        questions: list[AgentQuestion] | None = None,
        ui_actions: list[str] | None = None,
    ) -> AgentResponse:
        record = session_service.repository.get_session(
            current_session_key() or request.conversationId
        )
        snapshot = record.snapshot or {} if record else {}
        stored_draft = snapshot.get("definition")
        stored_policy = snapshot.get("policy")
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.USER_EDITING_TEMPLATE,
            reply=message,
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportDefinitionDraft=(
                    ReportDefinitionDraft.model_validate(stored_draft)
                    if isinstance(stored_draft, dict)
                    else request.snapshots.reportDefinition
                ),
                reportPolicyDraft=(
                    stored_policy
                    if isinstance(stored_policy, dict)
                    else request.snapshots.reportPolicy
                ),
            ),
            questions=questions or [],
            uiActions=list(ui_actions or []),
            error=AgentError(code=code, message=message) if code else None,
        )

    def _resolve_pending_edit_correction(
        self, request: AgentRequest, session_key: str, correction: str,
    ) -> EditPlan | None:
        """把「其他」里写的纠正落到**当前待确认计划**上。

        解不开（说不清要改成什么样 / 这句话根本不是对这张卡片的纠正）返回
        ``None`` —— 那时照旧按「必须从菜单里选」处理，不放行。
        """
        pending = session_service.load_pending_plan(session_key)
        if pending is None:
            return None
        raw = (pending.model_extra or {}).get("editPlan")
        if not isinstance(raw, dict):
            return None
        record = session_service.repository.get_session(session_key)
        stored = (record.snapshot or {}).get("definition") if record else None
        if not isinstance(stored, dict):
            return None
        try:
            definition = ReportDefinitionDraft.model_validate(stored)
            plan = EditPlan.model_validate(raw)
        except (TypeError, ValueError):
            return None
        scope = ToolScope(
            project_id=request.context.projectId,
            subject_ref=request.context.subjectRef,
            subject_id=request.context.subjectId,
        )
        return template_edit_engine.correct_plan(
            plan, correction, definition=definition, scope=scope,
        )

    def _pending_capability_item(self, session_key: str) -> bool:
        """当前待确认的是不是**能力格式**的候选。

        是 → 用户那句自由文本按「同一事项的补充 / 纠正」处理；
        不是 → 照旧走既有的纠正通路（``correct_plan``）。
        """
        from app.services.edit_item_service import is_capability_item, load_edit_item

        pending = session_service.load_pending_plan(session_key)
        if pending is None:
            return False
        raw = (pending.model_extra or {}).get("editPlan")
        if not isinstance(raw, dict):
            return False
        try:
            plan = EditPlan.model_validate(raw)
        except (TypeError, ValueError):
            return False
        if not getattr(plan, "is_capability_plan", False):
            return False
        return is_capability_item(load_edit_item(session_key))

    def _apply_capability_candidate(
        self, plan: EditPlan, definition: ReportDefinitionDraft, scope: Any,
        *,
        operations: list[dict[str, Any]] | None = None,
        target_region_id: str | None = None,
    ) -> EditResult:
        """整批执行**服务端保存的已检查操作清单**（能力格式 / operations）。

        不重新让模型规划：执行的就是用户看到并确认的那份清单。
        整批成功才生效；任一步失败 → 整批不生效，原草稿原样。

        ``operations`` 直接给出要重放的清单（operations 格式候选；
        20261123 重构）；不传则从能力格式的 ``plan.operations`` 提取
        （存量候选的过渡路径）。

        **接受是独立请求**：这里记的是「接受阶段」与「副本执行」的事实，
        **不是**新的 ReAct 轮次（不带轮次号、不伪装成模型又跑了一遍）。
        """
        from app.services.edit_item_service import load_edit_item, load_preview_context
        from app.services.edit_trial_service import run_trial, summarize_facts
        from app.services.template_edit_engine import EditResult

        # 关联原候选 / 事项（能取得时）：真实存在才记。
        item = load_edit_item()
        if isinstance(item, dict):
            edit_trace_service.set_ids(
                item_id=str(item.get("itemId") or ""),
                plan_id=str(item.get("candidatePlanId") or ""),
            )
        if operations is None:
            operations = [
                {
                    "op": step.op,
                    "target": step.target.model_dump(mode="json"),
                    "params": dict(step.params or {}),
                    "summary": step.summary,
                }
                for step in plan.operations
                if str(step.op or "").strip()
            ]
        edit_trace_service.record(
            edit_trace_service.STAGE_ACCEPTANCE,
            name="accept_started",
            params={"operationCount": len(operations or [])},
            result={"accepted": True},
            phase=edit_trace_service.PHASE_ACCEPTED,
        )

        trial = run_trial(
            definition=definition,
            operations=operations or [],
            scope=scope,
            preview_context=load_preview_context(definition),
        )
        if not trial.ok:
            edit_trace_service.record(
                edit_trace_service.STAGE_ACCEPTANCE,
                name="accept_trial",
                params={"operationCount": len(operations)},
                result={"ok": False, "errorCount": len(trial.errors or [])},
                status="error",
                businessOk=False,
                businessMessage=trial.error_message,
                businessReason=str((trial.errors or [{}])[0].get("reason") or ""),
                businessIssues=list(trial.errors or []),
                phase=edit_trace_service.PHASE_TRIAL,
                # 副本失败 → 正式草稿**确实**没变（副本直接丢掉）。
                draftChanged=False,
                checks={
                    "business": edit_trace_service.CHECK_FAIL,
                    # 事务根本没走到：接受阶段只做副本执行。
                    "persistence": edit_trace_service.PERSIST_NOT_RUN,
                    # 本轮**没有**效果核对行为。
                    "effect": edit_trace_service.EFFECT_NOT_RUN,
                },
            )
            return EditResult(
                plan=plan,
                draftBeforeEdit=definition,
                draftAfterEdit=definition,
                needsClarification=True,
                clarificationQuestion=(
                    trial.error_message + "\n本次没有修改草稿，原草稿保持不变。"
                ),
                reply="修改没有生效，原草稿保持不变。",
                debug={
                    "reason": "capability_trial_failed",
                    "errors": trial.errors,
                },
            )
        facts = trial.facts
        edit_trace_service.record(
            edit_trace_service.STAGE_ACCEPTANCE,
            name="accept_trial",
            params={"operationCount": len(operations)},
            result={"ok": True, "resolved": len(trial.resolved_operations or [])},
            businessOk=True,
            businessMessage=facts.get("summary") or "",
            phase=edit_trace_service.PHASE_TRIAL,
            # 副本执行成功，**正式草稿还没变**（事务还没提交）。
            draftChanged=False,
            checks={
                "business": edit_trace_service.CHECK_PASS,
                "persistence": edit_trace_service.PERSIST_NOT_RUN,
                "effect": edit_trace_service.EFFECT_NOT_RUN,
            },
        )
        # 确认落库成功后的**完成口吻**（02）：「已把三个指标排成一行」
        # 只能出现在保存成功之后 —— 候选阶段一律用「将把…」。
        summary = summarize_facts(facts, confirmed=True)
        # 定义级改动（报表默认 / 参数）**也算**实际改动 —— 它们不在卡片里，
        # 但报表的口径确实变了（第五批主链 run5 实测：默认范围真的改了，
        # 对话却说「没有实际改动，草稿保持原样」）。
        actually_changed = bool(
            facts.get("added")
            or facts.get("removed")
            or facts.get("modified")
            or facts.get("definitionChanges")
        )
        # 「已生效」与「没有改变区块内容」不能同时出现 ——
        # 没有实际差异时说「已核对，没有实际改动」，草稿保持原样（验收 08-01）。
        reply = (
            f"已按你的确认生效。\n{summary}"
            if actually_changed
            else f"已按你的确认核对：本次没有实际改动，草稿保持原样。\n{summary}"
        )
        return EditResult(
            plan=plan,
            draftBeforeEdit=definition,
            draftAfterEdit=trial.definition,
            changeSet=trial.change_set,
            reply=reply,
            editingTargetRegionId=plan.target.regionId or None,
            debug={"editFacts": facts, "reason": "capability_applied"},
        )

    async def _continue_capability_item(
        self, request: AgentRequest, session_key: str, message: str,
    ) -> AgentResponse:
        """**同一修改事项**的补充 / 纠正（例如「两张都使用饼图」）。

        走同一个 ReAct Agent：把当前操作清单与这句话一起交给模型，
        让它在**这份清单**上改，再整批试做。通过 → 新候选顶上来，
        **旧候选立即失效**；不通过 → 留在同一张卡片里继续追问，
        原草稿与旧候选都不变。
        """
        from app.services.edit_item_service import load_edit_item

        item = load_edit_item(session_key)
        if item is None:
            return self._edit_notice(
                request, "这份修改的现场已经不在了，请重新提出修改。",
                code="EDIT_ITEM_MISSING",
            )
        operations = item.get("operations") or []
        original = str(item.get("originalRequest") or "")
        context_lines = [
            "【当前修改事项】这是**同一件事**的补充或纠正，请在下面这份操作清单上改，"
            "不要另起一件事，也不要回到旧目标重新解释。",
            f"原始要求：{original}",
            "当前操作清单（JSON）：",
            json.dumps(operations, ensure_ascii=False),
            "已建新区块的引用（ref → 区块 id）：",
            json.dumps(item.get("refs") or {}, ensure_ascii=False),
            f"用户这次的补充 / 纠正：{message}",
            "请把修改后的**完整**操作清单用 submit_edit_plan 提交（operations）；"
            "服务端会先整批试做，通过才会更新候选。",
        ]
        continuation_request = request.model_copy(deep=True)
        continuation_request.message = "\n".join(context_lines)
        continuation_request.collectedInfo = dict(request.collectedInfo or {})
        # 参考锚点仍然是**用户最初点名的那块**（不是这句补充里的措辞）。
        if original:
            continuation_request.collectedInfo["pendingEditRequest"] = original
        continuation_request.collectedInfo["editItemContinuation"] = True
        handler = getattr(self._agent, "ahandle", None)
        if handler is not None:
            response = await handler(continuation_request)
        else:
            response = self._agent.handle(continuation_request)
        if (response.debug or {}).get("pendingEditPlan") is None:
            # 这一轮没能形成新候选：旧候选**照旧留着**（不吞掉），
            # 用户可以在同一张卡片里继续补充。
            return self._edit_notice(
                request,
                "这次补充没能形成可执行的修改；原来的待确认修改仍在，"
                "草稿没有变化。请说得再具体一点（比如「两张都用饼图」）。",
                questions=[self._pending_edit_question()],
                ui_actions=["pending_edit_plan"],
            )
        # 落库候选（新候选顶上来，旧候选 planId 不再存在 → 旧候选不可接受）。
        return self._finalize_template_edit(continuation_request, response)

    def _handle_pending_edit_choice(
        self, request: AgentRequest, session_key: str, *,
        correction: str = "", corrected_plan: EditPlan | None = None,
    ) -> AgentResponse | None:
        """处理「待确认修改计划」这张卡片上的选择。

        补充只更新待确认提案；只有「接受修改」执行并落草稿。

        返回 ``None`` = 这句纠正解不开（说不清要改成什么样）：待确认计划
        照旧留着，调用方在同一张卡片里继续追问。
        """
        pending = session_service.load_pending_plan(session_key)
        if pending is None:
            return self._edit_notice(
                request, "这份修改计划已失效，草稿没有变化；请重新提出修改。"
            )
        # **候选绑定核对**（20261123 重构 05）：卡片操作带它对应的 planId；
        # 与当前待确认的那份对不上 = 点的是旧卡 → 明确拒绝，一个字节不写。
        submitted_plan_id = str(
            getattr(request.context, "pendingPlanId", "") or ""
        ).strip()
        if submitted_plan_id and submitted_plan_id != str(pending.planId):
            return self._edit_notice(
                request,
                "这张卡对应的修改已经不是当前待确认的那份（旧卡点击不生效），"
                "草稿没有变化。请看页面上最新的确认卡。",
                code="EDIT_PLAN_NOT_CURRENT",
            )
        if not correction and request.message == EDIT_PLACEHOLDER:
            # 卡片上的「先占位」选项 = 一句纠正，走同一条纠正通路。
            correction = EDIT_PLACEHOLDER
        if request.message in {EDIT_CANCEL, EDIT_ADJUST}:
            session_service.clear_pending_plan(session_key)
            if request.message == EDIT_CANCEL:
                # 取消 = 这件事结束了，下一件事按额度键规则重新开。
                session_service.reset_clarification(session_key)
                # **终态记录与活动现场分开**（契约 0003 §5）：
                # 这件事已经结束 → 清掉当前修改事项，后续新事项**不复用**
                # 已结束的那份清单（否则下一次提交会接着旧清单走）。
                # 只清事项本身，**不删聊天、不删撤销历史**。
                self._clear_finished_edit_item(session_key)
                # 取消后聊天**直接可用**（20261123 重构：草稿出来就能直接聊
                # ，不再发受限输入步骤卡把普通聊天锁住）。有排队的修改要求
                # 时接着处理下一条。
                response = self._edit_notice(
                    request,
                    "已撤回这次待确认修改，草稿没有变化。"
                    "可以直接输入新的修改要求。",
                    ui_actions=["template_editing"],
                )
                response.debug = {
                    **(response.debug or {}),
                    "editingTargetRegionId": None,
                    # 候选已关闭（03）：前端据此清掉当前候选标识、解锁底部输入。
                    "editCardClosed": True,
                }
                return self._attach_queue_info(response, session_key)
            # 「继续调整」（规格第 58 条）：旧计划不再可接受，模板本身不变，
            # 回到**统一对话** —— 用户可以接着问、接着提反馈、接着改。
            #
            # 这不是新任务：澄清额度**不重开**（契约表 §7.2「普通回复与局部
            # 调整不重置额度」），所以这里不 reset_clarification。
            return self._edit_notice(
                request,
                "草稿没有变化。请告诉我这份修改计划需要怎样调整。",
                ui_actions=["template_editing"],
            )

        record = session_service.repository.get_session(session_key)
        stored = (record.snapshot or {}).get("definition") if record else None
        # **权威工作区优先**（验收 R01；统一读取）：会话绑定了草稿对象时，
        # 接受路径的基准定义与版本取自工作区**一次一致性读取**（生效内容
        # 按 undo_cursor 取，撤销 / 重做之后照样读得到；别的窗口可能已
        # 提交新版本，快照可能滞后）。
        workspace_state = None
        active_read = None
        accept_draft_id = session_service.load_draft_id(session_key)
        if accept_draft_id:
            workspace_state = draft_workspace.load_draft(accept_draft_id)
            active_read = draft_workspace.read_active_draft(accept_draft_id)
            if active_read is not None and isinstance(active_read.definition, dict):
                stored = active_read.definition
        # 本轮要带回来的示意载荷按**同一份方案**生成（方案只对**历史定义**
        # 缺 previewSpec 时的只读适配有用；这里传它是为了跟读会话那条路
        # 完全同源）。
        stored_plan = (record.snapshot or {}).get("reportPlan") if record else None
        plan_for_preview = (
            stored_plan if isinstance(stored_plan, dict) else None
        )
        try:
            if not isinstance(stored, dict):
                raise ValueError("服务端没有保存原草稿")
            definition = ReportDefinitionDraft.model_validate(stored)
            # **候选绑定核对**（验收 R01）：候选记录了所属草稿与生成时的
            # 工作区版本。绑定对不上 / 版本落后 → 明确拒绝（旧卡不能覆盖
            # 别的窗口已提交的新版本）。
            candidate_draft_id = str(pending.draftId or "")
            basis_fingerprint = str(pending.basisFingerprint or "")
            recorded_ws_revision = pending.workspaceRevision
            if active_read is not None:
                # **候选登记记录的工作区版本**与当前一致吗（出卡之后草稿
                # 有没有被并发提交 / 撤销 / 重做 / 换掉）？即使内容被撤销
                # 回相同，也尊重**已变化的版本** —— 旧计划按冲突处理。
                if candidate_draft_id and candidate_draft_id != accept_draft_id:
                    raise ValueError("这份候选属于另一份草稿")
                if (
                    recorded_ws_revision is not None
                    and int(recorded_ws_revision) != int(active_read.revision)
                ):
                    raise ValueError(
                        "草稿版本已变化"
                        f"（候选基于版本 {int(recorded_ws_revision)}，"
                        f"当前是 {int(active_read.revision)}），"
                        "这份候选按冲突处理；请基于当前草稿重新提交修改"
                    )
                if basis_fingerprint and (
                    basis_fingerprint != self._definition_fingerprint(stored)
                ):
                    raise ValueError(
                        "草稿已被其他窗口更新，这份候选基于旧内容；"
                        "请刷新后重新核对修改目标"
                    )
            scope_matches = all(
                (pending.model_extra or {}).get(key) == getattr(request.context, attr)
                for key, attr in (
                    ("projectId", "projectId"),
                    ("subjectRef", "subjectRef"),
                    ("subjectId", "subjectId"),
                )
            )
            if not scope_matches:
                raise ValueError("修改范围与生成计划时不一致")
            ws_bound = workspace_state is not None and bool(basis_fingerprint)
            incoming = request.snapshots.reportDefinition
            if (
                not ws_bound
                and (
                    incoming is None
                    or self._draft_revision(incoming) != self._draft_revision(definition)
                    or session_service.is_pending_plan_stale(
                        session_key, self._draft_revision(definition)
                    )
                )
            ):
                # 无工作区绑定的存量候选：保留既有的客户端快照核对。
                # 有工作区绑定的候选：绑定核对（上面）已经确认版本一致，
                # 客户端快照不再参与 —— 它可能还是旧版（刷新前的页面），
                # 权威版本以工作区为准（验收 R01）。
                raise ValueError("草稿已变化，需要重新核对修改目标")
            plan_format = str((pending.model_extra or {}).get("planFormat") or "")
            if plan_format == "operations":
                # 统一 operations 候选：权威计划就是 **pending.operations**，
                # 纠正（目标/改法）已经原地改过这份清单 —— 旧 editPlan 的
                # target 还指着纠正前的卡，拿它核对会误报 STALE（验收 R05）。
                # 这里核对候选自身的目标一致性即可。
                primary_targets = [
                    str((step.get("target") or {}).get("regionId") or "")
                    for step in pending.operations
                    if isinstance(step, dict)
                ]
                if (
                    pending.targetRegionId
                    and pending.targetRegionId not in primary_targets
                    and len(primary_targets) == 1
                    and primary_targets[0]
                ):
                    raise ValueError("修改目标与待确认计划不一致")
                plan = EditPlan.model_validate((pending.model_extra or {})["editPlan"])
                plan.target.regionId = pending.targetRegionId
            else:
                plan = EditPlan.model_validate((pending.model_extra or {})["editPlan"])
                if plan.target.regionId != pending.targetRegionId:
                    raise ValueError("修改目标与待确认计划不一致")
            if corrected_plan is not None:
                # 「其他」里的纠正：落到**同一份计划**上（同一个待办）。
                plan = corrected_plan
        except (KeyError, TypeError, ValueError) as exc:
            session_service.clear_pending_plan(session_key)
            # 计划已经失效 → 这张卡片**没有对应计划了**：选择锁一起清掉，
            # 页面上别再挂一张答了也没用的卡。
            # 清锁**暂存**：与这一轮一起提交（契约 0002 §6/§7）。
            session_service.stage_pending_choice(session_key, None)
            return self._edit_notice(
                request, f"{exc}，本次没有修改草稿。请重新核对目标。",
                code="STALE_EDIT_PLAN",
            )

        scope = ToolScope(
            project_id=request.context.projectId,
            subject_ref=request.context.subjectRef,
            subject_id=request.context.subjectId,
        )
        if correction.strip() and corrected_plan is None:
            # 旧客户端的占位选项也只算补充，不算批准。
            corrected = template_edit_engine.correct_plan(
                plan, correction, definition=definition, scope=scope,
            )
            if corrected is None:
                # 纠正后仍然说不清要改成什么样 → **同一张卡片里**继续追问
                # （不新开一轮普通对话）；待确认计划照旧留着，还能再答。
                return None
            plan = corrected
        if correction.strip() or corrected_plan is not None:
            summary = _sanitize_internal_ids(self._describe_rule_edit(plan, definition))
            operations = (
                [step.model_dump(mode="json") for step in plan.operations]
                if plan.operations else [{
                    "intent": plan.intent.value,
                    "operation": plan.operation.model_dump(mode="json", exclude_none=True),
                    "summary": summary,
                }]
            )
            updated = pending.model_copy(deep=True, update={
                "planId": f"plan_{uuid.uuid4().hex}",
                "targetRegionId": plan.target.regionId,
                "operations": operations,
                "summary": summary,
                "editPlan": plan.model_dump(mode="json"),
            })
            session_service.save_pending_plan(session_key, updated)
            response = self._edit_notice(
                request, f"已更新待确认的修改：{summary}\n接受后才会修改草稿。",
                questions=[self._pending_edit_question()],
                ui_actions=["pending_edit_plan"],
            )
            response.domainObjects.pendingEditPlan = PendingEditPlan(
                planId=updated.planId, draftRevision=updated.draftRevision,
                targetRegionId=updated.targetRegionId, operations=updated.operations,
                summary=updated.summary, createdAt=updated.createdAt,
                # **草稿身份**随响应公开（纠正后的同一份候选）。
                draftId=updated.draftId,
                workspaceRevision=updated.workspaceRevision,
                basisFingerprint=updated.basisFingerprint,
            )
            return self._remember_choice(response)
        if request.message != EDIT_ACCEPT:
            return self._edit_notice(request, "请先接受修改，草稿没有变化。")
        # 计划还在不在？**只读，不消费**。
        #
        # 消费推迟到**最终提交事务里**做（契约 0002 §6/§7）：这一轮落库失败时，
        # 整笔回滚，用户那份待确认计划原样还在，还能重试这一轮 —— 不然
        # 「计划在业务层就被吃掉、落库却失败」= 用户没法重试。
        current = session_service.load_pending_plan(session_key)
        if current is None or str(current.planId) != str(pending.planId):
            # 计划已经被处理过了 → 这张卡片同样失效，选择锁一起清掉。
            # 清锁**暂存**：与这一轮一起提交（契约 0002 §6/§7）。
            session_service.stage_pending_choice(session_key, None)
            return self._edit_notice(
                request, "这份修改计划已经被处理，草稿没有重复修改。",
                code="EDIT_PLAN_ALREADY_HANDLED",
            )
        # 计划**不在这儿消费**（见上）。真正的消费在路由层那一笔事务里：
        # 取走计划 + 清选择锁 + 清追问计数，与会话、草稿一起成败。
        if plan.intent == EditIntent.SAVE_THEME:
            # 用户点「接受修改」= 对**共享主题保存**的确认：
            # 把 confirm 翻成真，引擎才走原子提交（否则会一直重复追问）。
            #
            # 主题保存改的是**共享主题对象**，不是这份报表的定义：
            # 不 bump 定义版本、不产生 changeSet（契约 0002 §8）。
            theme_ops = plan.operation.themeOperations or []
            if theme_ops and not theme_ops[0].get("confirm"):
                theme_ops[0]["confirm"] = True
                plan.operation.themeOperations = theme_ops
                plan.needsClarification = False
                plan.clarificationQuestion = ""
        plan_format = str((pending.model_extra or {}).get("planFormat") or "")
        # **生效组合核对**（20261123 重构迁移补齐）：operations 候选同样
        # 记录了所依据的 baseCombination —— 接受前与当前权威定义比对，
        # 组合变了（另一条链路切了输入）就拒绝，旧组合原样保留。
        # 旧格式候选由 `template_edit_engine.apply` 内部核对，这里只补
        # operations 路径。
        if plan_format == "operations":
            from app.services.effective_combination import combination_matches, combination_of_definition

            base_combination = pending.baseCombination
            if isinstance(base_combination, dict) and base_combination:
                if not combination_matches(base_combination, combination_of_definition(stored)):
                    session_service.stage_pending_plan_consumption(session_key, pending.planId)
                    session_service.stage_pending_choice(session_key, None)
                    return self._remember_choice(
                        self._edit_notice(
                            request,
                            "这份修改所依据的数据来源或输入已经变化，"
                            "本次没有修改草稿；请重新核对目标后再次提出。",
                            code="STALE_EDIT_PLAN",
                        )
                    )
        try:
            if plan_format == "operations":
                # 统一 operations 候选（20261123 重构）：执行**服务端保存的
                # 已试做清单**（重放 pending.operations），整批成功才生效。
                result = self._apply_capability_candidate(
                    plan, definition, scope,
                    operations=pending.operations,
                    target_region_id=pending.targetRegionId,
                )
            elif getattr(plan, "is_capability_plan", False):
                # 能力格式（存量候选）：执行**服务端保存的已检查操作清单**，
                # 不重新让模型规划（预执行不保证后续提交绝不会失败，
                # 所以这里照样整批执行 + 校验，失败就整批不生效）。
                result = self._apply_capability_candidate(plan, definition, scope)
            else:
                result = template_edit_engine.apply(
                    plan=plan, definition=definition, scope=scope
                )
        except Exception as exc:  # noqa: BLE001
            # 异常原文不进日志（#61）：留栈不留原文。
            logger.exception(
                "待确认编辑计划执行失败 planId=%s errorType=%s",
                pending.planId,
                type(exc).__name__,
                exc_info=(type(exc), None, exc.__traceback__),
            )
            # 计划**没有**被消费（消费推迟到提交事务）：草稿没变，用户还能
            # 再点一次「接受修改」，不用重新发起一遍修改。
            return self._edit_notice(
                request, "本轮修改执行遇到技术问题，草稿没有变化；请重新发起修改。",
                code="EDIT_EXECUTION_FAILED",
            )
        if result.needsClarification:
            # 已接受的计划校验失败：**这份计划作废**（消费掉），保留原草稿，
            # 恢复并持久化 NEXT_ACTION，不再挂已消费计划的确认卡或没有下一步
            # 出口的追问卡。
            #
            # 「作废」也在**最终提交事务里**做：取走计划 + 清选择锁 +
            # 清追问计数，与会话、草稿**一起成败**（契约 0002 §6/§7）。
            # 在业务层提前消费的话，事务失败时计划已经被吃掉 ——
            # 用户那份候选回不来，也没法重试这一轮。
            session_service.stage_pending_plan_consumption(session_key, pending.planId)
            # 旧卡作废 → 暂存清锁。下面的 ``_remember_choice`` 会把
            # NEXT_ACTION 菜单**暂存**成这一轮结束时的目标值（后写的覆盖
            # 先写的），落库同样在那一笔事务里。
            session_service.stage_pending_choice(session_key, None)
            return self._remember_choice(
                self._edit_notice(
                    request,
                    (result.clarificationQuestion or "修改校验未通过。")
                    + "\n本次没有修改草稿，上一版仍保留。请选择下一步操作。",
                    code="EDIT_VALIDATION_FAILED",
                    questions=self._editing_confirm_questions(),
                )
            )
        # 成功路径：只**暂存**消费计划，真正消费在最终提交事务里做。
        # 那一笔事务失败 → 整笔回滚 → 暂存作废 → 计划原样还在，可重试。
        session_service.stage_pending_plan_consumption(session_key, pending.planId)
        # 旧卡作废 → **暂存清锁**（20261123 重构：编辑态不再挂「下一步」菜单，
        # 接受成功后聊天直接可用）。清锁与本轮一起成败。
        session_service.stage_pending_choice(session_key, None)
        # 待审核经验记录（20211105 契约 §3.5）：**同样只暂存**，真正写入在
        # 最终提交事务里 —— 与「更新草稿 + 消费候选」一起成败。
        # 接受失败 / 事务回滚 → 不产生记录（不能出现「接受失败却留下成功经验」）。
        self._stage_edit_archive(
            request, session_key, plan=plan, result=result, pending=pending
        )
        # **期望工作区版本**（验收 R01）：本次试做基于权威工作区的这份，
        # 最终事务提交草稿时用它做乐观锁 —— 别的窗口中间提交了新版本，
        # 这里抛 DraftRevisionConflict 整体回滚，不覆盖别人的修改。
        from app.services.execution_guard import set_expected_workspace_revision

        # 指纹核对通过 → 以候选登记记录的工作区版本为期望值做乐观锁
        # （出卡与接受之间草稿推进过版本 → commit 抛冲突整笔回滚）；
        # 旧候选没记录版本 → 退回当前权威工作区版本（既有口径）；
        # 无工作区绑定的存量候选不设（走既有无版本提交）。
        set_expected_workspace_revision(
            int(recorded_ws_revision)
            if recorded_ws_revision is not None
            else (
                int(active_read.revision)
                if active_read is not None and basis_fingerprint
                else (
                    int(workspace_state.revision)
                    if workspace_state is not None and basis_fingerprint
                    else None
                )
            )
        )
        response = self._remember_choice(
            self._build_template_edit_response(request, result, plan=plan_for_preview)
        )
        # 候选已消费（03）：前端据此清掉当前候选标识、解锁底部输入；
        # 旧队列**不再自动接续** —— 下一条由用户在底部手动发送。
        response.debug = {
            **(response.debug or {}),
            "editCardClosed": True,
        }
        return self._attach_queue_info(response, session_key)

    # ---------- 确认卡上的两行纠正（20261123 重构 05 §修改确认卡）----------

    async def _handle_candidate_correction(
        self,
        request: AgentRequest,
        session_key: str,
        pending: PendingEditPlan,
        *,
        correction_target: str = "",
        correction_change: str = "",
    ) -> AgentResponse:
        """「改哪儿」「怎么改」两行各自的纠正：更新同一事项的清单。

        流程：按填的那一行改 → 重新整批试做 → 通过后**原地更新确认卡**
        （新 planId，旧候选作废）；另一行内容和勾选在仍适用时保留。
        试做不过 / 目标认不出 → 原候选保留，在该行提示原因（确认暂停，
        由前端在纠正请求期间禁用按钮）。
        """
        record = session_service.repository.get_session(session_key)
        stored = (record.snapshot or {}).get("definition") if record else None
        # **权威工作区优先**（验收 R01，同接受路径）：会话绑定草稿对象时
        # 基准定义取工作区；候选内容指纹核对当前工作区是否被别的窗口改过。
        accept_draft_id = session_service.load_draft_id(session_key)
        workspace_state = None
        active_read = None
        recorded_ws_revision = pending.workspaceRevision
        if accept_draft_id:
            workspace_state = draft_workspace.load_draft(accept_draft_id)
            active_read = draft_workspace.read_active_draft(accept_draft_id)
            if active_read is not None and isinstance(active_read.definition, dict):
                # **原始定义**进纠正重试做（不盖页面展示戳 —— 盖过戳的
                # 版本号会让试做的版本递增失真）。
                stored = active_read.definition
        basis_fingerprint = str(pending.basisFingerprint or "")
        try:
            if not isinstance(stored, dict):
                raise ValueError("服务端没有保存原草稿")
            definition = ReportDefinitionDraft.model_validate(stored)
            if active_read is not None:
                candidate_draft_id = str(pending.draftId or "")
                if candidate_draft_id and candidate_draft_id != accept_draft_id:
                    raise ValueError("这份候选属于另一份草稿")
                if (
                    recorded_ws_revision is not None
                    and int(recorded_ws_revision) != int(active_read.revision)
                ):
                    # 出卡之后草稿推进过版本（并发 / 撤销 / 重做 / 换草稿）
                    # → 纠正也按冲突处理，不把旧候选重绑到最新版本。
                    raise ValueError(
                        "草稿版本已变化"
                        f"（候选基于版本 {int(recorded_ws_revision)}，"
                        f"当前是 {int(active_read.revision)}），"
                        "这份候选按冲突处理；请基于当前草稿重新提交修改"
                    )
                if basis_fingerprint and (
                    basis_fingerprint != self._definition_fingerprint(stored)
                ):
                    raise ValueError(
                        "草稿已被其他窗口更新，这份候选基于旧内容；"
                        "请重新核对修改目标"
                    )
            scope_matches = all(
                (pending.model_extra or {}).get(key) == getattr(request.context, attr)
                for key, attr in (
                    ("projectId", "projectId"),
                    ("subjectRef", "subjectRef"),
                    ("subjectId", "subjectId"),
                )
            )
            if not scope_matches:
                raise ValueError("修改范围与生成计划时不一致")
            ws_bound = workspace_state is not None and bool(basis_fingerprint)
            incoming = request.snapshots.reportDefinition
            if (
                not ws_bound
                and (
                    incoming is None
                    or self._draft_revision(incoming) != self._draft_revision(definition)
                    or session_service.is_pending_plan_stale(
                        session_key, self._draft_revision(definition)
                    )
                )
            ):
                # 无工作区绑定的存量候选：保留既有的客户端快照核对。
                # 有工作区绑定的候选：绑定核对（上面）已经确认版本一致，
                # 客户端快照不再参与 —— 它可能还是旧版（刷新前的页面），
                # 权威版本以工作区为准（验收 R01）。
                raise ValueError("草稿已变化，需要重新核对修改目标")
        except (KeyError, TypeError, ValueError) as exc:
            # 候选已过期：与接受路径同一处理 —— 作废并提示重新提出。
            session_service.clear_pending_plan(session_key)
            session_service.stage_pending_choice(session_key, None)
            return self._remember_choice(
                self._edit_notice(
                    request, f"{exc}，本次没有修改草稿。请重新核对目标。",
                    code="STALE_EDIT_PLAN",
                )
            )

        scope = ToolScope(
            project_id=request.context.projectId,
            subject_ref=request.context.subject_ref
            if hasattr(request.context, "subject_ref")
            else request.context.subjectRef,
            subject_id=request.context.subjectId,
        )
        old_operations = [dict(step) for step in (pending.operations or [])]
        if not old_operations:
            # 旧格式存量候选没有可重放的清单：交给既有「其他」纠正链路
            # 的等价逻辑 —— 在卡上追问，不动草稿。
            return self._edit_notice(
                request,
                "这份候选是旧格式，无法在卡上逐行纠正；请取消后重新提出修改。",
                code="LEGACY_CANDIDATE_NO_OPERATIONS",
                ui_actions=["pending_edit_plan"],
            )

        target_region_id = str(pending.targetRegionId or "")
        new_operations = old_operations

        # ---- 第一优先：纠正「怎么改」→ 重新解析改法（同一目标）----
        if correction_change and self._pending_capability_item(session_key):
            # 能力格式的候选（ReAct 提交的 operations）：把纠正文本连同
            # **当前操作清单**交回同一个 ReAct 链，整批试做通过后新候选
            # 顶上（旧候选作废）—— 与「其他」补充是同一条链。
            return await self._continue_capability_item(
                request, session_key, correction_change,
            )
        if correction_change:
            plan = template_edit_engine.parse(
                message=correction_change,
                definition=definition,
                selected_region_id=target_region_id or None,
                scope=scope,
                explicit_target_region_id=target_region_id or None,
            )
            converted = None
            if (
                plan is not None
                and not plan.needsClarification
                and plan.intent != EditIntent.UNKNOWN
            ):
                converted = translate_edit_plan(plan)
            if not converted:
                # 说不出可执行的改法：原候选保留，在该行追问（确认暂停）。
                question = (
                    (plan.clarificationQuestion if plan is not None else "")
                    or "请说明要把这一步改成什么（例如「换成折线图」）。"
                )
                return self._correction_followup(
                    request, pending, f"「怎么改」还没说清楚：{question}",
                    row="change",
                )
            new_operations = converted

        # ---- 纠正「改哪儿」→ 换目标（改法行仍适用时保留其内容）----
        if correction_target:
            reference = resolve_visible_reference(
                correction_target,
                definition.regions,
                visible_region_ids=request.context.visibleRegionIds,
                selected_region_id=request.context.selectedRegionId,
                history_region_id=self._history_region_id(request),
            )
            if reference.status != "RESOLVED":
                choices = self._region_choice_options(reference) or []
                return AgentResponse(
                    conversationId=request.conversationId,
                    state=AgentState.USER_EDITING_TEMPLATE,
                    reply=(
                        "「改哪儿」还没定位到卡片："
                        + (reference.question or "请指出要改的卡片名称。")
                    ),
                    designSessionId=request.context.designSessionId,
                    questions=[AgentQuestion(
                        id="edit_target_clarification",
                        prompt="请指出要改的卡片：",
                        expects="SINGLE_CHOICE",
                        options=choices,
                        allowsOther=True,
                    )],
                    uiActions=["pending_edit_plan", "correct_target_clarification"],
                    debug={"correctionRow": "target", "pendingPlanId": pending.planId},
                )
            new_region_id = reference.regionId
            retargeted: list[dict[str, Any]] = []

            def _retarget_value(value: Any) -> Any:
                """递归替换值里的旧区域引用（展示子操作的 params.regionId 等）。"""
                if isinstance(value, dict):
                    out: dict[str, Any] = {}
                    for key, item in value.items():
                        if key in {"regionId", "region", "targetRegionId"} and (
                            str(item or "") == target_region_id
                        ):
                            out[key] = new_region_id
                        else:
                            out[key] = _retarget_value(item)
                    return out
                if isinstance(value, list):
                    return [_retarget_value(item) for item in value]
                return value

            for step in new_operations:
                step = dict(step)
                target = dict(step.get("target") or {})
                if str(target.get("regionId") or "") == target_region_id:
                    target["regionId"] = new_region_id
                step["target"] = target
                # 展示子操作 / 批量参数里的目标引用同步换（验收 R05）：
                params = step.get("params")
                if isinstance(params, dict):
                    step["params"] = _retarget_value(params)
                retargeted.append(step)
            new_operations = retargeted
            target_region_id = new_region_id

        # ---- 重新整批试做（草稿副本，原草稿不动）----
        from app.services.edit_item_service import load_preview_context
        from app.services.edit_trial_service import run_trial, summarize_facts

        correction_text = correction_change or correction_target
        trial = run_trial(
            definition=definition,
            operations=new_operations,
            scope=scope,
            preview_context=load_preview_context(definition),
            original_request=str(
                session_service.edit_request_text(session_key)
                or request.message or ""
            ),
            user_message=correction_text,
        )
        if not trial.ok:
            first_error = (trial.errors or [{}])[0]
            reason_text = str(first_error.get("message") or trial.error_message or "")
            row = "change" if correction_change else "target"
            return self._correction_followup(
                request, pending,
                f"纠正后的改法没能通过核验：{reason_text}\n原候选仍保留，可在对应的行再纠正一次。",
                row=row,
            )

        facts = trial.facts
        facts["summary"] = summarize_facts(facts)
        # 摘要优先取试做事实；事实摘要为空（例如口径级无差异修正）时
        # 退到**解析出来的操作消息**（「展示方式改为表格」），最后才回退旧摘要
        # —— 纠正后的卡必须说清改成了什么，不能照抄纠正前的话（实测 T02b）。
        op_messages = [
            str(op.get("message") or "").strip()
            for op in (trial.resolved_operations or [])
        ]
        facts_summary = "；".join(m for m in op_messages if m)
        if not facts_summary:
            facts_summary = str(facts.get("summary") or "").strip()
        summary = _sanitize_internal_ids(
            facts_summary or str(pending.summary or "")
        )
        new_operations = [dict(step) for step in new_operations]
        cursor = 0
        for step in new_operations:
            resolved = (trial.resolved_operations or [{}])[cursor] if cursor < len(trial.resolved_operations or []) else {}
            cursor += 1
            message = str((resolved or {}).get("message") or "").strip()
            if message:
                step["summary"] = message

        updated = pending.model_copy(deep=True, update={
            # **新 planId**：旧候选立即失效（接受时按 planId 比对）。
            "planId": f"plan_{uuid.uuid4().hex}",
            "targetRegionId": target_region_id,
            "operations": new_operations,
            "summary": summary,
            "targetLabel": self._candidate_target_label(target_region_id, definition),
            "changeSummary": summary,
            "planFormat": "operations",
            "checked": True,
            "editFacts": facts,
            "refs": trial.refs,
            "resolvedOperations": trial.resolved_operations,
        })
        session_service.save_pending_plan(session_key, updated)
        response = self._edit_notice(
            request,
            f"已按你的纠正更新这份修改（原候选已作废）：{summary}\n"
            "请再核对，点「确认修改」后才会更新草稿。",
            ui_actions=["pending_edit_plan", "candidate_updated_in_place"],
        )
        response.domainObjects.pendingEditPlan = PendingEditPlan(
            planId=updated.planId, draftRevision=updated.draftRevision,
            targetRegionId=updated.targetRegionId, operations=updated.operations,
            summary=updated.summary, createdAt=updated.createdAt,
            targetLabel=updated.model_extra.get("targetLabel", ""),
            changeSummary=updated.model_extra.get("changeSummary", ""),
            replacedPlanId=pending.planId,
            # **草稿身份**随响应公开（纠正后的新候选）。
            draftId=updated.draftId,
            workspaceRevision=updated.workspaceRevision,
            basisFingerprint=updated.basisFingerprint,
        )
        response.debug = {
            **(response.debug or {}),
            "editingTargetRegionId": target_region_id or None,
            "replacedPlanId": pending.planId,
        }
        return response

    def _correction_followup(
        self, request: AgentRequest, pending: PendingEditPlan,
        message: str, *, row: str,
    ) -> AgentResponse:
        """纠正没能通过：原候选保留，在该行提示原因（确认暂停）。"""
        response = self._edit_notice(
            request, message, ui_actions=["pending_edit_plan", "correction_failed"],
        )
        response.domainObjects.pendingEditPlan = PendingEditPlan(
            planId=pending.planId, draftRevision=pending.draftRevision,
            targetRegionId=pending.targetRegionId, operations=pending.operations,
            summary=pending.summary, createdAt=pending.createdAt,
            targetLabel=(pending.model_extra or {}).get("targetLabel", ""),
            changeSummary=(pending.model_extra or {}).get("changeSummary", ""),
            replacedPlanId=pending.planId,
            correctionFailed=True,
            correctionRow=row,
            # **草稿身份**随响应公开（纠正失败，原候选保留）。
            draftId=pending.draftId,
            workspaceRevision=pending.workspaceRevision,
            basisFingerprint=pending.basisFingerprint,
        )
        return response

    @staticmethod
    def _clear_finished_edit_item(session_key: str) -> None:
        """这件事结束了 → 清掉当前修改事项。

        **为什么**：修改事项是「同一件事」的现场。事情结束后它留着，
        下一次新修改会**复用**已结束的那份清单（提交工具看到 item 存在
        就接着它走），造成旧事项混用。

        **清什么**：只清 ``editItem`` 这一个键 —— **不删聊天、不删撤销历史、
        不删草稿**。候选补充仍保存同一事项的有效内容（补充路径不调用这里）。
        """
        try:
            from app.services.edit_item_service import clear_edit_item

            clear_edit_item(session_key)
            # 这件事的**用户原话**也一并忘掉：下一件事不继承上一件的原话。
            session_service.forget_edit_request_text(session_key)
        except Exception as exc:  # noqa: BLE001 — 清理失败不该挡住取消
            logger.warning(
                "[agent.chat] 清理已结束的修改事项失败 sessionId=%s errorType=%s",
                session_key,
                type(exc).__name__,
            )

    def _stage_edit_archive(
        self, request: AgentRequest, session_key: str, *,
        plan: Any, result: Any, pending: Any,
    ) -> None:
        """暂存一条待审核执行记录（脱敏在服务端做，这里只备料）。

        **准入**：只有走到这里（接受 + 正式执行成功）才会暂存。
        失败路径（校验没过、执行异常）根本到不了这里。
        同一 ``planId`` 重复提交 → 服务端幂等，不会产生重复记录。
        """
        try:
            from app.services.edit_item_service import load_edit_item

            item = load_edit_item(session_key) or {}
            # 原要求取**修改事项里记住的那句**（提交工具在编辑那一轮
            # 写入的），没有就取**本事项记住的用户原话**。
            #
            # 两者都拿不到才留空 —— 不能拿本轮 ``request.message`` 顶：
            # 这一轮是「接受修改」，拿它当原要求会把记录写歪。
            original_request = str(item.get("originalRequest") or "") or str(
                session_service.edit_request_text(session_key) or ""
            )
            supplement = str(item.get("supplement") or "")
            operations = [
                step.model_dump(mode="json")
                for step in getattr(plan, "operations", []) or []
                if str(getattr(step, "op", "") or "").strip()
            ]
            if not operations:
                # 旧格式计划（intent + operation）：也能归档，但清单形态不同。
                operations = [{
                    "intent": str(getattr(plan, "intent", "") or ""),
                    "operation": {
                        k: v
                        for k, v in (getattr(plan, "operation", None).model_dump(
                            mode="json", exclude_none=True
                        ).items() if getattr(plan, "operation", None) else [])
                    },
                }]
            facts = dict((result.debug or {}).get("editFacts") or {})
            session_service.stage_edit_archive(session_key, {
                "session_id": session_key,
                "draft_id": str(session_service.load_draft_id(session_key) or ""),
                "plan_id": str(pending.planId),
                "item_id": str(item.get("itemId") or ""),
                "original_request": original_request,
                "supplement": supplement,
                "operations": operations,
                "result": {
                    "summary": str(facts.get("summary") or ""),
                    "changeSetCount": len(
                        getattr(getattr(result, "changeSet", None), "changed", []) or []
                    ),
                    "applied": True,
                },
                "capability_version": self._catalog_version(),
            })
        except Exception as exc:  # noqa: BLE001 — 备料失败不该挡住接受
            logger.warning(
                "[agent.chat] 暂存待审核经验记录失败 sessionId=%s errorType=%s",
                session_key,
                type(exc).__name__,
            )

    @staticmethod
    def _catalog_version() -> str:
        """当前能力目录版本（写进记录，便于将来核对方法是否还适用）。"""
        try:
            from app.services.capability_catalog_service import catalog_version

            return catalog_version()
        except Exception:  # noqa: BLE001
            return ""

    def _try_answer_readonly_query(
        self, request: AgentRequest, definition: ReportDefinitionDraft
    ) -> AgentResponse | None:
        """能用确定性证据回答的能力查询，直接回答。

        只读查询的三条硬约束（20261022 template-editing react 架构改进方案）：

        1. 不改草稿；
        2. 不产生待确认计划；
        3. 不占「同一项修改最多一轮」的澄清轮次。

        这里只覆盖两类有登记证据的问题：可展示方式、已登记的编译粒度。
        其余能力问题无法用确定性证据回答，交给受约束的 ReAct 查证。

        这一轮**只回答、不执行**：句子里带的命令动词（导出 / 保存 / 发布 /
        重新开始……）由 :func:`_note_unexecuted_commands` 如实说明「没执行」。
        """
        message = request.message.strip()
        if not message or not self._is_readonly_question(message):
            return None

        answer = self._answer_readonly_query(request, definition, message)
        if answer is None:
            return None
        return self._note_unexecuted_commands(message, answer)

    def _answer_readonly_query(
        self, request: AgentRequest, definition: ReportDefinitionDraft, message: str
    ) -> AgentResponse | None:
        """快路正文：只用确定性证据回答，不改草稿、不产生待确认计划。"""
        scope = ToolScope(
            project_id=request.context.projectId,
            subject_ref=request.context.subjectRef,
            subject_id=request.context.subjectId,
        )
        plan = template_edit_engine.parse(
            message=message,
            definition=definition,
            selected_region_id=self._readonly_target_region(request, definition),
            scope=scope,
        )
        if plan.intent == EditIntent.SUGGEST_VISUALIZATION and not plan.needsClarification:
            options = "、".join(
                str(item["label"])
                for item in plan.operation.displayOptions
                if item.get("label")
            )
            # 回答要指明说的是哪一块：用户问的是「某张卡片能不能换个画法」。
            target = plan.target.matchedText or "当前卡片"
            return AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.USER_EDITING_TEMPLATE,
                reply=(
                    f"「{target}」当前可用的展示方式：{options or '未登记'}。"
                    "这是这块卡片当前数据形态支持的方式；草稿没有变化，"
                    "也没有生成待接受的修改计划。要换成其中某一种，说一声即可。"
                ),
                designSessionId=request.context.designSessionId,
                domainObjects=AgentResponseDomainObjects(
                    reportPolicyDraft=request.snapshots.reportPolicy,
                    reportDefinitionDraft=definition,
                ),
                debug={
                    "editOutcome": "readonly_answer",
                    "editPlanSource": "rule_readonly",
                    # 只读咨询**不动**临时卡片目标：这一轮既没开始也没结束
                    # 任何修改操作，既不释放（那是擅自结束当前操作），
                    # 也不改成咨询时提到的那张卡片（那不是用户选中的目标）。
                    # 缺字段 = 这一轮不更新目标，前后端语义一致。
                },
            )
        if plan.intent in {
            EditIntent.SUGGEST_VISUALIZATION,
            EditIntent.CHANGE_COMPILATION_GRAIN,
        } and not plan.target.regionId:
            return AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.USER_EDITING_TEMPLATE,
                reply="请指出要查询的正文卡片或数据源，我才能核对其能力；草稿没有变化。",
                designSessionId=request.context.designSessionId,
                domainObjects=AgentResponseDomainObjects(
                    reportPolicyDraft=request.snapshots.reportPolicy,
                    reportDefinitionDraft=definition,
                ),
                debug={"editOutcome": "readonly_answer"},
            )
        if (
            plan.intent == EditIntent.CHANGE_COMPILATION_GRAIN
            and plan.operation.supportedGrains
        ):
            # 「能按哪些粒度编译」是问能力，不是要求改粒度；
            # 「这个能按分钟看吗」也是问能力：即使点名了粒度，
            # 用户也只是在问行不行，不是让改。
            return self._build_readonly_grain_answer(request, plan)
        return None

    @staticmethod
    def _is_readonly_question(message: str) -> bool:
        """这句是在问，还是在下指令。

        疑问词只是必要条件：「改成按分钟粒度，可以吗」带着问号，
        但用户是在下指令。有明确改动动词的，一律按指令处理。

        词表由 :mod:`app.services.routing_rules` 独家持有（那边与意图门那套
        放在一起，理由见那边的注释）；这里只调用，不各留一份。
        """
        if any(word in message for word in routing_rules.EDIT_COMMAND_WORDS):
            return False
        return any(word in message for word in routing_rules.READONLY_QUESTION_WORDS)

    @staticmethod
    def _note_unexecuted_commands(message: str, response: AgentResponse) -> AgentResponse:
        """句子里带了命令动词、而这一轮只做了回答 → 如实说明「没执行」。

        代码审查 R1 §3.4：用户在编辑态选中一张卡片说「导出这个可以展示吗」，
        快路把整句当成咨询答了展示方式，「导出」这半句**既没执行、也没提示** ——
        那就是说假话。

        只说**「没有执行」**这一层意思：有没有导出按钮这类事实**没核实过**，
        不许替产品下结论（「这是界面上的操作」「这个我做不了」都不许说）。
        句子里有多个没执行的命令动词就都提。

        原有回答**逐字保留**，只在末尾补这一句。
        动词确实被这一轮执行了的（例如快路没回答、而是走了编辑分支），
        **不适用**这里 —— 那条路径根本不会走到本函数。
        """
        verbs = routing_rules.command_verbs_in(message)
        if not verbs:
            return response
        quoted = "".join(f"「{verb}」" for verb in verbs)
        response.reply = (
            f"{response.reply}"
            f"你说的{quoted}这一轮没有执行，我这一轮只做了回答。"
        )
        return response

    def _history_region_id(self, request: AgentRequest) -> str | None:
        """最近一次**已应用**的卡片级修改所在卡片。

        这是**历史**，不是活动目标：只用来解析「刚才那张」这类明确的历史
        指代，绝不当成 ``selectedRegionId`` 回传，也绝不因此高亮卡片。
        """
        session_key = current_session_key() or request.conversationId
        return session_service.load_last_applied_region_id(session_key)

    def _readonly_target_region(
        self, request: AgentRequest, definition: ReportDefinitionDraft
    ) -> str | None:
        """只读查询要回答哪张卡：精确名称 / 选中卡片优先，序数其次。"""
        selected_region_id = request.context.selectedRegionId
        reference = resolve_visible_reference(
            request.message,
            definition.regions,
            visible_region_ids=request.context.visibleRegionIds,
            selected_region_id=selected_region_id,
            history_region_id=self._history_region_id(request),
        )
        if reference.status == "RESOLVED" and self._reference_is_reliable(
            reference, request.context
        ):
            return reference.regionId
        return selected_region_id

    @staticmethod
    def _build_readonly_grain_answer(
        request: AgentRequest, plan: EditPlan
    ) -> AgentResponse:
        """回答「这个数据能按哪些粒度编译」：给登记事实，不改草稿。"""
        labels = {"MINUTE": "分钟", "HOUR": "小时", "DAY": "天"}
        grains = list(plan.operation.supportedGrains or [])
        source_ref = plan.operation.sourceRef or "当前数据源"
        requested = (plan.operation.grain or {}).get("unit")
        verdict = (
            f"当前数据源{'支持' if requested in grains else '不支持'}"
            f"{labels.get(requested, requested)}粒度。"
            if requested else ""
        )
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.USER_EDITING_TEMPLATE,
            reply=(
                f"{verdict}当前数据源「{source_ref}」登记支持的编译粒度："
                f"{'、'.join(labels.get(grain, grain) for grain in grains) or '未登记'}。"
                "这是能力登记里的事实，草稿没有变化；"
                "要改成哪个粒度，直接告诉我即可。"
            ),
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportPolicyDraft=request.snapshots.reportPolicy,
                reportDefinitionDraft=request.snapshots.reportDefinition,
            ),
            debug={
                "editOutcome": "readonly_answer",
                "editPlanSource": "rule_readonly",
                "editingIntent": plan.intent.value,
                # 同上：只读咨询不更新临时卡片目标（缺字段 = 不更新）。
                "supportedGrains": grains,
            },
        )

    # ---------- 意图识别门（工单 #58） ----------

    def _known_metric_names(self, request: AgentRequest) -> list[str]:
        """当前授权范围内已登记的指标名（供目录外新增判定用）。"""
        try:
            metrics = filter_visible(
                list_metrics(),
                project_id=request.context.projectId,
                subject_ref=request.context.subjectRef,
                subject_id=request.context.subjectId,
            )
        except Exception as exc:  # noqa: BLE001
            # 异常原文不进日志（#61）：留栈不留原文。
            logger.exception(
                "[agent.chat] step=metric_scope_lookup_failed errorType=%s",
                type(exc).__name__,
                exc_info=(type(exc), None, exc.__traceback__),
            )
            return []
        names: list[str] = []
        for item in metrics:
            for key in ("label", "metricRef"):
                value = str(item.get(key) or "").strip()
                if value:
                    names.append(value)
        return names

    async def _handle_json_input_turn(
        self,
        request: AgentRequest,
        session_key: str,
        *,
        design_turn: bool,
        json_input_marker: dict[str, Any] | None = None,
    ) -> AgentResponse | None:
        """用户 JSON 输入这一轮（工单 #64，JSON 入口补漏见工单 #66E）。

        返回 ``None`` 表示「这一轮不是 JSON 输入」，交给后面的流程。

        **这一轮只做服务端能确定的事**：

        1. **确定性校验**：语法、数组位置、规模上限（1 MB / 5,000 行 /
           50 个字段，任一超限**拒绝并提示**，不截取通过）、字段类型与缺失；
        2. **存一份**：原始记录数组只落在会话输入记录里（ADR 0004 §8 的
           豁免：这是用户数据，不是模拟业务数值）；
        3. **换成安全摘要**：本轮消息替换成「摘要 + 引用」——
           落库的聊天消息里不留完整数组（规格第 21 条）。

        校验不通过时**什么都不存**，也不调用模型：明确告诉用户哪里不对。

        ``json_input_marker`` 是个**出参**：本轮通过了 JSON 校验时，把
        来源标记（``accepted`` + 引用）写进去。设计轮的响应不是这里产的，
        调用方拿它把标记挂到出方案的那一轮上（工单 #66E 缺口一）。
        """
        # 认 JSON 段。两条路径互不干扰：
        #
        #   1. **含引号**的片段 —— 老判据，逐字不变；
        #   2. 没引号、但**明显是数据**的方括号数组（``[]``、``[1,2,3]``）——
        #      这类以前根本进不了 JSON 输入轮：用户粘了数据，服务端却当
        #      普通需求处理，给了一份**模拟示例**方案，界面一句提示都没有
        #      （工单 #66E 缺口二）。
        payload = routing_rules.detect_json_payload(request.message)
        if payload is None:
            payload = routing_rules.detect_data_array_payload(request.message)
        array_path = routing_rules.extract_array_path(request.message)
        if payload is None:
            # 有「用户想给 JSON」的**登记在案**信号（契约表 §4.3 的数组
            # 位置标记），却没给记录数组 → 明确告诉用户「没收到数据」，
            # 而不是给一份凑出来的报表（规格第 30 条）。
            if not routing_rules.has_json_input_intent(request.message):
                return None
            payload = ""
        note = routing_rules.strip_detected_json(request.message, payload)
        record, error = user_json_service.submit(
            session_id=session_key, text=payload, array_path=array_path
        )
        if error is not None:
            # 没通过校验：原始数据不落库，消息里也不留数组。
            request.message = "\n".join(
                part for part in (note, "（JSON 未通过校验，未保存）") if part
            )
            logger.warning(
                "[agent.chat] step=json_input_rejected conversationId=%s code=%s",
                request.conversationId,
                error.code,
            )
            return AgentResponse(
                conversationId=request.conversationId,
                state=request.state,
                reply=error.message,
                designSessionId=request.context.designSessionId,
                error=AgentError(
                    code=error.code,
                    message=error.message,
                    details=dict(error.details or {}),
                ),
                debug={"jsonInput": {"accepted": False, "code": error.code}},
            )

        summary = user_json_service.safe_summary(record)
        # 落库的用户消息只留摘要与引用：完整数组不复制到消息里。
        request.message = "\n".join(part for part in (note, summary) if part)
        reference = user_json_service.reference(record)
        issues = user_json_service.data_issues(record)
        if json_input_marker is not None:
            # 来源标记交给调用方：设计轮的响应是设计流程产的，这里出不了，
            # 但出方案的那一轮也得带上「用户 JSON 模式」（工单 #66E 缺口一）。
            # 形状与非设计轮**完全一致**：只有引用，没有原始数组。
            json_input_marker.update({"accepted": True, **reference})
        logger.info(
            "[agent.chat] step=json_input_accepted conversationId=%s inputId=%s "
            "version=%d rows=%d",
            request.conversationId,
            record.inputId,
            record.inputVersion,
            record.recordCount,
        )
        if design_turn:
            # 设计流程接管：模型只看字段结构、缺失与类型统计与有上限的样本，
            # 方案由用户确认后才把输入、映射与规则原子切生效。
            #
            # 来源标记已经交出去了（json_input_marker），出方案的那一轮
            # 会带上它 —— 以前这一轮把标记丢掉了，前端看不出数据是用户给的。
            return None
        reply = f"已收到你的 JSON 数据并保存：{summary}。"
        if issues:
            reply += "数据里有几处要说明：" + "；".join(issues[:3]) + "。"
        reply += "请告诉我你想用它做什么样的报表。"
        return AgentResponse(
            conversationId=request.conversationId,
            state=request.state,
            reply=reply,
            designSessionId=request.context.designSessionId,
            debug={"jsonInput": {"accepted": True, **reference}},
        )

    @staticmethod
    def _attach_json_input_marker(
        response: AgentResponse, marker: dict[str, Any] | None
    ) -> AgentResponse:
        """把「用户 JSON 模式」的来源标记挂到响应上（工单 #66E 缺口一）。

        挂进**既有的** ``debug`` 对象（与 ``debug.planVersionId`` 同一思路）：
        不新增顶层响应字段、不改协议版本。形状与非设计轮**完全一致** ——
        ``accepted`` + 引用，**没有原始数组**。

        没有 JSON 输入的轮次：响应里**不多出**这个键。
        """
        if not marker:
            return response
        response.debug = {**(response.debug or {}), "jsonInput": dict(marker)}
        return response

    def _classify_intent(self, request: AgentRequest) -> UserIntent:
        """编辑态的规则层意图判定（工单 #58）。

        意图识别必须排在任何会产生编辑候选的规则之前，所以这里算出来的
        意图会盖过规则快路自己判出来的操作 —— 规则自设的高置信度
        （时间窗 0.88）不能替代意图判断。
        """
        message = (request.message or "").strip()
        if not message:
            return UserIntent.UNKNOWN
        return classify_message_intent(
            message,
            known_metrics=self._known_metric_names(request),
            # 编辑态里「对象」就是当前这张草稿，不要求句子里点名业务对象。
            subject_required=False,
        )

    async def _handle_intent_before_edit(
        self, request: AgentRequest, intent: UserIntent
    ) -> AgentResponse | None:
        """意图识别门：排在任何会产生编辑候选的规则之前。

        工单 #58（规格第 45 条）：这一道门必须同时覆盖**确定性编辑快路**
        与**模型编辑支路**。咨询与问题反馈两类**只追加聊天** —— 不产生
        待接受的修改计划，也不改定义（契约表 §7.3）。

        工单 #65：目录外新增**不再**被这道门挡在快路之外 —— 目录外候选
        层就长在编辑引擎里，挡住快路等于让候选层永远走不到。目录外新增
        由编辑引擎产出**可澄清**或**带显式假设**的模拟候选。

        只在会产生编辑候选的编辑态生效（WAITING_USER_CONFIRM /
        USER_EDITING_TEMPLATE）。新建流程（文字方案阶段）有自己的意图
        判定与回答契约，不走这一道门。
        """
        if request.state not in {
            AgentState.WAITING_USER_CONFIRM,
            AgentState.USER_EDITING_TEMPLATE,
        }:
            return None
        if self._is_pure_delegation(request.message):
            # 「你自己决定 / 别问了」：用户已经明说不要再问。
            # 这一句不能被当成提问（去回答「好」）、也不能被当成修改指令。
            # 停止阻塞、给可见假设、**不代用户接受**（规格第 16 条）。
            return self._delegated_response(
                request, request.snapshots.reportDefinition
            )
        if intent is UserIntent.ISSUE_FEEDBACK:
            return self._analyze_issue_feedback(request)
        if intent is UserIntent.ASK_QUESTION:
            definition = request.snapshots.reportDefinition
            if definition is not None:
                # 能用确定性证据答的（有登记的展示方式 / 编译粒度）直接答。
                readonly = self._try_answer_readonly_query(request, definition)
                if readonly is not None:
                    # 确定性回答也走**同一套**只读契约（规格第 52 条、
                    # 契约表 §7.3）：同一套四态事实语义、同样只追加聊天。
                    return self._normalize_query_answer(request, readonly, None)
            route = RouteDecision(
                userIntent=UserIntent.ASK_QUESTION,
                routingAction=RoutingAction.CONTINUE_CURRENT,
                engineStage="intent_rule",
                reason="规则层判定为咨询：走只读事实查证与回答契约",
                collectedInfo=dict(request.collectedInfo),
            )
            return await self._handle_readonly_query(request, route, None)
        return None

    def _issue_analysis_region(
        self, request: AgentRequest, definition: ReportDefinitionDraft
    ) -> dict[str, Any] | None:
        """问题反馈说的是哪一张卡片。

        先按用户**看到的**可见顺序 / 精确名称定位；定位不到再退回
        名称与角色的模糊匹配。定位不到就是「证据不足」，不能猜。
        """
        reference = resolve_visible_reference(
            request.message,
            definition.regions,
            visible_region_ids=request.context.visibleRegionIds,
            selected_region_id=request.context.selectedRegionId,
            history_region_id=self._history_region_id(request),
        )
        if reference.status == "RESOLVED" and self._reference_is_reliable(
            reference, request.context
        ):
            region = next(
                (
                    item
                    for item in (definition.regions or [])
                    if item.get("id") == reference.regionId
                ),
                None,
            )
            if region is not None:
                return region
        return template_edit_engine.resolve_target_region(
            message=request.message,
            definition=definition,
            selected_region_id=request.context.selectedRegionId,
        )

    def _rendered_point_count(
        self, definition: ReportDefinitionDraft, region_id: str
    ) -> int | None:
        """渲染载荷里这张卡片实际渲染出多少个数据点。

        只取**点数**，不取任何业务数值：模拟载荷只在内存里读，
        不进日志、不进会话库（规格第 53 条）。
        """
        try:
            _, record = preview_service.run_preview(
                definitionId=str(
                    (definition.metadata or {}).get("name") or "current_definition"
                ),
                definitionDraft=definition.model_dump(mode="json"),
            )
        except Exception as exc:  # noqa: BLE001
            # 异常原文不进日志（#61）：留栈不留原文。
            logger.exception(
                "[agent.chat] step=issue_analysis_preview_failed errorType=%s",
                type(exc).__name__,
                exc_info=(type(exc), None, exc.__traceback__),
            )
            return None
        for item in record.regions or []:
            if item.get("regionId") != region_id:
                continue
            payload = item.get("payload") or {}
            points = payload.get("points")
            if isinstance(points, list):
                return len(points)
            rows = payload.get("rows")
            if isinstance(rows, list):
                return len(rows)
            return None
        return None

    def _analyze_issue_feedback(
        self, request: AgentRequest
    ) -> AgentResponse:
        """问题反馈：读实际定义、窗口、粒度与渲染载荷，解释并给建议。

        工单 #58：「昨日能耗趋势好丑啊，一个点……」不产生任何修改计划，
        改走问题分析。四条硬约束：

        1. 不改定义、不产生待接受计划；
        2. 走只读契约（query_answer）：业务阶段、待确认计划都不动；
        3. 证据不足就说证据不足，或给一个针对性的澄清；
        4. **不凭关键词指定修改值** —— 不因为句子里有「昨日」就把时间窗
           写成昨天（卡片名里的时间词只用来定位对象）。
        """
        definition = request.snapshots.reportDefinition
        if definition is None:
            return self._issue_analysis_response(
                request,
                analyze_region(definition=ReportDefinitionDraft(), region=None),
            )
        region = self._issue_analysis_region(request, definition)
        rendered = (
            self._rendered_point_count(definition, str(region.get("id") or ""))
            if region is not None
            else None
        )
        analysis = analyze_region(
            definition=definition, region=region, rendered_points=rendered
        )
        return self._issue_analysis_response(request, analysis)

    def _issue_analysis_response(
        self, request: AgentRequest, analysis: IssueAnalysis
    ) -> AgentResponse:
        """把问题分析收敛成「不推进业务」的只读回答。

        契约表 §7.3 硬边界：「咨询与问题分析**复用既有的只读事实查证与
        回答契约**（同一套四态事实语义）；查询工具与执行工具的权限
        **不合并**，业务对象**不重建**。」

        所以这里**不再自己拼一份**只读不变量（state / turnKind /
        toolRequests / uiActions / domainObjects / questions）——
        那些一律交给 :meth:`_normalize_query_answer`，与咨询路径
        **共用同一份实现**。两份逻辑各写一遍就会漂移：之前这里直接把
        客户端送来的请求快照当业务对象回传，而咨询路径取的是服务端
        会话记录里的可信对象（ADR 0002 §1「请求快照……不作事实依据」）。
        """
        reply = analysis.summary
        if not analysis.evidence_sufficient:
            reply = (
                f"{reply}\n请告诉我是哪一张卡片、哪里看着不对"
                "（比如「趋势图只有一根线」），我按实际定义给你核对。"
            )
        response = AgentResponse(
            conversationId=request.conversationId,
            state=request.state,
            reply=reply,
            designSessionId=request.context.designSessionId,
            debug={
                "queryMode": True,
                "userIntent": UserIntent.ISSUE_FEEDBACK.value,
                "editOutcome": "issue_analysis",
                "issueAnalysis": {
                    "regionId": analysis.region_id or None,
                    "targetLabel": analysis.target_label,
                    "windowLabel": analysis.window_label,
                    "grainLabel": analysis.grain_label,
                    "expectedPoints": analysis.expected_points,
                    "renderedPoints": analysis.rendered_points,
                    "evidenceSufficient": analysis.evidence_sufficient,
                },
            },
        )
        # 与咨询路径**同一套**归一化：业务对象取服务端可信记录，
        # 状态不推进、不发起执行类工具请求、保留原待确认菜单。
        return self._normalize_query_answer(request, response, None)

    async def _try_handle_template_edit(
        self, request: AgentRequest,
        rule_holder: dict[str, Any] | None = None,
    ) -> AgentResponse | None:
        """明确规则走确定性快路径；不明确的编辑交给业务 Agent 查证。

        ``rule_holder`` 是**出参**：快路解析好的编辑计划留一份给装配层
        （工单 #66 —— 口径澄清的选项要来自规则层）。快路自己返回 ``None``
        （交给模型支路）时，这份计划照样留得住。
        """
        if request.state not in {
            AgentState.WAITING_USER_CONFIRM,
            AgentState.USER_EDITING_TEMPLATE,
        }:
            return None

        message = request.message.strip()
        if not message:
            return None

        # USER_EDITING_TEMPLATE 下的三按钮：同意 / 重新开始 / 继续修改
        if request.state == AgentState.USER_EDITING_TEMPLATE:
            if message == CONFIRM_BUTTON_VALUE:
                return self._save_placeholder(request, RouteDecision())
            if message == RESTART_BUTTON_VALUE:
                # 聊天里的「重新开始」只**指按钮**（20261123 重构 05 §1）：
                # 重新生成本身由顶部按钮触发，服务端复位在按钮那条路里做
                # （作废候选/排队/旧菜单），聊天不代按。
                return self._edit_notice(
                    request,
                    "请点击报表上方的「重新生成」按钮：它会清掉当前的待确认"
                    "修改和排队的要求，回到可以输入新需求的状态。"
                    "已生成的草稿和历史会保留。",
                    ui_actions=["template_editing", "prompt_regenerate_button"],
                )
            if message == MODIFY_BUTTON_VALUE:
                # 用户选"继续修改"：回到追问
                return self._editing_prompt_response(
                    request,
                    reply="好的，请告诉我接下来想怎么改：删除、改标题、改指标、改数据源、改展示方式、改时间范围或 compilation 粒度？",
                )

        # ---- 聊天里的按钮请求与「就这样吧」（20261123 重构 05 §1）----
        #
        # 保存 / 重新开始只提示按钮位置，业务状态随按钮实际操作更新；
        # 「就这样吧」提示点确认卡（聊天不代替确认）；继续校验提示暂未开放。
        prompt = self._button_request_prompt(
            request, message,
            session_key=current_session_key() or request.conversationId,
        )
        if prompt is not None:
            return prompt

        definition = request.snapshots.reportDefinition
        if definition is None:
            return None

        # 入口判断：WAITING_USER_CONFIRM 下只有命中编辑关键词才进入；USER_EDITING_TEMPLATE 下所有非按钮都进入
        in_editing = request.state == AgentState.USER_EDITING_TEMPLATE
        hinted = any(word in message.lower() for word in TEMPLATE_EDIT_HINT_WORDS) or message == MODIFY_BUTTON_VALUE
        if not in_editing and not hinted:
            return None

        # 只读能力查询：能用确定性证据答的就直接答。
        # 不改草稿、不产生待确认计划，也不占修改澄清轮次。
        readonly = self._try_answer_readonly_query(request, definition)
        if readonly is not None:
            # 同样走**同一套**只读契约（规格第 52 条）：只追加聊天。
            return self._normalize_query_answer(request, readonly, None)

        # 用户说「你自己决定 / 别问了」：不再追问，但仍要把能做的改完。
        delegated = self._is_delegated_decision(message)

        prior = request.collectedInfo.get("pendingEditRequest")
        continuing = bool(prior) and not any(
            word in message for word in ("删除", "删掉", "改成", "改为", "换成", "新增", "取消")
        )
        effective_message = f"{prior} {message}" if continuing else message
        reference = resolve_visible_reference(
            effective_message,
            definition.regions,
            visible_region_ids=request.context.visibleRegionIds,
            selected_region_id=request.context.selectedRegionId,
            history_region_id=self._history_region_id(request),
        )
        selected_region_id = request.context.selectedRegionId
        # **用户从下拉里明确选出来的目标**（稳定区域 ID）：它比句子里出现的
        # 任何卡片名都硬 ——「在说明中引用『总告警数』」这句话里有两个卡片名，
        # 按名字猜会改错卡片。用户已经指明了，就按用户指明的来。
        explicit_region_id = self._explicit_region_choice(request, definition)
        if explicit_region_id:
            selected_region_id = explicit_region_id
            # 模型也要知道目标：它按 ``ctx.selectedRegionId`` 看当前选中区块。
            try:
                request.context.selectedRegionId = explicit_region_id
            except (AttributeError, ValueError):
                pass
        elif self._is_continuation_phrase(message):
            # **承接上一次修改**（20261123 重构 02 §3）：「再大一点」这类
            # 比较级说法没有点名对象 —— 目标就是**最近一次成功修改**的那张
            # 卡片（核对：同一草稿、目标仍存在）。不依赖卡片可见与否
            # （标题字号这类修改对隐藏卡片同样成立）。
            anchored = self._anchor_continuation_target(request, definition)
            if anchored:
                selected_region_id = anchored
                try:
                    request.context.selectedRegionId = anchored
                except (AttributeError, ValueError):
                    pass
            effective_message = (
                f"{effective_message}（承接上一次修改的卡片）"
                if anchored else effective_message
            )
        elif reference.status != "NOT_FOUND":
            if reference.status != "RESOLVED":
                # 指代词没选中对象、序数越界：先问清楚是哪一张。
                #
                # **正文里的编号不算数**（反馈 F02-01 / F02-07）：必须给一张
                # **可点的下拉**，选项值 = 当前草稿的**稳定区域 ID**。
                # 用户选中后前端把 value 原样发回来，服务端按 ID 认目标。
                return self._clarification_or_delegated(
                    request, definition,
                    reference.question or "请指出要改的正文卡片名称。",
                    choices=self._region_choice_options(reference),
                    intent="UNKNOWN", delegated=delegated,
                    question_id="edit_target_clarification",
                )
            if not self._reference_is_reliable(reference, request.context):
                return self._clarification_or_delegated(
                    request, definition,
                    "当前页面卡片顺序无法核对，请指出要改的卡片名称。",
                    choices=self._region_choice_options(reference),
                    intent="UNKNOWN", delegated=delegated,
                    question_id="edit_target_clarification",
                )
            # 用户这一轮明确指了对象（序数 / 名称 / 「刚才那张」）：
            # 以这句话为准，**覆盖**任何还挂在请求里的目标卡片。
            selected_region_id = reference.regionId

        anchor = request.collectedInfo.get("pendingEditTimeAnchor")
        logical_now = (
            datetime.fromisoformat(anchor)
            if isinstance(anchor, str)
            else datetime.now(ZoneInfo("Asia/Shanghai"))
        )
        # 工单 #58：时间窗的新值只来自**明确的改动动词片段**，
        # 或者「有效的澄清答案」（整句就是新值）。
        #
        # 没有改动动词时整句不是新值 —— 卡片名里的「昨日」只用来定位对象。
        # 旧实现在这里把整句送进时间解析，于是「昨日能耗趋势好丑啊，一个点……」
        # 被日锚点判成「已解析」，问题被静默吞掉。
        change_value = extract_change_value(effective_message)
        if not change_value and prior:
            # 上一轮在追问，这句是澄清答案：整句就是用户给的新值。
            change_value = effective_message
        resolved_time = resolve_time_expression(
            change_value, logical_now=logical_now
        )
        if resolved_time.status == "NEEDS_CLARIFICATION":
            request.collectedInfo["pendingEditTimeAnchor"] = logical_now.isoformat()
            choices = [
                QuestionOption(
                    value=effective_message.replace(
                        resolved_time.matchedText,
                        f"{resolved_time.matchedText} {option.label.split()[-1]}",
                        1,
                    ),
                    label=option.label,
                )
                for option in resolved_time.options
            ]
            return self._clarification_or_delegated(
                request, definition, resolved_time.question, choices=choices,
                intent=EditIntent.CHANGE_TIME_RANGE.value,
                region_id=selected_region_id or "",
                delegated=delegated,
            )

        scope = ToolScope(
            project_id=request.context.projectId,
            subject_ref=request.context.subjectRef,
            subject_id=request.context.subjectId,
        )
        plan = template_edit_engine.parse(
            message=effective_message,
            definition=definition,
            selected_region_id=selected_region_id,
            scope=scope,
            change_value=change_value,
            explicit_target_region_id=explicit_region_id or None,
        )
        if (
            plan.intent == EditIntent.CHANGE_DATA_SOURCE
            and re.search(r"按(?:分钟|小时|天)|(?:分钟|小时|天|日)级", effective_message)
        ):
            grain_unit = template_edit_engine._parse_grain(effective_message)
            composite = (
                template_edit_engine.plan_source_and_grain_change(
                    definition=definition,
                    region_id=plan.target.regionId,
                    grain_unit=grain_unit,
                    source_ref=plan.operation.sourceRef,
                    scope=scope,
                )
                if grain_unit and plan.target.regionId and plan.operation.sourceRef
                else None
            )
            if composite is None:
                return self._clarification_or_delegated(
                    request, definition,
                    "指定的数据源无法同时满足该卡片的指标字段和目标粒度；"
                    "本次没有修改草稿，请重新指定数据源或粒度。",
                    intent=EditIntent.CHANGE_COMPILATION_GRAIN.value,
                    region_id=plan.target.regionId,
                    delegated=delegated,
                )
            composite.confidence = plan.confidence
            plan = composite
        if (
            resolved_time.status == "RESOLVED"
            and plan.intent == EditIntent.CHANGE_TIME_RANGE
            and not plan.needsClarification
        ):
            plan.operation.timeWindow = resolved_time.timeWindow
            plan.operation.timeWindowLabel = resolved_time.label
        elif (
            resolved_time.status == "RESOLVED"
            and (resolved_time.timeWindow or {}).get("value", {}).get("type")
            == "FIXED_INTERVAL"
        ):
            # 明确钟点区间比「天」这类粒度误判更可信：
            # 用户给了起止时间，改的就是时间窗，走 FIXED_INTERVAL 协议。
            plan.intent = EditIntent.CHANGE_TIME_RANGE
            plan.needsClarification = not plan.target.regionId
            plan.clarificationQuestion = (
                "" if not plan.needsClarification
                else "你想把哪张卡片的时间范围改成这个具体时间段？"
            )
            if not plan.needsClarification:
                plan.operation.timeWindow = resolved_time.timeWindow
                plan.operation.timeWindowLabel = resolved_time.label
        if (
            plan.intent == EditIntent.CHANGE_COMPILATION_GRAIN
            and plan.needsClarification
            and plan.target.regionId
            and (plan.operation.grain or {}).get("unit")
        ):
            composite = template_edit_engine.plan_source_and_grain_change(
                definition=definition,
                region_id=plan.target.regionId,
                grain_unit=plan.operation.grain["unit"],
                scope=scope,
            )
            if composite is not None:
                composite.confidence = plan.confidence
                plan = composite
        if rule_holder is not None:
            # 规则层这份计划留一份给装配层（工单 #66）：口径澄清的选项
            # 必须来自规则层候选。**这里不再 parse 第二次**。
            rule_holder["plan"] = plan
        if plan.intent == EditIntent.SUGGEST_VISUALIZATION:
            return self._build_template_edit_response(
                request, template_edit_engine.apply(
                    plan=plan, definition=definition, scope=scope
                )
            )
        if plan.intent == EditIntent.SAVE_THEME:
            # 共享主题保存：影响摘要引擎已经算好了，这里把它变成
            # **待确认的候选**，用户点「接受修改」才落库（契约 0002 §8）。
            #
            # 存进 pendingEditPlan 的计划**不带 needsClarification**：
            # 澄清（影响摘要）已经在回复里说完了，别让装配层按
            # 「候选与当前草稿不一致」把它拒掉。
            plan.needsClarification = False
            return self._save_theme_candidate(request, plan, definition)
        if plan.intent == EditIntent.UNKNOWN or plan.needsClarification or plan.confidence < 0.7:
            if delegated:
                # 用户说了「别问了」：不再追问，改成可见假设 + 可选替代。
                # **不猜目标、不造空计划**（规格第 16、18 条）。
                return self._delegated_response(request, definition)
            # **规则层已经给出了本步合法选择** → 规则层说了算。
            #
            # 「这张卡已经满宽，不能再调宽，请选：加高 / 换一张 / 取消」
            # 「没有找到名为 X 的分组，请选：新建 / 重新指定 / 取消」——
            # 这类问题规则层**知道合法选项**，交给模型只会得到一句
            # "请重新说明"（或者更糟：把分组当成卡片，BUG-007）。
            #
            # 所以：规则层带选项时，**这一轮由规则层收口**，不再往下走模型。
            rule_choices = [
                item for item in (plan.operation.displayOptions or [])
                if isinstance(item, dict) and item.get("value")
            ]
            if rule_choices:
                result = template_edit_engine.apply(
                    plan=plan, definition=definition, scope=scope
                )
                response = self._build_template_edit_response(request, result)
                response.debug["editPlanSource"] = "rule_clarification"
                return response
            if isinstance(self._agent, FakeReportAgent):
                if plan.needsClarification or plan.intent == EditIntent.UNKNOWN:
                    result = template_edit_engine.apply(
                        plan=plan, definition=definition, scope=scope
                    )
                    response = self._build_template_edit_response(request, result)
                    response.debug["editPlanSource"] = "rule_no_model"
                    return response
                return self._edit_clarification_response(
                    request, plan.clarificationQuestion or "请再明确目标和修改内容。",
                    intent=plan.intent.value,
                    region_id=plan.target.regionId,
                )
            request.state = AgentState.USER_EDITING_TEMPLATE
            return None
        # ---- 统一 operations（20261123 重构 05 §3）----
        #
        # **规则直出已关闭**（20261130 第二次手动验收 01）：普通自然语言
        # 草稿修改不再由规则直接产出候选 —— 规则只识别到「相对加宽」就把
        # 「占满整个页面」当已处理的分歧就是这么来的（现场
        # edit-trace.jsonl:3560）。规则解析出的计划只留给口径澄清
        # （工单 #66，``rule_holder``）；真正的修改统一交给编辑子 Agent：
        # 读草稿 → 浏览统一工具目录 → 提交 operations → 副本试做 → 候选。
        #
        # 按**职责**保留的分支（都不是「普通修改」）：
        #   - 上面的按钮提示 / 只读查询 / 目标与时间澄清；
        #   - ``SUGGEST_VISUALIZATION``（只回建议清单，不改草稿）；
        #   - ``SAVE_THEME``（共享主题保存，自带影响摘要的程序化流程）。
        #
        # ``FakeReportAgent`` 是**显式测试模式**（没有编辑子 Agent 可跑），
        # 规则直出保留为测试口径：走同一条 operations → run_trial → 候选
        # 落库链，不放松任何校验。
        #
        # **澄清答案例外**：用户在回答规则层刚问的澄清（``pendingEditRequest``
        # 在场、这句里没有新的改动动词）时，按「澄清处理」职责留在规则层 ——
        # 口径选完直接出候选（同一件事的收口，不是一条新修改）。
        if not isinstance(self._agent, FakeReportAgent) and not continuing:
            request.state = AgentState.USER_EDITING_TEMPLATE
            return None
        converted_steps = translate_edit_plan(plan)
        if converted_steps is None:
            # 到这里还迁不过去 = 规则认出了意图但缺关键参数：
            # Fake 模式没有模型支路，回澄清。
            return self._edit_clarification_response(
                request,
                plan.clarificationQuestion or "请再明确目标和修改内容。",
                intent=plan.intent.value,
                region_id=plan.target.regionId,
            )
        from app.services.edit_item_service import load_preview_context
        from app.services.edit_trial_service import run_trial, summarize_facts

        trial = run_trial(
            definition=definition,
            operations=converted_steps,
            scope=scope,
            preview_context=load_preview_context(definition),
            original_request=str(
                request.collectedInfo.get("pendingEditRequest") or request.message or ""
            ),
            user_message=str(request.message or ""),
        )
        if not trial.ok:
            # 规则拟出的清单在副本上试做失败：**整批不生效**，草稿原样，
            # 把具体原因告诉用户（与试做失败反馈同口径）。
            first_error = (trial.errors or [{}])[0]
            reason_text = str(first_error.get("message") or trial.error_message or "")
            logger.warning(
                "[agent.edit] rule plan trial failed intent=%s reason=%s",
                plan.intent.value,
                reason_text[:120],
            )
            return self._edit_notice(
                request,
                f"这个修改没能形成可执行的方案：{reason_text}\n"
                "草稿没有变化，请换一种说法再说一次。",
                code="RULE_PLAN_TRIAL_FAILED",
            )
        facts = trial.facts
        facts["summary"] = summarize_facts(facts)
        rule_summary = _sanitize_internal_ids(
            facts.get("summary") or plan.summary or self._describe_rule_edit(plan, definition)
        )
        converted_steps = [dict(step) for step in converted_steps]
        cursor = 0
        for step in converted_steps:
            resolved = (trial.resolved_operations or [{}])[cursor] if cursor < len(trial.resolved_operations or []) else {}
            cursor += 1
            # 步骤摘要不搬执行回执（02）：回执进 Debug Trace，摘要只说
            # 「改了哪张卡片的什么」。
            message = str((resolved or {}).get("message") or "").strip()
            if message:
                step["summary"] = _sanitize_internal_ids(message)
        target_label = self._candidate_target_label(plan.target.regionId, definition)
        # 用户说了「你自己决定」：候选照出，但假设写在明面上，
        # 而且仍然要他自己点「确认修改」—— **不代用户接受**（规格第 16 条）。
        delegated_note = (
            f"\n（你让我自己决定，我按下面这个假设出的候选："
            f"{self._delegated_assumption(request, definition)}）"
            if delegated else ""
        )
        candidate = {
            "planId": f"plan_{uuid.uuid4().hex}",
            "draftRevision": self._candidate_draft_revision(definition),
            "targetRegionId": plan.target.regionId,
            "operations": converted_steps,
            "summary": rule_summary,
            "editPlan": plan.model_dump(mode="json"),
            # 统一确认卡（20261123 重构 05 §修改确认卡）：
            # 「改哪儿」用报表上的名称，「怎么改」按试做出来的实际差异说。
            "planFormat": "operations",
            "checked": True,
            "targetLabel": target_label,
            "changeSummary": rule_summary,
            "editFacts": facts,
            "refs": trial.refs,
            "resolvedOperations": trial.resolved_operations,
        }
        self._apply_candidate_identity(candidate)
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.USER_EDITING_TEMPLATE,
            reply=(
                f"待确认的修改：{rule_summary}\n"
                "点卡片上的「确认修改」后才会更新草稿。"
                f"{delegated_note}"
            ),
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportDefinitionDraft=definition,
                reportPolicyDraft=request.snapshots.reportPolicy,
            ),
            questions=[self._pending_edit_question(
                placeholder=plan.intent == EditIntent.ADD_METRIC,
            )],
            uiActions=["pending_edit_plan"],
            debug={
                "editOutcome": "candidate",
                "editPlanSource": "rule",
                "editingTargetRegionId": plan.target.regionId or None,
                "editingIntent": plan.intent.value,
                "pendingEditPlan": candidate,
            },
        )

    def _save_theme_candidate(
        self,
        request: AgentRequest,
        plan: EditPlan,
        definition: ReportDefinitionDraft,
    ) -> AgentResponse:
        """共享主题保存：先把**影响范围**说清楚，让用户确认，再原子提交。

        主题是数据库里的**共享对象**：保存它会影响所有在用这个主题的报表。
        所以不能「一句话就改了」，必须先给影响摘要、再由用户接受
        （契约 0002 §8）。

        这里只产出**待确认的候选**：真正的落库在用户点「接受修改」之后，
        由引擎的 SAVE_THEME 路径完成（confirm=True）。
        """
        summary = _sanitize_internal_ids(
            plan.summary or self._describe_rule_edit(plan, definition)
        )
        operation_steps = [{
            "intent": plan.intent.value,
            "operation": plan.operation.model_dump(mode="json", exclude_none=True),
            "summary": summary,
        }]
        candidate = {
            "planId": f"plan_{uuid.uuid4().hex}",
            "draftRevision": self._candidate_draft_revision(definition),
            "targetRegionId": plan.target.regionId,
            "operations": operation_steps,
            "summary": summary,
            "editPlan": plan.model_dump(mode="json"),
        }
        self._apply_candidate_identity(candidate)
        impact = (plan.clarificationQuestion or "").strip()
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.USER_EDITING_TEMPLATE,
            reply=(
                (f"{impact}\n\n" if impact else "")
                + f"待确认的修改：{summary}\n"
                "接受后才会保存主题。保存主题只改外观："
                "不改任何报表的数据、统计口径与布局。"
            ),
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportDefinitionDraft=definition,
                reportPolicyDraft=request.snapshots.reportPolicy,
            ),
            questions=[self._pending_edit_question()],
            uiActions=["pending_edit_plan"],
            debug={
                "editOutcome": "candidate",
                "editPlanSource": "rule",
                "editingTargetRegionId": plan.target.regionId or None,
                "editingIntent": plan.intent.value,
                "pendingEditPlan": candidate,
            },
        )

    @staticmethod
    def _candidate_target_label(
        region_id: str | None, definition: ReportDefinitionDraft
    ) -> str:
        """确认卡的「改哪儿」：用报表上的名称描述目标。

        没有目标区域（整页级 / 新建卡片）时如实说，不编一个卡片名。
        """
        region_id = str(region_id or "").strip()
        if not region_id:
            return "整页（全部正文卡片）"
        for region in definition.regions or []:
            if str(region.get("id") or "") == region_id:
                label = (
                    str(region.get("name") or "").strip()
                    or str((region.get("component") or {}).get("title") or "").strip()
                    or region_id
                )
                return f"「{label}」卡片"
        return "「要新增的卡片」"

    @staticmethod
    def _describe_rule_edit(
        plan: EditPlan, definition: ReportDefinitionDraft
    ) -> str:
        if plan.intent == EditIntent.ADD_METRIC:
            return AgentService._describe_append_metrics(plan, definition)
        if plan.intent == EditIntent.DELETE_METRIC:
            return AgentService._describe_delete_metrics(plan, definition)
        label = plan.target.matchedText or (definition.metadata or {}).get("name") or "当前报表"
        operation = plan.operation
        action = {
            EditIntent.RENAME_REPORT: "修改报表名称",
            EditIntent.DELETE_SECTION: "删除卡片",
            EditIntent.DELETE_METRIC: "删除卡片里的指标",
            EditIntent.RENAME_SECTION: "修改卡片标题",
            EditIntent.ADD_SECTION: "新增卡片",
            EditIntent.CHANGE_DATA_SOURCE: "更换数据源",
            EditIntent.CHANGE_COMPILATION_GRAIN: "修改编译粒度",
            EditIntent.CHANGE_TIME_RANGE: "修改时间窗",
            EditIntent.CHANGE_METRIC: "更换指标",
            EditIntent.CHANGE_VISUALIZATION: "更换展示形式",
            EditIntent.CHANGE_TOP_N: "修改排名数量",
            EditIntent.CHANGE_SORT: "修改排序",
            EditIntent.APPLY_PRESENTATION: "调整排版与外观",
            EditIntent.SAVE_THEME: "保存共享主题",
        }.get(plan.intent, "修改")
        details = [
            f"{name}：{value}"
            for name, value in (
                ("新标题", operation.newTitle),
                # 数据源 / 指标 / 粒度 / 展示形式：一律说**业务语言**，
                # 不点内部标识（sourceRef / metricRef / MINUTE / BAR）。
                ("数据源", _source_display_label(operation.sourceRef)),
                ("指标", _metric_display_label(operation.metricRef)),
                (
                    "粒度",
                    _GRAIN_LABELS.get(
                        str((operation.grain or {}).get("unit") or ""),
                        "",
                    ),
                ),
                ("时间窗", operation.timeWindowLabel),
                ("排名数量", operation.topN),
                (
                    "展示形式",
                    _CHART_FORM_LABELS.get(
                        str(operation.chartKind or ""),
                        _DISPLAY_FORM_LABELS.get(
                            str(operation.componentType or ""), "",
                        ),
                    ),
                ),
            )
            if value is not None and value != ""
        ]
        suffix = "；".join(details)
        return (
            f"对「{label}」{action}" + (f"（{suffix}）" if suffix else "") + "。"
            "报表示意使用全虚拟模拟数据；只有明确要求名称占位的指标不出数值。"
        )

    @staticmethod
    def _describe_delete_metrics(
        plan: EditPlan, definition: ReportDefinitionDraft
    ) -> str:
        """删除指标的**建议文字**：说清楚删哪张卡片里的**哪一个指标**。

        卡片本身**保留** —— 不能写成「删除卡片」，也不出现内部标识
        （metricKey / simulatedId / fieldRef）。
        """
        deletions = list(plan.operation.deleteMetrics)
        label = plan.target.matchedText or "当前卡片"
        names = "、".join(
            str(item.label or item.intent) for item in deletions if (
                str(item.label or item.intent)
            )
        )
        if not names:
            return (
                f"在「{label}」这张卡片上删掉指定的指标，卡片本身保留。"
                "报表示意使用全虚拟模拟数据。"
            )
        return (
            f"在「{label}」这张卡片上删掉 {len(deletions)} 个指标：{names}；"
            "卡片本身和其它指标保留。"
            "报表示意使用全虚拟模拟数据。"
        )

    @staticmethod
    def _describe_append_metrics(
        plan: EditPlan, definition: ReportDefinitionDraft
    ) -> str:
        """追加指标的**建议文字**：具体到用户能看懂。

        说清楚四件事：出现在**哪张卡片**上、加**哪几个**、**什么展示形式**、
        **统计哪段时间**。不出现「计划 / 参数 / 字段」这类内部词。
        """
        additions = list(plan.operation.addMetrics)
        label = plan.target.matchedText or "当前卡片"
        region = next(
            (
                item for item in (definition.regions or [])
                if item.get("id") == plan.target.regionId
            ),
            None,
        )
        form = _display_form_label(region or {})
        window = _time_range_label(definition, plan.target.regionId)
        names = "、".join(
            str(item.label or item.intent) for item in additions
        )
        placeholders = [
            str(item.label or item.intent)
            for item in additions
            if str(item.displayMode or "") == DISPLAY_MODE_PLACEHOLDER_ONLY
        ]
        parts = [
            f"在「{label}」这张{form}上追加 {len(additions)} 个指标：{names}",
            f"展示形式：沿用这张卡片的{form}",
            f"统计范围：{window}",
        ]
        if placeholders:
            parts.append(
                "其中 " + "、".join(placeholders) + " 按你说的先占位：只显示名称，不出数值"
            )
        else:
            parts.append("数据按模拟示例展示")
        return "；".join(parts) + "。原有指标保留。"

    @staticmethod
    def _edit_clarification_response(
        request: AgentRequest, question: str, *,
        choices: list[QuestionOption] | None = None,
        intent: str = "UNKNOWN",
        region_id: str = "",
        question_id: str = "",
    ) -> AgentResponse:
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.USER_EDITING_TEMPLATE,
            reply=question,
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportDefinitionDraft=request.snapshots.reportDefinition,
                reportPolicyDraft=request.snapshots.reportPolicy,
            ),
            questions=[AgentQuestion(
                id=question_id or (
                    "edit_time_clarification" if choices else "edit_reference_clarification"
                ),
                prompt=question,
                expects="SINGLE_CHOICE" if choices else "TEXT",
                options=choices or [],
                selectionOnly=bool(choices),
            )],
            uiActions=["ask_template_edit_detail"],
            debug={
                "editOutcome": "clarification",
                "editingIntent": intent,
                "editingTargetRegionId": region_id or None,
            },
        )

    def _build_template_edit_response(
        self,
        request: AgentRequest,
        result: EditResult,
        *,
        plan: dict[str, Any] | None = None,
    ) -> AgentResponse:
        """把 TemplateEditEngine 的 EditResult 包成 AgentResponse。"""
        intent_value = result.plan.intent.value
        debug: dict[str, Any] = {
            "editingIntent": intent_value,
            "editPlan": result.plan.model_dump(mode="json"),
        }
        if result.markdownPreview:
            debug["markdownPreview"] = result.markdownPreview
        debug.update(result.debug or {})

        # 需要追问：保留当前草稿，不写 ChangeSet
        if result.needsClarification:
            # 这一轮的操作**还没结束**（还要追问）：保留必要的目标，
            # 后面追问的答案要落在同一张卡片上。
            debug["editingTargetRegionId"] = result.editingTargetRegionId
            questions = self._edit_clarification_questions(result)
            return AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.USER_EDITING_TEMPLATE,
                reply=result.clarificationQuestion
                or result.reply
                or "请再明确一下你想怎么修改。",
                designSessionId=request.context.designSessionId,
                domainObjects=AgentResponseDomainObjects(
                    reportPolicyDraft=request.snapshots.reportPolicy,
                    reportDefinitionDraft=result.draftBeforeEdit
                    or request.snapshots.reportDefinition,
                ),
                questions=questions,
                uiActions=["template_editing", "ask_template_edit_detail"],
                debug=debug,
            )

        # SUGGEST_VISUALIZATION：只给候选，不改草稿
        if result.plan.intent == EditIntent.SUGGEST_VISUALIZATION:
            # 候选待接受：操作还没结束，保留目标。
            debug["editingTargetRegionId"] = result.editingTargetRegionId
            option_values = [
                str(opt.get("label"))
                for opt in result.plan.operation.displayOptions
                if opt.get("label")
            ]
            return AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.USER_EDITING_TEMPLATE,
                reply=result.reply or "以下是可选的展示方式：",
                designSessionId=request.context.designSessionId,
                domainObjects=AgentResponseDomainObjects(
                    reportPolicyDraft=request.snapshots.reportPolicy,
                    reportDefinitionDraft=result.draftBeforeEdit
                    or request.snapshots.reportDefinition,
                ),
                questions=[
                    AgentQuestion(
                        id="suggest_visualization",
                        prompt="请选择展示方式：",
                        expects="SINGLE_CHOICE",
                        options=[
                            QuestionOption(value=val, label=val) for val in option_values
                        ]
                        or [QuestionOption(value="取消", label="取消")],
                        selectionOnly=True,
                    )
                ],
                uiActions=["template_editing", "suggest_visualization"],
                debug=debug,
            )

        # 正常应用成功：返回新草稿 + ChangeSet。
        #
        # 接受只批准本次修改，执行后回 NEXT_ACTION，不自动保存整份草稿。
        #
        # 修改**已经落地**：这一轮的操作到此结束 → 显式释放临时卡片目标
        # （``None``），下一轮回到草稿级，不会再被上一张卡片框住。
        #
        # 草稿、版本、对话历史都不受影响：释放的只是「当前选中的卡片」。
        debug["editingTargetRegionId"] = None
        if result.editingTargetRegionId:
            # 历史（不是活动目标）：这次改的是哪张卡片。只有明确说了
            # 「刚才那张」才读得到它；它不会被回传成 selectedRegionId，
            # 也不会高亮任何卡片。
            debug["lastAppliedRegionId"] = result.editingTargetRegionId
        response = AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.USER_EDITING_TEMPLATE,
            reply=result.reply or "已更新草稿。",
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportPolicyDraft=request.snapshots.reportPolicy,
                reportDefinitionDraft=result.draftAfterEdit,
                changeSet=result.changeSet,
            ),
            # 接受成功后不再挂「同意 / 修改 / 重新开始」菜单
            # （20261123 重构 05 §1：统一编辑状态，聊天直接可用）。
            questions=[],
            uiActions=["template_edit_applied"],
            debug=debug,
        )
        # 右侧那块画的是什么：与设计轮**同一个入口**生成示意载荷
        # （report_design_service._attach_report_preview_payload → 内部走
        # preview_service.build_report_preview_payload）。
        #
        # 工单 #66 C2 F-3：这一轮原来**不带**载荷，前端收到 null → 右侧
        # 保持旧载荷不刷新。这里按**新定义**（含新增区域）补上，载荷生成
        # 口径与「确认方案」「点同意」两轮完全一致，不另起一套。
        #
        # 只多挂这一个字段：其它字段、字段位置、取值域一个字都不动。
        # 载荷**不落库**（模拟业务数值不进会话库，见
        # session_service._persisted_response_payload）。
        return report_design_service._attach_report_preview_payload(
            request,
            response,
            definition=result.draftAfterEdit,
            plan=plan,
        )

    def _editing_prompt_response(
        self, request: AgentRequest, *, reply: str
    ) -> AgentResponse:
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.USER_EDITING_TEMPLATE,
            reply=reply,
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportPolicyDraft=request.snapshots.reportPolicy,
                reportDefinitionDraft=request.snapshots.reportDefinition,
            ),
            questions=self._editing_prompt_questions(),
            uiActions=["template_editing", "ask_template_edit_detail"],
            debug={
                "editingIntent": "UNKNOWN",
                # 显式释放（不是「缺字段」）：点普通「修改」= 开启**新一轮
                # 草稿级**编辑，上一轮的临时卡片目标到此结束。
                #
                # 必须给确定的释放语义：前端按「有没有这个键」区分
                # 「本轮不更新目标」和「本轮释放目标」，缺字段会被当成
                # 「不更新」—— 上一张卡片就留在了下一轮请求里。
                "editingTargetRegionId": None,
            },
        )

    @staticmethod
    def _editing_prompt_questions() -> list[AgentQuestion]:
        # 「已选修改 / 继续调整」之后的**统一对话**入口：这里不锁，
        # 用户可以一起问、一起提反馈、一起改（规格第 58 条）。
        return [
            AgentQuestion(
                id="template_edit_action",
                prompt="请选择或直接输入修改要求：",
                expects="SINGLE_CHOICE",
                lockScope=LOCK_SCOPE_NONE,
                allowsOther=True,
                otherLabel="其他",
                otherPlaceholder="直接输入修改要求或补充说明",
                options=[
                    # 选项文案是**用户看得到**的：说业务词，不说内部术语
                    # （原来的「删除这个 section」「改 compilation 粒度」把
                    #  section / compilation 直接摆在了界面上）。
                    # 取值本身也要能被引擎认出来：「删除」命中删除动词、
                    # 「粒度」命中粒度话题词，所以换掉说法的语义不变。
                    QuestionOption(value="删除这张卡片", label="删除这张卡片"),
                    QuestionOption(value="改标题", label="改标题"),
                    QuestionOption(value="改指标", label="改指标"),
                    QuestionOption(value="改数据源", label="改数据源"),
                    QuestionOption(value="改展示方式", label="改展示方式"),
                    QuestionOption(value="改时间范围", label="改时间范围"),
                    QuestionOption(value="改统计粒度", label="改统计粒度"),
                ],
            )
        ]

    @staticmethod
    def _edit_clarification_questions(result: EditResult) -> list[AgentQuestion]:
        """需要追问时给用户的那张卡（**新**的一张）。

        粒度这一类有固定选项 → 给选项卡；其余一律给「统一对话」入口卡
        （不锁输入，用户直接说要怎么改就行）。

        纠正执行完还差一步时用同一张卡：原来那张（确认修改）针对的是
        **已被处理**的计划，已经作废，不能让用户再答一次。
        """
        if (
            result.plan.intent == EditIntent.CHANGE_COMPILATION_GRAIN
            and result.plan.operation.supportedGrains
        ):
            return [
                AgentQuestion(
                    id="compilation_grain",
                    prompt="请选择当前数据源支持的粒度：",
                    expects="SINGLE_CHOICE",
                    options=[
                        QuestionOption(
                            value=f"按{_GRAIN_LABELS.get(grain, grain)}粒度",
                            label=_GRAIN_LABELS.get(grain, grain),
                        )
                        for grain in result.plan.operation.supportedGrains
                    ],
                    selectionOnly=True,
                )
            ]
        # **本步合法选择**：计划里带了选项就给选项卡。
        #
        # 选项卡 = 待选步骤 → 普通输入、发送、Enter 与快捷入口**全程锁住**
        # （前端按 lockScope 判定；这里显式写 input_and_menu，不靠推导）。
        # 那些选项挂在计划的 ``displayOptions`` 上，含义是"这一步可以选什么"。
        choices = [
            QuestionOption(
                value=str(item.get("value")),
                label=str(item.get("label") or item.get("value")),
            )
            for item in (result.plan.operation.displayOptions or [])
            if isinstance(item, dict) and item.get("value")
        ]
        if choices:
            return [
                AgentQuestion(
                    id="edit_clarification_choice",
                    prompt=result.clarificationQuestion or "请选择下一步操作：",
                    expects="SINGLE_CHOICE",
                    options=choices,
                    selectionOnly=True,
                    lockScope=LOCK_SCOPE_INPUT_AND_MENU,
                )
            ]
        return AgentService._editing_prompt_questions()

    @staticmethod
    def _editing_confirm_questions() -> list[AgentQuestion]:
        # NEXT_ACTION 与待确认修改菜单不同：「其他」可直接提出下一项修改。
        return [
            AgentQuestion(
                id="template_edit_confirm",
                prompt="请选择下一步操作：",
                expects="SINGLE_CHOICE",
                options=[
                    QuestionOption(value=CONFIRM_BUTTON_VALUE, label="同意"),
                    QuestionOption(value=MODIFY_BUTTON_VALUE, label="修改"),
                    QuestionOption(value=RESTART_BUTTON_VALUE, label="重新开始"),
                ],
                selectionOnly=True,
                allowsOther=True,
                otherLabel="其他",
                otherPlaceholder="直接输入修改要求",
            )
        ]

    @staticmethod
    def _protocol_error(
        request: AgentRequest, *, code: str, message: str
    ) -> AgentResponse:
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.BLOCKED_OR_UNSUPPORTED,
            reply=message,
            designSessionId=request.context.designSessionId,
            error=AgentError(code=code, message=message),
        )

    def _apply_context_route(
        self, request: AgentRequest, route: RouteDecision
    ) -> AgentResponse | None:
        """执行 ContextEngine 的路由决策。

        返回 None 表示继续交给业务 Agent；返回 AgentResponse 表示已短路处理。
        """
        action = route.routingAction
        log_timeline_step("apply_context_route")
        logger.info(
            "[agent.chat] step=apply_context_route conversationId=%s action=%s target=%s",
            request.conversationId,
            action.value,
            route.targetState.value if route.targetState else None,
        )

        if action == RoutingAction.CONTINUE_CURRENT:
            return None

        if action == RoutingAction.JUMP_STATE:
            target = route.targetState or AgentState.ANALYZING
            if target == AgentState.ANALYZING:
                request.state = AgentState.ANALYZING
                return None
            if target == AgentState.SAVE_DEFINITION_DRAFT:
                return self._save_placeholder(request, route)
            request.state = target
            return None

        if action == RoutingAction.ASK_INTERRUPT_CONFIRMATION:
            return AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.INTERRUPT_CONFIRMING,
                reply=route.reply or "当前流程还在进行中。你确定要打断并重新开始吗？",
                designSessionId=request.context.designSessionId,
                questions=[
                    AgentQuestion(
                        id="interrupt_confirm",
                        prompt="是否确认打断当前流程？",
                        expects="SINGLE_CHOICE",
                        options=[
                            QuestionOption(value="确认，重新开始", label="确认，重新开始"),
                            QuestionOption(value="取消，继续当前流程", label="取消，继续当前流程"),
                        ],
                    )
                ],
                uiActions=["confirm_interrupt", "cancel_interrupt"],
            )

        if action == RoutingAction.ANSWER_IN_PLACE:
            return AgentResponse(
                conversationId=request.conversationId,
                state=request.state,
                reply=route.reply or "我在。你可以继续告诉我是要确认、修改、重做还是提问。",
                designSessionId=request.context.designSessionId,
                questions=self._suggestion_questions(request),
                uiActions=["suggest_prompt"],
            )

        if action == RoutingAction.ASK_CLARIFICATION:
            question = route.nextQuestion or route.reply or "请再补充一下你想看什么对象、时间范围和指标。"
            return AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.NEEDS_CLARIFICATION,
                reply=question,
                designSessionId=request.context.designSessionId,
                questions=[
                    AgentQuestion(
                        id="context_missing_info",
                        prompt=question,
                        expects="TEXT",
                        relatesTo=",".join(route.missingInfo) if route.missingInfo else None,
                    )
                ],
                uiActions=["ask_clarification"],
            )

        if action == RoutingAction.BLOCK:
            return self._blocked_by_route(request, route)

        return None

    def _blocked_by_route(
        self, request: AgentRequest, route: RouteDecision
    ) -> AgentResponse:
        """路由层明确阻断：越权范围 / 未登记指标。

        必须给前端可展示的 blocks（code / message / alternatives），
        而不是只回一个协议错误 —— 否则用户看到的是「操作失败」，
        不知道到底哪里越权、哪个指标没登记。
        """
        message = route.blockMessage or route.reply or "这个操作当前不支持。"
        reply = route.reply or message
        code = route.blockCode or "OUT_OF_SCOPE"
        logger.info(
            "[agent.chat] step=blocked_by_route conversationId=%s code=%s messageLength=%d",
            request.conversationId,
            code,
            # 阻断说明会点名用户要的指标（用户原话），回复正文同理 ——
            # 整句不进日志（#61 AC#1），只留长度。
            len(message or ""),
        )
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.BLOCKED_OR_UNSUPPORTED,
            reply=reply,
            designSessionId=request.context.designSessionId,
            blocks=[
                AgentBlock(
                    code=code,
                    message=message,
                    alternatives=list(route.blockAlternatives),
                )
            ],
            error=AgentError(code="BLOCKED_BY_CONTEXT_ENGINE", message=reply),
            uiActions=["continue_editing"],
        )

    @staticmethod
    def _session_report_plan(request: AgentRequest) -> dict[str, Any] | None:
        """会话快照里**那份文字方案**（没有就 None）。

        载荷生成要用它做**历史定义**的只读语义适配（方案里的板块 → 区域），
        跟读会话那条路（``sessions.py`` 的 ``_with_report_preview_payload``）
        同源：那边取的是 ``snapshot["reportPlan"]``，这边取的是同一个键。
        """
        session_key = current_session_key() or request.conversationId
        try:
            record = session_service.repository.get_session(session_key)
        except Exception as exc:  # noqa: BLE001
            # 异常原文不进日志（#61）：留栈不留原文。
            logger.exception(
                "[agent.chat] step=read_report_plan_failed sessionId=%s errorType=%s",
                session_key,
                type(exc).__name__,
                exc_info=(type(exc), None, exc.__traceback__),
            )
            return None
        snapshot = (record.snapshot if record else None) or {}
        plan = snapshot.get("reportPlan")
        return plan if isinstance(plan, dict) else None

    def _save_placeholder(
        self, request: AgentRequest, route: RouteDecision
    ) -> AgentResponse:
        """用户确认草稿后真正落库。

        数据来源优先级：
            1. 请求 snapshots.reportDefinition / reportPolicy（前端带回当前草稿）；
            2. 没有的话返回错误，提示先重新生成。
        """
        policy = request.snapshots.reportPolicy
        definition = request.snapshots.reportDefinition
        if policy is None or definition is None:
            logger.warning(
                "[agent.chat] step=save_missing_draft conversationId=%s",
                request.conversationId,
            )
            return self._protocol_error(
                request,
                code="SAVE_MISSING_DRAFT",
                message="没有可保存的草稿，请先重新生成报表草稿再确认。",
            )

        saved = definition_save_service.save(
            definitionId=request.context.reportDefinitionId,
            policyDraft=policy.model_dump(mode="json"),
            definitionDraft=definition.model_dump(mode="json"),
        )
        if definition.metadata.get("templateBinding"):
            definition = definition.model_copy(deep=True)
            # 草稿自己的版本号（``metadata.revision``）**不能**让给保存次数：
            # 它是**编辑链**的版本（每改一次 +1），会话恢复、预览版本校对都
            # 按它认「这是哪一版草稿」。保存次数另记一个字段（``savedRevision``），
            # 两者互不占用 —— 否则保存一次就会把版本号拽回保存次数，下一次
            # 编辑会被当成旧草稿拦掉。
            definition.metadata.update({
                "definitionId": saved.definitionId,
                "savedRevision": saved.revision,
            })
            saved.definitionDraft = definition.model_dump(mode="json")
        logger.info(
            "[agent.chat] step=save_done conversationId=%s definitionId=%s revision=%s",
            request.conversationId,
            saved.definitionId,
            saved.revision,
        )

        # 面向用户：**业务语言**。定义 id / 版本号这类内部标识不出口 ——
        # 它们在下面的 ``toolRequests`` 里，前端要用得到。
        reply = "草稿已保存，后续流程待接入。"
        response = AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.ANALYZING,
            reply=reply,
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(
                reportPolicyDraft=policy,
                reportDefinitionDraft=definition,
            ),
            toolRequests=[
                ToolRequest(
                    id="req_save_confirmed",
                    type="SAVE_DEFINITION_DRAFT",
                    target="JavaReportService",
                    arguments={
                        "definitionId": saved.definitionId,
                        "revision": saved.revision,
                    },
                ),
            ],
            uiActions=["save_definition_draft"],
        )
        # 右侧那块画的是什么：与「确认方案」「接受修改」**同一个入口**生成示意
        # 载荷（report_design_service._attach_report_preview_payload → 内部走
        # preview_service.build_report_preview_payload），不另起一套。
        #
        # 工单 #66 C2 F-3（判据 2）：界面上的「点同意」走的就是这条
        # （template_edit_confirm → 同意 → _save_placeholder），草稿刚在这一轮
        # 落库 —— 这一轮**也要**带载荷，否则右侧要等整页刷新才出现新板块。
        #
        # 载荷按**刚落库的那份定义**生成 —— 就是响应里 reportDefinitionDraft
        # 那一份（已回填 definitionId / revision），与前端的版本校对
        # （binding.definitionVersion ?? meta.revision）**同源**，不会被判成
        # 过期版本。时间窗沿用会话里冻结的那一份（previewContext）。
        #
        # 只多挂这一个字段；载荷**不落库**（模拟业务数值不进会话库，见
        # session_service._persisted_response_payload）。
        response = report_design_service._attach_report_preview_payload(
            request,
            response,
            definition=definition,
            plan=self._session_report_plan(request),
        )
        # Reset the persisted design phase too, so the next message starts a new plan.
        return report_design_service.restart_design(
            request, state=report_design_service.load_state(request), response=response,
        )

    # ---------- 节点 6-11 自动推进 ----------

    def _auto_advance(self, request: AgentRequest) -> AgentResponse | None:
        """前端发来 __advance__ 时，根据当前 state 走对应 handler。"""
        state = request.state
        if state == AgentState.SAVE_DEFINITION_DRAFT:
            response = AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.ANALYZING,
                reply="草稿已保存，后续流程待接入。",
                designSessionId=request.context.designSessionId,
            )
            return report_design_service.restart_design(
                request, state=report_design_service.load_state(request), response=response,
            )
        if state == AgentState.VALIDATING:
            return self._handle_validating(request)
        if state == AgentState.PREVIEWING:
            return self._handle_previewing(request)
        if state == AgentState.PREVIEW_READY:
            return self._handle_preview_ready(request)
        if state == AgentState.RENDERING:
            return self._handle_rendering(request)
        return None

    def _handle_save_to_validating(self, request: AgentRequest) -> AgentResponse:
        """节点 6 → 7：SAVE_DEFINITION_DRAFT → VALIDATING（展示 loading）。"""
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.VALIDATING,
            reply="正在校验报表定义（结构 / 字段 / 指标 / 权限 / 能力）…",
            designSessionId=request.context.designSessionId,
            uiActions=["start_validating", "advance_to_validating"],
        )

    def _handle_validating(self, request: AgentRequest) -> AgentResponse:
        """节点 7：VALIDATING → PREVIEWING 或 VALIDATION_FAILED。"""
        definition = request.snapshots.reportDefinition
        definition_dict = (
            definition.model_dump(mode="json") if definition is not None else None
        )
        saved = (
            definition_save_service.get(request.context.reportDefinitionId)
            if request.context.reportDefinitionId
            else None
        )
        # 若 snapshot 没带，从内存版 saved 取
        if definition_dict is None and saved is not None:
            definition_dict = saved.definitionDraft

        result = validate_definition(definition_dict)

        if result.passed:
            reply = "校验通过（结构 / 字段 / 指标 / 权限 / 能力），开始跑预览…"
            return AgentResponse(
                conversationId=request.conversationId,
                state=AgentState.PREVIEWING,
                reply=reply,
                designSessionId=request.context.designSessionId,
                toolRequests=[
                    ToolRequest(
                        id="req_run_preview",
                        type="RUN_PREVIEW",
                        target="JavaPreviewEngine",
                        arguments={
                            "definitionId": request.context.reportDefinitionId,
                            # 预览跑的是**已保存的那一版**：这是保存次数，
                            # 不是草稿自己的版本号（两者是不同计数器，
                            # 见 ``_save_placeholder``）。
                            "revision": (
                                saved.revision
                                if saved is not None
                                else request.context.baseDefinitionRevision
                            ),
                        },
                    )
                ],
                uiActions=["validation_passed", "advance_to_previewing"],
                debug={"validation": result.model_dump(mode="json")},
            )

        # 校验失败
        reply = "校验未通过，有以下问题：\n" + summarize_issues_for_user(result)
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.VALIDATION_FAILED,
            reply=reply,
            designSessionId=request.context.designSessionId,
            uiActions=["validation_failed", "offer_fix"],
            debug={"validation": result.model_dump(mode="json")},
        )

    def _handle_previewing(self, request: AgentRequest) -> AgentResponse:
        """节点 9：PREVIEWING → PREVIEW_READY。"""
        definition = request.snapshots.reportDefinition
        definition_dict = (
            definition.model_dump(mode="json") if definition is not None else None
        )
        definition_id = request.context.reportDefinitionId or "def_unknown"
        if definition_dict is None and request.context.reportDefinitionId:
            saved = definition_save_service.get(request.context.reportDefinitionId)
            if saved is not None:
                definition_dict = saved.definitionDraft

        if definition_dict is None:
            return self._protocol_error(
                request,
                code="PREVIEW_MISSING_DEFINITION",
                message="没有可预览的报表定义，请先保存并校验草稿。",
            )

        preview, record = preview_service.run_preview(
            definitionId=definition_id,
            definitionDraft=definition_dict,
        )

        reply = (
            f"预览已生成（{preview.reportRunId}）。"
            f"{record.snapshot.roomName} {record.snapshot.logicalDate} 总耗电 "
            f"{record.snapshot.totalEnergyKwh} kWh。"
        )
        if (definition_dict.get("metadata") or {}).get("templateBinding"):
            # 占位区域**分两类**说：能力待接通 vs 范围授权（规格 #46 第 246 行）。
            # 授权类不是能力缺失 —— 不能混算成「能力尚未接通」。
            placeholder_note = placeholder_reply(definition_dict.get("regions") or [])
            reply = f"预览已生成（{preview.reportRunId}），按已确认模板的各区域口径展示。"
            if placeholder_note:
                # ADR 0004 之后口径反转：草稿阶段就已经用模拟业务数据渲染，
                # 这里不再说「保留占位、没有替它们生成数值」。
                reply += f"{placeholder_note}。"
            reply += "本次试运行同样使用能耗模拟数据，不是生产事实表。"
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.PREVIEW_READY,
            reply=reply,
            designSessionId=request.context.designSessionId,
            domainObjects=AgentResponseDomainObjects(reportRunPreview=preview),
            uiActions=["preview_ready", "advance_to_rendering"],
        )

    def _handle_preview_ready(self, request: AgentRequest) -> AgentResponse:
        """节点 10：PREVIEW_READY → RENDERING。附带一句 AI 解读。"""
        last_run = request.snapshots.lastReportRun
        run_id = last_run.reportRunId if last_run is not None else None
        analysis = ""
        if run_id:
            payload = preview_service.get_result_payload(run_id)
            if payload is not None:
                for region in payload["regions"]:
                    if region["componentType"] == "ANALYSIS":
                        analysis = region["payload"].get("analysis", "")
                        break

        reply = analysis or "预览结果已就绪，开始渲染报表界面…"
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.RENDERING,
            reply=reply,
            designSessionId=request.context.designSessionId,
            uiActions=["start_rendering", "advance_to_ready"],
        )

    def _handle_rendering(self, request: AgentRequest) -> AgentResponse:
        """节点 11：RENDERING → READY。渲染在前端做，这里只记一下完成。"""
        return AgentResponse(
            conversationId=request.conversationId,
            state=AgentState.READY,
            reply="报表已就绪。你可以继续调整、保存、发布或导出。",
            designSessionId=request.context.designSessionId,
            questions=self._ready_questions(),
            uiActions=["render_done", "show_ready_actions"],
        )

    @staticmethod
    def _ready_questions() -> list[AgentQuestion]:
        # 旧流程的 READY 菜单：这是一张**待答**的卡片，用户得先选一个，
        # 输入框与快捷入口一起锁住（契约表 §5.2）。
        return [AgentQuestion(
            id="ready_action",
            prompt="请选择下一步操作：",
            expects="SINGLE_CHOICE",
            options=[
                QuestionOption(value="继续修改", label="继续修改"),
                QuestionOption(value="发布", label="发布"),
                QuestionOption(value="导出 PDF", label="导出 PDF"),
            ],
            selectionOnly=True,
        )]

    @staticmethod
    def _suggestion_questions(request: AgentRequest) -> list[AgentQuestion]:
        state = request.state
        has_draft = request.snapshots.reportDefinition is not None
        if state == AgentState.WAITING_USER_CONFIRM and has_draft:
            options = [
                QuestionOption(value=CONFIRM_BUTTON_VALUE, label="同意"),
                QuestionOption(value=MODIFY_BUTTON_VALUE, label="修改"),
                QuestionOption(value=RESTART_BUTTON_VALUE, label="重新开始"),
            ]
            prompt = "请对当前草稿做出选择："
        elif has_draft:
            options = [
                QuestionOption(value="继续修改当前报表", label="继续修改当前报表"),
                QuestionOption(value="重新生成一版报表", label="重新生成一版报表"),
            ]
            prompt = "你可以继续调整当前草稿："
        else:
            options = [
                QuestionOption(value="生成 A 机房昨日能耗日报", label="生成能耗日报"),
                QuestionOption(value="生成 A 机房昨日能耗日报，包含总耗电、设备排名和趋势分析", label="生成完整能耗日报"),
            ]
            prompt = "你可以试试这些："
        return [
            AgentQuestion(
                id="context_suggestions",
                prompt=prompt,
                expects="SINGLE_CHOICE",
                options=options,
            )
        ]


agent_service = AgentService()
