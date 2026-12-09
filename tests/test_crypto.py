import base64
import hashlib
import hmac

import pytest

from plotune_sdk.crypto import (
    b64url,
    b64url_decode,
    is_nonce,
    is_token,
    new_nonce,
    new_token,
    proof,
    proof_matches,
)


def test_token_is_32_bytes_base64url_without_padding():
    token = new_token()
    assert "=" not in token
    assert len(b64url_decode(token)) == 32
    assert is_token(token)


def test_nonce_is_16_bytes():
    nonce = new_nonce()
    assert "=" not in nonce
    assert len(b64url_decode(nonce)) == 16
    assert is_nonce(nonce)


@pytest.mark.parametrize(
    "value",
    ["", "abc", "a" * 42, "with=padding", "not/base64!", None, 5],
)
def test_bad_tokens_are_refused(value):
    assert not is_token(value)


def test_proof_matches_an_independent_hmac():
    token = "a" * 43
    nonce = "b" * 22
    app_nonce = "c" * 22
    expected = b64url(
        hmac.new(
            token.encode("ascii"),
            f"plotune-extension-v2:app:{nonce}:{app_nonce}".encode("ascii"),
            hashlib.sha256,
        ).digest()
    )
    assert proof(token, "app", nonce, app_nonce) == expected


def test_proof_roles_differ():
    token = new_token()
    extension_nonce = new_nonce()
    app_nonce = new_nonce()
    assert proof(token, "app", extension_nonce, app_nonce) != proof(token, "extension", extension_nonce, app_nonce)


def test_proof_comparison_rejects_other_values():
    token = new_token()
    expected = proof(token, "app", new_nonce(), new_nonce())
    assert proof_matches(expected, expected)
    tampered = ("A" if expected[0] != "A" else "B") + expected[1:]
    assert not proof_matches(expected, tampered)
    assert not proof_matches(expected, None)
    assert not proof_matches(expected, 3)


def test_base64url_round_trip():
    data = b"\x00\x01\xfe\xff" * 9
    assert b64url_decode(b64url(data)) == data
    assert base64.urlsafe_b64encode(data).rstrip(b"=").decode() == b64url(data)
