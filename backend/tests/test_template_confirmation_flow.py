"""方案确认一次到位：草稿与确认记录同一次事务落库，确认后聊天直接可用。

对外成功落点是「草稿就绪（DRAFT_READY）+ 统一编辑态」：用户点一次
「确认方案」，同一轮就带回报表草稿；20261123 重构 05 §1 起**不再挂**
「同意 / 修改 / 重新开始」菜单（``template_edit_confirm`` 已下线）——
草稿出来聊天框直接可用，修改要求从输入框直接提，「同意」保存与
「重新生成」复位由顶部按钮触发。

测试边界与工单 02 一致：走真实 JSON 聊天路由、真实编排、真实 SQLite
落库与恢复，只替换外部模型调用。
"""
import json

import pytest

from app.services.report_design_service import report_design_service
from app.services.session_service import session_service
from tests.test_report_template_generation import (
    RecordingModel, _body, _candidate, _post, _pue_candidate, design_deps, install_model,
)


def _plan(client, monkeypatch, *candidates):
    """跑一轮设计，拿到文字方案（还没确认）。"""
    model = install_model(monkeypatch, RecordingModel(*(candidates or [_candidate()])))
    plan = _post(client, "生成 A 机房最近 7 天能耗报表").json()["domainObjects"]["reportPlan"]
    return model, plan


def _confirm_plan(client, plan, message_id="confirm_plan"):
    """点「确认方案」：同一轮就出草稿与下一步菜单。"""
    return _post(client, "确认", message_id=message_id, context={
        "designAction": "CONFIRM_PLAN",
        "planId": plan["id"],
        "basePlanRevision": plan["revision"],
    }).json()


def _confirm_template(client, template, **context):
    """历史兼容入口：确认模板（新流程不再产生这个阶段）。"""
    return _post(client, "确认模板", message_id="confirm_template", context={
        "designAction": "CONFIRM_TEMPLATE", "templateId": template["id"],
        "baseTemplateRevision": template["revision"], **context,
    }).json()


# --------------------------------------------------------------------------
# 1. 一次确认就出草稿
# --------------------------------------------------------------------------


def test_confirm_plan_builds_draft_and_unlocks_chat(client, monkeypatch):
    """点一次「确认方案」：同一轮带回草稿，**不再挂**「同意/修改/重新开始」菜单。

    20261123 重构 05 §1：草稿就绪即进入统一编辑态（USER_EDITING_TEMPLATE），
    聊天框直接可用 —— 没有 ``template_edit_confirm`` 菜单，也没有选择锁。
    """
    install_model(monkeypatch, RecordingModel(_candidate()))
    plan = _post(client, "生成 A 机房最近 7 天能耗报表").json()["domainObjects"]["reportPlan"]

    payload = _confirm_plan(client, plan)

    assert payload["error"] is None
    assert payload["designPhase"] == "DRAFT_READY"
    assert payload["state"] == "USER_EDITING_TEMPLATE"
    draft = payload["domainObjects"]["reportDefinitionDraft"]
    template = payload["domainObjects"]["templateDesign"]
    assert draft["metadata"]["name"] == template["title"]
    assert [r["id"] for r in draft["regions"]] == [r["id"] for r in template["regions"]]
    assert draft["defaults"]["timeWindow"]["count"] == 7
    # 旧的「同意/修改/重新开始」菜单已下线：没有问题卡，聊天直接可用。
    assert payload["questions"] == []
    # 回复末尾带「可以直接输入修改要求」的提示。
    assert "直接在下面输入修改要求" in payload["reply"]
    # 草稿与阶段同一次事务落库；那一轮不挂选择锁。
    detail = client.get("/api/sessions/sess_tpl_1").json()
    assert detail["snapshot"]["designPhase"] == "DRAFT_READY"
    assert detail["snapshot"]["definition"] == draft
    assert detail["pendingChoice"] is None


def test_confirm_plan_carries_the_confirmed_plan_for_the_collapsed_view(client, monkeypatch):
    """草稿阶段的响应仍然带着**已确认的那一版**方案。"""
    install_model(monkeypatch, RecordingModel(_candidate()))
    plan = _post(client, "生成 A 机房最近 7 天能耗报表").json()["domainObjects"]["reportPlan"]

    payload = _confirm_plan(client, plan)

    confirmed = payload["domainObjects"]["reportPlan"]
    assert confirmed["id"] == plan["id"]
    assert confirmed["revision"] == plan["revision"]
    assert confirmed["topic"] == plan["topic"]


def test_draft_regions_follow_the_confirmed_plan_end_to_end(client, monkeypatch):
    """断言 2：草稿板块与**已确认**的方案逐项一致（数量 / 标题 / 顺序）。

    需求稿 §2.5：草稿的数量、标题和顺序与已确认板块一致，**不增删、不替换
    成固定默认日报**。

    这里走的是**公开入口的完整链路**（生成方案 → 确认方案 → 草稿），断言的是
    落库后可再取回的对象：草稿区域的标题与顺序必须逐项等于用户确认的那一版
    方案的板块标题 —— 既不多出默认日报的数据质量段 / 分析段，也不会退化成那
    套固定区域。
    """
    candidate = _candidate(
        topic="A 机房能耗专题",
        metrics=["总耗电", "设备耗电"],
        sections=[
            {"id": "section_total", "title": "总耗电概览",
             "metricIntents": ["总耗电"], "componentType": "metric_card"},
            {"id": "section_rank", "title": "设备能耗排名",
             "metricIntents": ["设备耗电"], "componentType": "table"},
            {"id": "section_trend", "title": "能耗趋势分析",
             "metricIntents": ["总耗电"], "componentType": "line_chart"},
        ],
    )
    install_model(monkeypatch, RecordingModel(candidate))
    plan = _post(client, "生成 A 机房能耗专题报表").json()["domainObjects"]["reportPlan"]

    payload = _confirm_plan(client, plan, "confirm_plan")

    draft = payload["domainObjects"]["reportDefinitionDraft"]
    assert len(plan["sections"]) == 3
    assert len(draft["regions"]) == 3
    # 标题与顺序逐项等于已确认方案的板块标题。
    assert [region["name"] for region in draft["regions"]] == [
        section["title"] for section in plan["sections"]
    ]
    # 板块 id 也跟着方案走（靠 sectionId 认人，不是只对标题）。
    assert [region["templateBinding"]["sectionId"] for region in draft["regions"]] == [
        section["id"] for section in plan["sections"]
    ]
    # 草稿绑定的正是**已确认**的那一版方案。
    assert draft["metadata"]["templateBinding"]["planId"] == plan["id"]
    assert draft["metadata"]["templateBinding"]["planRevision"] == plan["revision"]
    # 没有混进固定默认日报的其它区域。
    assert not [region for region in draft["regions"]
                if region["name"] not in {s["title"] for s in plan["sections"]}]
    # 刷新后拿回来的还是同一份草稿。
    stored = client.get("/api/sessions/sess_tpl_1").json()["snapshot"]["definition"]
    assert stored["regions"] == draft["regions"]


