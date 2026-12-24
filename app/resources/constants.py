"""Stałe aplikacji: limity, czasy życia i progi.

Ustawienia zależne od środowiska (adresy usług, klucze) są w ``app.config``.
"""

# --- Hasła ---

PASSWORD_MIN_LENGTH = 8
# Górny limit chroni przed wysyłaniem ogromnych haseł, których hashowanie
# Argon2 zajmowałoby dużo czasu.
PASSWORD_MAX_LENGTH = 128

# --- Profil kandydata ---

# Tyle samo co kolumny candidate_profiles.first_name / last_name (String(100)).
CANDIDATE_NAME_MAX_LENGTH = 100

# --- Profil firmy ---

COMPANY_NAME_MAX_LENGTH = 255
COMPANY_DESCRIPTION_MAX_LENGTH = 5000

# --- Oferty pracy ---

# Tyle samo co kolumna job_offers.title (String(255)).
OFFER_TITLE_MAX_LENGTH = 255
OFFER_DESCRIPTION_MAX_LENGTH = 20000
# Kolumny salary_min / salary_max to Numeric(12, 2), czyli najwyżej 10 cyfr przed przecinkiem.
OFFER_SALARY_MAX = 10**10 - 1
# Najdłuższy czas publikacji oferty, liczony od początku publikacji (active_from).
OFFER_MAX_DURATION_DAYS = 90
# Jak daleko w przód można zaplanować początek publikacji oferty (active_from).
OFFER_MAX_START_DELAY_DAYS = 90
# Przez ile dni po wygaśnięciu można wznowić ofertę (przedłużyć expires_at). Tyle samo
# co MATCH_RETENTION_DAYS w module AI, który potem usuwa wyniki dopasowań oferty.
OFFER_REOPEN_WINDOW_DAYS = 30
# Ile czeka szkic oferty między /process a /save. Tyle samo co REDIS_DRAFT_TTL w module AI,
# bo po tym czasie znika tam szkic i /save i tak by się nie udał.
OFFER_DRAFT_TTL_SECONDS = 60 * 60

# --- Wyszukiwanie ofert (GET /api/offers/search) ---

# Filtruje, sortuje i stronicuje wyszukiwarka modułu AI (na kopii pól ofert z backendu).
OFFER_SEARCH_DEFAULT_LIMIT = 20
OFFER_SEARCH_MAX_LIMIT = 50
# Najdalsze przesunięcie wyników; tyle samo co SEARCH_MAX_OFFSET w module AI.
OFFER_SEARCH_MAX_OFFSET = 10_000

# --- Aplikacje na oferty (zob. app.services.applications) ---

# Pytania pracodawcy w formularzu aplikacyjnym oferty.
APPLICATION_MAX_QUESTIONS = 20
APPLICATION_QUESTION_MAX_LENGTH = 300
APPLICATION_MAX_OPTIONS = 20
APPLICATION_OPTION_MAX_LENGTH = 100
# Odpowiedzi kandydata.
APPLICATION_SHORT_TEXT_MAX_LENGTH = 500
APPLICATION_LONG_TEXT_MAX_LENGTH = 5000
APPLICATION_NUMBER_MAX = 10**12

APPLICATION_LIST_DEFAULT_LIMIT = 20
APPLICATION_LIST_MAX_LIMIT = 50
APPLICATION_LIST_MAX_OFFSET = 10_000

# --- Dopasowania: kandydaci do oferty (GET /api/employer/offers/matches/{offer_id})
# i oferty do CV kandydata (GET /api/offers/matches) ---

OFFER_MATCHES_DEFAULT_LIMIT = 20
# Tyle samo co największy limit /matches w module AI.
OFFER_MATCHES_MAX_LIMIT = 100
# Tyle samo co SEARCH_MAX_OFFSET w module AI.
OFFER_MATCHES_MAX_OFFSET = 10_000
# Tyle samo co MAX_MATCH_EXCLUSIONS w module AI.
OFFER_MATCHES_MAX_EXCLUSIONS = 10_000

# --- Miasta (zob. app.services.cities) ---

# Preferowane miasto kandydata; tyle samo co kolumna ``candidate_profiles.preferred_city``.
CITY_MAX_LENGTH = 100

