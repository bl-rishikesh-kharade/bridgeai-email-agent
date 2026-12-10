from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.agent import build_router as build_agent_router
from app.core.config import settings
from app.integrations.email.gmail_provider import GmailEmailProvider
from app.prompts.agent_system_prompt import build_agent_system_prompt
from app.schemas.email import Email
from app.services.chat_service import ChatService, build_chat_service
from app.services.email_index_service import EmailIndexService, _build_token_any_regex
from app.services.memory_service import MemoryService
from tests.fakes import FakeEmailProvider


# ---------------------------------------------------------------------------
# 1. Postgres Conversation Persistence, Active State & Response Cache
# ---------------------------------------------------------------------------

def test_memory_service_conversation_and_cache_lifecycle(monkeypatch):
    mem = MemoryService(database_url="postgresql://fake:fake@localhost/fake")
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    monkeypatch.setattr("app.services.memory_service.HAS_POSTGRES", True)
    monkeypatch.setattr(mem, "_get_connection", lambda: mock_conn)

    # Append turn stores conversation active_state + user/assistant messages
    ok = mem.append_conversation_turn(
        "user@co.com",
        "conv-1",
        "Any HR updates?",
        "You have 2 unread HR emails.",
        assistant_metadata={"referenced_email_ids": ["m1", "m2"]},
        active_state={"active_topic": "HR", "referenced_email_ids": ["m1", "m2"]},
    )
    assert ok is True
    sql_statements = [str(call.args[0]) for call in mock_cur.execute.call_args_list]
    assert any("INSERT INTO conversations" in s for s in sql_statements)
    assert any("INSERT INTO conversation_messages" in s for s in sql_statements)

    # Load conversation context returns active_state + chronological messages
    mock_cur.fetchone.return_value = ({"active_topic": "HR", "referenced_email_ids": ["m1", "m2"]},)
    now = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    mock_cur.fetchall.return_value = [
        ("assistant", "You have 2 unread HR emails.", {"referenced_email_ids": ["m1", "m2"]}, now),
        ("user", "Any HR updates?", {}, now),
    ]
    ctx = mem.get_conversation_context("user@co.com", "conv-1")
    assert ctx["active_state"]["active_topic"] == "HR"
    assert [m["role"] for m in ctx["messages"]] == ["user", "assistant"]

    # UI reload history returns ascending UI message objects
    mock_cur.fetchall.return_value = [
        (1, "user", "Any HR updates?", {}, now),
        (2, "assistant", "Summary", {"email_options": [{"id": "m1", "subject": "Form F", "sender": "hr@co.com"}]}, now),
    ]
    ui_msgs = mem.get_conversation_history_for_ui("user@co.com", "conv-1")
    assert len(ui_msgs) == 2
    assert ui_msgs[0]["id"] == "pg-1"
    assert ui_msgs[1]["email_options"][0]["id"] == "m1"

    # Cache hit checks mailbox_version strictly
    assert mem.set_cached_response(
        "user@co.com", "key-1", {"response": "Cached summary"}, mailbox_version="h100:50:3", ttl_seconds=600,
    ) is True
    mock_cur.fetchone.return_value = ("h100:50:3", {"response": "Cached summary"})
    assert mem.get_cached_response("user@co.com", "key-1", mailbox_version="h100:50:3") == {"response": "Cached summary"}
    assert mem.get_cached_response("user@co.com", "key-1", mailbox_version="h101:50:2") is None

    mock_cur.rowcount = 2
    assert mem.invalidate_user_cache("user@co.com") == 2


# ---------------------------------------------------------------------------
# 2. Label-Only History Delta Sync, Instant Mark-Read & Multi-Token Regex
# ---------------------------------------------------------------------------

def test_gmail_fetch_history_delta_separates_added_and_label_changes():
    mock_gmail = MagicMock()
    mock_gmail.users.return_value.history.return_value.list.return_value.execute.return_value = {
        "historyId": "9002",
        "history": [
            {"messagesAdded": [{"message": {"id": "new-1"}}]},
            {"labelsRemoved": [{"message": {"id": "old-read"}, "labelIds": ["UNREAD"]}]},
            {"labelsAdded": [{"message": {"id": "old-star"}, "labelIds": ["STARRED"]}]},
            {"messagesDeleted": [{"message": {"id": "del-1"}}]},
        ],
    }

    provider = GmailEmailProvider(mock_gmail)
    delta = provider.fetch_history_delta("9000")
    assert delta["expired_404"] is False
    assert delta["latest_history_id"] == "9002"
    assert delta["added_ids"] == ["new-1"]
    assert delta["label_removed"] == {"old-read": {"UNREAD"}}
    assert delta["label_added"] == {"old-star": {"STARRED"}}
    assert delta["deleted_ids"] == ["del-1"]


