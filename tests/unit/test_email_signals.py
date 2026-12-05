from datetime import datetime, timedelta, timezone
from app.schemas.email import Email
from app.services.email_ranker import evaluate_email_importance, filter_and_rank_emails
from app.services.chat_service import ChatService
from app.services.email_tools import EmailAgentTools
from tests.fakes import FakeEmailProvider


def make_email(
    email_id: str,
    subject: str,
    sender: str = "test@example.com",
    body: str = "Test body",
    is_read: bool = False,
    labels: list[str] | None = None,
    received_at: datetime | None = None,
):
    return Email(
        id=email_id,
        provider_message_id=email_id,
        sender=sender,
        receiver="alex.morgan@company.com",
        subject=subject,
        body=body,
        is_read=is_read,
        labels=labels or [],
        received_at=received_at or datetime.now(timezone.utc),
    )


def test_ranker_elevates_direct_human_email_over_automated_portal():
    human = make_email("hum-1", "Quick question on report", sender="anitha@company.com", body="Can you check this?")
    auto = make_email("auto-1", "Portal digest notification", sender="no-reply@portal.com", body="Automated summary")

    human_match = evaluate_email_importance(human)
    auto_match = evaluate_email_importance(auto)

    assert human_match.priority == "High"
    assert human_match.is_important is True
    assert human_match.is_human is True
    assert auto_match.priority == "Medium"
    assert auto_match.is_important is False
    assert auto_match.is_human is False


def test_ranker_elevates_user_name_mention_to_high():
    email = make_email(
        "mention-1",
        "Project Review",
        sender="no-reply@tool.example.com",
        body="Hi Alex, please review this PR when you have time.",
    )
    match = evaluate_email_importance(email, user_name_override="alex")

    assert match.has_user_mention is True
    assert match.priority == "High"
    assert match.is_important is True


def test_ranker_sorts_high_human_before_medium_before_low():
    now = datetime.now(timezone.utc)
    emails = [
        make_email("low-1", "Seasonal offers", sender="deals@shop.com", labels=["CATEGORY_PROMOTIONS"], received_at=now),
        make_email("med-1", "System update", sender="no-reply@portal.example.com", received_at=now),
        make_email("high-1", "Team discussion", sender="colleague@example.com", received_at=now),
    ]
    ranked = filter_and_rank_emails(emails, only_important=False)

    assert [item[0].id for item in ranked] == ["high-1", "med-1", "low-1"]
    assert [item[1] for item in ranked] == ["High", "Medium", "Low"]


def test_chat_service_clean_card_response_strips_numbered_list():
    raw_response = (
        "Here are 5 recent unread important emails from your inbox:\n\n"
        "1. **Security alert** from `no-reply@accounts.google.com` (Received Nov 5, 2026)\n"
        "2. **New circular** from `no-reply@university.edu` (Received Nov 4, 2026)\n"
        "3. **Security alert** from `no-reply@accounts.google.com` (Received Nov 4, 2026)\n"
    )
    cleaned = ChatService._clean_card_response(raw_response, 3)

    assert "1." not in cleaned
    assert "2." not in cleaned
    assert "3." not in cleaned
    assert "Security alert" not in cleaned
    assert "Here are 5 recent unread important emails from your inbox:" in cleaned


def test_email_tools_adaptive_strategy_filters_and_ranks():
    provider = FakeEmailProvider([
        make_email("hum-1", "Contract review", sender="manager@company.com", is_read=False),
        make_email("low-1", "Weekly Newsletter", sender="news@example.com", labels=["CATEGORY_PROMOTIONS"], is_read=False),
    ])
    tools = EmailAgentTools(provider, analyzer=lambda s, b: None)
    outcome = tools.execute("filter_unread_emails", {"filter_id": "important_unread"}, {})

    assert len(outcome.emails) == 1
    assert outcome.emails[0].id == "hum-1"
    assert outcome.reviews[0]["priority"] == "High"


