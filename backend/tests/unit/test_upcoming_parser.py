"""Юнит-тесты детерминированного разбора анонсов размещений ЦФА (этап 6.1).

Форматы взяты из реальных публикаций: карточка выпуска в недельном дайджесте
ЦФА.РФ, пост-анонс А-Токена, ранний анонс «готовится выпустить», карточка
«Размещение:/Hardcap:/Ставка … погашение …». Сеть и БД не используются.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from domain.types import AnnouncementCouponKind, AnnouncementStage
from domain.upcoming import (
    IssueCandidate,
    IssuerCandidate,
    classify_stage,
    detect_ois_slug,
    extract_issuer_name,
    extract_term_days,
    extract_volume_rub,
    find_inn,
    is_placement_announcement,
    match_issue,
    match_issuer,
    normalize_text,
    parse_announcement,
    parse_decimal,
    reason_score,
    time_left,
)

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
PUBLISHED = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

TERMOLAND_POST = """Termoland снова выходит на рынок ЦФА. Это уже 12-й выпуск
По данным NF Group Research, к концу 2025 года в России работало 76 термальных комплексов.
Условия 12-го выпуска
22,5 % годовых, проценты выплачиваются ежемесячно.
9 месяцев, минимальная сумма заявки — 1 000 ₽.
Сбор заявок на платформе А-Токен — с 27 ноября, 10:00 МСК, до 2 декабря, 15:00 МСК.
Инвесторам доступна скидка 15 % на разовые посещения.
Не является индивидуальной инвестиционной рекомендацией. Полные условия указаны в решении о выпуске.
Реклама: (ООО УК «Термолэнд» erid: CQH36pWzJpwYRrLPgj68pT2Td7inwQAQTuTx5P5qxbwAUM)
"""

DIGEST_POST = """📚 Недельный дайджест ЦФА 23 ноября — 29 ноября
✅ Начато размещений — 30
✅ Самая высокая доходность — 24% (ООО "ТАЛЬВЕН", Атомайз)
ЦФА ХАБ — 12 выпусков
Сегежа
Размещение: 23.11.2026–27.11.2026
Hardcap: 700 000 000 ₽
Ставка 22%, погашение 21.02.2027
Решение о выпуске
"""

CARD = """Сегежа
Размещение: 23.11.2026–27.11.2026
Softcap: 50 000 000 ₽
Hardcap: 700 000 000 ₽
Ставка 22%, погашение 21.02.2027
Только для квалифицированных инвесторов
"""

EARLY = """Токеон и Гознак готовятся выпустить УЦП на право получения золота
АО «Гознак» при технологическом партнерстве с платформой Токеон готовит пилотный выпуск
утилитарных цифровых прав (УЦП), предоставляющих право на получение физического золота.
"""

FLOATER = (
    "Токеон размещает выпуск ЦФА: ставка КС + 3,5%, сбор заявок с 20.12.2026 "
    "по 25.12.2026, объём 1,5 млрд ₽, неквалифицированным инвесторам доступен"
)


def test_parse_decimal_handles_spaces_and_comma() -> None:
    assert parse_decimal("1 000 000,5") == Decimal("1000000.5")
    assert parse_decimal("22,5") == Decimal("22.5")
    assert parse_decimal("мусор") is None


def test_normalize_text_strips_ad_lines_and_spaces() -> None:
    cleaned = normalize_text("Сбор заявок\nРеклама: ООО «Х» erid: 1\nна выпуск ЦФА")

    assert "Реклама" not in cleaned
    assert "  " not in cleaned


def test_digest_and_general_news_are_noise() -> None:
    assert is_placement_announcement(DIGEST_POST) is False
    assert parse_announcement(DIGEST_POST, published_at=PUBLISHED, now=NOW) is None
    news = (
        "Банк России добавил ЦФА в категории бухгалтерской отчетности. "
        "Поправки вступают в силу с 1 января 2027 года."
    )
    assert parse_announcement(news, published_at=PUBLISHED, now=NOW) is None


def test_rate_without_issuer_and_dates_is_not_an_announcement() -> None:
    article = (
        "Доходность. На коротком сроке хозяйство может предложить инвестору премию. "
        "Например, на выпуске под 30% годовых за четыре месяца оно заплатит 10%. "
        "ЦФА хорошо ложатся на схему субсидирования в АПК."
    )

    assert parse_announcement(article, published_at=PUBLISHED, now=NOW) is None


def test_parse_termoland_post_extracts_rate_term_platform_and_dates() -> None:
    parsed = parse_announcement(TERMOLAND_POST, published_at=PUBLISHED, now=NOW)

    assert parsed is not None
    assert parsed.issuer_name_raw == "Termoland"
    assert parsed.ois_slug == "atoken"
    assert parsed.coupon_kind is AnnouncementCouponKind.FIXED
    assert parsed.expected_rate_pct == Decimal("22.5")
    assert parsed.rate_text == "22.5% годовых"
    assert parsed.term_days == 270
    assert parsed.book_start_at == datetime(2026, 11, 27, 7, 0, tzinfo=UTC)
    assert parsed.book_end_at == datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    assert parsed.stage is AnnouncementStage.EXPIRED


def test_parse_floater_volume_and_non_qualified() -> None:
    parsed = parse_announcement(FLOATER, published_at=PUBLISHED, now=NOW)

    assert parsed is not None
    assert parsed.coupon_kind is AnnouncementCouponKind.FLOATER
    assert parsed.rate_text == "КС + 3.5%"
    assert parsed.expected_rate_pct is None
    assert parsed.volume_rub == Decimal("1500000000.00")
    assert parsed.qualified_only is False
    assert parsed.book_start_at == datetime(2026, 12, 19, 21, 0, tzinfo=UTC)
    assert parsed.stage is AnnouncementStage.SCHEDULED


def test_parse_card_extracts_issuer_volume_maturity_and_qualified() -> None:
    parsed = parse_announcement(CARD, published_at=PUBLISHED, now=NOW)

    assert parsed is not None
    assert parsed.issuer_name_raw == "Сегежа"
    assert parsed.volume_rub == Decimal("700000000.00")
    assert parsed.maturity_date == date(2027, 2, 21)
    assert parsed.qualified_only is True
    assert parsed.title == "Сегежа"


def test_parse_early_announcement_without_facts() -> None:
    parsed = parse_announcement(EARLY, published_at=PUBLISHED, now=NOW)

    assert parsed is not None
    assert parsed.stage is AnnouncementStage.EARLY_ANNOUNCEMENT
    assert parsed.issuer_name_raw == "Гознак"
    assert parsed.ois_slug == "tokeon"
    assert parsed.coupon_kind is AnnouncementCouponKind.UNKNOWN
    assert parsed.rate_text is None


def test_up_to_rate_requires_rate_context() -> None:
    published = datetime(2027, 1, 10, tzinfo=UTC)
    announcement = (
        "ООО «Пример» размещает выпуск ЦФА, ставка до 19% годовых, "
        "сбор заявок с 12.01.2027 по 20.01.2027."
    )
    article = "Субсидия покрывает до 30% затрат на оборудование и выпуск продукции."

    parsed = parse_announcement(announcement, published_at=published, now=published)
    assert parsed is not None
    assert parsed.expected_rate_pct == Decimal("19")

    assert parse_announcement(article, published_at=published, now=published) is None


def test_extract_volume_units() -> None:
    assert extract_volume_rub("Hardcap: 8 млрд ₽") == Decimal("8000000000.00")
    assert extract_volume_rub("объём выпуска 500 млн рублей") == Decimal("500000000.00")
    assert extract_volume_rub("на сумму 1 000 000 000 ₽") == Decimal("1000000000.00")
    assert extract_volume_rub("без объёма") is None


def test_extract_term_days_and_issuer_name() -> None:
    assert extract_term_days("срок 9 месяцев") == 270
    assert extract_term_days("погашение 365 дней") == 365
    assert extract_term_days("срок не указан") is None
    assert extract_issuer_name("Эмитент: ООО «Ромашка» выпускает ЦФА") == "Ромашка"
    assert extract_issuer_name('ООО "АЛЬФА-ФАКТОРИНГ" выпустило ЦФА') == "АЛЬФА-ФАКТОРИНГ"


def test_detect_ois_slug_prefers_specific_marker() -> None:
    assert detect_ois_slug("сбор заявок на платформе А-Токен") == "atoken"
    assert detect_ois_slug("выпуск на ВТБ Капитал Трейдинг") == "vtbcapital"
    assert detect_ois_slug("ЦФА ХАБ, 12 выпусков") == "cfahub"
    assert detect_ois_slug("новость без площадки") is None


def test_classify_stage_by_book_dates() -> None:
    assert (
        classify_stage(
            book_start_at=datetime(2026, 12, 10, tzinfo=UTC),
            book_end_at=datetime(2026, 12, 20, tzinfo=UTC),
            now=NOW,
        )
        is AnnouncementStage.OPEN_BOOK
    )
    assert (
        classify_stage(
            book_start_at=datetime(2026, 12, 20, tzinfo=UTC),
            book_end_at=datetime(2026, 12, 25, tzinfo=UTC),
            now=NOW,
        )
        is AnnouncementStage.SCHEDULED
    )
    assert (
        classify_stage(
            book_start_at=datetime(2026, 12, 1, tzinfo=UTC),
            book_end_at=datetime(2026, 12, 2, tzinfo=UTC),
            now=NOW,
        )
        is AnnouncementStage.EXPIRED
    )
    assert (
        classify_stage(book_start_at=None, book_end_at=None, now=NOW)
        is AnnouncementStage.EARLY_ANNOUNCEMENT
    )


def test_time_left_days_and_hours() -> None:
    assert time_left(datetime(2026, 12, 16, 15, 0, tzinfo=UTC), now=NOW) == (2, 6)
    assert time_left(datetime(2026, 12, 14, 12, 0, tzinfo=UTC), now=NOW) == (0, 3)
    assert time_left(datetime(2026, 12, 1, tzinfo=UTC), now=NOW) == (0, 0)
    assert time_left(None, now=NOW) == (None, None)

    article = (
        "Доходность. На коротком сроке хозяйство может предложить инвестору премию. "
        "Например, на выпуске под 30% годовых за четыре месяца оно заплатит 10%. "
        "ЦФА хорошо ложатся на схему субсидирования в АПК."
    )

    assert parse_announcement(article, published_at=PUBLISHED, now=NOW) is None


SEGEZHA_TEXT = (
    "ООО «Сегежа Групп» размещает выпуск ЦФА на платформе ЦФА Хаб: ставка 22%, "
    "Размещение: 20.12.2026–25.12.2026, Hardcap: 700 000 000 ₽, "
    "погашение 21.02.2027, только для квалифицированных инвесторов."
)


def test_find_inn_validates_checksum() -> None:
    assert find_inn("ИНН 7707083893, выпуск ЦФА") == "7707083893"
    assert find_inn("ИНН 7707083894 неверный") is None
    assert find_inn("без ИНН") is None


def test_match_issuer_by_inn_name_and_fuzzy() -> None:
    candidates = [
        IssuerCandidate(id=1, inn="7707083893", name="ПАО Сбербанк", short_name="Сбербанк"),
        IssuerCandidate(id=2, inn="7702043149", name="ПАО «Сегежа Групп»", short_name="Сегежа"),
        IssuerCandidate(id=3, inn="9719007379", name='ООО "УК "ТЕРМОЛЭНД"', short_name=None),
    ]
    parsed = parse_announcement(SEGEZHA_TEXT, published_at=NOW, now=NOW)
    assert parsed is not None

    by_inn = match_issuer(
        parsed,
        text="выпуск ООО «Сегежа Групп», ИНН 7707083893",
        candidates=candidates,
    )
    assert by_inn is not None
    assert by_inn.issuer.id == 1
    assert by_inn.confidence == Decimal("1.000")

    by_name = match_issuer(parsed, text=SEGEZHA_TEXT, candidates=candidates)
    assert by_name is not None
    assert by_name.issuer.id == 2
    assert by_name.confidence == Decimal("0.900")

    # «Сегежа» из карточки против «ПАО «Сегежа Групп»» — сравнение по вложенности.
    short = IssuerCandidate(id=2, inn="7702043149", name="Сегежа", short_name=None)
    fuzzy = match_issuer(parsed, text=SEGEZHA_TEXT, candidates=[short])
    assert fuzzy is None or fuzzy.confidence < Decimal("0.900")


def test_match_issue_uses_ois_date_rate_and_maturity() -> None:
    parsed = parse_announcement(SEGEZHA_TEXT, published_at=NOW, now=NOW)
    assert parsed is not None
    issuer = IssuerCandidate(id=2, inn="7702043149", name="ПАО «Сегежа Групп»", short_name="Сегежа")
    issues = [
        IssueCandidate(
            id=7,
            issuer_inn="7702043149",
            issuer_name="ПАО «Сегежа Групп»",
            ois_name="ЦФА Хаб",
            external_id="99627/IssueDecision_Segezha_7",
            placement_date=date(2026, 12, 20),
            coupon_rate=Decimal("22"),
            maturity_date=date(2027, 2, 21),
        ),
        IssueCandidate(
            id=8,
            issuer_inn="7702043149",
            issuer_name="ПАО «Сегежа Групп»",
            ois_name="Атомайз",
            external_id="OTHER",
            placement_date=date(2026, 12, 20),
            coupon_rate=Decimal("22"),
            maturity_date=date(2027, 2, 21),
        ),
    ]

    match = match_issue(parsed, issuer=issuer, candidates=issues)

    assert match is not None
    assert match.issue.id == 7
    assert match.confidence == Decimal("0.950")


def test_match_issue_rejects_distant_dates() -> None:
    parsed = parse_announcement(SEGEZHA_TEXT, published_at=NOW, now=NOW)
    assert parsed is not None
    far_issue = IssueCandidate(
        id=9,
        issuer_inn="7702043149",
        issuer_name="ПАО «Сегежа Групп»",
        ois_name="ЦФА Хаб",
        external_id="FAR",
        placement_date=date(2025, 1, 1),
        coupon_rate=Decimal("12"),
        maturity_date=date(2025, 6, 1),
    )

    assert match_issue(parsed, issuer=None, candidates=[far_issue]) is None


def test_reason_score_sums_points() -> None:
    assert reason_score([{"points": 5}, {"points": "3"}, {"code": "x"}]) == 8
    assert reason_score([]) is None
