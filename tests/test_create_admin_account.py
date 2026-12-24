"""Testy skryptu ``scripts/create_admin_account.py`` bez prawdziwej bazy danych."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.exc import IntegrityError

from app.main import app
from app.models.domain import UserEntity, UserRole
from scripts import create_admin_account as script

EMAIL = "admin@example.com"
PASSWORD = "tajnehaslo123"


@pytest.fixture
def db(monkeypatch) -> MagicMock:
    """Podmienia bazę używaną przez skrypt; podany e-mail jest wolny."""
    session = MagicMock()
    session.scalar = AsyncMock(return_value=False)
    session.commit = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    engine = MagicMock()
    engine.dispose = AsyncMock()
    monkeypatch.setattr(script, "AsyncSessionLocal", factory)
    monkeypatch.setattr(script, "engine", engine)
    monkeypatch.setattr(script, "init_db", AsyncMock())
    return session


@pytest.fixture
def terminal(monkeypatch):
    """Ustawia odpowiedzi wpisywane w terminalu."""

    def answer(email=EMAIL, password=PASSWORD, repeated=None, confirm="y", tty=True) -> None:
        texts = iter([email, confirm])
        secrets = iter([password, password if repeated is None else repeated])
        monkeypatch.setattr("builtins.input", lambda _: next(texts))
        monkeypatch.setattr(script, "getpass", lambda _: next(secrets))
        monkeypatch.setattr("sys.stdin", MagicMock(isatty=lambda: tty))

    return answer


def test_create_admin_saves_verified_admin(db, terminal, capsys) -> None:
    terminal(email="  Admin@Example.COM ")

    assert script.main([]) == 0

    # Jedyny zapis to konto, więc nie jest zlecany żaden mail.
    db.add.assert_called_once()
    user = db.add.call_args.args[0]
    assert isinstance(user, UserEntity)
    assert user.email == EMAIL
    assert user.role is UserRole.ADMIN
    assert user.email_verified_at is not None
    assert user.password_hash.startswith("$argon2")
    db.commit.assert_awaited_once()
    assert PASSWORD not in "".join(capsys.readouterr())


@pytest.mark.parametrize(
    "answers",
    [
        {"email": "not-an-email"},
        {"password": "x"},
        {"repeated": "innehaslo123"},
        {"confirm": ""},
        {"tty": False},
    ],
)
def test_create_admin_rejects_bad_input(db, terminal, capsys, answers) -> None:
    terminal(**answers)

    assert script.main([]) == 1

    db.add.assert_not_called()
    db.commit.assert_not_awaited()
    assert capsys.readouterr().err


def test_create_admin_does_not_change_existing_account(db, terminal, capsys) -> None:
    db.scalar.return_value = True
    terminal()

    assert script.main([]) == 1

    db.add.assert_not_called()
    db.commit.assert_not_awaited()
    assert "already exists" in capsys.readouterr().err


def test_create_admin_race_on_unique_email(db, terminal, capsys) -> None:
    db.commit.side_effect = IntegrityError("INSERT", {}, Exception("duplicate key"))
    terminal()

    assert script.main([]) == 1
    assert "already exists" in capsys.readouterr().err


def test_create_admin_database_down(db, terminal, capsys) -> None:
    db.scalar.side_effect = ConnectionRefusedError()
    terminal()

    assert script.main([]) == 1
    assert "Database error" in capsys.readouterr().err


def test_password_cannot_be_passed_as_argument() -> None:
    with pytest.raises(SystemExit):
        script.main(["--password", PASSWORD])


def test_api_has_no_admin_creation_endpoint() -> None:
    # Panel admina (``/api/admin``) zarządza tylko istniejącymi kontami, niczego nie zakłada.
    paths = app.openapi()["paths"]
    assert not [path for path, methods in paths.items() if "admin" in path and "post" in methods]
