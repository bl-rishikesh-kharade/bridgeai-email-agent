import logging
from fastapi import APIRouter, Request, Response

from app.core.session import resolve_session_account
from app.schemas.agent import (
    AddPreferenceRuleRequest,
    AgentChatRequest,
    AgentChatResponse,
    MarkEmailsReadRequest,
    MarkEmailsReadResponse,
    UpdatePreferencesRequest,
)
from app.services.email_summary import batch_summarize_emails, extract_clean_summary, extract_meeting_url
from app.services.memory_service import DEFAULT_GLOBAL_RUBRIC

logger = logging.getLogger(__name__)


def _build_preferences_payload(mem_service, user_email: str) -> dict:
    empty_profile = {
        "preferred_style": None,
        "focus_topics": None,
        "vip_senders": None,
        "importance_rubric": None,
    }
    rules = mem_service.get_user_rules(user_email) if mem_service else []
    profile = (
        mem_service.get_user_profile(user_email)
        if mem_service and hasattr(mem_service, "get_user_profile")
        else empty_profile
    )
    learned_senders = (
        mem_service.get_top_engaged_senders(user_email, limit=10)
        if mem_service and hasattr(mem_service, "get_top_engaged_senders")
        else []
    )
    return {
        "rules": rules,
        "profile": {**empty_profile, **(profile or {})},
        "default_rubric": DEFAULT_GLOBAL_RUBRIC,
        "learned_senders": learned_senders,
    }


def _serialize_email_option(email, provider, review: dict, fallback_summary: str | None) -> dict:
    return {
        "id": email.id,
        "gmail_url": provider.gmail_url(email),
        "meeting_url": extract_meeting_url(email.body),
        "subject": email.subject,
        "sender": str(email.sender),
        "receiver": str(email.receiver),
        "body_snippet": email.body[:300].strip() if email.body else None,
        "received_at": email.received_at,
        "summary": review.get("summary") or fallback_summary or extract_clean_summary(email.body, subject=email.subject),
        "priority": review.get("priority"),
        "requires_action": review.get("requires_action"),
        "requires_attention": review.get("requires_attention"),
        "action_items": review.get("action_items", []),
    }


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
                "filter_id": request.filter_id,
                "selected_email_id": request.selected_email_id,
                "context_email_ids": request.context_email_ids,
                "history": [turn.model_dump() for turn in request.history],
                "timezone": request.timezone,
                "tz_offset_minutes": request.tz_offset_minutes,
                "email_provider": active_provider,
                "user_email": user_email,
            })
            email_results = result.get("email_results", [])
            reviews_by_email_id = {
                review["email_id"]: review
                for review in result.get("email_reviews", [])
                if review.get("email_id")
            }
            unreviewed = [e for e in email_results if not reviews_by_email_id.get(e.id, {}).get("summary")]
            batch_summaries = batch_summarize_emails(unreviewed) if unreviewed else {}

            return AgentChatResponse(
                response=result.get("response", "I couldn't complete that request."),
                current_email_id=result.get("current_email_id"),
                used_recent_window=result.get("used_recent_window", False),
                auth_required=result.get("auth_required", False),
                suggested_choices=result.get("suggested_choices", []),
                referenced_email_ids=result.get("referenced_email_ids", []),
                email_options=[
                    _serialize_email_option(
                        email,
                        active_provider,
                        reviews_by_email_id.get(email.id, {}),
                        batch_summaries.get(email.id),
                    )
                    for email in email_results
                ],
            )
        except Exception as exc:
            logger.exception("Unexpected error in /agent/chat: %s", exc)
            return AgentChatResponse(
                response="I couldn't complete that request right now. Please try again.",
                auth_required=False,
                email_options=[],
            )

    @router.post("/emails/mark-read", response_model=MarkEmailsReadResponse)
    def mark_emails_read(request: MarkEmailsReadRequest, http_request: Request, http_response: Response):
        active_provider, _ = resolve_session_account(
            request=http_request,
            response=http_response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )
        try:
            count = active_provider.mark_as_read(request.email_ids)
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

    @router.get("/preferences")
    def get_preferences(http_request: Request, http_response: Response):
        _, user_email = resolve_session_account(
            request=http_request,
            response=http_response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )
        mem_service = getattr(chat_service, "memory_service", None)
        return _build_preferences_payload(mem_service, user_email)

    @router.put("/preferences")
    def update_preferences(
        payload: UpdatePreferencesRequest,
        http_request: Request,
        http_response: Response,
    ):
        _, user_email = resolve_session_account(
            request=http_request,
            response=http_response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )
        mem_service = getattr(chat_service, "memory_service", None)
        if mem_service and hasattr(mem_service, "upsert_user_profile"):
            current = mem_service.get_user_profile(user_email) if hasattr(mem_service, "get_user_profile") else {}
            fields = payload.model_fields_set
            mem_service.upsert_user_profile(
                user_email,
                preferred_style=payload.preferred_style if "preferred_style" in fields else current.get("preferred_style"),
                focus_topics=payload.focus_topics if "focus_topics" in fields else current.get("focus_topics"),
                vip_senders=payload.vip_senders if "vip_senders" in fields else current.get("vip_senders"),
                importance_rubric=(
                    payload.importance_rubric if "importance_rubric" in fields else current.get("importance_rubric")
                ),
                replace_empty=True,
            )
        return {"success": True, **_build_preferences_payload(mem_service, user_email)}

    @router.post("/preferences/rules")
    def add_preference_rule(
        payload: AddPreferenceRuleRequest,
        http_request: Request,
        http_response: Response,
    ):
        _, user_email = resolve_session_account(
            request=http_request,
            response=http_response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )
        mem_service = getattr(chat_service, "memory_service", None)
        saved = False
        if mem_service and hasattr(mem_service, "save_user_rule"):
            saved = bool(
                mem_service.save_user_rule(
                    user_email,
                    rule_type=payload.rule_type,
                    target_pattern=payload.target_pattern,
                    priority_level=payload.priority_level,
                )
            )
        return {"success": saved, **_build_preferences_payload(mem_service, user_email)}

    @router.delete("/preferences/rules")
    def delete_preference_rules(
        http_request: Request,
        http_response: Response,
        rule_type: str | None = None,
        target_pattern: str | None = None,
    ):
        _, user_email = resolve_session_account(
            request=http_request,
            response=http_response,
            oauth_manager=oauth_manager,
            fallback_provider=email_provider,
        )
        mem_service = getattr(chat_service, "memory_service", None)
        deleted = 0
        if mem_service:
            if target_pattern:
                deleted = mem_service.delete_user_rule(
                    user_email,
                    rule_type=rule_type,
                    target_pattern=target_pattern,
                )
            else:
                deleted = mem_service.clear_user_rules(user_email)
        return {"success": True, "deleted_count": deleted, **_build_preferences_payload(mem_service, user_email)}

    return router
