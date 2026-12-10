import logging
from fastapi import APIRouter, Request, Response

from app.core.session import resolve_session_account
from app.schemas.agent import (
    AgentChatRequest,
    AgentChatResponse,
    MarkEmailsReadRequest,
    MarkEmailsReadResponse,
)
from app.services.chat_service import ChatService
from app.services.email_index_service import email_index_service

logger = logging.getLogger(__name__)


def build_router(chat_service, email_provider, oauth_manager=None):
    router = APIRouter(prefix="/agent", tags=["agent"])

    @router.post("/chat", response_model=AgentChatResponse)
    def chat(request: AgentChatRequest, http_request: Request, http_response: Response):
        try:
            active_provider, user_email = resolve_session_account(
                request=http_request,
                response=http_response,
                oauth_manager=oauth_manager,
                fallback_provider=email_provider,
            )

            result = chat_service.handle_request({
                "message": request.message,
                "conversation_id": request.conversation_id,
                "filter_id": request.filter_id,
                "selected_email_id": request.selected_email_id,
                "context_email_ids": request.context_email_ids,
                "history": [turn.model_dump() for turn in request.history],
                "timezone": request.timezone,
                "tz_offset_minutes": request.tz_offset_minutes,
                "email_provider": active_provider,
                "user_email": user_email,
            })
            email_options = result.get("email_options")
            if email_options is None:
                email_options = ChatService._serialize_email_options(
                    result.get("email_results", []),
                    result.get("email_reviews", []),
                    active_provider,
                )

            return AgentChatResponse(
                response=result.get("response", "I couldn't complete that request."),
                conversation_id=result.get("conversation_id") or request.conversation_id,
                current_email_id=result.get("current_email_id"),
                used_recent_window=result.get("used_recent_window", False),
                auth_required=result.get("auth_required", False),
                suggested_choices=result.get("suggested_choices", []),
                referenced_email_ids=result.get("referenced_email_ids", []),
                email_options=email_options,
            )
        except Exception as exc:
            logger.exception("Unexpected error in /agent/chat: %s", exc)
            return AgentChatResponse(
                response="I couldn't complete that request right now. Please try again.",
                conversation_id=request.conversation_id,
                auth_required=False,
                email_options=[],
            )

    @router.get("/conversations/{conversation_id}")
    def get_conversation(conversation_id: str, http_request: Request, http_response: Response):
        _, user_email = resolve_session_account(
            request=http_request,
            response=http_response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )
        mem_service = getattr(chat_service, "memory_service", None)
        messages = (
            mem_service.get_conversation_history_for_ui(user_email, conversation_id)
            if mem_service and hasattr(mem_service, "get_conversation_history_for_ui")
            else []
        )
        return {"conversation_id": conversation_id, "messages": messages}

    @router.post("/emails/mark-read", response_model=MarkEmailsReadResponse)
    def mark_emails_read(request: MarkEmailsReadRequest, http_request: Request, http_response: Response):
        active_provider, user_email = resolve_session_account(
            request=http_request,
            response=http_response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )
        try:
            count = active_provider.mark_as_read(request.email_ids)
            email_index_service.mark_emails_read(user_email, request.email_ids)
            return MarkEmailsReadResponse(success=True, marked_count=count, marked_ids=request.email_ids)
        except Exception as exc:
            logger.exception("Failed to mark emails as read: %s", exc)
            return MarkEmailsReadResponse(success=False, marked_count=0, marked_ids=[])

    @router.post("/memory/clear")
    def clear_memory(http_request: Request, http_response: Response):
        _, user_email = resolve_session_account(
            request=http_request,
            response=http_response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )

        mem_service = getattr(chat_service, "memory_service", None)
        cleared = mem_service.clear_memories(user_email) if mem_service else 0
        return {"success": True, "cleared_count": cleared}

    return router
