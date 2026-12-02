from datetime import datetime, timezone
from fastapi.testclient import TestClient

from app.core.crypto import decrypt_json, encrypt_json
from app.integrations.email.gmail_provider import GmailEmailProvider
from app.main import create_app
from app.schemas.email import Email
from app.services.ai_service import AgentToolCall, AgentTurn
from app.services.chat_service import ChatService, build_chat_service
from app.services.email_tools import EmailAgentTools
from tests.fakes import FakeEmailProvider


def test_crypto_roundtrip():
    payload = {"refresh_token": "1//abc", "email": "user@example.com"}
    token = encrypt_json(payload)
    assert isinstance(token, str) and "1//abc" not in token
    assert decrypt_json(token) == payload
    assert decrypt_json("invalid-token") is None


def test_chat_service_parses_dynamic_choices_and_strips_tag():
    sample_email = Email(
        id="msg-grat-1",
        provider_message_id="msg-grat-1",
        sender="anitha@company.com",
        sender_name="Anitha Sharma",
        receiver="user@company.com",
        subject="Gratuity & Increment Policy Update",
        body="Hi, your gratuity eligibility and revised increment details have been finalized by HR.",
        is_read=False,
        received_at=datetime.now(timezone.utc),
        labels=["INBOX", "UNREAD"],
    )
    provider = FakeEmailProvider([sample_email])
    call_count = 0

    def mock_model_turn(messages, tool_declarations, instruction, *, tools_enabled=True):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return AgentTurn(
                text="",
                tool_calls=[AgentToolCall(name="query_mailbox_knowledge", arguments={"sender": "Anitha", "days_back": 14})],
                model_content=None,
            )
        return AgentTurn(
            text=(
                "Anitha sent updates this week covering **Gratuity eligibility** and your **Increment details**.\n\n"
                "Would you like to check one of these topics or view the emails?\n"
                "[[CHOICES: Gratuity | Tell me everything about Gratuity from Anitha ;; Increment | Tell me about the Increment update ;; Show emails | Yes, show me those emails]]"
            ),
            tool_calls=[],
            model_content=None,
        )

    service = build_chat_service(provider, model_turn=mock_model_turn)
    service.toolset.index_service = None  # Force deterministic FakeEmailProvider path without live DB
    res = service.handle_request({"message": "any update from Anitha", "history": [], "skip_memory": True})

    assert "[[CHOICES" not in res["response"]
    assert "Gratuity eligibility" in res["response"]
    assert res["email_results"] == []
    assert res["referenced_email_ids"] == ["msg-grat-1"]
    assert [c["label"] for c in res["suggested_choices"]] == ["Gratuity", "Increment", "Show emails"]


def test_chat_service_show_emails_by_ids_renders_cards_using_context_ids():
    sample_email = Email(
        id="msg-grat-1",
        provider_message_id="msg-grat-1",
        sender="anitha@company.com",
        receiver="user@company.com",
        subject="Gratuity Update",
        body="Full details on gratuity calculation and payout timeline.",
        is_read=False,
    )
    provider = FakeEmailProvider([sample_email])
    call_count = 0

    def mock_model_turn(messages, tool_declarations, instruction, *, tools_enabled=True):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            assert "msg-grat-1" in instruction
            return AgentTurn(
                text="",
                tool_calls=[AgentToolCall(name="show_emails_by_ids", arguments={"email_ids": ["msg-grat-1"]})],
                model_content=None,
            )
        return AgentTurn(text="Here is the Gratuity email from Anitha:", tool_calls=[], model_content=None)

    service = build_chat_service(provider, model_turn=mock_model_turn)
    res = service.handle_request({
        "message": "Yes, show me those emails",
        "context_email_ids": ["msg-grat-1"],
        "history": [],
        "skip_memory": True,
    })

    assert len(res["email_results"]) == 1
    assert res["email_results"][0].id == "msg-grat-1"


def test_gmail_provider_history_changes_handles_404_expiration():
    class Resp404:
        status = 404

    class Err404(Exception):
        resp = Resp404()

    class HistoryApi:
        def list(self, **_kwargs):
            return self

        def execute(self):
            raise Err404("History ID expired")

    class UsersApi:
        def history(self):
            return HistoryApi()

    class Service:
        def users(self):
            return UsersApi()

    provider = GmailEmailProvider(Service())
    upserts, deletes, latest, expired = provider.fetch_history_changes("12345")
    assert expired is True
    assert upserts == []
    assert deletes == []
    assert latest is None


def test_sync_cron_requires_authorization_when_secret_set(monkeypatch):
    from app.core import config
    monkeypatch.setattr(config.settings, "cron_secret", "super-secret-cron")
    app = create_app()
    client = TestClient(app)

    unauth = client.post("/api/sync/cron")
    assert unauth.status_code == 401


def test_knowledge_tool_conversational_importance_and_email_ids_summary():
    emails = [
        Email(
            id="imp-1",
            provider_message_id="imp-1",
            sender="billing@vendor.com",
            receiver="user@company.com",
            subject="Urgent: Invoice deadline Friday",
            body="Please approve invoice #402 before Friday 5 PM to avoid delay.",
            is_read=False,
        ),
        Email(
            id="low-1",
            provider_message_id="low-1",
            sender="news@digest.com",
            receiver="user@company.com",
            subject="Weekly newsletter",
            body="Unsubscribe anytime from our marketing newsletter.",
            is_read=False,
        ),
    ]
    provider = FakeEmailProvider(emails)
    tools = EmailAgentTools(provider, analyzer=lambda s, b: None)
    tools.index_service = None  # Avoid live DB in unit test

    # 1. Conversational importance check returns only high/critical summaries, no cards
    imp_out = tools.execute(
        "query_mailbox_knowledge",
        {"only_important": True, "unread_only": True},
        {"email_provider": provider},
    )
    assert imp_out.emails == []
    assert imp_out.data["matched_ids"] == ["imp-1"]
    assert imp_out.data["matches"][0]["priority"] in ("High", "Critical")

    # 2. Batch email_ids lookup summarizes referenced cards without re-rendering cards
    sum_out = tools.execute(
        "query_mailbox_knowledge",
        {"email_ids": ["imp-1", "low-1"]},
        {"email_provider": provider},
    )
    assert sum_out.emails == []
    assert set(sum_out.data["matched_ids"]) == {"imp-1", "low-1"}
    assert any("approve invoice" in m["compact_summary"].lower() for m in sum_out.data["matches"])

    # 3. _filter_unread exposes email briefs to the LLM in outcome.data["emails"]
    card_out = tools.execute(
        "filter_unread_emails",
        {"filter_id": "important_unread"},
        {"email_provider": provider},
    )
    assert len(card_out.emails) == 1
    assert len(card_out.data["emails"]) == 1
    assert card_out.data["emails"][0]["id"] == "imp-1"

