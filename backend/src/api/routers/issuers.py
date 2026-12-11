"""Карточка эмитента: `GET /api/v1/issuers/{inn}`."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, status

from api.deps import SessionDep
from api.schemas.issuers import IssuerCardResponse
from domain.inn import InvalidInnError, validate_inn
from services.issuers import fetch_issuer_card
from services.presenters import issuer_card_response

router = APIRouter(prefix="/issuers", tags=["issuers"])


@router.get(
    "/{inn}",
    response_model=IssuerCardResponse,
    summary="Карточка эмитента («рентген»)",
    description=(
        "Возвращает эмитента: ИНН/ОГРН, кредитные рейтинги агентств АКРА и Эксперт РА "
        "(`ratings[]` с прогнозом, датой действия, признаком отзыва и группой качества, "
        "плюс `best_rating` — актуальный рейтинг для бейджа), уровень риска и причины, "
        "финансовые показатели по годам (ГИР БО), все выпуски ЦФА с доходностью и "
        "облигации Мосбиржи для сравнения спреда."
    ),
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Эмитент не найден"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "Некорректный ИНН"},
    },
)
async def get_issuer(
    session: SessionDep,
    inn: Annotated[str, Path(description="ИНН эмитента (10 или 12 цифр)")],
) -> IssuerCardResponse:
    """Карточка эмитента по ИНН."""
    try:
        normalized = validate_inn(inn)
    except InvalidInnError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Некорректный ИНН: {exc}",
        ) from exc

    data = await fetch_issuer_card(session, normalized)
    if data is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Эмитент с ИНН {normalized} не найден",
        )
    return issuer_card_response(data)
