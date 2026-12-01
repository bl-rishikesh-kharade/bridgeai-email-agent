"""Coordinate one chat request with direct Gemini SDK calls and Python tools."""

import logging
from functools import wraps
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
# The workspace shortcut runs its fixed Gmail operation without a Gemini call.
QUICK_ACTION_TOOL_CALLS = {
    "important_unread": ("filter_unread_emails", {"filter_id": "important_unread"}),
}


def _observe_step(name, step):
    @wraps(step)
    def observed(request_context: dict[str, Any]):
        started = perf_counter()
        log_event("chat.step.started", step=name)
        try:
            result = step(request_context)
        except Exception as exc:
            log_event("chat.step.failed", level=logging.ERROR, step=name,
                      duration_ms=round((perf_counter() - started) * 1000, 2),
                      error_type=type(exc).__name__)
            raise
        log_event("chat.step.completed", step=name,
                  result_count=len(result.get("email_results", [])),
                  duration_ms=round((perf_counter() - started) * 1000, 2))
        return result
    return observed


import re

CONVERSATIONAL_GREETING_PATTERN = re.compile(
    r"^(?:hey(?:\s+there|\s+hi)?|hi(?:\s+there|\s+hey)?|hello(?:\s+there)?|good\s+(?:morning|afternoon|evening)|howdy|greetings|what'?s\s+up|sup)[.!?\s]*$",
    re.IGNORECASE,
)
CONVERSATIONAL_THANKS_PATTERN = re.compile(
    r"^(?:thanks?(?:\s+a\s+lot|\s+so\s+much|\s+you)?|thank\s+you(?:\s+so\s+much|\s+very\s+much)?)[.!?\s]*$",
    re.IGNORECASE,
)


def _check_conversational_fast_path(message: str, *, has_history: bool = False) -> str | None:
    """Return instant response for pure greetings or courtesies without making external LLM calls."""
    cleaned = message.strip()
    if CONVERSATIONAL_GREETING_PATTERN.match(cleaned):
        if has_history:
            return "Hey! What would you like me to check in your emails next?"
        return (
            "Hey! I'm BridgeAI, your private AI email assistant. How can I help with your inbox today?\n\n"
            "Try asking for **unread important** emails, a quick summary of a long message, or anything specific you're looking for."
        )
    if CONVERSATIONAL_THANKS_PATTERN.match(cleaned):
        return "You're very welcome! Let me know if you need anything else with your mailbox."
    return None


