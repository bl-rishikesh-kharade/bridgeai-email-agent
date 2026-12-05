"""Keyword-free, Gmail-IMPORTANT-free adaptive email ranking and diversity filtering."""

from dataclasses import dataclass
import re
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

_BULK_CATEGORY_LABELS = frozenset({"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL"})
_PASSIVE_CATEGORY_LABELS = frozenset({"CATEGORY_UPDATES", "CATEGORY_FORUMS"})

_AUTOMATED_SENDER_RE = re.compile(
    r"(?:^|[._+-])(?:no[-_.]?reply|noreply|do[-_.]?not[-_.]?reply|mailer-daemon|"
    r"notifications?|updates?|news(?:letters?)?|marketing|promo|digest|bounce|automated)(?:[._+-]|@)",
    re.IGNORECASE,
)
_UNSUBSCRIBE_RE = re.compile(r"\b(unsubscribe|opt[\s-]?out|view in browser|manage preferences)\b", re.IGNORECASE)
_SUBJ_PREFIX_RE = re.compile(r"^(?:(?:re|fw|fwd)\s*:\s*)+", re.IGNORECASE)
_SUBJ_DIGITS_RE = re.compile(r"\b\d+\b")


def extract_sender_address(sender: str | None) -> str:
    raw = (sender or "").strip().lower()
    if "<" in raw and ">" in raw:
        raw = raw.split("<", 1)[1].split(">", 1)[0].strip()
    return raw


def is_automated_sender(sender: str | None) -> bool:
    """Detect structural no-reply / automated system addresses without topic keywords."""
    addr = extract_sender_address(sender)
    if not addr or "@" not in addr:
        return False
    return bool(_AUTOMATED_SENDER_RE.search(addr))


def matches_keyword(kw: str, sender: str, subject: str, body: str) -> bool:
    """Match an explicit ad-hoc filter token against sender/subject/body cleanly."""
    clean_kw = kw.strip().casefold()
    if not clean_kw:
        return False
    if "@" in clean_kw or "." in clean_kw:
        return clean_kw in sender or clean_kw in subject or clean_kw in body
    pattern = rf"\b{re.escape(clean_kw)}\b"
    return bool(re.search(pattern, subject) or re.search(pattern, body) or re.search(pattern, sender))


def lookup_sender_affinity(sender: str, affinity_map: dict[str, float] | None) -> float:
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


@dataclass
class RankedEmail:
    email: Email
    priority: PriorityLevel
    is_important: bool
    is_human: bool
    has_user_mention: bool
    affinity_score: float = 0.0
    topic_boost: float = 0.0


def evaluate_email_importance(
    email: Email,
    *,
    user_name_override: str | None = None,
    sender_affinity: dict[str, float] | None = None,
    topic_boost: float = 0.0,
) -> RankedEmail:
    """Evaluate email importance purely via Rubric principles & learned behavior (no fixed keywords, no IMPORTANT)."""
    user_name = str(user_name_override or "").strip().casefold()
    subject = (email.subject or "").casefold()
    body = (email.body or "").casefold()
    sender = str(email.sender or "").casefold()
    labels = {str(lbl).upper() for lbl in (getattr(email, "labels", None) or [])}

    affinity = lookup_sender_affinity(sender, sender_affinity)
    is_bulk = bool(labels & _BULK_CATEGORY_LABELS)
    is_passive_cat = bool(labels & _PASSIVE_CATEGORY_LABELS)
    is_auto = is_automated_sender(sender)
    has_unsub = bool(_UNSUBSCRIBE_RE.search(body[:2000]))
    is_human = not is_auto and not is_bulk and not has_unsub

    has_user_mention = bool(
        user_name
        and (
            re.search(rf"\b{re.escape(user_name)}\b", body)
            or re.search(rf"\b{re.escape(user_name)}\b", subject)
        )
    )

    if has_user_mention or affinity >= 0.25 or topic_boost >= 0.65 or "STARRED" in labels:
        return RankedEmail(
            email=email,
            priority="High",
            is_important=True,
            is_human=is_human,
            has_user_mention=has_user_mention,
            affinity_score=affinity,
            topic_boost=topic_boost,
        )

    if is_bulk or affinity <= -0.35 or (is_auto and has_unsub):
        return RankedEmail(
            email=email,
            priority="Low",
            is_important=False,
            is_human=is_human,
            has_user_mention=False,
            affinity_score=affinity,
            topic_boost=topic_boost,
        )

    if is_auto or is_passive_cat or has_unsub:
        return RankedEmail(
            email=email,
            priority="Medium",
            is_important=False,
            is_human=False,
            has_user_mention=False,
            affinity_score=affinity,
            topic_boost=topic_boost,
        )

    # Direct message from a real human sender -> aligns with global Rubric
    return RankedEmail(
        email=email,
        priority="High",
        is_important=True,
        is_human=True,
        has_user_mention=False,
        affinity_score=affinity,
        topic_boost=topic_boost,
    )