# Wyszukiwanie miast (GET /api/constants/cities?q=...). Najdłuższa nazwa
# ("Ostrowiec Świętokrzyski") ma 23 znaki, więc dłuższy tekst i tak nic nie znajdzie;
# limit ogranicza też koszt porównań z literówkami.
CITY_SEARCH_MAX_LENGTH = 40
CITY_SEARCH_DEFAULT_LIMIT = 10
CITY_SEARCH_MAX_LIMIT = 50

# --- Logo firmy (przechowywane w bazie, companies.logo) ---

# Duże obrazy w bazie spowalniają kopie zapasowe i zapytania, a logo i tak jest małe.
MAX_LOGO_BYTES = 512 * 1024
# Bez SVG: może zawierać skrypty (XSS), gdy przeglądarka otworzy go bezpośrednio.
ALLOWED_LOGO_CONTENT_TYPES = ("image/png", "image/jpeg", "image/webp")

# --- CV kandydata (plik w SeaweedFS, atrybuty w module AI) ---

MAX_CV_BYTES = 5 * 1024 * 1024
# Największe żądanie do API (zob. app.security.request_limit): plik CV i zapas na resztę formularza.
MAX_REQUEST_BYTES = MAX_CV_BYTES + 1024 * 1024
# Tyle samo co kolumna cv_files.filename (String(255)).
CV_FILENAME_MAX_LENGTH = 255
# Ile czeka szkic CV między /process a /save. Tyle samo co REDIS_DRAFT_TTL w module AI,
# bo po tym czasie znika tam szkic i /save i tak by się nie udał.
CV_DRAFT_TTL_SECONDS = 60 * 60
# Luźne limity rozmiaru atrybutów w /save (CV i ofert), chroniące przed ogromnymi żądaniami.
# Właściwe reguły (lista kategorii, maks. liczba i długość skilli) sprawdza moduł AI.
CV_ATTRIBUTE_MAX_ITEMS = 50
CV_ATTRIBUTE_MAX_LENGTH = 100

# --- Stałe dla frontendu (GET /api/constants...) ---

# Jak długo stałe pobrane z modułu AI są trzymane w Redisie. Zmieniają się tylko przy
# wdrożeniu modułu AI, więc nie trzeba go pytać przy każdym żądaniu.
AI_CONSTANTS_CACHE_SECONDS = 60 * 60
# Jak długo przeglądarka może używać pobranych stałych bez ponownego żądania.
CONSTANTS_BROWSER_CACHE_SECONDS = 10 * 60

# --- Outbox: synchronizacja z modułem AI i magazynem (zob. app.services.outbox) ---

# Jak często pętla sprawdza nowe wpisy, gdy nie ma nic do zrobienia.
OUTBOX_POLL_SECONDS = 1
# Limit czasu jednej próby. Zapas na moderację treści przez LLM przy jej przywracaniu.
OUTBOX_SEND_TIMEOUT_SECONDS = 60
# Odstęp po pierwszej nieudanej próbie; po każdej kolejnej dwa razy dłuższy, do maksimum.
OUTBOX_RETRY_BASE_SECONDS = 5
OUTBOX_RETRY_MAX_SECONDS = 10 * 60
# Od tylu nieudanych prób błąd jest logowany jako ERROR, a nie WARNING.
OUTBOX_ALERT_ATTEMPTS = 10
# Po jakim czasie strażnik sprawdza, czy zmiana przyjęta przez moduł AI jest też w bazie.
# Dłużej niż moduł AI może zapisywać rekord w tle (5 prób po najwyżej 120 s).
OUTBOX_GUARD_DELAY_SECONDS = 15 * 60
# Drugie sprawdzenie po /save, gdy worker modułu AI długo stał. Dłużej niż zadanie może
# czekać w jego kolejce (arq porzuca je po dobie), więc potem nic już nie powstanie.
OUTBOX_LATE_GUARD_DELAY_SECONDS = 25 * 60 * 60
# Kiedy sprawdzić, czy plik ze szkicu CV został zapisany: po wygaśnięciu szkicu, z zapasem
# na /save rozpoczęte w ostatniej chwili.
OUTBOX_CV_DRAFT_FILE_DELAY_SECONDS = 2 * CV_DRAFT_TTL_SECONDS

# --- Logowanie ---

# Ważność tokenu dostępu (JWT). Zmiana dotyczy tylko nowo wydanych tokenów.
ACCESS_TOKEN_MINUTES = 60
# Ważność linku do resetu hasła. Tyle też outbox próbuje wysłać maila z linkiem.
PASSWORD_RESET_TOKEN_MINUTES = 30
# Ważność linku potwierdzającego e-mail; tak samo długo outbox próbuje go wysłać.
EMAIL_VERIFICATION_TOKEN_HOURS = 24

