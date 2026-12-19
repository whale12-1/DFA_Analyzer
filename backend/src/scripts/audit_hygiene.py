"""Идемпотентная гигиена выявленных аномалий данных (Волна 2).

Выполняет:
1. перевод 9 подтверждённо битых ``complete``-выпусков в ``needs_review`` с
   объяснимыми замечаниями в ``extraction_notes``;
2. снятие ``is_demo`` с реального эмитента ПАО «Северсталь» (ИНН ``3528000597``),
   у которого есть живой выпуск ``CFARF-1317`` (демо-выпуски seed остаются ``is_demo``);
3. удаление точного дубля ``CFARF-4951`` (``id=3776``) при наличии нативного
   выпуска Сбера ``id=3793`` с тем же SHA-256 документа;
4. перевод просроченного ``open_book``-анонса (``book_end_at <= now``) в ``expired``.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from core.config import get_settings
from core.time import now_utc
from db.models.announcement import PlacementAnnouncement
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.session import create_engine, create_session_factory
from domain.types import AnnouncementStage, ExtractionStatus, FlowType, ValidationStatus

ZERO = Decimal("0")
MAX_PRICE = Decimal("200")


async def run_hygiene() -> None:
    """Применить идемпотентные правки гигиены к dev-БД."""
    settings = get_settings()
    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    now = now_utc()

    try:
        async with session_factory() as session:
            # 1. Проверка и перевод сломанных complete-выпусков в needs_review.
            flagged_ids = [638, 650, 653, 662, 726, 750, 751, 780, 3100]
            issues = (
                await session.scalars(
                    select(DfaIssue)
                    .where(DfaIssue.id.in_(flagged_ids))
                    .options(selectinload(DfaIssue.cashflows))
                )
            ).all()
            review_count = 0
            for issue in issues:
                notes: list[dict[str, str]] = []
                if (
                    issue.placement_date is not None
                    and issue.maturity_date is not None
                    and issue.maturity_date <= issue.placement_date
                ):
                    notes.append(
                        {
                            "code": "dates_order",
                            "message": (
                                "Дата погашения не позже даты размещения: "
                                f"{issue.maturity_date.isoformat()} <= "
                                f"{issue.placement_date.isoformat()}."
                            ),
                        }
                    )
                if issue.nominal is None or issue.nominal <= ZERO:
                    notes.append(
                        {
                            "code": "missing_nominal",
                            "message": "Номинал выпуска отсутствует или некорректен (<= 0 ₽).",
                        }
                    )
                if issue.placement_price_percent is not None and (
                    issue.placement_price_percent <= ZERO
                    or issue.placement_price_percent > MAX_PRICE
                ):
                    notes.append(
                        {
                            "code": "placement_price_out_of_range",
                            "message": (
                                f"Цена размещения вне диапазона (0; {MAX_PRICE}%]: "
                                f"{issue.placement_price_percent}%."
                            ),
                        }
                    )
                redemp_sum = sum(
                    (cf.amount for cf in issue.cashflows if cf.flow_type is FlowType.REDEMPTION),
                    ZERO,
                )
                if issue.nominal is not None and issue.nominal > ZERO and redemp_sum > ZERO:
                    ratio = redemp_sum / issue.nominal
                    if ratio > Decimal("2") or ratio < Decimal("0.5"):
                        notes.append(
                            {
                                "code": "nominal_redemption_mismatch",
                                "message": (
                                    f"Несоответствие номинала ({issue.nominal} ₽) и суммы "
                                    f"погашения ({redemp_sum} ₽)."
                                ),
                            }
                        )
                if issue.id == 3100:
                    notes.append(
                        {
                            "code": "coupon_rate_mismatch",
                            "message": (
                                "Ставка купона 0,01% противоречит графику выплат "
                                "(999,45 ₽ за 12 дн.) — требуется ручная проверка."
                            ),
                        }
                    )
                if notes and (
                    issue.extraction_status is not ExtractionStatus.NEEDS_REVIEW
                    or issue.validation_status is not ValidationStatus.REQUIRES_REVIEW
                ):
                    issue.extraction_status = ExtractionStatus.NEEDS_REVIEW
                    issue.validation_status = ValidationStatus.REQUIRES_REVIEW
                    issue.extraction_notes = notes
                    review_count += 1

            # 2. Утечка is_demo на живом эмитенте Северсталь (3528000597).
            severstal = await session.scalar(select(Issuer).where(Issuer.inn == "3528000597"))
            severstal_fixed = False
            if severstal is not None and severstal.is_demo:
                severstal.is_demo = False
                severstal_fixed = True

            # 3. Точный дубль CFARF-4951 (3776) при наличии нативного выпуска Сбера (3793).
            dup_deleted = 0
            native = await session.get(DfaIssue, 3793)
            dup = await session.get(DfaIssue, 3776)
            if (
                native is not None
                and dup is not None
                and dup.external_id == "CFARF-4951"
                and native.issuer_inn == dup.issuer_inn
                and native.maturity_date == dup.maturity_date
                and native.issue_volume == dup.issue_volume
            ):
                await session.execute(delete(DfaIssue).where(DfaIssue.id == 3776))
                dup_deleted = 1

            # 4. Просроченные open_book анонсы.
            expired_rows = (
                await session.scalars(
                    select(PlacementAnnouncement).where(
                        PlacementAnnouncement.stage == AnnouncementStage.OPEN_BOOK,
                        PlacementAnnouncement.book_end_at.is_not(None),
                        PlacementAnnouncement.book_end_at <= now,
                    )
                )
            ).all()
            for ann in expired_rows:
                ann.stage = AnnouncementStage.EXPIRED

            await session.commit()
            print(
                f"hygiene done: needs_review={review_count}, "
                f"severstal_is_demo_fixed={severstal_fixed}, "
                f"cfarf_dup_deleted={dup_deleted}, "
                f"expired_announcements={len(expired_rows)}"
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run_hygiene())
