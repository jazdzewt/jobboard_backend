"""Wspólne funkcje skryptów: kontenery z ``docker-compose.yml`` i czekanie na nie."""

import shutil
import subprocess
import sys
import time
from io import TextIOWrapper
from pathlib import Path
from typing import NoReturn

ROOT = Path(__file__).resolve().parent.parent
DB_CONTAINER = "jobboard_backend_db"
REDIS_CONTAINER = "jobboard_backend_redis"
CLAMAV_CONTAINER = "jobboard_backend_clamav"

# Na Windows przekierowane wyjście używa cp1252, które nie zna polskich znaków
for _stream in (sys.stdout, sys.stderr):
    if isinstance(_stream, TextIOWrapper):
        _stream.reconfigure(encoding="utf-8")


def fail(message: str) -> NoReturn:
    """Wypisuje błąd i kończy skrypt z kodem 1."""
    print(f"BŁĄD: {message}", file=sys.stderr)
    sys.exit(1)


def docker(*args: str) -> subprocess.CompletedProcess:
    """Uruchamia polecenie ``docker`` w katalogu projektu i zwraca wynik bez sprawdzania."""
    return subprocess.run(["docker", *args], cwd=ROOT, capture_output=True, text=True)


def ensure_docker() -> None:
    """Sprawdza, czy Docker jest zainstalowany i działa."""
    if shutil.which("docker") is None:
        fail("nie znaleziono polecenia docker. Zainstaluj Docker Desktop.")
    if docker("info").returncode != 0:
        fail("Docker nie działa. Uruchom Docker Desktop i spróbuj ponownie.")


def compose_up() -> None:
    """Uruchamia w tle wszystkie usługi z ``docker-compose.yml``."""
    print("Uruchamiam kontenery", flush=True)
    if subprocess.run(["docker", "compose", "up", "-d"], cwd=ROOT).returncode != 0:
        fail("docker compose up nie powiódł się")


def _wait_for(name: str, container: str, *command: str, timeout: int = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if docker("exec", container, *command).returncode == 0:
            print(f"{name} gotowy")
            return
        time.sleep(1)
    fail(f"{name} nie odpowiada po {timeout} s (docker logs {container})")


def wait_for_db() -> None:
    """Czeka, aż PostgreSQL przyjmuje połączenia TCP.

    ``-h localhost`` pomija tymczasowy serwer z pierwszej inicjalizacji kontenera,
    który słucha tylko na sockecie i zaraz jest restartowany.
    """
    _wait_for("PostgreSQL", DB_CONTAINER, "pg_isready", "-h", "localhost")


def setup_app_role(database: str | None = None) -> None:
    """Zakłada lub aktualizuje rolę aplikacji (``APP_DB_*``) w działającym kontenerze bazy.

    Potrzebne w bazach sprzed wprowadzenia roli i po zmianie ``APP_DB_PASSWORD``.
    Zmienne czyta z kontenera, więc hasło nie pojawia się na liście procesów.

    Args:
        database: Nazwa bazy; domyślnie ``POSTGRES_DB``.
    """
    script = "/docker-entrypoint-initdb.d/app_role.sql"
    command = f'psql -q -U "$POSTGRES_USER" -d "${{1:-$POSTGRES_DB}}" -f {script}'
    result = docker("exec", DB_CONTAINER, "sh", "-c", command, "sh", database or "")
    if result.returncode != 0:
        fail(f"nie udało się ustawić roli aplikacji w bazie: {result.stderr.strip()}")
    print("Rola aplikacji w bazie gotowa")


def wait_for_redis() -> None:
    """Czeka, aż Redis odpowiada na ``PING``."""
    _wait_for("Redis", REDIS_CONTAINER, "redis-cli", "ping")


def clamav_status() -> str:
    """Zwraca stan kontenera ClamAV: ``starting``, ``healthy`` albo ``unhealthy``."""
    result = docker("inspect", "-f", "{{.State.Health.Status}}", CLAMAV_CONTAINER)
    return result.stdout.strip() or "unknown"