def test_confirm_plan_reply_states_actual_title_and_plan_revision(client, monkeypatch):
    """回复文案带**实际已确认的标题与方案版本号**，不写死示例文本。"""
    install_model(monkeypatch, RecordingModel(_candidate(topic="B 机房周报")))
    plan = _post(client, "生成 B 机房周报").json()["domainObjects"]["reportPlan"]

    payload = _confirm_plan(client, plan)

    assert plan["topic"] == "B 机房周报"
    assert "B 机房周报" in payload["reply"]
    assert f"第 {plan['revision']} 版" in payload["reply"]
    # ADR 0004 口径反转：草稿阶段就用模拟业务数据渲染，右侧当场出数。
    assert "模拟业务数据" in payload["reply"]
    assert "草稿已生成，请在右侧选择下一步" not in payload["reply"]


def test_confirmed_plan_save_via_accept_turns_into_saved_definition(client, monkeypatch):
    """草稿就绪后「同意」：同一轮把草稿真正落库（保存请求随轮带回）。

    20261123 重构 05 §1：保存由「同意」入口直接完成（``_save_placeholder``），
    不再走「SAVE_DEFINITION_DRAFT → VALIDATING → … → READY」的旧推进链 ——
    校验 / 试运行是历史链路，草稿阶段右侧的示意载荷在确认那一轮就带上了。
    """
    model, plan = _plan(client, monkeypatch)
    _confirm_plan(client, plan)

    saved = _post(client, "同意", message_id="save_draft").json()
    assert saved["state"] == "ANALYZING"
    assert saved["error"] is None
    assert saved["toolRequests"][0]["type"] == "SAVE_DEFINITION_DRAFT"
    assert saved["toolRequests"][0]["arguments"]["revision"] == 1
    definition_id = saved["toolRequests"][0]["arguments"]["definitionId"]
    # 草稿元信息里回填了保存结果，保存与草稿同源。
    saved_draft = saved["domainObjects"]["reportDefinitionDraft"]
    assert saved_draft["metadata"]["definitionId"] == definition_id
    assert saved_draft["metadata"]["savedRevision"] == 1
    assert "草稿已保存" in saved["reply"]
    # 旧推进链已下线：__advance__ 不再逐段推进状态机。
    advanced = _post(client, "__advance__", message_id="advance_after_save").json()
    assert advanced["error"] is None
    assert advanced["state"] == "ANALYZING"
    detail = client.get("/api/sessions/sess_tpl_1").json()
    assert detail["state"] == "ANALYZING"
    assert detail["snapshot"]["definition"]["metadata"]["definitionId"] == definition_id
    assert len(model.calls) == 1


@pytest.mark.parametrize("message", ["确认", "同意", "就按这个方案继续"])
def test_text_confirmation_produces_draft_without_calling_model(client, monkeypatch, message):
    """自然语言确认由服务端识别，绑定当前方案版本，直接产出草稿。"""
    model, plan = _plan(client, monkeypatch)

    payload = _post(client, message, message_id="text_confirm").json()

    assert payload["designPhase"] == "DRAFT_READY"
    assert payload["domainObjects"]["reportDefinitionDraft"] is not None
    binding = payload["domainObjects"]["reportDefinitionDraft"]["metadata"]["templateBinding"]
    assert binding["planId"] == plan["id"]
    assert binding["planRevision"] == plan["revision"]
    assert len(model.calls) == 1


# --------------------------------------------------------------------------
# 2. 菜单契约：自由输入不能绕过菜单
# --------------------------------------------------------------------------


def test_modify_choice_from_draft_menu_enters_template_editing(client, monkeypatch):
    """「修改」走既有 template_edit_confirm → USER_EDITING_TEMPLATE 链路。"""
    _, plan = _plan(client, monkeypatch)
    _confirm_plan(client, plan)

    payload = _post(client, "修改", message_id="modify_choice").json()

    assert payload["state"] == "USER_EDITING_TEMPLATE"
    assert payload["error"] is None


def test_free_input_cannot_bypass_into_redesign(client, monkeypatch):
    """草稿就绪阶段的自由输入不触发重新生成：进入统一编辑态改草稿。

    20261123 重构 05 §1：菜单没了，但「自由输入不能悄悄另起设计流」的
    不变量还在 —— 设计类的话术在草稿阶段被当成**对当前草稿的修改要求**
    处理（追问要改什么），原草稿与阶段原样保留。
    """
    _, plan = _plan(client, monkeypatch)
    confirmed = _confirm_plan(client, plan)
    draft = confirmed["domainObjects"]["reportDefinitionDraft"]

    payload = _post(client, "再生成一版报表", message_id="free_input").json()

    assert payload["error"] is None
    assert payload["uiActions"] == ["template_editing", "ask_template_edit_detail"]
    # 带回的仍是**当前**那份草稿，没有被另起的设计覆盖。
    assert payload["domainObjects"]["reportDefinitionDraft"] == draft
    # 原来的草稿没有被覆盖；那一轮也不产生选择锁。
    detail = client.get("/api/sessions/sess_tpl_1").json()
    assert detail["snapshot"]["definition"] == draft
    assert detail["snapshot"]["designPhase"] == "DRAFT_READY"
    assert detail["pendingChoice"] is None


def test_readonly_question_does_not_create_draft(client, monkeypatch):
    """只读提问不生成草稿，设计阶段与方案原样保留。"""
    _, plan = _plan(client, monkeypatch)

    payload = _post(client, "当前对话是什么进度？", message_id="question").json()

    assert payload["turnKind"] == "query_answer"
    assert payload["domainObjects"].get("reportDefinitionDraft") is None
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["definitionDraft"] is None
    assert stored["designPhase"] == "PLAN_WAITING_CONFIRM"
    assert stored["reportPlan"]["revision"] == plan["revision"]


