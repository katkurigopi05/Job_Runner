"""Offers (contract §C): owner-entered, compared by arithmetic, kept local.

Nothing here reaches a model, an MCP tool or the assistant; the privacy test
(`tests/test_offers_privacy.py`) holds that no such module imports this one or
`models_career.Offer`.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Response, status
from sqlalchemy import delete, select

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from packages.career.contracts import (
    CriteriaIn,
    Criterion,
    MatrixRow,
    OfferIn,
    OfferOut,
    OfferScoreIn,
)
from packages.career.offers import (
    check_scores,
    first_year_total,
    known_scores,
    steady_state_total,
    weighted_total,
)
from packages.core.enums import ErrorCode
from packages.core.models import Application
from packages.core.models_career import Offer, OfferCriterion

router = APIRouter(prefix="/offers", tags=["offers"])

MAX_OFFERS = 200


def _out(offer: Offer) -> OfferOut:
    fields = {name: getattr(offer, name) for name in OfferIn.model_fields}
    return OfferOut(
        **fields,
        id=offer.id,
        first_year_total=first_year_total(
            offer.base, offer.bonus_target_pct, offer.equity_per_year, offer.sign_on
        ),
        steady_state_total=steady_state_total(
            offer.base, offer.bonus_target_pct, offer.equity_per_year
        ),
        created_at=offer.created_at,
        updated_at=offer.updated_at,
    )


async def _criteria(session: SessionDep) -> list[Criterion]:
    rows = await session.scalars(
        select(OfferCriterion).order_by(OfferCriterion.position, OfferCriterion.name)
    )
    return [Criterion(name=row.name, weight=row.weight) for row in rows]


async def _offer(session: SessionDep, offer_id: UUID) -> Offer:
    offer = await session.get(Offer, offer_id)
    if offer is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Offer not found.")
    return offer


async def _check_application(session: SessionDep, application_id: UUID | None) -> None:
    if application_id is not None and await session.get(Application, application_id) is None:
        raise ApiError(ErrorCode.INVALID_REQUEST, "That application does not exist.")


def _row(offer: Offer, criteria: list[Criterion]) -> MatrixRow:
    scores = known_scores(offer.scores or {}, criteria)
    return MatrixRow(
        offer_id=offer.id, weighted_total=weighted_total(scores, criteria), scores=scores
    )


# Fixed paths first: `/{offer_id}` would otherwise answer them with a 422.


@router.get("/criteria")
async def get_criteria(session: SessionDep) -> list[Criterion]:
    return await _criteria(session)


@router.put("/criteria")
async def put_criteria(payload: CriteriaIn, session: SessionDep) -> list[Criterion]:
    names = [criterion.name.strip() for criterion in payload.criteria]
    if any(not name for name in names) or len(set(names)) != len(names):
        raise ApiError(ErrorCode.INVALID_REQUEST, "Criteria need distinct, non-blank names.")
    await session.execute(delete(OfferCriterion))
    session.add_all(
        OfferCriterion(name=name, weight=criterion.weight, position=index)
        for index, (name, criterion) in enumerate(zip(names, payload.criteria, strict=True))
    )
    await session.commit()
    return await _criteria(session)


@router.get("/matrix")
async def get_matrix(session: SessionDep) -> list[MatrixRow]:
    criteria = await _criteria(session)
    offers = await session.scalars(select(Offer).order_by(Offer.created_at, Offer.id))
    return [_row(offer, criteria) for offer in offers]


@router.get("")
async def list_offers(session: SessionDep) -> list[OfferOut]:
    offers = await session.scalars(
        select(Offer).order_by(Offer.created_at, Offer.id).limit(MAX_OFFERS)
    )
    return [_out(offer) for offer in offers]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_offer(payload: OfferIn, session: SessionDep) -> OfferOut:
    await _check_application(session, payload.application_id)
    offer = Offer(**payload.model_dump(), scores={})
    session.add(offer)
    await session.commit()
    await session.refresh(offer)
    return _out(offer)


@router.get("/{offer_id}")
async def get_offer(offer_id: UUID, session: SessionDep) -> OfferOut:
    return _out(await _offer(session, offer_id))


@router.put("/{offer_id}")
async def update_offer(offer_id: UUID, payload: OfferIn, session: SessionDep) -> OfferOut:
    offer = await _offer(session, offer_id)
    await _check_application(session, payload.application_id)
    if offer.deadline != payload.deadline:
        offer.deadline_reminded_at = None
    for name, value in payload.model_dump().items():
        setattr(offer, name, value)
    await session.commit()
    await session.refresh(offer)
    return _out(offer)


@router.delete("/{offer_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_offer(offer_id: UUID, session: SessionDep) -> Response:
    await session.delete(await _offer(session, offer_id))
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/{offer_id}/scores")
async def put_scores(offer_id: UUID, payload: OfferScoreIn, session: SessionDep) -> MatrixRow:
    offer = await _offer(session, offer_id)
    criteria = await _criteria(session)
    try:
        offer.scores = check_scores(payload.scores, criteria)
    except ValueError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc
    await session.commit()
    await session.refresh(offer)
    return _row(offer, criteria)
