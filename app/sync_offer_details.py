"""Jednorazowe (albo naprawcze) przesłanie kopii pól wszystkich ofert do modułu AI.

Uzupełnia kopię pól do wyszukiwarki (tryb pracy, miasto, umowa, wynagrodzenie) w ofertach
zapisanych, zanim backend zaczął ją wysyłać, a także naprawia ewentualne rozbieżności.
Wysyła zawsze komplet pól z bazy backendu (źródło prawdy), więc można go uruchamiać
wielokrotnie. Oferta, której moduł AI nie zna (404), jest pomijana.

Użycie (z katalogu projektu, przy działającej bazie i module AI):
    .venv\\Scripts\\python -m app.sync_offer_details
"""

import asyncio
import logging

from sqlalchemy import select

from app.ai_module_client import AIServiceError, AIServiceResponseError, connect_ai_module_client
from app.database import AsyncSessionLocal, engine
from app.models.domain import JobOfferEntity
from app.services.offers import offer_details

logger = logging.getLogger(__name__)

_BATCH_SIZE = 500


async def sync_offer_details() -> tuple[int, int, int]:
    """Wysyła kopię pól każdej oferty do modułu AI, partiami po ``_BATCH_SIZE``.

    Returns:
        ``(wysłane, pominięte_bo_brak_w_AI, błędy)``.
    """
    sent = missing = failed = 0
    async with connect_ai_module_client() as ai_module_client, AsyncSessionLocal() as db:
        last_id = None
        while True:
            statement = select(JobOfferEntity).order_by(JobOfferEntity.id).limit(_BATCH_SIZE)
            if last_id is not None:
                statement = statement.where(JobOfferEntity.id > last_id)
            offers = (await db.scalars(statement)).all()
            if not offers:
                break

            for offer in offers:
                try:
                    await ai_module_client.set_offer_details(
                        offer.company_id, offer.id, offer_details(offer)
                    )
                    sent += 1
                except AIServiceResponseError as e:
                    if e.status_code == 404:
                        missing += 1
                        logger.warning("Offer %s not found in AI service, skipped", offer.id)
                    else:
                        failed += 1
                        logger.error("Offer %s rejected by AI service: %s", offer.id, e.detail)
                except AIServiceError:
                    failed += 1
                    logger.exception("AI service unavailable while syncing offer %s", offer.id)

            last_id = offers[-1].id
    return sent, missing, failed


async def _main() -> None:
    try:
        sent, missing, failed = await sync_offer_details()
    finally:
        await engine.dispose()
    print(f"Sent: {sent}, missing in AI service: {missing}, failed: {failed}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_main())
