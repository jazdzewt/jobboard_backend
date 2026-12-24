r"""Stawia cały backend: kontenery z ``docker-compose.yml`` i API.

Czeka na PostgreSQL, Redisa i SeaweedFS. O niegotowym ClamAV i niedziałającym module AI
tylko ostrzega: aplikacja wystartuje bez nich, ale nie będzie działać m.in. dodawanie CV.

Użycie (z katalogu projektu, Pythonem z .venv):
    .venv\Scripts\python scripts\start.py               # API z automatycznym przeładowaniem
    .venv\Scripts\python scripts\start.py --no-reload
    .venv\Scripts\python scripts\start.py --port 8002   # domyślnie 8000

Ctrl+C zatrzymuje API. Kontenery działają dalej: ``docker compose stop``.
"""

import argparse
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

from _docker import (
    ROOT,
    clamav_status,
    compose_up,
    ensure_docker,
    fail,
    setup_app_role,
    wait_for_db,
    wait_for_redis,
)

# app.config czyta .env względem bieżącego katalogu
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))


def responds(url: str) -> bool:
    """Sprawdza, czy pod adresem działa serwer HTTP; kod odpowiedzi nie ma znaczenia."""
    try:
        with urllib.request.urlopen(url, timeout=5):
            return True
    except urllib.error.HTTPError:
        return True
    except OSError, ValueError:
        return False


def wait_for_storage(url: str, timeout: int = 60) -> None:
    """Czeka na SeaweedFS, bo API tylko przy starcie tworzy w nim bucket."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if responds(url):
            print("SeaweedFS gotowy")
            return
        time.sleep(1)
    print(f"UWAGA: SeaweedFS ({url}) nie odpowiada po {timeout} s, zapis plików nie zadziała")


def stop(process: subprocess.Popen) -> None:
    """Zatrzymuje proces razem z potomnymi.

    ``uvicorn --reload`` uruchamia właściwy serwer w procesie potomnym.
    """
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()


def main() -> None:
    parser = argparse.ArgumentParser(description="Stawia kontenery i API.")
    parser.add_argument(
        "--no-reload", action="store_true", help="API bez przeładowania po zmianie kodu"
    )
    parser.add_argument("--port", type=int, default=8000, help="port API (domyślnie 8000)")
    args = parser.parse_args()

    try:
        from app.config import settings
    except Exception as e:
        # Sam typ błędu: treść może zawierać wartości z .env.
        fail(f"nie udało się wczytać konfiguracji (app/config.py, .env): {type(e).__name__}")

    ensure_docker()
    compose_up()
    wait_for_db()
    setup_app_role()
    wait_for_redis()
    wait_for_storage(settings.s3_endpoint_url)

    clamav = clamav_status()
    if clamav == "healthy":
        print("ClamAV gotowy")
    else:
        print(f"UWAGA: ClamAV jeszcze nie jest gotowy ({clamav}), pierwszy start trwa kilka minut")
    if responds(settings.ai_base_url):
        print("Moduł AI odpowiada")
    else:
        print(f"UWAGA: moduł AI ({settings.ai_base_url}) nie odpowiada")

    command = [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(args.port)]
    if not args.no_reload:
        command.append("--reload")

    print(
        f"\nAPI:     http://127.0.0.1:{args.port}/api/health  (Swagger pod /docs, gdy API_DOCS=true)"
    )
    print("Mailpit: http://localhost:8025")
    print("Ctrl+C zatrzymuje API.\n", flush=True)

    process = subprocess.Popen(command, cwd=ROOT)
    try:
        code = process.wait()
    except KeyboardInterrupt:
        # Ctrl+C trafia też do uvicorna: dajemy mu chwilę na zamknięcie
        code = 0
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    finally:
        stop(process)
    sys.exit(code)


if __name__ == "__main__":
    main()
