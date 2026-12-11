# Uruchomienie projektu i testów

Polecenia są podane dla Windows (PowerShell). Na Linuksie i macOS zamiast
`.venv\Scripts\python` użyj `.venv/bin/python`.

## 1. Wymagania

- **Python 3.14**: na tę wersję jest ustawiony projekt (`target-version` w `pyproject.toml`).
- **Docker Desktop**: PostgreSQL i antywirus ClamAV (`docker-compose.yml`).

  | Kontener                  | Obraz                  | Port na hoście | Zmienna w `.env` |
  |---------------------------|------------------------|----------------|------------------|
  | `jobboard_backend_db`     | `postgres:16`          | `5433`         | `POSTGRES_PORT`  |
  | `jobboard_backend_clamav` | `clamav/clamav:stable` | `3310`         | `CLAMAV_PORT`    |

  Baza stoi na porcie `5433`, bo `5432` zajmuje baza modułu `jobboard`.
  ClamAV potrzebuje około 1,5–3 GB RAM. Przy niskim limicie pamięci w Docker Desktop
  kontener może się restartować.

  Testy nie potrzebują żadnego z tych kontenerów.

## 2. Pierwsza instalacja

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
copy .env.example .env
```

Potem uzupełnij `.env`:

- `POSTGRES_PASSWORD`: dowolne hasło. Kontener bazy ustawia je przy **pierwszym**
  starcie. Późniejsza zmiana w `.env` nie zmienia hasła w istniejącym wolumenie
  (zob. punkt 6, `down -v`).
- `DATABASE_URL`: zamień `<...>` na wartości z `.env`, np.
  `postgresql+asyncpg://jobboard_backend:<hasło>@localhost:5433/jobboard_backend_db`.
  Ta zmienna nie ma wartości domyślnej, więc bez niej aplikacja ani testy nie wystartują.
- `CLAMAV_*`: wartości z `.env.example` pasują do kontenera z `docker-compose.yml`.

**Linie, których nie uzupełniasz, usuń**: pusta wartość (np. `CLAMAV_PORT=`) nadpisuje
wartość domyślną z `app/config.py` pustym napisem.

Opcjonalnie hooki przed commitem (ruff, pyrefly i drobne poprawki plików):
`.venv\Scripts\python -m pre_commit install`.

## 3. Uruchomienie

Każdy proces w osobnym oknie terminala albo po kolei w jednym:

```powershell
docker compose up -d
.venv\Scripts\python -m uvicorn app.main:app --reload
```

Tabele są tworzone automatycznie przy starcie API.

Przy pierwszym starcie ClamAV pobiera bazę sygnatur (około 300 MB), więc jest gotowy
dopiero po kilku minutach. Stan kontenerów:

```powershell
docker compose ps        # ClamAV jest gotowy przy statusie "healthy"
docker compose logs -f clamav
```

Sygnatury zostają w wolumenie `clamav_data`, więc kolejne starty są szybkie.

## 4. Gdzie co działa

| Adres                               | Co                                                    |
|-------------------------------------|-------------------------------------------------------|
| http://127.0.0.1:8000/docs          | Swagger, dokumentacja i ręczne wywoływanie endpointów |
| http://127.0.0.1:8000/api/health    | Stan bazy i ClamAV                                    |
| `localhost:5433`                    | PostgreSQL (dane logowania z `.env`)                  |
| `localhost:3310`                    | clamd (ClamAV) po TCP                                 |

`/api/health` zwraca `200`, gdy baza i ClamAV odpowiadają, a `503`, gdy któreś nie:

```json
{ "status": "ok", "checks": { "database": "ok", "clamav": "ok" } }
```

## 5. Testy

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\python -m pytest tests\test_antivirus.py   # jeden plik
.venv\Scripts\python -m pytest -k clamav                 # testy pasujące do nazwy
```

### Jak są zorganizowane

- `tests/test_health.py` testuje `/api/health`. Sprawdzenia bazy i ClamAV są
  podmienione na fałszywe, więc kontenery nie są potrzebne.
- `tests/test_antivirus.py` testuje klienta ClamAV (`app/antivirus.py`) na atrapie
  serwera clamd uruchamianej w teście. Prawdziwego ClamAV nie potrzebuje.
- Żaden test nie łączy się z bazą ani z prawdziwym ClamAV. Zielone testy nie sprawdzają
  więc połączenia z kontenerami. To sprawdzisz przez `/api/health` przy działającym API.
- Testy importują konfigurację, więc `DATABASE_URL` musi być ustawione (w `.env` albo
  w zmiennej środowiskowej), choć baza nie musi działać.

## 6. Zatrzymanie

```powershell
docker compose stop        # zatrzymuje kontenery, dane zostają
docker compose down        # usuwa kontenery, dane zostają w wolumenach
docker compose down -v     # usuwa też wolumeny: baza od zera, ClamAV pobierze sygnatury ponownie
```

## 7. Typowe problemy

### Przy uruchamianiu aplikacji

| Objaw | Przyczyna i rozwiązanie |
|-------|-------------------------|
| `failed to connect to the docker API` | Uruchom Docker Desktop i poczekaj, aż wystartuje silnik. |
| `ValidationError` z `database_url` przy starcie | Brak `DATABASE_URL` w `.env`. |
| Błąd połączenia z bazą przy starcie API | Kontener `db` nie działa (`docker compose ps`) albo `DATABASE_URL` ma zły port, hasło lub nazwę bazy. |
| `password authentication failed` | Hasło w `.env` zmieniono po pierwszym starcie bazy. Przywróć stare albo `docker compose down -v` (usuwa dane). |
| `/api/health` pokazuje błąd `clamav` | ClamAV jeszcze pobiera sygnatury (poczekaj na `healthy`) albo kontener się restartuje przez brak pamięci (`docker compose logs clamav`). |
| Port 5433, 3310 lub 8000 zajęty | Inny proces już go używa. Zatrzymaj go albo zmień `POSTGRES_PORT` / `CLAMAV_PORT` w `.env` (i `DATABASE_URL`). |

### Przy testach

| Objaw | Przyczyna i rozwiązanie |
|-------|-------------------------|
| `ValidationError` z `database_url` | Brak `.env` albo `DATABASE_URL` w nim. Wystarczy dowolny poprawny adres, baza nie musi działać. |
| `test_connection_refused_raises` trwa około 2 s | Tak działa Windows przy odrzuconym połączeniu. To nie błąd. |
