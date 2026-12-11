"""The token of method B, kept in the user's data folder.

The file is readable only by the user (mode 0600, folder 0700).  A token is
never written into a workspace, a log or a URL.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from platformdirs import user_data_dir

from plotune_sdk.crypto import is_token, new_token


def default_data_dir(extension_id: str) -> Path:
    return Path(user_data_dir(extension_id, "Plotune"))


def token_file(extension_id: str, data_dir: os.PathLike | str | None = None) -> Path:
    root = Path(data_dir) if data_dir is not None else default_data_dir(extension_id)
    return root / "token"


def load_token(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return value if is_token(value) else None


def write_token(path: Path, token: str) -> None:
    """Write a token atomically and make it readable only by the user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, temporary = tempfile.mkstemp(prefix=".token-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(token + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_or_create_token(path: Path, new: bool = False) -> str:
    """Return the stored token, making one at the first start or with *new*."""
    if not new:
        existing = load_token(path)
        if existing is not None:
            try:
                os.chmod(path, 0o600)
                os.chmod(path.parent, 0o700)
            except OSError:
                pass
            return existing
    token = new_token()
    write_token(path, token)
    return token
