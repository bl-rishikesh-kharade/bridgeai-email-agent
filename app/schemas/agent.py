from typing import Literal
from datetime import datetime
from pydantic import BaseModel, Field


ChatFilterId = Literal[
    "important_unread",
]


class ChatHistoryTurn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=4000)


class AgentChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=128)
    filter_id: ChatFilterId | None = None
    selected_email_id: str | None = Field(default=None, max_length=256)
    context_email_ids: list[str] = Field(default_factory=list, max_length=50)
    history: list[ChatHistoryTurn] = Field(default_factory=list, max_length=20)
    timezone: str | None = Field(default=None, max_length=64)
    tz_offset_minutes: int | None = Field(default=None, ge=-840, le=840)


class ChatEmailOption(BaseModel):
    id: str = Field(max_length=256)
    gmail_url: str | None = None
    meeting_url: str | None = None
    subject: str = Field(max_length=1000)
    sender: str = Field(max_length=320)
    receiver: str | None = Field(default=None, max_length=320)
    body_snippet: str | None = Field(default=None, max_length=500)
    received_at: datetime | None = None
    summary: str | None = Field(default=None, max_length=4000)
    priority: Literal["Critical", "High", "Medium", "Low"] | None = None
    requires_action: bool | None = None
    requires_attention: bool | None = None
    action_items: list[str] = Field(default_factory=list, max_length=50)


class SuggestedChoice(BaseModel):
    label: str = Field(min_length=1, max_length=60)
    prompt: str = Field(min_length=1, max_length=300)


class AgentChatResponse(BaseModel):
    response: str
    conversation_id: str | None = None
    current_email_id: str | None = None
    email_options: list[ChatEmailOption] = Field(default_factory=list)
    suggested_choices: list[SuggestedChoice] = Field(default_factory=list)
    referenced_email_ids: list[str] = Field(default_factory=list)
    used_recent_window: bool = False
    auth_required: bool = False


class MarkEmailsReadRequest(BaseModel):
    email_ids: list[str] = Field(min_length=1, max_length=500)


class MarkEmailsReadResponse(BaseModel):
    success: bool
    marked_count: int
    marked_ids: list[str] = Field(default_factory=list)

