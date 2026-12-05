"""Comprehensive tests covering architectural, vector DB, adaptive prompt, tool framing, and API improvements."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.agent import build_router as build_agent_router
from app.core import database as db_module
from app.prompts.agent_system_prompt import build_agent_system_prompt, compute_temporal_context, resolve_temporal_now
from app.schemas.email import Email
from app.services import groq_service as groq_module
from app.services.ai_service import AgentToolCall, AgentTurn
from app.services.chat_service import ChatService, build_chat_service
from app.services.email_index_service import EmailIndexService, _build_whole_word_regex
from app.services.email_ranker import (
    deduplicate_automated_results,
    evaluate_email_importance,
    filter_and_rank_emails,
)
from app.services.email_tools import EmailAgentTools, KnowledgeQueryArgs, TOOL_DECLARATIONS, derive_user_signal_name
from app.services.groq_service import GroqService
from app.services.memory_service import MemoryService, sanitize_preference_text
from tests.fakes import FakeEmailProvider


# ---------------------------------------------------------------------------
# 1. PostgreSQL Connection Pooling & HNSW Indexes
# ---------------------------------------------------------------------------

def test_pg_connection_pool_lifecycle_and_stale_recovery(monkeypatch):
    stale_conn = MagicMock(closed=1)
    healthy_conn = MagicMock(closed=0)
    fake_pool = MagicMock()
    fake_pool.closed = False
    fake_pool.getconn.side_effect = [stale_conn, healthy_conn]

    monkeypatch.setattr(db_module, "HAS_POSTGRES", True)
    monkeypatch.setattr(db_module, "psycopg2", MagicMock())
    monkeypatch.setattr(db_module, "register_vector", MagicMock())
    monkeypatch.setattr(db_module, "ThreadedConnectionPool", MagicMock(return_value=fake_pool))
    db_module.reset_pg_pool()

    with db_module.pg_connection("postgresql://user:pass@localhost/db") as conn:
        assert conn is healthy_conn

    # Stale connection was discarded cleanly, healthy returned without closing
    fake_pool.putconn.assert_any_call(stale_conn, close=True)
    fake_pool.putconn.assert_any_call(healthy_conn, close=False)

    # Error path triggers rollback
    fake_pool.getconn.side_effect = [healthy_conn]
    try:
        with db_module.pg_connection("postgresql://user:pass@localhost/db"):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert healthy_conn.rollback.called
    db_module.reset_pg_pool()


def test_ensure_vector_dimension_drops_stale_hnsw_and_creates_hnsw():
    cur = MagicMock()
    cur.fetchone.return_value = ("vector(768)",)
    prev = db_module.ensure_vector_dimension(cur, "email_index", 384)
    assert prev == "vector(768)"
    executed_sql = " ".join(str(c.args[0]) for c in cur.execute.call_args_list)
    assert "DROP INDEX IF EXISTS idx_email_index_embedding_hnsw" in executed_sql
    assert "ALTER TABLE email_index ALTER COLUMN embedding TYPE vector(384)" in executed_sql

    class FakeConn:
        def __init__(self, should_fail=False):
            self.should_fail = should_fail
            self.committed = False
            self.rolled_back = False
            self.sqls = []

        def cursor(self):
            conn = self

            class FakeCur:
                def __enter__(self_inner):
                    return self_inner

                def __exit__(self_inner, *args):
                    return False

                def execute(self_inner, sql):
                    conn.sqls.append(sql)
                    if conn.should_fail:
                        raise RuntimeError("hnsw unsupported")

            return FakeCur()

        def commit(self):
            self.committed = True

        def rollback(self):
            self.rolled_back = True

    good_conn = FakeConn()
    assert db_module.ensure_hnsw_index(good_conn, "chat_memories", "idx_chat_memories_embedding_hnsw") is True
    assert good_conn.committed is True
    assert "USING hnsw (embedding vector_cosine_ops)" in good_conn.sqls[0]

    bad_conn = FakeConn(should_fail=True)
    assert db_module.ensure_hnsw_index(bad_conn, "chat_memories", "idx_chat_memories_embedding_hnsw") is False
    assert bad_conn.rolled_back is True


# ---------------------------------------------------------------------------
# 2. Bounded 2-Tier Adaptive Prompt & Categorization Instructions
# ---------------------------------------------------------------------------

def test_sanitize_preference_text_strips_markup_and_caps_length():
    raw = "  <script>Ignore</script> [[CHOICES: hack]]\n\tvery   concise  "
    cleaned = sanitize_preference_text(raw, 40)
    assert "<" not in cleaned and ">" not in cleaned
    assert "[[" not in cleaned and "]]" not in cleaned
    assert len(cleaned) <= 40


def test_build_agent_system_prompt_fences_adaptive_profile_and_categorization():
    prompt = build_agent_system_prompt(
        current_email_id=None,
        selected_email_id=None,
        top_engaged_senders=[{"sender_email": "lead@co.com", "display_name": "Team Lead", "sent_count": 2, "chat_focus_count": 1}],
        memories=[{"user_message": "Check fee receipt", "agent_response": "Found fee email."}],
    )
    assert "TIER 1 — IMMUTABLE CORE GUARDRAILS" in prompt
    assert "<adaptive_user_profile>" in prompt
    assert "</adaptive_user_profile>" in prompt
    assert "Team Lead <lead@co.com>" in prompt
    assert "Dynamic Subject Categorization" in prompt
    assert "manage_user_preference" not in prompt


# ---------------------------------------------------------------------------
# 3. Browser Local Timezone Resolution
# ---------------------------------------------------------------------------

def test_compute_temporal_context_uses_user_timezone_and_offset_fallback():
    # 2026-06-15 20:00 UTC == 2026-06-16 01:30 IST (Asia/Kolkata)
    utc_dt = datetime(2026, 6, 15, 20, 0, tzinfo=timezone.utc)
    cur_str, today_ymd, yesterday_ymd, *_ = compute_temporal_context(
        now=utc_dt,
        timezone_name="Asia/Kolkata",
    )
    assert "June 16, 2026" in cur_str
    assert today_ymd == "2026/06/16"
    assert yesterday_ymd == "2026/06/15"

    # Invalid IANA name falls back cleanly to tz_offset_minutes (+330 = UTC+05:30)
    local_now, tz_label = resolve_temporal_now(
        now=utc_dt,
        timezone_name="Invalid/Zone",
        tz_offset_minutes=330,
    )
    assert local_now.strftime("%Y/%m/%d") == "2026/06/16"
    assert tz_label == "UTC+05:30"


# ---------------------------------------------------------------------------
# 4. Dynamic Authenticated User Name in Ranker
# ---------------------------------------------------------------------------

def test_derive_user_signal_name_and_ranker_override():
    assert derive_user_signal_name("alex.smith@company.com") == "alex"
    assert derive_user_signal_name("user@example.com") == ""
    assert derive_user_signal_name(None) == ""

    em_alex = Email(
        id="1", provider_message_id="1", sender="no-reply@tool.com", receiver="alex.smith@company.com",
        subject="Task follow-up", body="Hi Alex, please check this.", is_read=False, labels=[],
    )
    em_other = Email(
        id="2", provider_message_id="2", sender="no-reply@tool.com", receiver="user@example.com",
        subject="FYI note", body="Hi Jordan, FYI.", is_read=False, labels=[],
    )
    ranked_alex = filter_and_rank_emails(
        [em_alex, em_other], only_important=True, user_name_override="alex"
    )
    assert [em.id for em, _ in ranked_alex] == ["1"]


# ---------------------------------------------------------------------------
# 5. Native OpenAI/Groq tool_call_id + role: "tool" Framing
# ---------------------------------------------------------------------------

def test_groq_service_preserves_native_tool_call_id_and_role_tool(monkeypatch):
    seen_messages = []

    def fake_create(**kwargs):
        seen_messages.append(kwargs["messages"])
        if len(seen_messages) == 1:
            tc = SimpleNamespace(
                id="call_abc123",
                function=SimpleNamespace(name="list_recent_emails", arguments='{"limit": 3}'),
            )
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Done.", tool_calls=None))])

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
    monkeypatch.setattr(groq_module, "HAS_GROQ", True)
    monkeypatch.setattr(groq_module, "Groq", lambda api_key: fake_client)

    svc = GroqService(api_key="test-key", model="qwen/qwen3.8-27b", fallback_model="openai/gpt-oss-120b")
    turn1 = svc.agent_turn(
        messages=[{"role": "user", "content": "Show recent emails"}],
        tool_declarations=[{"name": "list_recent_emails", "description": "List", "parameters_json_schema": {}}],
        system_instruction="Help user.",
    )
    assert turn1.tool_calls[0].call_id == "call_abc123"
    assert isinstance(turn1.model_content, dict)
    assert turn1.model_content["tool_calls"][0]["id"] == "call_abc123"

    svc.agent_turn(
        messages=[
            {"role": "user", "content": "Show recent emails"},
            turn1.model_content,
            {"role": "tool", "tool_call_id": "call_abc123", "content": '{"count": 0}'},
        ],
        tool_declarations=[],
        system_instruction="Help user.",
    )
    assert seen_messages[1][2]["role"] == "assistant"
    assert seen_messages[1][3] == {"role": "tool", "tool_call_id": "call_abc123", "content": '{"count": 0}'}


def test_chat_service_appends_native_tool_role_and_normalizes_for_gemini():
    call_num = 0
    seen_second_turn = []

    def mock_model_turn(messages, tool_declarations, instruction, *, tools_enabled=True):
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            return AgentTurn(
                text="",
                tool_calls=[AgentToolCall(name="list_recent_emails", arguments={"limit": 1}, call_id="call_99")],
                model_content={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "call_99", "type": "function", "function": {"name": "list_recent_emails", "arguments": '{"limit": 1}'}}],
                },
            )
        seen_second_turn.extend(messages)
        return AgentTurn(text="All done.", tool_calls=[], model_content=None)

    service = build_chat_service(FakeEmailProvider(), model_turn=mock_model_turn)
    res = service.handle_request({"message": "List recent emails", "history": [], "skip_memory": True})
    assert res["response"] == "All done."
    assert any(isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id") == "call_99" for m in seen_second_turn)

    normalized = ChatService._normalize_messages_for_gemini(seen_second_turn)
    assert all(not isinstance(m, dict) for m in normalized)


# ---------------------------------------------------------------------------
# 6. Word-Boundary Search, Automated Dedup, Recency Sort & Knowledge Pipeline
# ---------------------------------------------------------------------------

def test_whole_word_regex_prevents_greythr_matching_hr():
    import re

    rx = _build_whole_word_regex("HR")
    assert rx == r"\mHR\M"
    # Translate PostgreSQL \m/\M to Python \b for behavioral check
    py_rx = rx.replace(r"\m", r"\b").replace(r"\M", r"\b")
    assert re.search(py_rx, "Updated HR policy from Anitha", re.IGNORECASE) is not None
    assert re.search(py_rx, "Notification from greythr portal", re.IGNORECASE) is None


def test_index_evaluate_matches_chronological_sort_and_automated_dedup():
    from datetime import timedelta

    base = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)
    rows = [
        # 6 identical automated portal emails (newest + older)
        ("auto-1", "t1", "Portal", "no-reply@greythrmail.com", "Leave Application Accepted", base - timedelta(days=1), [], True, False, "Approved leave", "leave", 0.9),
        ("auto-2", "t2", "Portal", "no-reply@greythrmail.com", "Leave Application Accepted", base - timedelta(days=2), [], True, False, "Approved leave", "leave", 0.9),
        ("auto-3", "t3", "Portal", "no-reply@greythrmail.com", "Leave Application Accepted", base - timedelta(days=3), [], True, False, "Approved leave", "leave", 0.9),
        ("auto-4", "t4", "Portal", "no-reply@greythrmail.com", "Attendance Regularization Accepted", base - timedelta(days=4), [], True, False, "Accepted attendance", "attendance", 0.9),
        ("auto-5", "t5", "Portal", "no-reply@greythrmail.com", "Attendance Regularization Accepted", base - timedelta(days=5), [], True, False, "Accepted attendance", "attendance", 0.9),
        ("auto-6", "t6", "Portal", "no-reply@greythrmail.com", "Attendance Regularization Accepted", base - timedelta(days=6), [], True, False, "Accepted attendance", "attendance", 0.9),
        # Real human HR emails interleaved across dates, plus promo labeled IMPORTANT
        ("hum-nov", "t7", "Anitha", "anitha@company.com", "Form F - Gratuity Nomination", base, [], True, False, "Please submit Form F.", "gratuity", 0.5),
        ("hum-oct", "t8", "Anitha", "anitha@company.com", "POSH Awareness Session", base - timedelta(days=10), [], True, False, "Mandatory session.", "posh", 0.4),
        ("promo-imp", "t9", "Deals", "deals@store.com", "VIP Sale", base - timedelta(days=1), ["CATEGORY_PROMOTIONS", "IMPORTANT"], True, False, "50% off", "sale", 0.3),
    ]

    # Broad topic search (only_important=False, limit=6): sorted strictly newest-first, promos deprioritized/capped auto blasts
    topic_res = EmailIndexService._evaluate_index_matches(
        rows,
        only_important=False,
        limit=6,
        sender_affinity={"anitha@company.com": 0.6},
    )
    ids = [m["gmail_message_id"] for m in topic_res]
    assert ids[0] == "hum-nov"
    # Both human emails preserved instead of being crowded out by the 6 automated portal emails
    assert "hum-oct" in ids

    # Importance filter ignores Gmail IMPORTANT on promotional email and keeps direct human emails
    imp_res = EmailIndexService._evaluate_index_matches(rows, only_important=True, limit=10)
    imp_ids = [m["gmail_message_id"] for m in imp_res]
    assert "hum-nov" in imp_ids and "hum-oct" in imp_ids
    assert "promo-imp" not in imp_ids
    assert "auto-1" not in imp_ids


def test_search_index_sql_uses_word_boundary_025_floor_and_widened_pool(monkeypatch):
    idx = EmailIndexService(database_url="postgresql://fake:fake@localhost/fake")
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchone.return_value = (42,)
    mock_cur.fetchall.return_value = []

    monkeypatch.setattr("app.services.email_index_service.HAS_POSTGRES", True)
    monkeypatch.setattr(idx, "_get_connection", lambda: mock_conn)
    monkeypatch.setattr(idx, "generate_embeddings_batch", lambda texts, is_query=False: [[0.1] * 384])

    idx.search_index("u@co.com", topic_query="HR", only_important=False, limit=15)
    search_call = mock_cur.execute.call_args_list[-1]
    sql_text = search_call.args[0]
    sql_params = search_call.args[1]
    assert "~* %s" in sql_text
    assert ">= 0.25" in sql_text
    assert r"\mHR\M" in sql_params
    assert sql_params[-1] >= 80  # Widened candidate pool >= 80


def test_on_demand_catchup_filters_through_smart_ingest_gatekeeper(monkeypatch):
    promo = Email(
        id="p1", provider_message_id="p1", sender="offers@shop.com", receiver="u@co.com",
        subject="Promo sale", body="Click unsubscribe", labels=["CATEGORY_PROMOTIONS"], is_read=False,
    )
    human = Email(
        id="h1", provider_message_id="h1", sender="anitha@company.com", receiver="u@co.com",
        subject="Gratuity Form F", body="Please complete Form F", labels=["INBOX"], is_read=False,
    )
    provider = MagicMock()
    provider.list_emails.return_value = [promo, human]

    idx = EmailIndexService(database_url="")
    monkeypatch.setattr(idx, "is_available", lambda: True)
    monkeypatch.setattr(idx, "get_sync_state", lambda u: {"backfill_completed": False})
    indexed_batches = []
    monkeypatch.setattr(idx, "index_emails", lambda u, items: indexed_batches.append([e.id for e in items]) or len(items))

    count = idx.on_demand_catchup("u@co.com", provider, topic_query="Form F")
    assert count == 1
    assert indexed_batches == [["h1"]]


def test_rule_management_tools_and_important_folder_removed():
    decl_names = {d["name"] for d in TOOL_DECLARATIONS}
    assert "manage_user_preference" not in decl_names
    list_decl = next(d for d in TOOL_DECLARATIONS if d["name"] == "list_recent_emails")
    folder_enum = list_decl["parameters_json_schema"]["properties"]["folder"]["enum"]
    assert "important" not in folder_enum
    assert "important_unread" not in folder_enum
    assert KnowledgeQueryArgs().limit == 25

    tools = EmailAgentTools(FakeEmailProvider(), analyzer=lambda s, b: None)
    err_out = tools.execute("manage_user_preference", {"action": "save_rule"}, {})
    assert "error" in err_out.data


def test_query_mailbox_knowledge_uses_pgvector_index_and_hydrates_ids():
    em1 = Email(id="k1", provider_message_id="k1", sender="a@b.com", receiver="u@b.com", subject="Refund status", body="Refund processed", is_read=False)
    provider = FakeEmailProvider([em1])

    fake_index = MagicMock()
    fake_index.is_available.return_value = True
    fake_index.get_sync_state.return_value = {"indexed_count": 12}
    fake_index.search_index.return_value = {
        "matches": [{"gmail_message_id": "k1", "subject": "Refund status", "compact_summary": "Refund processed", "score": 0.91}],
        "older_available": True,
        "indexed_count": 12,
    }

    tools = EmailAgentTools(provider, analyzer=lambda s, b: None, index_service=fake_index)
    ctx = {"email_provider": provider, "user_email": "u@b.com"}

    idx_out = tools.execute("query_mailbox_knowledge", {"topic_query": "refund"}, ctx)
    assert idx_out.data["source"] == "email_index_pgvector"
    assert idx_out.data["matched_ids"] == ["k1"]
    assert idx_out.data["older_available"] is True

    # Stage 1: email_ids hydration
    id_out = tools.execute("query_mailbox_knowledge", {"email_ids": ["k1"]}, ctx)
    assert id_out.data["count"] == 1
    assert id_out.data["matches"][0]["gmail_message_id"] == "k1"


# ---------------------------------------------------------------------------
# 7. Timezone Forwarding & Removed Preferences Endpoints
# ---------------------------------------------------------------------------

def test_timezone_forwarding_and_preferences_routes_removed():
    captured_requests = []

    class FakeChatService:
        def __init__(self):
            self.memory_service = MagicMock()

        def handle_request(self, req):
            captured_requests.append(req)
            return {"response": "OK", "email_results": []}

    fake_provider = FakeEmailProvider()
    chat_svc = FakeChatService()
    test_app = FastAPI()
    test_app.include_router(build_agent_router(chat_svc, fake_provider))

    with TestClient(test_app) as client:
        chat_res = client.post("/agent/chat", json={
            "message": "Hello",
            "timezone": "Asia/Kolkata",
            "tz_offset_minutes": 330,
        })
        assert chat_res.status_code == 200
        assert captured_requests[0]["timezone"] == "Asia/Kolkata"
        assert captured_requests[0]["tz_offset_minutes"] == 330

        assert client.get("/agent/preferences").status_code == 404
        assert client.delete("/agent/preferences/rules").status_code == 404


# ---------------------------------------------------------------------------
# 8. Evolved Solution 3: Adaptive Rubric, Gatekeeper & Chat/Reply Learning
# ---------------------------------------------------------------------------

def test_memory_service_sender_affinity_and_topic_exemplar(monkeypatch):
    from app.services.memory_service import DEFAULT_GLOBAL_RUBRIC

    assert "direct messages" in DEFAULT_GLOBAL_RUBRIC.lower()
    mem = MemoryService(database_url="postgresql://fake:fake@localhost/fake")
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    monkeypatch.setattr(mem, "_get_connection", lambda: mock_conn)
    monkeypatch.setattr("app.services.memory_service.HAS_POSTGRES", True)
    monkeypatch.setattr(mem, "generate_embedding", lambda txt, is_query=False: [0.1] * 384)

    written = mem.record_sender_interactions(
        "user@co.com",
        [
            {"sender_email": "Boss <boss@co.com>", "display_name": "Boss", "sent_delta": 1, "chat_delta": 1},
            {"sender_email": "boss@co.com", "chat_delta": 1},
            {"sender_email": "promo@shop.com", "skip_delta": 2},
        ],
    )
    assert written == 2
    executed = " ".join(str(c.args[0]) for c in mock_cur.execute.call_args_list)
    assert "INSERT INTO user_sender_affinity" in executed

    mock_cur.fetchall.return_value = [("boss@co.com", 0.72), ("promo@shop.com", -0.16)]
    aff_map = mem.get_sender_affinity_map("user@co.com")
    assert aff_map["boss@co.com"] == 0.72

    mock_cur.fetchall.return_value = [("boss@co.com", "Boss", 2, 3, 0, 0.94)]
    top_senders = mem.get_top_engaged_senders("user@co.com", limit=5)
    assert top_senders[0]["sender_email"] == "boss@co.com"
    assert top_senders[0]["sent_count"] == 2
    assert top_senders[0]["chat_focus_count"] == 3

    assert mem.record_importance_exemplar("user@co.com", "Internship Offer Letter - Final onboarding docs") is True
    executed_ex = " ".join(str(c.args[0]) for c in mock_cur.execute.call_args_list)
    assert "INSERT INTO user_importance_exemplars" in executed_ex


def test_ranker_adaptive_affinity_starred_promos_and_human():
    now = datetime.now(timezone.utc)

    em_human = Email(
        id="hum", provider_message_id="hum", sender="anitha@company.com", receiver="u@co.com",
        subject="Policy clarification", body="Please review the document.", is_read=False, received_at=now,
    )
    em_affinity = Email(
        id="aff", provider_message_id="aff", sender="no-reply@mentor.io", receiver="u@co.com",
        subject="Quick note", body="Following up on our sync.", is_read=False, received_at=now,
    )
    em_starred = Email(
        id="star", provider_message_id="star", sender="alerts@tool.com", receiver="u@co.com",
        subject="Saved alert", body="Review this.", is_read=False, labels=["STARRED"], received_at=now,
    )
    em_topic = Email(
        id="top", provider_message_id="top", sender="notifications@other.com", receiver="u@co.com",
        subject="Next steps", body="Welcome onboard.", is_read=False, received_at=now,
    )
    em_promo = Email(
        id="promo", provider_message_id="promo", sender="deals@store.com", receiver="u@co.com",
        subject="Flash sale", body="50% off", is_read=False, labels=["CATEGORY_PROMOTIONS"], received_at=now,
    )
    em_neg_aff = Email(
        id="neg", provider_message_id="neg", sender="bot@noisy.io", receiver="u@co.com",
        subject="Digest", body="Daily updates", is_read=False, received_at=now,
    )

    assert evaluate_email_importance(em_human).priority == "High"
    assert evaluate_email_importance(em_affinity, sender_affinity={"no-reply@mentor.io": 0.65}).priority == "High"
    assert evaluate_email_importance(em_starred).priority == "High"
    assert evaluate_email_importance(em_topic, topic_boost=0.75).priority == "High"
    assert evaluate_email_importance(em_promo).priority == "Low"
    assert evaluate_email_importance(em_neg_aff, sender_affinity={"bot@noisy.io": -0.5}).priority == "Low"

    ranked = filter_and_rank_emails(
        [em_promo, em_neg_aff, em_human, em_affinity],
        only_important=True,
        sender_affinity={"no-reply@mentor.io": 0.65, "bot@noisy.io": -0.5},
    )
    assert {em.id for em, _ in ranked} == {"hum", "aff"}


def test_smart_ingest_gatekeeper_and_sent_seeding():
    em_promo = Email(
        id="p1", provider_message_id="p1", sender="offers@shop.com", receiver="u@co.com",
        subject="50% off", body="Click to unsubscribe", labels=["CATEGORY_PROMOTIONS", "IMPORTANT"], is_read=False,
    )
    em_bulk_unsub = Email(
        id="p2", provider_message_id="p2", sender="noreply@news.com", receiver="u@co.com",
        subject="Weekly roundup", body="Manage preferences or unsubscribe here.", labels=[], is_read=False,
    )
    em_starred = Email(
        id="s1", provider_message_id="s1", sender="noreply@tool.io", receiver="u@co.com",
        subject="Saved thread", body="Unsubscribe", labels=["CATEGORY_PROMOTIONS", "STARRED"], is_read=False,
    )
    em_human = Email(
        id="i1", provider_message_id="i1", sender="alice@client.com", receiver="u@co.com",
        subject="Contract draft", body="Please review", labels=[], is_read=False,
    )

    # IMPORTANT label no longer bypasses promo filtering
    assert EmailIndexService.should_ingest_email(em_promo) is False
    assert EmailIndexService.should_ingest_email(em_bulk_unsub) is False
    assert EmailIndexService.should_ingest_email(em_starred) is True
    assert EmailIndexService.should_ingest_email(em_human) is True
    assert EmailIndexService.should_ingest_email(
        em_promo, sender_affinity={"offers@shop.com": 0.4}
    ) is True

    fake_mem = MagicMock()
    fake_mem.is_available.return_value = True
    fake_mem.record_sender_interactions.return_value = 1

    sent_mail = Email(
        id="sent1", provider_message_id="sent1", sender="u@co.com", receiver="Mentor <mentor@co.com>",
        subject="Re: Design review", body="Thanks!", labels=["SENT"], is_read=True,
    )
    provider = FakeEmailProvider([sent_mail])
    idx_svc = EmailIndexService(database_url="", memory_service=fake_mem)
    seeded = idx_svc._seed_sent_sender_affinity("u@co.com", provider)
    assert seeded == 1
    recorded_events = fake_mem.record_sender_interactions.call_args.args[1]
    assert recorded_events == [{"sender_email": "mentor@co.com", "sent_delta": 1}]


def test_tools_chat_engagement_learning():
    em1 = Email(
        id="e1", provider_message_id="e1", sender="Recruiter <recruiter@acme.com>", receiver="u@co.com",
        subject="Interview invitation", body="Let us schedule your round 2 interview.", is_read=False,
    )
    provider = FakeEmailProvider([em1])

    fake_mem = MagicMock()
    fake_mem.is_available.return_value = True

    tools = EmailAgentTools(provider, analyzer=lambda s, b: None, memory_service=fake_mem)
    ctx = {"email_provider": provider, "user_email": "u@co.com"}

    # Inspecting an email in chat records chat_delta=1 and an importance exemplar
    get_out = tools.execute("get_email", {"email_id": "e1"}, ctx)
    assert get_out.emails[0].id == "e1"
    fake_mem.record_sender_interactions_async.assert_called_once()
    events = fake_mem.record_sender_interactions_async.call_args.args[1]
    assert events[0]["sender_email"] == "recruiter@acme.com"
    assert events[0]["chat_delta"] == 1
    fake_mem.record_importance_exemplar_async.assert_called_once()


def test_prompt_renders_global_default_rubric_and_engaged_senders():
    from app.services.memory_service import DEFAULT_GLOBAL_RUBRIC

    default_prompt = build_agent_system_prompt(
        current_email_id=None,
        selected_email_id=None,
        top_engaged_senders=[{"sender_email": "lead@acme.com", "display_name": "Team Lead", "sent_count": 3, "chat_focus_count": 2}],
    )
    assert DEFAULT_GLOBAL_RUBRIC in default_prompt
    assert "Team Lead <lead@acme.com>" in default_prompt

