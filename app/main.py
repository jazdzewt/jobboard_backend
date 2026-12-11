from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import (
    accounts,
    admin,
    applications,
    auth,
    constants,
    cvs,
    employer_accounts,
    employer_offers,
    health,
    offers,
)
from app.config import settings
from app.database import engine, init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Przy starcie tworzy brakujące tabele, przy zamknięciu zwalnia pulę połączeń."""
    await init_db()

    yield

    await engine.dispose()


app = FastAPI(title="JobBoard backend API", lifespan=lifespan, debug=settings.debug)

app.include_router(health.router, prefix="/api/health", tags=["Health"])
app.include_router(auth.router, prefix="/api/auth", tags=["Auth"])
app.include_router(accounts.router, prefix="/api/accounts", tags=["Accounts"])
app.include_router(
    employer_accounts.router, prefix="/api/employer/accounts", tags=["Employer accounts"]
)
app.include_router(offers.router, prefix="/api/offers", tags=["Offers"])
app.include_router(employer_offers.router, prefix="/api/employer/offers", tags=["Employer offers"])
app.include_router(applications.router, prefix="/api/applications", tags=["Applications"])
app.include_router(cvs.router, prefix="/api/cvs", tags=["CVs"])
app.include_router(constants.router, prefix="/api/constants", tags=["Constants"])
app.include_router(admin.router, prefix="/api/admin", tags=["Admin"])