def test_email_tools_candidate_pool_eviction_top_50():
    """Verify that from a 100-email unread pool, human/starred emails are kept and bulk promos are evicted."""
    pool = []
    for i in range(40):
        pool.append(make_email(f"high-{i}", f"Direct Update {i}", sender=f"colleague{i}@company.com", is_read=False))
    for i in range(60):
        pool.append(
            make_email(
                f"low-{i}",
                f"Weekly Newsletter {i}",
                sender="offers@store.com",
                labels=["CATEGORY_PROMOTIONS"],
                is_read=False,
            )
        )

    provider = FakeEmailProvider(pool)
    tools = EmailAgentTools(provider, analyzer=lambda s, b: None)
    outcome = tools.execute("filter_unread_emails", {"filter_id": "important_unread", "limit": 50}, {})

    assert len(outcome.emails) == 40
    assert outcome.data["pool_size"] == 100
    assert all(r["priority"] == "High" for r in outcome.reviews)


def test_email_tools_respects_exclude_senders():
    """Verify that when exclude_senders is provided, emails from matching senders or domains are excluded."""
    provider = FakeEmailProvider([
        make_email("star-1", "Account notice", sender="alerts@bank.com", labels=["STARRED"], is_read=False),
        make_email("univ-1", "Campus Notice", sender="dean@university.edu", is_read=False),
        make_email("univ-2", "Exam Schedule", sender="admin@university.edu", is_read=False),
        make_email("bridge-1", "Policy Reminder", sender="hr@company.com", is_read=False),
    ])
    tools = EmailAgentTools(provider, analyzer=lambda s, b: None)
    outcome = tools.execute("filter_unread_emails", {
        "filter_id": "important_unread",
        "exclude_senders": ["university"],
    }, {})

    senders = [str(e.sender) for e in outcome.emails]
    assert len(outcome.emails) == 2
    assert "alerts@bank.com" in senders
    assert "hr@company.com" in senders
    assert not any("university" in s for s in senders)


def test_email_tools_respects_exclude_keywords():
    """Verify that when exclude_keywords is provided, matching emails are omitted."""
    provider = FakeEmailProvider([
        make_email("star-1", "Security review", sender="security@company.com", labels=["STARRED"], is_read=False),
        make_email("circ-1", "Academic circular - New grading policy", sender="admin@example.com", is_read=False),
        make_email("fee-1", "Invoice Due Tomorrow", sender="accounts@example.com", is_read=False),
    ])
    tools = EmailAgentTools(provider, analyzer=lambda s, b: None)
    outcome = tools.execute("filter_unread_emails", {
        "filter_id": "important_unread",
        "exclude_keywords": ["circular"],
    }, {})

    subjects = [e.subject for e in outcome.emails]
    assert len(outcome.emails) == 2
    assert "Security review" in subjects
    assert "Invoice Due Tomorrow" in subjects
    assert not any("circular" in s.lower() for s in subjects)


def test_email_tools_search_unread_only():
    """Verify that search_emails with unread_only=True returns only unread messages."""
    provider = FakeEmailProvider([
        make_email("stipend-1", "Stipend released for October", sender="hr@example.com", is_read=False),
        make_email("stipend-2", "Stipend query resolved", sender="hr@example.com", is_read=True),
    ])
    tools = EmailAgentTools(provider, analyzer=lambda s, b: None)
    outcome = tools.execute("search_emails", {
        "query": "stipend",
        "unread_only": True,
    }, {})

    assert len(outcome.emails) == 1
    assert outcome.emails[0].id == "stipend-1"
    assert outcome.emails[0].is_read is False


def test_email_tools_accesses_spam_and_sent_folders():
    """Verify that EmailAgentTools can retrieve Spam via both folder='spam' and query='in:spam'."""
    provider = FakeEmailProvider([
        make_email("inbox-1", "Welcome", sender="team@example.com", labels=["INBOX"]),
        make_email("spam-1", "Free Prize Winner", sender="promo@spam.test", labels=["SPAM"]),
        make_email("sent-1", "Re: Proposal", sender="me@example.com", labels=["SENT"]),
    ])
    tools = EmailAgentTools(provider, analyzer=lambda s, b: None)

    spam_via_folder = tools.execute("list_recent_emails", {"folder": "spam"}, {})
    assert [e.id for e in spam_via_folder.emails] == ["spam-1"]

    spam_via_search = tools.execute("search_emails", {"query": "in:spam"}, {})
    assert [e.id for e in spam_via_search.emails] == ["spam-1"]

    sent_via_folder = tools.execute("list_recent_emails", {"folder": "sent"}, {})
    assert [e.id for e in sent_via_folder.emails] == ["sent-1"]