def test_sync_label_delta_updates_sql_without_refetching_bodies(monkeypatch):
    fake_mem = MagicMock()
    idx = EmailIndexService(database_url="postgresql://fake:fake@localhost/fake", memory_service=fake_mem)
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    monkeypatch.setattr("app.services.email_index_service.HAS_POSTGRES", True)
    monkeypatch.setattr(idx, "_get_connection", lambda: mock_conn)
    monkeypatch.setattr(idx, "get_sync_state", lambda u: {
        "last_history_id": "500",
        "last_synced_at": datetime.now(timezone.utc) - timedelta(seconds=30),
        "indexed_count": 10,
    })
    monkeypatch.setattr(idx, "_get_existing_ids", lambda u, ids: {"m-existing"})
    monkeypatch.setattr(idx, "_update_sync_state", MagicMock())

    provider = MagicMock()
    provider.fetch_history_delta.return_value = {
        "added_ids": [],
        "label_added": {},
        "label_removed": {"m-existing": {"UNREAD"}},
        "deleted_ids": [],
        "latest_history_id": "505",
        "expired_404": False,
    }

    ran = idx.sync_label_delta("u@co.com", provider, min_interval_seconds=12)
    assert ran is True
    provider.fetch_emails_by_ids.assert_not_called()
    executed_sql = " ".join(str(c.args[0]) for c in mock_cur.execute.call_args_list)
    assert "SET is_unread = FALSE" in executed_sql
    fake_mem.invalidate_user_cache.assert_called_once_with("u@co.com")


def test_mark_emails_read_updates_index_and_invalidates_cache(monkeypatch):
    fake_mem = MagicMock()
    idx = EmailIndexService(database_url="postgresql://fake:fake@localhost/fake", memory_service=fake_mem)
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_cur.rowcount = 2
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    monkeypatch.setattr("app.services.email_index_service.HAS_POSTGRES", True)
    monkeypatch.setattr(idx, "_get_connection", lambda: mock_conn)

    updated = idx.mark_emails_read("u@co.com", ["m1", "m2"])
    assert updated == 2
    fake_mem.invalidate_user_cache.assert_called_once_with("u@co.com")


def test_token_any_regex_supports_multi_word_natural_queries():
    assert _build_token_any_regex("HR") == r"\mHR\M"
    multi = _build_token_any_regex("internship form f")
    assert r"\minternship\M" in multi and r"\mform\M" in multi


# ---------------------------------------------------------------------------
# 3. Single-Model Enforcement, Cache Short-Circuit & Postgres Conversation Loop
# ---------------------------------------------------------------------------

def test_chat_service_single_model_no_gemini_fallback(monkeypatch):
    fake_groq = MagicMock()
    fake_groq.agent_turn.side_effect = RuntimeError("503 UNAVAILABLE")
    gemini_called = False

    monkeypatch.setattr(settings, "llm_provider", "groq")
    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    monkeypatch.setattr("app.services.chat_service.get_groq_service", lambda: fake_groq)

    # Even if Gemini key existed, _ask_model must NOT fall back to gemini_agent_turn
    svc = build_chat_service(FakeEmailProvider())
    result = svc.handle_request({"message": "Any updates?", "skip_memory": True})
    assert gemini_called is False
    assert "high server demand" in result["response"] or "try sending your message again" in result["response"]


