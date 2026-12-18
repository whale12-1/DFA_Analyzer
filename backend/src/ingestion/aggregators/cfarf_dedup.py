"""Строгая дедупликация выпусков ``CFARF-*`` без документа.

Агрегатор `цфа.рф` часто хранит дубликат одного и того же выпуска (с другим
``external_id`` или без PDF-ссылки), когда в нашей БД уже есть:

1. официальный выпуск коннектора ОИС (``external_id NOT LIKE 'CFARF-%'``);
2. либо другой ``CFARF-*`` той же площадки с уже скачанным документом
   (``document_raw_id IS NOT NULL``).

Правила намеренно **консервативные**, чтобы никогда не склеить серийные
транши банков и корпоратов (Совкомбанк, ОЗОН Капитал):

* удаляется **только** выпуск ``CFARF-*`` с ``document_raw_id IS NULL`` и
  ``is_demo = False``;
* обязательное совпадение ``ois_name`` и эмитента (по ``issuer_inn``, если
  оба заполнены, либо по ``company_names_match`` с отрезанным хвостовым
  номером выпуска ``№...``);
* совместимость по ставке/спреду и дате погашения проверяется строго: если
  поле заполнено у обоих выпусков, значения обязаны совпадать;
* срабатывает **только** при единственном подходящем кандидате (либо при
  точном совпадении даты размещения + погашения + ставки).

Модуль разделён на чистый планировщик (:func:`find_strict_duplicates`) для
unit-тестов без БД и async-применитель (:func:`deduplicate_cfarf_issues`).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import structlog
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.announcement import PlacementAnnouncement
from db.models.issue import DfaIssue
from db.models.metrics import IssueMetrics
from domain.names import company_names_match

logger = structlog.get_logger(__name__)

__all__ = [
    "CFARF_PREFIX",
    "DATE_WINDOW_MATURITY_DAYS",
    "DATE_WINDOW_RATE_DAYS",
    "DedupCandidate",
    "DedupMatch",
    "DedupReport",
    "deduplicate_cfarf_issues",
    "find_strict_duplicates",
    "strip_issuer_serial",
]

CFARF_PREFIX = "CFARF-"
DATE_WINDOW_MATURITY_DAYS = 5
DATE_WINDOW_RATE_DAYS = 7

#: Хвостовой серийный номер выпуска ``цфа.рф`` после имени эмитента:
#: ``ООО "Дельта-Агро" №2``, ``ПАО "Совкомбанк"№42``, ``ООО "СЗ "Эволюция" №82D2FE4E``.
_SERIAL_TAIL_RE = re.compile(r"\s*№.*$")


def strip_issuer_serial(name: str | None) -> str:
    """Отрезать приклеенный номер выпуска ``№...`` для строгого сопоставления дублей."""
    if not name:
        return ""
    return _SERIAL_TAIL_RE.sub("", name).strip()


@dataclass(frozen=True, slots=True)
class DedupCandidate:
    """Минимальный срез выпуска БД для поиска строгих дублей (без ORM)."""

    issue_id: int
    ois_name: str
    external_id: str
    issuer_inn: str | None
    issuer_name: str | None
    placement_date: date | None
    maturity_date: date | None
    coupon_rate: Decimal | None
    floater_spread: Decimal | None
    has_document: bool

    @property
    def is_cfarf(self) -> bool:
        """Создан ли выпуск агрегатором ``цфа.рф``."""
        return self.external_id.startswith(CFARF_PREFIX)

    @property
    def rate_key(self) -> tuple[Decimal | None, Decimal | None]:
        """Пара ``(фикс. ставка, спред флоатера)`` для точного сравнения."""
        return (self.coupon_rate, self.floater_spread)

    @property
    def has_rate(self) -> bool:
        """Заполнена ли хотя бы фиксированная ставка или спред флоатера."""
        return self.coupon_rate is not None or self.floater_spread is not None


@dataclass(frozen=True, slots=True)
class DedupMatch:
    """Найденная пара «дубль без документа → основной выпуск»."""

    duplicate_id: int
    duplicate_external_id: str
    canonical_id: int
    canonical_external_id: str
    ois_name: str
    rule: str


@dataclass(frozen=True, slots=True)
class DedupReport:
    """Итог поиска и удаления строгих дублей ``CFARF-*``."""

    checked: int = 0
    matched: int = 0
    deleted: int = 0
    matches: tuple[DedupMatch, ...] = ()

    def as_lines(self) -> list[str]:
        """Компактный отчёт для консоли."""
        by_ois: dict[str, int] = defaultdict(int)
        for item in self.matches:
            by_ois[item.ois_name] += 1
        detail = ", ".join(f"{ois}={cnt}" for ois, cnt in sorted(by_ois.items()))
        suffix = f" ({detail})" if detail else ""
        return [
            f"дедупликация CFARF-*: проверено {self.checked}, "
            f"строгих дублей {self.matched}, удалено {self.deleted}{suffix}"
        ]


def _issuers_match(left: DedupCandidate, right: DedupCandidate) -> bool:
    """Эмитенты совпадают по ИНН (если оба есть) или по очищенному наименованию."""
    if left.issuer_inn and right.issuer_inn:
        return left.issuer_inn == right.issuer_inn
    left_name = strip_issuer_serial(left.issuer_name)
    right_name = strip_issuer_serial(right.issuer_name)
    if not left_name or not right_name:
        return False
    return company_names_match(left_name, right_name)


def _rates_compatible(left: DedupCandidate, right: DedupCandidate) -> bool:
    """Если ставка/спред заполнены у обоих — они обязаны совпадать."""
    if (
        left.coupon_rate is not None
        and right.coupon_rate is not None
        and left.coupon_rate != right.coupon_rate
    ):
        return False
    if (
        left.floater_spread is not None
        and right.floater_spread is not None
        and left.floater_spread != right.floater_spread
    ):
        return False
    # Один фикс, другой флоатер — разные выпуски.
    left_fixed_only = left.coupon_rate is not None and left.floater_spread is None
    right_fixed_only = right.coupon_rate is not None and right.floater_spread is None
    left_floater_only = left.floater_spread is not None and left.coupon_rate is None
    right_floater_only = right.floater_spread is not None and right.coupon_rate is None
    return not (
        (left_fixed_only and right_floater_only) or (left_floater_only and right_fixed_only)
    )


def _maturities_compatible(left: DedupCandidate, right: DedupCandidate) -> bool:
    """Если дата погашения есть у обоих — она обязана совпадать."""
    if left.maturity_date is not None and right.maturity_date is not None:
        return left.maturity_date == right.maturity_date
    return True


def _classify_pair(dup: DedupCandidate, target: DedupCandidate) -> str | None:
    """Определить правило строгого совпадения (``None`` — не дубль)."""
    if dup.placement_date is None or target.placement_date is None:
        return None
    if not _issuers_match(dup, target):
        return None
    if not _rates_compatible(dup, target):
        return None
    if not _maturities_compatible(dup, target):
        return None

    delta = abs((dup.placement_date - target.placement_date).days)
    same_maturity = (
        dup.maturity_date is not None
        and target.maturity_date is not None
        and dup.maturity_date == target.maturity_date
    )
    same_rate = dup.has_rate and target.has_rate and dup.rate_key == target.rate_key

    if same_maturity and same_rate and delta <= DATE_WINDOW_MATURITY_DAYS:
        return "A_issuer_pdate5_mdate_rate"
    if same_maturity and delta <= DATE_WINDOW_MATURITY_DAYS:
        return "B_issuer_pdate5_mdate"
    if same_rate and delta <= DATE_WINDOW_RATE_DAYS:
        return "C_issuer_pdate7_rate"
    if delta == 0:
        return "D_issuer_exact_pdate0"
    return None


def _pick_canonical(
    dup: DedupCandidate,
    targets: Sequence[DedupCandidate],
) -> tuple[DedupCandidate, str] | None:
    """Выбрать единственного основного кандидата (при неоднозначности — ``None``)."""
    scored: list[tuple[int, bool, DedupCandidate, str]] = []
    rule_rank = {
        "A_issuer_pdate5_mdate_rate": 0,
        "B_issuer_pdate5_mdate": 1,
        "C_issuer_pdate7_rate": 2,
        "D_issuer_exact_pdate0": 3,
    }
    for target in targets:
        if target.issue_id == dup.issue_id:
            continue
        rule = _classify_pair(dup, target)
        if rule is None:
            continue
        scored.append((rule_rank[rule], target.is_cfarf, target, rule))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1], item[2].issue_id))
    best_rank = scored[0][0]
    best_tier = [item for item in scored if item[0] == best_rank]
    # Для правил B/C/D защищаемся от серийных выпусков: требуем однозначность.
    if len(best_tier) > 1:
        # Если среди лучших есть ровно один официальный выпуск ОИС — берём его.
        official_only = [item for item in best_tier if not item[1]]
        if len(official_only) == 1:
            return official_only[0][2], official_only[0][3]
        return None
    return best_tier[0][2], best_tier[0][3]


def find_strict_duplicates(issues: Sequence[DedupCandidate]) -> list[DedupMatch]:
    """Найти строгие дубли ``CFARF-*`` без документа (чистая функция).

    Приоритет основного выпуска:
    1. официальный выпуск ОИС (``external_id NOT LIKE 'CFARF-%'``);
    2. ``CFARF-*`` с уже скачанным документом (``document_raw_id IS NOT NULL``).
    """
    official_by_ois: dict[str, list[DedupCandidate]] = defaultdict(list)
    cfarf_with_doc_by_ois: dict[str, list[DedupCandidate]] = defaultdict(list)
    cfarf_nodoc: list[DedupCandidate] = []

    for issue in issues:
        if not issue.is_cfarf:
            official_by_ois[issue.ois_name].append(issue)
        elif issue.has_document:
            cfarf_with_doc_by_ois[issue.ois_name].append(issue)
        else:
            cfarf_nodoc.append(issue)

    matches: list[DedupMatch] = []
    for dup in sorted(cfarf_nodoc, key=lambda item: item.issue_id):
        pick = _pick_canonical(dup, official_by_ois.get(dup.ois_name, ()))
        if pick is None:
            pick = _pick_canonical(dup, cfarf_with_doc_by_ois.get(dup.ois_name, ()))
        if pick is None:
            continue
        canonical, rule = pick
        matches.append(
            DedupMatch(
                duplicate_id=dup.issue_id,
                duplicate_external_id=dup.external_id,
                canonical_id=canonical.issue_id,
                canonical_external_id=canonical.external_id,
                ois_name=dup.ois_name,
                rule=rule,
            )
        )
    return matches


async def deduplicate_cfarf_issues(
    session: AsyncSession,
    *,
    dry_run: bool = False,
) -> DedupReport:
    """Найти и (при ``dry_run=False``) удалить строгие дубли ``CFARF-*`` без документа.

    Перед удалением перепривязывает ``placement_announcements.matched_issue_id``
    на канонический выпуск и удаляет зависимый ``issue_metrics``.
    """
    rows = await session.execute(
        select(
            DfaIssue.id,
            DfaIssue.ois_name,
            DfaIssue.external_id,
            DfaIssue.issuer_inn,
            DfaIssue.issuer_name,
            DfaIssue.placement_date,
            DfaIssue.maturity_date,
            DfaIssue.coupon_rate,
            DfaIssue.floater_spread,
            DfaIssue.document_raw_id.is_not(None).label("has_document"),
        ).where(DfaIssue.is_demo.is_(False))
    )
    candidates = [
        DedupCandidate(
            issue_id=int(row.id),
            ois_name=str(row.ois_name),
            external_id=str(row.external_id),
            issuer_inn=row.issuer_inn,
            issuer_name=row.issuer_name,
            placement_date=row.placement_date,
            maturity_date=row.maturity_date,
            coupon_rate=row.coupon_rate,
            floater_spread=row.floater_spread,
            has_document=bool(row.has_document),
        )
        for row in rows
    ]
    checked = sum(1 for item in candidates if item.is_cfarf and not item.has_document)
    matches = find_strict_duplicates(candidates)
    deleted = 0
    if not dry_run and matches:
        for match in matches:
            await session.execute(
                update(PlacementAnnouncement)
                .where(PlacementAnnouncement.matched_issue_id == match.duplicate_id)
                .values(matched_issue_id=match.canonical_id)
            )
            await session.execute(
                delete(IssueMetrics).where(IssueMetrics.issue_id == match.duplicate_id)
            )
            result = await session.execute(
                delete(DfaIssue).where(
                    DfaIssue.id == match.duplicate_id,
                    DfaIssue.document_raw_id.is_(None),
                )
            )
            deleted += int(getattr(result, "rowcount", 0) or 0)
        await session.flush()
        logger.info(
            "cfarf_dedup_finished",
            checked=checked,
            matched=len(matches),
            deleted=deleted,
        )
    return DedupReport(
        checked=checked,
        matched=len(matches),
        deleted=deleted,
        matches=tuple(matches),
    )
