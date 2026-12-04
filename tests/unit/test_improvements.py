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
from app.services.email_index_service import EmailIndexService
from app.services.email_signals import EmailSignalEngine
from app.services.email_tools import EmailAgentTools, derive_user_signal_name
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
# 2. Bounded 2-Tier Adaptive Prompt & MemoryService Preferences/Rules
# ---------------------------------------------------------------------------

def test_sanitize_preference_text_strips_markup_and_caps_length():
    raw = "  <script>Ignore</script> [[CHOICES: hack]]\n\tvery   concise  "
    cleaned = sanitize_preference_text(raw, 40)
    assert "<" not in cleaned and ">" not in cleaned
    assert "[[" not in cleaned and "]]" not in cleaned
    assert len(cleaned) <= 40


def test_memory_service_rules_and_profile_validation(monkeypatch):
    mem = MemoryService(database_url="postgresql://fake:fake@localhost/fake")
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    monkeypatch.setattr(mem, "_get_connection", lambda: mock_conn)
    monkeypatch.setattr("app.services.memory_service.HAS_POSTGRES", True)

    assert mem.save_user_rule("a@b.com", "invalid_type", "promo") is False
    assert mem.save_user_rule("a@b.com", "priority_override", "boss", "SuperCritical") is False

    assert mem.save_user_rule("a@b.com", "exclude_sender", "News@Spam.com") is True
    sqls = " ".join(str(c.args[0]) for c in mock_cur.execute.call_args_list)
    assert "OFFSET %s" in sqls
    assert "INSERT INTO user_email_rules" in sqls

    assert mem.upsert_user_profile(
        "a@b.com",
        preferred_style="Concise bullet points",
        focus_topics="Internships",
        vip_senders="@university.edu",
        importance_rubric="Prioritize offers and fee receipts",
    ) is True
    mock_cur.fetchone.return_value = (
        "Concise bullet points",
        "Internships",
        "@university.edu",
        "Prioritize offers and fee receipts",
    )
    profile = mem.get_user_profile("a@b.com")
    assert profile == {
        "preferred_style": "Concise bullet points",
        "focus_topics": "Internships",
        "vip_senders": "@university.edu",
        "importance_rubric": "Prioritize offers and fee receipts",
    }

    mock_cur.rowcount = 1
    assert mem.delete_user_rule("a@b.com", rule_type="exclude_sender", target_pattern="news@spam.com") == 1


def test_build_agent_system_prompt_fences_adaptive_profile_under_tier1():
    prompt = build_agent_system_prompt(
        current_email_id=None,
        selected_email_id=None,
        user_profile={"preferred_style": "Bullet points", "focus_topics": "Internships"},
        user_rules=[{"rule_type": "exclude_sender", "target_pattern": "promo@shop.com", "priority_level": None}],
        memories=[{"user_message": "Check fee receipt", "agent_response": "Found fee email."}],
    )
    assert "TIER 1 — IMMUTABLE CORE GUARDRAILS" in prompt
    assert "<adaptive_user_profile>" in prompt
    assert "</adaptive_user_profile>" in prompt
    assert "Bullet points" in prompt
    assert "Internships" in prompt
    assert "promo@shop.com" in prompt
    assert "manage_user_preference" in prompt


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
# 4. Dynamic Authenticated User Name in Signal Engine
# ---------------------------------------------------------------------------

