"""Sync API routes for cron background indexing and authenticated user sync status."""

import hmac
from fastapi import APIRouter, HTTPException, Request, Response

from app.core.config import settings
from app.core.session import SESSION_COOKIE_NAME, decode_session_token, resolve_session_provider
from app.services.email_index_service import email_index_service
from app.services.sync_worker import run_cron_sync


def _is_authorized_cron(request: Request) -> bool:
    expected = (settings.cron_secret or "").strip()
    if not expected:
        # Allow local dev calls only when no CRON_SECRET is configured
        host = (request.client.host if request.client else "") or ""
        return host in {"127.0.0.1", "::1", "localhost"} and settings.environment != "production"

    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if hmac.compare_digest(candidate, expected):
            return True

    cron_header = request.headers.get("x-cron-secret", "").strip()
    if cron_header and hmac.compare_digest(cron_header, expected):
        return True

    query_secret = (request.query_params.get("secret") or "").strip()
    if query_secret and hmac.compare_digest(query_secret, expected):
        return True

    return False


def build_router(oauth_manager, email_provider):
    router = APIRouter(prefix="/api/sync", tags=["sync"])

    @router.api_route("/cron", methods=["GET", "POST"])
    def cron_sync(request: Request):
        if not _is_authorized_cron(request):
            raise HTTPException(status_code=401, detail="Unauthorized cron request.")
        return run_cron_sync(oauth_manager, email_provider)

    @router.post("/now")
    def sync_now(request: Request, response: Response):
        active_provider, _ = resolve_session_provider(
            request=request,
            response=response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )
        try:
            user_email = active_provider.get_account_email()
        except Exception:
            return {"synced": False, "indexed_count": 0, "backfill_completed": False}

        # Persist session cookie credentials into encrypted DB sync state if present
        auth_cookie = request.cookies.get(SESSION_COOKIE_NAME)
        if auth_cookie:
            token_data = decode_session_token(auth_cookie)
            if token_data and token_data.get("refresh_token"):
                email_index_service.save_user_credentials(user_email, token_data)

        result = email_index_service.sync_user_mailbox(
            user_email,
            active_provider,
            max_new=100,
            backfill_batch=min(settings.email_backfill_batch_size, 60),
            min_interval_seconds=20,
            include_backfill=True,
        )
        return {
            "synced": bool(result.get("synced")),
            "indexed": int(result.get("indexed", 0)),
            "indexed_count": int(result.get("indexed_count", 0)),
            "backfill_completed": bool(result.get("backfill_completed", False)),
        }

    @router.get("/status")
    def sync_status(request: Request, response: Response):
        active_provider, _ = resolve_session_provider(
            request=request,
            response=response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )
        try:
            user_email = active_provider.get_account_email()
        except Exception:
            return {"indexed_count": 0, "backfill_completed": False, "last_synced_at": None}

        state = email_index_service.get_sync_state(user_email)
        last_synced = state.get("last_synced_at")
        return {
            "indexed_count": state.get("indexed_count", 0),
            "backfill_completed": state.get("backfill_completed", False),
            "last_synced_at": last_synced.isoformat() if last_synced else None,
        }

    return router
