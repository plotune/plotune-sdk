"""Small helpers kept for sources written for SDK 0.1.21."""

from __future__ import annotations

from socket import AF_INET, SOCK_STREAM, socket

from plotune_sdk.log import get_logger


def get_free_port() -> int:
    """A free TCP port on localhost."""
    with socket(AF_INET, SOCK_STREAM) as sock:
        sock.bind(("", 0))
        return sock.getsockname()[1]


AVAILABLE_PORT: int = get_free_port()

__all__ = ["AVAILABLE_PORT", "get_free_port", "get_logger"]
