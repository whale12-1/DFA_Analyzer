"""Перечисления предметной области.

Домен — единственный владелец «словаря» значений: слои `db` и `api` импортируют
эти перечисления, но не наоборот.
"""

from __future__ import annotations

from enum import StrEnum


class CouponType(StrEnum):
    """Тип купона: фиксированный, плавающий (флоатер) или дисконтный выпуск."""

    FIXED = "fixed"
    FLOATER = "floater"
    DISCOUNT = "discount"


class FlowType(StrEnum):
    """Тип выплаты по выпуску с точки зрения инвестора."""

    COUPON = "coupon"
    REDEMPTION = "redemption"


class RiskLevel(StrEnum):
    """Уровень риска эмитента/выпуска («светофор»)."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @property
    def severity(self) -> int:
        """Числовой вес для сортировки (больше = рискованнее)."""
        return {"low": 1, "medium": 2, "high": 3}[self.value]


class RiskSeverity(StrEnum):
    """Серьёзность одного фактора риска в объяснимом скоринге.

    ``info`` — нейтральное примечание (не влияет на «светофор», например
    «отчётность в ГИР БО не раскрывается: банк»); ``low`` — подтверждённо
    нормальный показатель; ``medium`` / ``high`` — факторы, повышающие уровень.
    """

    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @property
    def risk_level(self) -> RiskLevel | None:
        """Уровень риска, который этот фактор подтверждает (``info`` → ``None``)."""
        return {
            self.INFO: None,
            self.LOW: RiskLevel.LOW,
            self.MEDIUM: RiskLevel.MEDIUM,
            self.HIGH: RiskLevel.HIGH,
        }[self]


class ValidationStatus(StrEnum):
    """Статус валидации нормализованных данных выпуска."""

    DRAFT = "draft"
    VALIDATED = "validated"
    REQUIRES_REVIEW = "requires_review"
    REJECTED = "rejected"


class ExtractionStatus(StrEnum):
    """Полнота данных выпуска после нормализации из источника.

    ``complete`` — параметров достаточно, чтобы построить график выплат и считать
    доходность; ``needs_extraction`` — часть параметров (ставка, график) есть только
    в PDF «Решения о выпуске»; ``needs_review`` — параметры извлечены, но валидатор
    нашёл противоречия (невалидный ИНН/ОГРН, несходящаяся арифметика, даты,
    PDF-скан без текстового слоя) — нужна ручная проверка; ``failed`` — источник
    отдал противоречивые данные, выпуск сохранён только для диагностики.
    """

    COMPLETE = "complete"
    NEEDS_EXTRACTION = "needs_extraction"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"


class DocumentUnavailableReason(StrEnum):
    """Терминальная причина, по которой текст «Решения о выпуске» недоступен.

    ``NULL`` в ``dfa_issues.document_unavailable_reason`` означает, что документ
    уже скачан либо ещё не проверялся. Непустое значение фиксирует объективную
    причину недоступности (синхронизировано с ``SkipReason`` в ``cfarf_links``),
    чтобы повторные прогоны не тратили HTTP-бюджет, а отчёты и UI не маскировали
    недоступный документ под ошибку парсера.
    """

    EMPTY_URL = "empty_url"
    EXPIRED_ATOMYZE_STREAM = "expired_atomyze_stream"
    CFARF_FLIPBOOK = "cfarf_flipbook"
    UNSUPPORTED_EXTENSION = "unsupported_extension"
    SBER_UNAVAILABLE = "sber_unavailable"
    TOKEON_NO_PDF = "tokeon_no_pdf"
    EMPTY_ARCHIVE = "empty_archive"
    HTML_RESPONSE = "html_response"
    NOT_A_DOCUMENT = "not_a_document"
    HTTP_FORBIDDEN = "http_forbidden"
    SCANNED_DOCUMENT = "scanned_document"
    LEGACY_DOC_FORMAT = "legacy_doc_format"


class InstrumentKind(StrEnum):
    """Тип инструмента ЦФА по экономической природе.

    Отделяет стандартные долговые ЦФА (для которых считаются XIRR и спреды) от
    нестандартных/недолговых бумаг, где доходность к погашению не определена.
    """

    DEBT = "debt"
    STRUCTURED = "structured"
    COMMODITY_HYBRID = "commodity_hybrid"
    EQUITY_LIKE = "equity_like"
    AMORTIZING = "amortizing"
    CHARITY_OR_NON_DEBT = "charity_or_non_debt"


class KeyRateSource(StrEnum):
    """Источник ключевой ставки, применённой к купонам флоатера.

    ``cbr`` — живая ставка ЦБ РФ (`cbr_key_rates`); ``assumed`` — допущение
    выпуска (`dfa_issues.assumed_key_rate`, график из PDF); ``missing`` — ставки
    нет, купоны не пересчитывались (использован сохранённый график как есть).
    """

    CBR = "cbr"
    ASSUMED = "assumed"
    MISSING = "missing"


class MetricsSkipReason(StrEnum):
    """Причина, по которой материализованные метрики выпуска не рассчитаны.

    ``needs_extraction`` / ``needs_review`` / ``failed`` — статус полноты данных
    выпуска; ``incomplete_data`` — не хватает параметров/графика выплат;
    ``calculation_error`` — доменная ошибка расчёта (битая запись не роняет
    пересчёт рынка); ``matured`` — выпуск погашен, рыночные спреды на текущую
    дату не считаются (XIRR остаётся историческим); ``missing_ofz_curve`` — нет
    кривой ОФЗ; ``missing_benchmark`` — нет валидного торгуемого бенчмарка MOEX.
    """

    NEEDS_EXTRACTION = "needs_extraction"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"
    DOCUMENT_UNAVAILABLE = "document_unavailable"
    NON_DEBT_INSTRUMENT = "non_debt_instrument"
    INCOMPLETE_DATA = "incomplete_data"
    CALCULATION_ERROR = "calculation_error"
    MATURED = "matured"
    MISSING_OFZ_CURVE = "missing_ofz_curve"
    MISSING_BENCHMARK = "missing_benchmark"


class LiquidityTier(StrEnum):
    """Уровень ликвидности облигации на Мосбирже."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class PremiumClass(StrEnum):
    """Классификация премии ЦФА к доходности облигации того же эмитента."""

    CRITICAL = "critical_premium"  # >= 800 б.п.
    HIGH = "high_premium"  # 400..799 б.п.
    MODERATE = "moderate_premium"  # 150..399 б.п.
    INLINE = "in_line"  # -50..149 б.п.
    NEGATIVE = "negative_premium"  # < -50 б.п. (ЦФА дешевле облигации)