class ChatService:
    """Handle one request with direct Gemini calls and ordinary Python functions."""

    def __init__(
        self,
        email_provider,
        *,
        analyzer=analyze_email,
        model_turn=gemini_agent_turn,
        memory_service=None,
        max_tool_calls: int = MAX_TOOL_CALLS,
    ):
        self.toolset = EmailAgentTools(
            email_provider,
            analyzer=analyzer,
        )
        self.model_turn = model_turn
        self.memory_service = memory_service if memory_service is not None else default_memory_service
        self.max_tool_calls = max_tool_calls

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any]:
        """Process one message; the temporary request context is discarded afterward."""
        # Fast path 1: Instant response (<50ms) for pure greetings/courtesies without external LLM network latency
        raw_msg = (request.get("message") or "").strip()
        has_history = bool(request.get("history"))
        fast_resp = _check_conversational_fast_path(raw_msg, has_history=has_history)
        if fast_resp:
            log_event("chat.fast_path_greeting.hit", prompt_message=raw_msg, has_history=has_history)
            return {
                "response": fast_resp,
                "current_email_id": request.get("current_email_id"),
                "email_results": [],
                "email_reviews": [],
                "auth_required": False,
                "used_recent_window": False,
            }

        user_email = request.get("user_email") or "default_user@bridgeai.local"
        memories = []
        user_rules = []
        if self.memory_service:
            try:
                user_rules = self.memory_service.get_user_rules(user_email)
            except Exception as exc:
                logger.debug("User rules retrieval skipped: %s", exc)

        if self.memory_service and raw_msg:
            try:
                memories = self.memory_service.retrieve_relevant_memories(user_email, raw_msg, limit=3)
            except Exception as exc:
                logger.debug("Memory retrieval skipped: %s", exc)

            # Auto-detect preference statements (e.g. "emails from chitkara are not important")
            low_msg = raw_msg.lower()
            if any(phrase in low_msg for phrase in ["not important", "don't include", "dont include", "ignore", "skip", "low priority"]):
                import re
                match = re.search(r"(?:from|emails? from|regarding)\s+([a-zA-Z0-9_\-\.]+)", raw_msg, re.IGNORECASE)
                if match:
                    extracted_target = match.group(1).strip()
                    if extracted_target.lower() not in ["me", "my", "you", "the", "an", "a", "all", "any"]:
                        try:
                            self.memory_service.save_user_rule(
                                user_email=user_email,
                                rule_type="priority_override",
                                target_pattern=extracted_target,
                                priority_level="Low",
                            )
                            # refresh rules
                            user_rules = self.memory_service.get_user_rules(user_email)
                        except Exception as exc:
                            logger.debug("Auto rule save failed: %s", exc)

        enriched_request = dict(request)
        enriched_request["user_email"] = user_email
        enriched_request["memories"] = memories
        enriched_request["user_rules"] = user_rules

        request_context = _observe_step("prepare_request", self._prepare_request)(enriched_request)
        preset_calls = request_context.get("tool_calls", [])
        if preset_calls:
            request_context.update(_observe_step("run_tools", self._run_tools)(request_context))
            if not request_context.get("response") and request_context.get("filter_id") in ("important_unread", "unread"):
                count = len(request_context.get("email_results", []))
                if count:
                    response = f"Found {count} unread {'important ' if request_context.get('filter_id') == 'important_unread' else ''}email(s)."
                elif request_context.get("used_recent_window"):
                    response = "No unread emails were found in the last 48 hours."
                else:
                    response = "No unread emails were found."
                request_context["response"] = response

        while not request_context.get("response"):
            request_context.update(_observe_step("ask_gemini", self._ask_gemini)(request_context))
            if request_context.get("response") or not request_context.get("tool_calls"):
                break
            request_context.update(_observe_step("run_tools", self._run_tools)(request_context))

        emails = request_context.get("email_results", [])
        resp = request_context.get("response", "")
        if emails:
            if not resp or resp == "I couldn't complete that request right now. Please try again.":
                count = len(emails)
                request_context["response"] = f"Here {'is the' if count == 1 else f'are the {count}'} email{'s' if count != 1 else ''} found in your mailbox:"
            else:
                request_context["response"] = self._clean_card_response(resp, len(emails))

        # Record conversation turn into persistent background memory (non-blocking)
        final_resp = request_context.get("response", "")
        if self.memory_service and final_resp and raw_msg and not request.get("skip_memory"):
            self.memory_service.record_turn_async(
                user_email=user_email,
                user_message=raw_msg,
                agent_response=final_resp,
            )

        request_context.pop("tool_calls", None)
        request_context.pop("messages", None)
        return request_context

    @staticmethod
    def _clean_card_response(text: str, email_count: int) -> str:
        import re
        lines = text.strip().split("\n")
        kept_lines = []
        for line in lines:
            stripped = line.strip()
            # Discard numbered list lines (e.g. "1. ...", "2) ...") or bullet points ("* ...", "- ...", "• ...")
            if re.match(r"^(\d+[\.\)]|[\*\-•])\s+", stripped):
                continue
            # Discard lines matching formatted email references like "**Subject** from `sender`..."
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
        # Keep immediate multi-turn context lean (last 6 turns) to preserve follow-ups with low token cost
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
        }

    def _ask_gemini(self, request_context: dict[str, Any]) -> dict[str, Any]:
        enabled = request_context.get("tool_call_count", 0) < self.max_tool_calls
        instruction = build_agent_system_prompt(
            current_email_id=request_context.get("current_email_id"),
            selected_email_id=request_context.get("selected_email_id"),
            memories=request_context.get("memories"),
        )
        turn = None
        # Preferred fast provider (Groq) with automatic Gemini fallback
        # When a custom mock model_turn is injected (e.g. in unit tests), respect it directly.
        is_custom_mock = self.model_turn != gemini_agent_turn
        if not is_custom_mock and settings.llm_provider == "groq" and settings.groq_api_key:
            try:
                groq_svc = get_groq_service()
                turn = groq_svc.agent_turn(
                    request_context.get("messages", []),
                    TOOL_DECLARATIONS,
                    instruction,
                    tools_enabled=enabled,
                )
            except Exception as groq_exc:
                logger.warning("Groq turn failed, falling back to Gemini: %s", groq_exc)

        if turn is None:
            try:
                turn = self.model_turn(
                    request_context.get("messages", []),
                    TOOL_DECLARATIONS,
                    instruction,
                    tools_enabled=enabled,
                )
            except AIServiceConfigurationError:
                return {"response": "Chat needs AI service. Set GROQ_API_KEY or GEMINI_API_KEY and try again.", "tool_calls": []}
            except Exception as exc:
                logger.warning(
                    "Chat model request failed (error_type=%s, status_code=%s, api_status=%s)",
                    type(exc).__name__, getattr(exc, "code", None), getattr(exc, "status", None),
                )
                # If tool results were already obtained, present them directly to the user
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
                    return {
                        "response": "I checked your mailbox, but didn't find any matching emails.",
                        "tool_calls": [],
                    }

                status = getattr(exc, "code", None)
                err_str = str(exc)
                if status == 429 or "RESOURCE_EXHAUSTED" in err_str:
                    return {
                        "response": "The Gemini API rate limit or daily free-tier request quota has been reached. Please check your Google AI Studio plan or try again shortly.",
                        "tool_calls": [],
                    }
                if status in {503, 504} or "UNAVAILABLE" in err_str or "DEADLINE_EXCEEDED" in err_str:
                    return {
                        "response": "The AI service is temporarily experiencing high server demand or timeout on Google's network. Please try sending your message again in a moment.",
                        "tool_calls": [],
                    }
                return {"response": "I couldn't complete that request right now. Please try again.", "tool_calls": []}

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
                    "current_email_id": current_id,
                }
            outcome = self.toolset.execute(call.name, call.arguments, request_context)
            if "error" in outcome.data:
                err = outcome.data.get("error", "")
                auth_expired = (err == "authorization_expired")
                if auth_expired:
                    error_msg = (
                        "Your Google session has expired. Redirecting you to connect your Google account..."
                    )
                else:
                    error_msg = (
                        "I couldn't reach Gmail right now due to a temporary network issue. "
                        "Please try sending your message again in a moment."
                    )
                return {
                    "messages": messages,
                    "tool_calls": [],
                    "response": error_msg,
                    "email_results": results,
                    "email_reviews": reviews,
                    "current_email_id": current_id,
                    "used_recent_window": used_recent_window,
                    "auth_required": auth_expired,
                }
            count += 1
            used_recent_window = used_recent_window or outcome.used_recent_window
            messages.append(types.Content(role="user", parts=[types.Part.from_function_response(
                name=call.name, response=outcome.data,
            )]))
            if outcome.emails or outcome.clear_current_email:
                results = outcome.emails
                reviews = outcome.reviews
                current_id = outcome.current_email_id
                clear_current = outcome.clear_current_email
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
            "current_email_id": current_id,
            "clear_current_email": clear_current,
            "used_recent_window": used_recent_window,
        }


def build_chat_service(email_provider, memory_service=None, **options) -> ChatService:
    """Wire the providers, memory service, and direct Gemini call into the chat coordinator."""
    return ChatService(email_provider, memory_service=memory_service, **options)
