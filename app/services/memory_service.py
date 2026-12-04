"""Background Long-Term Memory Service using PostgreSQL and pgvector on Neon.tech.

Provides unified relational conversation history + semantic vector search
across sessions without hardcoded queries.
"""

from concurrent.futures import ThreadPoolExecutor
import re
from typing import Any

from app.core.config import settings
from app.core.database import (
    HAS_POSTGRES,
    ensure_hnsw_index,
    ensure_vector_dimension,
    pg_connection,
    psycopg2,  # re-exported for test patching compatibility
)
from app.core.embeddings import (
    EMBEDDING_DIM,
    EMBEDDING_MODEL,
    create_embedding_model,
    generate_single_embedding,
)
from app.core.logger import log_event, logger

from datetime import datetime, timezone

VALID_RULE_TYPES = frozenset({"exclude_sender", "exclude_keyword", "priority_override"})
VALID_PRIORITY_LEVELS = frozenset({"Critical", "High", "Medium", "Low"})
MAX_RULES_PER_USER = 25
MAX_PATTERN_LENGTH = 80
MAX_STYLE_LENGTH = 80
MAX_FOCUS_LENGTH = 300
MAX_VIP_LENGTH = 400
MAX_RUBRIC_LENGTH = 600
MAX_EXEMPLARS_PER_USER = 60
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f<>]+")

DEFAULT_GLOBAL_RUBRIC = (
    "Prioritize direct messages from real people I email or chat with, "
    "deadlines, interviews, financial/billing notices, and security alerts. "
    "Treat automated marketing, bulk promos, and social digests as low priority unless requested."
)


def sanitize_preference_text(value: str | None, max_len: int) -> str:
    """Strip control/markup characters and cap length for prompt-safe adaptive preferences."""
    if not value:
        return ""
    cleaned = _CONTROL_CHARS_RE.sub(" ", str(value))
    cleaned = cleaned.replace("[[", "").replace("]]", "")
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned[:max_len]


def parse_preference_tokens(value: str | None) -> list[str]:
    """Split comma/newline/semicolon preference strings into clean unique lowercase tokens."""
    if not value:
        return []
    seen: set[str] = set()
    tokens: list[str] = []
    for part in re.split(r"[,;\n]+", value):
        cleaned = sanitize_preference_text(part, MAX_PATTERN_LENGTH).strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            tokens.append(cleaned)
    return tokens


def _normalize_sender_key(sender_email: str | None) -> str:
    raw = (sender_email or "").strip().lower()
    if "<" in raw and ">" in raw:
        raw = raw.split("<", 1)[1].split(">", 1)[0].strip()
    return raw[:255]


