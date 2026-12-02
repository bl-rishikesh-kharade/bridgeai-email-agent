from contextlib import asynccontextmanager
import os
import threading
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from app.api.routes.auth import build_router as build_auth_router
from app.api.routes.agent import build_router as build_agent_router
from app.api.routes.sync import build_router as build_sync_router
from app.api.routes.health import router as health_router
from app.core.config import settings
from app.core.logger import log_event
from app.integrations.email.gmail_provider import GmailEmailProvider, GmailProviderError
from app.integrations.google.oauth import GoogleOAuthManager
from app.services.chat_service import build_chat_service
from app.services.sync_worker import start_local_sync_loop


def create_app():
    oauth = GoogleOAuthManager(settings)
    email_provider = GmailEmailProvider.from_settings(settings, oauth)
    chat_service = build_chat_service(email_provider)
    sync_stop_event = threading.Event()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log_event("application.started", environment=settings.environment)
        sync_thread = None
        if not os.environ.get("VERCEL") and settings.environment != "test":
            sync_thread = start_local_sync_loop(oauth, email_provider, sync_stop_event)
        try:
            yield
        finally:
            sync_stop_event.set()
            if sync_thread and sync_thread.is_alive():
                sync_thread.join(timeout=1.5)
            log_event("application.stopped", environment=settings.environment)

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="A Gmail AI agent with lightweight summary indexing and conversational insights.",
        lifespan=lifespan,
    )

    @app.exception_handler(GmailProviderError)
    async def gmail_provider_error(_request: Request, _exc: GmailProviderError):
        return JSONResponse(status_code=503, content={"detail": "Email provider is unavailable or not authorized."})

    app.include_router(health_router)
    app.include_router(build_auth_router(oauth, email_provider))
    app.include_router(build_agent_router(chat_service, email_provider, oauth_manager=oauth))
    app.include_router(build_sync_router(oauth, email_provider))

    @app.middleware("http")
    async def add_no_cache_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.endswith(".html") or path.startswith("/auth/"):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    static_dir = Path(__file__).parent / "static"
    frontend_dist = Path(__file__).parent.parent / "frontend" / "dist"
    react_ui_dir = frontend_dist if (frontend_dist / "index.html").is_file() else (static_dir / "react-ui")
    if (react_ui_dir / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=react_ui_dir / "assets"), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    def home():
        react_index = react_ui_dir / "index.html"
        return FileResponse(
            react_index,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    return app


app = create_app()


def run():
    import uvicorn
    is_dev = settings.environment != "production"
    uvicorn.run("app.main:app", host="127.0.0.1", port=settings.app_port, reload=is_dev)


if __name__ == "__main__":
    run()

