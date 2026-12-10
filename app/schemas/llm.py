"""Shared LLM response and configuration types across provider services."""

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentToolCall:
    name: str
    arguments: dict
    call_id: str | None = None


@dataclass(frozen=True)
class AgentTurn:
    text: str
    tool_calls: list[AgentToolCall]
    model_content: object


class LLMConfigurationError(RuntimeError):
    """Raised when an LLM request is attempted without required API configuration."""
