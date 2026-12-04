"""Coordinate conversational chat turns with Groq/Gemini models and Python email tools."""

from functools import wraps
import json
import logging
import re
from time import perf_counter
from typing import Any

from google.genai import types

from app.core.config import settings
from app.core.logger import log_event, logger
from app.prompts.agent_system_prompt import build_agent_system_prompt
from app.services.ai_service import (
    AIServiceConfigurationError,
    AgentToolCall,
    agent_turn as gemini_agent_turn,
    analyze_email,
)
from app.services.email_tools import EmailAgentTools, TOOL_DECLARATIONS
from app.services.groq_service import get_groq_service
from app.services.memory_service import memory_service as default_memory_service


MAX_TOOL_CALLS = 5
# Quick workspace shortcuts execute their fixed Gmail tool call without a model round-trip.
QUICK_ACTION_TOOL_CALLS = {
    "important_unread": ("filter_unread_emails", {"filter_id": "important_unread"}),
}

_CHOICES_PATTERN = re.compile(r"\[\[\s*CHOICES\s*:\s*(.*?)\s*\]\]", re.IGNORECASE | re.DOTALL)
_CARD_LIST_LINE_PATTERN = re.compile(r"^(\d+[\.\)]|[\*\-•])\s+")


def _observe_step(name, step):
    @wraps(step)
    def observed(request_context: dict[str, Any]):
        started = perf_counter()
        log_event("chat.step.started", step=name)
        try:
            result = step(request_context)
        except Exception as exc:
            log_event(
                "chat.step.failed",
                level=logging.ERROR,
                step=name,
                duration_ms=round((perf_counter() - started) * 1000, 2),
                error_type=type(exc).__name__,
            )
            raise
        log_event(
            "chat.step.completed",
            step=name,
            result_count=len(result.get("email_results", [])),
            duration_ms=round((perf_counter() - started) * 1000, 2),
        )
        return result

    return observed


