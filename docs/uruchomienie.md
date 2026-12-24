# Uruchomienie projektu i testów

Polecenia są podane dla Windows (PowerShell). Na Linuksie i macOS zamiast
`.venv\Scripts\python` użyj `.venv/bin/python`.

## 1. Wymagania

- **Python 3.14**: na tę wersję jest ustawiony projekt (`target-version` w `pyproject.toml`).
- **Docker Desktop**: PostgreSQL, antywirus ClamAV, Redis i magazyn plików SeaweedFS i Mailpit, atrapa poczty (`docker-compose.yml`).

  | Kontener                  | Obraz                  | Port na hoście | Zmienna w `.env` |
  |---------------------------|------------------------|----------------|------------------|
  | `jobboard_backend_db`     | `postgres:16`          | `5433`         | `POSTGRES_PORT`  |
  | `jobboard_backend_clamav` | `clamav/clamav:stable` | `3310`         | `CLAMAV_PORT`    |
  | `jobboard_backend_redis`  | `redis:7-alpine`       | `6380`         | `REDIS_PORT`     |
  | `jobboard_backend_seaweedfs` | `chrislusf/seaweedfs:latest` | `8333` | `S3_PORT`      |
  | `jobboard_backend_mailpit` | `axllent/mailpit:latest` | `1025` (SMTP), `8025` (podgląd) | `MAILPIT_SMTP_PORT`, `MAILPIT_UI_PORT` |

  Baza stoi na porcie `5433`, bo `5432` zajmuje baza modułu `jobboard`.
  Z tego samego powodu Redis stoi na `6380` (`6379` zajmuje Redis modułu `jobboard`).
  Redis trzyma tylko liczniki limitera żądań, czasowe bany adresów IP i godzinne szkice
  CV (między `/api/cvs/process` a `/save`). Nic nie zapisuje na dysk, więc restart
  kontenera zdejmuje wszystkie bany i kasuje niezapisane szkice.
  ClamAV potrzebuje około 1,5–3 GB RAM. Przy niskim limicie pamięci w Docker Desktop
  kontener może się restartować.
  SeaweedFS przechowuje pliki (CV) w wolumenie `seaweedfs_data`. Backend łączy się z nim
  przez API zgodne z S3, więc później można go zamienić na MinIO albo AWS S3 samą zmianą `S3_*`.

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
- `APP_DB_USER`, `APP_DB_PASSWORD`: rola, na której aplikacja łączy się z bazą, bez uprawnień superusera
  (hasło wygeneruj jak `RATE_LIMIT_SECRET`). `scripts/start.py` zakłada ją i aktualizuje jej hasło przy każdym starcie.
- `DATABASE_URL`: zamień `<...>` na wartości z `.env`, np.
  `postgresql+asyncpg://jobboard_backend_app:<APP_DB_PASSWORD>@localhost:5433/jobboard_backend_db`.
  Ta zmienna nie ma wartości domyślnej, więc bez niej aplikacja ani testy nie wystartują.
- `AI_BASE_URL`: adres modułu AI (repozytorium `jobboard`), do którego backend wysyła CV.
  Oba API domyślnie startują na porcie `8000`, więc moduł AI uruchom na innym
  (`--port 8001`). Bez działającego modułu AI dodawanie CV zwraca `503`.
- `AI_API_KEY`: klucz, którym backend uwierzytelnia się w module AI, wygenerowany tak jak
  `RATE_LIMIT_SECRET`. Ta sama wartość musi być w `.env` repozytorium `jobboard`.
  Bez wartości domyślnej, więc bez niego aplikacja ani testy nie wystartują.
- `REDIS_PASSWORD`, `REDIS_URL`: hasło Redisa (wygeneruj jak `RATE_LIMIT_SECRET`) i adres, w którym zamieniasz
  `<REDIS_PASSWORD>` na to hasło. Kontener czyta je przy każdym starcie, więc po zmianie wystarczy
  `docker compose up -d redis` i restart aplikacji.
