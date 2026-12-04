"""Lightweight Email Knowledge Index & Sync Service (PostgreSQL + pgvector).

Stores ONLY compact metadata, extracted 1-2 sentence takeaways, topic tags, and
384-dim semantic embeddings. Raw email bodies stay strictly in Gmail.
"""

from datetime import datetime, timedelta, timezone
import re
import threading
from typing import Any

from app.core.config import settings
from app.core.crypto import decrypt_json, encrypt_json
from app.core.database import (
    HAS_POSTGRES,
    ensure_hnsw_index,
    ensure_vector_dimension,
    execute_values,
    pg_connection,
)
from app.core.embeddings import (
    EMBEDDING_DIM,
    EMBEDDING_MODEL,
    create_embedding_model,
    generate_embeddings_batch as shared_generate_embeddings_batch,
)
from app.core.logger import log_event, logger
from app.schemas.email import Email
from app.services.email_signals import EmailSignalEngine, PRIORITY_RANKS, extract_sender_address
from app.services.email_summary import extract_clean_summary, extract_meeting_url
from app.services.memory_service import memory_service as default_memory_service, parse_preference_tokens

_BOILERPLATE_SUBJ_PREFIX = re.compile(r"^(?:(?:re|fw|fwd)\s*:\s*)+", re.IGNORECASE)
_BULK_ADDR_RE = re.compile(r"(no[-_.]?reply|newsletter|marketing|promo|digest|updates@|notifications@)", re.IGNORECASE)
_UNSUBSCRIBE_RE = re.compile(r"\b(unsubscribe|opt[\s-]?out|view in browser|manage preferences)\b", re.IGNORECASE)
_INDEX_SIGNAL_ENGINE = EmailSignalEngine()


def _empty_sync_state() -> dict[str, Any]:
    return {
        "last_history_id": None,
        "backfill_page_token": None,
        "backfill_completed": False,
        "indexed_count": 0,
        "last_synced_at": None,
    }


def _derive_sender_name(sender_email: str, sender_name: str | None = None) -> str:
    if sender_name and sender_name.strip():
        return sender_name.strip()[:250]
    local = (sender_email or "").split("@")[0]
    cleaned = re.sub(r"[._-]+", " ", local).strip()
    return cleaned.title()[:250] if cleaned else "Unknown"


def _extract_topic_keywords(subject: str | None) -> str:
    if not subject:
        return ""
    return _BOILERPLATE_SUBJ_PREFIX.sub("", subject).strip()[:300]


def _build_embedding_text(
    *,
    subject: str,
    sender_name: str,
    sender_email: str,
    compact_summary: str,
) -> str:
    parts = []
    if subject:
        parts.append(f"Subject: {subject}")
    if sender_name or sender_email:
        parts.append(f"From: {sender_name} ({sender_email})")
    if compact_summary:
        parts.append(f"Summary: {compact_summary}")
    return " | ".join(parts)[:1800]


