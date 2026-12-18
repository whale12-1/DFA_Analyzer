"""Привязка выпусков ЦФА к уже известным эмитентам по наименованию (без сети).

Зачем модуль: каталожные коннекторы ОИС и добор агрегатора `цфа.рф` сохраняют
``dfa_issues.issuer_name``, но не ИНН — ИНН приходит только из PDF или
официальных справочников. Если такой эмитент **уже есть** в ``issuers``
(например, по другому выпуску или после загрузки ГИР БО), связать выпуски с ним
можно офлайн — по наименованию, без сетевых запросов и без создания новых
эмитентов.

Правила намеренно консервативные (совпадение — `domain.names.company_names_match`):

* сравниваются полное и краткое наименование **живых** эмитентов
  (``is_demo = false``): демо-данные seed не должны перетягивать живые выпуски;
* связь создаётся только при **единственном** подходящем эмитенте: два и более
  кандидата — неоднозначность, ИНН не проставляется;
* ни одна строка ``issuers`` не создаётся и не меняется — только
  ``dfa_issues.issuer_inn`` у выпусков, где он ещё ``NULL``.

Слой — `ingestion`: пишет нормализованную таблицу выпусков, не зная об API.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from domain.names import clean_issuer_name, company_names_match

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class IssuerRef:
    """Минимальные данные эмитента для сравнения наименований (без ORM)."""

    inn: str
    name: str
    short_name: str | None = None


@dataclass(frozen=True, slots=True)
class NameLinkReport:
    """Итог привязки выпусков к эмитентам по наименованию."""

    names_checked: int = 0
    names_linked: int = 0
    issues_linked: int = 0
    ambiguous: tuple[str, ...] = ()
    unmatched: int = 0

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines = [
            (
                f"привязка по наименованию: имён без ИНН {self.names_checked}, "
                f"связано {self.names_linked} (выпусков {self.issues_linked}), "
                f"неоднозначно {len(self.ambiguous)}, без пары {self.unmatched}"
            )
        ]
        lines.extend(f"  ~ неоднозначно: {name}" for name in self.ambiguous)
        return lines


def issuer_names(issuer: IssuerRef) -> tuple[str, ...]:
    """Наименования эмитента, по которым ищем совпадение (без пустых дублей)."""
    candidates = (issuer.name, issuer.short_name or "")
    return tuple(dict.fromkeys(text.strip() for text in candidates if text and text.strip()))


def find_issuer_ref(issuer_name: str, issuers: Sequence[IssuerRef]) -> tuple[IssuerRef | None, int]:
    """Найти эмитента по наименованию выпуска.

    :returns: ``(найденный эмитент или None, сколько эмитентов совпало)``.
        Эмитент возвращается только при единственном совпадении: несколько
        кандидатов — неоднозначность, связывать «на глаз» нельзя.
    """
    matches = [
        issuer
        for issuer in issuers
        if any(company_names_match(issuer_name, name) for name in issuer_names(issuer))
    ]
    if len(matches) == 1:
        return matches[0], 1
    return None, len(matches)


async def load_live_issuer_refs(session: AsyncSession) -> list[IssuerRef]:
    """Прочитать живых эмитентов для сравнения наименований."""
    rows = (
        await session.execute(
            select(Issuer.inn, Issuer.name, Issuer.short_name)
            .where(Issuer.is_demo.is_(False))
            .order_by(Issuer.inn)
        )
    ).all()
    return [
        IssuerRef(inn=str(row.inn), name=str(row.name), short_name=row.short_name) for row in rows
    ]


async def load_unlinked_issuer_names(session: AsyncSession) -> list[tuple[str, int]]:
    """Наименования выпусков без ИНН и число таких выпусков по каждому имени."""
    rows = (
        await session.execute(
            select(DfaIssue.issuer_name, func.count())
            .where(DfaIssue.issuer_inn.is_(None), DfaIssue.issuer_name.is_not(None))
            .group_by(DfaIssue.issuer_name)
            .order_by(func.count().desc(), DfaIssue.issuer_name)
        )
    ).all()
    return [(str(name), int(count)) for name, count in rows if name and str(name).strip()]


async def clean_polluted_issuer_names(session: AsyncSession) -> int:
    """Идемпотентно очистить ``issuers.name`` и ``issuers.short_name`` от мусорных суффиксов.

    Убирает прилипшие номера выпусков агрегатора ``цфа.рф`` после кавычек
    (``АО "АЛЬФА-БАНК" №353`` → ``АО "АЛЬФА-БАНК"``) и утёкшие из таблиц PDF
    хвосты «Дата государственной регистрации …». Легитимные номера внутри
    кавычек («ДМК № 1») не затрагиваются; демо-эмитенты не трогаются.

    :returns: сколько карточек эмитентов обновлено.
    """
    issuers = list((await session.scalars(select(Issuer).where(Issuer.is_demo.is_(False)))).all())
    updated = 0
    for issuer in issuers:
        changed = False
        cleaned_name = clean_issuer_name(issuer.name)[:512]
        if cleaned_name and cleaned_name != issuer.name:
            issuer.name = cleaned_name
            changed = True
        if issuer.short_name is not None:
            cleaned_short = clean_issuer_name(issuer.short_name)[:256]
            if cleaned_short and cleaned_short != issuer.short_name:
                issuer.short_name = cleaned_short
                changed = True
        if changed:
            updated += 1
            logger.info(
                "issuer_name_cleaned",
                inn=issuer.inn,
                name=issuer.name,
                short_name=issuer.short_name,
            )
    if updated:
        await session.flush()
    return updated


async def link_issues_by_name(session: AsyncSession) -> NameLinkReport:
    """Проставить ``issuer_inn`` выпускам без ИНН по наименованию эмитента.

    Новые эмитенты не создаются: связываются только выпуски, наименование
    которых однозначно совпало с наименованием одного из живых эмитентов
    ``issuers``. Повторный прогон идемпотентен — уже связанные выпуски в выборку
    не попадают.
    """
    issuers = await load_live_issuer_refs(session)
    rows = await load_unlinked_issuer_names(session)

    linked = 0
    issues_linked = 0
    ambiguous: list[str] = []
    unmatched = 0
    for raw_name, _count in rows:
        matched, candidates = find_issuer_ref(raw_name, issuers)
        if matched is None:
            if candidates > 1:
                ambiguous.append(raw_name)
            else:
                unmatched += 1
            continue
        result = await session.execute(
            update(DfaIssue)
            .where(DfaIssue.issuer_name == raw_name, DfaIssue.issuer_inn.is_(None))
            .values(issuer_inn=matched.inn)
        )
        rowcount = int(getattr(result, "rowcount", 0) or 0)
        linked += 1
        issues_linked += rowcount
        logger.info(
            "issuer_linked_by_name",
            issuer_name=raw_name,
            inn=matched.inn,
            issues=rowcount,
        )

    await session.flush()
    report = NameLinkReport(
        names_checked=len(rows),
        names_linked=linked,
        issues_linked=issues_linked,
        ambiguous=tuple(ambiguous),
        unmatched=unmatched,
    )
    logger.info(
        "issuer_linking_by_name_finished",
        names=report.names_checked,
        linked=report.names_linked,
        issues=report.issues_linked,
        ambiguous=len(report.ambiguous),
        unmatched=report.unmatched,
    )
    return report


__all__ = [
    "IssuerRef",
    "NameLinkReport",
    "clean_polluted_issuer_names",
    "find_issuer_ref",
    "issuer_names",
    "link_issues_by_name",
    "load_live_issuer_refs",
    "load_unlinked_issuer_names",
]
