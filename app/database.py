"""Silnik SQLAlchemy, fabryka sesji asynchronicznych i inicjalizacja bazy danych."""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,
    pool_pre_ping=True,
)
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """Klasa bazowa modeli ORM."""


async def get_db() -> AsyncIterator[AsyncSession]:
    """Zależność FastAPI dostarczająca sesję bazy danych na czas obsługi żądania.

    Yields:
        Asynchroniczna sesja SQLAlchemy, zamykana po zakończeniu żądania.
    """
    async with AsyncSessionLocal() as session:
        yield session


async def init_db() -> None:
    """Tworzy brakujące tabele na podstawie modeli z ``app.models.domain``."""
    import app.models.domain  # noqa: F401  rejestruje modele w ``Base.metadata``

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
