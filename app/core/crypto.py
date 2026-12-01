"""Symmetric encryption utilities for storing OAuth credentials safely at rest."""

import base64
import hashlib
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings
from app.core.logger import logger


def _derive_fernet_key() -> bytes:
    """Derive a valid 32-byte URL-safe base64 Fernet key from config."""
    secret = (settings.token_encryption_key or "").strip()
    if not secret:
        # Local development fallback so desktop mode works without extra setup
        parts = [
            settings.google_client_secret or "",
            settings.database_url or "",
            settings.app_name,
        ]
        secret = "|".join(parts)
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_json(payload: dict[str, Any]) -> str:
    """Encrypt a dictionary into a compact Fernet token string."""
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    fernet = Fernet(_derive_fernet_key())
    return fernet.encrypt(raw).decode("ascii")


def decrypt_json(token: str | None) -> dict[str, Any] | None:
    """Decrypt a Fernet token back into a dictionary, returning None if invalid."""
    if not token:
        return None
    try:
        fernet = Fernet(_derive_fernet_key())
        raw = fernet.decrypt(token.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (InvalidToken, ValueError, TypeError) as exc:
        logger.warning("Could not decrypt stored credentials: %s", exc)
        return None
