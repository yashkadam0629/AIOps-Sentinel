from __future__ import annotations

import pytest

from backend.security.authentication import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from backend.utils.exceptions import AuthenticationError


def test_password_hash_roundtrip() -> None:
    hashed = hash_password("correct horse battery")
    assert hashed != "correct horse battery"
    assert verify_password("correct horse battery", hashed)
    assert not verify_password("wrong password", hashed)


def test_short_password_rejected() -> None:
    with pytest.raises(ValueError):
        hash_password("short")


def test_jwt_roundtrip_and_tampering() -> None:
    token = create_access_token("user-1", "approver")
    claims = decode_access_token(token)
    assert claims["sub"] == "user-1" and claims["role"] == "approver"
    with pytest.raises(AuthenticationError):
        decode_access_token(token[:-2] + ("A" if token[-2] != "A" else "B") + token[-1])


def test_expired_token_rejected() -> None:
    token = create_access_token("user-1", "viewer", expires_minutes=-1)
    with pytest.raises(AuthenticationError):
        decode_access_token(token)