# --------------------------------------------------------------------------
# 3. 幂等：重复确认同一版方案复用同一份草稿
# --------------------------------------------------------------------------


def test_duplicate_confirmation_reuses_the_same_draft(client, monkeypatch):
    """重复确认同一版方案：复用同一份草稿，不产生第二份、不推高版本号。"""
    _, plan = _plan(client, monkeypatch)

    first = _confirm_plan(client, plan, "confirm_plan")
    second = _confirm_plan(client, plan, "confirm_plan_again")

    assert first["domainObjects"]["reportDefinitionDraft"] == second["domainObjects"]["reportDefinitionDraft"]
    assert second["designPhase"] == "DRAFT_READY"
    assert second["state"] == "USER_EDITING_TEMPLATE"
    # 菜单已下线：重复确认同样不挂问题卡、不落选择锁。
    assert second["questions"] == []
    # 模板版本号没有被推高，库里也只有一份草稿。
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["templateDesign"]["revision"] == first["domainObjects"]["templateDesign"]["revision"]
    assert stored["definitionDraft"] == first["domainObjects"]["reportDefinitionDraft"]


def test_duplicate_confirmation_does_not_rewind_saved_draft(client, monkeypatch):
    """旧确认结果重放不覆盖后续已接受的草稿修改，也不倒退会话状态。"""
    model, plan = _plan(client, monkeypatch)
    _confirm_plan(client, plan)
    _post(client, "同意", message_id="save_draft")
    saved = client.get("/api/sessions/sess_tpl_1").json()["snapshot"]["definition"]

    repeated = _confirm_plan(client, plan, "repeat_plan")

    assert repeated["state"] == "ANALYZING"
    # 回的是**当前**那份草稿（已被保存流程接受过），不是初版。
    assert repeated["domainObjects"]["reportDefinitionDraft"] == saved
    assert client.get("/api/sessions/sess_tpl_1").json()["snapshot"]["definition"] == saved
    assert len(model.calls) == 1


def test_stale_plan_confirmation_does_not_overwrite_the_newer_plan(client, monkeypatch):
    """过期方案确认不覆盖新版。"""
    _, plan = _plan(client, monkeypatch, _candidate(), _candidate(topic="修改后的方案"))
    changed = _post(client, "修改，改标题为修改后的方案", message_id="modify").json()
    assert changed["domainObjects"]["reportPlan"]["revision"] == plan["revision"] + 1

    refused = _confirm_plan(client, plan, "stale_confirm")

    assert refused["error"]["code"] == "PLAN_REVISION_CONFLICT"
    assert refused["designPhase"] == "PLAN_WAITING_CONFIRM"
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["reportPlan"]["revision"] == plan["revision"] + 1
    assert stored["definitionDraft"] is None


# --------------------------------------------------------------------------
# 4. 事务边界：失败整体回滚
# --------------------------------------------------------------------------


def test_confirmation_transaction_failure_rolls_back_and_can_retry(client, monkeypatch):
    """中途失败不留「已成功确认但无草稿」：确认记录、草稿、菜单一并回滚。"""
    _, plan = _plan(client, monkeypatch)
    conn = session_service.repository.conn
    # 确认成功轮的会话状态是统一编辑态（20261123 重构 05 §1），
    # 注入失败要拦在**同一个**写入上。
    conn.execute("""
        CREATE TRIGGER reject_confirmation BEFORE UPDATE ON sessions
        WHEN NEW.state = 'USER_EDITING_TEMPLATE'
        BEGIN SELECT RAISE(ABORT, 'injected storage failure'); END
    """)
    conn.commit()

    refused = _confirm_plan(client, plan, "confirm_plan")

    assert refused["error"]["code"] == "TEMPLATE_COMMIT_FAILED"
    assert refused["error"]["message"]
    # 方案与阶段原样保留。
    detail = client.get("/api/sessions/sess_tpl_1").json()
    assert detail["snapshot"]["designPhase"] == "PLAN_WAITING_CONFIRM"
    assert "definition" not in detail["snapshot"]
    assert detail["pendingChoice"] is None
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["definitionDraft"] is None
    assert stored["templateDesign"] is None
    assert stored["designPhase"] == "PLAN_WAITING_CONFIRM"

    conn.execute("DROP TRIGGER reject_confirmation")
    conn.commit()
    # 重试仍绑定同一方案 ID / revision，并成功出草稿。
    retried = _confirm_plan(client, plan, "retry_confirmation")
    assert retried["error"] is None
    assert retried["designPhase"] == "DRAFT_READY"
    assert retried["domainObjects"]["reportDefinitionDraft"] is not None


def test_conversion_failure_leaves_no_confirmed_but_draftless_state(client, monkeypatch):
    """模板转草稿失败：确认关系、草稿、菜单一个都不落库。"""
    from app.services import report_design_service as design_module

    _, plan = _plan(client, monkeypatch)

    def boom(*args, **kwargs):
        raise ValueError("Template metric has no safe legacy execution binding")

    monkeypatch.setattr(design_module, "build_template_definition", boom)

    payload = _confirm_plan(client, plan, "confirm_plan")

    assert payload["error"]["code"] == "TEMPLATE_BUILD_FAILED"
    # #61 / 工单 #64 F3bis：**上游异常原文不进用户可见的消息** ——
    # 异常文本可能带用户数据（用户 JSON 的字段值、用户名、路径）。
    assert "no safe legacy execution binding" not in payload["error"]["message"]
    # 但用户拿到的也不是一句「请重试」：说清出了什么事、用户能做什么。
    assert "没能把方案转换成报表草稿" in payload["error"]["message"]
    assert "方案保持原样" in payload["error"]["message"]
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["templateDesign"] is None
    assert stored["definitionDraft"] is None
    assert stored["designPhase"] == "PLAN_WAITING_CONFIRM"
    detail = client.get("/api/sessions/sess_tpl_1").json()
    assert detail["pendingChoice"] is None
    assert "definition" not in detail["snapshot"]


