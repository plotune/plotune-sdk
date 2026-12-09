import os

from plotune_sdk.crypto import is_token
from plotune_sdk.tokenstore import load_or_create_token, load_token, token_file


def test_a_token_is_created_and_kept(tmp_path):
    path = token_file("plotune-test", tmp_path)
    first = load_or_create_token(path)
    assert is_token(first)
    assert path.exists()
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert oct(path.parent.stat().st_mode & 0o777) == "0o700"
    assert load_or_create_token(path) == first
    assert load_token(path) == first


def test_new_token_replaces_the_old_one(tmp_path):
    path = token_file("plotune-test", tmp_path)
    first = load_or_create_token(path)
    second = load_or_create_token(path, new=True)
    assert second != first
    assert load_token(path) == second


def test_a_broken_token_file_is_replaced(tmp_path):
    path = token_file("plotune-test", tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("too-short", encoding="ascii")
    token = load_or_create_token(path)
    assert is_token(token)
    assert token != "too-short"


def test_the_token_is_readable_only_by_the_user(tmp_path):
    path = token_file("plotune-test", tmp_path)
    load_or_create_token(path)
    mode = os.stat(path).st_mode
    assert mode & 0o077 == 0
