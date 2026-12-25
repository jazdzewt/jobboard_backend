# JobBoard backend – dokumentacja API

Opis wszystkich endpointów: co przyjmują, co zwracają i jakie błędy zgłaszają. Przepływy danych (CV, oferty, outbox, tokeny) opisuje [`architektura.md`](architektura.md). Spis endpointów generowany z kodu jest pod `/docs` (Swagger) i `/openapi.json`, gdy `API_DOCS=true`. Przy rozbieżności rację ma kod.

---

## Spis treści

1. [Konwencje](#1-konwencje)
2. [Logowanie i hasła (`/api/auth`)](#2-logowanie-i-hasła-apiauth)
3. [Konto kandydata (`/api/accounts`)](#3-konto-kandydata-apiaccounts)
4. [Konto pracodawcy i firma (`/api/employer/accounts`)](#4-konto-pracodawcy-i-firma-apiemployeraccounts)
5. [CV (`/api/cvs`)](#5-cv-apicvs)
6. [Oferty pracodawcy (`/api/employer/offers`)](#6-oferty-pracodawcy-apiemployeroffers)
7. [Oferty publiczne (`/api/offers`)](#7-oferty-publiczne-apioffers)
8. [Aplikacje (`/api/applications`, `/api/employer/applications`)](#8-aplikacje-apiapplications-apiemployerapplications)
9. [Stałe (`/api/constants`)](#9-stałe-apiconstants)
10. [Health (`/api/health`)](#10-health-apihealth)
11. [Panel admina (`/api/admin`)](#11-panel-admina-apiadmin)
12. [Typy wspólne](#12-typy-wspólne)

---

## 1. Konwencje

### Autoryzacja

Token z `POST /api/auth/login` wysyła się w nagłówku:

```
Authorization: Bearer <access_token>
```

Token jest ważny 60 minut. Nie ma refresh tokenów, po wygaśnięciu trzeba zalogować się ponownie. W opisach endpointów pole **Dostęp** oznacza:

| Dostęp | Wymagania |
|---|---|
| publiczny | bez tokenu |
| zalogowany | ważny token, dowolna rola |
| kandydat / pracodawca / admin | ważny token i rola `candidate` / `employer` / `admin` |
| … + potwierdzony e-mail | dodatkowo adres potwierdzony linkiem z maila |
| … + zatwierdzona firma | dodatkowo firma zatwierdzona przez admina |

Właściciel danych jest zawsze brany z tokenu. Cudze CV lub oferta są traktowane jak nieistniejące (`404`).

### CORS

Przeglądarka odczyta odpowiedzi tylko na stronie spod adresu `FRONTEND_URL`. JavaScript ma dostęp do nagłówków `Retry-After` i `Content-Disposition`.

### Błędy wspólne

W tabelach przy endpointach nie są powtarzane błędy, które wynikają z samego dostępu i limitów:

| Kod | `detail` | Kiedy |
|---|---|---|
| 401 | `Invalid or expired token!` | brak tokenu, token wygasły, uszkodzony albo unieważniony; konta już nie ma |
| 403 | `Account is blocked!` | konto jest zablokowane |
| 403 | `Insufficient permissions!` | inna rola |
| 403 | `Email address is not verified!` | endpoint wymaga potwierdzonego e-maila |
| 403 | `Company is not approved!` | endpoint wymaga firmy zatwierdzonej przez admina |
| 413 | `Request body is too large!` | całe żądanie większe niż 6 MB; sprawdzane przed tokenem |
| 422 | lista albo napis | niepoprawne dane (zob. niżej) |
| 429 | `Too many requests, try again later!` | przekroczony limit żądań albo ban adresu IP; nagłówek `Retry-After` podaje liczbę sekund |

### Format błędów

Błędy mają dwa kształty:

**Błąd zgłoszony w kodzie (`HTTPException`)**, `detail` jest napisem:

```json
{ "detail": "Offer not found!" }
```

**Błąd walidacji schematu (Pydantic/FastAPI)**, zawsze `422`, `detail` jest listą:

```json
{
  "detail": [
    { "type": "value_error", "loc": ["body", "nip"], "msg": "Value error, Invalid NIP checksum", "input": "1234567890" }
  ]
}
```

Kod `422` może więc mieć oba kształty. Dotyczy to też błędów przekazanych z modułu AI.

### Błędy modułu AI

Endpointy CV i ofert wywołują moduł AI (repozytorium `jobboard`). Jego błędy są zamieniane tak:

| Odpowiedź modułu AI | Odpowiedź backendu |
|---|---|
| 4xx (poza 401) | ten sam kod i `detail` (np. `422` z `Wrong job category format!`) |
| 404 dla CV lub oferty, która jest już w bazie backendu | `409`, `… is still being processed, try again in a moment!` (moduł AI zapisuje rekordy w tle) |
| 503, brak połączenia albo 401 (zły `AI_API_KEY`) | `503`, `… analysis service is unavailable, try again later!` |
| inne 5xx | `502` (np. PDF, z którego nie da się wyciągnąć tekstu) |

W tabelach przy endpointach skrót **502/503 (AI)** oznacza dwa ostatnie wiersze.

### Limity żądań

Liczone na adres IP, chyba że napisano inaczej. Każdy endpoint poza `/api/health` podlega limitowi ogólnemu, a niektóre dodatkowo własnemu:

| Limit | Wartość | Endpointy |
|---|---|---|
| ogólny | 100 / minutę | wszystkie poza `/api/health` |
| rejestracja | 10 / godzinę | `POST /api/accounts/register`, `POST /api/employer/accounts/register` (wspólnie) |
| logowanie | 20 / 15 min | `POST /api/auth/login` |
| logowanie na jedno konto | 10 / 15 min **na adres e-mail**, ze wszystkich IP | `POST /api/auth/login`; udane logowanie zeruje licznik |
| zmiana hasła | 5 / 15 min | `PUT /api/auth/password` |
| prośba o reset hasła | 5 / godzinę | `POST /api/auth/forgot-password` |
| maile na jeden adres | 3 / godzinę **na adres e-mail**, ze wszystkich IP | `POST /api/auth/forgot-password` i rejestracja na zajęty adres; bez `429`, nadmiarowe maile są pomijane |
| ponowny link potwierdzający | 5 / godzinę | `POST /api/auth/resend-verification` |
| usuwanie konta | 5 / 15 min | oba `DELETE …/delete` kont (wspólnie) |
| wgrywanie logo | 20 / godzinę | `PUT /api/employer/accounts/company/logo` |
| moduł AI | 60 / godzinę | `/process`, `/save` i `PATCH …/attributes/…` dla CV i ofert (wspólnie) |

**Ban:** 3 odrzucenia przez limity na IP (łącznie ze wszystkich) w ciągu 24 godzin dają bana na całe API na 20 minut, także na `/api/health`. Frontend po `429` powinien odczekać `Retry-After`, a nie ponawiać od razu.

### Częściowe zmiany (`PATCH`)

Pola pominięte zostają bez zmian. Jawny `null` czyści tylko pola, przy których jest to opisane; dla pozostałych daje `422`.

### Daty i kwoty

- Daty w żądaniach muszą mieć strefę czasową (ISO 8601, np. `2026-12-20T08:00:00+01:00`). Bez strefy: `422`.
- Kwoty w odpowiedziach są **napisami** (`"12000.00"`), żeby nie tracić dokładności. W żądaniach można podać liczbę albo napis, maks. 2 miejsca po przecinku.

### Odpowiedzi tekstowe

Endpointy bez danych do zwrócenia (usuwanie, wylogowanie, reset hasła) zwracają **zwykły napis JSON**, np. `"Offer successfully deleted!"`, a nie obiekt.

---

## 2. Logowanie i hasła (`/api/auth`)

### `POST /api/auth/login`: logowanie

**Dostęp:** publiczny.
**Body:** `application/json`, `LoginRequest`

```json
{ "email": "jan@example.com", "password": "…" }
```

Wielkość liter w e-mailu nie ma znaczenia.

**Odpowiedź `200`:** `TokenResponse`

```json
{ "access_token": "eyJ…", "token_type": "bearer" }
```

| Kod | Kiedy |
|---|---|
| 401 | zły e-mail lub hasło (`Invalid email or password!`); komunikat nie zdradza, czy konto istnieje |
| 403 | konto zablokowane (tylko przy poprawnym haśle) |

Konto z niepotwierdzonym e-mailem może się logować.

---

### `GET /api/auth/me`: dane zalogowanego użytkownika

**Dostęp:** zalogowany.

**Odpowiedź `200`:** [`UserResponse`](#userresponse)

---

### `POST /api/auth/logout-all`: wylogowanie ze wszystkich urządzeń

**Dostęp:** zalogowany. Bez body.

Unieważnia wszystkie tokeny użytkownika, także ten z żądania, oraz niewykorzystane linki do resetu hasła. Wylogowanie jednego urządzenia to usunięcie tokenu po stronie frontendu.

**Odpowiedź `200`:** `"Logged out from all devices!"`

---

### `PUT /api/auth/password`: zmiana hasła

**Dostęp:** zalogowany.
**Body:** `application/json`, `PasswordChangeRequest`

| Pole | Typ | Wymagane | Opis |
|---|---|---|---|
| `current_password` | string | tak | obecne hasło |
| `new_password` | string | tak | 8–128 znaków, inne niż obecne |

**Odpowiedź `200`:** `TokenResponse` z nowym tokenem. Wszystkie poprzednie tokeny przestają działać, więc frontend musi podmienić zapisany.

| Kod | Kiedy |
|---|---|
| 403 | złe obecne hasło (`Invalid password!`) |
| 409 | hasło zmieniło właśnie inne żądanie |
| 422 | nowe hasło takie samo albo o złej długości |

---

### `POST /api/auth/forgot-password`: prośba o link do resetu

**Dostęp:** publiczny.
**Body:** `{ "email": "jan@example.com" }`

Mail z linkiem wychodzi w tle. Link prowadzi na `<FRONTEND_URL>/reset-password#token=…`, działa raz i przez 30 minut.

**Odpowiedź `202`:** `"If the account exists, a password reset link has been sent!"`, taka sama także dla nieistniejącego lub zablokowanego konta.

---

### `POST /api/auth/reset-password`: nowe hasło z linku

**Dostęp:** publiczny.
**Body:** `application/json`, `ResetPasswordRequest`

| Pole | Typ | Wymagane | Opis |
|---|---|---|---|
| `token` | string | tak | część linku po `#token=` |
| `new_password` | string | tak | 8–128 znaków |

Wylogowuje ze wszystkich urządzeń i przy okazji potwierdza adres e-mail. Nie zwraca tokenu, trzeba się zalogować.

**Odpowiedź `200`:** `"Password successfully changed!"`

| Kod | Kiedy |
|---|---|
| 400 | link niepoprawny, wygasł albo był już użyty (`Password reset link is invalid or has expired!`) |

---

### `POST /api/auth/verify-email`: potwierdzenie adresu e-mail

**Dostęp:** publiczny (wystarczy token z maila).
**Body:** `{ "token": "…" }`, część linku po `#token=`

Link z maila prowadzi na `<FRONTEND_URL>/verify-email#token=…` i jest ważny 24 godziny. Ponowne użycie niczego nie psuje. Strona frontendu powinna wysyłać token po kliknięciu przycisku, a nie od razu po otwarciu, bo skanery poczty same otwierają linki.

**Odpowiedź `200`:** `"Email address successfully verified!"`

| Kod | Kiedy |
|---|---|
| 400 | link niepoprawny, wygasł albo dotyczy innego adresu |

---

### `POST /api/auth/resend-verification`: ponowny link potwierdzający

**Dostęp:** zalogowany. Bez body.

**Odpowiedź `202`:** `"Verification link has been sent!"` (mail wychodzi w tle)

| Kod | Kiedy |
|---|---|
| 409 | adres jest już potwierdzony |

---

## 3. Konto kandydata (`/api/accounts`)

### `POST /api/accounts/register`: rejestracja kandydata

**Dostęp:** publiczny.
**Body:** `application/json`, `CandidateRegisterRequest`

```json
{
  "email": "jan@example.com",
  "password": "…",
  "first_name": "Jan",
  "last_name": "Kowalski"
}
```

| Pole | Typ | Wymagane | Opis |
|---|---|---|---|
| `email` | e-mail | tak | zapisywany małymi literami |
| `password` | string | tak | 8–128 znaków |
| `first_name`, `last_name` | string | tak | 1–100 znaków, sprawdzane z blacklistą |

Wysyła w tle mail z linkiem potwierdzającym adres. Nie loguje: token trzeba pobrać przez `/api/auth/login`.

**Odpowiedź `202`:** `"Registration accepted, check your email to continue!"`

Odpowiedź jest taka sama, gdy adres jest już zajęty: konto wtedy nie powstaje, a jego właściciel dostaje mail „masz już konto”. Frontend powinien pokazać tylko prośbę o sprawdzenie poczty.

| Kod | Kiedy |
|---|---|
| 422 | niepoprawne dane, słowo z blacklisty |

---

### `DELETE /api/accounts/delete`: usunięcie konta kandydata

**Dostęp:** kandydat.
**Body:** `{ "password": "…" }` (aktualne hasło)

Od razu usuwa konto, profil, aplikacje i metadane CV. CV w module AI i pliki w magazynie znikają chwilę później, w tle.

**Odpowiedź `200`:** `"Account successfully deleted!"`

| Kod | Kiedy |
|---|---|
| 403 | złe hasło (`Invalid password!`) |

---

### `GET /api/accounts/profile`: profil kandydata

**Dostęp:** kandydat.

**Odpowiedź `200`:** `CandidateProfileResponse`

```json
{
  "first_name": "Jan",
  "last_name": "Kowalski",
  "phone": null,
  "preferred_city": "Kraków"
}
```

`phone` jest na razie zawsze `null`, żaden endpoint go nie ustawia.

| Kod | Kiedy |
|---|---|
| 404 | kandydat nie ma profilu |

---

### `PATCH /api/accounts/profile`: zmiana profilu kandydata

**Dostęp:** kandydat.
**Body:** `application/json`, `CandidateProfileUpdateRequest`

| Pole | Typ | `null` | Opis |
|---|---|---|---|
| `first_name`, `last_name` | string | nie | 1–100 znaków, sprawdzane z blacklistą |
| `preferred_city` | string | czyści | nazwa z [`/api/constants/cities`](#get-apiconstantscities-miasta-w-polsce); wielkość liter bez znaczenia, zapisywana w oficjalnej pisowni |

**Odpowiedź `200`:** `CandidateProfileResponse` (stan po zmianie)

| Kod | Kiedy |
|---|---|
| 404 | kandydat nie ma profilu |
| 422 | nieznane miasto, słowo z blacklisty, niepoprawne dane |

---

## 4. Konto pracodawcy i firma (`/api/employer/accounts`)

Konto pracodawcy ma dokładnie jedną firmę, tworzoną przy rejestracji. Firma czeka na zatwierdzenie przez admina (`approval_status`); do tego czasu pracodawca może się logować i uzupełniać profil, ale nie może dodawać ofert. O decyzji dostaje mail.

### `POST /api/employer/accounts/register`: rejestracja pracodawcy

**Dostęp:** publiczny.
**Body:** `application/json`, `EmployerRegisterRequest`

```json
{
  "email": "hr@firma.example",
  "password": "…",
  "company_name": "Firma Sp. z o.o.",
  "contact_email": "rekrutacja@firma.example",
  "nip": "123-456-32-18"
}
```

| Pole | Typ | Wymagane | Opis |
|---|---|---|---|
| `email` | e-mail | tak | login |
| `password` | string | tak | 8–128 znaków |
| `company_name` | string | tak | 1–255 znaków, sprawdzana z blacklistą |
| `contact_email` | e-mail | tak | kontakt firmy (obowiązek informacyjny RODO) |
| `nip` | string \| null | nie | 10 cyfr, myślniki i spacje są usuwane; sprawdzana jest tylko cyfra kontrolna, a nie istnienie firmy |

Wysyła w tle mail potwierdzający adres z pola `email`.

**Odpowiedź `202`:** `"Registration accepted, check your email to continue!"`

Odpowiedź jest taka sama, gdy adres jest już zajęty: konto wtedy nie powstaje, a jego właściciel dostaje mail „masz już konto”. Frontend powinien pokazać tylko prośbę o sprawdzenie poczty.

| Kod | Kiedy |
|---|---|
| 422 | niepoprawne dane (np. błędny NIP), słowo z blacklisty w nazwie |

---

### `DELETE /api/employer/accounts/delete`: usunięcie konta pracodawcy

**Dostęp:** pracodawca.
**Body:** `{ "password": "…" }` (aktualne hasło)

Usuwa konto, firmę, jej oferty **i aplikacje kandydatów na te oferty**. Z modułu AI oferty znikają w tle.

**Odpowiedź `200`:** `"Account successfully deleted!"`

| Kod | Kiedy |
|---|---|
| 403 | złe hasło (`Invalid password!`) |

---

### `GET /api/employer/accounts/company`: profil firmy

**Dostęp:** pracodawca.

**Odpowiedź `200`:** `CompanyResponse`

```json
{
  "id": "…",
  "name": "Firma Sp. z o.o.",
  "contact_email": "rekrutacja@firma.example",
  "description": null,
  "nip": "1234563218",
  "has_logo": true,
  "approval_status": "rejected",
  "rejection_reason": "NIP należy do innej firmy"
}
```

`approval_status`: `pending` (czeka na decyzję), `approved` albo `rejected`. `rejection_reason` jest wypełnione tylko przy `rejected`.

| Kod | Kiedy |
|---|---|
| 404 | pracodawca nie ma firmy (`Company not found!`); dotyczy wszystkich endpointów `/company` i `/api/employer/offers` |

---

### `PATCH /api/employer/accounts/company`: zmiana profilu firmy

**Dostęp:** pracodawca.
**Body:** `application/json`, `CompanyUpdateRequest`

| Pole | Typ | `null` | Opis |
|---|---|---|---|
| `name` | string | nie | 1–255 znaków, sprawdzana z blacklistą |
| `contact_email` | e-mail | nie | |
| `description` | string | czyści | 1–5000 znaków, sprawdzany z blacklistą |
| `nip` | string | czyści | jak przy rejestracji |

Po zatwierdzeniu firmy nie da się zmienić `name` ani `nip` (przysłanie tej samej wartości nie jest błędem). Zmiana profilu odrzuconej firmy zgłasza ją do ponownej oceny: `approval_status` wraca do `pending`.

**Odpowiedź `200`:** `CompanyResponse` (stan po zmianie)

| Kod | Kiedy |
|---|---|
| 404 | pracodawca nie ma firmy |
| 409 | zmiana nazwy albo NIP-u zatwierdzonej firmy (`Company name and NIP cannot be changed after approval!`) |
| 422 | niepoprawne dane, słowo z blacklisty |

---

### `PUT /api/employer/accounts/company/logo`: wgranie logo

**Dostęp:** pracodawca.
**Body:** `multipart/form-data`, pole `file`: PNG, JPEG albo WebP, maks. 512 KB

Zastępuje poprzednie logo. Typ jest rozpoznawany po zawartości pliku, a nie po rozszerzeniu. Plik jest skanowany antywirusem.

**Odpowiedź `200`:** `CompanyResponse`

| Kod | Kiedy |
|---|---|
| 404 | pracodawca nie ma firmy |
| 413 | plik większy niż 512 KB |
| 415 | inny typ pliku (także SVG) |
| 422 | pusty plik albo wykryte zagrożenie (`File rejected by antivirus!`) |
| 503 | antywirus niedostępny |

---

### `GET /api/employer/accounts/company/logo`: pobranie logo

**Dostęp:** pracodawca (tylko własne logo).

**Odpowiedź `200`:** obrazek (`image/png`, `image/jpeg` albo `image/webp`), nie JSON. Wymaga nagłówka `Authorization`, więc nie zadziała bezpośrednio w `<img src>`.

| Kod | Kiedy |
|---|---|
| 404 | brak firmy albo logo (`Logo not found!`) |

---

### `DELETE /api/employer/accounts/company/logo`: usunięcie logo

**Dostęp:** pracodawca. Gdy firma nie ma logo, nic się nie dzieje.

**Odpowiedź `200`:** `CompanyResponse`

| Kod | Kiedy |
|---|---|
| 404 | pracodawca nie ma firmy |

---

## 5. CV (`/api/cvs`)

Dodanie CV odbywa się w dwóch krokach:

1. `POST /api/cvs/process`: skan antywirusowy, analiza w module AI i propozycja atrybutów. Szkic czeka godzinę.
2. `POST /api/cvs/save`: zatwierdzenie (ewentualnie poprawionych) atrybutów i zapis.

Nowo zapisane CV staje się **aktywne**, a poprzednie aktywne CV jest dezaktywowane. Kandydat ma maks. jedno aktywne CV.

### `GET /api/cvs`: własne CV

**Dostęp:** kandydat.
**Parametry query:** `limit` (1–50, domyślnie 20), `offset` (0–10 000).

Najpierw aktywne CV, potem pozostałe od najnowszych. Atrybuty CV zwraca [`GET /api/cvs/attributes/{cv_id}`](#get-apicvsattributescv_id-atrybuty-cv).

**Odpowiedź `200`:** `CVFileListResponse`

```json
{
  "total": 2,
  "items": [
    {
      "id": "…",
      "filename": "cv_jan.pdf",
      "is_active": true,
      "consent_at": "2026-12-12T10:00:00Z",
      "created_at": "2026-12-12T10:01:00Z"
    }
  ]
}
```

---

### `POST /api/cvs/process`: wgranie PDF i propozycja atrybutów

**Dostęp:** kandydat + potwierdzony e-mail.
**Body:** `multipart/form-data`

| Pole | Typ | Wymagane | Opis |
|---|---|---|---|
| `file` | plik | tak | PDF do 5 MB, nazwa z rozszerzeniem `.pdf` |
| `consent` | bool | tak | zgoda na przetwarzanie danych z CV (art. 22¹a Kodeksu pracy); musi być `true` |

Odpowiedź może trwać długo (do 120 s), bo moduł AI czeka na LLM.

**Odpowiedź `200`:** `CVDraftResponse`

```json
{
  "file_uuid": "…",
  "filename": "cv_jan.pdf",
  "job_categories": ["Information Technology (IT)"],
  "skills": ["Python", "SQL", "Docker"],
  "experience": "3-5"
}
```

`file_uuid` trzeba odesłać w `/save`. `experience` może być `null`, gdy moduł AI go nie rozpoznał.

| Kod | Kiedy |
|---|---|
| 413 | plik większy niż 5 MB |
| 415 | plik nie jest PDF (sprawdzana jest zawartość) albo nazwa nie kończy się na `.pdf` |
| 422 | brak zgody (`Consent to processing CV data is required!`), pusty plik, wykryte zagrożenie, niedozwolona treść |
| 502/503 (AI) | zob. [Błędy modułu AI](#błędy-modułu-ai) |
| 503 | antywirus, magazyn plików albo Redis niedostępny |

---

### `POST /api/cvs/save`: zapis CV ze szkicu

**Dostęp:** kandydat + potwierdzony e-mail.
**Body:** `application/json`, `CVSaveRequest`

```json
{
  "file_uuid": "…",
  "job_categories": ["Information Technology (IT)"],
  "skills": ["Python", "SQL", "Docker"],
  "experience": "3-5"
}
```

| Pole | Typ | Wymagane | Opis |
|---|---|---|---|
| `file_uuid` | UUID | tak | z odpowiedzi `/process` |
| `job_categories` | list[string] | tak | 0–3 [kategorie](#atrybuty-cv-i-ofert) |
| `skills` | list[string] | tak | 0–20 skilli |
| `experience` | string | **tak** | poziom doświadczenia; `null` niedozwolony |

**Odpowiedź `200`:** `CVFileResponse`

```json
{
  "id": "…",
  "filename": "cv_jan.pdf",
  "is_active": true,
  "consent_at": "2026-12-15T15:00:00Z",
  "created_at": "2026-12-15T15:02:10Z"
}
```

`id` to ten sam identyfikator co `file_uuid`. Moduł AI zapisuje CV w tle, więc tuż po zapisie odczyt atrybutów może zwrócić `409`.

| Kod | Kiedy |
|---|---|
| 404 | brak szkicu: wygasł, nie było `/process` albo należy do kogoś innego |
| 409 | to CV jest już zapisane (`This CV is already saved!`) |
| 422 | niepoprawne atrybuty (zob. [reguły](#atrybuty-cv-i-ofert)) |
| 502/503 (AI) | |
| 503 | Redis niedostępny |

---

### `GET /api/cvs/save-status/{cv_id}`: stan zapisu CV

**Dostęp:** kandydat.

Moduł AI zapisuje rekord w tle po `/save`. Odpytywać po `/save` co 2–3 s, aż `save_status` będzie równy `saved` albo `failed`; po minucie rzadziej, bo przy awarii ponawianie trwa do kilkunastu minut, a zbyt częste żądania wyczerpują [limit](#limity-żądań).

**Odpowiedź `200`:** `SaveStatusResponse`

```json
{ "id": "…", "save_status": "processing" }
```

| `save_status` | Znaczenie |
|---|---|
| `queued` | czeka w kolejce, także na ponowną próbę |
| `processing` | właśnie jest zapisywane |
| `saved` | zapisane; dopasowania mogą się jeszcze liczyć |
| `failed` | zapis przepadł, trzeba usunąć rekord i dodać go od nowa |

| Kod | Kiedy |
|---|---|
| 404 | kandydat nie ma takiego CV |
| 502/503 (AI) | |

---

### `GET /api/cvs/attributes/{cv_id}`: atrybuty CV

**Dostęp:** kandydat.

**Odpowiedź `200`:** `CVAttributesResponse`

```json
{
  "id": "…",
  "filename": "cv_jan.pdf",
  "job_categories": ["Information Technology (IT)"],
  "skills": ["Python", "SQL", "Docker"],
  "experience": "3-5"
}
```

| Kod | Kiedy |
|---|---|
| 404 | kandydat nie ma takiego CV |
| 409 | moduł AI jeszcze kończy zapis CV |
| 502/503 (AI) | |

---

### `PATCH /api/cvs/attributes/{cv_id}`: edycja atrybutów CV

**Dostęp:** kandydat.
**Body:** `application/json`, `CVAttributesUpdateRequest`

| Pole | Typ | `null` | Opis |
|---|---|---|---|
| `job_categories` | list[string] | nie | 1–3 kategorie; **zastępuje** listę |
| `skills` | list[string] | nie | 1–20 skilli; **zastępuje** całą listę |
| `experience` | string | nie | poziom doświadczenia |

Zmiana usuwa dotychczasowe dopasowania CV, moduł AI liczy je od nowa. Puste body tylko zwraca obecne atrybuty. Samego pliku nie da się podmienić, trzeba dodać nowe CV.

**Odpowiedź `200`:** `CVAttributesResponse` (stan po zmianie)

| Kod | Kiedy |
|---|---|
| 404 | kandydat nie ma takiego CV |
| 409 | moduł AI jeszcze kończy zapis CV |
| 422 | niepoprawne atrybuty, pusta lista |
| 502/503 (AI) | |

---

### `DELETE /api/cvs/delete/{cv_id}`: usunięcie CV

**Dostęp:** kandydat.

Usuwa CV z bazy, a w tle z modułu AI i magazynu plików. Działa też, gdy moduł AI jest niedostępny. Usunięcie aktywnego CV nie aktywuje innego.

**Odpowiedź `200`:** `"CV successfully deleted!"`

| Kod | Kiedy |
|---|---|
| 404 | kandydat nie ma takiego CV |
| 409 | CV jest dołączone do aplikacji |

---

## 6. Oferty pracodawcy (`/api/employer/offers`)

Dodanie oferty to te same dwa kroki co przy CV: `/process` → `/save`. Wszystkie endpointy zwracają `404` (`Company not found!`), gdy pracodawca nie ma firmy.

### `GET /api/employer/offers`: własne oferty

**Dostęp:** pracodawca.
**Parametry query:** `limit` (1–50, domyślnie 20), `offset` (0–10 000), opcjonalnie `status` (`draft` / `active` / `closed`).

Od najnowszych, także oferty zaplanowane, wygasłe i zamknięte. Wygasła oferta ma nadal status `active`, a `is_visible` mówi, czy kandydaci widzą ją teraz (firma musi być zatwierdzona). `is_visible` nie uwzględnia [stanu zapisu w module AI](#get-apiemployerofferssave-statusoffer_id-stan-zapisu-oferty). Pozycje nie mają opisu, formularza ani atrybutów, te zwraca [`GET /api/employer/offers/attributes/{offer_id}`](#get-apiemployeroffersattributesoffer_id-własna-oferta-z-atrybutami).

**Odpowiedź `200`:** `EmployerOfferListResponse`

```json
{
  "total": 1,
  "items": [
    {
      "id": "…",
      "title": "Python Developer",
      "work_mode": "hybrid",
      "city": "Kraków",
      "contract_type": "uop",
      "salary_min": "12000.00",
      "salary_max": "16000.00",
      "salary_currency": "PLN",
      "salary_period": "month",
      "status": "active",
      "active_from": "2026-12-20T07:00:00Z",
      "expires_at": "2027-01-31T22:59:00Z",
      "created_at": "2026-12-18T10:00:00Z",
      "is_visible": false,
      "applications_count": 12,
      "new_applications_count": 3
    }
  ]
}
```

| Pole | Opis |
|---|---|
| `applications_count` | wszystkie aplikacje na ofertę |
| `new_applications_count` | aplikacje jeszcze nieotwarte przez pracodawcę (status `submitted`) |

| Kod | Kiedy |
|---|---|
| 422 | niepoprawne `limit`, `offset` albo `status` |

---

### `POST /api/employer/offers/process`: dane oferty i propozycja atrybutów

**Dostęp:** pracodawca + potwierdzony e-mail + zatwierdzona firma.
**Body:** `application/json`, `JobOfferCreateRequest`

```json
{
  "title": "Python Developer",
  "description": "Szukamy osoby z doświadczeniem w Pythonie i SQL…",
  "work_mode": "hybrid",
  "city": "Kraków",
  "contract_type": "uop",
  "salary_min": 12000,
  "salary_max": 16000,
  "salary_currency": "PLN",
  "salary_period": "month",
  "active_from": "2026-12-20T08:00:00+01:00",
  "expires_at": "2027-01-31T23:59:00+01:00"
}
```

| Pole | Typ | Wymagane | Opis |
|---|---|---|---|
| `title` | string | tak | 1–255 znaków |
| `description` | string | tak | 1–20 000 znaków |
| `work_mode` | enum | tak | `remote`, `hybrid`, `office` |
| `city` | string \| null | poza `remote` | nazwa z [`/api/constants/cities`](#get-apiconstantscities-miasta-w-polsce) |
| `contract_type` | enum | tak | `uop`, `b2b`, `zlecenie` |
| `salary_min`, `salary_max` | liczba | tak | ≥ 0, `salary_min ≤ salary_max`; widełki są wymagane przez Kodeks pracy (art. 18³ca) |
| `salary_currency` | string | nie | 3 wielkie litery, domyślnie `PLN` |
| `salary_period` | enum | tak | `hour`, `month`, `year` |
| `active_from` | data \| null | nie | początek publikacji: od dziś do 90 dni naprzód; brak oznacza publikację od razu po `/save` |
| `expires_at` | data | tak | koniec publikacji: w przyszłości, po `active_from`, maks. 90 dni od początku publikacji |
| `application_form` | lista | nie | pytania do kandydata, zob. [Formularz aplikacyjny](#formularz-aplikacyjny); domyślnie brak |

Tytuł i opis są sprawdzane z blacklistą, a potem moderowane przez moduł AI. Odpowiedź może trwać do 120 s.

**Odpowiedź `200`:** `OfferDraftResponse`

```json
{
  "offer_uuid": "…",
  "title": "Python Developer",
  "job_categories": ["Information Technology (IT)"],
  "skills_required": ["Python", "SQL"],
  "skills_optional": ["Docker"],
  "experience": "3-5"
}
```

| Kod | Kiedy |
|---|---|
| 422 | niepoprawne lub niespójne dane, słowo z blacklisty, treść odrzucona przez moduł AI |
| 502/503 (AI) | |
| 503 | Redis niedostępny |

---

### `POST /api/employer/offers/save`: zapis oferty ze szkicu

**Dostęp:** pracodawca + potwierdzony e-mail + zatwierdzona firma.
**Body:** `application/json`, `OfferSaveRequest`

| Pole | Typ | Wymagane | Opis |
|---|---|---|---|
| `offer_uuid` | UUID | tak | z odpowiedzi `/process`, ważny godzinę |
| `job_categories` | list[string] | tak | 0–3 [kategorie](#atrybuty-cv-i-ofert) |
| `skills_required` | list[string] | tak | |
| `skills_optional` | list[string] | nie | domyślnie `[]`; łącznie z wymaganymi maks. 20 |
| `experience` | string \| null | nie | `null` lub brak: oferta bez wymaganego doświadczenia |

Pozostałe dane (tytuł, widełki, daty…) są brane ze szkicu. Oferta od razu ma status `active`, ale kandydaci widzą ją dopiero od `active_from`.

**Odpowiedź `200`:** [`JobOfferResponse`](#jobofferresponse)

| Kod | Kiedy |
|---|---|
| 404 | brak szkicu, wygasł albo należy do innej firmy |
| 409 | ta oferta jest już zapisana (`This offer is already saved!`) |
| 422 | niepoprawne atrybuty; dane szkicu przestały być poprawne, np. `expires_at` już minęło (`Offer draft is no longer valid: …`) |
| 502/503 (AI) | |
| 503 | Redis niedostępny |

---

### `GET /api/employer/offers/save-status/{offer_id}`: stan zapisu oferty

**Dostęp:** pracodawca.

Moduł AI zapisuje rekord w tle po `/save`. To nie to samo co `status` oferty (`active`, `closed`): dopóki `save_status` nie jest `saved`, oferty nie ma w wyszukiwarce ani w dopasowaniach. Odpytywać po `/save` co 2–3 s, aż `save_status` będzie równy `saved` albo `failed`; po minucie rzadziej, bo przy awarii ponawianie trwa do kilkunastu minut, a zbyt częste żądania wyczerpują [limit](#limity-żądań).

**Odpowiedź `200`:** `SaveStatusResponse`

```json
{ "id": "…", "save_status": "processing" }
```

| `save_status` | Znaczenie |
|---|---|
| `queued` | czeka w kolejce, także na ponowną próbę |
| `processing` | właśnie jest zapisywane |
| `saved` | zapisane; dopasowania mogą się jeszcze liczyć |
| `failed` | zapis przepadł, trzeba usunąć rekord i dodać go od nowa |

| Kod | Kiedy |
|---|---|
| 404 | brak firmy albo takiej oferty w firmie |
| 502/503 (AI) | |

---

### `GET /api/employer/offers/attributes/{offer_id}`: własna oferta z atrybutami

**Dostęp:** pracodawca. Działa też dla ofert zaplanowanych, wygasłych i zamkniętych.

**Odpowiedź `200`:** `JobOfferDetailsResponse`, czyli [`JobOfferResponse`](#jobofferresponse) oraz:

```json
{
  "job_categories": ["Information Technology (IT)"],
  "skills_required": ["Python", "SQL"],
  "skills_optional": ["Docker"],
  "experience": "3-5"
}
```

| Kod | Kiedy |
|---|---|
| 404 | firma nie ma takiej oferty |
| 409 | moduł AI jeszcze kończy zapis oferty |
| 502/503 (AI) | |

---

### `GET /api/employer/offers/matches/{offer_id}`: pasujący kandydaci

**Dostęp:** pracodawca.
**Parametry query:** `limit` (1–100, domyślnie 20), `offset` (0–10 000, domyślnie 0).

Najlepiej dopasowani kandydaci z aktywnym CV, którzy **nie aplikowali** na ofertę, od najwyższego wyniku. Tylko spełniający wymagania i z wynikiem powyżej progu modułu AI (domyślnie 0.4). Dane są anonimowe: bez nazwiska, kontaktu, pliku CV i identyfikatorów, bo kandydat nie zgodził się na udostępnienie ich tej firmie.

**Odpowiedź `200`:** `MatchingCandidatesResponse`

```json
{
  "pending": false,
  "total": 37,
  "items": [
    {
      "final_score": 0.7312,
      "required_score": 0.8123,
      "required_coverage": 1.0,
      "optional_score": 0.0,
      "optional_coverage": 0.0,
      "shared_categories": ["Information Technology (IT)"],
      "matched_required": [
        { "skill": "PostgreSQL", "best_cv_skill": "SQL", "similarity": 0.7841 }
      ],
      "matched_optional": [],
      "cv_categories": ["Information Technology (IT)"],
      "cv_experience": "3-5"
    }
  ]
}
```

Znaczenie pól wyniku: zob. [szczegóły aplikacji](#get-apiemployerapplicationsapplication_id-szczegóły-aplikacji). `pending` równe `true` oznacza, że część wyników jest jeszcze liczona i warto zapytać ponownie. `total` to liczba wszystkich pasujących kandydatów. W odróżnieniu od aplikacji wyniki są bieżące, więc zmieniają się po edycji CV lub oferty.

| Kod | Kiedy |
|---|---|
| 404 | firma nie ma takiej oferty |
| 409 | moduł AI jeszcze kończy zapis oferty |
| 502/503 (AI) | |

---

### `PATCH /api/employer/offers/attributes/{offer_id}`: edycja oferty

**Dostęp:** pracodawca.
**Body:** `application/json`, `JobOfferUpdateRequest`

| Pole | `null` | Opis |
|---|---|---|
| `title`, `description` | nie | jak przy `/process`; ponownie moderowane |
| `work_mode`, `contract_type`, `salary_min`, `salary_max`, `salary_currency`, `salary_period` | nie | jak przy `/process` |
| `city` | czyści | `null` tylko dla pracy zdalnej |
| `job_categories` | nie | 1–3 kategorie; zastępuje listę |
| `skills_required` | nie | min. 1; zastępuje listę wymaganych |
| `skills_optional` | nie | może być `[]`; zastępuje listę opcjonalnych |
| `experience` | czyści | `null`: oferta bez wymaganego doświadczenia |
| `active_from` | nie | tylko przed startem publikacji |
| `application_form` | nie | zastępuje cały [formularz](#formularz-aplikacyjny); `[]` usuwa pytania |

- `expires_at` zmienia się przez [`/extend`](#put-apiemployeroffersextendoffer_id-przedłużenie-oferty), w tym endpointcie jest ignorowane.
- Spójność (widełki, miasto) jest sprawdzana na ofercie po zmianie, więc można zmienić tylko jedno z pól.
- Zmiana treści lub atrybutów kasuje dopasowania i moduł AI liczy je od nowa. Zmiana pozostałych pól nie.
- Każda edycja, także samych widełek, wymaga działającego modułu AI.

**Odpowiedź `200`:** `JobOfferDetailsResponse` (stan po zmianie)

| Kod | Kiedy |
|---|---|
| 404 | firma nie ma takiej oferty |
| 409 | moduł AI jeszcze kończy zapis oferty; zmiana `active_from` po starcie publikacji |
| 422 | niepoprawne lub niespójne dane, słowo z blacklisty, odrzucenie przez moduł AI |
| 502/503 (AI) | oferta zostaje bez zmian |

---

### `PUT /api/employer/offers/extend/{offer_id}`: przedłużenie oferty

**Dostęp:** pracodawca.
**Body:** `{ "expires_at": "2027-02-28T23:59:00+01:00" }`

Działa dla ofert aktywnych, zaplanowanych i wygasłych najwyżej 30 dni temu (wznowienie). Nowa data musi być późniejsza niż obecna i niż teraz, a najwyżej 90 dni od początku publikacji (albo od teraz, gdy oferta już wystartowała).

**Odpowiedź `200`:** [`JobOfferResponse`](#jobofferresponse)

| Kod | Kiedy |
|---|---|
| 404 | firma nie ma takiej oferty |
| 409 | oferta zamknięta albo wygasła ponad 30 dni temu |
| 422 | data poza dozwolonym zakresem |

---

### `PUT /api/employer/offers/close/{offer_id}`: zamknięcie oferty

**Dostęp:** pracodawca. Bez body.

Ustawia status `closed`. Oferta od razu znika z wyszukiwarki, a aplikacje na nią zostają. **Zamkniętej oferty nie da się otworzyć ani przedłużyć.** Ponowne zamknięcie niczego nie zmienia.

**Odpowiedź `200`:** [`JobOfferResponse`](#jobofferresponse)

| Kod | Kiedy |
|---|---|
| 404 | firma nie ma takiej oferty |

---

### `DELETE /api/employer/offers/delete/{offer_id}`: usunięcie oferty

**Dostęp:** pracodawca.

Usuwa ofertę razem z aplikacjami na nią, a w tle z modułu AI.

**Odpowiedź `200`:** `"Offer successfully deleted!"`

| Kod | Kiedy |
|---|---|
| 404 | firma nie ma takiej oferty |

---

## 7. Oferty publiczne (`/api/offers`)

Widoczna jest oferta o statusie `active`, gdy `active_from ≤ teraz < expires_at`.

### `GET /api/offers/search`: wyszukiwanie ofert

**Dostęp:** publiczny.
**Parametry query** (wszystkie opcjonalne). Listy podaje się przez powtórzenie parametru:

```
GET /api/offers/search?skills=python&skills=sql&work_mode=remote&work_mode=hybrid&salary_min=10000&salary_period=month&limit=20
```

| Parametr | Typ | Opis |
|---|---|---|
| `skills` | list[string] | maks. 20, każdy 1–20 znaków; dopasowanie rozmyte, wielkość liter bez znaczenia |
| `categories` | list[string] | oferta ma co najmniej jedną z podanych |
| `experience` | string | oferty z tym poziomem **oraz** bez wymaganego doświadczenia; `5+` w URL jako `5%2B` |
| `work_mode` | list[enum] | dowolny z podanych |
| `city` | string | nazwa z listy miast; nie obejmuje ofert zdalnych bez miasta |
| `contract_type` | list[enum] | dowolny z podanych |
| `salary_min` | liczba | oferty, których **górna** granica widełek jest co najmniej taka; wymaga `salary_period` |
| `salary_period` | enum | `hour`, `month`, `year` |
| `salary_currency` | string | np. `PLN` |
| `limit` | int | 1–50, domyślnie 20 |
| `offset` | int | 0–10 000, domyślnie 0 |

Nieznany parametr (np. literówka w nazwie) daje `422`.

Sortowanie:

- **bez `skills`:** od ostatnio dodanych. Liczy się moment dodania oferty, a nie początek publikacji (`active_from`).
- **ze `skills`:** po trafności, czyli liczbie i podobieństwie pasujących skilli; moment dodania rozstrzyga remisy.

Kolejności nie da się wybrać parametrem. Oferty według dopasowania do CV zwraca [`GET /api/offers/matches`](#get-apioffersmatches-oferty-dopasowane-do-cv), ale bez filtrów, np. kategorii.

**Odpowiedź `200`:** `OfferSearchResponse`

```json
{
  "total": 37,
  "items": [
    {
      "id": "…",
      "company_id": "…",
      "company_name": "Firma Sp. z o.o.",
      "title": "Python Developer",
      "work_mode": "hybrid",
      "city": "Kraków",
      "contract_type": "uop",
      "salary_min": "12000.00",
      "salary_max": "16000.00",
      "salary_currency": "PLN",
      "salary_period": "month",
      "active_from": "2026-12-20T07:00:00Z",
      "expires_at": "2027-01-31T22:59:00Z",
      "job_categories": ["Information Technology (IT)"],
      "skills_required": ["Python", "SQL"],
      "experience": "3-5"
    }
  ]
}
```

`total` to liczba wszystkich pasujących ofert. Strona może mieć mniej pozycji niż `limit`, choć `total` wskazuje na więcej: oferta zamknięta przed chwilą jest pomijana, ale `total` może ją jeszcze liczyć. Koniec wyników trzeba więc poznawać po `offset + limit ≥ total`, a nie po liczbie pozycji.

| Kod | Kiedy |
|---|---|
| 422 | niepoprawne filtry: nieznane miasto, kategoria lub parametr, `salary_min` bez `salary_period` |
| 502/503 (AI) | |

---

### `GET /api/offers/matches`: oferty dopasowane do CV

**Dostęp:** kandydat.
**Parametry query:** `limit` (1–100, domyślnie 20), `offset` (0–10 000, domyślnie 0).

Widoczne oferty najlepiej dopasowane do aktywnego CV, od najwyższego wyniku. Bez ofert, na które kandydat już aplikował, których wymagań (doświadczenie, kategoria) nie spełnia albo z wynikiem poniżej progu modułu AI (domyślnie 0.4).

**Odpowiedź `200`:** `MatchingOffersResponse`

```json
{
  "pending": false,
  "total": 37,
  "items": [
    {
      "id": "…",
      "company_id": "…",
      "company_name": "Firma Sp. z o.o.",
      "title": "Python Developer",
      "work_mode": "hybrid",
      "city": "Kraków",
      "contract_type": "uop",
      "salary_min": "12000.00",
      "salary_max": "16000.00",
      "salary_currency": "PLN",
      "salary_period": "month",
      "active_from": "2026-12-20T07:00:00Z",
      "expires_at": "2027-01-31T22:59:00Z",
      "match": {
        "final_score": 0.7312,
        "required_score": 0.8123,
        "required_coverage": 1.0,
        "optional_score": 0.0,
        "optional_coverage": 0.0,
        "shared_categories": ["Information Technology (IT)"],
        "matched_required": [
          { "skill": "PostgreSQL", "best_cv_skill": "SQL", "similarity": 0.7841 }
        ],
        "matched_optional": []
      }
    }
  ]
}
```

Znaczenie pól `match`: zob. [szczegóły aplikacji](#get-apiemployerapplicationsapplication_id-szczegóły-aplikacji). `pending` równe `true` oznacza, że część wyników jest jeszcze liczona (np. tuż po dodaniu CV) i warto zapytać ponownie. `total` to liczba wszystkich dopasowanych ofert; koniec listy poznaje się po `offset + limit ≥ total`, bo strona może mieć mniej pozycji niż `limit` (oferta zamknięta przed chwilą jest pomijana).

Oferty, na które kandydat aplikował, są w [`GET /api/applications`](#get-apiapplications-własne-aplikacje), a wyszukiwarka nadal je pokazuje, bez oznaczenia.

Po złożeniu aplikacji oferta znika z listy i kolejne przesuwają się o jedną pozycję, więc przed pobraniem następnej strony trzeba to uwzględnić w `offset` albo odświeżyć listę.

| Kod | Kiedy |
|---|---|
| 404 | kandydat nie ma aktywnego CV (`Active CV not found!`) |
| 409 | moduł AI jeszcze kończy zapis CV |
| 502/503 (AI) | |

---

### `GET /api/offers/{offer_id}`: podgląd oferty

**Dostęp:** publiczny.

**Odpowiedź `200`:** `OfferPublicResponse`: te same pola co pozycja wyszukiwania oraz `description`, `skills_optional` i [`application_form`](#formularz-aplikacyjny).

| Kod | Kiedy |
|---|---|
| 404 | oferty nie ma albo nie jest widoczna (zaplanowana, wygasła, zamknięta) |
| 409 | moduł AI jeszcze kończy zapis oferty |
| 502/503 (AI) | |

---

## 8. Aplikacje (`/api/applications`, `/api/employer/applications`)

Pracodawca ustala pytania w polu [`application_form`](#formularz-aplikacyjny) oferty, a kandydat odpowiada na nie przy aplikowaniu. Na jedną ofertę można aplikować raz.

| Status | Znaczenie |
|---|---|
| `submitted` | złożona, pracodawca jej jeszcze nie otworzył |
| `in_review` | pracodawca otworzył szczegóły |
| `accepted`, `rejected` | decyzja pracodawcy |

### `POST /api/applications`: aplikowanie na ofertę

**Dostęp:** kandydat + potwierdzony e-mail.
**Body:** `application/json`, `ApplicationCreateRequest`

```json
{
  "offer_id": "…",
  "cv_id": "…",
  "answers": {
    "<id pytania tekstowego>": "Lubię Pythona",
    "<id pytania o liczbę>": 3,
    "<id pytania wielokrotnego wyboru>": ["polski", "angielski"]
  }
}
```

| Pole | Typ | Wymagane | Opis |
|---|---|---|---|
| `offer_id` | UUID | tak | widoczna oferta |
| `cv_id` | UUID \| null | nie | brak: aktywne CV kandydata |
| `answers` | obiekt | gdy są wymagane pytania | `id` pytania → odpowiedź w typie z [tabeli](#formularz-aplikacyjny) |

**Odpowiedź `200`:** `CandidateApplicationResponse`

```json
{
  "id": "…",
  "offer_id": "…",
  "offer_title": "Python Developer",
  "company_name": "Firma Sp. z o.o.",
  "status": "submitted",
  "applied_at": "2026-12-15T15:00:00Z",
  "status_changed_at": "2026-12-15T15:00:00Z",
  "cv_id": "…",
  "cv_filename": "cv_jan.pdf",
  "answers": [
    { "question_id": "…", "label": "Dlaczego chcesz u nas pracować?", "type": "long_text", "value": "Lubię Pythona" }
  ]
}
```

`answers` w odpowiedziach to lista z treścią pytań z chwili aplikowania. Pominięte pytanie opcjonalne ma `value: null`.

| Kod | Kiedy |
|---|---|
| 404 | oferty nie ma albo nie jest widoczna (`Offer not found!`); kandydat nie ma takiego CV (`CV not found!`) |
| 409 | kandydat już aplikował (`You have already applied for this offer!`); brak aktywnego CV; oferta lub CV zostały właśnie usunięte |
| 422 | brak wymaganej odpowiedzi (`Answer is required: …`), zła wartość (`Invalid answer to '…': …!`), słowo z blacklisty |
| 422 | odpowiedź na nieistniejące pytanie (`Application form has changed, reload the offer!`): trzeba ponownie pobrać ofertę |

---

### `GET /api/applications`: własne aplikacje

**Dostęp:** kandydat.
**Parametry query:** `limit` (1–50, domyślnie 20), `offset` (0–10 000).

Od najnowszych, także na oferty już niewidoczne. Kandydat nie widzi tu wyniku dopasowania, który dostaje pracodawca.

**Odpowiedź `200`:** `{"total": 3, "items": […]}`, pozycje jak w `CandidateApplicationResponse`, ale bez `cv_id`, `cv_filename` i `answers`.

---

### `GET /api/applications/{application_id}`: własna aplikacja

**Dostęp:** kandydat.

**Odpowiedź `200`:** `CandidateApplicationResponse`

| Kod | Kiedy |
|---|---|
| 404 | kandydat nie ma takiej aplikacji |

---

### `GET /api/employer/applications/offer/{offer_id}`: aplikacje na ofertę

**Dostęp:** pracodawca. Działa też dla ofert wygasłych i zamkniętych.
**Parametry query:** `status` (filtr), `limit` (1–50, domyślnie 20), `offset` (0–10 000).

Kolejność:

1. kandydaci spełniający wymagania oferty, od najwyższego `match_score`,
2. kandydaci niespełniający wymagań, od najwyższego `match_score`,
3. aplikacje bez policzonego wyniku, od najnowszych.

Pobranie listy nie zmienia statusów. `total` to liczba aplikacji po filtrze.

Wynik liczy moduł AI w tle, zwykle kilka sekund po aplikowaniu, i potem się on nie zmienia. `meets_requirements` równe `false` oznacza, że kandydat ma za małe doświadczenie albo nie ma wspólnej kategorii z ofertą. Oba pola są `null`, dopóki wynik nie jest policzony:

- zwykle przez kilka sekund po aplikowaniu,
- dłużej, gdy moduł AI nie działa albo jeszcze zapisuje CV; backend ponawia wtedy próby co najwyżej 10 minut,
- na stałe, gdy CV nie ma żadnych skilli.

**Odpowiedź `200`:** `EmployerApplicationListResponse`

```json
{
  "total": 1,
  "items": [
    {
      "id": "…",
      "offer_id": "…",
      "first_name": "Jan",
      "last_name": "Kowalski",
      "status": "submitted",
      "applied_at": "2026-12-15T15:00:00Z",
      "status_changed_at": "2026-12-15T15:00:00Z",
      "match_score": 0.7312,
      "meets_requirements": true
    }
  ]
}
```

| Kod | Kiedy |
|---|---|
| 404 | pracodawca nie ma firmy albo takiej oferty |

---

### `GET /api/employer/applications/{application_id}`: szczegóły aplikacji

**Dostęp:** pracodawca.

**Zmienia status `submitted` na `in_review`**, co widzi kandydat. Nie należy więc pobierać szczegółów z wyprzedzeniem, np. dla całej listy. Innych statusów nie rusza.

**Odpowiedź `200`:** `EmployerApplicationResponse`: pola z listy oraz `offer_title`, `email`, `phone`, `cv_filename`, `answers` i `match`, czyli uzasadnienie dopasowania (`null`, dopóki wynik nie jest policzony):

```json
{
  "passed": true,
  "rejection_reasons": [],
  "final_score": 0.7312,
  "required_score": 0.8123,
  "required_coverage": 1.0,
  "optional_score": 0.0,
  "optional_coverage": 0.0,
  "shared_categories": ["Information Technology (IT)"],
  "matched_required": [
    { "skill": "PostgreSQL", "best_cv_skill": "SQL", "similarity": 0.7841 }
  ],
  "matched_optional": [
    { "skill": "Kubernetes", "best_cv_skill": "Docker", "similarity": 0.5412 }
  ]
}
```

| Pole | Opis |
|---|---|
| `passed` | to samo co `meets_requirements` na liście |
| `rejection_reasons` | `experience`: za małe doświadczenie, `category`: brak wspólnej kategorii |
| `final_score` | to samo co `match_score`; zwykle 0–1, z premią za kategorie może przekroczyć 1 |
| `required_coverage`, `optional_coverage` | jaka część skilli wymaganych / opcjonalnych jest pokryta przez CV (0–1) |
| `required_score`, `optional_score` | średnie podobieństwo skilli pomnożone przez pokrycie |
| `matched_required`, `matched_optional` | **każdy** skill oferty z najbliższym skillem z CV, także gdy podobieństwo jest za małe, żeby go pokryć |

| Kod | Kiedy |
|---|---|
| 404 | nie ma takiej aplikacji na oferty tej firmy |

---

### `GET /api/employer/applications/{application_id}/cv`: plik CV

**Dostęp:** pracodawca. Nie zmienia statusu.

**Odpowiedź `200`:** plik `application/pdf` do pobrania, nie JSON. Wymaga nagłówka `Authorization`, więc zwykły link nie wystarczy.

| Kod | Kiedy |
|---|---|
| 404 | nie ma takiej aplikacji albo pliku (`CV file not found!`) |
| 503 | magazyn plików niedostępny |

---

### `PUT /api/employer/applications/{application_id}/status`: zmiana statusu

**Dostęp:** pracodawca.
**Body:** `{ "status": "accepted" }`: `in_review`, `accepted` albo `rejected`. Decyzję można zmienić, ale do `submitted` nie da się wrócić.

**Odpowiedź `200`:** `EmployerApplicationResponse`

| Kod | Kiedy |
|---|---|
| 404 | nie ma takiej aplikacji na oferty tej firmy |
| 422 | niedozwolony status |

---

## 9. Stałe (`/api/constants`)

Wartości do budowania formularzy i walidacji po stronie frontendu. Wszystkie endpointy są publiczne i podlegają tylko limitowi ogólnemu (100 / minutę). `/api/constants` i `/api/constants/attributes` mają nagłówek `Cache-Control` (10 minut), więc przeglądarka nie musi pytać o nie na każdej stronie.

### `GET /api/constants`: limity i listy wartości backendu

**Dostęp:** publiczny. Nie zależy od modułu AI.

**Odpowiedź `200`:** `ConstantsResponse`

```json
{
  "password_min_length": 8,
  "password_max_length": 128,
  "candidate_name_max_length": 100,
  "company_name_max_length": 255,
  "company_description_max_length": 5000,
  "max_logo_bytes": 524288,
  "allowed_logo_content_types": ["image/png", "image/jpeg", "image/webp"],
  "max_cv_bytes": 5242880,
  "work_modes": ["remote", "hybrid", "office"],
  "contract_types": ["uop", "b2b", "zlecenie"],
  "salary_periods": ["hour", "month", "year"],
  "offer_title_max_length": 255,
  "offer_description_max_length": 20000,
  "offer_salary_max": 9999999999,
  "offer_max_duration_days": 90,
  "offer_max_start_delay_days": 90,
  "offer_reopen_window_days": 30,
  "offer_search_max_limit": 50,
  "offer_search_max_offset": 10000,
  "city_search_max_length": 40,
  "application_question_types": ["short_text", "long_text", "number", "boolean", "single_choice", "multi_choice"],
  "application_max_questions": 20,
  "application_question_max_length": 300,
  "application_max_options": 20,
  "application_option_max_length": 100,
  "application_short_text_max_length": 500,
  "application_long_text_max_length": 5000
}
```

---

### `GET /api/constants/attributes`: kategorie, doświadczenie i limity skilli

**Dostęp:** publiczny.

Wartości pochodzą z modułu AI, a backend trzyma je godzinę w Redisie. Po zmianie w module AI nowe wartości pojawią się więc najpóźniej po nieco ponad godzinie.

**Odpowiedź `200`:** `AttributeConstantsResponse`

```json
{
  "job_categories": ["Administrative & Office", "…", "Other"],
  "max_job_categories": 3,
  "experience_levels": ["0", "0-2", "3-5", "5+"],
  "max_skills": 20,
  "max_skill_length": 20
}
```

Kategorie są alfabetycznie, z `Other` na końcu, a poziomy doświadczenia od najniższego. W ofercie `max_skills` dotyczy skilli wymaganych i opcjonalnych łącznie.

| Kod | Kiedy |
|---|---|
| 502/503 (AI) | wartości nie ma w Redisie, a moduł AI nie działa |

---

### `GET /api/constants/cities`: miasta w Polsce

**Dostęp:** publiczny.

| Parametr | Typ | Domyślnie | Opis |
|---|---|---|---|
| `q` | string | brak | wpisany tekst, maks. 40 znaków |
| `limit` | int | 10 | 1–50; działa tylko razem z `q` |

- **Bez `q`:** wszystkie miasta alfabetycznie.
- **Z `q`:** podpowiedzi do autouzupełniania, od najlepiej pasujących. Polskie znaki i wielkość liter nie mają znaczenia (`lodz` → Łódź), drobne literówki są tolerowane (`krakuw` → Kraków).

**Odpowiedź `200`:** `list[CityResponse]` (może być pusta)

```json
[ { "name": "Kraków", "voivodeship": "małopolskie" } ]
```

Ta sama nazwa może wystąpić kilka razy, w różnych województwach. W profilu i ofertach zapisywana jest sama nazwa.

---

## 10. Health (`/api/health`)

### `GET /api/health`: czy aplikacja działa

**Dostęp:** publiczny, bez limitu żądań (ale zbanowane IP dostaje `429`).

Dla monitoringu. Równolegle sprawdza bazę, ClamAV, Redisa i magazyn plików, każde z limitem 5 s, ale zwraca sam ogólny wynik. Która usługa nie działa, a także stan modułu AI, widzi tylko admin: [`GET /api/admin/health`](#get-apiadminhealth-stan-obu-modułów). Poczty nie sprawdza.

| Kod | Body | Kiedy |
|---|---|---|
| 200 | `{ "status": "ok" }` | wszystkie sprawdzenia przeszły |
| 503 | `{ "status": "error" }` | co najmniej jedno nie przeszło |

---

## 11. Panel admina (`/api/admin`)

**Dostęp do wszystkich endpointów:** admin. Każda inna rola dostaje `403`. Przez API nie da się założyć konta admina.

Decyzje (blokada, odblokowanie, zatwierdzenie, odrzucenie) trafiają do historii działań. `reason` ma 1–1000 znaków.

### `GET /api/admin/users`: wszystkie konta

**Parametry query:** `limit` (1–50, domyślnie 20), `offset` (0–10 000), opcjonalnie:

| Parametr | Opis |
|---|---|
| `role` | `candidate`, `employer`, `admin` |
| `is_blocked` | `true` / `false` |
| `search` | fragment e-maila, imienia i nazwiska, nazwy firmy albo NIP-u, 1–100 znaków, bez rozróżniania wielkości liter |

**Odpowiedź `200`**, od najnowszych kont:

```json
{
  "total": 1,
  "items": [
    {
      "id": "…",
      "email": "hr@firma.example",
      "role": "employer",
      "email_verified_at": "2026-12-15T15:10:00Z",
      "created_at": "2026-12-15T15:00:00Z",
      "is_blocked": false,
      "first_name": null,
      "last_name": null,
      "company": { "id": "…", "name": "Firma Sp. z o.o.", "nip": "1234563218", "approval_status": "pending" }
    }
  ]
}
```

`first_name` i `last_name` ma tylko kandydat, a `company` tylko pracodawca.

---

### `GET /api/admin/users/{user_id}`: szczegóły konta

**Odpowiedź `200`:** pola jak na liście oraz `cv_count`, `application_count` i `offer_count`. Telefonu, treści CV i aplikacji admin nie widzi.

| Kod | Kiedy |
|---|---|
| 404 | nie ma takiego konta (`User not found!`) |

---

### `PUT /api/admin/users/block/{user_id}`: blokada konta

**Body:** `{ "reason": "Fałszywe ogłoszenia" }` (wymagane)

Działa od następnego żądania użytkownika. Oferty zablokowanego pracodawcy i CV zablokowanego kandydata znikają z wyszukiwania i dopasowań. Aplikacje zostają.

**Odpowiedź `200`:** szczegóły konta po zmianie

| Kod | Kiedy |
|---|---|
| 404 | nie ma takiego konta |
| 409 | konto jest już zablokowane (`User is already blocked!`) albo to konto admina (`Admin accounts cannot be blocked!`) |

---

### `PUT /api/admin/users/unblock/{user_id}`: odblokowanie konta

**Body:** opcjonalne, `{ "reason": "Pomyłka" }`

Trwające oferty albo aktywne CV wracają do serwisu.

**Odpowiedź `200`:** szczegóły konta po zmianie

| Kod | Kiedy |
|---|---|
| 404 | nie ma takiego konta |
| 409 | konto nie jest zablokowane (`User is not blocked!`) |

---

### `GET /api/admin/companies`: firmy do oceny

**Parametry query:** `limit`, `offset` jak wyżej, opcjonalnie `status` (`pending` / `approved` / `rejected`).

Od najdawniej zarejestrowanych, więc `status=pending` daje kolejkę do oceny.

**Odpowiedź `200`:** `{ "total": …, "items": [ … ] }`, pozycja:

```json
{
  "id": "…",
  "name": "Firma Sp. z o.o.",
  "nip": "1234563218",
  "contact_email": "rekrutacja@firma.example",
  "description": null,
  "approval_status": "pending",
  "approval_decided_at": null,
  "rejection_reason": null,
  "owner_id": "…",
  "owner_email": "hr@firma.example",
  "owner_email_verified_at": null,
  "owner_is_blocked": false,
  "registered_at": "2026-12-15T15:00:00Z"
}
```

---

### `PUT /api/admin/companies/approve/{company_id}`: zatwierdzenie firmy

**Body:** opcjonalne, `{ "reason": "NIP zgodny z REGON" }` (tylko do historii, pracodawca tego nie widzi)

Pracodawca może dodawać oferty i dostaje mail. Można też zatwierdzić firmę odrzuconą wcześniej; jej trwające oferty wtedy wracają.

**Odpowiedź `200`:** firma po zmianie, jak na liście

| Kod | Kiedy |
|---|---|
| 404 | nie ma takiej firmy |
| 409 | już zatwierdzona (`Company is already approved!`) albo właściciel nie potwierdził e-maila (`Owner has not verified the email address yet!`) |

---

### `PUT /api/admin/companies/reject/{company_id}`: odrzucenie firmy

**Body:** `{ "reason": "NIP należy do innej firmy" }` (wymagane; **pracodawca widzi ten tekst** w profilu firmy i w mailu)

Działa też na firmę zatwierdzoną: cofa zatwierdzenie i ukrywa jej oferty. Pracodawca może dalej się logować i czytać otrzymane aplikacje. Żeby odebrać mu dostęp, trzeba zablokować konto.

**Odpowiedź `200`:** firma po zmianie

| Kod | Kiedy |
|---|---|
| 404 | nie ma takiej firmy |
| 409 | już odrzucona (`Company is already rejected!`) |

---

### `GET /api/admin/actions`: historia działań adminów

**Parametry query:** `limit`, `offset` jak wyżej, opcjonalnie `action` (`block_user`, `unblock_user`, `approve_company`, `reject_company`), `admin_id`, `user_id` (konto, którego dotyczy działanie; przy firmie jej właściciel).

**Odpowiedź `200`**, od najnowszych:

```json
{
  "total": 1,
  "items": [
    {
      "id": 7,
      "action": "reject_company",
      "created_at": "2026-12-24T10:00:00Z",
      "admin_id": "…",
      "admin_email": "admin@example.com",
      "user_id": "…",
      "user_email": "hr@firma.example",
      "reason": "NIP należy do innej firmy",
      "company_name": "Firma Sp. z o.o.",
      "company_nip": "1234563218"
    }
  ]
}
```

Dane firmy są z chwili decyzji. Po usunięciu konta wpis zostaje, ale adres e-mail jest `null`.

---

### `GET /api/admin/health`: stan obu modułów

**Odpowiedź `200`** (zawsze, wynik jest w body):

```json
{
  "status": "error",
  "backend": {
    "status": "ok",
    "checks": { "database": "ok", "clamav": "ok", "redis": "ok", "storage": "ok" }
  },
  "ai_module": {
    "status": "error",
    "checks": { "database": "ok", "redis": "ok", "llm": "timeout", "embedding": "ok", "guard": "ok" }
  }
}
```

`checks.*`: `"ok"`, `"timeout"` albo `"error"`; opis błędu jest w logach. `ai_module.status` równe `"unavailable"` z pustym `checks` oznacza, że moduł AI w ogóle nie odpowiada. Gdy nie działa baza backendu, ten endpoint też nie zadziała, bo nie da się sprawdzić roli.

---

### `GET /api/admin/outbox`: zaległe zadania w tle

**Parametry query:** `limit`, `offset` jak wyżej.

Zadania po co najmniej jednej nieudanej próbie oraz takie, które czekają ponad 5 minut bez żadnej (nie działa pętla w tle).

**Odpowiedź `200`**, od najstarszych:

```json
{
  "total": 3,
  "mails": 2,
  "sync": 1,
  "items": [
    {
      "id": 120,
      "kind": "email_verification",
      "entity_id": "…",
      "owner_id": "…",
      "created_at": "2026-12-24T09:00:00Z",
      "available_at": "2026-12-24T09:12:00Z",
      "attempts": 6,
      "last_error": "MailError('…')"
    }
  ]
}
```

| Pole | Znaczenie |
|---|---|
| `mails` | niewysłane maile; więcej niż 0 zwykle oznacza problem z pocztą |
| `sync` | zmiany, które nie dotarły do modułu AI albo magazynu plików |
| `available_at` | kiedy będzie następna próba (zadania ponawiają się same) |

---

## 12. Typy wspólne

### `UserResponse`

```json
{
  "id": "…",
  "email": "jan@example.com",
  "role": "candidate",
  "email_verified_at": null,
  "created_at": "2026-12-15T15:00:00Z"
}
```

`role`: `candidate`, `employer` albo `admin`. `email_verified_at` równe `null` oznacza niepotwierdzony adres: nie da się wtedy dodawać CV ani ofert.

### `JobOfferResponse`

```json
{
  "id": "…",
  "company_id": "…",
  "title": "Python Developer",
  "description": "Szukamy osoby…",
  "work_mode": "hybrid",
  "city": "Kraków",
  "contract_type": "uop",
  "salary_min": "12000.00",
  "salary_max": "16000.00",
  "salary_currency": "PLN",
  "salary_period": "month",
  "status": "active",
  "active_from": "2026-12-20T07:00:00Z",
  "expires_at": "2027-01-31T22:59:00Z",
  "created_at": "2026-12-15T15:00:00Z",
  "application_form": []
}
```

`status`: `active` albo `closed` (`draft` istnieje w modelu, ale nie jest używany). Wygasła i zaplanowana oferta też ma status `active`, o widoczności decydują daty.

### Formularz aplikacyjny

Pole `application_form` oferty: lista maks. 20 pytań do kandydata, w kolejności wyświetlania.

```json
[
  { "id": "…", "label": "Dlaczego chcesz u nas pracować?", "type": "long_text", "required": true, "options": [] },
  { "id": "…", "label": "Języki", "type": "multi_choice", "required": false, "options": ["polski", "angielski"] }
]
```

| Pole | Wymagane | Opis |
|---|---|---|
| `id` | nie | nadaje je backend; przy edycji warto odesłać dotychczasowe (1–36 znaków: litery, cyfry, `_`, `-`) |
| `label` | tak | treść pytania, 1–300 znaków, sprawdzana z blacklistą |
| `type` | tak | zob. niżej |
| `required` | nie | domyślnie `true` |
| `options` | dla pytań wyboru | 2–20 różnych opcji po 1–100 znaków; dla innych typów niedozwolone |

| `type` | Odpowiedź kandydata |
|---|---|
| `short_text` | tekst do 500 znaków |
| `long_text` | tekst do 5000 znaków |
| `number` | liczba (nie napis) |
| `boolean` | `true` albo `false`; przy wymaganym pytaniu `false` też jest odpowiedzią |
| `single_choice` | jedna z opcji |
| `multi_choice` | lista opcji bez powtórzeń |

Formularz można zmieniać także po pierwszych aplikacjach: złożone aplikacje zachowują pytania, na które odpowiadał kandydat.

### Atrybuty CV i ofert

Kategorie, skille i doświadczenie są przechowywane w module AI i to on je sprawdza. Backend ogranicza tylko rozmiar żądania (maks. 50 pozycji na listę, maks. 100 znaków na wartość).

| Reguła | Komunikat (`422`) |
|---|---|
| maks. 3 kategorie | `Exceeded maximum number of job categories!` |
| kategoria z zamkniętej listy | `Wrong job category format!` |
| doświadczenie: `"0"` (stażysta), `"0-2"` (junior), `"3-5"` (mid), `"5+"` (senior) | `Wrong experience format!` |
| maks. 20 skilli (dla oferty wymagane i opcjonalne łącznie) | `Exceeded maximum number of skills!` |
| skill maks. 20 znaków | `Exceeded maximum length of skill: <skill>` |
| moderacja skilli | `Inappropriate content, job skill blacklisted!`, `Inappropriate content!` |

Dozwolone kategorie (dokładnie w tej pisowni):

`Information Technology (IT)`, `Data & Artificial Intelligence`, `Engineering & Architecture`, `Finance & Accounting`, `Sales & Business Development`, `Marketing`, `PR & Advertising`, `Design & Creative`, `Human Resources (HR)`, `Supply Chain & Logistics`, `Manufacturing & Production`, `Healthcare & Medical`, `Research & Science`, `Legal & Compliance`, `Project & Product Management`, `Customer Service & Support`, `Administrative & Office`, `Education & Training`, `Quality Assurance (QA)`, `Construction & Real Estate`, `Hospitality & Tourism`, `General Business / Executive`, `Other`.

Źródłem tych wartości jest `app/resources/constants.py` **w module AI**. Frontend powinien je pobierać z [`GET /api/constants/attributes`](#get-apiconstantsattributes-kategorie-doświadczenie-i-limity-skilli), a nie wpisywać na stałe.

### Schematy

Wszystkie schematy żądań i odpowiedzi są w `app/models/schemas.py`. Nieznane pola w body JSON są ignorowane (wyjątek: parametry `GET /api/offers/search`).