def test_legacy_template_confirmation_does_not_leak_exception_text(client, monkeypatch):
    """历史兼容入口失败时，**上游异常原文不进用户可见的消息**。

    #61 的验收标准：异常原文不直接出现在用户可见的错误消息里 ——
    上游异常文本可能带用户数据（用户 JSON 的字段值、用户名、路径）。
    工单 #64 F3bis 收口这条遗留：用户拿到的是能行动的提示，
    可定位的原因留在日志与操作记录里。
    """
    from app.services import report_design_service as design_module
    from app.services.report_template_service import build_template_design

    _, plan = _plan(client, monkeypatch)
    # 造一个历史会话：模板已落库、阶段停在 TEMPLATE_READY。
    template = build_template_design(plan, subject_id="room_a").model_dump(mode="json")
    conn = session_service.repository.conn
    conn.execute(
        "INSERT INTO report_design_templates"
        " (session_id, template_id, template_revision, plan_id, plan_revision,"
        "  data_status, template_json, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "sess_tpl_1", template["id"], template["revision"], plan["id"],
            plan["revision"], template.get("dataStatus"),
            json.dumps(template, ensure_ascii=False), "2026-10-29T00:00:00",
            "2026-10-29T00:00:00",
        ),
    )
    conn.execute(
        "UPDATE report_design_sessions SET design_phase = 'TEMPLATE_READY'"
        " WHERE session_id = ?", ("sess_tpl_1",),
    )
    conn.commit()

    def boom(*args, **kwargs):
        raise ValueError("板块 2「PUE 趋势」的组件类型非法：'radar'")

    monkeypatch.setattr(design_module, "build_template_definition", boom)

    payload = _confirm_template(client, template)

    assert payload["error"]["code"] == "TEMPLATE_CONFIRM_FAILED"
    # 异常原文**不送达**用户。
    assert "板块 2「PUE 趋势」的组件类型非法：'radar'" not in payload["error"]["message"]
    # 但也不是一句「请重试」：说清出了什么事、当前状态与用户能做什么。
    assert "模板未能安全转换为草稿" in payload["error"]["message"]
    assert "当前模板保持原样" in payload["error"]["message"]


def test_invalid_component_type_in_plan_fails_with_the_real_reason(client, monkeypatch):
    """组件类型非法要**明确失败**，并把真实原因透传给用户。"""
    candidate = _candidate(sections=[{
        "id": "section_bad", "title": "PUE 总览", "metricIntents": ["PUE"],
        "componentType": "radar",
    }])
    install_model(monkeypatch, RecordingModel(candidate))

    payload = _post(client, "生成 PUE 报表").json()

    assert payload["error"] is not None
    assert payload["error"]["code"] == "MODEL_OUTPUT_INVALID"
    # 原因没有被覆盖成「请重试」这类通用文案。
    assert "componentType" in payload["error"]["message"]
    # #39：模型适配层的报错**带板块名** —— 用户要知道改哪一块。
    assert "PUE 总览" in payload["error"]["message"]
    assert "请重试" not in payload["error"]["message"]
    # 方案没有落库，阶段也没推进。
    assert payload["domainObjects"]["reportPlan"] is None
    assert payload["designPhase"] != "PLAN_WAITING_CONFIRM"


def test_invalid_component_type_from_model_keeps_the_previous_successful_plan(
    client, monkeypatch
):
    """断言 9①：模型适配层直接判非法 ``componentType`` → 生成期失败，方案不被覆盖。

    需求稿 §2.6 / §7：组件类型非法必须**明确失败**并**点名是哪个板块**；
    失败之后**方案没有被覆盖** —— 库里仍然是上一版成功方案，用户可以直接改，
    不是「确认完才炸」的死路。

    与 ``test_invalid_component_type_fails_the_turn_and_keeps_the_plan`` 互补：
    那条走的是**领域层**（放开了适配层枚举）；这条走的是**适配层**（模型输出
    直接被模型适配层判非法），两条是不同的代码路径，都要守住。
    """
    illegal = _candidate(
        topic="PUE 专题报表",
        metrics=["PUE"],
        sections=[
            {"id": "section_pue", "title": "PUE 总览",
             "metricIntents": ["PUE"], "componentType": "radar"},
        ],
    )
    model, plan = _plan(client, monkeypatch, _candidate(), illegal)

    payload = _post(client, "再加一个 PUE 板块", message_id="modify").json()

    # 生成期就失败，错误码与文案都带板块名。
    assert payload["error"] is not None
    assert payload["error"]["code"] == "MODEL_OUTPUT_INVALID"
    assert "板块 1「PUE 总览」" in payload["error"]["message"]
    assert "radar" in payload["error"]["message"]
    # 原因没有被概括成「请重试」这类通用文案。
    assert "请重试" not in payload["error"]["message"]
    # 方案**没有被覆盖**：仍然是上一版成功方案。
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["reportPlan"]["id"] == plan["id"]
    assert stored["reportPlan"]["revision"] == plan["revision"]
    assert stored["reportPlan"]["topic"] == "A 机房能耗日报"
    assert stored["reportPlan"]["sections"][0]["componentType"] == "metric_card"
    # 也没有半截的模板或草稿。
    assert stored["templateDesign"] is None
    assert stored["definitionDraft"] is None
    assert stored["designPhase"] == "PLAN_WAITING_CONFIRM"
    assert len(model.calls) == 2


def test_invalid_component_type_at_confirmation_fails_and_names_the_section(client, monkeypatch):
    """绕过方案校验的脏数据，在确认期同样要明确失败并指出板块。"""
    import json

    _, plan = _plan(client, monkeypatch)
    conn = session_service.repository.conn
    row = conn.execute(
        "SELECT plan_json FROM report_design_sessions WHERE session_id = ?",
        ("sess_tpl_1",),
    ).fetchone()
    dirty = json.loads(row[0])
    dirty["sections"][0]["componentType"] = "radar"
    conn.execute(
        "UPDATE report_design_sessions SET plan_json = ? WHERE session_id = ?",
        (json.dumps(dirty, ensure_ascii=False), "sess_tpl_1"),
    )
    conn.commit()

    payload = _confirm_plan(client, plan, "confirm_plan")

    assert payload["error"]["code"] == "PLAN_COMPONENT_TYPE_INVALID"
    assert "总耗电概览" in payload["error"]["message"]
    assert "radar" in payload["error"]["message"]
    # 既没有猜类型，也没有当成成功占位：库里没有模板，也没有草稿。
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["templateDesign"] is None
    assert stored["definitionDraft"] is None