- `CLAMAV_*`, `REDIS_PORT`, `S3_PORT`, `S3_ENDPOINT_URL`, `S3_BUCKET`: wartości z `.env.example` pasują
  do kontenerów z `docker-compose.yml`. Bucket `S3_BUCKET` API tworzy samo przy starcie.
- `RATE_LIMIT_SECRET`: losowy klucz, którym limiter hashuje adresy IP w Redisie.
  Wygeneruj go poleceniem z komentarza w `.env.example`. Nie ma wartości domyślnej,
  więc bez niego aplikacja ani testy nie wystartują.
- `JWT_SECRET`: losowy klucz podpisujący tokeny logowania, wygenerowany tak samo. Oba klucze muszą mieć
  co najmniej 32 znaki.
  Też nie ma wartości domyślnej. Jego zmiana wylogowuje wszystkich użytkowników.
- `S3_ACCESS_KEY`, `S3_SECRET_KEY`: klucze dostępu do SeaweedFS, wygenerowane tak samo.
  Bez wartości domyślnej, więc bez nich nie wystartuje aplikacja, testy ani kontener `seaweedfs`.
  Kontener czyta je przy każdym starcie, więc po zmianie wystarczy `docker compose up -d seaweedfs`.
- `API_DOCS=true`: włącza Swaggera pod `/docs`. Na produkcji usuń tę linię.
- `MAIL_*`, `FRONTEND_URL`: domyślne wartości pasują do Mailpita. `FRONTEND_URL` to adres frontendu,
  do którego prowadzą linki w mailach (`<FRONTEND_URL>/reset-password#token=...`). Tylko strona spod tego
  adresu może wywoływać API z przeglądarki (CORS).
  Na produkcji ustaw serwer SMTP dostawcy, `MAIL_SECURITY=starttls` (port 587) albo `tls` (465),
  `MAIL_USERNAME`, `MAIL_PASSWORD` i `MAIL_FROM` z własnej domeny. Mailpit niczego nie dostarcza.

**Linie, których nie uzupełniasz, usuń**: pusta wartość (np. `CLAMAV_PORT=`) nadpisuje
wartość domyślną z `app/config.py` pustym napisem.

Opcjonalnie hooki przed commitem (ruff, pyrefly i drobne poprawki plików):
`.venv\Scripts\python -m pre_commit install`.

## 3. Uruchomienie

Wszystko naraz (kontenery i API, `Ctrl+C` zatrzymuje samo API):

```powershell
.venv\Scripts\python scripts\start.py               # opcje: --no-reload, --port 8002
```

Skrypt czeka na bazę, Redisa i SeaweedFS, a o niegotowym ClamAV i module AI tylko ostrzega.
Modułu AI nie uruchamia. To samo ręcznie:

```powershell
docker compose up -d
.venv\Scripts\python -m uvicorn app.main:app --reload
```

Tabele są tworzone automatycznie przy starcie API, ale nowe kolumny w istniejących tabelach już nie.
Jeśli Twoja baza powstała przed zmianą rejestracji (mail „masz już konto”), uruchom raz ten skrypt
(przy działającym kontenerze `db`; bez tego rejestracja na zajęty adres zwraca `500`):

```powershell
Get-Content docs\migracje\004_mail_o_istniejacym_koncie.sql | docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U $POSTGRES_USER -d $POSTGRES_DB'
```

Tak samo, jeśli powstała przed dodaniem panelu admina. **Bez tego skryptu nie działają konta pracodawców ani
wyszukiwanie ofert.** Zawiera też zmianę z `004`, więc wystarczy on sam. Istniejące firmy zostają zatwierdzone:

```powershell
Get-Content docs\migracje\005_panel_admina.sql | docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U $POSTGRES_USER -d $POSTGRES_DB'
```

Starsze skrypty (001–003) są tylko w historii gita, przed commitem `bc86ea0`.

