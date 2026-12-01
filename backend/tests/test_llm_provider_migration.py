"""智谱迁移专项：provider 解析、thinking 透传、缺配置明确失败。

只覆盖本次迁移**直接相关**的范围：
- 各入口选到正确的 provider / 模型（唯一真实模型路径：``zhipu`` / ``glm-5.3-flash``）；
- ``thinking.type=enabled`` 和 ``reasoning_effort=max`` 真正下发到上游（含 AgentScope 路径）；
- 旧供应商取值（minimax / volcengine）作为反例被**明确拒绝**；
- 缺配置 / 上游失败时是**明确失败**，不是静默降级 FakeAgent。

不联网：上游一律用替身，凭据全部是假值。真实链路的验证在 smoke_llm.py 里做。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.config import get_settings
from app.services.context_engine import ContextEngine
from app.services.report_design_model_client import ReportDesignModelClient


# --------------------------------------------------------------------------
# 替身
# --------------------------------------------------------------------------


class _FakeUsage:
    prompt_tokens = 11
    completion_tokens = 22
    total_tokens = 33


class _FakeResponse:
    def __init__(self, content: str) -> None:
        self.id = "resp_fake"
        self.choices = [
            SimpleNamespace(
                message=SimpleNamespace(content=content),
                finish_reason="stop",
            )
        ]
        self.usage = _FakeUsage()


class _FakeOpenAI:
    """记录上游收到的每个 kwarg。"""

    def __init__(self, content: str = '{"kind":"plan_candidate"}') -> None:
        self.requests: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=self)
        self._content = content

    async def create(self, **kwargs: Any) -> _FakeResponse:
        self.requests.append(kwargs)
        return _FakeResponse(self._content)


class _FakeStream:
    """最小可用的 SSE 流。"""

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks

    async def __aiter__(self):
        for text in self._chunks:
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=text))]
            )


class _FakeStreamingOpenAI:
    def __init__(self, chunks: list[str]) -> None:
        self.requests: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=self)
        self._chunks = chunks

    async def create(self, **kwargs: Any) -> _FakeStream:
        self.requests.append(kwargs)
        return _FakeStream(self._chunks)


# --------------------------------------------------------------------------
# 1. provider 解析
# --------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate_provider_env(monkeypatch):
    """本文件测的是**默认值与假凭据**：本机 `.env`（真实 ZHIPU_API_KEY 等）
    不能影响断言。

    配置类的字段在**导入时**就从环境读死了（类属性），``get_settings()``
    又有缓存 —— 只清环境变量没用，这里直接把缓存实例上的字段打回
    默认值与假凭据（monkeypatch 会在用例结束后还原）。"""
    from app.config import get_settings

    for name in (
        "LLM_PROVIDER",
        "ZHIPU_API_KEY",
        "ZHIPU_BASE_URL",
        "ZHIPU_MODEL",
        "LLM_API_KEY",
        "LLM_BASE_URL",
        "LLM_MODEL",
        # 旧供应商变量：确认它们**不再被读取**（留在环境里也不影响断言）。
        "MINIMAX_MODEL",
        "MINIMAX_BASE_URL",
        "MINIMAX_API_KEY",
        "VOLC_MODEL",
        "VOLC_BASE_URL",
        "VOLC_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_provider", "zhipu", raising=False)
    monkeypatch.setattr(
        settings, "zhipu_base_url", "https://open.bigmodel.cn/api/paas/v4", raising=False
    )
    monkeypatch.setattr(settings, "zhipu_model", "glm-5.3-flash", raising=False)
    monkeypatch.setattr(settings, "zhipu_api_key", "zhipu-test-key", raising=False)
    monkeypatch.setattr(settings, "llm_api_key", "", raising=False)
    monkeypatch.setattr(settings, "llm_base_url", "", raising=False)
    monkeypatch.setattr(settings, "llm_model", "", raising=False)


def test_default_provider_is_zhipu_with_max_reasoning():
    """默认走智谱 glm-5.3-flash，思考强度设为最高。"""
    settings = get_settings()
    assert settings.provider_name == "zhipu"
    assert settings.active_model == "glm-5.3-flash"
    assert settings.request_extra_body == {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}


def test_active_base_url_is_api_root_not_full_endpoint():
    """base_url 必须是 API 根地址，不能带 /chat/completions。"""
    settings = get_settings()
    base = settings.active_base_url
    assert base == "https://open.bigmodel.cn/api/paas/v4"
    assert not base.rstrip("/").endswith("/chat/completions")


def test_stage_models_follow_provider_by_default():
    """各阶段模型留空时跟随 provider 默认模型。"""
    settings = get_settings()
    assert settings.design_model == settings.active_model
    assert settings.context_concierge_model == settings.active_model
    assert settings.context_router_model == settings.active_model


@pytest.mark.parametrize("legacy", ["minimax", "volcengine", "volc", "ark", "doubao"])
def test_legacy_provider_values_are_rejected(legacy, monkeypatch):
    """反例：旧供应商取值（含别名）一律明确拒绝，不静默挑一家。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_provider", legacy)
    with pytest.raises(ValueError, match="zhipu"):
        settings.provider_name


def test_generic_override_wins_over_provider_specific(monkeypatch):
    """LLM_* 通用覆盖优先级最高。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_api_key", "generic-key")
    monkeypatch.setattr(settings, "llm_base_url", "https://example.test/v1")
    monkeypatch.setattr(settings, "llm_model", "some-model")
    assert settings.active_api_key == "generic-key"
    assert settings.active_base_url == "https://example.test/v1"
    assert settings.active_model == "some-model"


def test_unknown_provider_raises_instead_of_silently_picking_one(monkeypatch):
    """未知 provider 直接报错，不静默挑一家。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_provider", "not-a-provider")
    with pytest.raises(ValueError):
        settings.provider_name