def test_metric_intent_missing_is_judged_by_the_same_authority(client, monkeypatch):
    """编排层与方案契约层用**同一份判据**：取数板块缺指标意图，一样被拦下。

    编排层过去自己抄了一份**只查组件类型**的弱判据（权威判据还查取数板块的
    指标意图），两份会漂移。现在编排层直接调用方案契约层的
    ``validate_section_contract``，所以「缺指标意图」在确认期就会被点名拦下，
    而不是拖到模板层才炸。
    """
    _, plan = _plan(client, monkeypatch)
    conn = session_service.repository.conn
    row = conn.execute(
        "SELECT plan_json FROM report_design_sessions WHERE session_id = ?",
        ("sess_tpl_1",),
    ).fetchone()
    dirty = json.loads(row[0])
    dirty["sections"][0]["componentType"] = "table"
    dirty["sections"][0].pop("metricIntents", None)
    conn.execute(
        "UPDATE report_design_sessions SET plan_json = ? WHERE session_id = ?",
        (json.dumps(dirty, ensure_ascii=False), "sess_tpl_1"),
    )
    conn.commit()

    payload = _confirm_plan(client, plan, "confirm_plan")

    assert payload["error"]["code"] == "PLAN_COMPONENT_TYPE_INVALID"
    # 错误文案要**点名是哪个板块**（#36 / #39 的硬契约）。
    assert "总耗电概览" in payload["error"]["message"]
    assert "metricIntents" in payload["error"]["message"]
    # 没有模板、也没有草稿：不猜形状、不静默放行。
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["templateDesign"] is None
    assert stored["definitionDraft"] is None


# --------------------------------------------------------------------------
# 5. 历史兼容入口与既有链路
# --------------------------------------------------------------------------


@pytest.mark.parametrize("context", [{"templateId": "other_session_template"}, {"baseTemplateRevision": 99}])
def test_stale_template_confirmation_preserves_the_draft(client, monkeypatch, context):
    """历史兼容入口被拒时，已确认的草稿不受影响。"""
    _, plan = _plan(client, monkeypatch)
    confirmed = _confirm_plan(client, plan)
    template = confirmed["domainObjects"]["templateDesign"]
    draft = confirmed["domainObjects"]["reportDefinitionDraft"]

    refused = _confirm_template(client, template, **context)

    assert refused["error"]["code"] == "TEMPLATE_REVISION_CONFLICT"
    detail = client.get("/api/sessions/sess_tpl_1").json()
    assert detail["snapshot"]["designPhase"] == "DRAFT_READY"
    assert detail["snapshot"]["definition"] == draft


def test_pue_placeholder_remains_text_without_metric_binding_in_preview(client, monkeypatch):
    """占位区域不冒充真实数值。

    #39 之后占位板块**保留方案声明的组件类型**（这里是 ``METRIC_CARD``），
    不再降级成纯文字区域。ADR 0004 口径反转之后，草稿阶段统一用**模拟
    示意数据**渲染 —— 口径待核实的指标照常出示意数，但载荷里必须带
    「口径待核实」的标注与 ``dataSource=simulated`` 的来源声明，
    绝不能冒充真实取数。

    （用例名里的 "text" 是旧语义的历史留痕，改动前后指向同一个不变量：
    占位区域不许默默给出一个来路不明的数。）
    """
    _, plan = _plan(client, monkeypatch, _pue_candidate())

    draft = _confirm_plan(client, plan)["domainObjects"]["reportDefinitionDraft"]

    region = draft["regions"][0]
    # 组件类型按**方案声明**保留 —— 展示为占位 ≠ 改掉组件类型。
    assert region["component"]["type"] == "METRIC_CARD"
    # 占位原因在 templateBinding 里（#40 读它）。
    assert "口径待核实" in region["templateBinding"]["placeholderReason"]
    assert region["templateBinding"]["dataStatus"] == "placeholder"
    # pendingReason 只对 bound 区域有意义（那里是「还没取数」）；
    # 占位区域的原因是 placeholderReason，所以这里是 None。
    assert region["templateBinding"]["pendingReason"] is None
    assert "data" not in region
    assert draft["dependencies"]["metricRefs"] == []
    # 草稿阶段的示意载荷在确认那一轮就带上了（旧试运行推进链已下线）。
    payload = client.get("/api/sessions/sess_tpl_1").json()["snapshot"]["reportPreviewPayload"]
    preview = payload["regions"][0]
    assert preview["componentType"] == "METRIC_CARD"
    # 口径待核实的指标**必须明说**：模拟示意 + 口径待核实的原因逐字在载荷里。
    metric = preview["payload"]["metrics"][0]
    assert metric["capabilityPending"] is True
    assert "口径待核实" in metric["pendingReason"]
    # 数值来自模拟示意（dataSource=simulated），不是冒充真实取数 —— 这条不许删。
    assert preview["payload"]["dataSource"] == "simulated"


def test_confirmation_ignores_forged_snapshots_and_advance(client, monkeypatch):
    """伪造的快照与内部控制消息都不能造出草稿。"""
    _, plan = _plan(client, monkeypatch)

    body = _body("__advance__", message_id="forged_advance")
    body["state"] = "PREVIEWING"
    body["snapshots"] = {"reportDefinition": {"metadata": {"name": "forged"}}}
    payload = client.post("/api/agent/chat", json=body).json()
    assert payload["designPhase"] == "PLAN_WAITING_CONFIRM"
    assert payload["toolRequests"] == []
    assert payload["domainObjects"].get("reportDefinitionDraft") is None

    body = _body("确认", message_id="safe_confirm", context={"designAction": "CONFIRM_PLAN"})
    body["snapshots"] = {"reportDefinition": {"metadata": {"name": "forged"}}}
    payload = client.post("/api/agent/chat", json=body).json()
    assert payload["domainObjects"]["reportDefinitionDraft"]["metadata"]["name"] != "forged"


