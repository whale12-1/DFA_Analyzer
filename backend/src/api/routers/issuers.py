"""Карточка эмитента: `GET /api/v1/issuers/{inn}`."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, status

from api.deps import SessionDep, SettingsDep, StorageDep
from api.schemas.audit import IssuerAuditResponse
from api.schemas.dossier import IssuerDossierResponse
from api.schemas.issuers import IssuerCardResponse
from domain.inn import InvalidInnError, validate_inn
from services.audit import (
    IssuerAuditUnavailableError,
    generate_issuer_audit,
    read_issuer_audit,
)
from services.dossier import fetch_issuer_dossier
from services.issuers import fetch_issuer_card
from services.presenters import (
    issuer_audit_response,
    issuer_card_response,
    issuer_dossier_response,
)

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


@router.get(
    "/{inn}/dossier",
    response_model=IssuerDossierResponse,
    summary="Полное досье эмитента",
    description=(
        "Собирает всё, что известно об эмитенте: краткую справку/историю компании "
        "(из загруженных отчётов, а при их отсутствии — из публичного источника с "
        "кэшированием в `issuer_profiles`), выпуски ЦФА с условиями из PDF, "
        "финансовую отчётность и коэффициенты, ИИ-аудит отчётности, кредитные "
        "рейтинги, облигации Мосбиржи со спредом к ОФЗ и наблюдаемые факты "
        "детектора с параметрами. `refresh_profile=true` обновляет публичную "
        "справку, `allow_public_fetch=false` запрещает сеть. 404 — эмитент не "
        "найден, 422 — некорректный ИНН."
    ),
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Эмитент не найден"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "Некорректный ИНН"},
    },
)
async def get_issuer_dossier(
    session: SessionDep,
    settings: SettingsDep,
    storage: StorageDep,
    inn: Annotated[str, Path(description="ИНН эмитента (10 или 12 цифр)")],
    refresh_profile: Annotated[
        bool,
        Query(description="true — обновить публичную справку о компании из источника"),
    ] = False,
    allow_public_fetch: Annotated[
        bool,
        Query(description="false — не обращаться в сеть вообще (только кэш и БД)"),
    ] = True,
) -> IssuerDossierResponse:
    """Полное досье эмитента по ИНН."""
    try:
        normalized = validate_inn(inn)
    except InvalidInnError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Некорректный ИНН: {exc}",
        ) from exc
    dossier = await fetch_issuer_dossier(
        session,
        normalized,
        settings=settings,
        storage=storage,
        refresh_profile=refresh_profile,
        allow_public_fetch=allow_public_fetch,
    )
    if dossier is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Эмитент с ИНН {normalized} не найден",
        )
    await session.commit()
    return issuer_dossier_response(dossier)


@router.get(
    "/{issuer_id}/audit",
    response_model=IssuerAuditResponse,
    summary="ИИ-аудит свежего отчёта эмитента из кэша",
    description=(
        "Возвращает **сохранённый** ИИ-аудит финансового отчёта эмитента "
        "(`issuer_audits`) из кэша: модель здесь не вызывается. Аудит строится по "
        "вырезке целевых разделов (аудиторское заключение, непрерывность деятельности, "
        "кредиты и ковенанты, связанные стороны, поручительства, события после "
        "отчётной даты); каждый красный флаг содержит цитату, проверенную по тексту "
        "(`quote_verified`). `status=missing` и `report=null` — аудита ещё нет "
        "(запустите `POST /api/v1/issuers/{issuer_id}/audit/generate`); "
        "`is_stale=true` — сохранённый аудит построен по другому документу. "
        "`sources[]` — загруженные отчёты, `disclosure` — последняя проверка "
        "доступности e-disclosure. 404 — если эмитент не найден."
    ),
    responses={status.HTTP_404_NOT_FOUND: {"description": "Эмитент не найден"}},
)
async def get_issuer_audit(
    session: SessionDep,
    issuer_id: Annotated[int, Path(ge=1, description="Идентификатор эмитента в DFA Analyzer")],
) -> IssuerAuditResponse:
    """Аудит эмитента только из кэша (без вызова Ollama)."""
    view = await read_issuer_audit(session, issuer_id)
    if view is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Эмитент не найден",
        )
    return issuer_audit_response(view)


@router.post(
    "/{issuer_id}/audit/generate",
    response_model=IssuerAuditResponse,
    summary="Сгенерировать ИИ-аудит отчёта эмитента (Ollama / fallback)",
    description=(
        "Запускает ИИ-аудит последнего загруженного отчёта эмитента: вырезает "
        "релевантные кредитному риску разделы, отправляет их локальной LLM Ollama и "
        "валидирует строгий JSON (`risk_level`, `summary`, `red_flags` с цитатами, "
        "заметки по связанным сторонам, условным обязательствам и аудиторскому "
        "заключению). `force=false` отдаёт актуальный аудит из кэша (ключ — "
        "`(issuer_id, source_doc_hash, prompt_version)`) без вызова модели; "
        "`force=true` перегенерирует и перезапишет строку. Детерминированный fallback "
        "(`source=fallback`) отдаётся с причиной и **не кэшируется**. "
        "422 — если у эмитента нет загруженного отчёта, файл отсутствует, PDF без "
        "текстового слоя или в документе нет релевантных разделов; 404 — эмитент не найден."
    ),
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Эмитент не найден"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Данных для аудита недостаточно; `detail` содержит код и пояснение"
        },
    },
)
async def post_issuer_audit_generate(
    session: SessionDep,
    settings: SettingsDep,
    storage: StorageDep,
    issuer_id: Annotated[int, Path(ge=1, description="Идентификатор эмитента в DFA Analyzer")],
    force: Annotated[
        bool,
        Query(description="true — перегенерировать аудит, игнорируя кэш (upsert)"),
    ] = False,
    use_llm: Annotated[
        bool,
        Query(
            description=(
                "false — только детерминированный аудит без запросов к Ollama "
                "(офлайн-режим и отладка)"
            )
        ),
    ] = True,
    raw_document_id: Annotated[
        int | None,
        Query(ge=1, description="Конкретный сохранённый отчёт; null — последний загруженный"),
    ] = None,
) -> IssuerAuditResponse:
    """Сгенерировать аудит: Ollama при успехе (upsert), иначе fallback без записи."""
    try:
        view = await generate_issuer_audit(
            session,
            settings,
            storage,
            issuer_id,
            raw_document_id=raw_document_id,
            use_llm=use_llm,
            force=force,
        )
    except IssuerAuditUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    if view is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Эмитент не найден",
        )
    return issuer_audit_response(view)