Rolę aplikacji zakłada kontener bazy, ale tylko przy pierwszym starcie z pustym wolumenem. Jeśli baza już
istniała, a nie używasz `start.py`, zrób to raz sam (danych nie zmienia, można powtarzać):

```powershell
docker compose exec db sh -c 'psql -U $POSTGRES_USER -d $POSTGRES_DB -f /docker-entrypoint-initdb.d/app_role.sql'
```

Razem z API działa pętla outboxa (`app/workers/outbox_worker.py`), osobnego procesu nie trzeba.
W tle wysyła do modułu AI i SeaweedFS zmiany zapisane w bazie, np. zamknięcie oferty albo
usunięcie konta, i ponawia je, gdy któryś z nich nie działa. Czekające wpisy są w tabeli `outbox`
(`attempts` to liczba nieudanych prób, `last_error` ostatni błąd). Zaległe pokazuje adminowi
`GET /api/admin/outbox`.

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
| http://127.0.0.1:8000/docs          | Swagger, gdy `API_DOCS=true` w `.env`                 |
| http://127.0.0.1:8000/api/health    | Czy API i jego usługi działają (samo `ok` / `error`)  |
| http://localhost:8025               | Mailpit, podgląd wysłanych maili                      |
| `localhost:5433`                    | PostgreSQL (dane logowania z `.env`)                  |
| `localhost:3310`                    | clamd (ClamAV) po TCP                                 |
| `localhost:6380`                    | Redis (liczniki limitera żądań, bany IP)              |
| `localhost:8333`                    | SeaweedFS, API S3 (klucze `S3_*` z `.env`)            |

Kontenery są dostępne tylko z tego komputera (porty na `127.0.0.1`).

### Reset hasła bez frontendu

1. `POST /api/auth/forgot-password` z e-mailem istniejącego konta.
2. Po chwili mail pojawia się na http://localhost:8025. Skopiuj z linku część po `#token=`.
3. `POST /api/auth/reset-password` z tym tokenem i nowym hasłem. Link działa raz, przez 30 minut.

### Potwierdzanie e-maila bez frontendu

Niepotwierdzone konto może się logować, ale nie może dodać CV ani oferty (403).

1. Po rejestracji mail pojawia się na http://localhost:8025. Skopiuj z linku część po `#token=`.
2. `POST /api/auth/verify-email` z tym tokenem. Link działa 24 godziny; nowy wysyła
   `POST /api/auth/resend-verification` (po zalogowaniu).

### Zakładanie konta admina

Tylko z terminala na maszynie z projektem i `.env` (przy działającym kontenerze `db`), w API nie ma takiego endpointu:

```powershell
.venv\Scripts\python scripts\create_admin_account.py
```

Skrypt pyta o e-mail i hasło (wpisywane znaki nie są widoczne), pokazuje bazę, w której powstanie konto,
i prosi o potwierdzenie. Adres jest od razu potwierdzony. Podaj prawdziwy: przychodzą na niego linki do resetu hasła.
Istniejącego konta skrypt nie zmienia w admina.

### Logowanie w Swaggerze

1. Załóż konto przez `POST /api/accounts/register` (albo `/api/employer/accounts/register`).
2. Zaloguj się przez `POST /api/auth/login` (`{"email": "...", "password": "..."}`)
   i skopiuj `access_token` z odpowiedzi.
3. Kliknij **Authorize** (kłódka w prawym górnym rogu), wklej token (bez słowa `Bearer`)
   i zatwierdź.
4. Swagger dołącza token do kolejnych żądań, np. `GET /api/auth/me`. Token jest ważny
   `ACCESS_TOKEN_MINUTES` minut (60, w `app/resources/constants.py`), potem trzeba zalogować się ponownie.

Nowa firma może dodawać oferty dopiero, gdy zatwierdzi ją admin: `GET /api/admin/companies?status=pending`,
potem `PUT /api/admin/companies/approve/{company_id}`.

