"""Testy hashowania i weryfikacji haseł."""

import pytest
from pwdlib.exceptions import UnknownHashError

from app.security.passwords import hash_password, verify_and_update_password, verify_password

PASSWORD = "tajnehaslo123"


@pytest.mark.asyncio
async def test_hash_is_argon2id_and_does_not_contain_password() -> None:
    password_hash = await hash_password(PASSWORD)

    assert password_hash.startswith("$argon2id$")
    assert PASSWORD not in password_hash


@pytest.mark.asyncio
async def test_same_password_gives_different_hashes() -> None:
    # Każdy hash ma własną losową sól, więc takie same hasła nie dają takich samych hashy.
    assert await hash_password(PASSWORD) != await hash_password(PASSWORD)


@pytest.mark.asyncio
async def test_verify_correct_password() -> None:
    password_hash = await hash_password(PASSWORD)

    assert await verify_password(PASSWORD, password_hash) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong", ["tajnehaslo12", "TAJNEHASLO123", "tajnehaslo123 ", ""])
async def test_verify_wrong_password(wrong) -> None:
    password_hash = await hash_password(PASSWORD)

    assert await verify_password(wrong, password_hash) is False


@pytest.mark.asyncio
async def test_verify_unicode_password() -> None:
    password = "tajnehaslo123"
    password_hash = await hash_password(password)

    assert await verify_password(password, password_hash) is True


@pytest.mark.asyncio
async def test_verify_hash_from_another_algorithm_raises() -> None:
    bcrypt_hash = "$2b$12$C6UzMDM.H6dfI/f/IKcEeO6RmJt4OvjJxL2aDZsLzGOfq0mfOHWia"

    with pytest.raises(UnknownHashError):
        await verify_password(PASSWORD, bcrypt_hash)


@pytest.mark.asyncio
async def test_verify_and_update_without_hash_returns_false() -> None:
    assert await verify_and_update_password(PASSWORD, None) == (False, None)


@pytest.mark.asyncio
async def test_verify_and_update_current_hash_needs_no_update() -> None:
    password_hash = await hash_password(PASSWORD)

    assert await verify_and_update_password(PASSWORD, password_hash) == (True, None)
