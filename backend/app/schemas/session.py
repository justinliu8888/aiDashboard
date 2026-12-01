"""会话与项目接口的请求 / 响应模型。

另外定义「编辑态跨轮状态」的两组模型：待确认计划（节点 5.5）和同一项待定修改的
澄清进度。字段口径见 20261022 template-editing react 架构改进方案 §8.1.2 的冻结
约定：计划 ID、草稿 revision、目标 region、操作列表、面向用户的摘要。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .feedback import FeedbackTarget


# 一次生成或调整意图最多主动澄清**一轮**（规格第 13 条）。
#
# 收紧前是三轮。按规格收紧到一轮后，「一项修改问了三轮」会变成
# 「问一轮即给非阻塞说明与可选替代」—— 这是产品口径变化。
#
# 额度按「事项」而不是按「会话」计：同一件事的补充回答不重置，
# 换一件事才重开；咨询不计入；技术失败不计入（见
# ``session_service.record_clarification``）。
MAX_CLARIFICATION_ROUNDS = 1

# 会话状态里存放编辑态跨轮字段的键名。
# 沿用 06_ReAct改造方案 §6.2 的 SessionStore 字段名（pendingPlan / clarificationCount）；
# 07_会话管理系统方案.md §10 要求两边冲突时以 §6.2 为准。
PENDING_PLAN_KEY = "pendingPlan"
CLARIFICATION_COUNT_KEY = "clarificationCount"
# §6.2 没有这一项：澄清轮数必须知道「属于哪一项待定修改」才算同一项的计数，
# 所以额外存一个标识，换标识 = 换需求 = 轮次重新计数。
CLARIFICATION_KEY_KEY = "clarificationKey"
CLARIFICATION_QUESTION_KEY = "clarificationQuestion"


class CreateSessionRequest(BaseModel):
    title: str | None = None
    workspaceId: str | None = None


class SessionSummary(BaseModel):
    sessionId: str
    title: str
    state: str
    workspaceId: str | None = None
    messageCount: int = 0
    createdAt: str = ""
    updatedAt: str = ""


class SessionListResponse(BaseModel):
    items: list[SessionSummary] = Field(default_factory=list)
    total: int = 0


class SessionMessage(BaseModel):
    seq: int
    role: str
    content: str = ""
    payload: dict[str, Any] | None = None
    createdAt: str = ""
    # 这一条助手消息的评价目标（20261104 反馈功能）。**可选新增**：
    # 历史消息没有可靠关联时就是 None —— 明确不支持，不按最新回复补绑。
    feedbackTarget: FeedbackTarget | None = None


class SessionDetail(BaseModel):
    sessionId: str
    title: str
    state: str
    workspaceId: str | None = None
    designSessionId: str | None = None
    reportDefinitionId: str | None = None
    previewRunId: str | None = None
    messageCount: int = 0
    snapshot: dict[str, Any] | None = None
    pendingChoice: dict[str, Any] | None = None
    # 待确认的编辑计划（独立列，不再藏在 snapshot 里）。
    pendingEditPlan: dict[str, Any] | None = None
    messages: list[SessionMessage] = Field(default_factory=list)
    createdAt: str = ""
    updatedAt: str = ""


class UpdateSessionRequest(BaseModel):
    title: str | None = None
    workspaceId: str | None = None


class CreateWorkspaceRequest(BaseModel):
    name: str
    description: str = ""
    subjectRef: str | None = None
    subjectId: str | None = None


class UpdateWorkspaceRequest(BaseModel):
    name: str | None = None
    description: str | None = None


class WorkspaceItem(BaseModel):
    id: str
    name: str
    description: str = ""
    subjectRef: str | None = None
    subjectId: str | None = None
    sessionCount: int = 0
    createdAt: str = ""
    updatedAt: str = ""


# ---------- 编辑态跨轮状态 ----------


class PendingEditPlan(BaseModel):
    """待确认的编辑计划（节点 5.5，跨轮持久化）。

    字段对应 §8.1.2 冻结约定的五项：
        planId         计划 id
        draftRevision  计划对应的**草稿** revision
        targetRegionId 目标 region
        operations     操作列表
        summary        面向用户的摘要

    另外记一份**生效组合快照**（契约表 §4.2 的 ``baseCombination``）：
    计划所基于的那一份组合。接受时逐字段比对当前生效组合 —— 对不上
    就是**过期 / 冲突**，服务端直接拒绝，旧生效组合原样保留。

    operations 里每一项描述「改什么」，具体字段由编辑引擎一侧定义，
    这里只当不透明数据存取，不复述一份，避免两处定义漂移。
    允许多带字段（extra=allow），别把调用方已经写好的信息丢掉。
    """

    model_config = ConfigDict(extra="allow")

    planId: str
    draftRevision: int = 0
    targetRegionId: str = ""
    operations: list[dict[str, Any]] = Field(default_factory=list)
    summary: str = ""
    createdAt: str = ""
    #: 计划所基于的**生效组合快照**（结构同契约表 §2.1）。
    #: 老计划没有这一项 → 只按 ``draftRevision`` 比（既有行为，不加严）。
    baseCombination: dict[str, Any] = Field(default_factory=dict)
    #: **草稿身份**（版本与候选确认共用链路）：候选基于哪份草稿对象、
    #: 哪个工作区编辑版本、哪份内容指纹。随响应公开给页面 —— 前端拿它们
    #: 与页面当前的工作区身份 / 版本比对，判断这张卡还能不能确认；
    #: 旧候选没有这三项 → 前端走既有的 ``baseDefinitionRevision`` 兼容
    #: 判断，后端接受时的最终核对（指纹 / 期望版本）不受影响。
    draftId: str = ""
    workspaceRevision: int | None = None
    basisFingerprint: str = ""


class EditClarification(BaseModel):
    """同一项待定修改的澄清进度。

    key   标识「是哪一项待定修改」；换 key 即换需求，轮次重新计数。
    rounds 只数真正抛给用户的追问；工具 / 模型故障不调用记录接口就不占轮次。
    """

    key: str = ""
    rounds: int = 0
    maxRounds: int = MAX_CLARIFICATION_ROUNDS
    lastQuestion: str = ""
