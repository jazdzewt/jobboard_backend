"""Publiczne wyszukiwanie ofert, podgląd oferty i oferty dopasowane do CV kandydata.

Wszystkie filtry, sortowanie (trafność) i stronicowanie wykonuje wyszukiwarka modułu AI
(``/search/offers``) jednym zapytaniem: skille, kategorie i doświadczenie na swoich
danych, a tryb pracy, miasto, umowę i wynagrodzenie na kopii pól z backendu. Backend
dokłada do strony wyników swoje dane (firma, widełki, daty) i jeszcze raz sprawdza
widoczność, bo to jego status jest rozstrzygający.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai_module import AIModuleClient
from app.models.domain import (
    ApplicationEntity,
    CompanyEntity,
    CVFileEntity,
    JobOfferEntity,
    JobOfferStatus,
    UserEntity,
)
from app.models.schemas import (
    JobOfferResponse,
    MatchingOffer,
    MatchingOffersResponse,
    MatchPageParams,
    MatchScores,
    OfferPublicResponse,
    OfferSearchItem,
    OfferSearchParams,
    OfferSearchResponse,
)
from app.resources.constants import OFFER_MATCHES_MAX_EXCLUSIONS
from app.services.ai_errors import ai_errors
from app.services.companies import public_company_ids


def offer_visible(now: datetime):
    """Warunek SQL: kandydaci widzą ofertę (aktywna, w okresie publikacji, z publicznej firmy).

    Moduł AI filtruje tak samo, ale status w backendzie jest rozstrzygający
    (np. oferta zamknięta tylko lokalnie, gdy moduł AI jej nie miał).
    """
    return and_(
        JobOfferEntity.status == JobOfferStatus.ACTIVE,
        JobOfferEntity.active_from <= now,
        JobOfferEntity.expires_at > now,
        JobOfferEntity.company_id.in_(public_company_ids()),
    )


def _offer_fields(offer: JobOfferEntity, company_name: str) -> dict[str, Any]:
    """Pola oferty z bazy z nazwą firmy; nadmiarowe (np. ``status``) schematy pomijają."""
    fields = JobOfferResponse.model_validate(offer).model_dump()
    return fields | {"company_name": company_name}


# Filtry przekazywane do wyszukiwarki modułu AI (pola ``OfferSearchParams`` bez stronicowania).
_AI_FILTERS = {
    "skills",
    "categories",
    "experience",
    "work_mode",
    "city",
    "contract_type",
    "salary_min",
    "salary_period",
    "salary_currency",
}


async def search_offers(
    db: AsyncSession, params: OfferSearchParams, ai_module_client: AIModuleClient
) -> OfferSearchResponse:
    """Zwraca stronę ofert pasujących do filtrów w kolejności z wyszukiwarki modułu AI.

    Do modułu AI idą tylko filtry i stronicowanie, a z powrotem najwyżej ``limit``
    ofert, więc rozmiar żądań nie zależy od liczby ofert. Oferta, której backend nie
    uznaje za widoczną (np. zamknięta tylko lokalnie), jest pomijana; ``total`` liczy
    moduł AI, więc może ją jeszcze obejmować.

    Raises:
        HTTPException: kody z modułu AI (np. 422 przy nieznanej kategorii),
            502/503, gdy moduł AI nie działa.
    """
    filters = params.model_dump(mode="json", include=_AI_FILTERS)
    with ai_errors("Offer"):
        result = await ai_module_client.search_offers(
            filters, limit=params.limit, offset=params.offset
        )

    total = int(result.get("total") or 0)
    hits = result.get("items") or []
    if not hits:
        return OfferSearchResponse(total=total, items=[])

    hits_by_id = {UUID(hit["offer_uuid"]): hit for hit in hits}
    position = {offer_id: index for index, offer_id in enumerate(hits_by_id)}

    statement = (
        select(JobOfferEntity, CompanyEntity.name)
        .join(CompanyEntity, CompanyEntity.id == JobOfferEntity.company_id)
        .where(JobOfferEntity.id.in_(hits_by_id), offer_visible(datetime.now(UTC)))
    )
    rows = sorted((await db.execute(statement)).all(), key=lambda row: position[row[0].id])

    items = [
        OfferSearchItem(
            **_offer_fields(offer, company_name),
            job_categories=hits_by_id[offer.id].get("job_categories") or [],
            skills_required=hits_by_id[offer.id].get("skills_required") or [],
            experience=hits_by_id[offer.id].get("experience"),
        )
        for offer, company_name in rows
    ]
    return OfferSearchResponse(total=total, items=items)


async def list_matching_offers(
    db: AsyncSession, user: UserEntity, params: MatchPageParams, ai_module_client: AIModuleClient
) -> MatchingOffersResponse:
    """Zwraca oferty dopasowane do aktywnego CV kandydata, od najlepszego wyniku.

    Wyniki liczy w tle moduł AI. Pomijane są oferty, na które kandydat już aplikował,
    i te, których backend nie uznaje za widoczne (``total`` z modułu AI może je jeszcze liczyć).

    Raises:
        HTTPException: 404, gdy kandydat nie ma aktywnego CV, 409, gdy moduł AI jeszcze
            go nie zapisał, 502/503, gdy moduł AI nie działa.
    """
    active_cv_id = await db.scalar(
        select(CVFileEntity.id).where(
            CVFileEntity.candidate_id == user.id, CVFileEntity.is_active.is_(True)
        )
    )
    if active_cv_id is None:
        raise HTTPException(404, "Active CV not found!")

    applied = await db.scalars(
        select(ApplicationEntity.offer_id)
        .where(ApplicationEntity.candidate_id == user.id)
        .limit(OFFER_MATCHES_MAX_EXCLUSIONS)
    )
    with ai_errors("CV", missing_is_pending=True):
        result = await ai_module_client.get_cv_matches(
            user.id,
            limit=params.limit,
            offset=params.offset,
            exclude_offer_uuids=list(applied),
        )

    matches = {UUID(match["offer_uuid"]): match for match in result["matches"]}
    if not matches:
        return MatchingOffersResponse(pending=result["pending"], total=result["total"], items=[])

    rows = await db.execute(
        select(JobOfferEntity, CompanyEntity.name)
        .join(CompanyEntity, CompanyEntity.id == JobOfferEntity.company_id)
        .where(JobOfferEntity.id.in_(matches), offer_visible(datetime.now(UTC)))
    )
    offers = {offer.id: _offer_fields(offer, company_name) for offer, company_name in rows.all()}
    return MatchingOffersResponse(
        pending=result["pending"],
        total=result["total"],
        # Kolejność z modułu AI (od najlepszego wyniku).
        items=[
            MatchingOffer(**offers[offer_id], match=MatchScores.model_validate(match))
            for offer_id, match in matches.items()
            if offer_id in offers
        ],
    )


async def get_public_offer(
    db: AsyncSession, offer_id: UUID, ai_module_client: AIModuleClient
) -> OfferPublicResponse:
    """Zwraca widoczną ofertę z danymi z bazy i atrybutami z modułu AI.

    Raises:
        HTTPException: 404, gdy oferty nie ma albo nie jest widoczna (zaplanowana,
            wygasła, zamknięta), 409, gdy moduł AI jeszcze jej nie zapisał,
            502/503, gdy moduł AI nie działa.
    """
    row = (
        await db.execute(
            select(JobOfferEntity, CompanyEntity.name)
            .join(CompanyEntity, CompanyEntity.id == JobOfferEntity.company_id)
            .where(JobOfferEntity.id == offer_id, offer_visible(datetime.now(UTC)))
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Offer not found!")
    offer, company_name = row

    with ai_errors("Offer", missing_is_pending=True):
        attributes = await ai_module_client.get_offer_attributes(offer.company_id, offer.id)

    return OfferPublicResponse(
        **_offer_fields(offer, company_name),
        job_categories=attributes.get("job_categories") or [],
        skills_required=attributes.get("skills_required") or [],
        skills_optional=attributes.get("skills_optional") or [],
        experience=attributes.get("experience"),
    )
