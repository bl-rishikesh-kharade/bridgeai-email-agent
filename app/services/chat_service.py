"""Coordinate conversational chat turns with Groq/Gemini models and Python email tools."""

from functools import wraps
import hashlib
import json
import logging
import re
from time import perf_counter
from typing import Any

from google.genai import types

from app.core.config import settings
from app.core.logger import log_event, logger
from app.prompts.agent_system_prompt import build_agent_system_prompt
from app.schemas.llm import AgentToolCall, LLMConfigurationError
from app.services.email_summary import batch_summarize_emails, extract_clean_summary, extract_meeting_url
from app.services.email_tools import EmailAgentTools, TOOL_DECLARATIONS
from app.services.gemini_service import agent_turn as gemini_agent_turn, analyze_email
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
    """Coordinate multi-turn email conversations using a single LLM model, Postgres context/cache, and Python tools."""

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
        conversation_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, float], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        if not self.memory_service:
            return [], {}, [], [], {}
        memories: list[dict[str, Any]] = []
        sender_affinity: dict[str, float] = {}
        top_engaged_senders: list[dict[str, Any]] = []
        conv_messages: list[dict[str, Any]] = []
        active_state: dict[str, Any] = {}

        if conversation_id and hasattr(self.memory_service, "get_conversation_context"):
            try:
                conv_ctx = self.memory_service.get_conversation_context(user_email, conversation_id, limit=16)
                conv_messages = list(conv_ctx.get("messages") or [])
                active_state = dict(conv_ctx.get("active_state") or {})
            except Exception as exc:
                logger.debug("Conversation context retrieval skipped: %s", exc)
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
        return memories, sender_affinity, top_engaged_senders, conv_messages, active_state

    @staticmethod
    def _build_cache_key(
        user_email: str,
        raw_msg: str,
        active_state: dict[str, Any],
        context_ids: list[str],
        *,
        current_email_id: str | None = None,
        selected_email_id: str | None = None,
        timezone_name: str | None = None,
        tz_offset_minutes: int | None = None,
    ) -> str:
        norm_msg = " ".join(raw_msg.lower().split())
        ctx_sig = json.dumps(
            {
                "topic": active_state.get("active_topic"),
                "sender": active_state.get("active_sender"),
                "ids": sorted(str(x) for x in (context_ids or [])),
                "cur": current_email_id,
                "sel": selected_email_id,
                "tz": timezone_name,
                "tzo": tz_offset_minutes,
            },
            sort_keys=True,
        )
        raw_key = f"v3|{user_email.lower()}|{norm_msg}|{ctx_sig}"
        return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:64]

    @staticmethod
    def _serialize_email_options(
        email_results: list[Any],
        email_reviews: list[dict[str, Any]],
        provider: Any,
    ) -> list[dict[str, Any]]:
        if not email_results:
            return []
        reviews_by_id = {
            review["email_id"]: review
            for review in (email_reviews or [])
            if review.get("email_id")
        }
        unreviewed = [e for e in email_results if not reviews_by_id.get(e.id, {}).get("summary")]
        batch_summaries = batch_summarize_emails(unreviewed) if unreviewed else {}
        options = []
        for email in email_results:
            review = reviews_by_id.get(email.id, {})
            gmail_url = None
            if provider and hasattr(provider, "gmail_url"):
                try:
                    gmail_url = provider.gmail_url(email)
                except Exception:
                    gmail_url = None
            options.append({
                "id": email.id,
                "gmail_url": gmail_url,
                "meeting_url": extract_meeting_url(email.body),
                "subject": email.subject,
                "sender": str(email.sender),
                "receiver": str(email.receiver),
                "body_snippet": email.body[:300].strip() if email.body else None,
                "received_at": email.received_at,
                "summary": review.get("summary")
                or batch_summaries.get(email.id)
                or extract_clean_summary(email.body),
                "priority": review.get("priority"),
                "requires_action": review.get("requires_action"),
                "requires_attention": review.get("requires_attention"),
                "action_items": review.get("action_items", []),
            })
        return options

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any]:
        """Process one message; conversation thread & cache live in Postgres."""
        raw_msg = (request.get("message") or "").strip()
        user_email = request.get("user_email") or "default_user@bridgeai.local"
        conversation_id = (request.get("conversation_id") or "").strip() or None
        skip_memory = bool(request.get("skip_memory"))

        memories, sender_affinity, top_engaged_senders, conv_messages, active_state = self._load_user_context(
            user_email, raw_msg, conversation_id=conversation_id,
        )

        effective_history = conv_messages if conv_messages else (request.get("history") or [])
        effective_context_ids = list(request.get("context_email_ids") or []) or list(
            active_state.get("referenced_email_ids") or []
        )
        effective_current_id = request.get("current_email_id") or active_state.get("current_email_id")

        # Fast pre-check delta sync & cache lookup before calling LLM
        provider = request.get("email_provider") or self.toolset.email_provider
        idx_svc = getattr(self.toolset, "index_service", None)
        mailbox_version: str | None = None
        if not skip_memory and idx_svc and hasattr(idx_svc, "is_available") and idx_svc.is_available():
            if hasattr(idx_svc, "sync_label_delta"):
                idx_svc.sync_label_delta(user_email, provider, min_interval_seconds=12)
            if hasattr(idx_svc, "get_mailbox_version"):
                mailbox_version = idx_svc.get_mailbox_version(user_email)

        cache_key = self._build_cache_key(
            user_email,
            raw_msg,
            active_state,
            effective_context_ids,
            current_email_id=effective_current_id,
            selected_email_id=request.get("selected_email_id"),
            timezone_name=request.get("timezone"),
            tz_offset_minutes=request.get("tz_offset_minutes"),
        )
        if (
            not skip_memory
            and not request.get("filter_id")
            and raw_msg
            and self.memory_service
            and hasattr(self.memory_service, "is_available")
            and self.memory_service.is_available()
            and hasattr(self.memory_service, "get_cached_response")
        ):
            cached = self.memory_service.get_cached_response(
                user_email, cache_key, mailbox_version=mailbox_version,
            )
            if cached and cached.get("response"):
                log_event("chat.cache.hit", user_email=user_email)
                cached_ctx = {
                    **request,
                    "user_email": user_email,
                    "conversation_id": conversation_id,
                    "response": cached["response"],
                    "suggested_choices": list(cached.get("suggested_choices") or []),
                    "referenced_email_ids": list(cached.get("referenced_email_ids") or []),
                    "knowledge_older_available": bool(cached.get("knowledge_older_available", False)),
                    "email_results": [],
                    "email_reviews": [],
                    "email_options": [],
                    "current_email_id": cached.get("current_email_id"),
                    "used_recent_window": False,
                    "auth_required": False,
                    "cache_hit": True,
                }
                if conversation_id and hasattr(self.memory_service, "append_conversation_turn"):
                    next_state = {
                        **active_state,
                        "referenced_email_ids": cached_ctx["referenced_email_ids"]
                        or active_state.get("referenced_email_ids")
                        or [],
                    }
                    self.memory_service.append_conversation_turn(
                        user_email,
                        conversation_id,
                        raw_msg,
                        cached_ctx["response"],
                        assistant_metadata={
                            "suggested_choices": cached_ctx["suggested_choices"],
                            "referenced_email_ids": cached_ctx["referenced_email_ids"],
                        },
                        active_state=next_state,
                    )
                return cached_ctx

        enriched_request = {
            **request,
            "user_email": user_email,
            "conversation_id": conversation_id,
            "history": effective_history,
            "context_email_ids": effective_context_ids,
            "current_email_id": effective_current_id,
            "active_state": active_state,
            "memories": memories,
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
        email_options = self._serialize_email_options(
            request_context.get("email_results", []),
            request_context.get("email_reviews", []),
            provider,
        )
        request_context["email_options"] = email_options

        # Cache knowledge-digest answers cleanly in Postgres tied to mailbox_version
        if (
            not skip_memory
            and not request.get("filter_id")
            and not request_context.get("model_failed")
            and not request_context.get("email_results")
            and not request_context.get("auth_required")
            and request_context.get("referenced_email_ids")
            and request_context.get("tool_call_count", 0) > 0
            and request_context.get("response")
            and self.memory_service
            and hasattr(self.memory_service, "is_available")
            and self.memory_service.is_available()
            and hasattr(self.memory_service, "set_cached_response")
        ):
            self.memory_service.set_cached_response(
                user_email,
                cache_key,
                {
                    "response": request_context["response"],
                    "suggested_choices": request_context.get("suggested_choices", []),
                    "referenced_email_ids": request_context.get("referenced_email_ids", []),
                    "knowledge_older_available": bool(request_context.get("knowledge_older_available", False)),
                    "current_email_id": request_context.get("current_email_id"),
                },
                cache_kind="knowledge_digest",
                mailbox_version=mailbox_version,
                ttl_seconds=600,
            )

        if (
            self.memory_service
            and conversation_id
            and request_context.get("response")
            and raw_msg
            and not skip_memory
            and not request_context.get("model_failed")
            and hasattr(self.memory_service, "append_conversation_turn")
        ):
            next_state = {
                "active_topic": request_context.get("active_topic") or active_state.get("active_topic"),
                "active_sender": request_context.get("active_sender") or active_state.get("active_sender"),
                "referenced_email_ids": request_context.get("referenced_email_ids")
                or active_state.get("referenced_email_ids")
                or [],
                "current_email_id": (
                    None
                    if request_context.get("clear_current_email")
                    else (request_context.get("current_email_id") or active_state.get("current_email_id"))
                ),
                "last_intent": request_context.get("last_tool_name") or active_state.get("last_intent"),
            }
            self.memory_service.append_conversation_turn(
                user_email,
                conversation_id,
                raw_msg,
                request_context["response"],
                assistant_metadata={
                    "email_options": email_options,
                    "suggested_choices": request_context.get("suggested_choices", []),
                    "referenced_email_ids": request_context.get("referenced_email_ids", []),
                },
                active_state=next_state,
            )

        if (
            self.memory_service
            and request_context["response"]
            and raw_msg
            and not skip_memory
            and not request_context.get("model_failed")
        ):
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
            if (
                not cleaned_resp
                or request_context.get("model_failed")
                or cleaned_resp == "I couldn't complete that request right now. Please try again."
            ):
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
    def _sanitize_choice_prompt(label: str, prompt: str) -> str:
        clean = prompt.strip()
        if not clean:
            return label
        # Reject raw tool/function-call syntax like show_emails_by_ids({...})
        if re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*\s*\(.*\)$", clean, re.DOTALL):
            return f"Show me {label}" if not label.lower().startswith(("show", "check", "find", "open", "no", "yes")) else label
        # Convert snake_case identifiers like show_recent_hr into natural English
        if " " not in clean and "_" in clean:
            if clean.replace("_", " ").strip().lower() == label.strip().lower():
                return label
            words = [w for w in clean.split("_") if w]
            if words:
                human = " ".join(w if w.isupper() and len(w) <= 5 else w.lower() for w in words)
                return human[0].upper() + human[1:]
        return clean

    @classmethod
    def _extract_choices(cls, text: str) -> tuple[str, list[dict[str, str]]]:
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
                lbl = cls._sanitize_choice_prompt(lbl.strip(), lbl.strip())[:60]
                prm = cls._sanitize_choice_prompt(lbl, prm.strip())[:300]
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
    def _compact_tool_payload_for_llm(data: dict[str, Any]) -> dict[str, Any]:
        """Shrink tool JSON sent back to the LLM so multi-email digests stay well within TPM limits."""
        if not isinstance(data, dict):
            return data

        if "matches" in data and isinstance(data["matches"], list):
            raw_matches = data["matches"]
            max_items = 20
            summary_cap = 260 if len(raw_matches) <= 5 else 130
            compact_matches = []
            for m in raw_matches[:max_items]:
                if not isinstance(m, dict):
                    continue
                s_name = (m.get("sender_name") or "").strip()
                s_email = (m.get("sender_email") or "").strip()
                if s_name and s_email and s_name.lower() not in s_email.lower():
                    sender_str = f"{s_name} <{s_email}>"
                else:
                    sender_str = s_email or s_name
                entry: dict[str, Any] = {
                    "id": m.get("gmail_message_id") or m.get("id"),
                    "from": sender_str[:90],
                    "subject": (m.get("subject") or "")[:120],
                    "date": str(m.get("received_at") or "")[:10],
                    "is_unread": bool(m.get("is_unread")),
                    "summary": (m.get("compact_summary") or m.get("summary") or "")[:summary_cap],
                }
                if m.get("priority") in ("Critical", "High"):
                    entry["priority"] = m.get("priority")
                if m.get("is_automated"):
                    entry["is_automated"] = True
                compact_matches.append(entry)

            out: dict[str, Any] = {
                "source": data.get("source"),
                "count": data.get("count", len(raw_matches)),
                "unread_count": data.get("unread_count"),
                "read_count": data.get("read_count"),
                "older_available": bool(data.get("older_available", False)),
                "matches": compact_matches,
            }
            if data.get("topic_query"):
                out["topic_query"] = data["topic_query"]
            if data.get("sender"):
                out["sender"] = data["sender"]
            if len(raw_matches) > max_items:
                out["omitted_extra_count"] = len(raw_matches) - max_items
            return out

        if "emails" in data and isinstance(data["emails"], list) and len(data["emails"]) > 5:
            raw_emails = data["emails"]
            compact_emails = [
                {
                    "id": em.get("id"),
                    "sender": str(em.get("sender") or "")[:90],
                    "subject": str(em.get("subject") or "")[:120],
                    "date": str(em.get("received_at") or "")[:10],
                    "is_read": bool(em.get("is_read")),
                    "summary": str(em.get("summary") or "")[:130],
                }
                for em in raw_emails[:20]
                if isinstance(em, dict)
            ]
            return {
                **{k: v for k, v in data.items() if k != "emails"},
                "emails": compact_emails,
            }

        return data

    @staticmethod
    def _prepare_request(request_context: dict[str, Any]) -> dict[str, Any]:
        message = request_context.get("message", "")
        history = (request_context.get("history") or [])[-10:]
        messages = []
        for turn in history:
            role = "model" if turn.get("role") == "assistant" else "user"
            text = (turn.get("text") or "").strip()
            if role == "model" and len(text) > 700:
                text = text[:700].rstrip() + "…"
            meta = turn.get("metadata") if isinstance(turn.get("metadata"), dict) else {}
            email_opts = meta.get("email_options") if isinstance(meta, dict) else None
            if role == "model" and email_opts and "[Displayed email cards:" not in text:
                card_list = "; ".join(
                    f"{idx + 1}. \"{str(opt.get('subject', ''))[:70]}\" from {str(opt.get('sender', ''))[:50]} [id:{opt.get('id', '')}]"
                    for idx, opt in enumerate(email_opts[:5])
                    if isinstance(opt, dict) and opt.get("id")
                )
                if card_list:
                    text = f"{text}\n[Displayed email cards: {card_list}]".strip()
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
            "knowledge_matches": [],
            "referenced_email_ids": [],
            "suggested_choices": [],
            "knowledge_older_available": False,
            "last_tool_name": None,
            "active_topic": None,
            "active_sender": None,
            "model_failed": False,
        }

    @staticmethod
    def _format_model_failure(exc: Exception, request_context: dict[str, Any]) -> dict[str, Any]:
        emails = request_context.get("email_results", [])
        reviews = request_context.get("email_reviews", [])
        knowledge_matches = request_context.get("knowledge_matches", [])
        if emails:
            count = len(emails)
            return {
                "response": f"Here {'is the' if count == 1 else f'are the {count}'} email{'s' if count != 1 else ''} found in your mailbox:",
                "tool_calls": [],
                "model_failed": True,
            }
        if reviews:
            count = len(reviews)
            return {
                "response": f"Here {'is the review' if count == 1 else f'are the reviews for {count} emails'}:",
                "tool_calls": [],
                "model_failed": True,
            }
        if knowledge_matches:
            unread = [m for m in knowledge_matches if m.get("is_unread")]
            read_items = [m for m in knowledge_matches if not m.get("is_unread")]
            lines = [
                f"I found {len(knowledge_matches)} matching email(s) "
                f"({len(unread)} unread, {len(read_items)} already read):"
            ]
            ordered = (unread + read_items)[:6]
            for m in ordered:
                status_tag = "Unread" if m.get("is_unread") else "Read"
                sender = m.get("sender_name") or m.get("sender_email") or "Unknown"
                subj = (m.get("subject") or "(no subject)")[:90]
                date_str = str(m.get("received_at") or "")[:10]
                summ = (m.get("compact_summary") or "").strip()[:140]
                date_part = f" ({date_str})" if date_str else ""
                lines.append(f"- **[{status_tag}] {subj}** — {sender}{date_part}: {summ}")
            lines.append("\nWhich emails would you like me to open?")
            return {"response": "\n".join(lines), "tool_calls": [], "model_failed": True}

        status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        err_str = str(exc)
        if status in {413, 429} or "RESOURCE_EXHAUSTED" in err_str or "rate_limit" in err_str.lower():
            return {
                "response": "The AI provider rate limit or daily free-tier request quota has been reached. Please try again shortly.",
                "tool_calls": [],
                "model_failed": True,
            }
        if status in {503, 504} or "UNAVAILABLE" in err_str or "DEADLINE_EXCEEDED" in err_str:
            return {
                "response": "The AI service is temporarily experiencing high server demand or a timeout. Please try sending your message again in a moment.",
                "tool_calls": [],
                "model_failed": True,
            }
        if request_context.get("tool_call_count", 0) > 0:
            return {"response": "I checked your mailbox, but didn't find any matching emails.", "tool_calls": [], "model_failed": True}
        return {"response": "I couldn't complete that request right now. Please try again.", "tool_calls": [], "model_failed": True}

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
            active_state=request_context.get("active_state"),
            timezone_name=request_context.get("timezone"),
            tz_offset_minutes=request_context.get("tz_offset_minutes"),
            memories=request_context.get("memories"),
            top_engaged_senders=request_context.get("top_engaged_senders"),
        )
        is_custom_mock = self.model_turn != gemini_agent_turn
        try:
            if is_custom_mock:
                turn = self.model_turn(
                    request_context.get("messages", []),
                    TOOL_DECLARATIONS,
                    instruction,
                    tools_enabled=enabled,
                )
            elif settings.llm_provider == "groq":
                if not settings.groq_api_key:
                    raise LLMConfigurationError("GROQ_API_KEY is not configured.")
                turn = get_groq_service().agent_turn(
                    request_context.get("messages", []),
                    TOOL_DECLARATIONS,
                    instruction,
                    tools_enabled=enabled,
                )
            else:
                turn = self.model_turn(
                    self._normalize_messages_for_gemini(request_context.get("messages", [])),
                    TOOL_DECLARATIONS,
                    instruction,
                    tools_enabled=enabled,
                )
        except LLMConfigurationError:
            return {"response": "Chat needs AI service. Set GROQ_API_KEY or GEMINI_API_KEY and try again.", "tool_calls": [], "model_failed": True}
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
                    "model_failed": True,
                }
            return {"messages": messages, "tool_calls": turn.tool_calls, "response": ""}
        return {
            "messages": messages,
            "response": turn.text or "I couldn't find a useful answer for that request. Could you rephrase it?",
            "tool_calls": [],
            "model_failed": not bool(turn.text),
        }

    def _run_tools(self, request_context: dict[str, Any]) -> dict[str, Any]:
        calls = request_context.get("tool_calls", [])
        if not calls:
            return {"response": "I couldn't complete that request safely.", "model_failed": True}
        messages = list(request_context.get("messages", []))
        results = list(request_context.get("email_results", []))
        reviews = list(request_context.get("email_reviews", []))
        knowledge_matches = list(request_context.get("knowledge_matches", []))
        referenced_ids = list(request_context.get("referenced_email_ids", []))
        older_available = bool(request_context.get("knowledge_older_available", False))
        current_id = request_context.get("current_email_id")
        clear_current = False
        used_recent_window = False
        last_tool_name = request_context.get("last_tool_name")
        active_topic = request_context.get("active_topic")
        active_sender = request_context.get("active_sender")
        count = request_context.get("tool_call_count", 0)

        for call in calls:
            if count >= self.max_tool_calls:
                return {
                    "messages": messages,
                    "tool_calls": [],
                    "tool_call_count": count,
                    "response": "I reached the safe limit for this request. Please try a smaller or more specific request.",
                    "email_results": results,
                    "email_reviews": reviews,
                    "knowledge_matches": knowledge_matches,
                    "referenced_email_ids": referenced_ids,
                    "knowledge_older_available": older_available,
                    "current_email_id": current_id,
                    "clear_current_email": clear_current,
                    "used_recent_window": used_recent_window,
                    "last_tool_name": last_tool_name,
                    "active_topic": active_topic,
                    "active_sender": active_sender,
                    "model_failed": True,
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
                        "tool_call_count": count,
                        "response": error_msg,
                        "email_results": results,
                        "email_reviews": reviews,
                        "knowledge_matches": knowledge_matches,
                        "referenced_email_ids": referenced_ids,
                        "knowledge_older_available": older_available,
                        "current_email_id": current_id,
                        "clear_current_email": clear_current,
                        "used_recent_window": used_recent_window,
                        "auth_required": auth_expired,
                        "last_tool_name": last_tool_name,
                        "active_topic": active_topic,
                        "active_sender": active_sender,
                        "model_failed": True,
                    }
            count += 1
            last_tool_name = call.name
            if isinstance(call.arguments, dict):
                if call.arguments.get("topic_query"):
                    active_topic = str(call.arguments.get("topic_query")).strip()[:120]
                elif call.arguments.get("query") and call.name == "search_emails":
                    active_topic = str(call.arguments.get("query")).strip()[:120]
                if call.arguments.get("sender"):
                    active_sender = str(call.arguments.get("sender")).strip()[:120]
            used_recent_window = used_recent_window or outcome.used_recent_window
            if outcome.data.get("matches"):
                existing_match_ids = {
                    str(m.get("gmail_message_id") or m.get("id"))
                    for m in knowledge_matches
                    if isinstance(m, dict)
                }
                for m in outcome.data.get("matches") or []:
                    mid = str(m.get("gmail_message_id") or m.get("id")) if isinstance(m, dict) else ""
                    if not mid or mid not in existing_match_ids:
                        if mid:
                            existing_match_ids.add(mid)
                        knowledge_matches.append(m)
            if outcome.data.get("matched_ids"):
                seen_refs = set(referenced_ids)
                for mid in outcome.data.get("matched_ids") or []:
                    if mid not in seen_refs:
                        seen_refs.add(mid)
                        referenced_ids.append(mid)
                older_available = older_available or bool(outcome.data.get("older_available"))
            llm_payload = self._compact_tool_payload_for_llm(outcome.data)
            if call.call_id:
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.call_id,
                    "content": json.dumps(llm_payload, default=str),
                })
            else:
                messages.append(types.Content(role="user", parts=[types.Part.from_function_response(
                    name=call.name, response=llm_payload,
                )]))
            if outcome.emails or outcome.clear_current_email:
                if outcome.emails:
                    seen_em_ids = {e.id for e in results}
                    for em in outcome.emails:
                        if em.id not in seen_em_ids:
                            seen_em_ids.add(em.id)
                            results.append(em)
                    seen_rev_ids = {r.get("email_id") for r in reviews if isinstance(r, dict)}
                    for rev in outcome.reviews:
                        rid = rev.get("email_id") if isinstance(rev, dict) else None
                        if not rid or rid not in seen_rev_ids:
                            if rid:
                                seen_rev_ids.add(rid)
                            reviews.append(rev)
                    referenced_ids = [e.id for e in results]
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
            "knowledge_matches": knowledge_matches,
            "referenced_email_ids": referenced_ids,
            "knowledge_older_available": older_available,
            "current_email_id": current_id,
            "clear_current_email": clear_current,
            "used_recent_window": used_recent_window,
            "last_tool_name": last_tool_name,
            "active_topic": active_topic,
            "active_sender": active_sender,
        }


def build_chat_service(email_provider, memory_service=None, **options) -> ChatService:
    """Wire the providers, memory service, and direct single-model call into the chat coordinator."""
    return ChatService(email_provider, memory_service=memory_service, **options)
