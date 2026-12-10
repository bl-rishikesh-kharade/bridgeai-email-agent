import hmac
import json
import logging
from pathlib import Path
import secrets

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from app.core.config import settings
from app.core.session import (
    SESSION_COOKIE_NAME,
    clear_session_cookie,
    decode_session_token,
    is_https_request,
    resolve_session_provider,
    set_session_cookie,
)
from app.integrations.email.gmail_provider import GmailEmailProvider, GmailProviderError
from app.integrations.google.oauth import GoogleOAuthError
from app.services.email_index_service import email_index_service

logger = logging.getLogger(__name__)

_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _resolve_redirect_uri(request: Request) -> tuple[str, bool]:
    redirect_uri = settings.google_redirect_uri or str(request.url_for("auth_callback"))
    is_https = is_https_request(request)
    if is_https and redirect_uri.startswith("http://"):
        redirect_uri = redirect_uri.replace("http://", "https://", 1)
    return redirect_uri, is_https


def _read_token_file(token_path: Path) -> dict | None:
    if not token_path.is_file():
        return None
    try:
        data = json.loads(token_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def build_router(oauth_manager, email_provider):
    router = APIRouter(prefix="/auth", tags=["auth"])

    @router.get("/status")
    def status(request: Request, response: Response):
        response.headers.update(_NO_CACHE_HEADERS)
        # 1. Check browser session cookie (Web / Vercel mode)
        auth_cookie = request.cookies.get(SESSION_COOKIE_NAME)
        if auth_cookie:
            token_data = decode_session_token(auth_cookie)
            if token_data:
                cached_email = token_data.get("email")
                try:
                    session_provider, _ = resolve_session_provider(request, response, oauth_manager, email_provider)
                    return {"connected": True, "email": session_provider.get_account_email()}
                except Exception:
                    if cached_email and token_data.get("refresh_token"):
                        return {"connected": True, "email": cached_email}
                    if not isinstance(email_provider, GmailEmailProvider):
                        return {"connected": True, "email": email_provider.get_account_email()}
                    return {"connected": False, "email": None}

        # 2. Check local saved authorization (Local Desktop mode)
        if not oauth_manager.has_saved_authorization():
            return {"connected": False, "email": None}
        try:
            return {"connected": True, "email": email_provider.get_account_email()}
        except Exception:
            try:
                oauth_manager.refresh_credentials()
                email_provider.reset_connection()
                return {"connected": True, "email": email_provider.get_account_email()}
            except Exception:
                stored = _read_token_file(oauth_manager.token_path)
                if stored and stored.get("refresh_token"):
                    return {"connected": True, "email": stored.get("email") or None}
                return {"connected": False, "email": None}

    @router.get("/login")
    def login(request: Request):
        """Initiate Web OAuth redirect (used in cloud/Vercel environments)."""
        redirect_uri, is_https = _resolve_redirect_uri(request)
        oauth_state: str | None = secrets.token_urlsafe(24)
        try:
            try:
                auth_url, code_verifier = oauth_manager.get_authorization_url(redirect_uri, state=oauth_state)
            except TypeError:
                oauth_state = None
                auth_url, code_verifier = oauth_manager.get_authorization_url(redirect_uri)
            response = RedirectResponse(auth_url, headers=_NO_CACHE_HEADERS)
            if oauth_state:
                response.set_cookie(
                    key="bridgeai_oauth_state",
                    value=oauth_state,
                    httponly=True,
                    samesite="lax",
                    secure=is_https,
                    max_age=600,
                )
            if code_verifier:
                response.set_cookie(
                    key="bridgeai_code_verifier",
                    value=code_verifier,
                    httponly=True,
                    samesite="lax",
                    secure=is_https,
                    max_age=600,
                )
            return response
        except Exception as exc:
            logger.exception("Failed to generate authorization URL: %s", exc)
            raise HTTPException(status_code=500, detail="Failed to initiate Google authorization.") from exc

    @router.get("/callback", name="auth_callback")
    def callback(code: str, request: Request, state: str | None = None):
        """Receive Google OAuth callback, store token in session cookie, and redirect directly to home."""
        expected_state = request.cookies.get("bridgeai_oauth_state")
        if expected_state and (not state or not hmac.compare_digest(expected_state, state)):
            raise HTTPException(status_code=400, detail="Invalid OAuth state parameter. Please try signing in again.")

        redirect_uri, _ = _resolve_redirect_uri(request)
        code_verifier = request.cookies.get("bridgeai_code_verifier")
        try:
            token_dict = oauth_manager.exchange_code_for_token(code, redirect_uri, code_verifier=code_verifier)
            if not token_dict.get("email"):
                try:
                    creds = oauth_manager.credentials_from_token(token_dict)
                    temp_provider = GmailEmailProvider(
                        service_factory=lambda: oauth_manager.service("gmail", "v1", creds=creds)
                    )
                    token_dict["email"] = temp_provider.get_account_email()
                except Exception as exc:
                    logger.warning("Could not fetch user email during callback: %s", exc)

            if token_dict.get("email") and token_dict.get("refresh_token"):
                email_index_service.save_user_credentials(token_dict["email"], token_dict)

            response = RedirectResponse(url="/", status_code=303, headers=_NO_CACHE_HEADERS)
            response.delete_cookie("bridgeai_code_verifier", path="/")
            response.delete_cookie("bridgeai_oauth_state", path="/")
            set_session_cookie(response, token_dict, request)
            return response
        except Exception as exc:
            logger.exception("OAuth callback exchange failed: %s", exc)
            raise HTTPException(status_code=400, detail="Google OAuth authorization failed. Please try again.") from exc

    @router.post("/connect")
    def connect(request: Request):
        """Connect Gmail: in web mode return redirect; otherwise run local desktop OAuth server."""
        if settings.google_client_id and settings.google_client_secret:
            return {"connected": False, "redirect": "/auth/login"}
        try:
            oauth_manager.connect(return_url=str(request.base_url))
            email_addr = email_provider.get_account_email()
            token_dict = _read_token_file(oauth_manager.token_path)
            if email_addr and token_dict and token_dict.get("refresh_token"):
                email_index_service.save_user_credentials(email_addr, token_dict)
            return {"connected": True, "email": email_addr}
        except (GoogleOAuthError, GmailProviderError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.post("/disconnect")
    def disconnect(request: Request, response: Response):
        """Disconnect and clear both session cookies and local authorization."""
        auth_cookie = request.cookies.get(SESSION_COOKIE_NAME)
        if auth_cookie:
            token_data = decode_session_token(auth_cookie)
            if token_data and token_data.get("email"):
                email_index_service.clear_user_credentials(token_data["email"])
        clear_session_cookie(response)
        response.delete_cookie("bridgeai_code_verifier", path="/")
        try:
            acct = email_provider.get_account_email()
            if acct:
                email_index_service.clear_user_credentials(acct)
        except Exception:
            pass
        try:
            oauth_manager.disconnect()
        except Exception:
            pass
        try:
            email_provider.reset_connection()
        except Exception:
            pass
        return {"connected": False, "email": None}

    return router