class ChatService:
    """Coordinate multi-turn email conversations using Groq (primary) or Gemini (fallback) and Python tools."""

    def __init__(
        self,
        email_provider,
        *,
        analyzer=analyze_email,
        model_turn=gemini_agent_turn,
        memory_service=None,
        max_tool_calls: int = MAX_TOOL_CALLS,
    ):
        self.memory_service = memory_service if memory_service is not None else default_memory_service
        self.toolset = EmailAgentTools(email_provider, analyzer=analyzer, memory_service=self.memory_service)
        self.model_turn = model_turn
        self.max_tool_calls = max_tool_calls

    def _load_user_context(
        self,
        user_email: str,
        raw_msg: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, float], list[dict[str, Any]]]:
        if not self.memory_service:
            return [], [], {}, {}, []
        user_rules: list[dict[str, Any]] = []
        user_profile: dict[str, Any] = {}
        memories: list[dict[str, Any]] = []
        sender_affinity: dict[str, float] = {}
        top_engaged_senders: list[dict[str, Any]] = []
        try:
            user_rules = self.memory_service.get_user_rules(user_email)
        except Exception as exc:
            logger.debug("User rules retrieval skipped: %s", exc)
        if hasattr(self.memory_service, "get_user_profile"):
            try:
                user_profile = self.memory_service.get_user_profile(user_email) or {}
            except Exception as exc:
                logger.debug("User profile retrieval skipped: %s", exc)
        if hasattr(self.memory_service, "get_sender_affinity_map"):
            try:
                sender_affinity = self.memory_service.get_sender_affinity_map(user_email) or {}
            except Exception as exc:
                logger.debug("Sender affinity retrieval skipped: %s", exc)
        if hasattr(self.memory_service, "get_top_engaged_senders"):
            try:
                top_engaged_senders = self.memory_service.get_top_engaged_senders(user_email, limit=8) or []
            except Exception as exc:
                logger.debug("Top engaged senders retrieval skipped: %s", exc)
        if raw_msg:
            try:
                memories = self.memory_service.retrieve_relevant_memories(user_email, raw_msg, limit=3)
            except Exception as exc:
                logger.debug("Memory retrieval skipped: %s", exc)
        return memories, user_rules, user_profile, sender_affinity, top_engaged_senders

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any]:
        """Process one message; the temporary request context is discarded afterward."""
        raw_msg = (request.get("message") or "").strip()
        user_email = request.get("user_email") or "default_user@bridgeai.local"
        memories, user_rules, user_profile, sender_affinity, top_engaged_senders = self._load_user_context(
            user_email, raw_msg
        )

        enriched_request = {
            **request,
            "user_email": user_email,
            "memories": memories,
            "user_rules": user_rules,
            "user_profile": user_profile,
            "sender_affinity": sender_affinity,
            "top_engaged_senders": top_engaged_senders,
        }
        request_context = _observe_step("prepare_request", self._prepare_request)(enriched_request)

        if request_context.get("tool_calls"):
            request_context.update(_observe_step("run_tools", self._run_tools)(request_context))
            if not request_context.get("response") and request_context.get("filter_id") in ("important_unread", "unread"):
                request_context["response"] = self._quick_filter_summary(request_context)

        while not request_context.get("response"):
            request_context.update(_observe_step("ask_model", self._ask_model)(request_context))
            if request_context.get("response") or not request_context.get("tool_calls"):
                break
            request_context.update(_observe_step("run_tools", self._run_tools)(request_context))

        self._finalize_response(request_context)

        if self.memory_service and request_context["response"] and raw_msg and not request.get("skip_memory"):
            self.memory_service.record_turn_async(
                user_email=user_email,
                user_message=raw_msg,
                agent_response=request_context["response"],
            )

        request_context.pop("tool_calls", None)
        request_context.pop("messages", None)
        return request_context

    @staticmethod
    def _quick_filter_summary(request_context: dict[str, Any]) -> str:
        count = len(request_context.get("email_results", []))
        if count:
            qualifier = "important " if request_context.get("filter_id") == "important_unread" else ""
            return f"Found {count} unread {qualifier}email(s)."
        if request_context.get("used_recent_window"):
            return "No unread emails were found in the last 48 hours."
        return "No unread emails were found."

    def _finalize_response(self, request_context: dict[str, Any]) -> None:
        emails = request_context.get("email_results", [])
        resp = request_context.get("response", "")
        cleaned_resp, parsed_choices = self._extract_choices(resp)

        if emails:
            if not cleaned_resp or cleaned_resp == "I couldn't complete that request right now. Please try again.":
                count = len(emails)
                cleaned_resp = f"Here {'is the' if count == 1 else f'are the {count}'} email{'s' if count != 1 else ''} found in your mailbox:"
            else:
                cleaned_resp = self._clean_card_response(cleaned_resp, len(emails))

        referenced_ids = list(request_context.get("referenced_email_ids") or [])
        if referenced_ids and not emails and not parsed_choices:
            parsed_choices = [
                {"label": "Yes, show emails", "prompt": "Yes, show me those emails"},
                {"label": "No, thanks", "prompt": "No thanks, that summary is enough"},
            ]
            if request_context.get("knowledge_older_available"):
                parsed_choices.append({"label": "Check older", "prompt": "Check older emails about this"})

        request_context["response"] = cleaned_resp
        request_context["suggested_choices"] = parsed_choices
        request_context["referenced_email_ids"] = referenced_ids

    @staticmethod
    def _extract_choices(text: str) -> tuple[str, list[dict[str, str]]]:
        if not text:
            return "", []
        choices: list[dict[str, str]] = []
        match = _CHOICES_PATTERN.search(text)
        if match:
            for part in match.group(1).strip().split(";;"):
                item = part.strip()
                if not item:
                    continue
                lbl, prm = item.split("|", 1) if "|" in item else (item, item)
                lbl, prm = lbl.strip()[:60], prm.strip()[:300]
                if lbl and prm:
                    choices.append({"label": lbl, "prompt": prm})
                if len(choices) >= 6:
                    break
        cleaned = _CHOICES_PATTERN.sub("", text).strip()
        return cleaned, choices

    @staticmethod
    def _clean_card_response(text: str, email_count: int) -> str:
        kept_lines = []
        for line in text.strip().split("\n"):
            stripped = line.strip()
            if _CARD_LIST_LINE_PATTERN.match(stripped):
                continue
            if stripped.startswith("**") and ("from " in stripped or "Received" in stripped):
                continue
            if stripped:
                kept_lines.append(line)
        cleaned = "\n".join(kept_lines).strip()
        if not cleaned:
            cleaned = f"Here {'is the' if email_count == 1 else f'are the {email_count}'} email{'s' if email_count != 1 else ''} found in your mailbox:"
        return cleaned

    @staticmethod
    def _prepare_request(request_context: dict[str, Any]) -> dict[str, Any]:
        message = request_context.get("message", "")
        history = (request_context.get("history") or [])[-6:]
        messages = []
        for turn in history:
            role = "model" if turn.get("role") == "assistant" else "user"
            text = (turn.get("text") or "").strip()
            if text:
                messages.append(types.Content(role=role, parts=[types.Part.from_text(text=text)]))
        messages.append(types.Content(role="user", parts=[types.Part.from_text(text=message)]))
        preset = QUICK_ACTION_TOOL_CALLS.get(request_context.get("filter_id"))
        calls = [AgentToolCall(name=preset[0], arguments=preset[1])] if preset else []
        return {
            **request_context,
            "messages": messages,
            "tool_calls": calls,
            "tool_call_count": 0,
            "email_results": [],
            "email_reviews": [],
            "referenced_email_ids": [],
            "suggested_choices": [],
            "knowledge_older_available": False,
        }

    @staticmethod
    def _format_model_failure(exc: Exception, request_context: dict[str, Any]) -> dict[str, Any]:
        emails = request_context.get("email_results", [])
        reviews = request_context.get("email_reviews", [])
        if emails:
            count = len(emails)
            return {
                "response": f"Here {'is the' if count == 1 else f'are the {count}'} email{'s' if count != 1 else ''} found in your mailbox:",
                "tool_calls": [],
            }
        if reviews:
            count = len(reviews)
            return {
                "response": f"Here {'is the review' if count == 1 else f'are the reviews for {count} emails'}:",
                "tool_calls": [],
            }
        if request_context.get("tool_call_count", 0) > 0:
            return {"response": "I checked your mailbox, but didn't find any matching emails.", "tool_calls": []}

        status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        err_str = str(exc)
        if status == 429 or "RESOURCE_EXHAUSTED" in err_str or "rate_limit" in err_str.lower():
            return {
                "response": "The AI provider rate limit or daily free-tier request quota has been reached. Please try again shortly.",
                "tool_calls": [],
            }
        if status in {503, 504} or "UNAVAILABLE" in err_str or "DEADLINE_EXCEEDED" in err_str:
            return {
                "response": "The AI service is temporarily experiencing high server demand or a timeout. Please try sending your message again in a moment.",
                "tool_calls": [],
            }
        return {"response": "I couldn't complete that request right now. Please try again.", "tool_calls": []}

    @staticmethod
    def _normalize_messages_for_gemini(messages: list[Any]) -> list[Any]:
        """Ensure any OpenAI-style dict messages are converted to google.genai types.Content."""
        normalized: list[Any] = []
        for msg in messages:
            if not isinstance(msg, dict):
                normalized.append(msg)
                continue
            role = msg.get("role")
            if role == "assistant":
                parts: list[Any] = []
                if msg.get("content"):
                    parts.append(types.Part.from_text(text=str(msg["content"])))
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except Exception:
                        parsed_args = {}
                    parts.append(types.Part.from_function_call(name=fn.get("name", "tool"), args=parsed_args))
                if parts:
                    normalized.append(types.Content(role="model", parts=parts))
            elif role == "tool":
                normalized.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=f"Tool result: {msg.get('content', '')}")],
                    )
                )
            else:
                text = str(msg.get("content") or "")
                if text:
                    normalized.append(types.Content(role="user", parts=[types.Part.from_text(text=text)]))
        return normalized

    def _ask_model(self, request_context: dict[str, Any]) -> dict[str, Any]:
        enabled = request_context.get("tool_call_count", 0) < self.max_tool_calls
        instruction = build_agent_system_prompt(
            current_email_id=request_context.get("current_email_id"),
            selected_email_id=request_context.get("selected_email_id"),
            context_email_ids=request_context.get("referenced_email_ids") or request_context.get("context_email_ids"),
            timezone_name=request_context.get("timezone"),
            tz_offset_minutes=request_context.get("tz_offset_minutes"),
            memories=request_context.get("memories"),
            user_profile=request_context.get("user_profile"),
            user_rules=request_context.get("user_rules"),
            top_engaged_senders=request_context.get("top_engaged_senders"),
        )
        turn = None
        is_custom_mock = self.model_turn != gemini_agent_turn
        if not is_custom_mock and settings.llm_provider == "groq" and settings.groq_api_key:
            try:
                turn = get_groq_service().agent_turn(
                    request_context.get("messages", []),
                    TOOL_DECLARATIONS,
                    instruction,
                    tools_enabled=enabled,
                )
            except Exception as groq_exc:
                logger.warning("Groq turn failed, falling back to Gemini: %s", groq_exc)

        if turn is None:
            try:
                gemini_messages = (
                    request_context.get("messages", [])
                    if is_custom_mock
                    else self._normalize_messages_for_gemini(request_context.get("messages", []))
                )
                turn = self.model_turn(
                    gemini_messages,
                    TOOL_DECLARATIONS,
                    instruction,
                    tools_enabled=enabled,
                )
            except AIServiceConfigurationError:
                return {"response": "Chat needs AI service. Set GROQ_API_KEY or GEMINI_API_KEY and try again.", "tool_calls": []}
            except Exception as exc:
                logger.warning(
                    "Chat model request failed (error_type=%s, status_code=%s, api_status=%s)",
                    type(exc).__name__,
                    getattr(exc, "code", None) or getattr(exc, "status_code", None),
                    getattr(exc, "status", None),
                )
                return self._format_model_failure(exc, request_context)

        messages = list(request_context.get("messages", []))
        if turn.model_content is not None:
            messages.append(turn.model_content)
        if turn.tool_calls:
            if not enabled:
                return {
                    "messages": messages,
                    "response": "I reached the safe limit for this request. Please try a smaller or more specific request.",
                    "tool_calls": [],
                }
            return {"messages": messages, "tool_calls": turn.tool_calls, "response": ""}
        return {
            "messages": messages,
            "response": turn.text or "I couldn't find a useful answer for that request. Could you rephrase it?",
            "tool_calls": [],
        }

    def _run_tools(self, request_context: dict[str, Any]) -> dict[str, Any]:
        calls = request_context.get("tool_calls", [])
        if not calls:
            return {"response": "I couldn't complete that request safely."}
        messages = list(request_context.get("messages", []))
        results = list(request_context.get("email_results", []))
        reviews = list(request_context.get("email_reviews", []))
        referenced_ids = list(request_context.get("referenced_email_ids", []))
        older_available = bool(request_context.get("knowledge_older_available", False))
        current_id = request_context.get("current_email_id")
        clear_current = False
        used_recent_window = False
        count = request_context.get("tool_call_count", 0)

        for call in calls:
            if count >= self.max_tool_calls:
                return {
                    "messages": messages,
                    "tool_calls": [],
                    "response": "I reached the safe limit for this request. Please try a smaller or more specific request.",
                    "email_results": results,
                    "email_reviews": reviews,
                    "referenced_email_ids": referenced_ids,
                    "knowledge_older_available": older_available,
                    "current_email_id": current_id,
                }
            outcome = self.toolset.execute(call.name, call.arguments, request_context)
            if "error" in outcome.data:
                err = outcome.data.get("error", "")
                if err in (
                    "authorization_expired",
                    "The requested operation is temporarily unavailable. Please try again.",
                ):
                    auth_expired = err == "authorization_expired"
                    error_msg = (
                        "Your Google session has expired. Redirecting you to connect your Google account..."
                        if auth_expired
                        else "I couldn't reach Gmail right now due to a temporary network issue. Please try sending your message again in a moment."
                    )
                    return {
                        "messages": messages,
                        "tool_calls": [],
                        "response": error_msg,
                        "email_results": results,
                        "email_reviews": reviews,
                        "referenced_email_ids": referenced_ids,
                        "knowledge_older_available": older_available,
                        "current_email_id": current_id,
                        "used_recent_window": used_recent_window,
                        "auth_required": auth_expired,
                    }
            count += 1
            used_recent_window = used_recent_window or outcome.used_recent_window
            if outcome.data.get("matched_ids"):
                referenced_ids = list(outcome.data.get("matched_ids") or [])
                older_available = older_available or bool(outcome.data.get("older_available"))
            if call.call_id:
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.call_id,
                    "content": json.dumps(outcome.data, default=str),
                })
            else:
                messages.append(types.Content(role="user", parts=[types.Part.from_function_response(
                    name=call.name, response=outcome.data,
                )]))
            if outcome.emails or outcome.clear_current_email:
                results = outcome.emails
                reviews = outcome.reviews
                current_id = outcome.current_email_id
                clear_current = outcome.clear_current_email
                if outcome.emails:
                    referenced_ids = [e.id for e in outcome.emails]
            elif outcome.reviews:
                reviews = outcome.reviews
            if outcome.current_email_id:
                current_id = outcome.current_email_id
                clear_current = False

        return {
            "messages": messages,
            "tool_calls": [],
            "tool_call_count": count,
            "email_results": results,
            "email_reviews": reviews,
            "referenced_email_ids": referenced_ids,
            "knowledge_older_available": older_available,
            "current_email_id": current_id,
            "clear_current_email": clear_current,
            "used_recent_window": used_recent_window,
            "user_rules": request_context.get("user_rules", []),
            "user_profile": request_context.get("user_profile", {}),
        }


def build_chat_service(email_provider, memory_service=None, **options) -> ChatService:
    """Wire the providers, memory service, and direct Gemini call into the chat coordinator."""
    return ChatService(email_provider, memory_service=memory_service, **options)
