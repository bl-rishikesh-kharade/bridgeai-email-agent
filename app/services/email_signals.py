import logging
import re
from dataclasses import dataclass
from typing import Any, Literal

from app.core.logger import log_event
from app.schemas.email import Email

logger = logging.getLogger("bridgeai")

PriorityLevel = Literal["Critical", "High", "Medium", "Low"]

PRIORITY_RANKS: dict[str, int] = {
    "Critical": 4,
    "High": 3,
    "Medium": 2,
    "Low": 1,
}


@dataclass
class EmailSignalMatch:
    email: Email
    priority: PriorityLevel
    matched_signals: list[str]
    has_user_mention: bool
    is_important: bool


class EmailSignalEngine:
    def __init__(self, user_name: str = "Rishikesh", custom_config: dict[str, Any] | None = None):
        self.user_name = user_name
        self._custom_config = custom_config

    def load_config(self) -> dict[str, Any]:
        """Return dynamic baseline heuristic rules (augmented at runtime by PostgreSQL user_email_rules)."""
        if self._custom_config is not None:
            return self._custom_config
        return self._default_config()

    def _default_config(self) -> dict[str, Any]:
        return {
            "user_name": self.user_name,
            "priority_rules": {
                "critical": [
                    "security alert",
                    "unrecognized device",
                    "password reset",
                    "unauthorized access",
                    "critical",
                    "urgent",
                ],
                "high": [
                    "fee",
                    "st-ii",
                    "rubrics",
                    "evaluation",
                    "deadline",
                    "due date",
                    "interview",
                    "invoice",
                    "payment",
                    "action required",
                    "mandatory",
                ],
                "medium": [
                    "update",
                    "meeting",
                    "sync",
                    "announcement",
                    "schedule",
                    "reminder",
                    "circular",
                ],
                "low": [
                    "newsletter",
                    "digest",
                    "promotional",
                    "marketing",
                    "unsubscribe",
                ],
            },
        }

    @staticmethod
    def _matches_keyword(kw: str, sender: str, subject: str, body: str) -> bool:
        kw = kw.strip().casefold()
        if not kw:
            return False
        # If keyword looks like a domain or email address (contains @ or .)
        if "@" in kw or "." in kw:
            return kw in sender or kw in subject or kw in body
        # For general words/phrases, use word boundary regex to avoid partial word matches (e.g. 'exam' in 'example.com', 'fee' in 'coffee')
        pattern = rf"\b{re.escape(kw)}\b"
        return bool(
            re.search(pattern, subject)
            or re.search(pattern, body)
            or re.search(pattern, sender)
        )

    def evaluate_email(self, email: Email, *, user_name_override: str | None = None) -> EmailSignalMatch:
        """Evaluate a single email against baseline priority heuristics and user mentions."""
        config = self.load_config()
        user_name = str(user_name_override or config.get("user_name", "")).strip().casefold()
        rules = config.get("priority_rules") or {}

        subject = email.subject.casefold()
        body = email.body.casefold()
        sender = email.sender.casefold()

        # Check for explicit user name mention in body or subject (as per technical specification requirement)
        has_user_mention = bool(
            user_name
            and (
                re.search(rf"\b{re.escape(user_name)}\b", body)
                or re.search(rf"\b{re.escape(user_name)}\b", subject)
            )
        )

        # 1. Critical Check
        critical_kws = rules.get("critical", ["security alert", "unrecognized device", "critical"])
        if any(self._matches_keyword(kw, sender, subject, body) for kw in critical_kws):
            return EmailSignalMatch(
                email=email,
                priority="Critical",
                matched_signals=["critical.rule"],
                has_user_mention=has_user_mention,
                is_important=True,
            )

        # 2. User name mention explicitly elevates to High
        if has_user_mention:
            return EmailSignalMatch(
                email=email,
                priority="High",
                matched_signals=["user.name_mention"],
                has_user_mention=True,
                is_important=True,
            )

        # 3. High Check
        high_kws = rules.get("high", ["fee", "st-ii", "rubrics", "evaluation", "deadline"])
        if any(self._matches_keyword(kw, sender, subject, body) for kw in high_kws):
            return EmailSignalMatch(
                email=email,
                priority="High",
                matched_signals=["high.rule"],
                has_user_mention=has_user_mention,
                is_important=True,
            )

        # 4. Low Check
        low_kws = rules.get("low", ["newsletter", "digest", "promotional", "unsubscribe"])
        if any(self._matches_keyword(kw, sender, subject, body) for kw in low_kws):
            return EmailSignalMatch(
                email=email,
                priority="Low",
                matched_signals=["low.rule"],
                has_user_mention=False,
                is_important=False,
            )

        # 5. Medium Check
        medium_kws = rules.get("medium", ["update", "meeting", "sync"])
        if any(self._matches_keyword(kw, sender, subject, body) for kw in medium_kws):
            return EmailSignalMatch(
                email=email,
                priority="Medium",
                matched_signals=["medium.rule"],
                has_user_mention=False,
                is_important=False,
            )

        # Default priority
        return EmailSignalMatch(
            email=email,
            priority="Medium",
            matched_signals=["default"],
            has_user_mention=False,
            is_important=False,
        )

    def filter_and_rank_emails(
        self,
        emails: list[Email],
        *,
        only_important: bool = True,
        limit: int = 10,
        exclude_senders: list[str] | None = None,
        exclude_keywords: list[str] | None = None,
        priority_overrides: dict[str, str] | None = None,
    ) -> list[tuple[Email, PriorityLevel]]:
        """Filter emails by importance signals and sort them by Priority (Critical first)."""
        exclude_sender_terms = [t.strip().casefold() for t in (exclude_senders or []) if t.strip()]
        exclude_kw_terms = [t.strip().casefold() for t in (exclude_keywords or []) if t.strip()]
        overrides = {k.strip().casefold(): v for k, v in (priority_overrides or {}).items()}

        # Filter out excluded senders/domains and excluded topic keywords before evaluating
        filtered_emails = []
        for email in emails:
            sender_str = str(email.sender).casefold()
            subject_str = str(email.subject).casefold()
            body_str = str(email.body).casefold()

            if any(term in sender_str for term in exclude_sender_terms):
                continue
            if any(self._matches_keyword(term, sender_str, subject_str, body_str) for term in exclude_kw_terms):
                continue
            filtered_emails.append(email)

        evaluated = [self.evaluate_email(email) for email in filtered_emails]

        # Apply custom priority overrides (e.g. forced Low priority for chitkara)
        if overrides:
            for match in evaluated:
                sender_str = str(match.email.sender).casefold()
                subject_str = str(match.email.subject).casefold()
                for pattern, forced_priority in overrides.items():
                    if pattern in sender_str or pattern in subject_str:
                        match.priority = forced_priority  # type: ignore
                        match.is_important = forced_priority in ("Critical", "High")

        if only_important:
            candidates = [m for m in evaluated if m.is_important]
        else:
            candidates = evaluated

        # Sort: Highest priority rank first (Critical=4, High=3, Medium=2, Low=1),
        # followed by newest received_at for ties
        def sort_key(match: EmailSignalMatch):
            rank = PRIORITY_RANKS.get(match.priority, 1)
            # Use timestamp as secondary key; fallback to 0 if None
            ts = match.email.received_at.timestamp() if match.email.received_at else 0
            return (rank, ts)

        sorted_matches = sorted(candidates, key=sort_key, reverse=True)

        log_event(
            "signals.emails_ranked",
            total_evaluated=len(filtered_emails),
            matched_count=len(sorted_matches),
            critical_count=sum(1 for m in sorted_matches if m.priority == "Critical"),
            high_count=sum(1 for m in sorted_matches if m.priority == "High"),
        )

        return [(m.email, m.priority) for m in sorted_matches[:limit]]
