"""Stałe aplikacji: limity, czasy życia i progi.

Ustawienia zależne od środowiska (adresy usług, klucze) są w ``app.config``.
"""

# --- Hasła ---

PASSWORD_MIN_LENGTH = 8
# Górny limit chroni przed wysyłaniem ogromnych haseł, których hashowanie
# Argon2 zajmowałoby dużo czasu.
PASSWORD_MAX_LENGTH = 128

# --- Logo firmy (przechowywane w bazie, companies.logo) ---

# Duże obrazy w bazie spowalniają kopie zapasowe i zapytania, a logo i tak jest małe.
MAX_LOGO_BYTES = 512 * 1024
# Bez SVG: może zawierać skrypty (XSS), gdy przeglądarka otworzy go bezpośrednio.
ALLOWED_LOGO_CONTENT_TYPES = ("image/png", "image/jpeg", "image/webp")

# --- Logowanie ---

# Ważność tokenu dostępu (JWT). Zmiana dotyczy tylko nowo wydanych tokenów.
ACCESS_TOKEN_MINUTES = 60

# --- Limity żądań z jednego IP (zob. app.rate_limit) ---

# Rejestracja kandydata i pracodawcy (wspólny limit).
REGISTER_RATE_LIMIT = 10
REGISTER_RATE_WINDOW_SECONDS = 60 * 60

# Próby logowania, udane i nieudane.
LOGIN_RATE_LIMIT = 20
LOGIN_RATE_WINDOW_SECONDS = 15 * 60

# Usuwanie konta (potwierdzane hasłem, więc limit utrudnia jego zgadywanie).
DELETE_ACCOUNT_RATE_LIMIT = 5
DELETE_ACCOUNT_RATE_WINDOW_SECONDS = 15 * 60

# --- Bany IP (zob. app.rate_limit) ---

# Tyle odrzuceń przez limitery (łącznie ze wszystkich) daje bana...
BAN_THRESHOLD = 3
# ...jeśli zdarzą się w tym czasie (liczonym od pierwszego odrzucenia).
VIOLATION_WINDOW_SECONDS = 24 * 60 * 60
# Długość bana na całe API.
BAN_SECONDS = 20 * 60