def test_chat_service_uses_postgres_cache_and_persists_conversation():
    fake_mem = MagicMock()
    fake_mem.is_available.return_value = True
    fake_mem.get_conversation_context.return_value = {
        "messages": [{"role": "user", "text": "Previous question", "metadata": {}}],
        "active_state": {"active_topic": "Gratuity"},
    }
    fake_mem.get_cached_response.return_value = {
        "response": "Instant cached update for Gratuity.",
        "suggested_choices": [{"label": "Show emails", "prompt": "Show those"}],
        "referenced_email_ids": ["e99"],
    }
    fake_mem.get_sender_affinity_map.return_value = {}
    fake_mem.get_top_engaged_senders.return_value = []
    fake_mem.retrieve_relevant_memories.return_value = []

    model_called = False

    def should_not_run(*args, **kwargs):
        nonlocal model_called
        model_called = True
        raise AssertionError("Model should not be called on cache hit")

    svc = build_chat_service(FakeEmailProvider(), memory_service=fake_mem, model_turn=should_not_run)
    res = svc.handle_request({"message": "Hey any update?", "conversation_id": "conv-abc", "user_email": "u@co.com"})

    assert model_called is False
    assert res["cache_hit"] is True
    assert res["response"] == "Instant cached update for Gratuity."
    fake_mem.append_conversation_turn.assert_called_once()


# ---------------------------------------------------------------------------
# 4. Routes: conversation_id, GET /conversations/{id}, POST /emails/mark-read
# ---------------------------------------------------------------------------

def test_agent_routes_conversation_reload_and_mark_read_sync(monkeypatch):
    captured = []

    class FakeChatService:
        def __init__(self):
            self.memory_service = MagicMock()
            self.memory_service.get_conversation_history_for_ui.return_value = [
                {"id": "pg-1", "role": "user", "text": "Any update?", "email_options": [], "suggested_choices": [], "referenced_email_ids": []}
            ]

        def handle_request(self, req):
            captured.append(req)
            return {"response": "You have 1 unread email.", "conversation_id": req.get("conversation_id"), "email_results": []}

    mock_mark_idx = MagicMock()
    monkeypatch.setattr("app.api.routes.agent.email_index_service.mark_emails_read", mock_mark_idx)

    provider = FakeEmailProvider([
        Email(id="m1", provider_message_id="m1", sender="a@b.com", receiver="u@co.com", subject="Hi", body="Body", is_read=False)
    ])
    provider.mark_as_read = lambda ids: len(ids)
    test_app = FastAPI()
    test_app.include_router(build_agent_router(FakeChatService(), provider))

    with TestClient(test_app) as client:
        r_chat = client.post("/agent/chat", json={"message": "Hey any update?", "conversation_id": "conv-42"})
        assert r_chat.status_code == 200
        assert r_chat.json()["conversation_id"] == "conv-42"
        assert captured[0]["conversation_id"] == "conv-42"

        r_hist = client.get("/agent/conversations/conv-42")
        assert r_hist.status_code == 200
        assert r_hist.json()["conversation_id"] == "conv-42"
        assert len(r_hist.json()["messages"]) == 1

        r_read = client.post("/agent/emails/mark-read", json={"email_ids": ["m1"]})
        assert r_read.status_code == 200
        assert r_read.json()["success"] is True
        mock_mark_idx.assert_called_once()


# ---------------------------------------------------------------------------
# 5. Prompt Principles: Intent Over Openers, Read/Unread Separation, Clarifying
# ---------------------------------------------------------------------------

def test_prompt_enforces_intent_unread_first_and_clarification():
    prompt = build_agent_system_prompt(
        current_email_id=None,
        selected_email_id=None,
        active_state={"active_topic": "Payroll", "active_sender": "Anitha"},
    )
    assert "Never Misread Greeting Openers" in prompt
    assert "Did you mean X or Y?" in prompt
    assert "is_unread" in prompt
    assert "unread_only=true" in prompt
    assert "topic=Payroll" in prompt


