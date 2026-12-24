"""Limit liczby żądań z jednego adresu IP i czasowe bany, z licznikami w Redisie.

Limit: stałe okno. Pierwsze żądanie tworzy licznik z czasem życia
``window_seconds``, kolejne go zwiększają (``INCR`` jest atomowy, więc działa
przy wielu procesach i instancjach). Odrzucone żądania nie przedłużają blokady,
bo czas życia jest ustawiany tylko raz (``EXPIRE ... NX``, Redis 7+).
Wada stałego okna: na granicy dwóch okien da się wysłać do ``2 * limit`` żądań.

Bany: każde żądanie odrzucone przez dowolny limiter to wykroczenie. Wykroczenia
ze wszystkich limiterów sumują się w jeden licznik na adres IP. Od
``BAN_THRESHOLD`` wykroczeń w ciągu ``VIOLATION_WINDOW_SECONDS`` (stałe w
``app.resources.constants``) adres dostaje
bana na ``BAN_SECONDS`` na całe API (``check_ip_ban`` jest globalną zależnością
w ``app.main``). Założenie bana zeruje licznik wykroczeń, więc kolejny ban
wymaga znowu ``BAN_THRESHOLD`` wykroczeń. Bany są tylko czasowe: jeden adres IP
często współdzieli wiele osób (uczelnia, biuro, internet mobilny).

Adres IP trafia do kluczy jako HMAC z ``RATE_LIMIT_SECRET``, więc w Redisie
nie ma adresów jawnym tekstem (zwykły SHA-256 adresu IPv4 da się odwrócić).

Limity na konto (``AccountLimiter``) liczą próby na adres e-mail ze wszystkich IP razem,
więc nie da się ich ominąć zmianą adresu IP. Nie dają wykroczeń ani banów.

Gdy Redis nie odpowiada, liczniki są w pamięci procesu (``_LocalCounters``): każdy proces
liczy wtedy osobno i od zera, ale limity dalej działają. Bany czekają na powrót Redisa.

Za reverse proxy (nginx itp.) ``request.client.host`` to adres proxy, więc
uvicorn musi dostać ``--proxy-headers --forwarded-allow-ips=<adres proxy>``,
inaczej wszyscy użytkownicy dzielą jeden limit i jednego bana.
"""

import hashlib
import hmac
import logging
import time

from fastapi import Depends, HTTPException, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import settings
from app.dependencies import get_redis
from app.resources.constants import (
    ACCOUNT_MAIL_RATE_LIMIT,
    ACCOUNT_MAIL_RATE_WINDOW_SECONDS,
    AI_MODULE_RATE_LIMIT,
    AI_MODULE_RATE_WINDOW_SECONDS,
    API_RATE_LIMIT,
    API_RATE_WINDOW_SECONDS,
    BAN_SECONDS,
    BAN_THRESHOLD,
    CHANGE_PASSWORD_RATE_LIMIT,
    CHANGE_PASSWORD_RATE_WINDOW_SECONDS,
    DELETE_ACCOUNT_RATE_LIMIT,
    DELETE_ACCOUNT_RATE_WINDOW_SECONDS,
    FORGOT_PASSWORD_RATE_LIMIT,
    FORGOT_PASSWORD_RATE_WINDOW_SECONDS,
    LOGIN_ACCOUNT_RATE_LIMIT,
    LOGIN_ACCOUNT_RATE_WINDOW_SECONDS,
    LOGIN_RATE_LIMIT,
    LOGIN_RATE_WINDOW_SECONDS,
    REGISTER_RATE_LIMIT,
    REGISTER_RATE_WINDOW_SECONDS,
    RESEND_VERIFICATION_RATE_LIMIT,
    RESEND_VERIFICATION_RATE_WINDOW_SECONDS,
    UPLOAD_RATE_LIMIT,
    UPLOAD_RATE_WINDOW_SECONDS,
    VIOLATION_WINDOW_SECONDS,
)

logger = logging.getLogger(__name__)


def _hmac(value: str) -> str:
    secret = settings.rate_limit_secret.get_secret_value().encode()
    return hmac.new(secret, value.encode(), hashlib.sha256).hexdigest()


def client_id(request: Request) -> str:
    """Identyfikator klienta do kluczy w Redisie: HMAC jego adresu IP."""
    return _hmac(request.client.host if request.client else "unknown")