class MemoryService:
    """Manages conversational memory, adaptive user profile/rules, sender affinity, and pgvector retrieval."""

    def __init__(self, database_url: str | None = None):
        self.database_url = database_url if database_url is not None else settings.database_url
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mem_worker")
        self._initialized = False
        self._client: Any = None
        if self.database_url and HAS_POSTGRES:
            self._ensure_schema()

    def is_available(self) -> bool:
        return bool(self.database_url and HAS_POSTGRES)

    def _get_embedding_model(self):
        if self._client is None:
            self._client = create_embedding_model()
        return self._client

    def _get_connection(self):
        return pg_connection(
            self.database_url,
            connect_fn=getattr(psycopg2, "connect", None) if psycopg2 is not None else None,
        )

    def _ensure_schema(self) -> None:
        """Create extension, tables, indexes, and migrate vector column dimension if needed."""
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
                    cur.execute(
                        f"""
                        CREATE TABLE IF NOT EXISTS chat_memories (
                            id BIGSERIAL PRIMARY KEY,
                            user_email VARCHAR(255) NOT NULL,
                            role VARCHAR(50) NOT NULL,
                            user_message TEXT,
                            agent_response TEXT,
                            summary TEXT,
                            embedding vector({EMBEDDING_DIM}),
                            created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                        );
                        CREATE INDEX IF NOT EXISTS idx_chat_memories_user_email ON chat_memories(user_email);
                        CREATE INDEX IF NOT EXISTS idx_chat_memories_created_at ON chat_memories(created_at DESC);

                        CREATE TABLE IF NOT EXISTS user_email_rules (
                            id BIGSERIAL PRIMARY KEY,
                            user_email VARCHAR(255) NOT NULL,
                            rule_type VARCHAR(50) NOT NULL,
                            target_pattern VARCHAR(255) NOT NULL,
                            priority_level VARCHAR(20) DEFAULT NULL,
                            created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                        );
                        CREATE INDEX IF NOT EXISTS idx_user_rules_email ON user_email_rules(user_email);

                        CREATE TABLE IF NOT EXISTS user_profiles (
                            user_email VARCHAR(255) PRIMARY KEY,
                            preferred_style VARCHAR(120) DEFAULT NULL,
                            focus_topics TEXT DEFAULT NULL,
                            vip_senders TEXT DEFAULT NULL,
                            importance_rubric TEXT DEFAULT NULL,
                            updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                        );
                        ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS vip_senders TEXT DEFAULT NULL;
                        ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS importance_rubric TEXT DEFAULT NULL;

                        CREATE TABLE IF NOT EXISTS user_sender_affinity (
                            user_email VARCHAR(255) NOT NULL,
                            sender_key VARCHAR(255) NOT NULL,
                            sender_email VARCHAR(255) NOT NULL,
                            display_name VARCHAR(255) DEFAULT NULL,
                            sent_count INTEGER NOT NULL DEFAULT 0,
                            chat_focus_count INTEGER NOT NULL DEFAULT 0,
                            skip_count INTEGER NOT NULL DEFAULT 0,
                            affinity_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                            last_interacted_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                            PRIMARY KEY (user_email, sender_key)
                        );
                        CREATE INDEX IF NOT EXISTS idx_user_sender_affinity_score
                            ON user_sender_affinity(user_email, affinity_score DESC);

                        CREATE TABLE IF NOT EXISTS user_importance_exemplars (
                            id BIGSERIAL PRIMARY KEY,
                            user_email VARCHAR(255) NOT NULL,
                            topic_summary TEXT NOT NULL,
                            embedding vector({EMBEDDING_DIM}),
                            created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                        );
                        CREATE INDEX IF NOT EXISTS idx_user_exemplars_user_email
                            ON user_importance_exemplars(user_email, created_at DESC);
                        """
                    )
                    previous_type = ensure_vector_dimension(cur, "chat_memories", EMBEDDING_DIM)
                    if previous_type:
                        log_event(
                            "memory.schema.migrated_embedding_dim",
                            from_type=previous_type,
                            to_dim=EMBEDDING_DIM,
                        )
                    ensure_vector_dimension(cur, "user_importance_exemplars", EMBEDDING_DIM)
                conn.commit()
                ensure_hnsw_index(conn, "chat_memories", "idx_chat_memories_embedding_hnsw")
                ensure_hnsw_index(conn, "user_importance_exemplars", "idx_user_exemplars_embedding_hnsw")
            self._initialized = True
            log_event("memory.schema.initialized", database="neon_pgvector", embedding_model=EMBEDDING_MODEL)
        except Exception as exc:
            logger.warning("Could not initialize memory schema in PostgreSQL: %s", exc)

    def get_user_profile(self, user_email: str) -> dict[str, str | None]:
        """Return bounded adaptive profile slots (style, focus topics, VIP senders, living Rubric)."""
        empty = {
            "preferred_style": None,
            "focus_topics": None,
            "vip_senders": None,
            "importance_rubric": None,
        }
        if not self.database_url or not HAS_POSTGRES or not user_email:
            return empty
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT preferred_style, focus_topics, vip_senders, importance_rubric
                        FROM user_profiles
                        WHERE user_email = %s;
                        """,
                        (user_email,),
                    )
                    row = cur.fetchone()
            if not row:
                return empty
            return {
                "preferred_style": sanitize_preference_text(row[0], MAX_STYLE_LENGTH) or None,
                "focus_topics": sanitize_preference_text(row[1], MAX_FOCUS_LENGTH) or None,
                "vip_senders": sanitize_preference_text(row[2], MAX_VIP_LENGTH) or None if len(row) > 2 else None,
                "importance_rubric": sanitize_preference_text(row[3], MAX_RUBRIC_LENGTH) or None if len(row) > 3 else None,
            }
        except Exception as exc:
            logger.debug("Could not fetch user profile: %s", exc)
            return empty

    def upsert_user_profile(
        self,
        user_email: str,
        *,
        preferred_style: str | None = None,
        focus_topics: str | None = None,
        vip_senders: str | None = None,
        importance_rubric: str | None = None,
        replace_empty: bool = False,
    ) -> bool:
        """Persist bounded user preference slots without modifying immutable core rules."""
        if not self.database_url or not HAS_POSTGRES or not user_email:
            return False
        clean_style = sanitize_preference_text(preferred_style, MAX_STYLE_LENGTH) or None if preferred_style is not None else None
        clean_focus = sanitize_preference_text(focus_topics, MAX_FOCUS_LENGTH) or None if focus_topics is not None else None
        clean_vip = sanitize_preference_text(vip_senders, MAX_VIP_LENGTH) or None if vip_senders is not None else None
        clean_rubric = sanitize_preference_text(importance_rubric, MAX_RUBRIC_LENGTH) or None if importance_rubric is not None else None
        if not replace_empty and all(v is None for v in (clean_style, clean_focus, clean_vip, clean_rubric)):
            return False
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    if replace_empty:
                        cur.execute(
                            """
                            INSERT INTO user_profiles (
                                user_email, preferred_style, focus_topics, vip_senders, importance_rubric, updated_at
                            )
                            VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                            ON CONFLICT (user_email) DO UPDATE SET
                                preferred_style = EXCLUDED.preferred_style,
                                focus_topics = EXCLUDED.focus_topics,
                                vip_senders = EXCLUDED.vip_senders,
                                importance_rubric = EXCLUDED.importance_rubric,
                                updated_at = CURRENT_TIMESTAMP;
                            """,
                            (user_email, clean_style, clean_focus, clean_vip, clean_rubric),
                        )
                    else:
                        cur.execute(
                            """
                            INSERT INTO user_profiles (
                                user_email, preferred_style, focus_topics, vip_senders, importance_rubric, updated_at
                            )
                            VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                            ON CONFLICT (user_email) DO UPDATE SET
                                preferred_style = COALESCE(EXCLUDED.preferred_style, user_profiles.preferred_style),
                                focus_topics = COALESCE(EXCLUDED.focus_topics, user_profiles.focus_topics),
                                vip_senders = COALESCE(EXCLUDED.vip_senders, user_profiles.vip_senders),
                                importance_rubric = COALESCE(EXCLUDED.importance_rubric, user_profiles.importance_rubric),
                                updated_at = CURRENT_TIMESTAMP;
                            """,
                            (user_email, clean_style, clean_focus, clean_vip, clean_rubric),
                        )
                conn.commit()
            log_event("memory.profile.updated", user_email=user_email)
            return True
        except Exception as exc:
            logger.warning("Failed to update user profile in PostgreSQL: %s", exc)
            return False

    def record_sender_interactions(
        self,
        user_email: str,
        events: list[dict[str, Any]],
    ) -> int:
        """Update per-sender affinity scores from Gmail Sent history, chat focus, and skipped noise."""
        if not self.database_url or not HAS_POSTGRES or not user_email or not events:
            return 0
        aggregated: dict[str, dict[str, Any]] = {}
        for ev in events:
            skey = _normalize_sender_key(ev.get("sender_email"))
            if not skey or skey == "unknown":
                continue
            entry = aggregated.setdefault(
                skey,
                {
                    "sender_email": skey,
                    "display_name": sanitize_preference_text(ev.get("display_name"), 120) or None,
                    "sent_delta": 0,
                    "chat_delta": 0,
                    "skip_delta": 0,
                },
            )
            entry["sent_delta"] += max(0, int(ev.get("sent_delta") or 0))
            entry["chat_delta"] += max(0, int(ev.get("chat_delta") or 0))
            entry["skip_delta"] += max(0, int(ev.get("skip_delta") or 0))
            if not entry["display_name"] and ev.get("display_name"):
                entry["display_name"] = sanitize_preference_text(ev.get("display_name"), 120) or None

        if not aggregated:
            return 0
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    for skey, entry in aggregated.items():
                        cur.execute(
                            """
                            INSERT INTO user_sender_affinity (
                                user_email, sender_key, sender_email, display_name,
                                sent_count, chat_focus_count, skip_count, affinity_score, last_interacted_at
                            )
                            VALUES (
                                %s, %s, %s, %s, %s, %s, %s,
                                LEAST(1.0, GREATEST(-1.0, LEAST(1.0, 0.28 * %s + 0.22 * %s) - LEAST(0.85, 0.08 * %s))),
                                CURRENT_TIMESTAMP
                            )
                            ON CONFLICT (user_email, sender_key) DO UPDATE SET
                                display_name = COALESCE(EXCLUDED.display_name, user_sender_affinity.display_name),
                                sent_count = user_sender_affinity.sent_count + EXCLUDED.sent_count,
                                chat_focus_count = user_sender_affinity.chat_focus_count + EXCLUDED.chat_focus_count,
                                skip_count = user_sender_affinity.skip_count + EXCLUDED.skip_count,
                                affinity_score = LEAST(
                                    1.0,
                                    GREATEST(
                                        -1.0,
                                        LEAST(
                                            1.0,
                                            0.28 * (user_sender_affinity.sent_count + EXCLUDED.sent_count)
                                            + 0.22 * (user_sender_affinity.chat_focus_count + EXCLUDED.chat_focus_count)
                                        ) - LEAST(0.85, 0.08 * (user_sender_affinity.skip_count + EXCLUDED.skip_count))
                                    )
                                ),
                                last_interacted_at = CURRENT_TIMESTAMP;
                            """,
                            (
                                user_email,
                                skey,
                                entry["sender_email"],
                                entry["display_name"],
                                entry["sent_delta"],
                                entry["chat_delta"],
                                entry["skip_delta"],
                                entry["sent_delta"],
                                entry["chat_delta"],
                                entry["skip_delta"],
                            ),
                        )
                conn.commit()
            return len(aggregated)
        except Exception as exc:
            logger.debug("Could not update sender affinity: %s", exc)
            return 0

    def record_sender_interactions_async(self, user_email: str, events: list[dict[str, Any]]) -> None:
        if not self.database_url or not HAS_POSTGRES or not user_email or not events:
            return
        self._executor.submit(self.record_sender_interactions, user_email, events)

    def get_sender_affinity_map(self, user_email: str) -> dict[str, float]:
        """Return sender_email -> affinity_score (-1.0..+1.0) map for ranking and ingest gating."""
        if not self.database_url or not HAS_POSTGRES or not user_email:
            return {}
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT sender_key, affinity_score
                        FROM user_sender_affinity
                        WHERE user_email = %s;
                        """,
                        (user_email,),
                    )
                    rows = cur.fetchall()
            return {str(r[0]).lower(): float(r[1]) for r in rows if r and r[0]}
        except Exception as exc:
            logger.debug("Could not fetch sender affinity map: %s", exc)
            return {}

    def get_top_engaged_senders(self, user_email: str, limit: int = 10) -> list[dict[str, Any]]:
        """Return top senders learned from Gmail replies and chat follow-ups."""
        if not self.database_url or not HAS_POSTGRES or not user_email:
            return []
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT sender_email, display_name, sent_count, chat_focus_count, skip_count, affinity_score
                        FROM user_sender_affinity
                        WHERE user_email = %s AND affinity_score > 0.05
                        ORDER BY affinity_score DESC, (sent_count + chat_focus_count) DESC
                        LIMIT %s;
                        """,
                        (user_email, limit),
                    )
                    rows = cur.fetchall()
            return [
                {
                    "sender_email": r[0],
                    "display_name": r[1],
                    "sent_count": int(r[2] or 0),
                    "chat_focus_count": int(r[3] or 0),
                    "skip_count": int(r[4] or 0),
                    "affinity_score": round(float(r[5] or 0.0), 3),
                }
                for r in rows
            ]
        except Exception as exc:
            logger.debug("Could not fetch top engaged senders: %s", exc)
            return []

    def record_importance_exemplar(self, user_email: str, topic_summary: str) -> bool:
        """Persist a compact semantic topic exemplar from engaged chat emails."""
        clean_text = sanitize_preference_text(topic_summary, 320)
        if not self.database_url or not HAS_POSTGRES or not user_email or len(clean_text) < 8:
            return False
        embedding = self.generate_embedding(clean_text, is_query=False)
        if not embedding:
            return False
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        DELETE FROM user_importance_exemplars
                        WHERE id IN (
                            SELECT id FROM user_importance_exemplars
                            WHERE user_email = %s
                            ORDER BY created_at DESC
                            OFFSET %s
                        );
                        """,
                        (user_email, MAX_EXEMPLARS_PER_USER - 1),
                    )
                    cur.execute(
                        """
                        INSERT INTO user_importance_exemplars (user_email, topic_summary, embedding)
                        VALUES (%s, %s, %s);
                        """,
                        (user_email, clean_text, embedding),
                    )
                conn.commit()
            return True
        except Exception as exc:
            logger.debug("Could not save importance exemplar: %s", exc)
            return False

    def record_importance_exemplar_async(self, user_email: str, topic_summary: str) -> None:
        if not self.database_url or not HAS_POSTGRES or not user_email or not topic_summary:
            return
        self._executor.submit(self.record_importance_exemplar, user_email, topic_summary)

    def get_topic_similarity_scores(self, user_email: str, texts: list[str]) -> list[float]:
        """Compute max cosine similarity of each candidate text to user's engaged topic exemplars."""
        if not self.database_url or not HAS_POSTGRES or not user_email or not texts:
            return [0.0 for _ in texts]
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT EXISTS(
                            SELECT 1 FROM user_importance_exemplars
                            WHERE user_email = %s AND embedding IS NOT NULL
                        );
                        """,
                        (user_email,),
                    )
                    row = cur.fetchone()
                    if not row or not row[0]:
                        return [0.0 for _ in texts]

                    scores: list[float] = []
                    for txt in texts:
                        vec = self.generate_embedding(txt[:600], is_query=True) if txt and txt.strip() else None
                        if not vec:
                            scores.append(0.0)
                            continue
                        cur.execute(
                            """
                            SELECT COALESCE(MAX(1 - (embedding <=> %s::vector)), 0.0)
                            FROM user_importance_exemplars
                            WHERE user_email = %s AND embedding IS NOT NULL;
                            """,
                            (vec, user_email),
                        )
                        sim_row = cur.fetchone()
                        scores.append(float(sim_row[0] or 0.0) if sim_row else 0.0)
                    return scores
        except Exception as exc:
            logger.debug("Could not score topic exemplars: %s", exc)
            return [0.0 for _ in texts]

    def get_user_rules(self, user_email: str) -> list[dict[str, Any]]:
        """Retrieve dynamic custom email rules for a specific user from PostgreSQL."""
        if not self.database_url or not HAS_POSTGRES or not user_email:
            return []
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT rule_type, target_pattern, priority_level
                        FROM user_email_rules
                        WHERE user_email = %s
                        ORDER BY id ASC;
                        """,
                        (user_email,),
                    )
                    rows = cur.fetchall()
            return [
                {"rule_type": r[0], "target_pattern": r[1], "priority_level": r[2]}
                for r in rows
            ]
        except Exception as exc:
            logger.debug("Could not fetch user rules: %s", exc)
            return []

    def save_user_rule(
        self,
        user_email: str,
        rule_type: str,
        target_pattern: str,
        priority_level: str | None = None,
    ) -> bool:
        """Add or update a bounded, validated adaptive email rule for a user."""
        if not self.database_url or not HAS_POSTGRES or not user_email or not target_pattern:
            return False
        if rule_type not in VALID_RULE_TYPES:
            return False
        if priority_level is not None and priority_level not in VALID_PRIORITY_LEVELS:
            return False
        clean_target = sanitize_preference_text(target_pattern, MAX_PATTERN_LENGTH).lower()
        if not clean_target:
            return False
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        DELETE FROM user_email_rules
                        WHERE user_email = %s AND rule_type = %s AND LOWER(target_pattern) = %s;
                        """,
                        (user_email, rule_type, clean_target),
                    )
                    cur.execute(
                        """
                        DELETE FROM user_email_rules
                        WHERE id IN (
                            SELECT id FROM user_email_rules
                            WHERE user_email = %s
                            ORDER BY id DESC
                            OFFSET %s
                        );
                        """,
                        (user_email, MAX_RULES_PER_USER - 1),
                    )
                    cur.execute(
                        """
                        INSERT INTO user_email_rules (user_email, rule_type, target_pattern, priority_level)
                        VALUES (%s, %s, %s, %s);
                        """,
                        (user_email, rule_type, clean_target, priority_level),
                    )
                conn.commit()
            log_event("memory.rule.saved", user_email=user_email, rule_type=rule_type, target=clean_target)
            return True
        except Exception as exc:
            logger.warning("Failed to save user rule in PostgreSQL: %s", exc)
            return False

    def delete_user_rule(
        self,
        user_email: str,
        *,
        rule_type: str | None = None,
        target_pattern: str | None = None,
    ) -> int:
        """Delete a matching adaptive email rule for a user."""
        if not self.database_url or not HAS_POSTGRES or not user_email or not target_pattern:
            return 0
        clean_target = sanitize_preference_text(target_pattern, MAX_PATTERN_LENGTH).lower()
        if not clean_target:
            return 0
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    if rule_type:
                        cur.execute(
                            """
                            DELETE FROM user_email_rules
                            WHERE user_email = %s AND rule_type = %s AND LOWER(target_pattern) = %s;
                            """,
                            (user_email, rule_type, clean_target),
                        )
                    else:
                        cur.execute(
                            """
                            DELETE FROM user_email_rules
                            WHERE user_email = %s AND LOWER(target_pattern) = %s;
                            """,
                            (user_email, clean_target),
                        )
                    deleted = int(cur.rowcount or 0)
                conn.commit()
            log_event("memory.rule.deleted", user_email=user_email, target=clean_target, deleted=deleted)
            return deleted
        except Exception as exc:
            logger.warning("Failed to delete user rule in PostgreSQL: %s", exc)
            return 0

    def clear_user_rules(self, user_email: str) -> int:
        """Remove all adaptive email rules and profile preferences for a user."""
        if not self.database_url or not HAS_POSTGRES or not user_email:
            return 0
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM user_email_rules WHERE user_email = %s;", (user_email,))
                    deleted = int(cur.rowcount or 0)
                    cur.execute("DELETE FROM user_profiles WHERE user_email = %s;", (user_email,))
                conn.commit()
            log_event("memory.rules.cleared", user_email=user_email, deleted_count=deleted)
            return deleted
        except Exception as exc:
            logger.warning("Failed to clear user rules for %s: %s", user_email, exc)
            return 0

    def generate_embedding(self, text: str, *, is_query: bool = False) -> list[float] | None:
        """Generate a 384-dimensional local embedding vector using FastEmbed (BAAI/bge-small-en-v1.5)."""
        return generate_single_embedding(
            text,
            client=self._get_embedding_model(),
            is_query=is_query,
        )

    def record_turn_async(
        self,
        user_email: str,
        user_message: str,
        agent_response: str,
        summary: str | None = None,
    ) -> None:
        """Enqueue background insertion of conversation turn so user response is instantaneous."""
        if not self.database_url or not HAS_POSTGRES:
            return
        self._executor.submit(
            self.record_turn,
            user_email=user_email,
            user_message=user_message,
            agent_response=agent_response,
            summary=summary,
        )

    def record_turn(
        self,
        user_email: str,
        user_message: str,
        agent_response: str,
        summary: str | None = None,
    ) -> bool:
        """Persist a conversation turn and its semantic embedding."""
        if not self.database_url or not HAS_POSTGRES:
            return False
        clean_user_msg = (user_message or "").strip()
        clean_agent_resp = (agent_response or "").strip()
        if not clean_user_msg or not clean_agent_resp:
            return False

        # Build text to embed: combination of user intent and agent outcome
        content_to_embed = f"User asked: {clean_user_msg}\nAssistant response: {clean_agent_resp[:500]}"
        embedding = self.generate_embedding(content_to_embed, is_query=False)

        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO chat_memories
                        (user_email, role, user_message, agent_response, summary, embedding)
                        VALUES (%s, %s, %s, %s, %s, %s);
                        """,
                        (
                            user_email,
                            "turn",
                            clean_user_msg,
                            clean_agent_resp,
                            summary,
                            embedding,
                        ),
                    )
                conn.commit()
            log_event("memory.turn.recorded", user_email=user_email, has_vector=bool(embedding))
            return True
        except Exception as exc:
            logger.warning("Failed to record conversation memory in PostgreSQL: %s", exc)
            return False

    def retrieve_relevant_memories(
        self,
        user_email: str,
        query: str,
        limit: int = 3,
        min_similarity: float = 0.55,
    ) -> list[dict[str, Any]]:
        """Find past memories semantically relevant to the current user query."""
        if not self.database_url or not HAS_POSTGRES or not query or not query.strip():
            return []

        query_vec = self.generate_embedding(query.strip(), is_query=True)
        if not query_vec:
            return []

        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT user_message, agent_response, summary,
                               1 - (embedding <=> %s::vector) AS similarity
                        FROM chat_memories
                        WHERE user_email = %s AND embedding IS NOT NULL
                        ORDER BY embedding <=> %s::vector ASC
                        LIMIT %s;
                        """,
                        (query_vec, user_email, query_vec, limit),
                    )
                    rows = cur.fetchall()

            memories = []
            for row in rows:
                u_msg, a_resp, summ, sim = row
                if sim >= min_similarity:
                    memories.append({
                        "user_message": u_msg,
                        "agent_response": a_resp,
                        "summary": summ,
                        "similarity": float(sim),
                    })
            if memories:
                log_event("memory.retrieved", user_email=user_email, count=len(memories))
            return memories
        except Exception as exc:
            logger.warning("Failed to retrieve memories from PostgreSQL: %s", exc)
            return []

    def clear_memories(self, user_email: str) -> int:
        """Clear long-term memory for a specific user."""
        if not self.database_url or not HAS_POSTGRES:
            return 0
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM chat_memories WHERE user_email = %s;", (user_email,))
                    deleted = cur.rowcount
                conn.commit()
            log_event("memory.cleared", user_email=user_email, deleted_count=deleted)
            return deleted
        except Exception as exc:
            logger.warning("Failed to clear memories for %s: %s", user_email, exc)
            return 0


# Default singleton instance
memory_service = MemoryService()
