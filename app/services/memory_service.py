"""Background Long-Term Memory Service using PostgreSQL and pgvector on Neon.tech.

Provides unified relational conversation history + semantic vector search
across sessions without hardcoded queries.
"""

from concurrent.futures import ThreadPoolExecutor
import json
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

MAX_EXEMPLARS_PER_USER = 60
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f<>]+")

DEFAULT_GLOBAL_RUBRIC = (
    "Prioritize direct messages from real people I email or chat with, "
    "deadlines, interviews, financial/billing notices, and security alerts. "
    "Treat automated marketing, bulk promos, and social digests as low priority unless requested."
)


def sanitize_preference_text(value: str | None, max_len: int) -> str:
    """Strip control/markup characters and cap length for prompt-safe adaptive memory."""
    if not value:
        return ""
    cleaned = _CONTROL_CHARS_RE.sub(" ", str(value))
    cleaned = cleaned.replace("[[", "").replace("]]", "")
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned[:max_len]


def _normalize_sender_key(sender_email: str | None) -> str:
    raw = (sender_email or "").strip().lower()
    if "<" in raw and ">" in raw:
        raw = raw.split("<", 1)[1].split(">", 1)[0].strip()
    return raw[:255]


class MemoryService:
    """Manages conversational memory, active thread state, cache memory, and pgvector retrieval."""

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

                        CREATE TABLE IF NOT EXISTS conversations (
                            conversation_id VARCHAR(128) PRIMARY KEY,
                            user_email VARCHAR(255) NOT NULL,
                            title VARCHAR(255),
                            active_state JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                            created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                            updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                        );
                        CREATE INDEX IF NOT EXISTS idx_conversations_user_updated
                            ON conversations(user_email, updated_at DESC);

                        CREATE TABLE IF NOT EXISTS conversation_messages (
                            id BIGSERIAL PRIMARY KEY,
                            conversation_id VARCHAR(128) NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                            user_email VARCHAR(255) NOT NULL,
                            role VARCHAR(20) NOT NULL,
                            content TEXT NOT NULL,
                            metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                            created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                        );
                        CREATE INDEX IF NOT EXISTS idx_conversation_messages_conv_id
                            ON conversation_messages(conversation_id, id ASC);

                        CREATE TABLE IF NOT EXISTS response_cache (
                            cache_key VARCHAR(255) PRIMARY KEY,
                            user_email VARCHAR(255) NOT NULL,
                            cache_kind VARCHAR(50) NOT NULL DEFAULT 'knowledge_digest',
                            mailbox_version VARCHAR(128),
                            payload JSONB NOT NULL,
                            created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                            expires_at TIMESTAMP WITH TIME ZONE NOT NULL
                        );
                        CREATE INDEX IF NOT EXISTS idx_response_cache_user_kind
                            ON response_cache(user_email, cache_kind);
                        CREATE INDEX IF NOT EXISTS idx_response_cache_expires
                            ON response_cache(expires_at);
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
        """Compute max cosine similarity of each candidate text to user's engaged topic exemplars in 1 DB query."""
        if not self.database_url or not HAS_POSTGRES or not user_email or not texts:
            return [0.0 for _ in texts]
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT embedding::text
                        FROM user_importance_exemplars
                        WHERE user_email = %s AND embedding IS NOT NULL
                        ORDER BY created_at DESC
                        LIMIT %s;
                        """,
                        (user_email, MAX_EXEMPLARS_PER_USER),
                    )
                    exemplar_rows = cur.fetchall()
            if not exemplar_rows:
                return [0.0 for _ in texts]

            exemplar_vecs: list[list[float]] = []
            for row in exemplar_rows:
                raw = row[0] if row else None
                if isinstance(raw, (list, tuple)):
                    exemplar_vecs.append([float(x) for x in raw])
                elif isinstance(raw, str) and raw.startswith("["):
                    exemplar_vecs.append([float(x) for x in raw.strip("[]").split(",") if x.strip()])
            if not exemplar_vecs:
                return [0.0 for _ in texts]

            from app.core.embeddings import generate_embeddings_batch as _batch_embed

            query_vecs = _batch_embed(
                [t[:600] if t else "" for t in texts],
                client=self._get_embedding_model(),
                is_query=True,
            )

            def _norm(v: list[float]) -> float:
                return sum(x * x for x in v) ** 0.5 or 1.0

            ex_norms = [_norm(ev) for ev in exemplar_vecs]
            scores: list[float] = []
            for qv in query_vecs:
                if not qv:
                    scores.append(0.0)
                    continue
                qn = _norm(qv)
                best = 0.0
                for ev, en in zip(exemplar_vecs, ex_norms):
                    if len(ev) != len(qv):
                        continue
                    sim = sum(a * b for a, b in zip(qv, ev)) / (qn * en)
                    if sim > best:
                        best = sim
                scores.append(best)
            return scores
        except Exception as exc:
            logger.debug("Could not score topic exemplars: %s", exc)
            return [0.0 for _ in texts]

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

    @staticmethod
    def _decode_json(value: Any, default: Any) -> Any:
        if value is None:
            return default
        if isinstance(value, (dict, list)):
            return value
        try:
            return json.loads(value)
        except Exception:
            return default

    def get_conversation_context(
        self,
        user_email: str,
        conversation_id: str | None,
        *,
        limit: int = 16,
    ) -> dict[str, Any]:
        """Fetch recent turns and sticky active_state for a conversation from Postgres."""
        if not self.database_url or not HAS_POSTGRES or not user_email or not conversation_id:
            return {"messages": [], "active_state": {}}
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT active_state
                        FROM conversations
                        WHERE conversation_id = %s AND user_email = %s;
                        """,
                        (conversation_id, user_email),
                    )
                    conv_row = cur.fetchone()
                    active_state = self._decode_json(conv_row[0], {}) if conv_row else {}

                    cur.execute(
                        """
                        SELECT role, content, metadata, created_at
                        FROM conversation_messages
                        WHERE conversation_id = %s AND user_email = %s
                        ORDER BY id DESC
                        LIMIT %s;
                        """,
                        (conversation_id, user_email, max(1, limit)),
                    )
                    rows = cur.fetchall()

            messages = []
            for role, content, meta_raw, created_at in reversed(rows):
                messages.append({
                    "role": role,
                    "text": content,
                    "metadata": self._decode_json(meta_raw, {}),
                    "created_at": created_at.isoformat() if created_at else None,
                })
            return {"messages": messages, "active_state": active_state}
        except Exception as exc:
            logger.debug("Could not load conversation context for %s: %s", conversation_id, exc)
            return {"messages": [], "active_state": {}}

    def get_conversation_history_for_ui(
        self,
        user_email: str,
        conversation_id: str | None,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Load full ordered UI messages from Postgres for reload/Ctrl+R restoration."""
        if not self.database_url or not HAS_POSTGRES or not user_email or not conversation_id:
            return []
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, role, content, metadata, created_at
                        FROM conversation_messages
                        WHERE conversation_id = %s AND user_email = %s
                        ORDER BY id ASC
                        LIMIT %s;
                        """,
                        (conversation_id, user_email, max(1, limit)),
                    )
                    rows = cur.fetchall()
            ui_messages: list[dict[str, Any]] = []
            for msg_id, role, content, meta_raw, created_at in rows:
                meta = self._decode_json(meta_raw, {})
                ui_messages.append({
                    "id": f"pg-{msg_id}",
                    "role": role,
                    "text": content,
                    "created_at": created_at.isoformat() if created_at else None,
                    "email_options": meta.get("email_options") or [],
                    "suggested_choices": meta.get("suggested_choices") or [],
                    "referenced_email_ids": meta.get("referenced_email_ids") or [],
                })
            return ui_messages
        except Exception as exc:
            logger.debug("Could not load UI conversation history for %s: %s", conversation_id, exc)
            return []

    def append_conversation_turn(
        self,
        user_email: str,
        conversation_id: str | None,
        user_message: str,
        assistant_message: str,
        *,
        assistant_metadata: dict[str, Any] | None = None,
        active_state: dict[str, Any] | None = None,
    ) -> bool:
        """Persist user & assistant turns plus sticky conversation active_state in Postgres."""
        clean_user = (user_message or "").strip()
        clean_assistant = (assistant_message or "").strip()
        if (
            not self.database_url
            or not HAS_POSTGRES
            or not user_email
            or not conversation_id
            or not clean_user
            or not clean_assistant
        ):
            return False

        title = clean_user[:80]
        state_json = json.dumps(active_state or {}, default=str)
        meta_json = json.dumps(assistant_metadata or {}, default=str)
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO conversations (conversation_id, user_email, title, active_state, updated_at)
                        VALUES (%s, %s, %s, %s::jsonb, CURRENT_TIMESTAMP)
                        ON CONFLICT (conversation_id) DO UPDATE SET
                            active_state = COALESCE(%s::jsonb, conversations.active_state),
                            updated_at = CURRENT_TIMESTAMP
                        WHERE conversations.user_email = EXCLUDED.user_email;
                        """,
                        (conversation_id, user_email, title, state_json, state_json),
                    )
                    cur.execute(
                        """
                        INSERT INTO conversation_messages (conversation_id, user_email, role, content, metadata)
                        VALUES (%s, %s, 'user', %s, '{}'::jsonb);
                        """,
                        (conversation_id, user_email, clean_user),
                    )
                    cur.execute(
                        """
                        INSERT INTO conversation_messages (conversation_id, user_email, role, content, metadata)
                        VALUES (%s, %s, 'assistant', %s, %s::jsonb);
                        """,
                        (conversation_id, user_email, clean_assistant, meta_json),
                    )
                conn.commit()
            return True
        except Exception as exc:
            logger.warning("Failed to append conversation turn in Postgres: %s", exc)
            return False

    def get_cached_response(
        self,
        user_email: str,
        cache_key: str,
        *,
        mailbox_version: str | None = None,
    ) -> dict[str, Any] | None:
        """Return non-expired cached response payload from Postgres if mailbox_version matches."""
        if not self.database_url or not HAS_POSTGRES or not user_email or not cache_key:
            return None
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT mailbox_version, payload
                        FROM response_cache
                        WHERE cache_key = %s
                          AND user_email = %s
                          AND expires_at > CURRENT_TIMESTAMP;
                        """,
                        (cache_key, user_email),
                    )
                    row = cur.fetchone()
            if not row:
                return None
            stored_version, raw_payload = row
            if mailbox_version is not None and stored_version != mailbox_version:
                return None
            decoded = self._decode_json(raw_payload, None)
            return decoded if isinstance(decoded, dict) else None
        except Exception as exc:
            logger.debug("Response cache lookup skipped: %s", exc)
            return None

    def set_cached_response(
        self,
        user_email: str,
        cache_key: str,
        payload: dict[str, Any],
        *,
        cache_kind: str = "knowledge_digest",
        mailbox_version: str | None = None,
        ttl_seconds: int = 600,
    ) -> bool:
        """Store or refresh a cached response payload in Postgres."""
        if not self.database_url or not HAS_POSTGRES or not user_email or not cache_key or not payload:
            return False
        try:
            payload_json = json.dumps(payload, default=str)
            ttl = max(30, min(int(ttl_seconds), 86400))
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM response_cache WHERE user_email = %s AND expires_at <= CURRENT_TIMESTAMP;",
                        (user_email,),
                    )
                    cur.execute(
                        """
                        INSERT INTO response_cache (
                            cache_key, user_email, cache_kind, mailbox_version, payload, expires_at
                        )
                        VALUES (
                            %s, %s, %s, %s, %s::jsonb,
                            CURRENT_TIMESTAMP + (%s * INTERVAL '1 second')
                        )
                        ON CONFLICT (cache_key) DO UPDATE SET
                            cache_kind = EXCLUDED.cache_kind,
                            mailbox_version = EXCLUDED.mailbox_version,
                            payload = EXCLUDED.payload,
                            created_at = CURRENT_TIMESTAMP,
                            expires_at = EXCLUDED.expires_at;
                        """,
                        (cache_key, user_email, cache_kind, mailbox_version, payload_json, ttl),
                    )
                conn.commit()
            return True
        except Exception as exc:
            logger.debug("Response cache write skipped: %s", exc)
            return False

    def invalidate_user_cache(self, user_email: str, *, cache_kind: str | None = None) -> int:
        """Invalidate cached answers for a user when mailbox state or read/unread labels change."""
        if not self.database_url or not HAS_POSTGRES or not user_email:
            return 0
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    if cache_kind:
                        cur.execute(
                            "DELETE FROM response_cache WHERE user_email = %s AND cache_kind = %s;",
                            (user_email, cache_kind),
                        )
                    else:
                        cur.execute(
                            "DELETE FROM response_cache WHERE user_email = %s;",
                            (user_email,),
                        )
                    deleted = cur.rowcount
                conn.commit()
            return deleted
        except Exception as exc:
            logger.debug("Response cache invalidation skipped: %s", exc)
            return 0

    def clear_memories(self, user_email: str) -> int:
        """Clear long-term memory and cached responses for a specific user."""
        if not self.database_url or not HAS_POSTGRES:
            return 0
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM chat_memories WHERE user_email = %s;", (user_email,))
                    deleted = cur.rowcount
                    cur.execute("DELETE FROM response_cache WHERE user_email = %s;", (user_email,))
                conn.commit()
            log_event("memory.cleared", user_email=user_email, deleted_count=deleted)
            return deleted
        except Exception as exc:
            logger.warning("Failed to clear memories for %s: %s", user_email, exc)
            return 0


# Default singleton instance
memory_service = MemoryService()