def test_changed_data_capability_does_not_break_the_draft_turn(client, monkeypatch):
    """能力变化不再把草稿流程打断（旧校验推进链已下线）。

    旧链路里「数据能力变化 → VALIDATION_FAILED」；ADR 0004 之后草稿
    阶段统一渲染**模拟示意数据**，能力/粒度的支持情况只影响标注，
    不再是草稿就绪的闸门。这条用例改钉新的不变量：即便能力目录只支持
    别的粒度，确认照样出草稿，右侧载荷如实标注数据来源是模拟示意。
    """
    from app.services import catalog_mock_service

    _, plan = _plan(client, monkeypatch)
    original = catalog_mock_service.get_catalog

    def hourly_only(source_ref):
        catalog = original(source_ref)
        return {**catalog, "supportedGrains": ["HOUR"]} if catalog else None

    monkeypatch.setattr(catalog_mock_service, "get_catalog", hourly_only)
    payload = _confirm_plan(client, plan)

    assert payload["error"] is None
    assert payload["designPhase"] == "DRAFT_READY"
    assert payload["domainObjects"]["reportDefinitionDraft"] is not None
    detail = client.get("/api/sessions/sess_tpl_1").json()
    assert detail["snapshot"]["designPhase"] == "DRAFT_READY"
    region_payload = detail["snapshot"]["reportPreviewPayload"]["regions"][0]["payload"]
    # 数值明确标注为模拟示意，不冒充真实取数。
    assert region_payload["dataSource"] == "simulated"


def test_stale_confirm_after_save_keeps_saved_state(client, monkeypatch):
    """保存之后再来过期的确认，状态不倒退。"""
    _, plan = _plan(client, monkeypatch)
    confirmed = _confirm_plan(client, plan)
    template = confirmed["domainObjects"]["templateDesign"]
    _post(client, "同意", message_id="save")

    failed = _confirm_template(client, template, baseTemplateRevision=99)

    assert failed["error"]["code"] == "TEMPLATE_REVISION_CONFLICT"
    # 「同意」之后会话落到 ANALYZING（保存入口直接落库，旧推进链已下线）。
    assert client.get("/api/sessions/sess_tpl_1").json()["state"] == "ANALYZING"


@pytest.mark.parametrize("kind", ["metric_card", "table", "line_chart", "bar_chart", "pie_chart"])
def test_device_regions_keep_device_metric_in_legacy_definition(client, monkeypatch, kind):
    """设备指标在旧定义里保住。

    #38 让模板阶段**不取数**，模板侧只剩「绑定描述符」；#39 又把设备区的
    时间窗从「收窄到最后一天」改回「按方案」。所以这条用例的语义变成：

        模板侧 = 绑定描述符（**没有**业务数值）；
        预览侧 = 试运行真的取到了数。

    设备口径本身（device metricRef）依然是这条用例的核心，不许删。
    """
    candidate = _candidate(metrics=["设备耗电"], sections=[{
        "id": "devices", "title": "设备耗电", "metricIntents": ["设备耗电"], "componentType": kind,
    }])
    _, plan = _plan(client, monkeypatch, candidate)

    confirmed = _confirm_plan(client, plan)
    template = confirmed["domainObjects"]["templateDesign"]
    draft = confirmed["domainObjects"]["reportDefinitionDraft"]
    region = draft["regions"][0]
    assert draft["dependencies"]["metricRefs"] == [{"ref": "metric.machine_room.device_energy", "version": "1.0"}]
    if kind == "metric_card":
        metric_nodes = [node for node in region["data"]["pipeline"]["nodes"] if node.get("metricRef")]
        assert metric_nodes[0]["metricRef"] == "metric.machine_room.device_energy"
    # 模板侧：只有绑定描述符，没有业务数值（#38）。
    original = template["regions"][0]["data"]
    assert original.get("bindingStatus") == "pending_execution"
    if kind == "metric_card":
        assert "value" not in original
    elif kind == "table":
        assert "rows" not in original
    else:
        assert "yValues" not in original
    # 草稿侧：时间窗按方案，不再收窄到最后一天（#39）。
    assert region["context"]["timeWindow"]["value"]["count"] == 7
    # 示意载荷在确认那一轮就带上（旧试运行推进链已下线）。
    payload = client.get("/api/sessions/sess_tpl_1").json()["snapshot"]["reportPreviewPayload"]["regions"][0]["payload"]
    # 预览侧：模拟示意真的出数了。
    if kind == "metric_card":
        assert isinstance(payload["value"], (int, float))
    elif kind == "table":
        assert payload["rows"]
    else:
        assert payload["yValues"]


def test_modify_and_confirm_in_one_message_only_updates_plan(client, monkeypatch):
    """一条消息里既改又确认 → 只更新方案，不生成草稿。"""
    _, plan = _plan(client, monkeypatch, _candidate(), _candidate(topic="修改后的方案"))

    payload = _post(client, "改成设备耗电表格，确认", message_id="mixed_confirm", context={
        "designAction": "CONFIRM_PLAN", "planId": plan["id"],
        "basePlanRevision": plan["revision"],
    }).json()

    assert payload["designPhase"] == "PLAN_WAITING_CONFIRM"
    assert payload["domainObjects"]["reportPlan"]["revision"] == plan["revision"] + 1
    assert payload["domainObjects"]["reportDefinitionDraft"] is None


def test_vague_approval_keeps_explicit_confirmation_entry(client, monkeypatch):
    """「差不多了」不推进版本，给出明确确认入口。"""
    model, plan = _plan(client, monkeypatch)

    payload = _post(client, "差不多了", message_id="vague").json()

    assert payload["designPhase"] == "PLAN_WAITING_CONFIRM"
    assert payload["domainObjects"]["reportPlan"]["revision"] == plan["revision"]
    assert "plan_confirm_pending" in payload["uiActions"]
    assert payload["domainObjects"]["reportDefinitionDraft"] is None
    assert len(model.calls) == 1


def test_confirmation_rejects_other_session_scope_without_changing_draft(client, monkeypatch):
    """跨范围确认被拒且 snapshot / state 不变。"""
    _, plan = _plan(client, monkeypatch)
    _confirm_plan(client, plan)
    before = client.get("/api/sessions/sess_tpl_1").json()

    failed = _post(client, "确认模板", message_id="wrong_scope", context={
        "designAction": "CONFIRM_TEMPLATE", "subjectId": "room_b",
    }).json()

    assert failed["error"]["code"] == "SESSION_SCOPE_MISMATCH"
    after = client.get("/api/sessions/sess_tpl_1").json()

    def _snapshot_without_draft_id(detail):
        # draftId 是「会话 ↔ 草稿对象」的绑定指针（契约 0002 §6）：拒绝轮的
        # 落库路径会把绑定补上（内容与快照里的定义同源），这条**既有**行为
        # 不属于「跨范围确认改动了什么」—— 草稿本体、方案与阶段都必须不动。
        return {k: v for k, v in detail["snapshot"].items() if k != "draftId"}

    assert _snapshot_without_draft_id(after) == _snapshot_without_draft_id(before)
    assert after["state"] == before["state"]