`/api/health` zwraca `200`, gdy baza, ClamAV, Redis i SeaweedFS odpowiadają, a `503`, gdy któreś nie.
Które, widać po zalogowaniu na konto admina w `GET /api/admin/health`, razem ze stanem modułu AI.

### Na produkcji

- Przed API postaw nginx według `docker/nginx.example.conf` (HTTPS, limit rozmiaru, nagłówki, prawdziwe IP klienta).
- Uvicorn uruchom z `--proxy-headers --forwarded-allow-ips=<adres nginxa>`, a jego portu nie wystawiaj na zewnątrz.
- Usuń z `.env` linie `API_DOCS` i `DEBUG`, a w `FRONTEND_URL` podaj prawdziwy adres frontendu.

## 5. Testy

```powershell
.venv\Scripts\python scripts\run_tests.py                # wszystkie; argumenty trafiają do pytest
.venv\Scripts\python -m pytest                           # to samo bez skryptu
.venv\Scripts\python -m pytest tests\test_antivirus.py   # jeden plik
.venv\Scripts\python -m pytest -k clamav                 # testy pasujące do nazwy
```

### Jak są zorganizowane

- `tests/test_admin.py` testuje panel admina, w tym to, że każdy jego endpoint odrzuca inne role.
- `tests/test_health.py` testuje `/api/health`. Sprawdzenia bazy i ClamAV są
  podmienione na fałszywe, więc kontenery nie są potrzebne.
- `tests/test_antivirus.py` testuje klienta ClamAV (`app/clients/antivirus.py`) na atrapie
  serwera clamd uruchamianej w teście. Prawdziwego ClamAV nie potrzebuje.
- Redis jest w testach podmieniany na `fakeredis` (fixture `fake_redis` w `tests/conftest.py`),
  osobny i pusty dla każdego testu.
- `tests/test_storage.py` testuje klienta SeaweedFS (`app/clients/storage.py`) na atrapie klienta S3,
  a pozostałe testy dostają atrapę magazynu (fixture `fake_storage`).
- `tests/test_mail.py` testuje klienta poczty na małym serwerze SMTP uruchamianym w teście (bez Mailpita).
- Żaden test nie łączy się z bazą, prawdziwym ClamAV, Redisem ani SeaweedFS. Zielone testy nie sprawdzają
  więc połączenia z kontenerami. To sprawdzisz przez `/api/health` przy działającym API.
- Testy importują konfigurację, więc `DATABASE_URL`, `REDIS_URL`, `AI_API_KEY`, `RATE_LIMIT_SECRET`, `JWT_SECRET`, `S3_ACCESS_KEY` i `S3_SECRET_KEY` muszą być ustawione (w `.env` albo
  w zmiennej środowiskowej), choć baza nie musi działać.

## 6. Zatrzymanie

```powershell
docker compose stop        # zatrzymuje kontenery, dane zostają
docker compose down        # usuwa kontenery, dane zostają w wolumenach
docker compose down -v     # usuwa też wolumeny: baza i pliki w SeaweedFS od zera, ClamAV pobierze sygnatury ponownie
```

## 7. Typowe problemy

### Przy uruchamianiu aplikacji