# --------------------------------------------------------------------------
# 2. thinking 参数真的下发到上游
# --------------------------------------------------------------------------


def test_report_design_client_sends_max_reasoning(monkeypatch):
    """方案设计：extra_body 逐请求下发。"""
    settings = get_settings()
    client = ReportDesignModelClient()
    fake = _FakeOpenAI()
    client._client = fake

    from app.services import report_diagnostics_service as diagnostics

    asyncio.run(
        client._complete(
            [{"role": "user", "content": "x"}],
            diagnostics.ensure_model_call_state(),
        )
    )
    assert fake.requests, "没有向上游发请求"
    request = fake.requests[-1]
    assert request["extra_body"] == {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}
    assert request["model"] == settings.design_model


def test_context_engine_sends_max_reasoning(monkeypatch):
    """接待员/路由器：extra_body 逐请求下发。"""
    settings = get_settings()
    engine = ContextEngine()
    fake = _FakeStreamingOpenAI(['{"intent":', '"new_report"}'])
    engine._client = fake

    asyncio.run(
        engine._chat_json_stream(
            model=settings.context_router_model,
            temperature=0,
            messages=[{"role": "user", "content": "x"}],
            response_format={"type": "json_object"},
            timeout=30,
            emit=None,
            chunk_stage="test_chunk",
        )
    )
    assert fake.requests, "没有向上游发请求"
    request = fake.requests[-1]
    assert request["extra_body"] == {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}
    assert request["model"] == settings.context_router_model


def test_agentscope_model_carries_extra_body_and_base_url(monkeypatch):
    """AgentScope 路径：base_url 是 API 根地址，extra_body 挂在模型上。

    AgentScope 2.0 的 ``OpenAIChatModel`` 会把 ``extra_body`` 逐请求下发，
    所以这里断言模型实例上确实带着它 —— 不是「只在普通 SDK 路径加了」。
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_api_key", "sk-test")

    from app.agents.agentscope_report_agent import AgentScopeReportAgent

    agent = AgentScopeReportAgent.__new__(AgentScopeReportAgent)
    agent._settings = settings
    model, err = agent._init_model()
    assert err is None, f"模型初始化失败：{err}"
    assert model is not None
    assert model.extra_body == {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}
    base_url = str(model.client.base_url)
    assert base_url.rstrip("/").endswith("/v4"), base_url
    assert "chat/completions" not in base_url, base_url


# --------------------------------------------------------------------------
# 3. 缺配置 / 上游失败：明确失败，不静默降级
# --------------------------------------------------------------------------


def test_agentscope_agent_without_key_fails_explicitly(monkeypatch):
    """没配 key：明确失败（MODEL_UNAVAILABLE），不返回 FakeAgent 的回复。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "zhipu_api_key", "")

    from app.agents.agentscope_report_agent import AgentScopeReportAgent
    from app.schemas.agent import AgentRequest, AgentRequestContext, AgentState

    agent = AgentScopeReportAgent.__new__(AgentScopeReportAgent)
    agent._settings = settings
    agent._model, agent._init_err = agent._init_model()
    assert agent._model is None
    assert "未配置" in agent._init_err

    request = AgentRequest(
        agentProtocolVersion="1.0",
        conversationId="conv_no_key",
        state=AgentState.ANALYZING,
        message="生成昨日能耗日报",
        context=AgentRequestContext(
            projectId="project_001",
            subjectRef="machine_room",
            subjectId="room_a",
        ),
    )
    response = asyncio.run(agent.ahandle(request))
    assert response.error is not None
    assert response.error.code == "MODEL_UNAVAILABLE"
    assert "没有生成结果" in response.reply


def test_report_design_client_without_key_raises(monkeypatch):
    """方案设计没配 key：抛错，不静默返回空文本。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "zhipu_api_key", "")

    client = ReportDesignModelClient()
    assert client._client is None
    with pytest.raises(RuntimeError):
        asyncio.run(client([{"role": "user", "content": "x"}]))


def test_context_engine_without_client_fails_in_real_model_mode(monkeypatch):
    """真实模型模式：路由层没有模型客户端时明确失败，不退成规则路由。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_impl", "agentscope")
    engine = ContextEngine()
    engine._client = None

    from app.schemas.agent import AgentRequest, AgentRequestContext, AgentState

    request = AgentRequest(
        agentProtocolVersion="1.0",
        conversationId="conv_no_client",
        state=AgentState.ANALYZING,
        message="生成 PUE 报表",
        context=AgentRequestContext(
            projectId="project_001",
            subjectRef="machine_room",
            subjectId="room_a",
        ),
    )
    with pytest.raises(RuntimeError):
        asyncio.run(engine.route(request))


def test_context_engine_without_client_keeps_rule_fallback_in_fake_mode(monkeypatch):
    """fake 模式（显式测试）：没有模型就是没有模型，规则路由照旧。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_impl", "fake")
    engine = ContextEngine()
    engine._client = None

    from app.schemas.agent import AgentRequest, AgentRequestContext, AgentState

    request = AgentRequest(
        agentProtocolVersion="1.0",
        conversationId="conv_fake",
        state=AgentState.ANALYZING,
        message="生成 PUE 报表",
        context=AgentRequestContext(
            projectId="project_001",
            subjectRef="machine_room",
            subjectId="room_a",
        ),
    )
    decision = asyncio.run(engine.route(request))
    assert decision.engineStage == "fallback_no_client"
