"""Извлечённые условия выпуска и юридические оговорки: DTO и валидатор.

Домен **не читает PDF** (никакого `fitz`/`pymupdf`, файлов и БД): слой
``extraction`` передаёт сюда уже извлечённые поля и признаки документа
(число страниц, наличие текстового слоя). Здесь живут только:

* словарь юридических «подводных камней» (:class:`LegalClauseCode`);
* DTO кандидатных параметров выпуска (:class:`ExtractedIssueTerms`) и
  юридического флага (:class:`LegalClauseFlag`);
* детерминированный валидатор :func:`validate_extracted_terms`, который
  проверяет контрольные суммы ИНН/ОГРН, арифметику выпуска, ставку и порядок
  дат и выносит вердикт ``complete`` / ``needs_review`` / ``needs_extraction``.

Все денежные и процентные величины — ``Decimal``; ``float`` запрещён
(см. ADR 0003 и ``.clinerules/01-architecture.md``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum

from domain.inn import InvalidInnError, validate_inn
from domain.money import HUNDRED, ZERO, quantize_money, quantize_percent
from domain.types import CouponType, ExtractionStatus


class LegalClauseCode(StrEnum):
    """Код юридической оговорки, найденной в «Решении о выпуске»."""

    CALL_OPTION = "call_option"
    PUT_OPTION = "put_option"
    COLLATERAL_OR_GUARANTEE = "collateral_or_guarantee"
    DEFAULT_TERMS = "default_terms"


#: Человекочитаемые заголовки оговорок (используются в API и UI).
LEGAL_CLAUSE_TITLES: dict[LegalClauseCode, str] = {
    LegalClauseCode.CALL_OPTION: "Досрочное погашение по инициативе эмитента (call-опцион)",
    LegalClauseCode.PUT_OPTION: "Досрочное погашение по требованию владельца (put-опцион)",
    LegalClauseCode.COLLATERAL_OR_GUARANTEE: "Обеспечение выпуска (залог, поручительство)",
    LegalClauseCode.DEFAULT_TERMS: "Ответственность эмитента при неисполнении обязательств",
}

#: Границы короткой точной цитаты из PDF (символы).
QUOTE_MIN_CHARS = 150
QUOTE_MAX_CHARS = 300


@dataclass(frozen=True, slots=True)
class LegalClauseFlag:
    """Найденная (или явно отсутствующая) юридическая оговорка с цитатой.

    ``detected = False`` — в документе прямо сказано «не предусмотрено» /
    «отсутствует» (это тоже ценная информация: выпуск без call-опциона);
    ``detected = None`` — оговорка в документе не упоминается.
    """

    code: LegalClauseCode
    title: str
    detected: bool | None = None
    quote: str | None = None
    page: int | None = None

    def as_dict(self) -> dict[str, object]:
        """Представление для JSONB ``dfa_issues.legal_terms`` и схемы API."""
        return {
            "code": self.code.value,
            "title": self.title,
            "detected": self.detected,
            "quote": self.quote,
            "page": self.page,
        }


@dataclass(frozen=True, slots=True)
class ExtractionNote:
    """Замечание валидатора: машинный код + человекочитаемый текст."""

    code: str
    message: str

    def as_dict(self) -> dict[str, str]:
        """Представление для JSONB ``dfa_issues.extraction_notes``."""
        return {"code": self.code, "message": self.message}


@dataclass(frozen=True, slots=True)
class ExtractedIssueTerms:
    """Кандидатные параметры выпуска, извлечённые из PDF «Решения о выпуске».

    Любое ``None`` означает «в документе не найдено»: валидатор не подставляет
    придуманные значения, а переводит выпуск в ``needs_extraction``.
    """

    # --- признаки документа ---
    document_pages: int = 0
    document_chars: int = 0
    is_scanned: bool = False
    source_template: str | None = None

    # --- эмитент ---
    issuer_inn: str | None = None
    issuer_ogrn: str | None = None
    issuer_name: str | None = None
    issuer_short_name: str | None = None

    # --- параметры выпуска ---
    nominal: Decimal | None = None
    quantity: int | None = None
    issue_volume: Decimal | None = None
    placement_price_percent: Decimal | None = None
    coupon_type: CouponType | None = None
    coupon_rate: Decimal | None = None
    floater_spread: Decimal | None = None
    payments_per_year: int | None = None
    placement_date: date | None = None
    maturity_date: date | None = None
    payment_dates: tuple[date, ...] = ()
    is_qualified_only: bool | None = None

    # --- юридические оговорки ---
    legal_clauses: tuple[LegalClauseFlag, ...] = ()

    def clause(self, code: LegalClauseCode) -> LegalClauseFlag | None:
        """Найти оговорку по коду."""
        for flag in self.legal_clauses:
            if flag.code is code:
                return flag
        return None

    def detected(self, code: LegalClauseCode) -> bool | None:
        """Значение ``detected`` оговорки (``None`` — не упомянута)."""
        flag = self.clause(code)
        return None if flag is None else flag.detected

    def with_clause(self, flag: LegalClauseFlag) -> ExtractedIssueTerms:
        """Добавить оговорку к набору (DTO неизменяемый)."""
        existing = tuple(item for item in self.legal_clauses if item.code is not flag.code)
        return replace(self, legal_clauses=(*existing, flag))


@dataclass(frozen=True, slots=True)
class ExtractionVerdict:
    """Итог валидации извлечённых условий."""

    status: ExtractionStatus
    notes: tuple[ExtractionNote, ...]
    terms: ExtractedIssueTerms

    @property
    def is_complete(self) -> bool:
        """Параметров достаточно для расчёта денежных потоков."""
        return self.status is ExtractionStatus.COMPLETE

    @property
    def needs_review(self) -> bool:
        """Найдены противоречия — нужна ручная проверка."""
        return self.status is ExtractionStatus.NEEDS_REVIEW

    def notes_as_dicts(self) -> list[dict[str, str]]:
        """Замечания для JSONB ``dfa_issues.extraction_notes``."""
        return [note.as_dict() for note in self.notes]

    def note_codes(self) -> tuple[str, ...]:
        """Машинные коды замечаний (удобно проверять в тестах)."""
        return tuple(note.code for note in self.notes)


#: Допустимое количество ЦФА (защита от нереалистичного мусора 10+ млрд без номинала).
MAX_QUANTITY = 1_000_000_000


def ogrn_checksum_valid(ogrn: str) -> bool:
    """Проверить контрольную сумму ОГРН (13 цифр) или ОГРНИП (15 цифр).

    Алгоритм ФНС: первые ``n-1`` цифр как число mod (n-1), где n — длина;
    остаток 10 приводится к 0 и сравнивается с последней цифрой.
    """
    cleaned = ogrn.strip()
    if not cleaned.isdigit():
        return False
    if len(cleaned) == 13:
        base, control, modulus = cleaned[:12], cleaned[12], 11
    elif len(cleaned) == 15:
        base, control, modulus = cleaned[:14], cleaned[14], 13
    else:
        return False
    remainder = int(base) % modulus % 10
    return remainder == int(control)


def normalize_ogrn(value: str) -> str:
    """Оставить только цифры ОГРН (пробелы и дефисы встречаются в PDF)."""
    return "".join(char for char in value if char.isdigit())


def _missing_required(terms: ExtractedIssueTerms) -> list[ExtractionNote]:
    """Замечания о полях, без которых нельзя построить денежные потоки."""
    notes: list[ExtractionNote] = []
    if terms.nominal is None or terms.nominal <= ZERO:
        notes.append(
            ExtractionNote(
                code="missing_nominal",
                message="Не найден номинал (цена приобретения) одного ЦФА.",
            )
        )
    if terms.placement_date is None:
        notes.append(
            ExtractionNote(code="missing_placement_date", message="Не найдена дата размещения.")
        )
    if terms.maturity_date is None:
        notes.append(
            ExtractionNote(code="missing_maturity_date", message="Не найдена дата погашения.")
        )

    coupon_type = terms.coupon_type
    if coupon_type is CouponType.DISCOUNT:
        price = terms.placement_price_percent
        if price is None or price <= ZERO or price > HUNDRED:
            notes.append(
                ExtractionNote(
                    code="missing_discount_price",
                    message="Дисконтный выпуск: не найдена цена размещения в % от номинала.",
                )
            )
    elif coupon_type in (CouponType.FIXED, CouponType.FLOATER):
        if coupon_type is CouponType.FIXED and terms.coupon_rate is None:
            notes.append(
                ExtractionNote(code="missing_coupon_rate", message="Не найдена ставка купона.")
            )
        if (
            coupon_type is CouponType.FLOATER
            and terms.floater_spread is None
            and terms.coupon_rate is None
        ):
            notes.append(
                ExtractionNote(
                    code="missing_coupon_rate",
                    message="Флоатер: не найдена формула ставки (базовая ставка + спред).",
                )
            )
        if not terms.payment_dates and terms.payments_per_year is None:
            notes.append(
                ExtractionNote(
                    code="missing_schedule",
                    message="Не найден график купонных выплат (даты или периодичность).",
                )
            )
    else:
        notes.append(ExtractionNote(code="missing_coupon_type", message="Не определён тип купона."))
    return notes


def _check_inn(terms: ExtractedIssueTerms, notes: list[ExtractionNote]) -> str | None:
    """Проверить контрольную сумму ИНН эмитента."""
    raw = terms.issuer_inn
    if raw is None:
        return None
    try:
        return validate_inn(raw)
    except InvalidInnError as exc:
        notes.append(
            ExtractionNote(
                code="invalid_inn",
                message=f"ИНН эмитента не прошёл проверку контрольной суммы: {raw} ({exc}).",
            )
        )
        return None


def _check_ogrn(terms: ExtractedIssueTerms, notes: list[ExtractionNote]) -> str | None:
    """Проверить контрольную сумму ОГРН."""
    raw = terms.issuer_ogrn
    if raw is None:
        return None
    ogrn = normalize_ogrn(raw)
    if not ogrn_checksum_valid(ogrn):
        notes.append(
            ExtractionNote(
                code="invalid_ogrn",
                message=f"ОГРН не прошёл проверку контрольной суммы: {raw}.",
            )
        )
        return None
    return ogrn


def _check_volume(
    terms: ExtractedIssueTerms, notes: list[ExtractionNote]
) -> tuple[Decimal | None, Decimal | None]:
    """Сверить ``issue_volume`` с ``quantity × nominal``.

    Объём, который в документе не указан, **досчитывается** как
    ``quantity × nominal`` — это не домысел, а прямое следствие двух
    извлечённых чисел; расхождение с указанным в PDF объёмом — противоречие.
    """
    nominal = quantize_money(terms.nominal) if terms.nominal is not None else None
    volume = quantize_money(terms.issue_volume) if terms.issue_volume is not None else None
    quantity = terms.quantity
    if quantity is not None and nominal is not None:
        expected = quantize_money(nominal * Decimal(quantity))
        if volume is None:
            volume = expected
        elif volume != expected:
            notes.append(
                ExtractionNote(
                    code="volume_mismatch",
                    message=(
                        "Объём выпуска не совпадает с количеством × номиналом: "
                        f"в PDF {volume} ₽, расчёт {expected} ₽."
                    ),
                )
            )
    return nominal, volume


def _check_dates(
    terms: ExtractedIssueTerms, notes: list[ExtractionNote]
) -> tuple[date | None, date | None, tuple[date, ...]]:
    """Проверить порядок дат и попадание купонов внутрь срока обращения."""
    placement = terms.placement_date
    maturity = terms.maturity_date
    payment_dates = tuple(sorted(set(terms.payment_dates)))

    if placement is not None and maturity is not None:
        if maturity <= placement:
            notes.append(
                ExtractionNote(
                    code="dates_order",
                    message=(
                        "Дата погашения не позже даты размещения: "
                        f"{maturity.isoformat()} <= {placement.isoformat()}."
                    ),
                )
            )
            return placement, maturity, ()
        if payment_dates:
            outside = [item for item in payment_dates if item <= placement or item > maturity]
            if outside:
                notes.append(
                    ExtractionNote(
                        code="coupon_dates_out_of_range",
                        message=(
                            "Даты купонных выплат выходят за срок обращения: "
                            + ", ".join(item.isoformat() for item in outside[:5])
                            + (" …" if len(outside) > 5 else "")
                        ),
                    )
                )
                payment_dates = tuple(
                    item for item in payment_dates if placement < item <= maturity
                )
    return placement, maturity, payment_dates


def _check_coupon_rate(terms: ExtractedIssueTerms, notes: list[ExtractionNote]) -> Decimal | None:
    """Проверить адекватность ставки купона (0 < rate <= 100)."""
    rate = terms.coupon_rate
    if rate is None:
        return None
    value = quantize_percent(rate)
    if value <= ZERO or value > HUNDRED:
        notes.append(
            ExtractionNote(
                code="coupon_rate_out_of_range",
                message=f"Ставка купона вне диапазона (0; 100]: {rate}%.",
            )
        )
        return None
    return value


#: Допустимая цена размещения в % от номинала (защита от ошибок единиц вроде 909%).
MAX_PLACEMENT_PRICE_PERCENT = Decimal("200")


def _check_placement_price(terms: ExtractedIssueTerms, notes: list[ExtractionNote]) -> None:
    """Проверить адекватность цены размещения (0 < price <= 200%)."""
    price = terms.placement_price_percent
    if price is None:
        return
    if price <= ZERO or price > MAX_PLACEMENT_PRICE_PERCENT:
        notes.append(
            ExtractionNote(
                code="placement_price_out_of_range",
                message=(
                    f"Цена размещения вне разумного диапазона (0; {MAX_PLACEMENT_PRICE_PERCENT}%]: "
                    f"{price}%."
                ),
            )
        )


#: Коды замечаний, которые означают противоречие в данных (нужна ручная проверка).
CONFLICT_CODES = frozenset(
    {
        "invalid_inn",
        "invalid_ogrn",
        "volume_mismatch",
        "coupon_rate_out_of_range",
        "placement_price_out_of_range",
        "dates_order",
        "coupon_dates_out_of_range",
        "quantity_out_of_range",
    }
)


def validate_extracted_terms(terms: ExtractedIssueTerms) -> ExtractionVerdict:
    """Проверить извлечённые условия и вынести вердикт.

    Порядок проверок:

    1. PDF без текстового слоя (скан) — сразу ``needs_review``: извлекать
       нечего, нужен OCR или ручной ввод;
    2. контрольные суммы ИНН (10/12) и ОГРН (13/15);
    3. арифметика выпуска: ``issue_volume == quantity × nominal`` (Decimal,
       точное сравнение после округления до копеек);
    4. ставка купона ``0 < rate <= 100`` и порядок дат
       (``placement_date <= maturity_date``, купоны внутри срока);
    5. полнота обязательных полей.

    Противоречия (пп. 2–4) дают ``needs_review`` даже при полном наборе полей:
    числа в PDF не сходятся, и автоматически считать доходность нельзя.
    """
    if terms.is_scanned or terms.document_chars == 0:
        note = ExtractionNote(
            code="scanned_document",
            message=(
                "PDF не содержит текстового слоя (скан): параметры выпуска "
                "не извлечены, требуется OCR или ручная проверка."
            ),
        )
        return ExtractionVerdict(status=ExtractionStatus.NEEDS_REVIEW, notes=(note,), terms=terms)

    notes: list[ExtractionNote] = []
    inn = _check_inn(terms, notes)
    ogrn = _check_ogrn(terms, notes)
    nominal, volume = _check_volume(terms, notes)
    rate = _check_coupon_rate(terms, notes)
    _check_placement_price(terms, notes)
    placement, maturity, payment_dates = _check_dates(terms, notes)

    if terms.quantity is not None and not 0 < terms.quantity <= MAX_QUANTITY:
        notes.append(
            ExtractionNote(
                code="quantity_out_of_range",
                message=f"Количество ЦФА вне разумного диапазона: {terms.quantity}.",
            )
        )

    normalized = replace(
        terms,
        issuer_inn=inn,
        issuer_ogrn=ogrn,
        nominal=nominal,
        issue_volume=volume,
        coupon_rate=rate,
        placement_date=placement,
        maturity_date=maturity,
        payment_dates=payment_dates,
    )

    if any(note.code in CONFLICT_CODES for note in notes):
        return ExtractionVerdict(
            status=ExtractionStatus.NEEDS_REVIEW,
            notes=tuple(notes),
            terms=normalized,
        )

    missing = _missing_required(normalized)
    if missing:
        return ExtractionVerdict(
            status=ExtractionStatus.NEEDS_EXTRACTION,
            notes=tuple(notes) + tuple(missing),
            terms=normalized,
        )

    if not notes:
        notes.append(
            ExtractionNote(
                code="terms_complete",
                message="Все обязательные параметры выпуска найдены и согласованы.",
            )
        )
    return ExtractionVerdict(status=ExtractionStatus.COMPLETE, notes=tuple(notes), terms=normalized)


__all__ = [
    "CONFLICT_CODES",
    "LEGAL_CLAUSE_TITLES",
    "MAX_QUANTITY",
    "QUOTE_MAX_CHARS",
    "QUOTE_MIN_CHARS",
    "ExtractedIssueTerms",
    "ExtractionNote",
    "ExtractionVerdict",
    "LegalClauseCode",
    "LegalClauseFlag",
    "normalize_ogrn",
    "ogrn_checksum_valid",
    "validate_extracted_terms",
]
