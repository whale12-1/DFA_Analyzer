"""Оркестратор разбора PDF: Raw → экстрактор → валидатор → обогащение БД.

Сервис — единственное место, где извлечённые значения попадают в аналитические
таблицы. Правила «не перезаписывать данные ОИС» и «не выдумывать числа»:

1. поля выпуска, которые уже заполнены каталогом ОИС, **не перезаписываются**;
   перед валидацией извлечённые условия дополняются недостающими значениями
   каталога (:func:`with_catalog_defaults`): вердикт считается по тому набору
   параметров, который реально попадёт в БД;
2. объём и даты, которых нет в PDF, не подставляются (кроме прямых следствий:
   ``quantity × nominal`` и графика, построенного по извлечённым датам);
3. ИНН эмитента принимается только после проверки контрольной суммы и
   создаёт/связывает запись ``issuers`` (``is_demo = False``); ОГРН из PDF
   сохраняется в ``dfa_issues.issuer_ogrn`` и тогда, когда ИНН не найден, —
   по нему ИНН восстанавливается из ГИР БО ФНС (`ingestion.girbo`);
4. юридические оговорки сохраняются с цитатой и номером страницы
   (``dfa_issues.legal_terms``), причины вердикта — в ``extraction_notes``;
5. график выплат строится только для ``complete`` и только если он пуст.

Сервис идемпотентен: повторный прогон пересчитывает те же значения и не
создаёт дублей ни в ``issuers``, ни в ``cashflows``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Final

import structlog
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage, StorageError
from core.time import now_utc
from db.models.cashflow import CashFlowRecord
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.raw import RawDocument
from domain.cashflow import CashFlow, CashFlowError
from domain.extraction import (
    ExtractedIssueTerms,
    ExtractionNote,
    ExtractionVerdict,
    LegalClauseCode,
    validate_extracted_terms,
)
from domain.instrument_kind import classify_instrument_kind
from domain.money import HUNDRED, ZERO
from domain.schedule import (
    ScheduleError,
    build_coupon_schedule,
    build_coupon_schedule_from_dates,
    build_discount_schedule,
    floater_rate_percent,
)
from domain.types import (
    CouponType,
    DocumentUnavailableReason,
    ExtractionStatus,
    InstrumentKind,
    ValidationStatus,
)
from extraction.base import BasePdfExtractor
from extraction.deterministic import DeterministicPdfExtractor
from extraction.office import (
    DOC_CONTENT_TYPE,
    DOCX_CONTENT_TYPE,
    OfficeDocumentError,
    read_docx,
    read_legacy_doc,
)
from extraction.reader import PdfDocument, PdfReader, PdfReaderError

logger = structlog.get_logger(__name__)

#: Ошибки домена, которые не должны ронять разбор остальных документов.
SCHEDULE_ERRORS = (ScheduleError, CashFlowError)
#: Версия детерминированного экстрактора: при обновлении правил парсера
#: инкремент версии автоматически включает переразбор ``needs_extraction`` и
#: ``needs_review`` даже при неизменном ``sha256`` документа.
EXTRACTOR_VERSION: Final[str] = "4"
#: Статусы, которые автоматически переразбираются при новом документе или
#: новой версии экстрактора (``complete`` без ``force`` не трогаем).
REPARSEABLE_STATUSES: Final[tuple[ExtractionStatus, ...]] = (
    ExtractionStatus.NEEDS_EXTRACTION,
    ExtractionStatus.NEEDS_REVIEW,
)


@dataclass
class ExtractionReport:
    """Счётчики прогона разбора PDF (для CLI и `sync_runs`)."""

    issues_total: int = 0
    processed: int = 0
    complete: int = 0
    needs_review: int = 0
    needs_extraction: int = 0
    failed: int = 0
    cashflows_written: int = 0
    issuers_created: int = 0
    issuers_linked: int = 0

    @property
    def ready_issues(self) -> int:
        """Сколько выпусков после прогона пригодны для расчёта доходности."""
        return self.complete

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        return [
            (
                f"выпусков с PDF: {self.issues_total}, обработано {self.processed} "
                f"(complete {self.complete}, needs_review {self.needs_review}, "
                f"needs_extraction {self.needs_extraction})"
            ),
            f"ошибок чтения документа: {self.failed}",
            f"эмитенты: новых {self.issuers_created}, связано по ИНН {self.issuers_linked}",
            f"выплат записано (новые графики): {self.cashflows_written}",
        ]


@dataclass(frozen=True, slots=True)
class IssueExtractionOutcome:
    """Результат разбора одного выпуска."""

    issue_id: int
    status: ExtractionStatus
    notes: tuple[ExtractionNote, ...]
    terms: ExtractedIssueTerms
    cashflows_written: int = 0
    issuer_created: bool = False
    issuer_linked: bool = False
    document_failed: bool = False


__all__ = [
    "EXTRACTOR_VERSION",
    "REPARSEABLE_STATUSES",
    "ExtractionReport",
    "IssueExtractionOutcome",
    "build_schedule_from_terms",
    "documents_to_extract_count",
    "extract_issue_document",
    "extract_pending_documents",
    "read_document",
    "with_catalog_defaults",
]


def read_document(
    data: bytes,
    *,
    content_type: str | None,
    reader: PdfReader | None = None,
) -> PdfDocument | None:
    """Прочитать сохранённый документ выпуска по его ``content_type``.

    PDF разбирается PyMuPDF (:class:`extraction.reader.PdfReader`), DOCX —
    stdlib-экстрактором (:func:`extraction.office.read_docx`), legacy DOC —
    best-effort (:func:`extraction.office.read_legacy_doc`), ``text/plain`` —
    текст решения из HTML5-флипбука ``цфа.рф/reshenie/``. Возвращает
    ``None`` только для legacy ``.doc``, из которого осмысленный текст не
    восстановился: вызывающий код помечает выпуск ``needs_review``.

    :raises PdfReaderError: PDF повреждён или не является PDF.
    :raises OfficeDocumentError: DOCX повреждён/не является DOCX.
    """
    kind = (content_type or "").strip().lower()
    if kind == DOCX_CONTENT_TYPE:
        return read_docx(data)
    if kind == DOC_CONTENT_TYPE:
        return read_legacy_doc(data)
    if kind.startswith("text/plain"):
        text = data.decode("utf-8", errors="replace").strip()
        return PdfDocument.from_text_pages(
            [text],
            metadata={"source_format": "flipbook_text"},
        )
    return (reader or PdfReader()).read(data)


def build_schedule_from_terms(
    terms: ExtractedIssueTerms,
    *,
    assumed_key_rate_percent: Decimal,
) -> tuple[CashFlow, ...]:
    """Построить график выплат по извлечённым условиям (чистая функция).

    Поддерживаются те же конвенции, что и у нормализатора ОИС:
    ``fixed``/``floater`` — купоны по фактическим дням периода (ACT/365) плюс
    погашение в последнюю дату; ``discount`` — единственное погашение.
    Для флоатера ставка на момент построения = ключевая ставка-ориентир + спред;
    при пересчёте метрик купоны пересчитываются по живой ставке ЦБ.
    """
    nominal = terms.nominal
    placement = terms.placement_date
    maturity = terms.maturity_date
    if nominal is None or nominal <= ZERO or placement is None or maturity is None:
        return ()
    if terms.coupon_type is CouponType.DISCOUNT:
        return build_discount_schedule(
            nominal=nominal, placement_date=placement, maturity_date=maturity
        )
    if terms.coupon_type is None:
        return ()

    annual_rate = terms.coupon_rate
    if terms.coupon_type is CouponType.FLOATER:
        if terms.floater_spread is None:
            return ()
        annual_rate = floater_rate_percent(
            key_rate_percent=assumed_key_rate_percent,
            spread_percent=terms.floater_spread,
        )
    if annual_rate is None:
        return ()
    if terms.payment_dates:
        return build_coupon_schedule_from_dates(
            nominal=nominal,
            annual_rate_percent=annual_rate,
            acquisition_date=placement,
            payment_dates=terms.payment_dates,
        )
    if terms.payments_per_year is not None:
        return build_coupon_schedule(
            nominal=nominal,
            annual_rate_percent=annual_rate,
            placement_date=placement,
            maturity_date=maturity,
            payments_per_year=terms.payments_per_year,
        )
    return ()


def _set_if_empty(issue: DfaIssue, field_name: str, value: object) -> bool:
    """Заполнить поле выпуска, только если оно пустое (данные ОИС важнее)."""
    if value is None:
        return False
    current = getattr(issue, field_name)
    if current is None:
        setattr(issue, field_name, value)
        return True
    return False


def with_catalog_defaults(terms: ExtractedIssueTerms, issue: DfaIssue) -> ExtractedIssueTerms:
    """Дополнить извлечённые условия значениями каталога ОИС перед валидацией.

    Каталог ОИС — первичный источник (правило 1 в докстринге модуля), и часть
    полей в PDF не публикуется вовсе: у ВТБ в решении о выпуске нет даты
    начала размещения, у части площадок — типа купона. Валидатор должен
    оценивать **тот набор параметров, который попадёт в БД**, иначе выпуск
    навсегда останется ``needs_extraction`` с «не найдена дата размещения»,
    хотя дата есть в каталоге.

    Значения каталога не перекрывают найденные в PDF: приоритет у PDF-значения
    (его проверил валидатор контрольных сумм и арифметики). Объём выпуска сюда
    не входит: это не входной параметр графика, а результат проверки
    «количество × номинал», и подмешивать его в проверку нельзя — у ОИС он
    считается по фактически размещённому объёму.
    """
    return replace(
        terms,
        issuer_inn=terms.issuer_inn or issue.issuer_inn,
        issuer_ogrn=terms.issuer_ogrn or issue.issuer_ogrn,
        nominal=terms.nominal if terms.nominal is not None else issue.nominal,
        coupon_type=terms.coupon_type if terms.coupon_type is not None else issue.coupon_type,
        coupon_rate=terms.coupon_rate if terms.coupon_rate is not None else issue.coupon_rate,
        floater_spread=(
            terms.floater_spread if terms.floater_spread is not None else issue.floater_spread
        ),
        placement_price_percent=(
            terms.placement_price_percent
            if terms.placement_price_percent is not None
            else issue.placement_price_percent
        ),
        placement_date=terms.placement_date or issue.placement_date,
        maturity_date=terms.maturity_date or issue.maturity_date,
    )


async def _sync_cashflows(session: AsyncSession, issue: DfaIssue, flows: Sequence[CashFlow]) -> int:
    """Записать график выплат, не создавая дублей по естественному ключу.

    :returns: сколько строк добавлено (обновления сумм не считаются новыми).
    """
    existing_rows = list(
        await session.scalars(select(CashFlowRecord).where(CashFlowRecord.issue_id == issue.id))
    )
    existing = {(row.payment_date, row.flow_type): row for row in existing_rows}
    written = 0
    for flow in flows:
        row = existing.get((flow.payment_date, flow.flow_type))
        if row is None:
            session.add(
                CashFlowRecord(
                    issue_id=issue.id,
                    payment_date=flow.payment_date,
                    amount=flow.amount,
                    flow_type=flow.flow_type,
                )
            )
            written += 1
        elif row.amount != flow.amount:
            row.amount = flow.amount
    await session.flush()
    if written:
        # Коллекция `issue.cashflows` могла быть прочитана до записи графика —
        # сбрасываем её, чтобы последующие запросы (метрики, карточка) видели
        # актуальный график выплат.
        session.expire(issue, ["cashflows"])
    return written


def _merge_issuer_requisites(issuer: Issuer, terms: ExtractedIssueTerms) -> None:
    """Дополнить карточку эмитента реквизитами из PDF, не затирая заполненные поля."""
    if not issuer.ogrn and terms.issuer_ogrn:
        issuer.ogrn = terms.issuer_ogrn
    if not issuer.short_name and terms.issuer_short_name:
        issuer.short_name = terms.issuer_short_name[:256]
    if not issuer.name and terms.issuer_name:
        issuer.name = terms.issuer_name[:512]


async def _link_issuer(
    session: AsyncSession, issue: DfaIssue, terms: ExtractedIssueTerms
) -> tuple[bool, bool]:
    """Связать эмитента по ИНН из PDF (найти существующего или создать).

    ОГРН и наименование из документа дописываются и в уже связанного эмитента:
    ОГРН нужен, чтобы восстановить ИНН выпусков без него через ГИР БО ФНС
    (`ingestion.girbo`).

    :returns: ``(created, linked)`` — создан ли новый эмитент и появилась ли связь.
    """
    if issue.issuer_inn is not None:
        issuer = await session.scalar(select(Issuer).where(Issuer.inn == issue.issuer_inn))
        if issuer is not None:
            _merge_issuer_requisites(issuer, terms)
        return False, False

    inn = terms.issuer_inn
    if inn is None:
        return False, False
    issuer = await session.scalar(select(Issuer).where(Issuer.inn == inn))
    created = False
    if issuer is None:
        name = terms.issuer_name or terms.issuer_short_name or issue.issuer_name or inn
        issuer = Issuer(
            inn=inn,
            name=name[:512],
            short_name=(terms.issuer_short_name or None),
            ogrn=terms.issuer_ogrn,
            is_demo=False,
        )
        session.add(issuer)
        await session.flush()
        created = True
    else:
        _merge_issuer_requisites(issuer, terms)
    issue.issuer_inn = inn
    if not issue.issuer_name:
        issue.issuer_name = issuer.short_name or issuer.name
    return created, True


def _merge_legal_clauses(issue: DfaIssue, verdict: ExtractionVerdict) -> list[ExtractionNote]:
    """Сохранить оговорки и флаги, не затирая данные каталога ОИС."""
    terms = verdict.terms
    notes: list[ExtractionNote] = []
    issue.legal_terms = [flag.as_dict() for flag in terms.legal_clauses]
    issue.has_put_option = terms.detected(LegalClauseCode.PUT_OPTION)
    issue.has_collateral = terms.detected(LegalClauseCode.COLLATERAL_OR_GUARANTEE)

    call_detected = terms.detected(LegalClauseCode.CALL_OPTION)
    if call_detected is True:
        issue.has_call_option = True
    elif call_detected is False and issue.has_call_option:
        notes.append(
            ExtractionNote(
                code="call_option_conflict",
                message=(
                    "Каталог ОИС сообщает о досрочном выкупе, а в PDF указано "
                    "«не предусмотрено»: оставлен признак из каталога."
                ),
            )
        )
    return notes


async def extract_issue_document(
    session: AsyncSession,
    storage: FileStorage,
    *,
    issue: DfaIssue,
    assumed_key_rate_percent: Decimal,
    reader: PdfReader | None = None,
    extractor: BasePdfExtractor | None = None,
    extractor_version: str = EXTRACTOR_VERSION,
) -> IssueExtractionOutcome:
    """Разобрать PDF одного выпуска, провалидировать и обогатить запись.

    Документ читается из ``FileStorage`` по ``dfa_issues.document_raw_id``.
    Если файла нет или произошла I/O-ошибка чтения (``StorageError``), выпуск
    помечается ``needs_review``, но штамп ``extracted_document_sha256`` /
    ``extractor_version`` **не проставляется**, чтобы выпуск не зависал и
    попал на повторную попытку. При детерминированном исходе (разбор, скан,
    битый бинарник или legacy ``.doc``) штамп фиксируется.
    """
    pdf_reader = reader or PdfReader()
    pdf_extractor = extractor or DeterministicPdfExtractor()
    document: RawDocument | None = None
    if issue.document_raw_id is not None:
        document = await session.scalar(
            select(RawDocument).where(RawDocument.id == issue.document_raw_id)
        )

    if document is None:
        return await _fail_issue(
            session,
            issue,
            code="document_missing",
            message="PDF «Решение о выпуске» не найден в контуре Raw.",
        )

    try:
        data = await storage.read(document.storage_path)
    except StorageError as exc:
        logger.warning(
            "pdf_extraction_storage_failed",
            issue_id=issue.id,
            storage_path=document.storage_path,
            error=type(exc).__name__,
        )
        return await _fail_issue(
            session,
            issue,
            code="document_unreadable",
            message=f"Документ не удалось прочитать: {type(exc).__name__}: {exc}",
        )

    try:
        pdf = read_document(data, content_type=document.content_type, reader=pdf_reader)
    except (PdfReaderError, OfficeDocumentError) as exc:
        logger.warning(
            "pdf_extraction_document_failed",
            issue_id=issue.id,
            storage_path=document.storage_path,
            error=type(exc).__name__,
        )
        return await _fail_issue(
            session,
            issue,
            code="document_unreadable",
            message=f"Документ не удалось прочитать: {type(exc).__name__}: {exc}",
            document_sha256=document.sha256,
            extractor_version=extractor_version,
        )
    if pdf is None:
        logger.warning(
            "pdf_extraction_legacy_doc_unsupported",
            issue_id=issue.id,
            storage_path=document.storage_path,
        )
        return await _fail_issue(
            session,
            issue,
            code="document_format_unsupported",
            message=(
                "Legacy .doc не удалось разобрать чисто: метаданные сохранены, "
                "параметры выпуска требуют ручной проверки."
            ),
            document_sha256=document.sha256,
            extractor_version=extractor_version,
            unavailable_reason=DocumentUnavailableReason.LEGACY_DOC_FORMAT,
        )

    terms = pdf_extractor.extract(pdf, ois_name=issue.ois_name)
    terms = with_catalog_defaults(terms, issue)
    verdict = validate_extracted_terms(terms)
    logger.info(
        "pdf_extraction_issue",
        issue_id=issue.id,
        ois_name=issue.ois_name,
        external_id=issue.external_id,
        template=terms.source_template,
        status=verdict.status.value,
        pages=terms.document_pages,
        clauses=[flag.code.value for flag in terms.legal_clauses],
    )
    return await _apply_verdict(
        session,
        issue,
        verdict,
        assumed_key_rate_percent=assumed_key_rate_percent,
        document_sha256=document.sha256,
        extractor_version=extractor_version,
        document_text="\n".join(page.text for page in pdf.pages),
    )


async def _fail_issue(
    session: AsyncSession,
    issue: DfaIssue,
    *,
    code: str,
    message: str,
    document_sha256: str | None = None,
    extractor_version: str | None = None,
    unavailable_reason: DocumentUnavailableReason | None = None,
) -> IssueExtractionOutcome:
    """Пометить выпуск как требующий ручной проверки (документ недоступен/неподдерживаем).

    Штамп ``document_sha256`` / ``extractor_version`` записывается только при
    детерминированном отказе по содержимому файла; при I/O-ошибке чтения
    аргументы остаются ``None``, и штамп не фиксируется.
    """
    note = ExtractionNote(code=code, message=message)
    issue.extraction_status = ExtractionStatus.NEEDS_REVIEW
    issue.validation_status = ValidationStatus.REQUIRES_REVIEW
    issue.extraction_notes = [note.as_dict()]
    issue.extracted_at = now_utc()
    if unavailable_reason is not None:
        issue.document_unavailable_reason = unavailable_reason
    if document_sha256 is not None and extractor_version is not None:
        issue.extracted_document_sha256 = document_sha256
        issue.extractor_version = extractor_version
    await session.flush()
    return IssueExtractionOutcome(
        issue_id=issue.id,
        status=ExtractionStatus.NEEDS_REVIEW,
        notes=(note,),
        terms=ExtractedIssueTerms(),
        document_failed=True,
    )


async def _apply_verdict(
    session: AsyncSession,
    issue: DfaIssue,
    verdict: ExtractionVerdict,
    *,
    assumed_key_rate_percent: Decimal,
    document_sha256: str,
    extractor_version: str,
    document_text: str = "",
) -> IssueExtractionOutcome:
    """Записать результат разбора в выпуск (аккуратное слияние с данными ОИС)."""
    terms = verdict.terms
    notes = list(verdict.notes)
    created, linked = await _link_issuer(session, issue, terms)
    notes.extend(_merge_legal_clauses(issue, verdict))
    # ОГРН и наименование храним даже без ИНН: по ОГРН ГИР БО ФНС находит
    # организацию и ИНН, а карточка выпуска показывает имя эмитента.
    _set_if_empty(issue, "issuer_ogrn", terms.issuer_ogrn)
    _set_if_empty(issue, "issuer_name", terms.issuer_name or terms.issuer_short_name)

    # Параметры выпуска: заполняем только пустые поля — каталог ОИС приоритетнее.
    _set_if_empty(issue, "nominal", terms.nominal)
    _set_if_empty(issue, "issue_volume", terms.issue_volume)
    _set_if_empty(issue, "coupon_type", terms.coupon_type)
    _set_if_empty(issue, "coupon_rate", terms.coupon_rate)
    _set_if_empty(issue, "floater_spread", terms.floater_spread)
    _set_if_empty(issue, "placement_date", terms.placement_date)
    _set_if_empty(issue, "maturity_date", terms.maturity_date)
    if terms.placement_price_percent is not None and issue.placement_price_percent in (None, ZERO):
        issue.placement_price_percent = HUNDRED
    if terms.is_qualified_only and not issue.is_qualified_only:
        issue.is_qualified_only = True
        notes.append(
            ExtractionNote(
                code="qualified_only_upgraded",
                message="По тексту решения выпуск доступен только квалифицированным инвесторам.",
            )
        )

    issue.extraction_status = verdict.status
    issue.validation_status = (
        ValidationStatus.VALIDATED
        if verdict.status is ExtractionStatus.COMPLETE
        else ValidationStatus.REQUIRES_REVIEW
    )
    issue.extracted_at = now_utc()
    issue.extracted_document_sha256 = document_sha256
    issue.extractor_version = extractor_version

    written = 0
    has_cashflows = bool(
        await session.scalar(
            select(func.count())
            .select_from(CashFlowRecord)
            .where(CashFlowRecord.issue_id == issue.id)
        )
    )
    if verdict.status is ExtractionStatus.COMPLETE and not has_cashflows:
        try:
            flows = build_schedule_from_terms(
                terms, assumed_key_rate_percent=assumed_key_rate_percent
            )
        except SCHEDULE_ERRORS as exc:
            logger.warning(
                "pdf_extraction_schedule_failed",
                issue_id=issue.id,
                error=type(exc).__name__,
                detail=str(exc),
            )
            flows = ()
            notes.append(
                ExtractionNote(
                    code="schedule_failed",
                    message=f"График выплат не построен: {type(exc).__name__}: {exc}",
                )
            )
        if flows:
            written = await _sync_cashflows(session, issue, flows)
        else:
            notes.append(
                ExtractionNote(
                    code="missing_schedule",
                    message="Параметры полные, но график выплат не построен.",
                )
            )
            issue.extraction_status = ExtractionStatus.NEEDS_EXTRACTION
            issue.validation_status = ValidationStatus.REQUIRES_REVIEW

    note_codes = {note.code for note in notes}
    if issue.extraction_status is ExtractionStatus.COMPLETE:
        issue.instrument_kind = InstrumentKind.DEBT
        issue.document_unavailable_reason = None
    elif terms.is_scanned or "scanned_document" in note_codes:
        issue.document_unavailable_reason = DocumentUnavailableReason.SCANNED_DOCUMENT
    else:
        issue.document_unavailable_reason = None
        issue.instrument_kind = classify_instrument_kind(
            title=issue.title,
            external_id=issue.external_id,
            issuer_name=issue.issuer_name,
            text=document_text,
            note_codes=note_codes,
        )

    issue.extraction_notes = [note.as_dict() for note in notes]
    await session.flush()

    return IssueExtractionOutcome(
        issue_id=issue.id,
        status=issue.extraction_status,
        notes=tuple(notes),
        terms=terms,
        cashflows_written=written,
        issuer_created=created,
        issuer_linked=linked,
    )


def _pending_extraction_filter(
    *,
    extractor_version: str = EXTRACTOR_VERSION,
) -> ColumnElement[bool]:
    """SQL-предикат для отбора выпусков на разбор без ``force``.

    Выпуск попадает в выборку, если:
    1. он ни разу не разбирался (``extracted_at IS NULL``);
    2. либо его статус ``needs_extraction`` / ``needs_review``, и при этом
       штамп ``(extracted_document_sha256, extractor_version)`` пуст либо
       отличается от актуального ``raw_documents.sha256`` / версии экстрактора.
    """
    stale_stamp = or_(
        DfaIssue.extracted_document_sha256.is_(None),
        DfaIssue.extracted_document_sha256 != RawDocument.sha256,
        DfaIssue.extractor_version.is_(None),
        DfaIssue.extractor_version != extractor_version,
    )
    return or_(
        DfaIssue.extracted_at.is_(None),
        and_(
            DfaIssue.extraction_status.in_(REPARSEABLE_STATUSES),
            stale_stamp,
        ),
    )


async def extract_pending_documents(
    session: AsyncSession,
    storage: FileStorage,
    *,
    assumed_key_rate_percent: Decimal,
    limit: int = 0,
    force: bool = False,
    ois_names: Sequence[str] | None = None,
    statuses: Sequence[ExtractionStatus] | None = None,
    reader: PdfReader | None = None,
    extractor: BasePdfExtractor | None = None,
    extractor_version: str = EXTRACTOR_VERSION,
) -> ExtractionReport:
    """Разобрать PDF/DOCX всех выпусков, которым это нужно, и обогатить БД.

    :param limit: максимум выпусков за прогон (``0`` — без ограничения).
    :param force: разбирать все выпуски с документом вне зависимости от
        ``extracted_document_sha256`` и ``extractor_version`` (полезно после
        правки правил в Фазе 2).
    :param ois_names: ограничить прогон конкретными ОИС (``--source`` в CLI).
    :param statuses: ограничить прогон конкретными статусами извлечения
        (например ``(ExtractionStatus.NEEDS_REVIEW,)`` для точечного переразбора).
    :param extractor_version: версия экстрактора для штампа и отбора устаревших.
    """
    statement = (
        select(DfaIssue)
        .join(RawDocument, DfaIssue.document_raw_id == RawDocument.id)
        .where(DfaIssue.document_raw_id.is_not(None))
    )
    if ois_names:
        statement = statement.where(DfaIssue.ois_name.in_(tuple(ois_names)))
    if statuses:
        statement = statement.where(DfaIssue.extraction_status.in_(tuple(statuses)))
    if not force:
        statement = statement.where(_pending_extraction_filter(extractor_version=extractor_version))
    statement = statement.order_by(DfaIssue.id)
    if limit > 0:
        statement = statement.limit(limit)

    issues = list((await session.scalars(statement)).unique().all())
    report = ExtractionReport(issues_total=len(issues))
    for issue in issues:
        outcome = await extract_issue_document(
            session,
            storage,
            issue=issue,
            assumed_key_rate_percent=assumed_key_rate_percent,
            reader=reader,
            extractor=extractor,
            extractor_version=extractor_version,
        )
        report.processed += 1
        report.cashflows_written += outcome.cashflows_written
        report.issuers_created += int(outcome.issuer_created)
        report.issuers_linked += int(outcome.issuer_linked)
        if outcome.document_failed:
            report.failed += 1
        if outcome.status is ExtractionStatus.COMPLETE:
            report.complete += 1
        elif outcome.status is ExtractionStatus.NEEDS_REVIEW:
            report.needs_review += 1
        else:
            report.needs_extraction += 1

    logger.info(
        "pdf_extraction_finished",
        issues=report.issues_total,
        processed=report.processed,
        complete=report.complete,
        needs_review=report.needs_review,
        needs_extraction=report.needs_extraction,
        failed=report.failed,
        cashflows=report.cashflows_written,
        issuers_created=report.issuers_created,
    )
    return report


async def documents_to_extract_count(
    session: AsyncSession,
    *,
    extractor_version: str = EXTRACTOR_VERSION,
) -> int:
    """Сколько выпусков с документом ещё ждут разбора (для CLI и статуса)."""
    statement = (
        select(func.count(DfaIssue.id))
        .select_from(DfaIssue)
        .join(RawDocument, DfaIssue.document_raw_id == RawDocument.id)
        .where(DfaIssue.document_raw_id.is_not(None))
        .where(_pending_extraction_filter(extractor_version=extractor_version))
    )
    return int(await session.scalar(statement) or 0)
