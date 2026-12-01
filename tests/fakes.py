"""In-memory fakes used only by automated tests."""

from app.schemas.email import Email


class FakeEmailProvider:
    def __init__(self, emails: list[Email] | None = None):
        self._emails = {email.id: email for email in (emails or [])}

    def get_email(self, email_id: str) -> Email | None:
        return self._emails.get(str(email_id))

    def list_emails(self, limit: int = 50, *, include_spam_trash: bool = False) -> list[Email]:
        return [
            e for e in self._emails.values()
            if include_spam_trash or not any(lbl.upper() in {"SPAM", "TRASH"} for lbl in e.labels)
        ][:limit]

    def search_emails(
        self, query: str, limit: int = 10, *, sender_only: bool = False, include_spam_trash: bool = False
    ) -> list[Email]:
        clean = query.strip()
        if not clean or not 1 <= limit <= 500:
            raise ValueError("Invalid fake email search query or limit.")
        q_low = clean.casefold()
        include_hidden = include_spam_trash or any(
            tok in q_low for tok in ("in:spam", "in:trash", "in:anywhere", "label:spam", "label:trash")
        )
        terms = [term.casefold() for term in clean.split() if term and not term.casefold().startswith(("in:", "label:"))]
        matches = []
        for email in self._emails.values():
            labels_up = {lbl.upper() for lbl in email.labels}
            if not include_hidden and ("SPAM" in labels_up or "TRASH" in labels_up):
                continue
            if "in:spam" in q_low and "SPAM" not in labels_up:
                continue
            if "in:trash" in q_low and "TRASH" not in labels_up:
                continue
            searchable = str(email.sender) if sender_only else " ".join(
                (str(email.sender), str(email.receiver), email.subject, email.body)
            )
            if all(term in searchable.casefold() for term in terms):
                matches.append(email)
        return matches[:limit]

    def list_filtered_emails(
        self, filter_id: str, limit: int = 20, *, include_spam_trash: bool = False
    ) -> list[Email]:
        if filter_id in {"important_unread", "important_unread_last_48_hours"}:
            matches = [email for email in self._emails.values()
                       if not email.is_read and any(label.casefold() == "important" for label in email.labels)]
        elif filter_id in {"unread", "unread_last_48_hours"}:
            matches = [email for email in self._emails.values() if not email.is_read]
        elif filter_id == "all":
            matches = list(self._emails.values())
        elif filter_id in {"inbox", "sent", "drafts", "spam", "trash", "starred", "important"}:
            target = "DRAFT" if filter_id == "drafts" else filter_id.upper()
            matches = [email for email in self._emails.values() if any(lbl.upper() == target for lbl in email.labels)]
        else:
            raise ValueError("Unsupported fake email filter.")
        return matches[:limit]

    def has_more_filtered_emails(self, filter_id: str, threshold: int = 100) -> bool:
        if "important" in filter_id:
            matches = [email for email in self._emails.values()
                       if not email.is_read and any(label.casefold() == "important" for label in email.labels)]
        else:
            matches = [email for email in self._emails.values() if not email.is_read]
        return len(matches) > threshold

    def get_account_email(self) -> str:
        return "user@example.com"

    def gmail_url(self, email: Email) -> str:
        return f"https://mail.google.com/mail/#all/{email.id}"

    def reset_connection(self) -> None:
        pass