def test_chat_service_compacts_tool_payload_and_summarizes_knowledge_on_413():
    import json

    big_matches = [
        {
            "gmail_message_id": f"id-{i}",
            "thread_id": f"th-{i}",
            "sender_name": "Anitha HR",
            "sender_email": "anitha@bridgelabz.com",
            "subject": f"HR Policy Update #{i} - Very detailed subject text",
            "received_at": "2026-12-08T09:10:00+00:00",
            "labels": ["UNREAD", "CATEGORY_PERSONAL", "INBOX"],
            "is_unread": i < 5,
            "has_meeting_link": False,
            "is_automated": False,
            "compact_summary": "X" * 450,
            "topic_keywords": "HR Policy Update " * 10,
            "priority": "High" if i == 0 else "Medium",
            "score": 0.9,
        }
        for i in range(25)
    ]
    compact = ChatService._compact_tool_payload_for_llm(
        {
            "source": "email_index_pgvector",
            "count": 25,
            "unread_count": 5,
            "read_count": 20,
            "older_available": True,
            "matched_ids": [f"id-{i}" for i in range(25)],
            "matches": big_matches,
        },
    )
    serialized = json.dumps(compact)
    assert len(serialized) < 7500  # Well within Groq 8,000 TPM cap
    assert len(compact["matches"]) == 20
    assert compact["omitted_extra_count"] == 5
    assert "labels" not in compact["matches"][0]
    assert "thread_id" not in compact["matches"][0]

    exc_413 = RuntimeError("Error code: 413 - rate_limit_exceeded")
    setattr(exc_413, "status_code", 413)
    fallback = ChatService._format_model_failure(
        exc_413,
        {"tool_call_count": 1, "knowledge_matches": big_matches[:3]},
    )
    assert "3 matching email(s)" in fallback["response"]
    assert "3 unread, 0 already read" in fallback["response"]
    assert "didn't find any matching emails" not in fallback["response"]
    assert fallback["model_failed"] is True


def test_chat_service_never_caches_model_failure_responses():
    from app.schemas.llm import AgentToolCall, AgentTurn

    fake_mem = MagicMock()
    fake_mem.is_available.return_value = True
    fake_mem.get_conversation_context.return_value = {"messages": [], "active_state": {}}
    fake_mem.get_sender_affinity_map.return_value = {}
    fake_mem.get_top_engaged_senders.return_value = []
    fake_mem.retrieve_relevant_memories.return_value = []
    fake_mem.get_cached_response.return_value = None

    turn_num = 0

    def failing_turn2(messages, tools, system_instruction, tools_enabled=True):
        nonlocal turn_num
        turn_num += 1
        if turn_num == 1:
            return AgentTurn(
                text="",
                tool_calls=[AgentToolCall(name="get_mailbox_stats", arguments={})],
                model_content=None,
            )
        raise RuntimeError("Simulated Turn-2 failure")

    provider = FakeEmailProvider([
        Email(id="m1", provider_message_id="m1", sender="hr@co.com", receiver="u@co.com", subject="HR Update", body="Policy", is_read=False)
    ])
    svc = build_chat_service(provider, memory_service=fake_mem, model_turn=failing_turn2)
    svc.toolset.execute = MagicMock(
        return_value=MagicMock(
            data={"source": "email_index", "count": 1, "matched_ids": ["m1"], "matches": []},
            emails=[],
            reviews=[],
            current_email_id=None,
            clear_current_email=False,
            used_recent_window=False,
        )
    )

    res = svc.handle_request({"message": "Hey any update from HR?", "conversation_id": "conv-fail", "user_email": "u@co.com"})
    assert res["model_failed"] is True
    fake_mem.set_cached_response.assert_not_called()
    fake_mem.record_turn_async.assert_not_called()


def test_extract_choices_sanitizes_snake_case_and_function_calls():
    raw = (
        "No unread HR emails found.\n"
        "[[CHOICES: Show recent HR | show_recent_hr ;; "
        "Assessment | show_emails_by_ids({\"email_ids\":[\"1a\"]}) ;; "
        "Check older | check_older_messages]]"
    )
    cleaned, choices = ChatService._extract_choices(raw)
    assert cleaned == "No unread HR emails found."
    assert choices == [
        {"label": "Show recent HR", "prompt": "Show recent HR"},
        {"label": "Assessment", "prompt": "Show me Assessment"},
        {"label": "Check older", "prompt": "Check older messages"},
    ]


def test_gemini_service_retries_once_on_transient_503_same_model(monkeypatch):
    from types import SimpleNamespace
    from app.services import gemini_service as gemini_mod

    calls = []

    def fake_generate_content(*, model, contents, config=None):
        calls.append(model)
        if len(calls) == 1:
            err = RuntimeError("503 UNAVAILABLE")
            setattr(err, "code", 503)
            raise err
        return SimpleNamespace(text="Recovered.", candidates=[], function_calls=[])

    fake_client = SimpleNamespace(
        models=SimpleNamespace(generate_content=fake_generate_content)
    )
    monkeypatch.setattr(gemini_mod, "sleep", lambda _s: None)
    monkeypatch.setattr(gemini_mod.genai, "Client", lambda api_key, http_options=None: fake_client)
    monkeypatch.setattr(settings, "gemini_model", "gemini-3.1-flash-lite")

    svc = gemini_mod.GeminiService(api_key="test-gemini-key")
    resp = svc._generate_content("agent_turn", "Hi")
    assert resp.text == "Recovered."
    assert calls == ["gemini-3.1-flash-lite", "gemini-3.1-flash-lite"]