def filter_and_rank_emails(
    emails: list[Email],
    *,
    only_important: bool = True,
    limit: int = 10,
    exclude_senders: list[str] | None = None,
    exclude_keywords: list[str] | None = None,
    user_name_override: str | None = None,
    sender_affinity: dict[str, float] | None = None,
    topic_boosts: dict[str, float] | None = None,
) -> list[tuple[Email, PriorityLevel]]:
    """Filter ad-hoc exclusions and rank by real human priority + learned affinity + recency."""
    exclude_sender_terms = [t.strip().casefold() for t in (exclude_senders or []) if t and t.strip()]
    exclude_kw_terms = [t.strip().casefold() for t in (exclude_keywords or []) if t and t.strip()]
    boosts = topic_boosts or {}

    filtered_emails = []
    for email in emails:
        sender_str = str(email.sender).casefold()
        subject_str = str(email.subject).casefold()
        body_str = str(email.body).casefold()

        if any(term in sender_str for term in exclude_sender_terms):
            continue
        if any(matches_keyword(term, sender_str, subject_str, body_str) for term in exclude_kw_terms):
            continue
        filtered_emails.append(email)

    evaluated = [
        evaluate_email_importance(
            email,
            user_name_override=user_name_override,
            sender_affinity=sender_affinity,
            topic_boost=float(boosts.get(email.id, 0.0)),
        )
        for email in filtered_emails
    ]

    candidates = [m for m in evaluated if m.is_important] if only_important else evaluated

    def sort_key(match: RankedEmail):
        rank = PRIORITY_RANKS.get(match.priority, 1)
        learned_score = round(match.affinity_score + (0.6 * match.topic_boost), 3)
        ts = match.email.received_at.timestamp() if match.email.received_at else 0.0
        return (rank, 1 if match.is_human else 0, learned_score, ts)

    sorted_matches = sorted(candidates, key=sort_key, reverse=True)

    log_event(
        "ranker.emails_ranked",
        total_evaluated=len(filtered_emails),
        matched_count=len(sorted_matches),
        high_count=sum(1 for m in sorted_matches if m.priority == "High"),
    )

    return [(m.email, m.priority) for m in sorted_matches[:limit]]


def _normalize_subject_cluster(subject: str | None) -> str:
    clean = _SUBJ_PREFIX_RE.sub("", (subject or "").strip().lower())
    clean = _SUBJ_DIGITS_RE.sub("#", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:80]


def deduplicate_automated_results(matches: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Keep all direct human emails first, cap repetitive automated clusters & promos, and preserve order."""
    if len(matches) <= limit:
        return list(matches)

    max_per_cluster = 2
    human_indexed: list[tuple[int, dict[str, Any]]] = []
    auto_capped_indexed: list[tuple[int, dict[str, Any]]] = []
    deferred_indexed: list[tuple[int, dict[str, Any]]] = []
    cluster_counts: dict[str, int] = {}

    for idx, item in enumerate(matches):
        labels_up = {str(lbl).upper() for lbl in (item.get("labels") or [])}
        s_email = item.get("sender_email") or item.get("sender_name") or ""
        is_promo = bool(labels_up & _BULK_CATEGORY_LABELS)
        is_auto = bool(item.get("is_automated")) or is_automated_sender(s_email)

        if is_promo:
            deferred_indexed.append((idx, item))
        elif not is_auto:
            human_indexed.append((idx, item))
        else:
            cluster = _normalize_subject_cluster(item.get("subject"))
            if cluster_counts.get(cluster, 0) < max_per_cluster:
                cluster_counts[cluster] = cluster_counts.get(cluster, 0) + 1
                auto_capped_indexed.append((idx, item))
            else:
                deferred_indexed.append((idx, item))

    chosen: list[tuple[int, dict[str, Any]]] = []
    chosen.extend(human_indexed[:limit])
    remaining = limit - len(chosen)
    if remaining > 0 and auto_capped_indexed:
        auto_cap = min(remaining, max(4, limit // 2))
        chosen.extend(auto_capped_indexed[:auto_cap])
        leftover_auto = auto_capped_indexed[auto_cap:]
        remaining = limit - len(chosen)
        if remaining > 0 and leftover_auto:
            chosen.extend(leftover_auto[:remaining])
    remaining = limit - len(chosen)
    if remaining > 0 and deferred_indexed:
        chosen.extend(deferred_indexed[:remaining])

    chosen.sort(key=lambda pair: pair[0])
    return [item for _, item in chosen]