class _LocalCounters:
    """Zapasowe liczniki w pamięci procesu, używane tylko, gdy Redis nie odpowiada."""

    # Przy tylu kluczach wygasłe są usuwane, a jeśli to nie pomoże, wszystkie. Chroni pamięć.
    _MAX_KEYS = 10_000

    def __init__(self) -> None:
        self._counters: dict[str, tuple[int, float]] = {}

    def increment(self, key: str, window_seconds: int) -> tuple[int, int]:
        """Zwiększa licznik i zwraca ``(liczba, sekundy_do_wyzerowania)``."""
        now = time.monotonic()
        if len(self._counters) >= self._MAX_KEYS:
            self._counters = {k: v for k, v in self._counters.items() if v[1] > now}
            if len(self._counters) >= self._MAX_KEYS:
                self._counters.clear()
        count, expires_at = self._counters.get(key, (0, 0.0))
        if expires_at <= now:
            count, expires_at = 0, now + window_seconds
        self._counters[key] = (count + 1, expires_at)
        return count + 1, int(expires_at - now)

    def reset(self, key: str) -> None:
        self._counters.pop(key, None)


_local_counters = _LocalCounters()


async def _increment(redis: Redis, key: str, window_seconds: int) -> tuple[int, int]:
    """Zwiększa licznik w Redisie i zwraca ``(liczba, sekundy_do_wyzerowania)``."""
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window_seconds, nx=True)
        pipe.ttl(key)
        count, _, ttl = await pipe.execute()
    return count, ttl


def ban_key(client: str) -> str:
    """Klucz bana w Redisie; istnieje, dopóki ban trwa."""
    return f"ban:{client}"


def violations_key(client: str) -> str:
    """Klucz licznika wykroczeń (wspólny dla wszystkich limiterów)."""
    return f"ratelimit:violations:{client}"


def _too_many_requests(retry_after: int) -> HTTPException:
    return HTTPException(
        429,
        "Too many requests, try again later!",
        # TTL < 1, gdy klucz właśnie wygasł; klient i tak powinien chwilę poczekać.
        headers={"Retry-After": str(max(retry_after, 1))},
    )


async def _register_violation(redis: Redis, client: str) -> bool:
    """Zapisuje wykroczenie; gdy to oznacza bana, zakłada go i zwraca ``True``."""
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(violations_key(client))
        pipe.expire(violations_key(client), VIOLATION_WINDOW_SECONDS, nx=True)
        violations, _ = await pipe.execute()

    if violations < BAN_THRESHOLD:
        return False

    async with redis.pipeline(transaction=True) as pipe:
        pipe.set(ban_key(client), 1, ex=BAN_SECONDS)
        pipe.delete(violations_key(client))
        await pipe.execute()

    logger.warning(
        "Client %s banned for %d s after %d rate limit violations",
        client[:12],
        BAN_SECONDS,
        violations,
    )
    return True


async def check_ip_ban(request: Request, redis: Redis = Depends(get_redis)) -> None:
    """Globalna zależność: odrzuca żądania z zbanowanego adresu IP (429 z ``Retry-After``)."""
    try:
        ttl = await redis.ttl(ban_key(client_id(request)))
    except RedisError:
        logger.exception("IP ban check: Redis unavailable, request let through")
        return

    # -2: klucza nie ma, czyli brak bana.
    if ttl != -2:
        raise _too_many_requests(ttl)


class RateLimiter:
    """Zależność FastAPI: najwyżej ``limit`` żądań z jednego IP w oknie ``window_seconds``.

    Jedna instancja może chronić kilka endpointów; mają wtedy wspólny limit.
    ``scope`` odróżnia klucze różnych limiterów w Redisie.
    Po przekroczeniu zwraca 429 z nagłówkiem ``Retry-After`` i zapisuje wykroczenie,
    które może skończyć się banem (zob. opis modułu).
    """

    def __init__(self, scope: str, limit: int, window_seconds: int):
        self.scope = scope
        self.limit = limit
        self.window_seconds = window_seconds

    def key_for(self, client: str) -> str:
        """Klucz licznika żądań w Redisie dla danego klienta (``client_id``)."""
        return f"ratelimit:{self.scope}:{client}"

    async def __call__(self, request: Request, redis: Redis = Depends(get_redis)) -> None:
        client = client_id(request)
        key = self.key_for(client)

        banned = False
        try:
            count, retry_after = await _increment(redis, key, self.window_seconds)
            if count > self.limit:
                banned = await _register_violation(redis, client)
        except RedisError:
            logger.exception("Rate limiter '%s': Redis unavailable, counting locally", self.scope)
            count, retry_after = _local_counters.increment(key, self.window_seconds)

        if count <= self.limit:
            return

        raise _too_many_requests(BAN_SECONDS if banned else retry_after)


