"""Скринер ЦФА: `GET /api/v1/issues` и документы выпуска."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Response, status

from api.deps import SessionDep, SettingsDep, StorageDep, StorageOptionalDep
from api.schemas.common import utc_now
from api.schemas.issues import (
    IssueCardResponse,
    IssueListResponse,
    IssueReportResponse,
    IssueSimulationResponse,
)
from domain.types import CouponType, ExtractionStatus, RiskLevel
from services.analyst import generate_issue_report, read_issue_report
from services.documents import fetch_issue_document
from services.issues import (
    DataScope,
    IssueFilters,
    IssueQuery,
    SortField,
    fetch_issue_card,
    fetch_issues,
)
from services.presenters import (
    issue_card_response,
    issue_list_item,
    issue_report_response,
    issue_simulation_response,
)
from services.simulation import SimulationUnavailableError, simulate_issue

router = APIRouter(prefix="/issues", tags=["issues"])


@router.get(
    "",
    response_model=IssueListResponse,
    summary="Скринер выпусков ЦФА",
    description=(
        "Возвращает страницу выпусков ЦФА с материализованными метриками: XIRR до НДФЛ "
        "и после НДФЛ (13% / 15%), G-spread к кривой ОФЗ и премию к облигации того же "
        "эмитента на Мосбирже. В каждой строке — актуальный рейтинг эмитента "
        "(`issuer_rating` из реестров АКРА / Эксперт РА). Фильтры и сортировка "
        "выполняются в SQL, сортировка — с `NULLS LAST` (выпуски без бенчмарка не "
        "попадают в топ). `data_scope` отделяет живые выпуски ОИС от демонстрационных "
        "данных seed. `only_active=true` (по умолчанию) скрывает погашенные выпуски "
        "(`maturity_date` в прошлом); `only_active=false` возвращает их вместе с "
        "признаком `is_matured`."
    ),
)
async def list_issues(
    session: SessionDep,
    ois_name: Annotated[
        str | None,
        Query(description="Информационная система (ОИС), например «Атомайз»"),
    ] = None,
    coupon_type: Annotated[CouponType | None, Query(description="Тип купона")] = None,
    risk_level: Annotated[RiskLevel | None, Query(description="Уровень риска эмитента")] = None,
    available_to_non_qualified: Annotated[
        bool | None,
        Query(description="true — только доступные неквалифицированным инвесторам"),
    ] = None,
    search: Annotated[
        str | None,
        Query(description="Поиск по эмитенту, названию или ИНН"),
    ] = None,
    data_scope: Annotated[
        DataScope,
        Query(description="Источник данных: all — всё, live — живые ОИС, demo — seed"),
    ] = "all",
    extraction_status: Annotated[
        ExtractionStatus | None,
        Query(description="Фильтр по полноте данных выпуска"),
    ] = None,
    placement_from: Annotated[
        date | None,
        Query(description="Дата размещения не раньше (включительно, YYYY-MM-DD)"),
    ] = None,
    placement_to: Annotated[
        date | None,
        Query(description="Дата размещения не позже (включительно, YYYY-MM-DD)"),
    ] = None,
    maturity_from: Annotated[
        date | None,
        Query(description="Дата погашения не раньше (включительно, YYYY-MM-DD)"),
    ] = None,
    maturity_to: Annotated[
        date | None,
        Query(description="Дата погашения не позже (включительно, YYYY-MM-DD)"),
    ] = None,
    lifecycle: Annotated[
        Literal["all", "active", "upcoming", "matured"] | None,
        Query(
            description=(
                "Жизненный цикл: upcoming — будущие/открытые размещения, active — "
                "действующие не погашенные, matured — погашенные, all — без отсечения. "
                "null — текущее поведение (`only_active`)"
            )
        ),
    ] = None,
    only_active: Annotated[
        bool,
        Query(
            description=(
                "true (по умолчанию) — только действующие выпуски: дата погашения "
                "не в прошлом; false — вместе с погашенными. Игнорируется, если задан "
                "`lifecycle`"
            )
        ),
    ] = True,
    sort_by: Annotated[SortField, Query(description="Поле сортировки")] = "net_xirr_13",
    sort_dir: Annotated[Literal["asc", "desc"], Query(description="Направление сортировки")] = (
        "desc"
    ),
    limit: Annotated[int, Query(ge=1, le=200, description="Размер страницы")] = 50,
    offset: Annotated[int, Query(ge=0, description="Смещение от начала выборки")] = 0,
) -> IssueListResponse:
    """Страница выпусков по фильтрам с сортировкой и пагинацией на стороне БД."""
    query = IssueQuery(
        filters=IssueFilters(
            ois_name=ois_name,
            coupon_type=coupon_type,
            risk_level=risk_level,
            available_to_non_qualified=available_to_non_qualified,
            search=search,
            data_scope=data_scope,
            extraction_status=extraction_status,
            placement_from=placement_from,
            placement_to=placement_to,
            maturity_from=maturity_from,
            maturity_to=maturity_to,
            lifecycle=lifecycle,
            only_active=only_active,
        ),
        sort_by=sort_by,
        sort_order=sort_dir,
        limit=limit,
        offset=offset,
    )
    rows, total = await fetch_issues(session, query)
    return IssueListResponse(
        items=[issue_list_item(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
        generated_at=utc_now(),
    )


@router.get(
    "/{issue_id}",
    response_model=IssueCardResponse,
    summary="Карточка выпуска ЦФА",
    description=(
        "Полная информация по выпуску: параметры, материализованные метрики "
        "(XIRR до/после НДФЛ, спреды к ОФЗ и облигации MOEX), график выплат, "
        "юридические оговорки из PDF «Решение о выпуске» с цитатой и номером "
        "страницы, замечания валидатора и ссылки на документ/страницу ОИС. "
        "404 — если выпуск не найден."
    ),
    responses={status.HTTP_404_NOT_FOUND: {"description": "Выпуск не найден"}},
)
async def get_issue_card(
    session: SessionDep,
    issue_id: Annotated[int, Path(ge=1, description="Идентификатор выпуска в DFA Analyzer")],
) -> IssueCardResponse:
    """Карточка выпуска по внутреннему идентификатору."""
    row = await fetch_issue_card(session, issue_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Выпуск не найден",
        )
    return issue_card_response(row)


@router.get(
    "/{issue_id}/document",
    summary="PDF «Решение о выпуске»",
    description=(
        "Отдаёт сохранённый в FileStorage PDF решения о выпуске "
        "(`Content-Type: application/pdf`, `Content-Disposition: inline`). "
        "404 — если выпуска нет или документ не был сохранён."
    ),
    response_class=Response,
    responses={
        status.HTTP_200_OK: {
            "content": {"application/pdf": {}},
            "description": "PDF «Решение о выпуске»",
        },
        status.HTTP_404_NOT_FOUND: {"description": "Выпуск или документ не найден"},
    },
)
async def get_issue_document(
    session: SessionDep,
    storage: StorageDep,
    issue_id: Annotated[int, Path(ge=1, description="Идентификатор выпуска в DFA Analyzer")],
) -> Response:
    """Вернуть PDF решения о выпуске из хранилища Raw."""
    document = await fetch_issue_document(session, storage, issue_id=issue_id)
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Документ выпуска не найден",
        )
    return Response(
        content=document.content,
        media_type=document.media_type,
        headers={
            "Content-Disposition": f'inline; filename="{document.file_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/{issue_id}/simulation",
    response_model=IssueSimulationResponse,
    summary="Монте-Карло симуляция риск-скорректированной доходности",
    description=(
        "10 000 сценариев однофакторной модели Мертона с траекторией ключевой ставки ЦБ "
        "(процесс Орнштейна—Уленбека), recovery rate из Beta-распределения (центр ~50% "
        "при обеспечении и ~20% без него) и call-опционом. Базовая годовая PD "
        "калибруется по действующему рейтингу (АКРА / Эксперт РА), по коэффициентам "
        "БФО ГИР БО или по консервативной базе МСБ — источник виден в "
        "`pd_anchor_source`, а каждая поправка — в `drivers` (почему получилась именно "
        "такая вероятность дефолта). Стресс-тест: `key_rate_shift_bps` и "
        "`revenue_shock_pct` сдвигают эффективную PD. Результат воспроизводим: "
        "`seed` фиксирован. 422 — если выпуск не разобран (`needs_extraction`), уже "
        "погашен, у него нет даты погашения или материализованной доходности; "
        "404 — если выпуск не найден."
    ),
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Выпуск не найден"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "Данных выпуска недостаточно для симуляции; `detail` содержит "
                "машинный код причины и пояснение"
            )
        },
    },
)
async def get_issue_simulation(
    session: SessionDep,
    issue_id: Annotated[int, Path(ge=1, description="Идентификатор выпуска в DFA Analyzer")],
    key_rate_shift_bps: Annotated[
        int,
        Query(
            ge=-1000,
            le=1000,
            description="Стресс-тест: сдвиг траектории ставки ЦБ, б.п.",
        ),
    ] = 0,
    revenue_shock_pct: Annotated[
        float,
        Query(
            ge=-80,
            le=50,
            description="Стресс-тест: дополнительный шок выручки эмитента, %",
        ),
    ] = 0.0,
    n_simulations: Annotated[
        int,
        Query(ge=1000, le=25000, description="Число сценариев Монте-Карло"),
    ] = 10_000,
) -> IssueSimulationResponse:
    """Риск-скорректированная доходность выпуска по 10 000 сценариям."""
    try:
        data = await simulate_issue(
            session,
            issue_id,
            key_rate_shift_bps=key_rate_shift_bps,
            revenue_shock_pct=revenue_shock_pct,
            n_simulations=n_simulations,
        )
    except SimulationUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    if data is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Выпуск не найден",
        )
    return issue_simulation_response(data)


@router.get(
    "/{issue_id}/report",
    response_model=IssueReportResponse,
    summary="Аналитический отчёт по выпуску из кэша",
    description=(
        "Возвращает **сохранённый** аналитический отчёт по выпуску (локальная LLM "
        "Ollama) из кэша `issue_reports`. Модель здесь не вызывается: карточка "
        "выпуска не ждёт генерацию. `status=missing` и `report=null` — отчёта ещё "
        "нет (запустите `POST /api/v1/issues/{issue_id}/report/generate`); "
        "`is_stale=true` — сохранённый отчёт построен по другим фактам "
        "(`input_hash` в ответе — актуальный хэш). "
        "404 — если выпуск не найден."
    ),
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Выпуск не найден"},
    },
)
async def get_issue_report(
    session: SessionDep,
    issue_id: Annotated[int, Path(ge=1, description="Идентификатор выпуска в DFA Analyzer")],
) -> IssueReportResponse:
    """Отчёт по выпуску только из кэша (без вызова Ollama)."""
    view = await read_issue_report(session, issue_id)
    if view is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Выпуск не найден",
        )
    return issue_report_response(view)


@router.post(
    "/{issue_id}/report/generate",
    response_model=IssueReportResponse,
    summary="Сгенерировать аналитический отчёт по выпуску (Ollama / fallback)",
    description=(
        "Структурированный отчёт о соотношении доходности и риска выпуска: вердикт "
        "`attractive` / `neutral` / `cautious` / `high_risk`, резюме, сильные стороны, "
        "риски (`red_flags`) и чек-лист проверки. Генерация идёт локальной LLM "
        "Ollama (`POST /api/chat`, `format=json`) на основе полного JSON досье: "
        "справки/истории компании, выпусков ЦФА с условиями PDF, финансовых годов и "
        "коэффициентов ГИР БО, ИИ-аудита отчётности, кредитных рейтингов, облигаций "
        "Мосбиржи со спредом к ОФЗ, наблюдаемых фактов и базовой симуляции "
        "Монте-Карло. Числа не выдумываются: модель видит только переданные факты, "
        "а ответ строго валидируется по схеме. "
        "`force=false` возвращает актуальный отчёт из кэша без вызова модели; "
        "`force=true` перегенерирует и **перезапишет** сохранённый отчёт. "
        "В `issue_reports` попадают только успешные ответы Ollama: при недоступности "
        "модели, таймауте, невалидном JSON или `use_llm=false` отдаётся "
        "детерминированный отчёт (`source=fallback`, `fallback_reason`), который "
        "не кэшируется. 404 — если выпуск не найден."
    ),
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Выпуск не найден"},
    },
)
async def post_issue_report_generate(
    session: SessionDep,
    settings: SettingsDep,
    storage: StorageOptionalDep,
    issue_id: Annotated[int, Path(ge=1, description="Идентификатор выпуска в DFA Analyzer")],
    force: Annotated[
        bool,
        Query(description="true — перегенерировать отчёт, игнорируя кэш (upsert)"),
    ] = False,
    use_llm: Annotated[
        bool,
        Query(
            description=(
                "false — только детерминированный отчёт без запросов к Ollama "
                "(офлайн-режим и отладка)"
            )
        ),
    ] = True,
    refresh_profile: Annotated[
        bool,
        Query(
            description=(
                "true — обновить краткую справку о компании из публичного источника "
                "(иначе используется кэш `issuer_profiles`)"
            )
        ),
    ] = False,
) -> IssueReportResponse:
    """Сгенерировать отчёт: Ollama при успехе (upsert), иначе fallback без записи."""
    view = await generate_issue_report(
        session,
        settings,
        issue_id,
        use_llm=use_llm,
        force=force,
        storage=storage,
        refresh_profile=refresh_profile,
    )
    if view is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Выпуск не найден",
        )
    return issue_report_response(view)


__all__ = ["router"]