class RatingQuality(StrEnum):
    """Группа качества кредитного рейтинга на единой шкале.

    АКРА пишет ``AAA(RU)``, Эксперт РА — ``ruAAA``; для скоринга и UI важно не
    написание, а группа: рейтинги ``AAA``..``AA-`` — первоклассный
    инвестиционный, ``A+``..``BBB-`` — инвестиционный среднего уровня,
    ``BB+``..``B-`` — спекулятивный, ``CCC``..``D`` — преддефолтный.
    """

    INVESTMENT_PRIME = "investment_prime"  # AAA..AA-
    INVESTMENT_MID = "investment_mid"  # A+..BBB-
    SPECULATIVE = "speculative"  # BB+..B-
    DISTRESSED = "distressed"  # CCC..D


class AnnouncementSourceKind(StrEnum):
    """Тип публичного источника ранних анонсов размещений ЦФА (этап 6.1)."""

    TELEGRAM = "telegram"
    RSS = "rss"
    WEB = "web"


class AnnouncementStage(StrEnum):
    """Стадия анонса размещения в радаре скорых выпусков.

    ``open_book`` — сбор заявок уже идёт (дата начала в прошлом, окончания — в
    будущем); ``scheduled`` — дата начала сбора объявлена и ещё впереди;
    ``early_announcement`` — ранний анонс без подтверждённых сроков;
    ``confirmed_by_ois`` — анонс сматчился с официальным выпуском ОИС (в
    объединённую выдачу не дублируется, а прикрепляется ссылкой к выпуску);
    ``expired`` — сбор заявок уже закончился.
    """

    OPEN_BOOK = "open_book"
    SCHEDULED = "scheduled"
    EARLY_ANNOUNCEMENT = "early_announcement"
    CONFIRMED_BY_OIS = "confirmed_by_ois"
    EXPIRED = "expired"


