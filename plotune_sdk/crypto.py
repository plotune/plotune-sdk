"""Tokens, nonces and the two handshake proofs of contract version 2."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def b64url(data: bytes) -> str:
    """base64url without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    """Decode base64url without padding, raising ValueError on bad input."""
    if not isinstance(text, str) or not text or not _TOKEN_RE.match(text):
        raise ValueError("not base64url")
    padding = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + padding)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("not base64url") from exc


def new_token() -> str:
    """A token: 32 random bytes as base64url without padding."""
    return b64url(secrets.token_bytes(32))


def new_nonce() -> str:
    """A nonce: 16 random bytes as base64url without padding."""
    return b64url(secrets.token_bytes(16))


def is_token(value: object) -> bool:
    """True for a token that is at least 32 random bytes, base64url, no padding."""
    if not isinstance(value, str) or "=" in value:
        return False
    try:
        return len(b64url_decode(value)) >= 32
    except ValueError:
        return False


def is_nonce(value: object) -> bool:
    """True for a nonce of exactly 16 bytes encoded as base64url without padding."""
    if not isinstance(value, str) or "=" in value:
        return False
    try:
        return len(b64url_decode(value)) == 16
    except ValueError:
        return False


def proof(token: str, role: str, extension_nonce: str, app_nonce: str) -> str:
    """The proof of one side.  role is ``app`` or ``extension``."""
    message = f"plotune-extension-v2:{role}:{extension_nonce}:{app_nonce}".encode("ascii")
    digest = hmac.new(token.encode("ascii"), message, hashlib.sha256).digest()
    return b64url(digest)


def proof_matches(expected: str, received: object) -> bool:
    """Constant-time comparison of two base64url proofs."""
    if not isinstance(received, str):
        return False
    return hmac.compare_digest(expected.encode("ascii"), received.encode("ascii", "strict"))
