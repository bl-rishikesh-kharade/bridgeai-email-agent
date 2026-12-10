"""Universal, local 4-stage email summarizer without external API calls or LLM tokens."""

import html
import math
import re
from collections import Counter
from typing import Any

from app.core.logger import logger

# Stage 1: Universal Greetings, Signatures & Boilerplate
GREETING_REGEX = re.compile(
    r"^(?:dear\s+[^,\n]+|hello\s*[^,\n]*|hi\s*[^,\n]*|hey\s*[^,\n]*|greetings|good\s+(?:morning|afternoon|evening))[,\s]*",
    re.IGNORECASE,
)
SIGNATURE_REGEX = re.compile(
    r"^(?:best\s+regards|warm\s+regards|thanks\s*(?:&|and)?\s*regards|regards|thank\s+you|thanks|sincerely|cheers|sent\s+from\s+my|get\s+outlook|yours\s+truly)\b",
    re.IGNORECASE,
)
BOILERPLATE_REGEX = re.compile(
    r"^(?:this\s+email|caution:|disclaimer:|view\s+(?:in|this|page)|click\s+here|unsubscribe|copyright|\*+)\b",
    re.IGNORECASE,
)
URL_REGEX = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
EMAIL_HEADER_REGEX = re.compile(r"^(?:from|to|subject|date|sent|cc|bcc):\s*.*$", re.IGNORECASE)

# Stage 2: Generic Automated Notification Lead-ins across all platforms (Jira, GitHub, ERP, Workday, Schools, etc.)
GENERIC_NOTIFICATION_PREFIX_REGEX = re.compile(
    r"^(?:[A-Za-z0-9\s&.,'-]+?\s+)?\b(?:NEW\s+CIRCULAR|CIRCULAR|ANNOUNCEMENT|NOTIFICATION|ALERT|NOTICE|UPDATE|NEWSLETTER|BULLETIN)\b[:\s-]*",
    re.IGNORECASE,
)
GENERIC_WRAPPER_SENTENCE_REGEX = re.compile(
    r"^A\s+new\s+(?:circular|notice|announcement|ticket|issue|update|message|task)\s+(?:with\s+title|regarding|about|has\s+been)\s+",
    re.IGNORECASE,
)
GENERIC_PASSIVE_TAIL_REGEX = re.compile(
    r"\s+has\s+been\s+(?:shared\s+with\s+you|shared|published|posted|assigned\s+to\s+you|issued|created|released)(?:\s+(?:on|through)\s+[^.]+)?(?:[.\s]*)$",
    re.IGNORECASE,
)

# Common English stop words for local LexRank scoring
STOP_WORDS = {
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are",
    "as", "at", "be", "because", "been", "before", "being", "below", "between", "both", "but", "by",
    "can", "did", "do", "does", "doing", "don", "down", "during", "each", "few", "for", "from",
    "further", "had", "has", "have", "having", "he", "her", "here", "hers", "herself", "him", "himself",
    "his", "how", "i", "if", "in", "into", "is", "it", "its", "itself", "just", "me", "more", "most",
    "my", "myself", "no", "nor", "not", "now", "of", "off", "on", "once", "only", "or", "other", "our",
    "ours", "ourselves", "out", "over", "own", "s", "same", "she", "should", "so", "some", "such",
    "t", "than", "that", "the", "their", "theirs", "them", "themselves", "then", "there", "these",
    "they", "this", "those", "through", "to", "too", "under", "until", "up", "very", "was", "we",
    "were", "what", "when", "where", "which", "while", "who", "whom", "why", "will", "with", "you", "your",
}


_WORD_TOKEN_RE = re.compile(r"\b[a-zA-Z0-9]{2,}\b")
_MEET_RE = re.compile(r"https?://meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})\b", re.IGNORECASE)
_TEL_MEET_RE = re.compile(r"https?://tel\.meet/([a-z0-9_-]+)", re.IGNORECASE)
_MEET_CODE_RE = re.compile(r"^[a-z]{3}-[a-z]{4}-[a-z]{3}$", re.IGNORECASE)
_ZOOM_RE = re.compile(r"https?://(?:[a-zA-Z0-9-]+\.)?zoom\.us/(?:j|my)/[a-zA-Z0-9?=&%_.-]+", re.IGNORECASE)
_TEAMS_RE = re.compile(r"https?://(?:teams\.microsoft\.com/l/meetup-join|teams\.live\.com/meet)/[^\s\"'<>]+", re.IGNORECASE)
_WEBEX_RE = re.compile(r"https?://[a-zA-Z0-9-]+\.webex\.com/(?:meet|join)/[^\s\"'<>]+", re.IGNORECASE)

