"""Google Gemini AI Service handling email analysis and manual function-calling turns."""

import logging
from time import perf_counter, sleep

from google import genai
from google.genai import types

from app.core.config import settings
from app.core.logger import log_event
from app.prompts.analyze_email_prompt import build_analyze_email_prompt
from app.schemas.ai_analysis import AIAnalysis
from app.schemas.llm import AgentToolCall, AgentTurn, LLMConfigurationError


class GeminiService:
    """Manages Google GenAI SDK calls with the single configured Gemini model."""

    def __init__(self, api_key: str | None = None):
        if not api_key and not settings.gemini_api_key:
            raise LLMConfigurationError("Set GEMINI_API_KEY in the local environment to use Gemini.")
        self.client = genai.Client(
            api_key=api_key or settings.gemini_api_key,
            http_options=types.HttpOptions(timeout=int(settings.gemini_timeout * 1000)),
        )

    def _generate_content(self, operation: str, prompt, config=None):
        started = perf_counter()
        model_name = settings.gemini_model
        log_event("model.request.started", operation=operation, model=model_name)
        for attempt in range(2):
            try:
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=config,
                )
                log_event(
                    "model.request.completed",
                    operation=operation,
                    model=model_name,
                    duration_ms=round((perf_counter() - started) * 1000, 2),
                )
                return response
            except Exception as exc:
                status = getattr(exc, "code", None)
                api_status = getattr(exc, "status", None)
                is_transient_503 = (
                    status == 503
                    or api_status == "UNAVAILABLE"
                    or "503" in str(exc)
                    or "UNAVAILABLE" in str(exc)
                )
                if attempt == 0 and is_transient_503:
                    sleep(1.5)
                    continue
                log_event(
                    "model.request.failed",
                    level=logging.ERROR,
                    operation=operation,
                    model=model_name,
                    error_type=type(exc).__name__,
                    status_code=status,
                    api_status=api_status,
                    duration_ms=round((perf_counter() - started) * 1000, 2),
                )
                raise

    def analyze_email(self, subject: str, body: str) -> AIAnalysis:
        body = body[:settings.max_email_body_chars]
        prompt = build_analyze_email_prompt(subject, body)
        response = self._generate_content(
            "email_analysis",
            prompt,
            config={
                "response_mime_type": "application/json",
                "response_schema": AIAnalysis,
            },
        )
        return AIAnalysis.model_validate_json(response.text)

    def agent_turn(
        self,
        messages,
        tool_declarations: list[dict],
        system_instruction: str,
        *,
        tools_enabled: bool = True,
    ) -> AgentTurn:
        """Ask Gemini to answer or request one of the application's declared tools."""
        tools = None
        if tools_enabled:
            declarations = [types.FunctionDeclaration(**item) for item in tool_declarations]
            tools = [types.Tool(function_declarations=declarations)]
        config = types.GenerateContentConfig(
            temperature=settings.gemini_temperature,
            system_instruction=system_instruction,
            tools=tools,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        response = self._generate_content("agent_turn", messages, config)
        candidates = getattr(response, "candidates", None) or []
        model_content = getattr(candidates[0], "content", None) if candidates else None
        calls = []
        for call in (getattr(response, "function_calls", None) or []):
            name = getattr(call, "name", None)
            raw_args = getattr(call, "args", None)
            if isinstance(name, str) and (raw_args is None or isinstance(raw_args, dict)):
                calls.append(AgentToolCall(name=name, arguments=dict(raw_args) if raw_args else {}))
        if calls and model_content is None:
            raise ValueError("Gemini returned tool calls without a model message.")
        text = "" if calls else (getattr(response, "text", None) or "").strip()
        return AgentTurn(text=text, tool_calls=calls, model_content=model_content)


_default_gemini_service: GeminiService | None = None


def get_gemini_service() -> GeminiService:
    global _default_gemini_service
    if _default_gemini_service is None:
        _default_gemini_service = GeminiService()
    return _default_gemini_service


def analyze_email(subject: str, body: str) -> AIAnalysis:
    return get_gemini_service().analyze_email(subject, body)


def agent_turn(
    messages,
    tool_declarations: list[dict],
    system_instruction: str,
    *,
    tools_enabled: bool = True,
) -> AgentTurn:
    return get_gemini_service().agent_turn(
        messages,
        tool_declarations,
        system_instruction,
        tools_enabled=tools_enabled,
    )
