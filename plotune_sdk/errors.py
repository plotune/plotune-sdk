"""Errors that become contract error answers."""

from __future__ import annotations

from plotune_sdk.contract import FIELD_ERROR_MAX, MESSAGE_MAX


class RequestError(Exception):
    """An answer of type error with a contract error code."""

    def __init__(self, code: str, message: str, fields: dict[str, str] | None = None):
        super().__init__(message)
        self.code = code
        self.message = _clip(message, MESSAGE_MAX)
        self.fields = None
        if fields is not None:
            self.fields = {str(key): _clip(str(value), FIELD_ERROR_MAX) for key, value in fields.items()}


def _clip(text: str, maximum: int) -> str:
    return text if len(text) <= maximum else text[: maximum - 1] + "\u2026"


class ProtocolViolation(Exception):
    """A broken protocol; the session closes with 4400."""


class InvalidSettings(RequestError):
    def __init__(self, fields: dict[str, str]):
        super().__init__("invalid_settings", "The settings were not applied", fields)


class Refused(RequestError):
    """Raise from a panel or warning handler: understood, and not done now.

    The app shows *message* (at most 120 characters) to the user.
    """

    def __init__(self, message: str):
        super().__init__("refused", message)
