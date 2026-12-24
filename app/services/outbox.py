"""Outbox: lista rekordów do zsynchronizowania z modułem AI i magazynem plików.

Zmiana w bazie i wpis "ten rekord wymaga synchronizacji" są zatwierdzane w jednej
transakcji, więc albo zapisze się jedno i drugie, albo nic. Wpisy obsługuje w tle
``app.workers.outbox_worker``: czyta aktualny stan z bazy i doprowadza do niego moduł AI
i magazyn. Wpis nie mówi, co się zmieniło, dlatego kolejność i powtórzenia nie szkodzą.

Operacje, które moduł AI może odrzucić (``/save``, zmiana treści i atrybutów), zostają
synchroniczne. Przed nimi trzeba zostawić strażnika (``commit_guard``), który posprząta,
gdy moduł AI przyjmie zmianę, a nie uda się commit albo proces padnie w połowie.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import OutboxEntity, OutboxKind
from app.resources.constants import OUTBOX_GUARD_DELAY_SECONDS, OUTBOX_LATE_GUARD_DELAY_SECONDS

# Rodzaje wpisów, które są mailami; reszta to synchronizacja modułu AI i magazynu plików.
MAIL_KINDS = (
    OutboxKind.PASSWORD_RESET_EMAIL,
    OutboxKind.EMAIL_VERIFICATION,
    OutboxKind.ACCOUNT_EXISTS_EMAIL,
    OutboxKind.COMPANY_DECISION_EMAIL,
)


def enqueue(
    db: AsyncSession,
    kind: OutboxKind,
    entity_id: UUID,
    owner_id: UUID,
    *,
    delay_seconds: int = 0,
) -> None:
    """Dopisuje rekord do synchronizacji; zapisze się razem z najbliższym commitem.

    Args:
        owner_id: Firma (oferty) albo kandydat (CV i pliki). Moduł AI wymaga właściciela
            także przy usuwaniu, gdy w bazie nie ma już czego o niego zapytać.
        delay_seconds: Najwcześniej po ilu sekundach wpis ma być obsłużony.
    """
    db.add(
        OutboxEntity(
            kind=kind,
            entity_id=entity_id,
            owner_id=owner_id,
            available_at=datetime.now(UTC) + timedelta(seconds=delay_seconds),
        )
    )


async def commit_guard(
    db: AsyncSession,
    kind: OutboxKind,
    entity_id: UUID,
    owner_id: UUID,
    *,
    delay_seconds: int = OUTBOX_GUARD_DELAY_SECONDS,
) -> None:
    """Zapisuje i od razu zatwierdza opóźnione sprawdzenie rekordu (strażnika).

    Wywoływać przed zmianą w zewnętrznym systemie i zanim w sesji pojawią się inne
    zmiany, bo commit zatwierdziłby także je.
    """
    enqueue(db, kind, entity_id, owner_id, delay_seconds=delay_seconds)
    await db.commit()


async def commit_save_guards(
    db: AsyncSession, kind: OutboxKind, entity_id: UUID, owner_id: UUID
) -> None:
    """Zapisuje i zatwierdza dwóch strażników przed ``/save`` w module AI.

    ``/save`` tylko kolejkuje zapis, a rekord tworzy później worker modułu AI. Pierwszy
    strażnik (15 min) wystarcza, gdy worker działa. Gdy stoi dłużej, a rekord zostanie
    w tym czasie usunięty z backendu, usuwanie trafia w module AI na 404 ("jeszcze nie ma"),
    które wygląda jak "już nie ma", i worker po wznowieniu tworzy sierotę. Usuwa ją drugi
    strażnik (25 h), gdy stare zadanie nie może już czekać w kolejce.

    Wywoływać w tym samym miejscu co ``commit_guard``.
    """
    enqueue(db, kind, entity_id, owner_id, delay_seconds=OUTBOX_LATE_GUARD_DELAY_SECONDS)
    await commit_guard(db, kind, entity_id, owner_id)