def test_legacy_template_ready_session_never_asks_to_confirm_template(client, monkeypatch):
    """历史会话（``TEMPLATE_READY``）不再要求用户去「确认模板」。

    需求稿 §2.4：中间页的「要求用户输入『确认模板』的提示」要下线。
    新流程的落点只有 ``DRAFT_READY``（#36 起确认方案一次到位），
    ``TEMPLATE_READY`` 只可能出现在**改造前**创建的会话里 —— 那一支也
    必须按草稿就绪的语义说话，不能再把用户引回已下线的模板中间页。

    这里把会话的阶段直接改成 ``TEMPLATE_READY``，模拟一个历史会话，
    然后走**真实链路**发一条模糊认可（「差不多了」）：这一轮会命中
    历史分支，回复与 ``uiActions`` 都不该再出现「确认模板」。
    """
    install_model(monkeypatch, RecordingModel(_candidate()))
    _post(client, "生成 A 机房最近 7 天能耗报表")

    # 改造成历史态：阶段停在 TEMPLATE_READY（改造前创建的会话就是这个样子）。
    conn = session_service.repository.conn
    conn.execute(
        "UPDATE report_design_sessions SET design_phase = ? WHERE session_id = ?",
        ("TEMPLATE_READY", "sess_tpl_1"),
    )
    conn.commit()
    assert report_design_service.repository.load("sess_tpl_1")["designPhase"] == "TEMPLATE_READY"

    payload = _post(client, "差不多了", message_id="vague_legacy").json()

    assert payload["error"] is None
    # 不再要求用户输入「确认模板」，也不再给「确认模板」这个动作。
    assert "确认模板" not in payload["reply"]
    assert "confirm_template" not in payload["uiActions"]
    # 但要说清下一步是草稿（DRAFT_READY 语义），而不是模板中间页。
    assert "草稿" in payload["reply"]
    # 模糊认可仍要给出**明确的确认入口**（规格 #18），只是那个入口不是「确认模板」。
    assert "确认" in payload["reply"]


def test_reused_plan_message_id_does_not_confirm_plan(client, monkeypatch):
    """复用已处理过的消息 id 不会推进确认。"""
    _, plan = _plan(client, monkeypatch)

    refused = _post(client, "确认", message_id="msg_1", context={
        "designAction": "CONFIRM_PLAN", "planId": plan["id"],
        "basePlanRevision": plan["revision"],
    }).json()

    assert refused["designPhase"] == "PLAN_WAITING_CONFIRM"
    assert refused["domainObjects"]["reportDefinitionDraft"] is None
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["definitionDraft"] is None


def test_reopening_session_database_restores_confirmation_and_can_continue(client, monkeypatch, tmp_path):
    """重开数据库仍能恢复确认现场并继续。"""
    from app.storage.sqlite_store import SqliteSessionRepository

    _, plan = _plan(client, monkeypatch)
    _confirm_plan(client, plan)
    before = client.get("/api/sessions/sess_tpl_1").json()

    reopened = SqliteSessionRepository(tmp_path / "sessions.db")
    monkeypatch.setattr(session_service, "_repo", reopened)
    report_design_service.reset_for_tests()

    after = client.get("/api/sessions/sess_tpl_1").json()
    assert after["snapshot"] == before["snapshot"]
    assert after["pendingChoice"] == before["pendingChoice"]
    # 恢复后的会话还能继续：「同意」直接落库（统一编辑态契约）。
    saved = _post(client, "同意", message_id="save_restored").json()
    assert saved["error"] is None
    assert saved["state"] == "ANALYZING"
    assert saved["toolRequests"][0]["type"] == "SAVE_DEFINITION_DRAFT"


# --------------------------------------------------------------------------
# 6. 「重新生成 / 重新开始」：草稿已就绪阶段的复位入口（20261123 重构 05 §1）
# --------------------------------------------------------------------------
#
# 20261123 重构 05 §1 之后，草稿已就绪阶段**没有菜单**了：「重新开始」
# 这个聊天按钮随菜单一起下线。复位由**顶部「重新生成」按钮**触发
# （designAction=RESTART）：服务端把设计阶段**落库**复位回 PLAN_NEEDED
# （保留方案与版本号），响应带上复位后的阶段，选择锁一并清掉。
# 聊天里说「重新开始」只指向那个按钮，不代按。


def _restart(client, message_id="restart_1"):
    """点顶部「重新生成」按钮（designAction=RESTART）。"""
    return _post(client, "重新生成", message_id=message_id, context={
        "designAction": "RESTART",
    }).json()


def test_restart_after_draft_ready_resets_the_design_phase(client, monkeypatch):
    """「重新生成」按钮把设计阶段**落库**复位回「需要生成方案」。

    工单 #44 的根因就在这里：阶段不复位，这个会话就永远停在
    DRAFT_READY。

    钉住四件事：
        1. 响应带复位后的阶段 —— 前端靠它把「确认方案」按钮重新放开；
        2. 阶段是**落库**的，不只是回给前端的一句话；
        3. 选择锁清掉 —— 旧菜单/锁不能留着挡下一句自由输入；
        4. 方案与版本号原样保留 —— 复位不是删历史。
    """
    model, plan = _plan(client, monkeypatch)
    _confirm_plan(client, plan)

    restarted = _restart(client)

    assert restarted["error"] is None
    assert restarted["designPhase"] == "PLAN_NEEDED"
    assert restarted["uiActions"] == ["restart_from_template_editing"]
    # 落库的那一份也是复位的。
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["designPhase"] == "PLAN_NEEDED"
    detail = client.get("/api/sessions/sess_tpl_1").json()
    assert detail["snapshot"]["designPhase"] == "PLAN_NEEDED"
    # 选择锁清掉：复位之后不能有旧锁挡下一句自由输入。
    assert detail["pendingChoice"] is None
    # 方案与版本号保留：复位不是删历史。
    assert stored["reportPlan"]["id"] == plan["id"]
    assert stored["reportPlan"]["revision"] == plan["revision"]
    # 这一轮没有调模型。
    assert len(model.calls) == 1


