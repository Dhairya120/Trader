"""Encrypt the Kite access token before it touches the database or a file."""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet


def _fernet(secret: str) -> Fernet:
    if not secret:
        raise RuntimeError("APP_SECRET is empty. Set it in .env before storing a Kite token.")
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_token(secret: str, token: str) -> bytes:
    return _fernet(secret).encrypt(token.encode("utf-8"))


def decrypt_token(secret: str, blob: bytes) -> str:
    return _fernet(secret).decrypt(blob).decode("utf-8")
