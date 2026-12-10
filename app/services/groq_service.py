"""Groq AI Service implementing OpenAI-compatible fast inference and tool calling.

Provides sub-second response times (~300-500ms) with proactive, human-like reasoning
specifically designed for responsive conversation and future voice interaction.
"""

import json
import logging
from time import perf_counter
from typing import Any

try:
    from groq import Groq
    HAS_GROQ = True
except ImportError:
    Groq = None
    HAS_GROQ = False

from app.core.config import settings
from app.core.logger import log_event
from app.schemas.llm import AgentToolCall, AgentTurn, LLMConfigurationError


class GroqService:
    """Manages Groq chat completions and function calling with a single primary model."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
    ):
        if not HAS_GROQ or Groq is None:
            raise LLMConfigurationError("The 'groq' package is not installed.")
        self.api_key = api_key or settings.groq_api_key
        if not self.api_key:
            raise LLMConfigurationError("GROQ_API_KEY is not configured.")
        self.client = Groq(api_key=self.api_key)
        self.model = (model or settings.groq_model or "openai/gpt-oss-120b").strip()

    def _convert_tool_declarations(self, tool_declarations: list[dict]) -> list[dict]:
        """Convert standard JSON schemas into OpenAI/Groq function calling format."""
        openai_tools = []
        for tool in tool_declarations:
            openai_tools.append({
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("parameters_json_schema", {}),
                },
            })
        return openai_tools

    def _convert_messages(self, messages: Any, system_instruction: str) -> list[dict]:
        """Convert multi-turn messages (types.Content or OpenAI dicts) into OpenAI message format."""
        formatted_messages: list[dict[str, Any]] = [{"role": "system", "content": system_instruction}]

        for item in messages:
            if isinstance(item, dict):
                formatted_messages.append(item)
                continue
            if hasattr(item, "role") and hasattr(item, "parts"):
                role = "assistant" if item.role == "model" else "user"
                text_parts: list[str] = []
                tool_calls_out: list[dict[str, Any]] = []
                tool_responses_out: list[dict[str, Any]] = []

                for idx, p in enumerate(item.parts):
                    if hasattr(p, "text") and p.text:
                        text_parts.append(p.text)
                    elif hasattr(p, "function_call") and p.function_call is not None:
                        fc = p.function_call
                        fc_name = getattr(fc, "name", None) or "tool"
                        fc_args = getattr(fc, "args", None) or {}
                        fc_id = getattr(fc, "id", None) or f"call_{idx}_{fc_name}"
                        tool_calls_out.append({
                            "id": fc_id,
                            "type": "function",
                            "function": {
                                "name": fc_name,
                                "arguments": json.dumps(fc_args, default=str),
                            },
                        })
                    elif hasattr(p, "function_response") and p.function_response is not None:
                        fr = p.function_response
                        fn_name = getattr(fr, "name", "tool")
                        resp_data = getattr(fr, "response", {})
                        fr_id = getattr(fr, "id", None)
                        if fr_id:
                            tool_responses_out.append({
                                "role": "tool",
                                "tool_call_id": fr_id,
                                "content": json.dumps(resp_data, default=str),
                            })
                        else:
                            text_parts.append(f"Tool {fn_name} returned: {json.dumps(resp_data, default=str)}")

                if tool_calls_out:
                    msg_dict: dict[str, Any] = {
                        "role": "assistant",
                        "content": "\n".join(text_parts) if text_parts else None,
                        "tool_calls": tool_calls_out,
                    }
                    formatted_messages.append(msg_dict)
                elif tool_responses_out:
                    formatted_messages.extend(tool_responses_out)
                else:
                    formatted_messages.append({"role": role, "content": "\n".join(text_parts)})

        return formatted_messages

    @staticmethod
    def _parse_tool_calls(choice_msg: Any) -> list[AgentToolCall]:
        tool_calls: list[AgentToolCall] = []
        for idx, tc in enumerate(getattr(choice_msg, "tool_calls", None) or []):
            raw_args = tc.function.arguments
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except Exception:
                args = {}
            tc_id = getattr(tc, "id", None) or f"call_{idx}_{tc.function.name}"
            tool_calls.append(
                AgentToolCall(name=tc.function.name, arguments=args or {}, call_id=tc_id)
            )
        return tool_calls

    def agent_turn(
        self,
        messages: Any,
        tool_declarations: list[dict],
        system_instruction: str,
        *,
        tools_enabled: bool = True,
    ) -> AgentTurn:
        """Execute one conversational agent turn with the single configured Groq model."""
        groq_messages = self._convert_messages(messages, system_instruction)
        tools = self._convert_tool_declarations(tool_declarations) if tools_enabled else None

        started = perf_counter()
        log_event("groq.request.started", model=self.model)

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": groq_messages,
            "temperature": settings.gemini_temperature,
        }
        if self.model.startswith("openai/gpt-oss"):
            kwargs["reasoning_effort"] = "low"
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        try:
            res = self.client.chat.completions.create(**kwargs)
            duration_ms = round((perf_counter() - started) * 1000, 2)
            log_event("groq.request.completed", model=self.model, duration_ms=duration_ms)

            choice_msg = res.choices[0].message
            content = (choice_msg.content or "").strip()
            tool_calls = self._parse_tool_calls(choice_msg)

            if tool_calls:
                model_content: dict[str, Any] = {
                    "role": "assistant",
                    "content": content or None,
                    "tool_calls": [
                        {
                            "id": tc.call_id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments, default=str),
                            },
                        }
                        for tc in tool_calls
                    ],
                }
            else:
                model_content = {"role": "assistant", "content": content}

            return AgentTurn(
                text=content,
                tool_calls=tool_calls,
                model_content=model_content,
            )
        except Exception as exc:
            duration_ms = round((perf_counter() - started) * 1000, 2)
            log_event(
                "groq.request.failed",
                level=logging.ERROR,
                model=self.model,
                duration_ms=duration_ms,
                error_type=type(exc).__name__,
                reason=str(exc),
            )
            raise


_default_groq_service: GroqService | None = None


def get_groq_service() -> GroqService:
    global _default_groq_service
    if _default_groq_service is None:
        _default_groq_service = GroqService()
    return _default_groq_service