_STYLE_SCRIPT_RE = re.compile(r"(?is)<(style|script|head)[^>]*>.*?</\1>")
_HTML_COMMENT_RE = re.compile(r"(?s)<!--.*?-->")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CSS_BLOCK_RE = re.compile(r"(?s)[^{};<>\n]*\{[^}]*\}")
_CSS_DECL_RE = re.compile(
    r"(?i)\b(?:display|font-family|font-size|font-weight|color|background(?:-color)?|"
    r"margin(?:-[a-z]+)?|padding(?:-[a-z]+)?|border(?:-[a-z]+)?|width|height|"
    r"line-height|text-align|list-style-type|vertical-align)\s*:\s*[^;:<\n]+;"
)
_CSS_SELECTOR_RE = re.compile(
    r"(?:^|\s)(?:[.#][a-zA-Z0-9_-]+|\b(?:div|span|p|a|hr|br|td|tr|th|table|tbody|body|img|ul|ol|li|h[1-6])\.[a-zA-Z0-9_-]+)(?=\s|$)"
)
_BROKEN_URL_RE = re.compile(r"https?://\s+/\S*")
_MEET_LINE_RE = re.compile(r"(?i)join\s+with\s+google\s+meet(?:\s*https?://\S*)?")
_CALENDAR_INVITE_RE = re.compile(r"(?i)//\s*invitation\s+from\s+google\s+calendar:\s*https?://\S*")
_ABBREV_DOT_RE = re.compile(r"\b(Sem|Dr|Prof|Mr|Ms|Mrs|St|approx|dept|e\.g|i\.e)\.\s+", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_MARKDOWN_CHAR_RE = re.compile(r"[*_~`]")
_WITH_TITLE_PREFIX_RE = re.compile(r"^(?:A\s+new\s+(?:circular|notice|announcement|ticket|issue|update|message|task)\s+)?with\s+title\s+", re.IGNORECASE)
_LEADING_TITLE_RE = re.compile(r"^with\s+title\s+", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_MULTI_DOT_RE = re.compile(r"\.{2,}")


def _tokenize_words(text: str) -> list[str]:
    """Tokenize lowercase alphanumeric words filtering out stop words."""
    return [w for w in _WORD_TOKEN_RE.findall(text.lower()) if w not in STOP_WORDS]


def extract_meeting_url(text: str | None) -> str | None:
    """Extract direct video meeting URL (Google Meet, Zoom, Teams, Webex) from text."""
    if not text:
        return None

    meet_match = _MEET_RE.search(text)
    if meet_match:
        return f"https://meet.google.com/{meet_match.group(1).lower()}"

    tel_meet = _TEL_MEET_RE.search(text)
    if tel_meet:
        code = tel_meet.group(1).split("?")[0]
        if _MEET_CODE_RE.match(code):
            return f"https://meet.google.com/{code.lower()}"
        return f"https://tel.meet/{code}"

    for pattern in (_ZOOM_RE, _TEAMS_RE, _WEBEX_RE):
        match = pattern.search(text)
        if match:
            return match.group(0).rstrip(".,)>\"'")

    return None


def _clean_body_text(body: str | None) -> list[str]:
    """Stage 1: Strip HTML, styling, greetings, signatures and join paragraph flow cleanly."""
    if not body:
        return []

    if len(body) > 65536:
        body = body[:65536]

    text = _STYLE_SCRIPT_RE.sub(" ", body)
    text = _HTML_COMMENT_RE.sub(" ", text)
    text = _HTML_TAG_RE.sub("\n", text)
    text = html.unescape(text)
    text = _CSS_BLOCK_RE.sub(" ", text)
    text = _CSS_DECL_RE.sub(" ", text)
    text = _CSS_SELECTOR_RE.sub(" ", text)
    text = _BROKEN_URL_RE.sub(" ", text)
    text = _MEET_LINE_RE.sub("Join via Google Meet.", text)
    text = URL_REGEX.sub("", text)

    lines = [line.strip() for line in text.splitlines()]
    paragraphs: list[str] = []
    current_para: list[str] = []

    for line in lines:
        if not line:
            if current_para:
                paragraphs.append(" ".join(current_para))
                current_para = []
            continue
        if EMAIL_HEADER_REGEX.match(line):
            continue
        cleaned_line = GREETING_REGEX.sub("", line).strip()
        if not cleaned_line:
            continue
        if SIGNATURE_REGEX.match(cleaned_line) or BOILERPLATE_REGEX.match(cleaned_line):
            break
        current_para.append(cleaned_line)

    if current_para:
        paragraphs.append(" ".join(current_para))

    sentences: list[str] = []
    for para in paragraphs:
        para = _CALENDAR_INVITE_RE.sub("Invitation received from Google Calendar.", para)
        para = _ABBREV_DOT_RE.sub(r"\1_DOT_ ", para)
        for s in _SENTENCE_SPLIT_RE.split(para):
            s_clean = _MARKDOWN_CHAR_RE.sub("", s.replace("_DOT_", ".").strip())
            if len(s_clean.split()) < 4:
                continue
            if SIGNATURE_REGEX.match(s_clean) or BOILERPLATE_REGEX.match(s_clean):
                break
            sentences.append(s_clean)

    return sentences


def _clean_notification_wrapper(sentence: str) -> str:
    """Stage 2: Universal domain-agnostic automated wrapper removal."""
    s = GENERIC_NOTIFICATION_PREFIX_REGEX.sub("", sentence.strip()).strip()
    s = _WITH_TITLE_PREFIX_RE.sub("", s).strip()
    if GENERIC_WRAPPER_SENTENCE_REGEX.match(s):
        s_unwrapped = _LEADING_TITLE_RE.sub("", GENERIC_WRAPPER_SENTENCE_REGEX.sub("", s).strip()).strip()
        if len(s_unwrapped.split()) >= 3:
            s = s_unwrapped

    if "invitation from google calendar" in s.lower():
        s = "Google Calendar event invitation received."

    s = _WHITESPACE_RE.sub(" ", s).strip()
    return _MULTI_DOT_RE.sub(".", s)


def _rank_sentences_lexrank(sentences: list[str]) -> str:
    """Stage 3: Pure Python LexRank centrality scoring."""
    if not sentences:
        return ""
    if len(sentences) == 1:
        return sentences[0]

    tf_vectors = [Counter(_tokenize_words(s)) for s in sentences]
    norms = [math.sqrt(sum(c * c for c in vec.values())) for vec in tf_vectors]
    if not any(norms):
        return sentences[0]

    n = len(sentences)
    similarity_scores = [0.0] * n
    for i in range(n):
        if norms[i] == 0:
            continue
        vec_i = tf_vectors[i]
        for j in range(i + 1, n):
            if norms[j] == 0:
                continue
            vec_j = tf_vectors[j]
            dot = sum(vec_i[w] * vec_j[w] for w in vec_i if w in vec_j)
            sim = dot / (norms[i] * norms[j])
            similarity_scores[i] += sim
            similarity_scores[j] += sim

    best_idx = max(
        range(n),
        key=lambda idx: similarity_scores[idx] / (1.0 + 0.1 * idx),
    )
    return sentences[best_idx]


def extract_clean_summary(body: str | None, max_length: int = 250) -> str:
    """Stage 4: Complete-thought formatter returning a polished grammatical sentence without truncation."""
    raw_sentences = _clean_body_text(body)
    if not raw_sentences:
        return ""

    cleaned_sentences = [_clean_notification_wrapper(s) for s in raw_sentences]
    cleaned_sentences = [s for s in cleaned_sentences if len(s.split()) >= 4] or raw_sentences

    selected = _rank_sentences_lexrank(cleaned_sentences).strip()
    if selected and not selected.endswith((".", "!", "?")):
        selected += "."

    if len(selected) <= max_length:
        return selected

    first_period = selected.find(". ")
    if 40 <= first_period <= max_length:
        return selected[: first_period + 1]

    truncated = selected[:max_length].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{truncated}."


def batch_summarize_emails(emails: list[Any]) -> dict[str, str]:
    """Pure local 100% offline batch summarizer. No API calls or token usage."""
    if not emails:
        return {}
    summaries = {}
    for email in emails:
        try:
            summaries[email.id] = extract_clean_summary(email.body)
        except Exception as exc:
            logger.warning("Local summarization failed for email %s: %s", getattr(email, "id", "unknown"), exc)
            summaries[email.id] = getattr(email, "subject", "") or ""
    return summaries
