from types import SimpleNamespace
import pytest

from app.core.config import Settings
from app.services import groq_service as groq_module
from app.services.groq_service import GroqService


class _FakeRateLimitError(Exception):
    status_code = 429


class _FakeAuthError(Exception):
    status_code = 401


def _fake_completion(text: str = "Here are your unread emails.", tool_calls=None):
    message = SimpleNamespace(content=text, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _build_service(monkeypatch, create_fn, model="qwen/qwen3.8-27b", fallback_model="openai/gpt-oss-120b"):
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create_fn))
    )
    monkeypatch.setattr(groq_module, "HAS_GROQ", True)
    monkeypatch.setattr(groq_module, "Groq", lambda api_key: fake_client)
    return GroqService(api_key="test-groq-key", model=model, fallback_model=fallback_model)


def test_default_groq_models_include_qwen_and_gpt_oss_120b():
    cfg = Settings(_env_file=None)
    assert cfg.groq_model == "qwen/qwen3.8-27b"
    assert cfg.groq_fallback_model == "openai/gpt-oss-120b"


def test_primary_model_succeeds_without_triggering_fallback(monkeypatch):
    called_models = []

    def fake_create(**kwargs):
        called_models.append(kwargs["model"])
        return _fake_completion("Primary reply")

    service = _build_service(monkeypatch, fake_create)
    turn = service.agent_turn(
        messages=[{"role": "user", "content": "Hello"}],
        tool_declarations=[],
        system_instruction="Be concise.",
        tools_enabled=False,
    )

    assert turn.text == "Primary reply"
    assert called_models == ["qwen/qwen3.8-27b"]


def test_falls_back_to_gpt_oss_120b_on_rate_limit_and_parses_tool_calls(monkeypatch):
    called_models = []

    def fake_create(**kwargs):
        called_models.append(kwargs["model"])
        if kwargs["model"] == "qwen/qwen3.8-27b":
            raise _FakeRateLimitError("Rate limit exceeded (429)")
        tc = SimpleNamespace(
            function=SimpleNamespace(
                name="search_emails",
                arguments='{"query": "important"}',
            )
        )
        return _fake_completion(text="", tool_calls=[tc])

    service = _build_service(monkeypatch, fake_create)
    turn = service.agent_turn(
        messages=[{"role": "user", "content": "Find important mails"}],
        tool_declarations=[{"name": "search_emails", "description": "Search", "parameters_json_schema": {}}],
        system_instruction="Use tools.",
        tools_enabled=True,
    )

    assert called_models == ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"]
    assert len(turn.tool_calls) == 1
    assert turn.tool_calls[0].name == "search_emails"
    assert turn.tool_calls[0].arguments == {"query": "important"}


def test_auth_error_does_not_retry_fallback_model(monkeypatch):
    called_models = []

    def fake_create(**kwargs):
        called_models.append(kwargs["model"])
        raise _FakeAuthError("Invalid API Key")

    service = _build_service(monkeypatch, fake_create)
    with pytest.raises(_FakeAuthError):
        service.agent_turn(
            messages=[{"role": "user", "content": "Hi"}],
            tool_declarations=[],
            system_instruction="Be concise.",
            tools_enabled=False,
        )

    assert called_models == ["qwen/qwen3.8-27b"]


def test_raises_after_both_groq_models_fail(monkeypatch):
    called_models = []

    def fake_create(**kwargs):
        called_models.append(kwargs["model"])
        raise RuntimeError("model_not_found: temporarily unavailable")

    service = _build_service(monkeypatch, fake_create)
    with pytest.raises(RuntimeError, match="unavailable"):
        service.agent_turn(
            messages=[{"role": "user", "content": "Hi"}],
            tool_declarations=[],
            system_instruction="Be concise.",
            tools_enabled=False,
        )

    assert called_models == ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"]