def test_derive_user_signal_name_and_signal_engine_override():
    assert derive_user_signal_name("alex.smith@company.com") == "alex"
    assert derive_user_signal_name("user@example.com") == ""
    assert derive_user_signal_name(None) == ""

    engine = EmailSignalEngine()
    em_alex = Email(
        id="1", provider_message_id="1", sender="lead@company.com", receiver="alex.smith@company.com",
        subject="Task follow-up", body="Hi Alex, please check this.", is_read=False, labels=[],
    )
    em_rishi = Email(
        id="2", provider_message_id="2", sender="lead@company.com", receiver="user@example.com",
        subject="FYI note", body="Hi Rishikesh, FYI.", is_read=False, labels=[],
    )
    ranked_alex = engine.filter_and_rank_emails(
        [em_alex, em_rishi], only_important=True, user_name_override="alex"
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
    assert seen_messages[1][2]["role"] == " Assistant".strip().lower()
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
# 6. Index Importance Scoring, Unified Knowledge Pipeline & manage_user_preference
# ---------------------------------------------------------------------------

def test_index_evaluate_matches_importance_and_priority_overrides():
    now = datetime.now(timezone.utc)
    rows = [
        ("m1", "t1", "Newsletter", "news@promo.com", "Weekly newsletter", now, [], True, False, "Deals inside", "newsletter", 0.6),
        ("m2", "t2", "Boss", "boss@company.com", "Urgent deadline today", now, ["IMPORTANT"], True, False, "Please reply ASAP", "deadline", 0.5),
        ("m3", "t3", "Alice", "alice@company.com", "Project sync", now, [], True, False, "Small note", "sync", 0.7),
    ]
    important_only = EmailIndexService._evaluate_index_matches(rows, only_important=True, limit=10)
    assert [m["gmail_message_id"] for m in important_only] == ["m2"]
    assert important_only[0]["priority"] == "Critical"

    # Override Alice to Critical & Boss to Low
    overridden = EmailIndexService._evaluate_index_matches(
        rows,
        only_important=True,
        priority_overrides={"alice": "Critical", "boss": "Low"},
        limit=10,
    )
    assert [m["gmail_message_id"] for m in overridden] == ["m3"]


def test_manage_user_preference_updates_context_and_search_applies_saved_rules():
    em1 = Email(id="1", provider_message_id="1", sender="promo@spam.com", receiver="alex@co.com", subject="Sale", body="Buy now", is_read=False)
    em2 = Email(id="2", provider_message_id="2", sender="boss@co.com", receiver="alex@co.com", subject="Sale report", body="Numbers attached", is_read=False)
    provider = FakeEmailProvider([em1, em2])

    fake_mem = MagicMock()
    fake_mem.is_available.return_value = True
    fake_mem.save_user_rule.return_value = True

    tools = EmailAgentTools(provider, analyzer=lambda s, b: None, memory_service=fake_mem)
    ctx = {"email_provider": provider, "user_email": "alex@co.com", "user_rules": [], "user_profile": {}}

    out = tools.execute(
        "manage_user_preference",
        {"action": "save_rule", "rule_type": "exclude_sender", "target_pattern": "promo@spam.com"},
        ctx,
    )
    assert out.data["status"] == "saved"
    assert len(ctx["user_rules"]) == 1

    # Search now automatically excludes promo@spam.com from saved context rules
    search_out = tools.execute("search_emails", {"query": "Sale"}, ctx)
    assert [e.id for e in search_out.emails] == ["2"]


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
    ctx = {"email_provider": provider, "user_email": "u@b.com", "user_rules": []}

    idx_out = tools.execute("query_mailbox_knowledge", {"topic_query": "refund"}, ctx)
    assert idx_out.data["source"] == "email_index_pgvector"
    assert idx_out.data["matched_ids"] == ["k1"]
    assert idx_out.data["older_available"] is True

    # Stage 1: email_ids hydration
    id_out = tools.execute("query_mailbox_knowledge", {"email_ids": ["k1"]}, ctx)
    assert id_out.data["count"] == 1
    assert id_out.data["matches"][0]["gmail_message_id"] == "k1"


# ---------------------------------------------------------------------------
# 7. Preferences & Timezone Forwarding API Endpoints
# ---------------------------------------------------------------------------

def test_preferences_endpoints_and_timezone_forwarding():
    captured_requests = []

    class FakeChatService:
        def __init__(self):
            self.memory_service = MagicMock()
            self.memory_service.get_user_rules.return_value = [
                {"rule_type": "exclude_sender", "target_pattern": "news@promo.com", "priority_level": None}
            ]
            self.memory_service.get_user_profile.return_value = {
                "preferred_style": "Concise bullet points",
                "focus_topics": "Internships",
            }
            self.memory_service.delete_user_rule.return_value = 1
            self.memory_service.clear_user_rules.return_value = 1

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

        pref_res = client.get("/agent/preferences")
        assert pref_res.status_code == 200
        data = pref_res.json()
        assert data["profile"]["preferred_style"] == "Concise bullet points"
        assert data["rules"][0]["target_pattern"] == "news@promo.com"

        del_single = client.delete("/agent/preferences/rules?rule_type=exclude_sender&target_pattern=news@promo.com")
        assert del_single.status_code == 200
        assert del_single.json()["deleted_count"] == 1

        del_all = client.delete("/agent/preferences/rules")
        assert del_all.status_code == 200
        assert del_all.json()["deleted_count"] == 1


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


def test_signal_engine_adaptive_vip_affinity_focus_starred_and_promos():
    engine = EmailSignalEngine()
    now = datetime.now(timezone.utc)

    em_vip = Email(
        id="vip", provider_message_id="vip", sender="dean@university.edu", receiver="u@co.com",
        subject="Semester notice", body="Please review the schedule.", is_read=False, received_at=now,
    )
    em_affinity = Email(
        id="aff", provider_message_id="aff", sender="mentor@startup.io", receiver="u@co.com",
        subject="Quick note", body="Following up on our sync.", is_read=False, received_at=now,
    )
    em_focus = Email(
        id="foc", provider_message_id="foc", sender="team@portal.org", receiver="u@co.com",
        subject="Receipt for tuition", body="Attached is your receipt.", is_read=False, received_at=now,
    )
    em_starred = Email(
        id="star", provider_message_id="star", sender="friend@mail.com", receiver="u@co.com",
        subject="Weekend plans", body="Let me know.", is_read=False, labels=["STARRED"], received_at=now,
    )
    em_topic = Email(
        id="top", provider_message_id="top", sender="hr@other.com", receiver="u@co.com",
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

    assert engine.evaluate_email(em_vip, vip_senders=["@university.edu"]).priority == "High"
    assert engine.evaluate_email(em_affinity, sender_affinity={"mentor@startup.io": 0.65}).priority == "High"
    assert engine.evaluate_email(em_focus, focus_topics=["tuition"]).priority == "High"
    assert engine.evaluate_email(em_starred).priority == "High"
    assert engine.evaluate_email(em_topic, topic_boost=0.75).priority == "High"
    assert engine.evaluate_email(em_promo).priority == "Low"
    assert engine.evaluate_email(em_neg_aff, sender_affinity={"bot@noisy.io": -0.5}).priority == "Low"

    ranked = engine.filter_and_rank_emails(
        [em_promo, em_neg_aff, em_vip, em_affinity],
        only_important=True,
        vip_senders=["@university.edu"],
        sender_affinity={"mentor@startup.io": 0.65, "bot@noisy.io": -0.5},
    )
    assert {em.id for em, _ in ranked} == {"vip", "aff"}


def test_smart_ingest_gatekeeper_and_sent_seeding():
    em_promo = Email(
        id="p1", provider_message_id="p1", sender="offers@shop.com", receiver="u@co.com",
        subject="50% off", body="Click to unsubscribe", labels=["CATEGORY_PROMOTIONS"], is_read=False,
    )
    em_bulk_unsub = Email(
        id="p2", provider_message_id="p2", sender="noreply@news.com", receiver="u@co.com",
        subject="Weekly roundup", body="Manage preferences or unsubscribe here.", labels=[], is_read=False,
    )
    em_vip_promo = Email(
        id="v1", provider_message_id="v1", sender="noreply@university.edu", receiver="u@co.com",
        subject="Transcript ready", body="Unsubscribe from alerts", labels=["CATEGORY_PROMOTIONS"], is_read=False,
    )
    em_starred = Email(
        id="s1", provider_message_id="s1", sender="noreply@tool.io", receiver="u@co.com",
        subject="Saved thread", body="Unsubscribe", labels=["CATEGORY_PROMOTIONS", "STARRED"], is_read=False,
    )
    em_important = Email(
        id="i1", provider_message_id="i1", sender="alice@client.com", receiver="u@co.com",
        subject="Contract draft", body="Please review", labels=["IMPORTANT"], is_read=False,
    )
    em_muted = Email(
        id="m1", provider_message_id="m1", sender="spammer@bad.com", receiver="u@co.com",
        subject="Hello", body="Quick question", labels=[], is_read=False,
    )

    assert EmailIndexService.should_ingest_email(em_promo) is False
    assert EmailIndexService.should_ingest_email(em_bulk_unsub) is False
    assert EmailIndexService.should_ingest_email(em_vip_promo, vip_senders=["@university.edu"]) is True
    assert EmailIndexService.should_ingest_email(em_starred) is True
    assert EmailIndexService.should_ingest_email(em_important) is True
    assert EmailIndexService.should_ingest_email(em_muted, exclude_senders=["spammer@bad.com"]) is False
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


def test_tools_chat_engagement_learning_and_vip_rubric_actions():
    em1 = Email(
        id="e1", provider_message_id="e1", sender="Recruiter <recruiter@acme.com>", receiver="u@co.com",
        subject="Interview invitation", body="Let us schedule your round 2 interview.", is_read=False,
    )
    provider = FakeEmailProvider([em1])

    fake_mem = MagicMock()
    fake_mem.is_available.return_value = True
    fake_mem.upsert_user_profile.return_value = True

    tools = EmailAgentTools(provider, analyzer=lambda s, b: None, memory_service=fake_mem)
    ctx = {"email_provider": provider, "user_email": "u@co.com", "user_rules": [], "user_profile": {}}

    # Inspecting an email in chat records chat_delta=1 and an importance exemplar
    get_out = tools.execute("get_email", {"email_id": "e1"}, ctx)
    assert get_out.emails[0].id == "e1"
    fake_mem.record_sender_interactions_async.assert_called_once()
    events = fake_mem.record_sender_interactions_async.call_args.args[1]
    assert events[0]["sender_email"] == "recruiter@acme.com"
    assert events[0]["chat_delta"] == 1
    fake_mem.record_importance_exemplar_async.assert_called_once()

    # set_vip & set_rubric actions persist cleanly in user_profile
    vip_out = tools.execute(
        "manage_user_preference",
        {"action": "set_vip", "vip_senders": "recruiter@acme.com, @university.edu"},
        ctx,
    )
    assert vip_out.data["status"] == "updated"
    assert ctx["user_profile"]["vip_senders"] == "recruiter@acme.com, @university.edu"

    rubric_out = tools.execute(
        "manage_user_preference",
        {"action": "set_rubric", "importance_rubric": "Prioritize interviews and fee deadlines."},
        ctx,
    )
    assert rubric_out.data["status"] == "updated"
    assert ctx["user_profile"]["importance_rubric"] == "Prioritize interviews and fee deadlines."


def test_prompt_renders_global_default_rubric_and_engaged_senders():
    from app.services.memory_service import DEFAULT_GLOBAL_RUBRIC

    default_prompt = build_agent_system_prompt(
        current_email_id=None,
        selected_email_id=None,
        user_profile={},
        top_engaged_senders=[{"sender_email": "lead@acme.com", "display_name": "Team Lead", "sent_count": 3, "chat_focus_count": 2}],
    )
    assert DEFAULT_GLOBAL_RUBRIC in default_prompt
    assert "Team Lead <lead@acme.com>" in default_prompt


def test_preferences_put_and_post_rules_api_endpoints():
    class FakeChatService:
        def __init__(self):
            self.memory_service = MagicMock()
            self.rules = []
            self.profile = {
                "preferred_style": None,
                "focus_topics": None,
                "vip_senders": None,
                "importance_rubric": None,
            }
            self.memory_service.get_user_rules.side_effect = lambda u: list(self.rules)
            self.memory_service.get_user_profile.side_effect = lambda u: dict(self.profile)
            self.memory_service.get_top_engaged_senders.return_value = [
                {"sender_email": "boss@co.com", "display_name": "Boss", "sent_count": 2, "chat_focus_count": 1, "skip_count": 0, "affinity_score": 0.78}
            ]

            def fake_upsert(u, **kwargs):
                for key in ("preferred_style", "focus_topics", "vip_senders", "importance_rubric"):
                    if key in kwargs:
                        self.profile[key] = kwargs[key]
                return True

            def fake_save_rule(u, rule_type, target_pattern, priority_level=None):
                self.rules.append({"rule_type": rule_type, "target_pattern": target_pattern, "priority_level": priority_level})
                return True

            self.memory_service.upsert_user_profile.side_effect = fake_upsert
            self.memory_service.save_user_rule.side_effect = fake_save_rule

        def handle_request(self, req):
            return {"response": "OK", "email_results": []}

    chat_svc = FakeChatService()
    test_app = FastAPI()
    test_app.include_router(build_agent_router(chat_svc, FakeEmailProvider()))

    with TestClient(test_app) as client:
        get_res = client.get("/agent/preferences")
        assert get_res.status_code == 200
        body = get_res.json()
        assert body["default_rubric"]
        assert body["learned_senders"][0]["sender_email"] == "boss@co.com"

        put_res = client.put("/agent/preferences", json={
            "vip_senders": "@university.edu",
            "importance_rubric": "Prioritize interviews",
            "focus_topics": "internships",
            "preferred_style": "Bullet points",
        })
        assert put_res.status_code == 200
        put_data = put_res.json()
        assert put_data["success"] is True
        assert put_data["profile"]["vip_senders"] == "@university.edu"
        assert put_data["profile"]["importance_rubric"] == "Prioritize interviews"

        post_rule = client.post("/agent/preferences/rules", json={
            "rule_type": "exclude_sender",
            "target_pattern": "ads@shop.com",
        })
        assert post_rule.status_code == 200
        assert post_rule.json()["success"] is True
        assert post_rule.json()["rules"][0]["target_pattern"] == "ads@shop.com"