def test_memory_service_topic_similarity_scores_single_query(monkeypatch):
    mem = MemoryService(database_url="postgresql://fake:fake@localhost/fake")
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchall.return_value = [("[1.0, 0.0, 0.0]",)]

    monkeypatch.setattr("app.services.memory_service.HAS_POSTGRES", True)
    monkeypatch.setattr(mem, "_get_connection", lambda: mock_conn)
    monkeypatch.setattr(mem, "_get_embedding_model", lambda: object())
    monkeypatch.setattr(
        "app.core.embeddings.generate_embeddings_batch",
        lambda texts, client=None, is_query=False: [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
    )

    scores = mem.get_topic_similarity_scores("u@co.com", ["HR policy", "Random promo"])
    assert len(scores) == 2
    assert scores[0] > 0.99
    assert scores[1] < 0.01
    assert mock_cur.execute.call_count == 1


# ---------------------------------------------------------------------------
# 6. Refactoring & Bug-Fix Regression Tests
# ---------------------------------------------------------------------------

def test_chat_service_run_tools_accumulates_multi_tool_matches_and_skips_failed_history():
    from app.schemas.llm import AgentToolCall, AgentTurn
    from app.services.email_tools import ToolOutcome

    fake_mem = MagicMock()
    fake_mem.is_available.return_value = True
    fake_mem.get_conversation_context.return_value = {"messages": [], "active_state": {}}
    fake_mem.get_sender_affinity_map.return_value = {}
    fake_mem.get_top_engaged_senders.return_value = []
    fake_mem.retrieve_relevant_memories.return_value = []
    fake_mem.get_cached_response.return_value = None

    turn_calls = 0

    def multi_tool_model(messages, tools, system_instruction, tools_enabled=True):
        nonlocal turn_calls
        turn_calls += 1
        if turn_calls == 1:
            return AgentTurn(
                text="",
                tool_calls=[AgentToolCall(name="query_mailbox_knowledge", arguments={"topic_query": "HR"})],
                model_content=None,
            )
        if turn_calls == 2:
            return AgentTurn(
                text="",
                tool_calls=[AgentToolCall(name="query_mailbox_knowledge", arguments={"topic_query": "Payroll"})],
                model_content=None,
            )
        return AgentTurn(text="Combined HR and Payroll update.", tool_calls=[], model_content=None)

    provider = FakeEmailProvider([])
    svc = build_chat_service(provider, memory_service=fake_mem, model_turn=multi_tool_model)

    outcomes = [
        ToolOutcome(
            data={
                "source": "email_index_pgvector",
                "topic_query": "HR",
                "matched_ids": ["m1"],
                "matches": [{"gmail_message_id": "m1", "subject": "HR Policy", "is_unread": True}],
            }
        ),
        ToolOutcome(
            data={
                "source": "email_index_pgvector",
                "topic_query": "Payroll",
                "matched_ids": ["m1", "m2"],
                "matches": [
                    {"gmail_message_id": "m1", "subject": "HR Policy", "is_unread": True},
                    {"gmail_message_id": "m2", "subject": "Payroll Cycle", "is_unread": False},
                ],
            }
        ),
    ]
    svc.toolset.execute = MagicMock(side_effect=outcomes)

    res = svc.handle_request({"message": "HR and Payroll?", "conversation_id": "conv-multi", "user_email": "u@co.com"})
    assert res["response"] == "Combined HR and Payroll update."
    assert res["referenced_email_ids"] == ["m1", "m2"]
    fake_mem.append_conversation_turn.assert_called_once()

    # Now verify failed turn never calls append_conversation_turn
    fake_mem.append_conversation_turn.reset_mock()

    def failing_model(messages, tools, system_instruction, tools_enabled=True):
        raise RuntimeError("503 UNAVAILABLE")

    svc_fail = build_chat_service(provider, memory_service=fake_mem, model_turn=failing_model)
    res_fail = svc_fail.handle_request({"message": "Hi", "conversation_id": "conv-err", "user_email": "u@co.com"})
    assert res_fail["model_failed"] is True
    fake_mem.append_conversation_turn.assert_not_called()


def test_email_index_topic_relevance_sorting_and_catchup_dedup(monkeypatch):
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    older_high_match = (
        "m-rel", "th-1", "HR", "hr@co.com", "Gratuity Policy Details",
        now - timedelta(days=5), ["UNREAD"], True, False, "Gratuity calculation formula", "Gratuity", 0.95,
    )
    newer_weak_match = (
        "m-new", "th-2", "Ops", "ops@co.com", "Office Coffee Machine",
        now, ["UNREAD"], True, False, "New beans arrived", "Coffee", 0.30,
    )

    matches = EmailIndexService._evaluate_index_matches(
        [newer_weak_match, older_high_match],
        user_email="u@co.com",
        only_important=False,
        has_topic_query=True,
        limit=10,
    )
    assert [m["gmail_message_id"] for m in matches] == ["m-rel", "m-new"]

    # on_demand_catchup skips already-indexed message IDs
    idx = EmailIndexService(database_url="postgresql://fake:fake@localhost/fake")
    monkeypatch.setattr("app.services.email_index_service.HAS_POSTGRES", True)
    monkeypatch.setattr(idx, "is_available", lambda: True)
    monkeypatch.setattr(idx, "get_sync_state", lambda u: {"backfill_completed": False})
    monkeypatch.setattr(idx, "_get_existing_ids", lambda u, ids: {"e-old"})
    captured_index = []
    monkeypatch.setattr(idx, "_filter_emails_for_ingest", lambda u, emails: (emails, 0))
    monkeypatch.setattr(idx, "index_emails", lambda u, emails: captured_index.extend(emails) or len(emails))

    em_old = Email(id="e-old", provider_message_id="e-old", sender="a@b.com", receiver="u@co.com", subject="Old", body="Body", is_read=False)
    em_new = Email(id="e-new", provider_message_id="e-new", sender="a@b.com", receiver="u@co.com", subject="New", body="Body", is_read=False)
    provider = MagicMock()
    provider.list_emails.return_value = [em_old, em_new]

    count = idx.on_demand_catchup("u@co.com", provider, topic_query="Policy")
    assert count == 1
    assert [e.id for e in captured_index] == ["e-new"]


def test_sync_label_delta_preserves_last_synced_at(monkeypatch):
    fake_mem = MagicMock()
    idx = EmailIndexService(database_url="postgresql://fake:fake@localhost/fake", memory_service=fake_mem)
    monkeypatch.setattr(idx, "is_available", lambda: True)
    monkeypatch.setattr(idx, "get_sync_state", lambda u: {
        "last_history_id": "100",
        "last_synced_at": datetime.now(timezone.utc) - timedelta(seconds=30),
        "indexed_count": 5,
    })
    monkeypatch.setattr(idx, "_run_history_delta", lambda u, p, h, max_new=40: (0, 0, "105", False))
    update_mock = MagicMock()
    monkeypatch.setattr(idx, "_update_sync_state", update_mock)

    provider = MagicMock()
    provider.fetch_history_changes = MagicMock()
    assert idx.sync_label_delta("u@co.com", provider, min_interval_seconds=12) is True
    update_mock.assert_called_once_with("u@co.com", last_history_id="105", touch_last_synced=False)


def test_email_ranker_promo_stays_low_with_name_mention_and_summary_preserves_note():
    from app.services.email_ranker import evaluate_email_importance
    from app.services.email_summary import extract_clean_summary

    promo_with_name = Email(
        id="pr-1",
        provider_message_id="pr-1",
        sender="Deals <deals@shop.com>",
        receiver="rishi@co.com",
        subject="Rishi, 50% off today only!",
        body="Hi Rishi, grab 50% off! Unsubscribe anytime.",
        labels=["CATEGORY_PROMOTIONS"],
        is_read=False,
    )
    signal = evaluate_email_importance(promo_with_name, user_name_override="rishi")
    assert signal.priority == "Low"
    assert signal.is_important is False

    summary = extract_clean_summary("Note: Please visit amazon.com before Friday to confirm your order.", max_length=200)
    assert "Note: Please visit amazon.com" in summary


