"""Fernet helpers for encrypting PII (user emails) at rest.

The key is read from the PII_ENCRYPTION_KEY environment variable (loaded from a
local .env if python-dotenv is installed). There is deliberately NO default key:
a missing or malformed key is a hard error.

Generate a key once with:  python scripts/generate_encryption_key.py
"""
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

try:  # python-dotenv is optional here; the env var alone is enough.
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

KEY_ENV_VAR = "PII_ENCRYPTION_KEY"


class EncryptionKeyError(RuntimeError):
    """Raised when the encryption key is missing or invalid."""


def get_fernet() -> Fernet:
    key = os.environ.get(KEY_ENV_VAR, "").strip()
    if not key:
        raise EncryptionKeyError(
            f"{KEY_ENV_VAR} is not set. Run `python scripts/generate_encryption_key.py` "
            "and paste the printed line into your .env file."
        )
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise EncryptionKeyError(
            f"{KEY_ENV_VAR} is not a valid Fernet key (expected 44-char url-safe base64). "
            "Generate a new one with scripts/generate_encryption_key.py."
        ) from exc


def encrypt_email(plaintext: str, fernet: Fernet | None = None) -> str:
    """Encrypt an email; returns a url-safe text token suitable for a TEXT column."""
    f = fernet or get_fernet()
    return f.encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_email(token: str, fernet: Fernet | None = None) -> str:
    """Decrypt a token produced by encrypt_email. Raises EncryptionKeyError on wrong key."""
    f = fernet or get_fernet()
    try:
        return f.decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise EncryptionKeyError(
            "Could not decrypt: the token is corrupt or PII_ENCRYPTION_KEY is not the key "
            "it was encrypted with."
        ) from exc
