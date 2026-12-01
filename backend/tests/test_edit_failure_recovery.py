"""Accepted edits that fail validation retain the draft and restore NEXT_ACTION."""
from __future__ import annotations

from app.services.agent_service import agent_service
from app.services.report_draft_service import build_definition_draft
from app.services.session_service import session_service
from app.storage.sqlite_store import SqliteSessionRepository


def _failed_acceptance(post_chat, monkeypatch):
    definition = build_definition_draft("Energy report", "room_a")
    snapshot = {"reportDefinition": definition.model_dump(mode="json")}
    candidate = post_chat(
        "\u62a5\u8868\u540d\u79f0\u6539\u6210 New report",
        state="USER_EDITING_TEMPLATE",
        snapshots=snapshot,
    ).json()
    assert candidate["domainObjects"]["pendingEditPlan"] is not None
    # 20261123 重构：接受以**权威工作区**为准 —— 改会话快照不再能让接受
    # 失败；这里的失败入口是**接受阶段校验失败**（operations 候选走
    # ``_apply_capability_candidate`` 重放，失败即 EDIT_VALIDATION_FAILED）。
    from app.services.template_edit_engine import EditResult

    def _still_needs_more(plan, definition, scope, **kwargs):
        return EditResult(
            plan=plan,
            draftBeforeEdit=definition,
            draftAfterEdit=definition,
            needsClarification=True,
            clarificationQuestion="校验未通过：字段映射缺失。",
        )

    monkeypatch.setattr(
        agent_service, "_apply_capability_candidate", _still_needs_more,
    )
    accepted = post_chat(
        "\u63a5\u53d7\u4fee\u6539",
        state="USER_EDITING_TEMPLATE",
        snapshots=snapshot,
    ).json()
    assert accepted["error"]["code"] == "EDIT_VALIDATION_FAILED"
    record = session_service.repository.get_session("conv_test")
    return accepted, record.snapshot["definition"]


def _assert_next_action(menu):
    assert menu["id"] == "template_edit_confirm"
    assert menu["selectionOnly"] is True
    assert menu["lockScope"] == "input_and_menu"
    assert [option["value"] for option in menu["options"]] == [
        "\u540c\u610f", "\u4fee\u6539", "\u91cd\u65b0\u5f00\u59cb",
    ]


def test_failed_acceptance_restores_action_menu_and_keeps_previous_draft(
    post_chat, monkeypatch,
):
    accepted, previous = _failed_acceptance(post_chat, monkeypatch)

    assert accepted["state"] == "USER_EDITING_TEMPLATE"
    assert accepted["domainObjects"]["reportDefinitionDraft"] == previous
    assert accepted["domainObjects"]["changeSet"] is None
    assert accepted["domainObjects"]["pendingEditPlan"] is None
    assert accepted["toolRequests"] == []
    assert len(accepted["questions"]) == 1
    _assert_next_action(accepted["questions"][0])


def test_failed_acceptance_menu_survives_database_reconnect(
    post_chat, client, monkeypatch,
):
    accepted, previous = _failed_acceptance(post_chat, monkeypatch)
    repo = session_service.repository
    path = repo.db_path
    repo.close()
    reopened = SqliteSessionRepository(path)
    monkeypatch.setattr(session_service, "_repo", reopened)
    try:
        response = client.get("/api/sessions/conv_test")
        assert response.status_code == 200
        detail = response.json()
        assert detail["state"] == "USER_EDITING_TEMPLATE"
        assert detail["snapshot"]["definition"] == previous
        assert detail["pendingEditPlan"] is None
        assert detail["pendingChoice"] is not None
        assert detail["pendingChoice"]["state"] == accepted["state"]
        _assert_next_action(detail["pendingChoice"]["question"])
        assert detail["pendingChoice"]["question"] == accepted["questions"][0]

        # Answering the restored menu must unlock a usable editing path.
        resumed = post_chat(
            "\u4fee\u6539", state=detail["state"],
            snapshots={"reportDefinition": detail["snapshot"]["definition"]},
        ).json()
        assert "selection_required" not in resumed["uiActions"]
        assert resumed["domainObjects"]["reportDefinitionDraft"] == previous
        restored = client.get("/api/sessions/conv_test").json()
        # 答掉菜单之后接管锁的是**受限修改输入**这一步（服务端持久记录）：
        # 普通聊天继续锁着，刷新后仍然受限。
        assert restored["pendingChoice"] is not None
        assert restored["pendingChoice"]["question"]["stepKind"] == "edit_request"
    finally:
        reopened.close()
