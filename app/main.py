import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI
from redis.asyncio import Redis

from app.api.routes import (
    auth,
    constants,
    employer_accounts,
    employer_applications,
    employer_offers,
    health,
    user_accounts,
    user_applications,
    user_cvs,
    user_offers,
)
from app.clients.ai_module import connect_ai_module_client
from app.clients.mail import MailClient
from app.clients.storage import StorageError, open_storage
from app.config import settings
from app.database import engine, init_db
from app.security.rate_limit import api_rate_limit, check_ip_ban
from app.validators.blacklist_validator import BlacklistValidator
from app.workers.outbox_worker import OutboxTargets, run_outbox

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Zarządza cyklem życia aplikacji.

    Przy starcie tworzy brakujące tabele, klienta Redisa (liczniki limitera żądań,
    szkice CV), klienta modułu AI i klienta magazynu plików (SeaweedFS) razem
    z bucketem, jeśli go nie ma.
    Wczytuje też blacklistę słów (zmiany w pliku działają po restarcie).
    Uruchamia też pętlę outboxa, która w tle synchronizuje moduł AI i magazyn z bazą
    i wysyła maile.
    Przy zamknięciu zatrzymuje pętlę, zamyka klientów i pulę połączeń z bazą.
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

        targets = OutboxTargets(ai_module_client, storage, MailClient())
        outbox = asyncio.create_task(run_outbox(targets))
        try:
            yield
        finally:
            # Przed zamknięciem klientów i puli, z których pętla korzysta. Przerwana
            # wysyłka zostaje w outboxie i ruszy po restarcie.
            outbox.cancel()
            with suppress(asyncio.CancelledError):
                await outbox

    await app.state.redis.aclose()
    await engine.dispose()


app = FastAPI(
    title="JobBoard backend API",
    description="Moduł biznesowy portalu ofert pracy",
    lifespan=lifespan,
    debug=settings.debug,
    # Zbanowane adresy IP (zob. app.security.rate_limit) są odrzucane na wszystkich endpointach.
    dependencies=[Depends(check_ip_ban)],
)

# Health bez ogólnego limitu: odpytuje go monitoring, często z jednego adresu.
app.include_router(health.router, prefix="/api/health", tags=["Health"])

# Ogólny limit żądań z jednego IP (zob. app.security.rate_limit) dla wszystkich pozostałych routerów.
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
app.include_router(user_cvs.router, prefix="/api/cvs", tags=["CVs"], dependencies=_rate_limited)
app.include_router(
    user_applications.router,
    prefix="/api/applications",
    tags=["Applications"],
    dependencies=_rate_limited,
)
app.include_router(
    employer_applications.router,
    prefix="/api/employer/applications",
    tags=["Employer applications"],
    dependencies=_rate_limited,
)
app.include_router(
    constants.router, prefix="/api/constants", tags=["Constants"], dependencies=_rate_limited
)
