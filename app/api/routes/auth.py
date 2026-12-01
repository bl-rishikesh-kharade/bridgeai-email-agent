from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from app.core.config import settings
from app.core.session import (
    SESSION_COOKIE_NAME,
    clear_session_cookie,
    decode_session_token,
    encode_session_token,
    is_https_request,
    resolve_session_provider,
    set_session_cookie,
)
from app.integrations.google.oauth import GoogleOAuthError
from app.integrations.email.gmail_provider import GmailEmailProvider, GmailProviderError
from app.services.email_index_service import email_index_service


def build_router(oauth_manager, email_provider):
    router = APIRouter(prefix="/auth", tags=["auth"])

    @router.get("/status")
    def status(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        # 1. Check browser session cookie (Web / Vercel mode)
        auth_cookie = request.cookies.get(SESSION_COOKIE_NAME)
        if auth_cookie:
            token_data = decode_session_token(auth_cookie)
            if token_data:
                cached_email = token_data.get("email")
                try:
                    session_provider, _ = resolve_session_provider(request, response, oauth_manager, email_provider)
                    email_addr = session_provider.get_account_email()
                    return {"connected": True, "email": email_addr}
                except (GoogleOAuthError, GmailProviderError, Exception):
                    if cached_email:
                        return {"connected": True, "email": cached_email}
                    try:
                        return {"connected": True, "email": email_provider.get_account_email()}
                    except Exception:
                        if token_data.get("refresh_token"):
                            return {"connected": True, "email": cached_email or None}
                        return {"connected": False, "email": None}

        # 2. Check local saved authorization (Local Desktop mode)
        if not oauth_manager.has_saved_authorization():
            return {"connected": False, "email": None}
        try:
            return {"connected": True, "email": email_provider.get_account_email()}
        except (GoogleOAuthError, GmailProviderError, Exception):
            try:
                oauth_manager.refresh_credentials()
                email_provider.reset_connection()
                return {"connected": True, "email": email_provider.get_account_email()}
            except Exception:
                if oauth_manager.token_path.is_file():
                    try:
                        import json
                        d = json.loads(oauth_manager.token_path.read_text(encoding="utf-8"))
                        if d.get("refresh_token"):
                            return {"connected": True, "email": d.get("account") or None}
                    except Exception:
                        pass
                return {"connected": False, "email": None}

    @router.get("/login")
    def login(request: Request):
        """Initiate Web OAuth redirect (used in cloud/Vercel environments)."""
        redirect_uri = settings.google_redirect_uri or str(request.url_for("auth_callback"))
        is_https = is_https_request(request)
        if is_https and redirect_uri.startswith("http://"):
            redirect_uri = redirect_uri.replace("http://", "https://", 1)
        try:
            auth_url, code_verifier = oauth_manager.get_authorization_url(redirect_uri)
            response = RedirectResponse(auth_url)
            if code_verifier:
                response.set_cookie(
                    key="bridgeai_code_verifier",
                    value=code_verifier,
                    httponly=True,
                    samesite="lax",
                    secure=is_https,
                    max_age=600,  # 10 minutes
                )
            return response
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to generate authorization URL: {exc}") from exc

    @router.get("/callback", name="auth_callback")
    def callback(code: str, request: Request):
        """Receive Google OAuth callback, store token in session cookie, and redirect directly to home."""
        redirect_uri = settings.google_redirect_uri or str(request.url_for("auth_callback"))
        is_https = is_https_request(request)
        if is_https and redirect_uri.startswith("http://"):
            redirect_uri = redirect_uri.replace("http://", "https://", 1)
        code_verifier = request.cookies.get("bridgeai_code_verifier")
        try:
            token_dict = oauth_manager.exchange_code_for_token(code, redirect_uri, code_verifier=code_verifier)
            # Pre-fetch and cache user email in the token data if not already set
            if not token_dict.get("email"):
                try:
                    creds = oauth_manager.credentials_from_token(token_dict)
                    temp_provider = GmailEmailProvider(service_factory=lambda: oauth_manager.service("gmail", "v1", creds=creds))
                    token_dict["email"] = temp_provider.get_account_email()
                except Exception as exc:
                    import logging
                    logging.getLogger(__name__).warning("Could not fetch user email during callback: %s", exc)

            if token_dict.get("email") and token_dict.get("refresh_token"):
                email_index_service.save_user_credentials(token_dict["email"], token_dict)

            response = RedirectResponse(url="/", status_code=303)
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
            response.delete_cookie("bridgeai_code_verifier", path="/")
            # Persist session with 30-day lifetime
            set_session_cookie(response, token_dict, request)
            return response
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"OAuth authorization failed: {exc}") from exc

    @router.post("/connect")
    def connect(request: Request):
        """Connect Gmail: if in web mode with client ID, return redirect; otherwise run local desktop server."""
        if settings.google_client_id and settings.google_client_secret:
            # Signal frontend to redirect to /auth/login
            return {"connected": False, "redirect": "/auth/login"}
        try:
            return_url = str(request.base_url)
            oauth_manager.connect(return_url=return_url)
            email_addr = email_provider.get_account_email()
            if email_addr and oauth_manager.token_path.is_file():
                try:
                    import json
                    token_dict = json.loads(oauth_manager.token_path.read_text(encoding="utf-8"))
                    if token_dict.get("refresh_token"):
                        email_index_service.save_user_credentials(email_addr, token_dict)
                except Exception:
                    pass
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
