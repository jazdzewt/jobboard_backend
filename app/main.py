import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from redis.asyncio import Redis

from app.ai_module_client import connect_ai_module_client
from app.api.routes import (
    admin,
    auth,
    constants,
    employer_accounts,
    employer_offers,
    health,
    user_accounts,
    user_applications,
    user_cvs,
    user_offers,
)
from app.config import settings
from app.database import engine, init_db
from app.rate_limit import api_rate_limit, check_ip_ban
from app.storage import StorageError, open_storage
from app.validators.blacklist_validator import BlacklistValidator

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Zarządza cyklem życia aplikacji.

    Przy starcie tworzy brakujące tabele, klienta Redisa (liczniki limitera żądań,
    szkice CV), klienta modułu AI i klienta magazynu plików (SeaweedFS) razem
    z bucketem, jeśli go nie ma.
    Wczytuje też blacklistę słów (zmiany w pliku działają po restarcie).
    Przy zamknięciu zamyka klientów i pulę połączeń z bazą.
    """
    await init_db()

    app.state.blacklist_validator = BlacklistValidator(settings.blacklist_file)

    # Krótki timeout: limiter nie może zawieszać żądań, gdy Redis nie odpowiada.
    app.state.redis = Redis.from_url(
        settings.redis_url,
        socket_timeout=settings.redis_timeout,
        socket_connect_timeout=settings.redis_timeout,
    )

    async with open_storage() as storage, connect_ai_module_client() as ai_module_client:
        app.state.storage = storage
        app.state.ai_module_client = ai_module_client
        # Niedostępny magazyn nie blokuje startu: reszta API działa, a problem
        # widać w /api/health. Bucket powstanie przy następnym starcie.
        try:
            await storage.ensure_bucket()
        except StorageError:
            logger.exception("File storage unavailable at startup, bucket not verified")

        yield

    await app.state.redis.aclose()
    await engine.dispose()


app = FastAPI(
    title="JobBoard backend API",
    lifespan=lifespan,
    debug=settings.debug,
    # Zbanowane adresy IP (zob. app.rate_limit) są odrzucane na wszystkich endpointach.
    dependencies=[Depends(check_ip_ban)],
)

# Health bez ogólnego limitu: odpytuje go monitoring, często z jednego adresu.
app.include_router(health.router, prefix="/api/health", tags=["Health"])

# Ogólny limit żądań z jednego IP (zob. app.rate_limit) dla wszystkich pozostałych routerów.
# Nowy router też trzeba dodać z ``dependencies=_rate_limited``.
_rate_limited = [Depends(api_rate_limit)]

app.include_router(auth.router, prefix="/api/auth", tags=["Auth"], dependencies=_rate_limited)
app.include_router(
    user_accounts.router, prefix="/api/accounts", tags=["Accounts"], dependencies=_rate_limited
)
app.include_router(
    employer_accounts.router,
    prefix="/api/employer/accounts",
    tags=["Employer accounts"],
    dependencies=_rate_limited,
)
app.include_router(
    user_offers.router, prefix="/api/offers", tags=["Offers"], dependencies=_rate_limited
)
app.include_router(
    employer_offers.router,
    prefix="/api/employer/offers",
    tags=["Employer offers"],
    dependencies=_rate_limited,
)
app.include_router(
    user_applications.router,
    prefix="/api/applications",
    tags=["Applications"],
    dependencies=_rate_limited,
)
app.include_router(user_cvs.router, prefix="/api/cvs", tags=["CVs"], dependencies=_rate_limited)
app.include_router(
    constants.router, prefix="/api/constants", tags=["Constants"], dependencies=_rate_limited
)
app.include_router(admin.router, prefix="/api/admin", tags=["Admin"], dependencies=_rate_limited)
