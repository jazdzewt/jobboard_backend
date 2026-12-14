"""Testy tokenów dostępu (JWT)."""

from uuid import uuid4

import jwt
import pytest

from app.config import settings
from app.security import tokens
from app.security.tokens import create_access_token, decode_access_token


def test_access_token_round_trip() -> None:
    user_id = uuid4()

    assert decode_access_token(create_access_token(user_id)) == user_id


def test_access_token_expires(monkeypatch) -> None:
    monkeypatch.setattr(tokens, "ACCESS_TOKEN_MINUTES", -1)

    assert decode_access_token(create_access_token(uuid4())) is None


@pytest.mark.parametrize(
    "payload",
    [
        {"exp": 9999999999},  # bez sub
        {"sub": "not-a-uuid", "exp": 9999999999},
        {"sub": str(uuid4())},  # bez exp
    ],
)
def test_access_token_with_bad_payload_is_rejected(payload) -> None:
    token = jwt.encode(payload, settings.jwt_secret.get_secret_value(), "HS256")

    assert decode_access_token(token) is None
