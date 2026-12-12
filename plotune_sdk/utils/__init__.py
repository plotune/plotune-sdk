"""Small helpers."""

from __future__ import annotations

from socket import AF_INET, SOCK_STREAM, socket

from plotune_sdk.log import get_logger


def get_free_port() -> int:
    """A free TCP port on localhost, for method B and for tests."""
    with socket(AF_INET, SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


__all__ = ["get_free_port", "get_logger"]
