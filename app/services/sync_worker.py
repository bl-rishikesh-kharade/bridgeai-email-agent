"""Background & Cron Mailbox Sync Worker.

Keeps PostgreSQL/pgvector email_index up-to-date even while the user is offline
and steadily backfills all historical emails in bounded, timeout-safe batches.
"""

import threading
from typing import Any

from app.core.config import settings
from app.core.logger import log_event, logger
from app.integrations.email.gmail_provider import GmailEmailProvider
from app.services.email_index_service import email_index_service


def run_cron_sync(oauth_manager: Any, fallback_provider: Any = None, *, backfill_batch: int | None = None) -> dict[str, Any]:
    """Run one sync pass across all authorized accounts stored in mailbox_sync_state."""
    if not email_index_service.is_available():
        return {"synced_accounts": 0, "results": [], "reason": "database_unavailable"}

    batch_size = backfill_batch or settings.email_backfill_batch_size
    accounts = email_index_service.list_sync_accounts()
    results = []

    for acc in accounts:
        user_email = acc["user_email"]
        token_data = acc["token_data"]
        try:
            creds = oauth_manager.credentials_from_token(token_data)
            provider = GmailEmailProvider(
                service_factory=lambda c=creds: oauth_manager.service("gmail", "v1", creds=c),
                oauth_manager=oauth_manager,
            )
            prev_token = token_data.get("token")
            res = email_index_service.sync_user_mailbox(
                user_email,
                provider,
                max_new=100,
                backfill_batch=batch_size,
                min_interval_seconds=0,
                include_backfill=True,
            )
            # Save potentially refreshed token back to DB only if it changed
            if creds and getattr(creds, "token", None) and creds.token != prev_token and token_data.get("refresh_token"):
                updated_token = {**token_data, "token": creds.token}
                email_index_service.save_user_credentials(user_email, updated_token)
            results.append({"user_email": user_email, **res})
        except Exception as exc:
            logger.warning("Cron sync failed for %s: %s", user_email, exc)
            results.append({"user_email": user_email, "synced": False, "error": str(exc)})

    # Local desktop fallback if no encrypted accounts are saved yet
    if not accounts and fallback_provider is not None and oauth_manager and oauth_manager.has_saved_authorization():
        try:
            user_email = fallback_provider.get_account_email()
            if user_email:
                res = email_index_service.sync_user_mailbox(
                    user_email,
                    fallback_provider,
                    max_new=100,
                    backfill_batch=batch_size,
                    min_interval_seconds=0,
                    include_backfill=True,
                )
                results.append({"user_email": user_email, **res})
        except Exception as exc:
            logger.debug("Local fallback sync skipped: %s", exc)

    log_event("sync.cron.completed", accounts=len(results))
    return {"synced_accounts": len(results), "results": results}


def start_local_sync_loop(
    oauth_manager: Any,
    fallback_provider: Any,
    stop_event: threading.Event,
) -> threading.Thread | None:
    """Start a lightweight background daemon thread in local non-serverless environments."""
    if not email_index_service.is_available():
        return None

    def _worker():
        # Brief initial delay so server startup stays instantaneous
        if stop_event.wait(4.0):
            return
        while not stop_event.is_set():
            wait_seconds = settings.email_sync_interval_seconds
            try:
                summary = run_cron_sync(oauth_manager, fallback_provider)
                for res in summary.get("results") or []:
                    if res.get("synced") and not res.get("backfill_completed"):
                        wait_seconds = min(wait_seconds, 25)
                        break
            except Exception as exc:
                logger.debug("Background local sync pass error: %s", exc)
            if stop_event.wait(wait_seconds):
                break

    thread = threading.Thread(target=_worker, name="bridgeai-email-sync", daemon=True)
    thread.start()
    return thread
