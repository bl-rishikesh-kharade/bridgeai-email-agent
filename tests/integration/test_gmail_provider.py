import base64

import pytest

from app.integrations.email.gmail_provider import GmailEmailProvider, GmailProviderError


def encoded(text):
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def message(mid="abc"):
    return {
        "id": mid,
        "internalDate": "1760000000000",
        "labelIds": ["INBOX", "UNREAD"],
        "payload": {
            "headers": [
                {"name": "From", "value": "Sender <sender@example.com>"},
                {"name": "To", "value": "Receiver <receiver@example.com>"},
                {"name": "Subject", "value": "Hello"},
            ],
            "mimeType": "multipart/alternative",
            "parts": [
                {"mimeType": "text/plain", "body": {"data": encoded("Plain body")}},
                {"mimeType": "text/html", "body": {"data": encoded("<p>HTML</p>")}},
            ],
        },
    }


class Request:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error

    def execute(self):
        if self.error:
            raise self.error
        return self.result


class Messages:
    def __init__(self, listing=None, gets=None):
        self.listing, self.gets = listing, gets or {}

    def list(self, **kwargs):
        return Request(self.listing)

    def get(self, userId, id, format):
        return self.gets.get(id, Request(error=NotFound()))

    def batchModify(self, userId, body):
        self.last_batch_modify = body
        return Request({"success": True})


class NotFound(Exception):
    class Response:
        status = 404

    resp = Response()


class Users:
    def __init__(self, messages, profile=None):
        self._messages = messages
        self._profile = profile

    def messages(self):
        return self._messages

    def getProfile(self, userId="me"):
        return Request(self._profile or {})


class Service:
    def __init__(self, messages, profile=None):
        self._users = Users(messages, profile=profile)

    def users(self):
        return self._users


def test_maps_headers_multipart_body_and_read_state():
    email = GmailEmailProvider.map_message(message())
    assert email.id == "abc"
    assert email.sender == "sender@example.com"
    assert email.receiver == "receiver@example.com"
    assert email.body == "Plain body"
    assert email.is_read is False
    assert "INBOX" in email.labels
    assert email.received_at is not None


def test_exact_id_and_not_found():
    provider = GmailEmailProvider(Service(Messages(gets={"abc": Request(message("abc"))})))
    assert provider.get_email("abc").id == "abc"
    assert provider.get_email("other") is None


def test_list_pages_and_respects_limit():
    refs = [{"id": "a"}, {"id": "b"}]
    messages = Messages(listing={"messages": refs}, gets={
        "a": Request(message("a")), "b": Request(message("b")),
    })
    assert [m.id for m in GmailEmailProvider(Service(messages)).list_emails(2)] == ["a", "b"]


def test_list_follows_next_page_token():
    class PagedMessages(Messages):
        def __init__(self):
            self.calls = []

        def list(self, **kwargs):
            self.calls.append(kwargs.get("pageToken"))
            if kwargs.get("pageToken") is None:
                return Request({"messages": [{"id": "a"}], "nextPageToken": "next"})
            return Request({"messages": [{"id": "b"}]})

    messages = PagedMessages()
    messages.gets = {"a": Request(message("a")), "b": Request(message("b"))}
    emails = GmailEmailProvider(Service(messages)).list_emails(2)
    assert [email.id for email in emails] == ["a", "b"]
    assert messages.calls == [None, "next"]


def test_unread_filter_uses_unread_label_without_gmail_important():
    class QueryMessages(Messages):
        def __init__(self):
            self.labels = None

        def list(self, **kwargs):
            self.labels = kwargs.get("labelIds")
            return Request({"messages": []})

    messages = QueryMessages()
    provider = GmailEmailProvider(Service(messages))
    provider.list_filtered_emails("unread")
    assert messages.labels == ["UNREAD"]

    with pytest.raises(ValueError):
        provider.list_filtered_emails("important_unread")


def test_search_emails_builds_sender_or_full_text_search():
    class QueryMessages(Messages):
        def __init__(self):
            self.query = None

        def list(self, **kwargs):
            self.query = kwargs.get("q")
            return Request({"messages": []})

    messages = QueryMessages()
    provider = GmailEmailProvider(Service(messages))
    assert provider.search_emails("HOPR", sender_only=True) == []
    assert messages.query == 'from:"HOPR"'
    assert provider.search_emails("FA_2 Product Data", sender_only=False) == []
    assert messages.query == '"FA_2 Product Data"'


