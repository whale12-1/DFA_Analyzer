"""CLI радара скорых размещений ЦФА (этап 6.1).

Запуск: ``uv run python -m scripts.sync_upcoming`` — читает публичные
Telegram-каналы, RSS-ленты и JSON Cbonds из настроек (`UPCOMING_TG_CHANNELS`,
`UPCOMING_RSS_FEEDS`, `UPCOMING_CBONDS_URL`), детерминированно разбирает
анонсы (без LLM), матчит их с эмитентами и выпусками ОИС и идемпотентно
сохраняет в `placement_announcements`.

Флаги:

* ``--source tg:cfa_rf,rss:cbr.ru,web:cbonds`` — ограничить прогон источниками
  (можно указывать и короткий вид: ``cfa_rf``, ``cbr.ru``, ``cbonds``);
* ``--limit-posts N`` — предел публикаций на источник (``0`` — без лимита);
* ``--dry-run`` — разобрать и сматчить, но ничего не записывать в БД.

Печатается сводка по каждому источнику: доступность, постов проверено,
анонсов извлечено, новых сохранено, сматчено с эмитентами и выпусками ОИС.
"""

from __future__ import annotations

import argparse
import asyncio

from core.config import get_settings
from core.logging import configure_logging
from db.session import create_engine, create_session_factory, session_scope
from ingestion.announcements import SyncUpcomingReport, sync_upcoming


def _parse_sources(value: str) -> tuple[str, ...]:
    """Разобрать ``--source``: слаги источников через запятую."""
    return tuple(part.strip() for part in value.split(",") if part.strip())


async def run(
    settings_sources: str, *, limit_posts: int | None, dry_run: bool
) -> SyncUpcomingReport:
    """Выполнить прогон радара (отдельный движок и транзакция)."""
    settings = get_settings()
    configure_logging(settings)
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with session_scope(factory) as session:
            return await sync_upcoming(
                session,
                settings,
                sources=_parse_sources(settings_sources),
                limit_posts=limit_posts,
                dry_run=dry_run,
            )
    finally:
        await engine.dispose()


def main() -> None:
    """CLI: сбор анонсов радара с печатью отчёта по источникам."""
    parser = argparse.ArgumentParser(
        description="Радар скорых размещений ЦФА: публичные анонсы → БД"
    )
    parser.add_argument(
        "--source",
        default="",
        help=(
            "Источники через запятую (`tg:cfa_rf`, `rss:cbr.ru`, `web:cbonds` или просто "
            "`cfa_rf`, `cbonds`); по умолчанию все из настроек"
        ),
    )
    parser.add_argument(
        "--limit-posts",
        type=int,
        default=None,
        help="Сколько последних публикаций смотреть в источнике (0 — без лимита)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Разобрать и сматчить, но ничего не записывать в БД",
    )
    args = parser.parse_args()
    try:
        report = asyncio.run(
            run(
                str(args.source),
                limit_posts=None if args.limit_posts is None else max(0, args.limit_posts),
                dry_run=bool(args.dry_run),
            )
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print("Радар скорых размещений ЦФА:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