class AccountLimiter:
    """Limit prób na jeden adres e-mail, liczony ze wszystkich adresów IP razem.

    Liczy tak samo adresy bez konta, więc nie zdradza, które konta istnieją. Adres jest
    w kluczu jako HMAC.
    """

    def __init__(self, scope: str, limit: int, window_seconds: int):
        self.scope = scope
        self.limit = limit
        self.window_seconds = window_seconds

    def key_for(self, email: str) -> str:
        """Klucz licznika w Redisie dla adresu e-mail (wielkość liter bez znaczenia)."""
        return f"ratelimit:{self.scope}:{_hmac(email.strip().lower())}"

    async def allow(self, redis: Redis, email: str) -> bool:
        """Liczy próbę i zwraca ``False``, gdy limit jest przekroczony."""
        return await self._retry_after(redis, email) is None

    async def check(self, redis: Redis, email: str) -> None:
        """Liczy próbę.

        Raises:
            HTTPException: 429 z ``Retry-After``, gdy limit jest przekroczony.
        """
        retry_after = await self._retry_after(redis, email)
        if retry_after is not None:
            raise _too_many_requests(retry_after)

    async def reset(self, redis: Redis, email: str) -> None:
        """Zeruje licznik, np. po udanym logowaniu."""
        key = self.key_for(email)
        _local_counters.reset(key)
        try:
            await redis.delete(key)
        except RedisError:
            logger.exception("Account limiter '%s': Redis unavailable, not reset", self.scope)

    async def _retry_after(self, redis: Redis, email: str) -> int | None:
        key = self.key_for(email)
        try:
            count, retry_after = await _increment(redis, key, self.window_seconds)
        except RedisError:
            logger.exception(
                "Account limiter '%s': Redis unavailable, counting locally", self.scope
            )
            count, retry_after = _local_counters.increment(key, self.window_seconds)
        return retry_after if count > self.limit else None


# Próby logowania na jedno konto: hamuje zgadywanie hasła z wielu adresów IP.
login_account_limit = AccountLimiter(
    scope="login_account",
    limit=LOGIN_ACCOUNT_RATE_LIMIT,
    window_seconds=LOGIN_ACCOUNT_RATE_WINDOW_SECONDS,
)

# Maile wysyłane na podany adres na prośbę niezalogowanej osoby.
account_mail_limit = AccountLimiter(
    scope="account_mail",
    limit=ACCOUNT_MAIL_RATE_LIMIT,
    window_seconds=ACCOUNT_MAIL_RATE_WINDOW_SECONDS,
)

# Ogólny limit na całe API, podpinany w ``app.main`` do wszystkich routerów poza health.
api_rate_limit = RateLimiter(
    scope="api", limit=API_RATE_LIMIT, window_seconds=API_RATE_WINDOW_SECONDS
)

# Wspólny limit dla rejestracji kandydata i pracodawcy.
register_rate_limit = RateLimiter(
    scope="register", limit=REGISTER_RATE_LIMIT, window_seconds=REGISTER_RATE_WINDOW_SECONDS
)

# Próby logowania (udane i nieudane) z jednego IP.
login_rate_limit = RateLimiter(
    scope="login", limit=LOGIN_RATE_LIMIT, window_seconds=LOGIN_RATE_WINDOW_SECONDS
)

# Zmiana hasła przez zalogowanego użytkownika.
change_password_rate_limit = RateLimiter(
    scope="change_password",
    limit=CHANGE_PASSWORD_RATE_LIMIT,
    window_seconds=CHANGE_PASSWORD_RATE_WINDOW_SECONDS,
)

# Prośby o link do resetu hasła.
forgot_password_rate_limit = RateLimiter(
    scope="forgot_password",
    limit=FORGOT_PASSWORD_RATE_LIMIT,
    window_seconds=FORGOT_PASSWORD_RATE_WINDOW_SECONDS,
)

# Ponowne wysłanie linku potwierdzającego e-mail.
resend_verification_rate_limit = RateLimiter(
    scope="resend_verification",
    limit=RESEND_VERIFICATION_RATE_LIMIT,
    window_seconds=RESEND_VERIFICATION_RATE_WINDOW_SECONDS,
)

# Usuwanie konta, wspólnie dla kandydata i pracodawcy.
delete_account_rate_limit = RateLimiter(
    scope="delete_account",
    limit=DELETE_ACCOUNT_RATE_LIMIT,
    window_seconds=DELETE_ACCOUNT_RATE_WINDOW_SECONDS,
)

# Wgrywanie logo firmy (plik skanowany przez ClamAV).
upload_rate_limit = RateLimiter(
    scope="upload", limit=UPLOAD_RATE_LIMIT, window_seconds=UPLOAD_RATE_WINDOW_SECONDS
)

# Żądania do modułu AI (/process i /save dla CV i ofert, wspólnie).
ai_module_rate_limit = RateLimiter(
    scope="ai", limit=AI_MODULE_RATE_LIMIT, window_seconds=AI_MODULE_RATE_WINDOW_SECONDS
)
