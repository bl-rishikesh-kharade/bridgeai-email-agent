from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Application
    app_name: str = "BridgeAI Email Agent"
    app_version: str = "2.0.0"
    app_port: int = Field(default=8000, ge=1024, le=65535)
    environment: Literal["development", "test", "production"] = "development"

    # Logging
    log_level: str = "INFO"
    log_file_path: str | None = None

    # Database & Long-term Vector Memory
    database_url: str | None = None
    token_encryption_key: str | None = None
    cron_secret: str | None = None
    email_sync_interval_seconds: int = Field(default=600, ge=60, le=86400)
    email_backfill_batch_size: int = Field(default=100, ge=10, le=200)

    # LLM Provider & AI Models
    llm_provider: Literal["groq", "gemini"] = "gemini"

    # Groq (Optional single model if LLM_PROVIDER=groq)
    groq_api_key: str | None = None
    groq_model: str = Field(default="openai/gpt-oss-120b", min_length=1, max_length=100)

    # Local Free Embeddings (FastEmbed ONNX CPU - BAAI/bge-small-en-v1.5)
    embedding_model: str = Field(default="BAAI/bge-small-en-v1.5", min_length=1, max_length=150)

    # Gemini (Single production model for fast reasoning and tool calling)
    gemini_api_key: str | None = None
    gemini_model: str = Field(default="gemini-3.1-flash-lite", min_length=1, max_length=100)
    gemini_temperature: float = Field(default=0.2, ge=0, le=2)

    # OAuth
    oauth_credentials_path: str = "credentials/credentials.json"
    oauth_token_path: str = "token.json"
    google_client_id: str | None = None
    google_client_secret: str | None = None
    google_redirect_uri: str | None = None
    oauth_scopes: list[str] = [
        "https://www.googleapis.com/auth/gmail.modify",
    ]

    # Timeouts (seconds)
    request_timeout: float = Field(default=30.0, gt=0, le=120)
    gemini_timeout: float = Field(default=15.0, gt=0, le=300)
    max_email_body_chars: int = Field(default=30000, ge=1000, le=100000)

    # Limits
    max_email_list_limit: int = Field(default=100, ge=1, le=500)

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL.")
        return normalized

    @model_validator(mode="after")
    def validate_production_configuration(self):
        if self.environment == "production":
            has_gemini = bool(self.gemini_api_key and self.gemini_api_key.strip())
            has_groq = bool(self.groq_api_key and self.groq_api_key.strip())
            if not has_gemini and not has_groq:
                raise ValueError("Production requires GEMINI_API_KEY or GROQ_API_KEY.")
            if self.llm_provider == "groq" and not has_groq:
                raise ValueError("Production with LLM_PROVIDER=groq requires GROQ_API_KEY.")
            if self.llm_provider == "gemini" and not has_gemini:
                raise ValueError("Production with LLM_PROVIDER=gemini requires GEMINI_API_KEY.")
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

settings = Settings()