# --- Limity żądań z jednego IP (zob. app.security.rate_limit) ---

# Ogólny limit na całe API (bez /api/health), wspólny dla wszystkich endpointów.
# Hojny, bo jeden adres IP często współdzieli wiele osób (uczelnia, biuro).
# Endpointy z własnym limitem podlegają obu.
API_RATE_LIMIT = 100
API_RATE_WINDOW_SECONDS = 60

# Rejestracja kandydata i pracodawcy (wspólny limit).
REGISTER_RATE_LIMIT = 10
REGISTER_RATE_WINDOW_SECONDS = 60 * 60

# Próby logowania, udane i nieudane.
LOGIN_RATE_LIMIT = 20
LOGIN_RATE_WINDOW_SECONDS = 15 * 60

# Próby logowania na jeden adres e-mail, ze wszystkich IP razem. Udane logowanie zeruje licznik.
LOGIN_ACCOUNT_RATE_LIMIT = 10
LOGIN_ACCOUNT_RATE_WINDOW_SECONDS = 15 * 60

# Maile, które na podany adres może wysłać niezalogowana osoba (reset hasła, próba ponownej
# rejestracji), ze wszystkich IP razem. Nadmiarowe są po cichu pomijane.
ACCOUNT_MAIL_RATE_LIMIT = 3
ACCOUNT_MAIL_RATE_WINDOW_SECONDS = 60 * 60

# Zmiana hasła (potwierdzana obecnym, więc limit utrudnia jego zgadywanie).
CHANGE_PASSWORD_RATE_LIMIT = 5
CHANGE_PASSWORD_RATE_WINDOW_SECONDS = 15 * 60

# Prośby o link do resetu hasła. Każda może wysłać maila, więc limit chroni przed
# zasypywaniem cudzej skrzynki.
FORGOT_PASSWORD_RATE_LIMIT = 5
FORGOT_PASSWORD_RATE_WINDOW_SECONDS = 60 * 60

# Ponowne wysłanie linku potwierdzającego e-mail.
RESEND_VERIFICATION_RATE_LIMIT = 5
RESEND_VERIFICATION_RATE_WINDOW_SECONDS = 60 * 60

# Usuwanie konta (potwierdzane hasłem, więc limit utrudnia jego zgadywanie).
DELETE_ACCOUNT_RATE_LIMIT = 5
DELETE_ACCOUNT_RATE_WINDOW_SECONDS = 15 * 60

# Wgrywanie logo firmy. Każdy plik jest skanowany przez ClamAV, więc limit
# chroni antywirusa przed zalaniem żądaniami.
UPLOAD_RATE_LIMIT = 20
UPLOAD_RATE_WINDOW_SECONDS = 60 * 60

# Żądania do modułu AI: /process i /save dla CV i ofert (wspólny limit). /process wywołuje
# LLM. Jedno CV albo jedna oferta to dwa żądania, więc to około 30 na godzinę.
AI_MODULE_RATE_LIMIT = 60
AI_MODULE_RATE_WINDOW_SECONDS = 60 * 60

# --- Bany IP (zob. app.security.rate_limit) ---

# Tyle odrzuceń przez limitery (łącznie ze wszystkich) daje bana...
BAN_THRESHOLD = 3
# ...jeśli zdarzą się w tym czasie (liczonym od pierwszego odrzucenia).
VIOLATION_WINDOW_SECONDS = 24 * 60 * 60
# Długość bana na całe API.
BAN_SECONDS = 20 * 60

# Panel admina: uzasadnienie decyzji i szukany tekst (e-mail, nazwisko, firma, NIP).
ADMIN_REASON_MAX_LENGTH = 1000
ADMIN_SEARCH_MAX_LENGTH = 100

# Po ilu sekundach czekania wpis outboxa bez żadnej próby jest zaległy (pętla nie działa).
OUTBOX_OVERDUE_SECONDS = 5 * 60

# Mail o decyzji w sprawie firmy, którego przez tyle godzin nie udało się wysłać, jest porzucany.
COMPANY_DECISION_MAIL_HOURS = 72

# Moduł AI sprawdza swoje usługi równolegle, każdą do 5 s.
AI_HEALTH_TIMEOUT_SECONDS = 8
