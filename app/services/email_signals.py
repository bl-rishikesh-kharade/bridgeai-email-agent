import re
from dataclasses import dataclass
from typing import Any, Literal

from app.core.logger import log_event
from app.schemas.email import Email

PriorityLevel = Literal["Critical", "High", "Medium", "Low"]

PRIORITY_RANKS: dict[str, int] = {
    "Critical": 4,
    "High": 3,
    "Medium": 2,
    "Low": 1,
}

_DEFAULT_PRIORITY_RULES: dict[str, list[str]] = {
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
}

_BULK_CATEGORY_LABELS = frozenset({"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL"})


def extract_sender_address(sender: str | None) -> str:
    raw = (sender or "").strip().lower()
    if "<" in raw and ">" in raw:
        raw = raw.split("<", 1)[1].split(">", 1)[0].strip()
    return raw


@dataclass
class EmailSignalMatch:
    email: Email
    priority: PriorityLevel
    matched_signals: list[str]
    has_user_mention: bool
    is_important: bool
    affinity_score: float = 0.0
    topic_boost: float = 0.0


class EmailSignalEngine:
    def __init__(self, user_name: str = "Rishikesh", custom_config: dict[str, Any] | None = None):
        self.user_name = user_name
        self._custom_config = custom_config

    def load_config(self) -> dict[str, Any]:
        """Return baseline structural heuristics (augmented dynamically by adaptive user learning)."""
        if self._custom_config is not None:
            return self._custom_config
        return {"user_name": self.user_name, "priority_rules": _DEFAULT_PRIORITY_RULES}

    @staticmethod
    def _matches_keyword(kw: str, sender: str, subject: str, body: str) -> bool:
        kw = kw.strip().casefold()
        if not kw:
            return False
        if "@" in kw or "." in kw:
            return kw in sender or kw in subject or kw in body
        pattern = rf"\b{re.escape(kw)}\b"
        return bool(re.search(pattern, subject) or re.search(pattern, body) or re.search(pattern, sender))

    @staticmethod
    def _lookup_sender_affinity(sender: str, affinity_map: dict[str, float] | None) -> float:
        if not affinity_map:
            return 0.0
        addr = extract_sender_address(sender)
        if addr in affinity_map:
            return float(affinity_map[addr])
        if "@" in addr:
            domain = "@" + addr.split("@", 1)[1]
            if domain in affinity_map:
                return float(affinity_map[domain])
        return 0.0

    def evaluate_email(
        self,
        email: Email,
        *,
        user_name_override: str | None = None,
        vip_senders: list[str] | None = None,
        focus_topics: list[str] | None = None,
        sender_affinity: dict[str, float] | None = None,
        topic_boost: float = 0.0,
    ) -> EmailSignalMatch:
        """Evaluate one email using structural signals, learned sender affinity, VIPs, and focus topics."""
        config = self.load_config()
        raw_user_name = config.get("user_name", "") if user_name_override is None else user_name_override
        user_name = str(raw_user_name or "").strip().casefold()
        rules = config.get("priority_rules") or {}

        subject = email.subject.casefold()
        body = email.body.casefold()
        sender = email.sender.casefold()
        labels = {str(lbl).upper() for lbl in (getattr(email, "labels", None) or [])}
        affinity = self._lookup_sender_affinity(sender, sender_affinity)

        has_user_mention = bool(
            user_name
            and (
                re.search(rf"\b{re.escape(user_name)}\b", body)
                or re.search(rf"\b{re.escape(user_name)}\b", subject)
            )
        )

        # 1. Critical security/urgency alerts
        if any(self._matches_keyword(kw, sender, subject, body) for kw in rules.get("critical", _DEFAULT_PRIORITY_RULES["critical"])):
            return EmailSignalMatch(
                email=email,
                priority="Critical",
                matched_signals=["critical.rule"],
                has_user_mention=has_user_mention,
                is_important=True,
                affinity_score=affinity,
                topic_boost=topic_boost,
            )

        # 2. VIP senders/domains configured by the user
        vip_terms = [t.strip().casefold() for t in (vip_senders or []) if t and t.strip()]
        if any(term in sender for term in vip_terms):
            return EmailSignalMatch(
                email=email,
                priority="High",
                matched_signals=["user.vip_sender"],
                has_user_mention=has_user_mention,
                is_important=True,
                affinity_score=affinity,
                topic_boost=topic_boost,
            )

        # 3. Direct personal mention
        if has_user_mention:
            return EmailSignalMatch(
                email=email,
                priority="High",
                matched_signals=["user.name_mention"],
                has_user_mention=True,
                is_important=True,
                affinity_score=affinity,
                topic_boost=topic_boost,
            )

        # 4. Learned behavioral affinity (Gmail Sent replies + most-chatted senders)
        if affinity >= 0.42:
            return EmailSignalMatch(
                email=email,
                priority="High",
                matched_signals=["learned.sender_affinity"],
                has_user_mention=False,
                is_important=True,
                affinity_score=affinity,
                topic_boost=topic_boost,
            )

        # 5. User-configured focus topics or strong semantic topic exemplar match
        focus_terms = [t.strip().casefold() for t in (focus_topics or []) if t and t.strip()]
        if any(self._matches_keyword(term, sender, subject, body) for term in focus_terms):
            return EmailSignalMatch(
                email=email,
                priority="High",
                matched_signals=["user.focus_topic"],
                has_user_mention=False,
                is_important=True,
                affinity_score=affinity,
                topic_boost=topic_boost,
            )

        if topic_boost >= 0.68:
            return EmailSignalMatch(
                email=email,
                priority="High",
                matched_signals=["learned.topic_exemplar"],
                has_user_mention=False,
                is_important=True,
                affinity_score=affinity,
                topic_boost=topic_boost,
            )

        # 6. Gmail STARRED message
        if "STARRED" in labels:
            return EmailSignalMatch(
                email=email,
                priority="High",
                matched_signals=["gmail.starred"],
                has_user_mention=False,
                is_important=True,
                affinity_score=affinity,
                topic_boost=topic_boost,
            )

        # 7. High/Low/Medium baseline structural tiers
        if affinity <= -0.35:
            return EmailSignalMatch(
                email=email,
                priority="Low",
                matched_signals=["learned.low_affinity"],
                has_user_mention=False,
                is_important=False,
                affinity_score=affinity,
                topic_boost=topic_boost,
            )

        tier_specs: tuple[tuple[str, PriorityLevel, bool], ...] = (
            ("high", "High", True),
            ("low", "Low", False),
            ("medium", "Medium", False),
        )
        for rule_key, priority_label, is_imp in tier_specs:
            kws = rules.get(rule_key, _DEFAULT_PRIORITY_RULES[rule_key])
            if any(self._matches_keyword(kw, sender, subject, body) for kw in kws):
                return EmailSignalMatch(
                    email=email,
                    priority=priority_label,
                    matched_signals=[f"{rule_key}.rule"],
                    has_user_mention=has_user_mention if is_imp else False,
                    is_important=is_imp,
                    affinity_score=affinity,
                    topic_boost=topic_boost,
                )

        if labels & _BULK_CATEGORY_LABELS:
            return EmailSignalMatch(
                email=email,
                priority="Low",
                matched_signals=["gmail.bulk_category"],
                has_user_mention=False,
                is_important=False,
                affinity_score=affinity,
                topic_boost=topic_boost,
            )

        return EmailSignalMatch(
            email=email,
            priority="Medium",
            matched_signals=["default"],
            has_user_mention=False,
            is_important=False,
            affinity_score=affinity,
            topic_boost=topic_boost,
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
        user_name_override: str | None = None,
        vip_senders: list[str] | None = None,
        focus_topics: list[str] | None = None,
        sender_affinity: dict[str, float] | None = None,
        topic_boosts: dict[str, float] | None = None,
    ) -> list[tuple[Email, PriorityLevel]]:
        """Filter emails by adaptive signals and sort by priority + learned affinity/topic relevance."""
        exclude_sender_terms = [t.strip().casefold() for t in (exclude_senders or []) if t.strip()]
        exclude_kw_terms = [t.strip().casefold() for t in (exclude_keywords or []) if t.strip()]
        overrides = {k.strip().casefold(): v for k, v in (priority_overrides or {}).items()}
        boosts = topic_boosts or {}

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

        evaluated = [
            self.evaluate_email(
                email,
                user_name_override=user_name_override,
                vip_senders=vip_senders,
                focus_topics=focus_topics,
                sender_affinity=sender_affinity,
                topic_boost=float(boosts.get(email.id, 0.0)),
            )
            for email in filtered_emails
        ]

        # Explicit user priority overrides always take final precedence
        if overrides:
            for match in evaluated:
                sender_str = str(match.email.sender).casefold()
                subject_str = str(match.email.subject).casefold()
                for pattern, forced_priority in overrides.items():
                    if pattern in sender_str or pattern in subject_str:
                        match.priority = forced_priority  # type: ignore
                        match.is_important = forced_priority in ("Critical", "High")

        candidates = [m for m in evaluated if m.is_important] if only_important else evaluated

        def sort_key(match: EmailSignalMatch):
            rank = PRIORITY_RANKS.get(match.priority, 1)
            learned_score = round(match.affinity_score + (0.6 * match.topic_boost), 3)
            ts = match.email.received_at.timestamp() if match.email.received_at else 0.0
            return (rank, learned_score, ts)

        sorted_matches = sorted(candidates, key=sort_key, reverse=True)

        log_event(
            "signals.emails_ranked",
            total_evaluated=len(filtered_emails),
            matched_count=len(sorted_matches),
            critical_count=sum(1 for m in sorted_matches if m.priority == "Critical"),
            high_count=sum(1 for m in sorted_matches if m.priority == "High"),
        )

        return [(m.email, m.priority) for m in sorted_matches[:limit]]