class EmailIndexService:
    """Manages lightweight email summary indexing, Smart Ingest Gatekeeper, delta sync, and hybrid search."""

    def __init__(self, database_url: str | None = None, memory_service=None):
        self.database_url = database_url if database_url is not None else settings.database_url
        self.memory_service = memory_service if memory_service is not None else default_memory_service
        self._client: Any = None
        self._sync_locks: dict[str, threading.Lock] = {}
        self._global_lock = threading.Lock()
        self._initialized = False
        if self.database_url and HAS_POSTGRES:
            self._ensure_schema()

    def is_available(self) -> bool:
        return bool(self.database_url and HAS_POSTGRES)

    def _get_lock(self, user_email: str) -> threading.Lock:
        with self._global_lock:
            if user_email not in self._sync_locks:
                self._sync_locks[user_email] = threading.Lock()
            return self._sync_locks[user_email]

    def _get_embedding_model(self):
        if self._client is None:
            self._client = create_embedding_model()
        return self._client

    def _get_connection(self):
        return pg_connection(self.database_url)

    def _ensure_schema(self) -> None:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
                    cur.execute(
                        f"""
                        CREATE TABLE IF NOT EXISTS email_index (
                            id BIGSERIAL PRIMARY KEY,
                            user_email VARCHAR(255) NOT NULL,
                            gmail_message_id VARCHAR(255) NOT NULL,
                            thread_id VARCHAR(255),
                            sender_name VARCHAR(255),
                            sender_email VARCHAR(255),
                            subject TEXT,
                            received_at TIMESTAMP WITH TIME ZONE,
                            labels TEXT[],
                            is_unread BOOLEAN DEFAULT FALSE,
                            has_meeting_link BOOLEAN DEFAULT FALSE,
                            compact_summary TEXT,
                            topic_keywords TEXT,
                            embedding vector({EMBEDDING_DIM}),
                            updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                            UNIQUE (user_email, gmail_message_id)
                        );
                        CREATE INDEX IF NOT EXISTS idx_email_index_user_recency
                            ON email_index(user_email, received_at DESC);
                        CREATE INDEX IF NOT EXISTS idx_email_index_sender
                            ON email_index(user_email, LOWER(sender_email), LOWER(sender_name));

                        CREATE TABLE IF NOT EXISTS mailbox_sync_state (
                            user_email VARCHAR(255) PRIMARY KEY,
                            encrypted_credentials TEXT,
                            last_history_id VARCHAR(128),
                            backfill_page_token TEXT,
                            backfill_completed BOOLEAN DEFAULT FALSE,
                            indexed_count INTEGER DEFAULT 0,
                            last_synced_at TIMESTAMP WITH TIME ZONE,
                            updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                        );
                        """
                    )
                    previous_type = ensure_vector_dimension(cur, "email_index", EMBEDDING_DIM)
                    if previous_type:
                        cur.execute(
                            "UPDATE mailbox_sync_state SET backfill_completed = FALSE, backfill_page_token = NULL;"
                        )
                        log_event(
                            "email_index.schema.migrated_embedding_dim",
                            from_type=previous_type,
                            to_dim=EMBEDDING_DIM,
                        )
                conn.commit()
                ensure_hnsw_index(conn, "email_index", "idx_email_index_embedding_hnsw")
            self._initialized = True
            log_event("email_index.schema.initialized", embedding_model=EMBEDDING_MODEL)
        except Exception as exc:
            logger.warning("Could not initialize email_index schema: %s", exc)

    def generate_embeddings_batch(
        self,
        texts: list[str],
        *,
        is_query: bool = False,
    ) -> list[list[float] | None]:
        """Generate 384-dim embeddings locally in chunks with graceful per-item fallback."""
        return shared_generate_embeddings_batch(
            texts,
            client=self._get_embedding_model(),
            is_query=is_query,
        )

    def save_user_credentials(self, user_email: str, token_data: dict[str, Any]) -> bool:
        """Persist encrypted OAuth credentials so background sync works while user is offline."""
        if not self.is_available() or not user_email or not token_data:
            return False
        try:
            encrypted = encrypt_json(token_data)
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO mailbox_sync_state (user_email, encrypted_credentials, updated_at)
                        VALUES (%s, %s, CURRENT_TIMESTAMP)
                        ON CONFLICT (user_email) DO UPDATE SET
                            encrypted_credentials = EXCLUDED.encrypted_credentials,
                            updated_at = CURRENT_TIMESTAMP;
                        """,
                        (user_email, encrypted),
                    )
                conn.commit()
            return True
        except Exception as exc:
            logger.warning("Failed to save encrypted sync credentials: %s", exc)
            return False

    def load_user_credentials(self, user_email: str) -> dict[str, Any] | None:
        if not self.is_available() or not user_email:
            return None
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT encrypted_credentials FROM mailbox_sync_state WHERE user_email = %s;",
                        (user_email,),
                    )
                    row = cur.fetchone()
            if not row or not row[0]:
                return None
            return decrypt_json(row[0])
        except Exception as exc:
            logger.debug("Could not load credentials for %s: %s", user_email, exc)
            return None

    def clear_user_credentials(self, user_email: str) -> None:
        if not self.is_available() or not user_email:
            return
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE mailbox_sync_state SET encrypted_credentials = NULL WHERE user_email = %s;",
                        (user_email,),
                    )
                conn.commit()
        except Exception:
            pass

    def list_sync_accounts(self) -> list[dict[str, Any]]:
        """Return all user emails that have stored encrypted credentials for cron background sync."""
        if not self.is_available():
            return []
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT user_email, encrypted_credentials, last_history_id,
                               backfill_page_token, backfill_completed, last_synced_at
                        FROM mailbox_sync_state
                        WHERE encrypted_credentials IS NOT NULL;
                        """
                    )
                    rows = cur.fetchall()
            accounts = []
            for r in rows:
                creds = decrypt_json(r[1])
                if creds:
                    accounts.append({
                        "user_email": r[0],
                        "token_data": creds,
                        "last_history_id": r[2],
                        "backfill_page_token": r[3],
                        "backfill_completed": bool(r[4]),
                        "last_synced_at": r[5],
                    })
            return accounts
        except Exception as exc:
            logger.warning("Failed to list sync accounts: %s", exc)
            return []

    def get_sync_state(self, user_email: str) -> dict[str, Any]:
        if not self.is_available() or not user_email:
            return _empty_sync_state()
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT last_history_id, backfill_page_token, backfill_completed,
                               indexed_count, last_synced_at
                        FROM mailbox_sync_state
                        WHERE user_email = %s;
                        """,
                        (user_email,),
                    )
                    row = cur.fetchone()
            if not row:
                return _empty_sync_state()
            return {
                "last_history_id": row[0],
                "backfill_page_token": row[1],
                "backfill_completed": bool(row[2]),
                "indexed_count": int(row[3] or 0),
                "last_synced_at": row[4],
            }
        except Exception:
            return _empty_sync_state()

    def _update_sync_state(
        self,
        user_email: str,
        *,
        last_history_id: str | None = None,
        backfill_page_token: str | None = None,
        update_backfill_token: bool = False,
        backfill_completed: bool | None = None,
    ) -> None:
        if not self.is_available() or not user_email:
            return
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT COUNT(*) FROM email_index WHERE user_email = %s;",
                        (user_email,),
                    )
                    total_count = int(cur.fetchone()[0])
                    cur.execute(
                        """
                        INSERT INTO mailbox_sync_state (
                            user_email, last_history_id, backfill_page_token,
                            backfill_completed, indexed_count, last_synced_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                        ON CONFLICT (user_email) DO UPDATE SET
                            last_history_id = COALESCE(%s, mailbox_sync_state.last_history_id),
                            backfill_page_token = CASE WHEN %s THEN %s ELSE mailbox_sync_state.backfill_page_token END,
                            backfill_completed = COALESCE(%s, mailbox_sync_state.backfill_completed),
                            indexed_count = %s,
                            last_synced_at = CURRENT_TIMESTAMP,
                            updated_at = CURRENT_TIMESTAMP;
                        """,
                        (
                            user_email,
                            last_history_id,
                            backfill_page_token,
                            bool(backfill_completed) if backfill_completed is not None else False,
                            total_count,
                            last_history_id,
                            update_backfill_token,
                            backfill_page_token,
                            backfill_completed,
                            total_count,
                        ),
                    )
                conn.commit()
        except Exception as exc:
            logger.warning("Failed to update mailbox_sync_state for %s: %s", user_email, exc)

    def _get_existing_ids(self, user_email: str, message_ids: list[str]) -> set[str]:
        if not self.is_available() or not message_ids:
            return set()
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT gmail_message_id FROM email_index
                        WHERE user_email = %s AND gmail_message_id = ANY(%s);
                        """,
                        (user_email, message_ids),
                    )
                    return {r[0] for r in cur.fetchall()}
        except Exception:
            return set()

    def index_emails(self, user_email: str, emails: list[Any]) -> int:
        """Extract compact metadata + 1-2 sentence summaries + embeddings and upsert into PostgreSQL.

        Raw email bodies are processed only in memory and NEVER stored in PostgreSQL.
        """
        if not self.is_available() or not user_email or not emails:
            return 0

        records = []
        embed_inputs = []
        for email in emails:
            mid = getattr(email, "id", None)
            if not mid:
                continue
            subject = (getattr(email, "subject", "") or "(no subject)")[:1000]
            sender_email = (getattr(email, "sender", "") or "unknown")[:255]
            sender_name = _derive_sender_name(sender_email, getattr(email, "sender_name", None))
            body = getattr(email, "body", "") or ""
            compact = extract_clean_summary(body, max_length=280, subject=subject)
            if not compact:
                compact = subject[:260]
            has_meet = bool(extract_meeting_url(body))
            labels = list(getattr(email, "labels", []) or [])
            is_unread = not bool(getattr(email, "is_read", True)) or ("UNREAD" in labels)
            received_at = getattr(email, "received_at", None)
            topic_kw = _extract_topic_keywords(subject)

            embed_inputs.append(
                _build_embedding_text(
                    subject=subject,
                    sender_name=sender_name,
                    sender_email=sender_email,
                    compact_summary=compact,
                )
            )
            records.append((
                user_email,
                str(mid),
                getattr(email, "thread_id", None),
                sender_name,
                sender_email,
                subject,
                received_at,
                labels,
                is_unread,
                has_meet,
                compact,
                topic_kw,
            ))

        if not records:
            return 0

        embeddings = self.generate_embeddings_batch(embed_inputs)
        rows = [
            (*rec, embeddings[idx])
            for idx, rec in enumerate(records)
        ]

        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    execute_values(
                        cur,
                        """
                        INSERT INTO email_index (
                            user_email, gmail_message_id, thread_id, sender_name, sender_email,
                            subject, received_at, labels, is_unread, has_meeting_link,
                            compact_summary, topic_keywords, embedding
                        ) VALUES %s
                        ON CONFLICT (user_email, gmail_message_id) DO UPDATE SET
                            thread_id = EXCLUDED.thread_id,
                            sender_name = EXCLUDED.sender_name,
                            sender_email = EXCLUDED.sender_email,
                            subject = EXCLUDED.subject,
                            received_at = COALESCE(EXCLUDED.received_at, email_index.received_at),
                            labels = EXCLUDED.labels,
                            is_unread = EXCLUDED.is_unread,
                            has_meeting_link = EXCLUDED.has_meeting_link,
                            compact_summary = EXCLUDED.compact_summary,
                            topic_keywords = EXCLUDED.topic_keywords,
                            embedding = COALESCE(EXCLUDED.embedding, email_index.embedding),
                            updated_at = CURRENT_TIMESTAMP;
                        """,
                        rows,
                        template="(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    )
                conn.commit()
            log_event("email_index.upserted", user_email=user_email, count=len(rows))
            return len(rows)
        except Exception as exc:
            logger.warning("Failed to upsert email_index rows: %s", exc)
            return 0

    def delete_emails(self, user_email: str, gmail_ids: list[str]) -> int:
        if not self.is_available() or not user_email or not gmail_ids:
            return 0
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM email_index WHERE user_email = %s AND gmail_message_id = ANY(%s);",
                        (user_email, gmail_ids),
                    )
                    deleted = cur.rowcount
                conn.commit()
            return deleted
        except Exception:
            return 0

    @staticmethod
    def should_ingest_email(
        email: Any,
        *,
        exclude_senders: list[str] | None = None,
        exclude_keywords: list[str] | None = None,
        vip_senders: list[str] | None = None,
        sender_affinity: dict[str, float] | None = None,
    ) -> bool:
        """Smart Ingest Gatekeeper: filter bulk noise and muted senders before storing/embedding in DB."""
        sender_raw = str(getattr(email, "sender", "") or "").lower()
        sender_addr = extract_sender_address(sender_raw)
        subject_raw = str(getattr(email, "subject", "") or "").lower()
        body_snippet = str(getattr(email, "body", "") or "")[:1200].lower()
        labels = {str(lbl).upper() for lbl in (getattr(email, "labels", None) or [])}

        if any(pat.lower() in sender_raw for pat in (exclude_senders or []) if pat and pat.strip()):
            return False
        text_blob = f"{subject_raw} {body_snippet}"
        if any(pat.lower() in text_blob for pat in (exclude_keywords or []) if pat and pat.strip()):
            return False

        # Never skip starred, Gmail-important, VIP, or positively engaged contacts
        if "STARRED" in labels or "IMPORTANT" in labels:
            return True
        if any(vip.lower() in sender_raw for vip in (vip_senders or []) if vip and vip.strip()):
            return True
        aff_map = sender_affinity or {}
        if aff_map.get(sender_addr, 0.0) > 0.0:
            return True

        # Drop promotional/social/automated newsletter blasts before consuming vector DB space
        if labels & {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL"}:
            return False
        if _BULK_ADDR_RE.search(sender_addr) and _UNSUBSCRIBE_RE.search(body_snippet):
            return False
        if aff_map.get(sender_addr, 0.0) <= -0.35:
            return False
        return True

    def _filter_emails_for_ingest(self, user_email: str, emails: list[Any]) -> tuple[list[Any], int]:
        """Run Smart Ingest Gatekeeper and record lightweight skip/sent stats cleanly."""
        if not emails:
            return [], 0
        mem = self.memory_service
        exclude_senders: list[str] = []
        exclude_keywords: list[str] = []
        vip_senders: list[str] = []
        sender_affinity: dict[str, float] = {}
        if mem and mem.is_available():
            try:
                for r in mem.get_user_rules(user_email):
                    if r.get("rule_type") == "exclude_sender" and r.get("target_pattern"):
                        exclude_senders.append(r["target_pattern"])
                    elif r.get("rule_type") == "exclude_keyword" and r.get("target_pattern"):
                        exclude_keywords.append(r["target_pattern"])
                profile = mem.get_user_profile(user_email)
                vip_senders = parse_preference_tokens(profile.get("vip_senders"))
                sender_affinity = mem.get_sender_affinity_map(user_email)
            except Exception:
                pass

        kept: list[Any] = []
        skipped = 0
        interaction_events: list[dict[str, Any]] = []
        user_lower = (user_email or "").strip().lower()

        for em in emails:
            labels = {str(lbl).upper() for lbl in (getattr(em, "labels", None) or [])}
            if "SENT" in labels:
                rcpt = extract_sender_address(str(getattr(em, "receiver", "") or ""))
                if rcpt and rcpt != user_lower and "@" in rcpt:
                    interaction_events.append({"sender_email": rcpt, "sent_delta": 1})

            if self.should_ingest_email(
                em,
                exclude_senders=exclude_senders,
                exclude_keywords=exclude_keywords,
                vip_senders=vip_senders,
                sender_affinity=sender_affinity,
            ):
                kept.append(em)
            else:
                skipped += 1
                s_addr = extract_sender_address(str(getattr(em, "sender", "") or ""))
                if s_addr and "@" in s_addr:
                    interaction_events.append({
                        "sender_email": s_addr,
                        "display_name": getattr(em, "sender_name", None),
                        "skip_delta": 1,
                    })

        if interaction_events and mem and mem.is_available():
            try:
                mem.record_sender_interactions(user_email, interaction_events)
            except Exception:
                pass
        if skipped:
            log_event("email_index.gatekeeper.skipped_noise", user_email=user_email, skipped_count=skipped)
        return kept, skipped

    def _seed_sent_sender_affinity(self, user_email: str, provider: Any) -> int:
        """Learn who the user actually emails by inspecting recent Sent recipients on initial sync."""
        mem = self.memory_service
        if not mem or not mem.is_available() or not hasattr(provider, "list_emails"):
            return 0
        try:
            if hasattr(provider, "list_filtered_emails"):
                sent_emails = provider.list_filtered_emails("sent", limit=25)
            else:
                sent_emails = provider.list_emails(25, label_ids=["SENT"])
            user_lower = (user_email or "").strip().lower()
            events: list[dict[str, Any]] = []
            for em in sent_emails or []:
                rcpt = extract_sender_address(str(getattr(em, "receiver", "") or ""))
                if rcpt and rcpt != user_lower and "@" in rcpt:
                    events.append({"sender_email": rcpt, "sent_delta": 1})
            if events:
                return mem.record_sender_interactions(user_email, events)
        except Exception as exc:
            logger.debug("Sent affinity seeding skipped: %s", exc)
        return 0

    def sync_user_mailbox(
        self,
        user_email: str,
        provider: Any,
        *,
        max_new: int = 100,
        backfill_batch: int = 100,
        min_interval_seconds: int = 60,
        include_backfill: bool = True,
    ) -> dict[str, Any]:
        """Run incremental delta sync via Gmail historyId + Smart Ingest Gatekeeper + progressive backfill."""
        if not self.is_available() or not user_email or provider is None:
            return {"synced": False, "indexed": 0}

        if not hasattr(provider, "fetch_history_changes") or not hasattr(provider, "list_message_ids_page"):
            return {"synced": False, "indexed": 0}

        lock = self._get_lock(user_email)
        if not lock.acquire(blocking=False):
            return {"synced": False, "skipped_busy": True, "indexed": 0}

        try:
            state = self.get_sync_state(user_email)
            last_synced = state.get("last_synced_at")
            if min_interval_seconds > 0 and last_synced is not None:
                now = datetime.now(timezone.utc)
                if last_synced.tzinfo is None:
                    last_synced = last_synced.replace(tzinfo=timezone.utc)
                elapsed = (now - last_synced).total_seconds()
                if elapsed < min_interval_seconds and state.get("indexed_count", 0) > 0:
                    return {"synced": True, "throttled": True, "indexed": 0, **state}

            indexed_total = 0
            skipped_noise_total = 0
            new_hist_id: str | None = None
            last_hist_id = state.get("last_history_id")

            # 1. Incremental Delta Sync for new/updated emails
            if last_hist_id:
                upsert_ids, deleted_ids, latest_hist, expired_404 = provider.fetch_history_changes(
                    last_hist_id,
                    max_results=max_new,
                )
                if expired_404:
                    fallback_query = "newer_than:14d"
                    if state.get("last_synced_at"):
                        dt = state["last_synced_at"] - timedelta(days=1)
                        fallback_query = f"after:{dt.strftime('%Y/%m/%d')}"
                    recover_ids, _ = provider.list_message_ids_page(
                        query=fallback_query,
                        max_results=max_new,
                        include_spam_trash=False,
                    )
                    if recover_ids:
                        emails = provider.fetch_emails_by_ids(recover_ids[:max_new])
                        kept, skipped = self._filter_emails_for_ingest(user_email, emails)
                        skipped_noise_total += skipped
                        indexed_total += self.index_emails(user_email, kept)
                    new_hist_id = provider.get_profile_history_id()
                else:
                    if deleted_ids:
                        self.delete_emails(user_email, deleted_ids)
                    if upsert_ids:
                        emails = provider.fetch_emails_by_ids(upsert_ids[:max_new])
                        kept, skipped = self._filter_emails_for_ingest(user_email, emails)
                        skipped_noise_total += skipped
                        indexed_total += self.index_emails(user_email, kept)
                    new_hist_id = latest_hist or last_hist_id
            else:
                self._seed_sent_sender_affinity(user_email, provider)
                new_hist_id = provider.get_profile_history_id()

            # 2. Progressive All-Email Historical Backfill (newest-first, 1 chunk per call)
            update_backfill_token = False
            next_token = state.get("backfill_page_token")
            backfill_done = state.get("backfill_completed", False)

            if include_backfill and not backfill_done:
                page_ids, next_page_token = provider.list_message_ids_page(
                    page_token=next_token,
                    max_results=backfill_batch,
                    include_spam_trash=False,
                )
                if page_ids:
                    already = self._get_existing_ids(user_email, page_ids)
                    missing_ids = [mid for mid in page_ids if mid not in already]
                    if missing_ids:
                        emails = provider.fetch_emails_by_ids(missing_ids)
                        kept, skipped = self._filter_emails_for_ingest(user_email, emails)
                        skipped_noise_total += skipped
                        indexed_total += self.index_emails(user_email, kept)
                next_token = next_page_token
                update_backfill_token = True
                backfill_done = next_page_token is None

            self._update_sync_state(
                user_email,
                last_history_id=new_hist_id,
                backfill_page_token=next_token,
                update_backfill_token=update_backfill_token,
                backfill_completed=backfill_done,
            )
            updated_state = self.get_sync_state(user_email)
            return {
                "synced": True,
                "indexed": indexed_total,
                "skipped_noise": skipped_noise_total,
                **updated_state,
            }
        except Exception as exc:
            logger.warning("Mailbox sync failed for %s: %s", user_email, exc)
            return {"synced": False, "indexed": 0, "error": str(exc)}
        finally:
            lock.release()

    def on_demand_catchup(
        self,
        user_email: str,
        provider: Any,
        *,
        topic_query: str | None = None,
        sender: str | None = None,
        days_back: int | None = None,
        limit: int = 40,
    ) -> int:
        """Fetch and index a specific older window/person/topic on-demand if backfill hasn't reached it yet."""
        if not self.is_available() or provider is None:
            return 0
        state = self.get_sync_state(user_email)
        if state.get("backfill_completed"):
            return 0

        terms = []
        if sender:
            terms.append(f'from:"{sender.strip()}"')
        if topic_query:
            clean_t = " ".join(topic_query.split())[:80]
            if clean_t:
                terms.append(clean_t)
        if days_back and days_back > 0:
            after_dt = datetime.now(timezone.utc) - timedelta(days=days_back)
            terms.append(f"after:{after_dt.strftime('%Y/%m/%d')}")
        gmail_q = " ".join(terms).strip()
        if not gmail_q:
            return 0

        try:
            emails = provider.list_emails(min(limit, 50), query=gmail_q, include_spam_trash=False)
            if not emails:
                return 0
            return self.index_emails(user_email, emails)
        except Exception as exc:
            logger.debug("On-demand catchup skipped: %s", exc)
            return 0

    @staticmethod
    def _evaluate_index_matches(
        rows: list[tuple[Any, ...]],
        *,
        user_email: str = "user",
        only_important: bool = False,
        limit: int = 15,
        priority_overrides: dict[str, str] | None = None,
        user_name_override: str | None = None,
        vip_senders: list[str] | None = None,
        focus_topics: list[str] | None = None,
        sender_affinity: dict[str, float] | None = None,
        topic_boosts: dict[str, float] | None = None,
    ) -> list[dict[str, Any]]:
        overrides = {k.strip().casefold(): v for k, v in (priority_overrides or {}).items() if k and k.strip()}
        matches: list[dict[str, Any]] = []
        safe_receiver = (user_email or "").strip() or "user"
        boosts = topic_boosts or {}

        for r in rows:
            mid, tid, s_name, s_email, subj, recv_at, labels_raw, is_unread, has_meet, summary, topic_kw, score = r
            labels = list(labels_raw or [])
            sender_full = f"{s_name or ''} {s_email or ''}".strip() or "unknown"
            subj_str = (subj or "").strip() or "(no subject)"
            summ_str = summary or ""

            temp_email = Email(
                id=str(mid),
                provider_message_id=str(mid),
                sender=(s_email or "").strip() or sender_full,
                receiver=safe_receiver,
                subject=subj_str,
                body=summ_str,
                is_read=not bool(is_unread),
                labels=labels,
                received_at=recv_at,
            )
            signal = _INDEX_SIGNAL_ENGINE.evaluate_email(
                temp_email,
                user_name_override=user_name_override if user_name_override is not None else "",
                vip_senders=vip_senders,
                focus_topics=focus_topics,
                sender_affinity=sender_affinity,
                topic_boost=float(boosts.get(str(mid), 0.0)),
            )
            priority = signal.priority
            is_imp = signal.is_important or ("IMPORTANT" in labels and priority not in ("Low",))

            if overrides:
                sender_cf = sender_full.casefold()
                subj_cf = subj_str.casefold()
                for pattern, forced_prio in overrides.items():
                    if pattern in sender_cf or pattern in subj_cf:
                        priority = forced_prio  # type: ignore[assignment]
                        is_imp = forced_prio in ("Critical", "High")

            if only_important and not is_imp:
                continue

            learned_score = round(signal.affinity_score + 0.6 * signal.topic_boost, 3)
            matches.append({
                "gmail_message_id": mid,
                "thread_id": tid,
                "sender_name": s_name,
                "sender_email": s_email,
                "subject": subj,
                "received_at": recv_at.isoformat() if recv_at else None,
                "labels": labels,
                "is_unread": bool(is_unread),
                "has_meeting_link": bool(has_meet),
                "compact_summary": summary,
                "topic_keywords": topic_kw,
                "priority": priority,
                "score": round(float(score) + max(0.0, 0.2 * signal.affinity_score), 3),
                "_rank": PRIORITY_RANKS.get(priority, 1),
                "_learned": learned_score,
                "_ts": recv_at.timestamp() if recv_at else 0.0,
            })

        if only_important or overrides or sender_affinity or vip_senders or focus_topics:
            matches.sort(key=lambda m: (m["_rank"], m["_learned"], m["score"], m["_ts"]), reverse=True)

        trimmed = matches[:limit]
        for item in trimmed:
            item.pop("_rank", None)
            item.pop("_learned", None)
            item.pop("_ts", None)
        return trimmed

    def search_index(
        self,
        user_email: str,
        *,
        topic_query: str | None = None,
        sender: str | None = None,
        days_back: int | None = None,
        unread_only: bool = False,
        only_important: bool = False,
        limit: int = 15,
        exclude_senders: list[str] | None = None,
        exclude_keywords: list[str] | None = None,
        priority_overrides: dict[str, str] | None = None,
        user_name_override: str | None = None,
        vip_senders: list[str] | None = None,
        focus_topics: list[str] | None = None,
        sender_affinity: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Hybrid search combining PostgreSQL metadata/date filters + pgvector semantic similarity + adaptive signals."""
        if not self.is_available() or not user_email:
            return {"matches": [], "older_available": False, "indexed_count": 0}

        where_clauses = ["user_email = %s"]
        params: list[Any] = [user_email]

        if unread_only:
            where_clauses.append("is_unread = TRUE")

        if sender and sender.strip():
            s_pat = f"%{sender.strip().lower()}%"
            where_clauses.append(
                "(LOWER(COALESCE(sender_name, '')) LIKE %s OR LOWER(COALESCE(sender_email, '')) LIKE %s)"
            )
            params.extend([s_pat, s_pat])

        for ex_sender in exclude_senders or []:
            if ex_sender and ex_sender.strip():
                pat = f"%{ex_sender.strip().lower()}%"
                where_clauses.append(
                    "LOWER(COALESCE(sender_name, '') || ' ' || COALESCE(sender_email, '')) NOT LIKE %s"
                )
                params.append(pat)

        for ex_kw in exclude_keywords or []:
            if ex_kw and ex_kw.strip():
                pat = f"%{ex_kw.strip().lower()}%"
                where_clauses.append(
                    "LOWER(COALESCE(subject, '') || ' ' || COALESCE(compact_summary, '')) NOT LIKE %s"
                )
                params.append(pat)

        base_where = " AND ".join(where_clauses)
        date_clause = ""
        date_params: list[Any] = []
        if days_back and days_back > 0:
            cutoff = datetime.now(timezone.utc) - timedelta(days=days_back)
            date_clause = " AND received_at >= %s"
            date_params = [cutoff]

        query_vec = None
        clean_topic = (topic_query or "").strip()
        if clean_topic:
            vecs = self.generate_embeddings_batch([clean_topic], is_query=True)
            query_vec = vecs[0] if vecs else None

        sql_limit = min(max(limit * 4, 40), 160) if (only_important or priority_overrides) else limit

        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM email_index WHERE user_email = %s;", (user_email,))
                    indexed_count = int(cur.fetchone()[0])

                    older_available = False
                    if days_back and days_back > 0:
                        cutoff = datetime.now(timezone.utc) - timedelta(days=days_back)
                        cur.execute(
                            f"SELECT EXISTS(SELECT 1 FROM email_index WHERE {base_where} AND received_at < %s);",
                            [*params, cutoff],
                        )
                        older_available = bool(cur.fetchone()[0])

                    if query_vec and clean_topic:
                        kw_pat = f"%{clean_topic.lower()}%"
                        cur.execute(
                            f"""
                            SELECT gmail_message_id, thread_id, sender_name, sender_email, subject,
                                   received_at, labels, is_unread, has_meeting_link,
                                   compact_summary, topic_keywords,
                                   CASE
                                       WHEN LOWER(COALESCE(subject, '') || ' ' || COALESCE(compact_summary, '') || ' ' || COALESCE(topic_keywords, '')) LIKE %s THEN 0.35
                                       ELSE 0.0
                                   END + COALESCE(1 - (embedding <=> %s::vector), 0.0) AS score
                            FROM email_index
                            WHERE {base_where}{date_clause}
                              AND (
                                  LOWER(COALESCE(subject, '') || ' ' || COALESCE(compact_summary, '') || ' ' || COALESCE(topic_keywords, '')) LIKE %s
                                  OR (embedding IS NOT NULL AND (1 - (embedding <=> %s::vector)) >= 0.42)
                              )
                            ORDER BY score DESC, received_at DESC NULLS LAST
                            LIMIT %s;
                            """,
                            [kw_pat, query_vec, *params, *date_params, kw_pat, query_vec, sql_limit],
                        )
                    elif clean_topic:
                        kw_pat = f"%{clean_topic.lower()}%"
                        cur.execute(
                            f"""
                            SELECT gmail_message_id, thread_id, sender_name, sender_email, subject,
                                   received_at, labels, is_unread, has_meeting_link,
                                   compact_summary, topic_keywords, 1.0 AS score
                            FROM email_index
                            WHERE {base_where}{date_clause}
                              AND LOWER(COALESCE(subject, '') || ' ' || COALESCE(compact_summary, '') || ' ' || COALESCE(topic_keywords, '')) LIKE %s
                            ORDER BY received_at DESC NULLS LAST
                            LIMIT %s;
                            """,
                            [*params, *date_params, kw_pat, sql_limit],
                        )
                    else:
                        cur.execute(
                            f"""
                            SELECT gmail_message_id, thread_id, sender_name, sender_email, subject,
                                   received_at, labels, is_unread, has_meeting_link,
                                   compact_summary, topic_keywords, 1.0 AS score
                            FROM email_index
                            WHERE {base_where}{date_clause}
                            ORDER BY received_at DESC NULLS LAST
                            LIMIT %s;
                            """,
                            [*params, *date_params, sql_limit],
                        )
                    rows = cur.fetchall()

            topic_boosts: dict[str, float] = {}
            mem = self.memory_service
            if rows and mem and mem.is_available() and hasattr(mem, "get_topic_similarity_scores"):
                try:
                    candidate_texts = [f"{r[4] or ''} {r[9] or ''}".strip() for r in rows]
                    scores = mem.get_topic_similarity_scores(user_email, candidate_texts)
                    topic_boosts = {
                        str(rows[idx][0]): float(scores[idx])
                        for idx in range(min(len(rows), len(scores)))
                    }
                except Exception:
                    topic_boosts = {}

            matches = self._evaluate_index_matches(
                rows,
                user_email=user_email,
                only_important=only_important,
                limit=limit,
                priority_overrides=priority_overrides,
                user_name_override=user_name_override,
                vip_senders=vip_senders,
                focus_topics=focus_topics,
                sender_affinity=sender_affinity,
                topic_boosts=topic_boosts,
            )

            return {
                "matches": matches,
                "older_available": older_available,
                "indexed_count": indexed_count,
            }
        except Exception as exc:
            logger.warning("Email index search failed: %s", exc)
            return {"matches": [], "older_available": False, "indexed_count": 0}


email_index_service = EmailIndexService()
