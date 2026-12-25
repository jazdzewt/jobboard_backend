# JobBoard backend – architektura i przepływy danych

Moduł biznesowy JobBoard. Odpowiada za konta kandydatów i pracodawców, logowanie, profile firm, pliki CV, oferty pracy, ich publiczne wyszukiwanie i aplikacje kandydatów. Analizę treści (atrybuty CV i ofert, moderacja, dopasowania, wyszukiwarka) wykonuje osobny **moduł AI** (repozytorium `jobboard`), z którym backend rozmawia po HTTP.

**Stack:** FastAPI, SQLAlchemy (async) + PostgreSQL, Redis (limity żądań i szkice), SeaweedFS przez API S3 (pliki CV), ClamAV (antywirus), SMTP (poczta), JWT + Argon2 (logowanie).

---

## 1. Struktura projektu

```
jobboard_backend/
├── app/
│   ├── main.py                  # Punkt wejścia FastAPI, lifespan, rejestracja routerów
│   ├── config.py                # Ustawienia (pydantic-settings, czyta .env)
│   ├── database.py              # Silnik async, sesje, Base, init_db()
│   ├── dependencies.py          # Zasoby z app.state, get_current_user, require_role
│   ├── api/
│   │   ├── validation.py        # Blacklista, typ i rozmiar plików, antywirus
│   │   └── routes/
│   │       ├── auth.py          # /api/auth – logowanie, hasła, potwierdzanie e-maila
│   │       ├── user_accounts.py # /api/accounts – konto i profil kandydata
│   │       ├── employer_accounts.py # /api/employer/accounts – konto pracodawcy, firma, logo
│   │       ├── user_cvs.py      # /api/cvs – CV kandydata
│   │       ├── employer_offers.py # /api/employer/offers – oferty pracodawcy
│   │       ├── user_offers.py   # /api/offers – publiczne wyszukiwanie i podgląd
│   │       ├── user_applications.py     # /api/applications – aplikacje kandydata
│   │       ├── employer_applications.py # /api/employer/applications – aplikacje dla pracodawcy
│   │       ├── constants.py     # /api/constants – limity, listy wartości, miasta
│   │       ├── admin.py         # /api/admin – konta, firmy, historia działań, stan modułów
│   │       └── health.py        # /api/health – działa albo nie, dla monitoringu
│   ├── clients/                 # Klienci usług zewnętrznych
│   │   ├── ai_module.py         # Moduł AI (httpx)
│   │   ├── antivirus.py         # ClamAV (protokół clamd po TCP)
│   │   ├── mail.py              # SMTP (aiosmtplib)
│   │   └── storage.py           # Magazyn plików S3 (aiobotocore)
│   ├── models/
│   │   ├── domain.py            # Modele SQLAlchemy (tabele)
│   │   └── schemas.py           # Modele Pydantic (żądania i odpowiedzi API)
│   ├── security/
│   │   ├── passwords.py         # Hashowanie haseł (Argon2)
│   │   ├── tokens.py            # Tokeny JWT: dostęp, reset hasła, potwierdzenie e-maila
│   │   ├── rate_limit.py        # Limity na IP i na konto, bany IP
│   │   ├── request_limit.py     # Limit rozmiaru żądania (413)
│   │   └── headers.py           # Nagłówki bezpieczeństwa odpowiedzi
│   ├── services/                # Logika biznesowa, wywoływana przez routery
│   │   ├── accounts.py          # Wspólne zakładanie i usuwanie kont
│   │   ├── candidates.py, companies.py  # Profile i usuwanie kont danej roli
│   │   ├── passwords.py, email_verification.py, mails.py
│   │   ├── cvs.py               # CV: lista, process, save, atrybuty, usuwanie
│   │   ├── employer_offers.py   # Oferty: lista z liczbą aplikacji, process, save, edycja, przedłużanie, zamykanie
│   │   ├── offer_search.py      # Publiczne wyszukiwanie i podgląd
│   │   ├── applications.py      # Aplikacje: odpowiedzi, statusy, plik CV
│   │   ├── admin.py             # Blokady, decyzje o firmach, historia, zaległe zadania
│   │   ├── health.py            # Sprawdzanie bazy, ClamAV, Redisa i magazynu
│   │   ├── outbox.py            # Dodawanie wpisów do outboxa
│   │   ├── ai_errors.py         # Błędy modułu AI → odpowiedzi HTTP
│   │   ├── ai_constants.py      # Stałe z modułu AI z cache w Redisie
│   │   └── cities.py            # Lista miast i podpowiedzi
│   ├── validators/              # Blacklista słów za interfejsem base.py
│   ├── workers/
│   │   └── outbox_worker.py     # Pętla w tle: synchronizacja i maile
│   └── resources/
│       ├── constants.py         # Limity, czasy życia, progi
│       ├── cities_pl.txt        # Miasta: nazwa;województwo;ludność
│       └── blacklist.txt        # Zakazane słowa (obecnie pusta)
├── docker/
│   ├── app_role.sql             # Rola aplikacji w bazie, bez uprawnień superusera
│   └── nginx.example.conf       # Przykładowy reverse proxy na produkcję
├── docs/                        # Ta dokumentacja, api.md, uruchomienie.md i migracje/ (ręczne skrypty SQL)
├── scripts/                     # start.py (kontenery i API), run_tests.py, create_admin_account.py
├── tests/                       # Testy bez kontenerów (usługi podmieniane na atrapy)
├── docker-compose.yml           # PostgreSQL, ClamAV, Redis, SeaweedFS, Mailpit
├── requirements.txt / requirements-dev.txt
├── pyproject.toml               # Konfiguracja ruff i pyrefly
└── .env.example                 # Szablon zmiennych środowiskowych
```

Podział warstw: **router** (dostęp, walidacja wejścia) → **service** (reguły i transakcje) → **client** (usługa zewnętrzna). Klienci zamieniają wyjątki bibliotek na własne (`AIServiceError`, `StorageError`, `ClamAVError`, `MailError`).