def test_chat_restart_wording_points_at_the_regenerate_button(client, monkeypatch):
    """聊天里的「重新开始」只**指按钮**：不代按、不复位、草稿原样保留。

    20261123 重构 05 §1：重新生成本身由顶部按钮触发，服务端复位在按钮
    那条路里做（作废候选/排队/旧菜单）；聊天不代按，也不把设计阶段复位。
    """
    model, plan = _plan(client, monkeypatch)
    confirmed = _confirm_plan(client, plan)
    draft = confirmed["domainObjects"]["reportDefinitionDraft"]

    restarted = _post(client, "重新开始", message_id="chat_restart").json()

    assert restarted["error"] is None
    assert restarted["state"] == "USER_EDITING_TEMPLATE"
    assert restarted["uiActions"] == ["template_editing", "prompt_regenerate_button"]
    assert "重新生成" in restarted["reply"]
    # 阶段没有被动过：仍然是草稿就绪。
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["designPhase"] == "DRAFT_READY"
    assert stored["definitionDraft"] == draft
    # 这一轮没有调模型。
    assert len(model.calls) == 1


def test_restart_after_draft_ready_returns_to_the_text_plan_flow(client, monkeypatch):
    """复位后下一句需求**回到**「文字方案 → 确认方案」链路。

    这是 #44 的用户可见症状：复位前这句需求掉出设计流 —— 拿不到新的
    文字方案。

    钉住：阶段回到「待确认方案」；新方案与旧方案**同 id、版本号 +1**
    （方案血缘不断，但版本标识与旧方案不同）；模型确实被调了；旧草稿
    没有被带进新一轮。
    """
    model, plan = _plan(
        client, monkeypatch, _candidate(), _candidate(topic="A 机房能耗周报")
    )
    _confirm_plan(client, plan)
    _restart(client)

    fresh = _post(client, "生成 A 机房最近 7 天能耗周报", message_id="new_req").json()

    assert fresh["error"] is None
    assert fresh["designPhase"] == "PLAN_WAITING_CONFIRM"
    new_plan = fresh["domainObjects"]["reportPlan"]
    assert new_plan is not None
    # 方案血缘不断：同一 id、版本号 +1。
    assert new_plan["id"] == plan["id"]
    assert new_plan["revision"] == plan["revision"] + 1
    assert (new_plan["id"], new_plan["revision"]) != (plan["id"], plan["revision"])
    # 模型确实被调了（复位前这一轮根本进不了设计流）。
    assert len(model.calls) == 2
    # 旧的草稿没有被带进新一轮。
    assert fresh["domainObjects"]["reportDefinitionDraft"] is None
    assert fresh["domainObjects"]["reportPolicyDraft"] is None
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["designPhase"] == "PLAN_WAITING_CONFIRM"
    assert stored["reportPlan"]["revision"] == plan["revision"] + 1


def test_restart_after_draft_ready_can_produce_a_new_draft(client, monkeypatch):
    """复位后新一轮确认：出的是**新草稿**，不是复用旧的那一份。

    钉住：新草稿绑定新一版方案（planRevision +1）、与旧草稿不是同一份、
    模板也是重新生成的那一份。
    """
    _, plan = _plan(
        client, monkeypatch, _candidate(), _candidate(topic="A 机房能耗周报")
    )
    confirmed = _confirm_plan(client, plan)
    old_draft = confirmed["domainObjects"]["reportDefinitionDraft"]
    old_template = confirmed["domainObjects"]["templateDesign"]
    _restart(client)
    fresh = _post(client, "生成 A 机房最近 7 天能耗周报", message_id="new_req").json()
    new_plan = fresh["domainObjects"]["reportPlan"]

    again = _confirm_plan(client, new_plan, "confirm_plan_2")

    assert again["error"] is None
    assert again["designPhase"] == "DRAFT_READY"
    new_draft = again["domainObjects"]["reportDefinitionDraft"]
    assert new_draft is not None
    # 新草稿绑定的是**新一版**方案。
    binding = new_draft["metadata"]["templateBinding"]
    assert binding["planRevision"] == new_plan["revision"]
    assert binding["planRevision"] == plan["revision"] + 1
    # 与旧草稿不是同一份：模板是重新生成的那一份。
    assert new_draft != old_draft
    assert again["domainObjects"]["templateDesign"]["id"] != old_template["id"]
    # 旧草稿仍在库里：复位不删历史。
    assert report_design_service.repository.load("sess_tpl_1")["definitionDraft"] is not None


def test_restart_does_not_break_the_duplicate_confirmation_idempotency(client, monkeypatch):
    """复位**不破坏**「重复确认复用同一份草稿」的既有契约。

    复位保留方案版本号，所以同一版方案重复确认仍然命中确认关系表，
    复用同一份草稿、不产生第二份、模板版本号不被推高。
    """
    model, plan = _plan(client, monkeypatch)
    first = _confirm_plan(client, plan, "confirm_plan")
    _restart(client)
    # 前置条件：复位确实发生了（否则下面验的不是「复位之后」）。
    assert report_design_service.repository.load("sess_tpl_1")["designPhase"] == "PLAN_NEEDED"

    again = _confirm_plan(client, plan, "confirm_plan_again")

    assert again["error"] is None
    assert again["domainObjects"]["reportDefinitionDraft"] == first["domainObjects"]["reportDefinitionDraft"]
    assert again["domainObjects"]["templateDesign"]["id"] == first["domainObjects"]["templateDesign"]["id"]
    stored = report_design_service.repository.load("sess_tpl_1")
    assert stored["definitionDraft"] == first["domainObjects"]["reportDefinitionDraft"]
    assert stored["templateDesign"]["revision"] == first["domainObjects"]["templateDesign"]["revision"]
    assert len(model.calls) == 1


def test_modify_choice_does_not_reset_the_design_phase(client, monkeypatch):
    """「修改」不受复位影响：仍进 USER_EDITING_TEMPLATE，阶段仍是 DRAFT_READY。

    复位只由「重新开始」触发 —— 同一个菜单上另外两个按钮的行为不能被
    带偏。

    这条是**不变式守卫**：它钉的是「修复不该动的地方」，所以修复前后
    都应当通过；真正检测 #44 回归的是上面三条。
    """
    _, plan = _plan(client, monkeypatch)
    _confirm_plan(client, plan)

    payload = _post(client, "修改", message_id="modify_choice").json()

    assert payload["error"] is None
    assert payload["state"] == "USER_EDITING_TEMPLATE"
    assert report_design_service.repository.load("sess_tpl_1")["designPhase"] == "DRAFT_READY"