def test_rejects_malformed_messages_and_exposes_no_email_write_operations():
    with pytest.raises(GmailProviderError):
        GmailEmailProvider.map_message({})
    provider = GmailEmailProvider(Service(Messages()))
    assert not hasattr(provider, "send_email")
    assert not hasattr(provider, "create_email")
    assert not hasattr(provider, "delete_email")


def test_provider_errors_are_sanitized():
    messages = Messages(gets={"abc": Request(error=RuntimeError("private provider detail"))})
    provider = GmailEmailProvider(Service(messages))
    with pytest.raises(GmailProviderError, match="retrieval failed") as error:
        provider.get_email("abc")
    assert "private provider detail" not in str(error.value)


def test_map_message_handles_missing_headers_gracefully():
    raw = {
        "id": "no-headers",
        "payload": {"headers": []},
    }
    email = GmailEmailProvider.map_message(raw)
    assert email.id == "no-headers"
    assert email.sender == "unknown"
    assert email.receiver == "unknown"


def test_map_message_handles_undisclosed_recipients():
    raw = {
        "id": "undisclosed",
        "payload": {
            "headers": [
                {"name": "From", "value": "alice@example.com"},
                {"name": "To", "value": "undisclosed-recipients:;"},
                {"name": "Subject", "value": "Newsletter"},
            ],
        },
    }
    email = GmailEmailProvider.map_message(raw)
    assert email.id == "undisclosed"
    assert email.sender == "alice@example.com"
    assert email.receiver in {"undisclosed-recipients:;", "alice@example.com"}


def test_map_message_accepts_non_fqdn_sender():
    raw = {
        "id": "local-daemon",
        "payload": {
            "headers": [
                {"name": "From", "value": "root@localhost"},
                {"name": "To", "value": "admin@localhost"},
                {"name": "Subject", "value": "Cron notice"},
            ],
        },
    }
    email = GmailEmailProvider.map_message(raw)
    assert email.id == "local-daemon"
    assert email.sender == "root@localhost"


def test_gmail_url_fallback_when_account_lookup_fails():
    provider = GmailEmailProvider(Service(Messages()))
    email = GmailEmailProvider.map_message(message("fallback-123"))
    url = provider.gmail_url(email)
    assert url == "https://mail.google.com/mail/#all/fallback-123"


def test_gmail_url_with_account_preserves_email_at_symbol():
    service = Service(Messages(), profile={"emailAddress": "rishikesh.kharade@bridgelabz.com"})
    provider = GmailEmailProvider(service)
    email = GmailEmailProvider.map_message(message("thread-456"))
    url = provider.gmail_url(email)
    assert url == "https://mail.google.com/mail/?authuser=rishikesh.kharade@bridgelabz.com#all/thread-456"
    assert "/u/" not in url


def test_list_emails_skips_corrupted_message_and_returns_valid_messages():
    refs = [{"id": "bad"}, {"id": "good"}]
    messages = Messages(
        listing={"messages": refs},
        gets={
            "bad": Request(result={"id": "bad", "payload": "not-a-dict"}),
            "good": Request(result=message("good")),
        },
    )
    provider = GmailEmailProvider(Service(messages))
    emails = provider.list_emails(2)
    assert len(emails) == 1
    assert emails[0].id == "good"


def test_mark_as_read_executes_batch_modify():
    messages = Messages()
    provider = GmailEmailProvider(Service(messages))
    count = provider.mark_as_read(["msg-1", "msg-2"])
    assert count == 2
    assert messages.last_batch_modify == {
        "ids": ["msg-1", "msg-2"],
        "removeLabelIds": ["UNREAD"],
    }


def test_list_and_search_spam_trash_sets_include_spam_trash():
    class SpyMessages(Messages):
        def __init__(self):
            self.calls = []

        def list(self, **kwargs):
            self.calls.append(kwargs)
            return Request({"messages": []})

    messages = SpyMessages()
    provider = GmailEmailProvider(Service(messages))

    provider.list_filtered_emails("spam", limit=10)
    assert messages.calls[-1]["labelIds"] == ["SPAM"]
    assert messages.calls[-1]["includeSpamTrash"] is True

    provider.search_emails("in:trash invoice", limit=5)
    assert messages.calls[-1]["q"] == "in:trash invoice"
    assert messages.calls[-1]["includeSpamTrash"] is True

    provider.search_emails("category:promotions", limit=5)
    assert messages.calls[-1]["q"] == "category:promotions"
    assert "includeSpamTrash" not in messages.calls[-1]
