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

# --- Miasta (zob. app.cities) ---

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

# --- Logowanie ---

# Ważność tokenu dostępu (JWT). Zmiana dotyczy tylko nowo wydanych tokenów.
ACCESS_TOKEN_MINUTES = 60

# --- Limity żądań z jednego IP (zob. app.rate_limit) ---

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

# Usuwanie konta (potwierdzane hasłem, więc limit utrudnia jego zgadywanie).
DELETE_ACCOUNT_RATE_LIMIT = 5
DELETE_ACCOUNT_RATE_WINDOW_SECONDS = 15 * 60

# Wgrywanie plików (logo firmy). Każdy plik jest skanowany przez ClamAV, więc limit
# chroni antywirusa przed zalaniem żądaniami.
UPLOAD_RATE_LIMIT = 20
UPLOAD_RATE_WINDOW_SECONDS = 60 * 60

# --- Bany IP (zob. app.rate_limit) ---

# Tyle odrzuceń przez limitery (łącznie ze wszystkich) daje bana...
BAN_THRESHOLD = 3
# ...jeśli zdarzą się w tym czasie (liczonym od pierwszego odrzucenia).
VIOLATION_WINDOW_SECONDS = 24 * 60 * 60
# Długość bana na całe API.
BAN_SECONDS = 20 * 60