| Objaw | Przyczyna i rozwiązanie |
|-------|-------------------------|
| `failed to connect to the docker API` | Uruchom Docker Desktop i poczekaj, aż wystartuje silnik. |
| `ValidationError` z `database_url` przy starcie | Brak `DATABASE_URL` w `.env`. |
| `column applications.match_details does not exist` albo błąd ograniczenia `outbox_kind` przy aplikowaniu | Baza sprzed dodania dopasowania do aplikacji. Skrypt `003` jest w historii gita (zob. punkt 3). |
| Rejestracja na zajęty adres zwraca `500`, w logach błąd `outbox_kind` | Uruchom `docs/migracje/004_mail_o_istniejacym_koncie.sql` (zob. punkt 3). |
| Przeglądarka blokuje żądania frontendu (błąd CORS) | `FRONTEND_URL` w `.env` jest inny niż adres, pod którym działa frontend (liczy się też port). |
| `/docs` zwraca 404 | Brak `API_DOCS=true` w `.env`. |
| `column companies.approval_status does not exist` | Uruchom `docs/migracje/005_panel_admina.sql` (zob. punkt 3). |
| `Company is not approved!` (403) | Firmę musi zatwierdzić admin (zob. punkt 4). |
| `/api/health` pokazuje `error` | Która usługa nie działa, pokazuje `/api/admin/health`, a opis błędu jest w logach API. |
| CV i oferty zwracają `503`, a w logach jest `AI service rejected the API key` | `AI_API_KEY` w `.env` backendu i modułu AI są różne. |
| `Email address is not verified!` (403) | Przed dodaniem CV albo oferty trzeba potwierdzić e-mail (zob. punkt 4). |
| Mail z resetem nie przychodzi | Kontener `mailpit` nie działa albo `MAIL_*` są złe: zobacz `last_error` w tabeli `outbox` i logi API. Dla nieistniejącego konta mail celowo nie wychodzi, a odpowiedź jest taka sama. |
| Błąd połączenia z bazą przy starcie API | Kontener `db` nie działa (`docker compose ps`) albo `DATABASE_URL` ma zły port, hasło lub nazwę bazy. |
| `password authentication failed` albo `role … does not exist` | Baza nie ma jeszcze roli `APP_DB_USER` albo ma ona inne hasło niż w `.env`. Uruchom `start.py` albo `app_role.sql` ręcznie (zob. punkt 3). |
| `/api/admin/health` pokazuje błąd `redis` | Kontener `redis` nie działa (`docker compose ps`) albo `REDIS_URL` ma zły port lub hasło. Aplikacja działa dalej, ale limity liczy w pamięci, bez banów, a każde chronione żądanie czeka około 1 s na timeout. |
| `/api/admin/health` pokazuje błąd `clamav` | ClamAV jeszcze pobiera sygnatury (poczekaj na `healthy`) albo kontener się restartuje przez brak pamięci (`docker compose logs clamav`). |
| `/api/admin/health` pokazuje błąd `storage` | Kontener `seaweedfs` nie działa (`docker compose logs seaweedfs`), `S3_ENDPOINT_URL` ma zły port albo klucze `S3_*` w `.env` zmieniono bez restartu kontenera. Gdy SeaweedFS nie działał przy starcie API, bucket nie powstał: zrestartuj API. |
| `S3_ACCESS_KEY is not set in .env` przy `docker compose up` | Brak kluczy `S3_*` w `.env`. Wygeneruj je (zob. punkt 2). |
| Port 5433, 3310, 6380, 8333 lub 8000 zajęty | Inny proces już go używa. Zatrzymaj go albo zmień `POSTGRES_PORT` / `CLAMAV_PORT` / `REDIS_PORT` / `S3_PORT` w `.env` (i `DATABASE_URL` / `REDIS_URL` / `S3_ENDPOINT_URL`). |

### Przy testach

| Objaw | Przyczyna i rozwiązanie |
|-------|-------------------------|
| `ValidationError` z `database_url` | Brak `.env` albo `DATABASE_URL` w nim. Wystarczy dowolny poprawny adres, baza nie musi działać. |
| `ValidationError` z `ai_api_key`, `rate_limit_secret` lub `jwt_secret`: `at least 32 items` | Klucz jest za krótki. Wygeneruj nowy (zob. punkt 2). |
| `ValidationError` z `ai_api_key`, `rate_limit_secret`, `jwt_secret`, `s3_access_key` lub `s3_secret_key` | Brak `AI_API_KEY` / `RATE_LIMIT_SECRET` / `JWT_SECRET` / `S3_ACCESS_KEY` / `S3_SECRET_KEY` w `.env`. Wygeneruj je (zob. punkt 2). |
| `test_connection_refused_raises` trwa około 2 s | Tak działa Windows przy odrzuconym połączeniu. To nie błąd. |