---

## 2. Infrastruktura i konfiguracja

```mermaid
flowchart LR
    F[Frontend] -->|REST + JWT| B[Backend FastAPI]
    B --> DB[(PostgreSQL)]
    B --> R[(Redis)]
    B --> AV[ClamAV]
    B --> S3[(SeaweedFS / S3)]
    B -->|SMTP| M[Poczta]
    B -->|HTTP| AI[Moduł AI]
    AI --> AIDB[(Baza modułu AI)]
```

### Usługi (`docker-compose.yml`)

| Usługa    | Obraz                         | Port na hoście | Rola                                        |
|-----------|-------------------------------|----------------|---------------------------------------------|
| db        | `postgres:16`                 | 5433           | Baza danych backendu                        |
| clamav    | `clamav/clamav:stable`        | 3310           | Skanowanie wgrywanych plików                |
| redis     | `redis:7-alpine`              | 6380           | Limity żądań, bany, szkice (bez zapisu na dysk) |
| seaweedfs | `chrislusf/seaweedfs:latest`  | 8333           | Pliki CV, API S3                            |
| mailpit   | `axllent/mailpit:latest`      | 1025, 8025     | Atrapa poczty, tylko lokalnie               |

Porty są wystawione tylko na `127.0.0.1` (zob. [sekcja 13](#13-bezpieczeństwo)).

Moduł AI jest uruchamiany osobno z repozytorium `jobboard` (domyślnie oczekiwany na porcie 8001).

### Ustawienia (`app/config.py`, nadpisywane przez `.env`)

| Zmienna                              | Znaczenie                                                     |
|--------------------------------------|---------------------------------------------------------------|
| `database_url` *                     | Połączenie z PostgreSQL (`postgresql+asyncpg://`)             |
| `jwt_secret` *                       | Klucz podpisujący tokeny, min. 32 znaki; zmiana wylogowuje wszystkich |
| `rate_limit_secret` *                | Klucz HMAC adresów IP i e-mail w Redisie, min. 32 znaki       |
| `s3_access_key`, `s3_secret_key` *   | Klucze magazynu plików                                        |
| `s3_endpoint_url`, `s3_bucket`, `s3_region`, `s3_timeout` | Adres i bucket magazynu                  |
| `ai_api_key` *                       | Klucz API wspólny z modułem AI (`X-Internal-Api-Key`)         |
| `ai_base_url`, `ai_timeout` (120 s), `ai_connect_timeout` (5 s) | Moduł AI                           |
| `redis_url` *, `redis_timeout` (1 s) | Redis                                                         |
| `clamav_host`, `clamav_port`, `clamav_timeout` | ClamAV                                              |
| `mail_*`                             | Serwer SMTP, szyfrowanie (`none` / `starttls` / `tls`), nadawca |
| `frontend_url`                       | Adres frontendu: linki w mailach i jedyny dozwolony w CORS    |
| `blacklist_file`, `cities_file`      | Ścieżki do zasobów w `app/resources/`                         |
| `debug`                              | Tryb debug FastAPI i logowanie zapytań SQL                    |
| `api_docs`                           | Swagger (`/docs`, `/redoc`, `/openapi.json`), domyślnie wyłączony |

\* bez wartości domyślnej, aplikacja bez nich nie wystartuje.

Limity i czasy, które nie zależą od środowiska, są w `app/resources/constants.py`.

Pełna instrukcja instalacji, uruchomienia i testów: [`uruchomienie.md`](uruchomienie.md).

---

## 3. Cykl życia aplikacji (`app/main.py`)

Przy starcie (`lifespan`) aplikacja:

1. Tworzy brakujące tabele (`init_db` → `Base.metadata.create_all`).
2. Tworzy i zapisuje w `app.state`: walidator blacklisty, klienta Redisa, klienta magazynu plików i klienta modułu AI.
3. Tworzy bucket, jeśli go nie ma. Niedostępny magazyn nie blokuje startu, błąd trafia do logów.
4. Uruchamia w tle pętlę outboxa (sekcja 7).

Przy zamykaniu najpierw zatrzymuje pętlę outboxa, potem klientów i pulę połączeń z bazą. Przerwana wysyłka zostaje w outboxie.

Endpointy dostają te obiekty przez `app/dependencies.py` (`Depends(get_storage)` itd.).

Zależności globalne: każde żądanie przechodzi przez `check_ip_ban`, a każdy router poza health także przez `api_rate_limit`. **Nowy router trzeba dodać z `dependencies=_rate_limited`.**

---

## 4. Konta, logowanie i tokeny

### Role i dostęp

Role: `candidate`, `employer`, `admin`. Rola jest ustawiana przez serwer zależnie od endpointu rejestracji, więc nie da się jej wybrać w żądaniu.

- `get_current_user` odczytuje token i wczytuje użytkownika z bazy **przy każdym żądaniu**. Blokada, usunięcie konta i zmiana hasła działają więc od razu.
- `require_role(UserRole.EMPLOYER, verified_email=True)` dodatkowo sprawdza rolę i potwierdzony adres.
- Rolę admina sprawdza cały router `admin.py`, a nie pojedyncze endpointy, więc nowego endpointu nie da się przez pomyłkę zostawić otwartego.

### Panel admina

**Blokada konta** (`users.is_blocked`) odbiera dostęp od następnego żądania. Oferty zablokowanego pracodawcy znikają z wyszukiwarki od razu (`offer_visible`), a z modułu AI przez outbox; tak samo aktywne CV zablokowanego kandydata. Odblokowanie wszystko przywraca. Kont adminów nie da się zablokować, żeby przejęte konto admina nie odcięło pozostałych.

**Zatwierdzanie firm** (`companies.approval_status`):

```mermaid
stateDiagram-v2
    [*] --> pending: rejestracja
    pending --> approved: admin (po potwierdzeniu e-maila)
    pending --> rejected: admin, z powodem
    rejected --> pending: pracodawca poprawia profil
    rejected --> approved: admin
    approved --> rejected: admin cofa zatwierdzenie
```

- Oferty dodaje tylko zatwierdzona firma (`get_approved_company`) i tylko jej oferty widzą kandydaci.
- Nazwa i NIP są po zatwierdzeniu zamrożone, inaczej firma mogłaby zmienić nazwę na cudzą.
- Odrzucenie ukrywa oferty, ale nie odbiera dostępu do otrzymanych aplikacji. Od tego jest blokada.

**Historia działań** (`admin_actions`) mówi, kto, wobec kogo, co i dlaczego zrobił. Wpis powstaje w tej samej transakcji co zmiana. Tabela nie ma kluczy obcych, więc wpisy przetrwają usunięcie konta, ale zostaje w nich tylko `id`, bez adresu e-mail. Aplikacja tych wpisów nie zmienia ani nie usuwa.

**Stan systemu:** `/api/admin/health` pokazuje wyniki sprawdzeń backendu i modułu AI razem, a `/api/admin/outbox` niewysłane maile i nieudane synchronizacje (sekcja 7).

Niepotwierdzony użytkownik może się logować, edytować profil i usunąć konto, ale nie może dodać CV ani oferty (`/process` i `/save`).

### Tokeny (`app/security/tokens.py`)

Wszystkie to JWT (HS256, `jwt_secret`). Przeznaczenie jest w polu `aud`, więc link z maila nie zadziała jako token dostępu.

| Token | `aud` | Ważność | Co go unieważnia |
|---|---|---|---|
| dostępu | `access` | 60 min | wzrost `users.token_version` |
| reset hasła | `password_reset` | 30 min | wzrost `users.token_version` (stąd jednorazowość) |
| potwierdzenie e-maila | `email_verification` | 24 h | zmiana adresu konta |

`token_version` rośnie przy zmianie hasła, resecie hasła i `logout-all`. Wersja jest wspólna dla całego konta, więc nie da się unieważnić tokenu jednego urządzenia. Zapis hasła ma warunek na wersję w samym `UPDATE`, dzięki czemu z dwóch równoległych żądań z tym samym linkiem uda się tylko jedno.

### Ochrona przed sprawdzaniem, które konta istnieją

- Logowanie: ten sam błąd dla złego e-maila i hasła, a dla nieistniejącego konta i tak liczony jest hash, żeby czas odpowiedzi był podobny.
- `forgot-password`: zawsze ta sama odpowiedź.
- Rejestracja: zawsze `202` i ten sam komunikat. Gdy adres jest zajęty, konto nie powstaje, a właściciel dostaje mail „masz już konto”. Hasło jest hashowane w obu przypadkach, więc czas odpowiedzi też nie zdradza różnicy.
- Limit logowania na konto liczy tak samo adresy bez konta.
- Na jeden adres wychodzą najwyżej 3 takie maile na godzinę (reset i „masz już konto” razem). Nadmiarowe są po cichu pomijane.

Zostaje jedna droga: zarejestrować cudzy adres i spróbować się zalogować tym hasłem. Udane logowanie oznacza, że adres był wolny (zob. `to_implement.txt`).

### Maile z linkami

Token jest w linku po `#`, więc przeglądarka nie wysyła go do serwera frontendu i nie trafia on do logów. Powstaje dopiero przy wysyłce w outboxie i nie jest nigdzie zapisywany. Potrzebne strony frontendu: `/reset-password` i `/verify-email`.

### Usuwanie konta

Wymaga tokenu i hasła. Baza usuwa kaskadowo profil albo firmę, oferty, metadane CV i aplikacje, a outbox sprząta moduł AI i magazyn plików.

---

## 5. Przepływ CV

Dodanie CV to dwa kroki: **process** (analiza, wynik do weryfikacji przez kandydata) i **save** (zapis). Plik jest wysyłany tylko raz.

```mermaid
sequenceDiagram
    actor U as Kandydat
    participant API as Backend /api/cvs
    participant AV as ClamAV
    participant AI as Moduł AI
    participant DB as PostgreSQL
    participant S3 as SeaweedFS
    participant R as Redis

    U->>API: POST /process (PDF, consent)
    API->>API: zgoda, rozmiar, sygnatura %PDF-
    API->>AV: skan (422 wirus, 503 brak antywirusa)
    API->>AI: POST /cvs/process
    AI-->>API: kategorie, skille, doświadczenie
    API->>DB: strażnik cv_file (za 2 h)
    API->>S3: cvs/{user_id}/{file_uuid}.pdf
    API->>R: szkic cv_upload:{file_uuid} (TTL 1 h)
    API-->>U: CVDraftResponse

    U->>API: POST /save (poprawione atrybuty)
    API->>R: odczyt szkicu (404 brak lub cudzy)
    API->>DB: strażnicy cv (15 min i 25 h)
    API->>DB: dezaktywacja poprzedniego CV, insert nowego (flush, 409)
    API->>AI: POST /cvs/save (do kolejki)
    API->>DB: commit (albo rollback, gdy AI odrzuci)
    API->>R: usunięcie szkicu
    API-->>U: CVFileResponse
```

Ważne decyzje:

- **Zgoda.** Moment wywołania `/process` jest zapisywany jako `consent_at`.
- **Kolejność w `/process`.** Plik trafia do magazynu dopiero po akceptacji przez moduł AI. Jeśli kandydat nie zatwierdzi szkicu, plik usunie strażnik z outboxa.
- **Flush przed modułem AI w `/save`.** Drugi zapis tego samego szkicu zatrzymuje się na kluczu głównym, zanim cokolwiek trafi do modułu AI.
- **`409` z modułu AI w `/save`** oznacza, że przyjął on już poprzedni, przerwany zapis tego szkicu. Backend kończy wtedy zapis u siebie.
- **Jedno aktywne CV.** Pilnuje tego częściowy unikalny indeks `uq_cv_files_one_active_per_candidate`. Moduł AI ma taką samą regułę.
- **Atrybuty tylko w module AI.** Backend nie trzyma kategorii, skilli ani doświadczenia, odczyt i edycja zawsze pytają moduł AI.

---

## 6. Przepływ ofert

Ten sam schemat co CV, z różnicami:

- **process** sprawdza komplet danych oferty i blacklistę, a do modułu AI wysyła tylko tytuł i opis. Reszta (widełki, miasto, daty) czeka w szkicu `offer_upload:{offer_uuid}` w Redisie (1 h).
- **save** waliduje dane szkicu ponownie, bo daty mogły się w międzyczasie zdezaktualizować. Do modułu AI wysyła atrybuty, okres publikacji i kopię pól do wyszukiwarki (`details`).

### Gdzie są dane oferty

| Dane | Źródło prawdy | Kopia |
|---|---|---|
| tytuł, opis | backend | moduł AI (embedding, moderacja) |
| tryb pracy, miasto, umowa, wynagrodzenie | backend | moduł AI (tylko do filtrowania) |
| status, `active_from`, `expires_at` | backend | moduł AI |
| kategorie, skille, doświadczenie | moduł AI | brak |

### Status i widoczność

Oferta jest widoczna, gdy `status = active`, `active_from ≤ teraz < expires_at`, firma jest zatwierdzona, a jej właściciel nie jest zablokowany. Wygaśnięcie wynika tylko z dat, status się wtedy nie zmienia.

```mermaid
stateDiagram-v2
    [*] --> Zaplanowana: save z active_from w przyszłości
    [*] --> Widoczna: save
    Zaplanowana --> Widoczna: active_from
    Widoczna --> Wygasła: expires_at
    Wygasła --> Widoczna: extend (do 30 dni po wygaśnięciu)
    Zaplanowana --> Zamknięta: close
    Widoczna --> Zamknięta: close
    Wygasła --> Zamknięta: close
```

Publikacja trwa najwyżej 90 dni, a start można zaplanować na 90 dni naprzód. Okno wznowienia (30 dni) odpowiada czasowi, przez który moduł AI trzyma wyniki dopasowań nieaktywnej oferty. Zamknięcie jest ostateczne.

### Edycja (`PATCH`)

Zmiany treści i atrybutów idą do modułu AI **przed** commitem, bo może je odrzucić. Pozostałe pola i okres publikacji wysyła outbox po commicie. Żądanie i tak wymaga działającego modułu AI, bo odpowiedź zawiera atrybuty, które są tylko tam.

### Wyszukiwanie (`app/services/offer_search.py`)

1. Wszystkie filtry, sortowanie i stronicowanie wykonuje moduł AI (`GET /search/offers`).
2. Backend wczytuje ze swojej bazy oferty z otrzymanej strony, dokłada nazwę firmy, widełki i daty.
3. Jeszcze raz sprawdza widoczność, bo status w backendzie jest rozstrzygający. Dlatego strona może mieć mniej pozycji, niż wynika z `total`.

### Aplikacje (`app/services/applications.py`)

Złożenie i przeglądanie aplikacji nie wymaga działającego modułu AI. Jest on potrzebny tylko do policzenia dopasowania, w tle.

- **Pytania pracodawcy** są w `job_offers.application_form`. Nie trafiają do modułu AI.
- **Odpowiedzi** w `applications.answers` mają w sobie treść i typ pytania z chwili aplikowania. Dzięki temu edycja formularza nie psuje złożonych aplikacji.
- **Jedna aplikacja na ofertę:** pilnuje tego ograniczenie `uq_applications_offer_candidate`, także przy równoległych żądaniach.
- **Statusy:** `submitted` → `in_review` (pierwsze otwarcie szczegółów) → `accepted` / `rejected`. Wiersz jest wtedy blokowany (`FOR UPDATE`), żeby otwarcie nie nadpisało równoczesnej decyzji.
- **Dopasowanie:** po złożeniu aplikacji outbox pobiera z modułu AI wynik tej pary CV i oferty i zapisuje go w `match_score` i `match_details`. Wynik jest zamrożony: późniejsza edycja CV lub oferty go nie zmienia. Dostają go także kandydaci niespełniający wymagań; na liście są po wszystkich spełniających.

### Dwa rodzaje wyników dopasowania

Oba liczy moduł AI tym samym wzorem, ale służą do czego innego:

| | Bieżące dopasowania | Wynik w aplikacji |
|---|---|---|
| Gdzie | `GET /api/offers/matches` (kandydat), `GET /api/employer/offers/matches/{offer_id}` (pracodawca) | `GET /api/employer/applications/…` (tylko pracodawca) |
| Kiedy liczony | z wyprzedzeniem, po zapisie lub edycji CV i ofert | raz, w tle po złożeniu aplikacji |
| Gdzie zapisany | moduł AI (`match_results`) | backend (`applications`) |
| Po edycji CV lub oferty | liczony od nowa | bez zmian |
| Pary niespełniające wymagań | pomijane | z wynikiem i powodem |
| Próg wyniku | 0.4 (`policy.yaml` modułu AI) | brak |
| Po złożeniu aplikacji | para znika z obu list | – |

Policzenie wyniku aplikacji nie wywołuje LLM, korzysta z gotowych embeddingów CV i oferty.

---

## 7. Outbox: synchronizacja w tle

Zmiana w bazie, modułu AI i magazynu plików nie da się objąć jedną transakcją. Dlatego wpis „ten rekord wymaga synchronizacji” zapisuje się w tabeli `outbox` **w tej samej transakcji** co zmiana, a pętla w tle doprowadza pozostałe systemy do stanu z bazy.

```mermaid
flowchart LR
    E[Endpoint] -->|jedna transakcja| T[(zmiana + wpis outbox)]
    T --> W[outbox_worker]
    W -->|aktualny stan z bazy| AI[Moduł AI]
    W --> S3[SeaweedFS]
    W --> M[SMTP]
    W -->|sukces| D[usunięcie wpisu]
    W -->|błąd| P[ponowienie później]
```

### Rodzaje wpisów (`OutboxKind`)

| Rodzaj | Co robi worker |
|---|---|
| `offer` | usuwa ofertę z modułu AI, gdy nie ma jej w bazie; inaczej wyrównuje status (także po blokadzie i decyzji o firmie), okres publikacji, kopię pól i treść |
| `cv` | usuwa CV z modułu AI, gdy nie ma go w bazie; wyrównuje, które CV jest aktywne (u zablokowanego kandydata żadne) |
| `cv_file` | usuwa plik z magazynu, gdy CV nie ma w bazie |
| `company` | usuwa wszystkie oferty usuniętej firmy z modułu AI |
| `candidate` | usuwa wszystkie CV usuniętego kandydata z modułu AI i prefiks `cvs/{user_id}/` z magazynu |
| `password_reset_email` | wysyła link do resetu hasła |
| `email_verification` | wysyła link potwierdzający, jeśli adres nie jest jeszcze potwierdzony |
| `account_exists_email` | informuje właściciela konta, że ktoś próbował zarejestrować jego adres |
| `company_decision_email` | informuje pracodawcę o zatwierdzeniu albo odrzuceniu firmy |
| `application_match` | pobiera wynik dopasowania CV do oferty i zapisuje go w aplikacji; gdy CV nie ma skilli, rezygnuje |

Wpis nie mówi, co się zmieniło. Worker czyta aktualny stan, więc kolejność i powtórzenia nie szkodzą. Wyjątkiem są maile, które po awarii mogą przyjść dwa razy.

**Nowy rodzaj wpisu** to nowa wartość w `OutboxKind`, handler w `_HANDLERS`, przy mailu także `MAIL_KINDS`, i zmiana ograniczenia `CHECK` `outbox_kind` w istniejących bazach.

### Działanie pętli (`app/workers/outbox_worker.py`)

- Działa w procesie API, sprawdza wpisy co 1 s. Przy kilku procesach blokada w Postgresie (`pg_try_advisory_xact_lock`) dopuszcza jednego nadawcę naraz.
- Maile mają pierwszeństwo przed resztą.
- Jedna próba trwa maks. 60 s. Po błędzie odstęp rośnie dwukrotnie: 5 s, 10 s, 20 s… do 10 minut, bez limitu prób. Od 10. próby błąd jest logowany jako `ERROR`.
- Maile są porzucane, gdy czekają dłużej niż ważność linku (30 min / 24 h), a mail o decyzji w sprawie firmy po 72 h.
- Zaległe wpisy (po nieudanej próbie albo czekające ponad 5 min) pokazuje adminowi `GET /api/admin/outbox`.

### Strażnicy

`/save` i zmiana treści oferty są synchroniczne, bo moduł AI może odrzucić dane. Gdyby je przyjął, a commit w backendzie się nie udał, systemy by się rozjechały. Dlatego **przed** wywołaniem zapisywany jest opóźniony wpis, który sprawdzi stan później:

| Strażnik | Kiedy | Po co |
|---|---|---|
| zwykły | po 15 min | usuwa z modułu AI rekord bez odpowiednika w bazie, przywraca aktywne CV albo starą treść oferty |
| późny (tylko `/save`) | po 25 h | usuwa rekord, który worker modułu AI utworzył po długim postoju |
| pliku CV | po 2 h | usuwa plik z niezatwierdzonego szkicu |

`commit_guard` robi commit, więc trzeba go wywołać, zanim w sesji pojawią się inne zmiany.

---

## 8. Integracja z modułem AI (`app/clients/ai_module.py`)

Każde żądanie ma nagłówek `X-Internal-Api-Key` z kluczem `AI_API_KEY`, takim samym w obu projektach. Odrzucony klucz (`401`) backend traktuje jak niedostępny moduł AI.

Identyfikatory nadaje backend i są wspólne dla obu systemów:

| Backend | Moduł AI |
|---|---|
| `users.id` | `user_uuid` |
| `cv_files.id` | `file_uuid` |
| `companies.id` | `company_uuid` |
| `job_offers.id` | `offer_uuid` |

| Wywołanie w backendzie | Endpointy modułu AI |
|---|---|
| synchronicznie (CV) | `POST /cvs/process`, `POST /cvs/save`, `GET /cvs/status`, `GET` i `PATCH /cvs/attributes`, `POST /matches/cvs/…` |
| synchronicznie (oferty) | `POST /offers/process`, `POST /offers/save`, `GET /offers/status`, `GET` i `PATCH /offers/attributes`, `POST /matches/offers/…`, `GET /search/offers` |
| synchronicznie (stałe, cache 1 h w Redisie) | `GET /constants` |
| przez outbox | `set_active` / `set_inactive`, `/offers/period`, `/offers/details`, `delete`, `delete_all`, przywracanie treści oferty, `/matches/offers/…/score` |

`POST /matches/offers/…` zasila podgląd pasujących kandydatów. Backend usuwa z niego identyfikatory, bo ci kandydaci nie aplikowali. `POST /matches/cvs/…` zwraca oferty dopasowane do kandydata, a backend dokłada do nich swoje dane i pomija niewidoczne.

Zamianę błędów na odpowiedzi HTTP robi `ai_errors` (`app/services/ai_errors.py`), a jej wynik opisuje [`api.md`](api.md#błędy-modułu-ai). Moduł AI zapisuje rekordy w tle, więc jego `404` dla rekordu, który jest w bazie backendu, oznacza „jeszcze nie gotowe” i daje `409`. Wyjątkiem są endpointy `save-status`: tam `404` oznacza, że nie ma ani rekordu, ani zadania zapisu, i daje `failed`.

Stałe, które muszą się zgadzać w obu repozytoriach:

| Backend | Moduł AI |
|---|---|
| `CV_DRAFT_TTL_SECONDS`, `OFFER_DRAFT_TTL_SECONDS` (1 h) | `REDIS_DRAFT_TTL` |
| `OFFER_REOPEN_WINDOW_DAYS` (30) | `MATCH_RETENTION_DAYS` |
| `OFFER_SEARCH_MAX_OFFSET`, `OFFER_MATCHES_MAX_OFFSET` (10 000) | `SEARCH_MAX_OFFSET` |
| `OUTBOX_LATE_GUARD_DELAY_SECONDS` (25 h) | czas życia zadań arq (24 h), musi być krótszy |

---

## 9. Limity żądań i bany (`app/security/rate_limit.py`)

- Stałe okno na adres IP, liczniki w Redisie (`INCR` + `EXPIRE NX`). Wartości limitów: [`api.md`](api.md#limity-żądań).
- 3 odrzucenia w ciągu 24 h (łącznie ze wszystkich limitów) dają bana na całe API na 20 minut.
- Adres IP jest w kluczach jako HMAC, więc Redis nie zawiera adresów jawnym tekstem.
- **Limit logowania na konto** (`AccountLimiter`): 10 prób na 15 minut na adres e-mail, ze wszystkich IP razem, więc zmiana IP nie pomaga w zgadywaniu hasła. Udane logowanie zeruje licznik. Nie daje bana. Koszt: ktoś obcy może celowo zablokować komuś logowanie na 15 minut (zalogowani działają dalej).
- **Limit maili na adres**: 3 na godzinę, wspólny dla `forgot-password` i ponownej rejestracji.
- **Gdy Redis nie działa, liczniki są w pamięci procesu.** Każdy proces liczy wtedy osobno i od zera, a bany nie działają. Dodawanie CV i ofert zwraca `503`, bo szkice też są w Redisie.

| Klucz w Redisie | Zawartość | TTL |
|---|---|---|
| `ratelimit:{scope}:{hmac_ip}` | licznik żądań | długość okna |
| `ratelimit:login_account:{hmac_email}` | próby logowania na konto | 15 min |
| `ratelimit:account_mail:{hmac_email}` | maile wysłane na adres | 1 h |
| `ratelimit:violations:{hmac_ip}` | licznik odrzuceń | 24 h |
| `ban:{hmac_ip}` | ban | 20 min |
| `cv_upload:{file_uuid}` | szkic CV (właściciel, nazwa, ścieżka pliku, zgoda) | 1 h |
| `offer_upload:{offer_uuid}` | szkic oferty (firma, dane oferty) | 1 h |
| `constants:ai` | stałe z modułu AI | 1 h |

Za reverse proxy uvicorn musi dostać `--proxy-headers --forwarded-allow-ips=<adres proxy>`. Inaczej wszyscy użytkownicy dzielą jeden limit i jednego bana. Przykład: `docker/nginx.example.conf`.

---

## 10. Walidacja treści i plików (`app/api/validation.py`)

- **Blacklista** (`blacklist.txt`): słowo po słowie, bez wielkości liter i interpunkcji na brzegach. Obejmuje imię i nazwisko, nazwę i opis firmy, tytuł i opis oferty. Wczytywana przy starcie.
- **Moderacja LLM**: w module AI, dla CV, treści ofert i skilli.
- **Pliki**: o typie decyduje sygnatura na początku pliku, a nie `Content-Type` ani rozszerzenie. CV: PDF do 5 MB. Logo: PNG, JPEG, WebP do 512 KB, bez SVG (może zawierać skrypty).
- **Antywirus**: każdy plik jest skanowany przed zapisem. Gdy ClamAV nie działa, plik jest odrzucany (`503`).
- **Miasta**: tylko z `cities_pl.txt`, zapisywane w oficjalnej pisowni.

---

## 11. Model danych

```mermaid
erDiagram
    users ||--o| candidate_profiles : ma
    users ||--o| companies : prowadzi
    users ||--o{ cv_files : dodaje
    companies ||--o{ job_offers : publikuje
    job_offers ||--o{ applications : otrzymuje
    users ||--o{ applications : składa
    cv_files ||--o{ applications : "wysłane z"
```

| Tabela               | Najważniejsze pola                                                                 |
|----------------------|------------------------------------------------------------------------------------|
| `users`              | `email` (unikalny, małe litery), `password_hash`, `token_version`, `role`, `email_verified_at`, `is_blocked` |
| `candidate_profiles` | `user_id` (PK), `first_name`, `last_name`, `phone`, `preferred_city`               |
| `companies`          | `owner_user_id` (unikalny), `name`, `contact_email`, `description`, `nip`, `logo` (BYTEA, ładowane leniwie), `logo_content_type`, `approval_status`, `approval_decided_at`, `rejection_reason` |
| `cv_files`           | `candidate_id`, `filename`, `storage_path` (unikalna), `is_active`, `consent_at`   |
| `job_offers`         | `company_id`, `title`, `description`, `work_mode`, `city`, `contract_type`, `salary_*`, `status`, `active_from`, `expires_at`, `application_form` (JSONB) |
| `applications`       | `offer_id`, `candidate_id` (para unikalna), `cv_file_id`, `status`, `answers` (JSONB), `match_score`, `match_details` (JSONB), `applied_at` |
| `outbox`             | `kind`, `entity_id`, `owner_id`, `available_at`, `attempts`, `last_error`; bez kluczy obcych |
| `admin_actions`      | `action`, `admin_id`, `user_id`, `reason`, `company_name`, `company_nip`, `created_at`; bez kluczy obcych |

- Usuwanie jest kaskadowe (`ON DELETE CASCADE`) z wyjątkiem `applications.cv_file_id`: CV wysłanego z aplikacją nie da się usunąć osobno, ale usunięcie całego konta przechodzi.
- Enumy to `VARCHAR` z ograniczeniem `CHECK`, a nie natywny typ Postgresa.
- Reguły ofert (widełki, miasto, okres publikacji) i logo (rozmiar, typ) są pilnowane także przez `CHECK` w bazie.

---

## 12. Endpointy

| Metoda | Ścieżka | Dostęp | Opis |
|---|---|---|---|
| POST | `/api/auth/login` | publiczny | Logowanie, token JWT |
| GET | `/api/auth/me` | zalogowany | Dane konta |
| POST | `/api/auth/logout-all` | zalogowany | Unieważnienie wszystkich tokenów |
| PUT | `/api/auth/password` | zalogowany | Zmiana hasła |
| POST | `/api/auth/forgot-password` | publiczny | Prośba o link do resetu hasła |
| POST | `/api/auth/reset-password` | publiczny | Nowe hasło z linku |
| POST | `/api/auth/verify-email` | publiczny | Potwierdzenie adresu z linku |
| POST | `/api/auth/resend-verification` | zalogowany | Ponowny link potwierdzający |
| POST | `/api/accounts/register` | publiczny | Rejestracja kandydata |
| DELETE | `/api/accounts/delete` | kandydat | Usunięcie konta |
| GET, PATCH | `/api/accounts/profile` | kandydat | Profil kandydata |
| POST | `/api/employer/accounts/register` | publiczny | Rejestracja pracodawcy z firmą |
| DELETE | `/api/employer/accounts/delete` | pracodawca | Usunięcie konta z firmą i ofertami |
| GET, PATCH | `/api/employer/accounts/company` | pracodawca | Profil firmy |
| GET, PUT, DELETE | `/api/employer/accounts/company/logo` | pracodawca | Logo firmy |
| GET | `/api/cvs` | kandydat | Lista własnych CV |
| POST | `/api/cvs/process` | kandydat ✉ | Wgranie PDF, propozycja atrybutów |
| POST | `/api/cvs/save` | kandydat ✉ | Zapis CV |
| GET | `/api/cvs/save-status/{cv_id}` | kandydat | Stan zapisu CV w module AI |
| GET, PATCH | `/api/cvs/attributes/{cv_id}` | kandydat | Atrybuty CV |
| DELETE | `/api/cvs/delete/{cv_id}` | kandydat | Usunięcie CV |
| GET | `/api/employer/offers` | pracodawca | Lista własnych ofert z liczbą aplikacji |
| POST | `/api/employer/offers/process` | pracodawca ✉ ✔ | Dane oferty, propozycja atrybutów |
| POST | `/api/employer/offers/save` | pracodawca ✉ ✔ | Zapis oferty |
| GET | `/api/employer/offers/save-status/{offer_id}` | pracodawca | Stan zapisu oferty w module AI |
| GET, PATCH | `/api/employer/offers/attributes/{offer_id}` | pracodawca | Oferta z atrybutami, edycja |
| GET | `/api/employer/offers/matches/{offer_id}` | pracodawca | Pasujący kandydaci, anonimowo |
| PUT | `/api/employer/offers/extend/{offer_id}` | pracodawca | Przedłużenie lub wznowienie |
| PUT | `/api/employer/offers/close/{offer_id}` | pracodawca | Zamknięcie |
| DELETE | `/api/employer/offers/delete/{offer_id}` | pracodawca | Usunięcie |
| GET | `/api/offers/search` | publiczny | Wyszukiwanie ofert |
| GET | `/api/offers/matches` | kandydat | Oferty dopasowane do aktywnego CV, z uzasadnieniem |
| GET | `/api/offers/{offer_id}` | publiczny | Podgląd oferty |
| POST | `/api/applications` | kandydat ✉ | Aplikowanie na ofertę |
| GET | `/api/applications` | kandydat | Własne aplikacje i ich statusy |
| GET | `/api/applications/{application_id}` | kandydat | Własna aplikacja z odpowiedziami |
| GET | `/api/employer/applications/offer/{offer_id}` | pracodawca | Aplikacje na ofertę |
| GET | `/api/employer/applications/{application_id}` | pracodawca | Szczegóły, zmienia `submitted` na `in_review` |
| GET | `/api/employer/applications/{application_id}/cv` | pracodawca | Plik CV |
| PUT | `/api/employer/applications/{application_id}/status` | pracodawca | Zmiana statusu |
| GET | `/api/constants` | publiczny | Limity i listy wartości backendu |
| GET | `/api/constants/attributes` | publiczny | Kategorie, doświadczenie, limity skilli (z modułu AI) |
| GET | `/api/constants/cities` | publiczny | Miasta i podpowiedzi |
| GET | `/api/health` | publiczny | Czy aplikacja działa, bez szczegółów |
| GET | `/api/admin/users` | admin | Wszystkie konta, filtry i wyszukiwanie |
| GET | `/api/admin/users/{user_id}` | admin | Szczegóły konta |
| PUT | `/api/admin/users/block/{user_id}` | admin | Blokada z powodem |
| PUT | `/api/admin/users/unblock/{user_id}` | admin | Odblokowanie |
| GET | `/api/admin/companies` | admin | Firmy, np. czekające na decyzję |
| PUT | `/api/admin/companies/approve/{company_id}` | admin | Zatwierdzenie firmy |
| PUT | `/api/admin/companies/reject/{company_id}` | admin | Odrzucenie z powodem albo cofnięcie zatwierdzenia |
| GET | `/api/admin/actions` | admin | Historia działań adminów |
| GET | `/api/admin/health` | admin | Stan backendu i modułu AI |
| GET | `/api/admin/outbox` | admin | Niewysłane maile i nieudane synchronizacje |

✉ – wymaga potwierdzonego adresu e-mail. ✔ – wymaga firmy zatwierdzonej przez admina.

Szczegóły żądań, odpowiedzi i kodów błędów: [`api.md`](api.md).

---

## 13. Bezpieczeństwo

Logowanie, tokeny i ukrywanie istnienia kont opisuje sekcja 4, limity i bany sekcja 9, sprawdzanie plików sekcja 10. Pozostałe zabezpieczenia:

| Zagrożenie | Rozwiązanie | Gdzie |
|---|---|---|
| Dostęp do bazy, Redisa, ClamAV i magazynu z sieci | porty wystawione tylko na `127.0.0.1` | `docker-compose.yml` |
| Dostęp do modułu AI z pominięciem backendu | moduł AI słucha tylko na `127.0.0.1` i wymaga klucza `X-Internal-Api-Key` | repozytorium `jobboard` |
| Skutki przejęcia aplikacji | aplikacja łączy się z bazą na roli bez uprawnień superusera; kontener bazy dostaje tylko swoje zmienne, a nie całe `.env` | `docker/app_role.sql`, `docker-compose.yml` |
| Zapełnienie pamięci dużym żądaniem | limit 6 MB (`MAX_REQUEST_BYTES`), 413; ten sam limit w nginxie | `app/security/request_limit.py` |
| Zgadnięcie sekretu | `jwt_secret`, `rate_limit_secret` i `ai_api_key` mają min. 32 znaki, inaczej aplikacja nie startuje | `app/config.py` |
| Obca strona czyta odpowiedzi API w przeglądarce | CORS tylko dla `FRONTEND_URL` | `app/main.py` |
| Zgadywanie typu treści, ramki, połączenie bez HTTPS | `nosniff`, `X-Frame-Options`, `Referrer-Policy`, HSTS | `app/security/headers.py` |
| Szczegóły usług w odpowiedziach | publiczny `/api/health` zwraca samo `ok` albo `error`, wyniki poszczególnych usług widzi admin, a opis błędu jest w logach; Swagger tylko przy `API_DOCS=true` | `app/api/routes/health.py` |

**Rozmiar żądania.** FastAPI wczytuje całe body, zanim sprawdzi token, dlatego limit jest w middleware ASGI, przed aplikacją. Za duży `Content-Length` jest odrzucany od razu, a przy wysyłce bez niego (chunked) odbieranie kończy się po przekroczeniu limitu.

**Rola w bazie.** `docker/app_role.sql` zakłada rolę `APP_DB_USER` i przepisuje na nią istniejące tabele. Nie zmienia danych i można go uruchamiać wielokrotnie; robi to `scripts/start.py`. Superuser (`POSTGRES_USER`) służy tylko do tego skryptu i ręcznych migracji.

**CORS.** Token idzie w nagłówku `Authorization`, a nie w ciasteczku, więc `allow_credentials` jest wyłączone. Frontend pod innym adresem niż `FRONTEND_URL` nie odczyta odpowiedzi API.

**Produkcja.** Przed API stoi nginx (`docker/nginx.example.conf`): HTTPS, ten sam limit rozmiaru, te same nagłówki także dla własnych odpowiedzi i prawdziwe IP klienta dla limitów. `API_DOCS` i `DEBUG` muszą być wyłączone.

---

## 14. Znane problemy i uwagi

**Brakujące funkcje**
- **Aplikacje:** kandydat nie może wycofać aplikacji i nie dostaje maila o zmianie statusu.
- **Brak list:** kandydat nie ma endpointu z listą swoich CV, a pracodawca z listą swoich ofert. Identyfikatory są zwracane tylko przy zapisie. Nie da się też zmienić aktywnego CV ani pobrać pliku PDF.
- **Logo firmy:** widzi je tylko właściciel, brak publicznego endpointu.
- **Panel admina:** nie pokazuje logów i nie zdejmuje banów IP. Konto admina zakłada się tylko na serwerze: `scripts/create_admin_account.py`; nie ma ono drugiego składnika logowania.

**Bezpieczeństwo i wdrożenie**
- **Moduł AI ufa backendowi.** Wymaga wspólnego klucza, ale nie sprawdza, do kogo należy CV lub oferta. Musi być niedostępny z zewnątrz.
- **Blacklista jest pusta**, więc na razie niczego nie odrzuca. Imiona i dane firm nie przechodzą przez moderację LLM, więc nie są sprawdzane wcale.
- **NIP** ma sprawdzaną tylko cyfrę kontrolną, nie istnienie firmy. Admin musi to sprawdzić sam przed zatwierdzeniem.
- **Surowe bany:** wspólny adres IP (uczelnia, biuro) może dostać bana po trzech odrzuceniach. Ban obejmuje też `/api/health`, więc monitoring może zgłosić fałszywą awarię.

**Działanie**
- **Brak narzędzia do migracji:** tabele tworzy `create_all`, które nie zmienia istniejących tabel. Nowe kolumny i zmiany `CHECK` trzeba wprowadzić w istniejącej bazie ręcznie, skryptami z `docs/migracje/`.
- **Publiczny `/api/health` nie sprawdza modułu AI ani poczty.** Moduł AI widać w `/api/admin/health`, a kłopoty z pocztą w `/api/admin/outbox`, ale nikt nie dostaje o nich powiadomienia.
- **Zapis utracony w module AI:** jeśli przyjmie on `/save`, ale jego worker ostatecznie nie zapisze rekordu, wpis w outboxie jest ponawiany bez końca, a ofertę lub CV trzeba usunąć i dodać od nowa. Użytkownik widzi to jako `failed` w `save-status`; poprzednie CV nie staje się wtedy samo z powrotem aktywne.

---

## 15. Plany (`to_implement.txt`)

Pełny opis z uzasadnieniem jest w `to_implement.txt`. Najważniejsze:

- Wymagany NIP weryfikowany w rejestrze REGON.
- Refresh tokeny (wylogowanie jednego urządzenia) i token w ciasteczku httpOnly.
- Panel admina: logi (Dozzle albo Grafana z Lokim), drugi składnik logowania, zdejmowanie banów.
- Łagodniejsze bany, limity IPv6 po prefiksie, wyłączenie health z banów.
- Bezpieczeństwo: RLS w bazie, przypięte i skanowane zależności, logowanie dopiero po potwierdzeniu e-maila.