class AnnouncementCouponKind(StrEnum):
    """Тип купона, распознанный в тексте анонса.

    Отдельное перечисление, потому что ``unknown`` — валидное состояние
    анонса (в тексте ставка не указана), а ``CouponType`` описывает только
    подтверждённые выпуски и колонку ``dfa_issues.coupon_type``.
    """

    FIXED = "fixed"
    FLOATER = "floater"
    DISCOUNT = "discount"
    UNKNOWN = "unknown"


class SyncStatus(StrEnum):
    """Статус запуска синхронизации с источником (`sync_runs.status`)."""

    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"


class MarketSource(StrEnum):
    """Идентификаторы источников рыночных данных в `sync_runs.source`."""

    CBR = "cbr"
    MOEX = "moex"
    METRICS = "metrics"
    #: Живые коннекторы ОИС (этап 2Б).
    OIS_TOKEON = "ois_tokeon"
    OIS_CFAHUB = "ois_cfahub"
    #: Живые коннекторы ОИС со страницами раскрытия и `.zip`-решениями (этап 3А-2).
    OIS_SPBEXCHANGE = "ois_spbexchange"
    OIS_VTB = "ois_vtb"
    #: Живой коннектор ОИС с открытым JSON-каталогом эмиссий (этап 3А-4).
    OIS_ATOMYZE = "ois_atomyze"
    #: Живые коннекторы ОИС Tier 1 реестра ЦБ РФ со списком PDF/ZIP-решений (этап 3Г-2).
    OIS_URALSIB = "ois_uralsib"
    OIS_VTBCAPITAL = "ois_vtbcapital"
    OIS_LIGHTHOUSE = "ois_lighthouse"
    #: Точечные площадки реестра ЦБ РФ: таблица раскрытия + архив/прямой PDF (этап 3Г-4).
    OIS_MRZ = "ois_mrz"
    OIS_MADRIGAL = "ois_madrigal"
    #: Витрина ЦФА «Сбер (Цифровые активы)» — публичный API dfa.sber.ru (этап 4А).
    OIS_SBER = "ois_sber"
    #: ОИС «А-Токен» (Альфа-Банк) — решения из публичной ленты t.me/cfa_rf (этап 4Б).
    OIS_ATOKEN = "ois_atoken"
    #: ОИС «Газпромбанк» — Next.js SSR каталога решений + `.7z`-архивы (этап 7.2).
    OIS_GAZPROMBANK = "ois_gazprombank"
    #: ОИС «РО «СТАТУС»» — публичный JSON API витрины офферов (этап 7.2).
    OIS_ROSTATUS = "ois_rostatus"
    #: ОИС «Мастерчейн» — HTML-страница раскрытия решений + PDF (этап 7.3).
    OIS_MASTERCHAIN = "ois_masterchain"
    #: ОИС «Еврофинанс Моснарбанк» — HTML-архив решений (PDF/DOCX/DOC, этап 7.3).
    OIS_EFBANK = "ois_efbank"
    #: ОИС «Спутник ЦФА» — публичный JSON витрины (этап 7.3).
    OIS_SPUTNIK = "ois_sputnik"
    #: Агрегатор `цфа.рф` — сверка полноты и добор пробелов (этап 7.3).
    CFARF = "cfarf"
    #: Сопоставление эмитентов ОИС с ИНН из индекса MOEX ISS.
    MOEX_ISSUER_LINK = "moex_issuer_link"
    #: Детерминированный разбор PDF «Решений о выпуске» (этап 2В).
    PDF_EXTRACTION = "pdf_extraction"
    #: Официальная бухотчётность ФНС — ГИР БО (bo.nalog.gov.ru), этап 2Г.
    GIRBO = "girbo"
    #: Отчётность и нормативы кредитных организаций (ЦБ РФ CreditOrgInfo.asmx).
    CBR_BANKS = "cbr_banks"
    #: Арбитражные иски и банкротства эмитентов (Федресурс + Checko API v2).
    ARBITRATION = "arbitration"
    #: Кредитные рейтинги: официальные реестры АКРА и Эксперт РА (этап 3Б-1).
    RATINGS_ACRA = "ratings_acra"
    RATINGS_RAEXPERT = "ratings_raexpert"
