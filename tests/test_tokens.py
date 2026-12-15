"""Testy tokenów (JWT)."""

from uuid import uuid4

import jwt
import pytest

from app.config import settings
from app.security import tokens
from app.security.tokens import (
    TokenData,
    create_access_token,
    create_password_reset_token,
    decode_access_token,
    decode_password_reset_token,
)


def test_access_token_round_trip() -> None:
    user_id = uuid4()

    assert decode_access_token(create_access_token(user_id, 7)) == TokenData(user_id, 7)


def test_access_token_expires(monkeypatch) -> None:
    monkeypatch.setattr(tokens, "ACCESS_TOKEN_MINUTES", -1)

    assert decode_access_token(create_access_token(uuid4(), 0)) is None


@pytest.mark.parametrize(
    "payload",
    [
        {"aud": "access", "ver": 0, "exp": 9999999999},  # bez sub
        {"sub": "not-a-uuid", "aud": "access", "ver": 0, "exp": 9999999999},
        {"sub": str(uuid4()), "aud": "access", "ver": 0},  # bez exp
        {"sub": str(uuid4()), "ver": 0, "exp": 9999999999},  # bez aud
        {"sub": str(uuid4()), "aud": "access", "exp": 9999999999},  # bez ver
        {"sub": str(uuid4()), "aud": "access", "ver": None, "exp": 9999999999},
    ],
)
def test_access_token_with_bad_payload_is_rejected(payload) -> None:
    token = jwt.encode(payload, settings.jwt_secret.get_secret_value(), "HS256")

    assert decode_access_token(token) is None


def test_password_reset_token_expires(monkeypatch) -> None:
    token = create_password_reset_token(uuid4(), 0)
    assert decode_password_reset_token(token) is not None

    monkeypatch.setattr(tokens, "PASSWORD_RESET_TOKEN_MINUTES", -1)
    assert decode_password_reset_token(create_password_reset_token(uuid4(), 0)) is None
