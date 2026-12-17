"""Карточка эмитента: `GET /api/v1/issuers/{inn}`."""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, File, HTTPException, Path, Query, UploadFile, status

from api.deps import SessionDep, SettingsDep, StorageDep
from api.schemas.audit import IssuerAuditResponse
from api.schemas.dossier import IssuerDossierResponse
from api.schemas.issuers import IssuerCardResponse
from domain.inn import InvalidInnError, validate_inn
from services.audit import (
    MAX_REPORT_BYTES,
    IssuerAuditUnavailableError,
    generate_issuer_audit,
    read_issuer_audit,
    upload_issuer_report,
)
from services.dossier import fetch_issuer_dossier
from services.issuers import fetch_issuer_card
from services.presenters import (
    issuer_audit_response,
    issuer_card_response,
    issuer_dossier_response,
)

router = APIRouter(prefix="/issuers", tags=["issuers"])

#: Content-Type'ы, которые считаются PDF-отчётом (клиенты шлют оба варианта).
PDF_CONTENT_TYPES: Final = frozenset({"application/pdf", "application/x-pdf"})


def _is_pdf_upload(file: UploadFile) -> bool:
    """Загруженный файл претендует на PDF: по Content-Type или по расширению имени."""
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type in PDF_CONTENT_TYPES:
        return True
    return (file.filename or "").strip().lower().endswith(".pdf")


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


@router.post(
    "/{issuer_id}/audit/upload",
    response_model=IssuerAuditResponse,
    summary="Загрузить PDF отчёта эмитента для ИИ-аудита",
    description=(
        "Принимает `multipart/form-data` с полем `file` — PDF годового отчёта "
        "(РСБУ/МСФО, до 25 МБ). Документ сохраняется в `FileStorage` и контур Raw "
        "(`raw_documents`, source `issuer_report`, kind `local_pdf`) идемпотентно "
        "по SHA-256: повторная загрузка того же файла не создаёт дублей. Модель "
        "при загрузке **не вызывается** — возвращается свежее состояние кэша "
        "аудита (`sources[]` с новым документом, `is_stale=true`, если сохранённый "
        "аудит построен по другому файлу); генерацию запускает `POST "
        "/api/v1/issuers/{issuer_id}/audit/generate`. Ошибки: 400 — пустой файл, "
        "415 — не PDF, 422 — файл больше лимита или без сигнатуры `%PDF-`, "
        "404 — эмитент не найден."
    ),
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Пустой файл отчёта"},
        status.HTTP_404_NOT_FOUND: {"description": "Эмитент не найден"},
        status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {"description": "Файл не является PDF"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Файл превышает лимит или не является PDF; `detail` — код и пояснение"
        },
    },
)
async def post_issuer_audit_upload(
    session: SessionDep,
    storage: StorageDep,
    issuer_id: Annotated[int, Path(ge=1, description="Идентификатор эмитента в DFA Analyzer")],
    file: Annotated[
        UploadFile,
        File(description="PDF отчёта эмитента (РСБУ/МСФО), не больше 25 МБ"),
    ],
    period_key: Annotated[
        str | None,
        Query(
            pattern=r"^\d{4}$",
            description="Отчётный период (YYYY); по умолчанию год из имени файла или текущий год",
        ),
    ] = None,
) -> IssuerAuditResponse:
    """Сохранить PDF отчёта и вернуть обновлённое состояние ИИ-аудита."""
    if not _is_pdf_upload(file):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail={
                "code": "unsupported_media_type",
                "message": "Загрузить можно только PDF отчёт (application/pdf, файл .pdf).",
            },
        )
    content = await file.read(MAX_REPORT_BYTES + 1)
    await file.close()
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "empty_report", "message": "Файл пустой — выберите PDF отчёта."},
        )
    if len(content) > MAX_REPORT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "report_too_large",
                "message": (
                    f"Файл больше лимита {MAX_REPORT_BYTES // (1024 * 1024)} МБ — "
                    "загрузите отчёт меньшего размера."
                ),
            },
        )
    if not content.startswith(b"%PDF-"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "invalid_pdf",
                "message": "Файл не является PDF (нет сигнатуры %PDF-).",
            },
        )
    try:
        view = await upload_issuer_report(
            session,
            storage,
            issuer_id,
            content=content,
            file_name=file.filename or "",
            period_key=period_key,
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
