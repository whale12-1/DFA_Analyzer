"""Радар скорых размещений ЦФА: `GET /upcoming` и `POST /upcoming/sync`.

Лента объединяет подтверждённые открытые/будущие выпуски из каталогов ОИС и
ранние анонсы из публичных источников (Telegram, RSS) **без дублей**: анонс,
сматченный с выпуском, приходит ссылкой в карточке выпуска, а не отдельной
строкой. Данные эмитента (рейтинг, риск, G-spread облигаций, кэш аудита)
подтягиваются из нашей БД — финансовых расчётов в UI не требуется.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from api.deps import SessionDep, SettingsDep
from api.schemas.common import utc_now
from api.schemas.upcoming import (
    UpcomingResponse,
    UpcomingSyncResponse,
    UpcomingSyncSourceResult,
)
from ingestion.announcements import sync_upcoming
from services.presenters import upcoming_response
from services.upcoming import (
    UpcomingFilters,
    UpcomingSourceFilter,
    UpcomingStageFilter,
    fetch_upcoming,
)

router = APIRouter(prefix="/upcoming", tags=["upcoming"])


@router.get(
    "",
    response_model=UpcomingResponse,
    summary="Радар скорых размещений ЦФА",
    description=(
        "Единая лента скорых размещений из двух источников без дублей: "
        "(1) подтверждённые открытые/будущие выпуски ОИС (`dfa_issues`, стадия "
        "`open_book`/`scheduled`) с прикреплёнными ссылками на ранние анонсы; "
        "(2) ранние неподтверждённые анонсы из публичных Telegram-каналов и "
        "RSS-лент (`placement_announcements`). Каждая карточка обогащена данными "
        "эмитента из нашей БД: ИНН, кредитный рейтинг, уровень и вес риска, "
        "медианный G-spread облигаций Мосбиржи, наличие кэша ИИ-аудита. "
        "Счётчики `counts` считаются по фильтрованной выборке (до пагинации), "
        "`sources_status[]` показывает свежесть и доступность каждого источника "
        "анонсов. `days_left`/`hours_left` — остаток до конца сбора заявок "
        "(для `open_book`) или до его начала (для `scheduled`)."
    ),
)
async def get_upcoming(
    session: SessionDep,
    settings: SettingsDep,
    stage: Annotated[
        UpcomingStageFilter,
        Query(description="Стадия: all / open_book / scheduled / early_announcement"),
    ] = "all",
    source_kind: Annotated[
        UpcomingSourceFilter,
        Query(description="Источник: all / ois (каталог ОИС) / telegram / rss / web"),
    ] = "all",
    ois: Annotated[
        str | None,
        Query(description="Площадка ОИС: слаг (`tokeon`) или имя (`Токеон`)"),
    ] = None,
    only_non_qual: Annotated[
        bool,
        Query(description="true — только доступные неквалифицированным инвесторам"),
    ] = False,
    search: Annotated[
        str | None,
        Query(description="Поиск по названию, эмитенту, ИНН и ставке"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200, description="Размер страницы")] = 50,
    offset: Annotated[int, Query(ge=0, description="Смещение от начала выборки")] = 0,
) -> UpcomingResponse:
    """Объединённая лента скорых размещений с обогащением из БД."""
    filters = UpcomingFilters(
        stage=stage,
        source_kind=source_kind,
        ois=ois,
        only_non_qual=only_non_qual,
        search=search,
        limit=limit,
        offset=offset,
    )
    feed = await fetch_upcoming(session, filters, settings=settings)
    return upcoming_response(feed, limit=limit, offset=offset)


@router.post(
    "/sync",
    response_model=UpcomingSyncResponse,
    summary="Обновить радар скорых размещений (ручной рефреш)",
    description=(
        "Быстрый детерминированный сбор анонсов из публичных источников "
        "(Telegram-каналы и RSS-ленты из `UPCOMING_TG_CHANNELS` / "
        "`UPCOMING_RSS_FEEDS`): без LLM, секунды на все источники. "
        "Повторный вызов идемпотентен (ключ `(source_name, external_id)`). "
        "Сбой одного источника не роняет запрос: он возвращается со статусом "
        "`http_error`/`unavailable`/`parse_error`. `dry_run=true` — разобрать и "
        "сматчить, но ничего не записывать. 503 — сбор отключён настройками "
        "(в том числе в окружении `ci`), 422 — неизвестный источник."
    ),
    responses={
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "Неизвестный источник"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "Сбор анонсов отключён"},
    },
)
async def post_upcoming_sync(
    session: SessionDep,
    settings: SettingsDep,
    source: Annotated[
        str,
        Query(
            description=(
                "Источники через запятую (`tg:cfa_rf`, `rss:cbr.ru` или просто "
                "`cfa_rf`); пусто — все из настроек"
            )
        ),
    ] = "",
    limit_posts: Annotated[
        int | None,
        Query(ge=0, le=200, description="Предел публикаций на источник; null — из настроек"),
    ] = None,
    dry_run: Annotated[
        bool,
        Query(description="true — только разбор и матчинг, без записи в БД"),
    ] = False,
) -> UpcomingSyncResponse:
    """Собрать анонсы из публичных источников и вернуть сводку по каждому."""
    if not settings.upcoming_radar_fetch_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Сбор анонсов отключён (UPCOMING_RADAR_ENABLED=false или ENVIRONMENT=ci)",
        )
    sources = tuple(part.strip() for part in source.split(",") if part.strip())
    try:
        report = await sync_upcoming(
            session,
            settings,
            sources=sources,
            limit_posts=limit_posts,
            dry_run=dry_run,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    if not dry_run:
        await session.commit()
    return UpcomingSyncResponse(
        dry_run=report.dry_run,
        sources=[
            UpcomingSyncSourceResult(
                source_kind=item.source_kind.value,
                source_name=item.source_name,
                available=item.available,
                status=item.status,
                error=item.error,
                posts_checked=item.posts_checked,
                announcements=item.announcements,
                new_saved=item.new_saved,
                updated=item.updated,
                matched_issuers=item.matched_issuers,
                matched_issues=item.matched_issues,
            )
            for item in report.sources
        ],
        posts_checked=report.posts_checked,
        announcements=report.announcements,
        new_saved=report.new_saved,
        updated=report.updated,
        matched_issuers=report.matched_issuers,
        matched_issues=report.matched_issues,
        generated_at=utc_now(),
    )


__all__ = ["router"]
