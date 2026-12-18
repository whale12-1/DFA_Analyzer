"""Отчётность и нормативы банков через SOAP Банка России (`CreditOrgInfo.asmx`).

ГИР БО ФНС не хранит бухотчётность кредитных организаций, поэтому для банков
используется официальный веб-сервис ЦБ РФ ``CreditOrgInfo.asmx``:

* сопоставление ИНН → регномер ЦБ РФ из реестра ``FullCoList`` (+ явный
  fallback для Газпромбанка ``7744001497 → 354``, отсутствующего в HTML-таблице);
* формы **123** (собственные средства/капитал, код ``000``) и **135**
  (нормативы достаточности ``Н1.0`` / ``Н1.1`` / ``Н1.2``) — ежемесячно;
* формы **806** (баланс: активы, обязательства, источники собственных средств)
  и **807** (прибыль/убыток за период) — годовой срез на 1 января.

Особенность WSDL Банка России: в операциях ``GetDatesForF101/102/123/135``
опечатка в имени параметра — **``CredprgNumber``** (а не ``CredorgNumber``).
Все денежные суммы в формах публикуются в тысячах рублей и переводятся в
рубли строго через ``Decimal``.
"""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Final

import structlog
from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.time import now_utc
from db.models.bank_metrics import IssuerBankMetrics
from db.models.issuer import Issuer
from domain.issuer_kind import IssuerKind, classify_issuer
from ingestion.http import MarketHttpClient, MarketHttpError

logger = structlog.get_logger(__name__)

CBR_FULL_CO_LIST_URL: Final = "https://www.cbr.ru/banking_sector/credit/FullCoList/"
CBR_CREDIT_ORG_SOAP_URL: Final = "https://www.cbr.ru/CreditInfoWebServ/CreditOrgInfo.asmx"
SOURCE_CBR_BANKS: Final = "cbr_soap"

#: Явный fallback регномеров КО, отсутствующих в `FullCoList` или без ОГРН в `issuers`.
FALLBACK_BANK_REG_NUMBERS: Final[dict[str, int]] = {
    "6163011391": 2225,  # ПАО КБ «Центр-инвест»
    "7706196340": 2546,  # АО АКБ «НОВИКОМБАНК»
    "7725038124": 2312,  # АО «Банк ДОМ.РФ»
    "7728168971": 1326,  # АО «АЛЬФА-БАНК»
    "7730060164": 2272,  # ПАО РОСБАНК
    "7744001497": 354,  # Газпромбанк (АО)
    "7831000027": 436,  # ПАО «Банк «Санкт-Петербург»
}

_THOUSAND: Final = Decimal("1000")
_REGN_RE: Final = re.compile(r"^\d{1,5}$")
_INN_RE: Final = re.compile(r"^\d{10}$")
_OGRN_RE: Final = re.compile(r"^\d{13}$")
_DATE_ISO_RE: Final = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DATE_COMPACT_RE: Final = re.compile(r"^(\d{4})(\d{2})(\d{2})$")


def _local_tag(tag: str) -> str:
    """Убрать XML namespace из имени тега."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_decimal(raw: str | None) -> Decimal | None:
    """Разобрать число из XML ЦБ РФ в ``Decimal`` (без ``float``)."""
    if raw is None:
        return None
    cleaned = raw.strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not cleaned or cleaned in {"-", "—"}:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _parse_rub_from_thousands(raw: str | None) -> Decimal | None:
    """Перевести тысячи рублей из формы ЦБ РФ в рубли (``NUMERIC(20,2)``)."""
    val = _parse_decimal(raw)
    if val is None:
        return None
    return (val * _THOUSAND).quantize(Decimal("0.01"))


def _parse_xml_root(xml_text: str) -> ET.Element | None:
    """Безопасно разобрать XML-ответ ЦБ РФ (официальный государственный SOAP)."""
    try:
        return ET.fromstring(xml_text)  # noqa: S314
    except ET.ParseError:
        return None


def _soap_envelope(action: str, body_xml: str) -> str:
    """Собрать SOAP 1.1 конверт для ``CreditOrgInfo.asmx``."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
        'xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
        f'<soap:Body><{action} xmlns="http://web.cbr.ru/">{body_xml}</{action}>'
        "</soap:Body></soap:Envelope>"
    )


def parse_full_co_list(html: str) -> dict[str, int]:
    """Извлечь отображение ``ИНН/ОГРН → регномер ЦБ РФ`` из страницы ``FullCoList``.

    Живой HTML ``FullCoList`` содержит регномер (1–5 цифр) и 13-значный ОГРН
    (без ИНН); поддержка 10-значного ИНН сохранена на случай смены таблицы.
    """
    soup = BeautifulSoup(html, "lxml")
    mapping: dict[str, int] = {}
    for row in soup.find_all("tr"):
        cells = [cell.get_text(" ", strip=True) for cell in row.find_all("td")]
        if len(cells) < 3:
            continue
        reg_text: str | None = None
        ogrn_text: str | None = None
        inn_text: str | None = None
        # В живой таблице первый столбец — порядковый номер строки, регномер стоит
        # после него (обычно cells[2]); если найден ОГРН — берём ближайший
        # предшествующий короткий номер, а не индекс строки.
        for idx, cell in enumerate(cells):
            cleaned = cell.replace(" ", "")
            if ogrn_text is None and _OGRN_RE.match(cleaned):
                ogrn_text = cleaned
                if idx >= 1:
                    prev = cells[idx - 1].replace(" ", "")
                    if _REGN_RE.match(prev):
                        reg_text = prev
            elif inn_text is None and _INN_RE.match(cleaned):
                inn_text = cleaned
            elif reg_text is None and _REGN_RE.match(cleaned):
                reg_text = cleaned
        if reg_text:
            regn = int(reg_text)
            if ogrn_text:
                mapping[ogrn_text] = regn
            if inn_text:
                mapping[inn_text] = regn
    return mapping


def parse_form_dates(xml_text: str) -> tuple[date, ...]:
    """Извлечь список доступных отчётных дат из ``GetDatesForF123/F135``."""
    root = _parse_xml_root(xml_text)
    if root is None:
        return ()
    dates: set[date] = set()
    for elem in root.iter():
        text = (elem.text or "").strip()
        if not text:
            continue
        match = _DATE_ISO_RE.search(text)
        if match is None:
            continue
        try:
            dates.add(date(int(match.group(1)), int(match.group(2)), int(match.group(3))))
        except ValueError:
            continue
    return tuple(sorted(dates))


def parse_f123_capital(xml_text: str) -> Decimal | None:
    """Капитал (код ``000``) из ``Data123FormFullXML`` в рублях."""
    root = _parse_xml_root(xml_text)
    if root is None:
        return None
    for node in root.iter():
        if _local_tag(node.tag) != "F123":
            continue
        code = ""
        value: str | None = None
        for child in node:
            tag = _local_tag(child.tag)
            if tag == "CODE":
                code = (child.text or "").strip()
            elif tag == "VALUE":
                value = child.text
        if code == "000":
            return _parse_rub_from_thousands(value)
    return None


def parse_f135_ratios(xml_text: str) -> dict[str, Decimal]:
    """Нормативы достаточности капитала ``Н1.0``, ``Н1.1``, ``Н1.2`` из ``Data135FormFullXML``."""
    root = _parse_xml_root(xml_text)
    if root is None:
        return {}
    result: dict[str, Decimal] = {}
    targets = {"Н1.0": "n1_0", "Н1.1": "n1_1", "Н1.2": "n1_2"}
    for node in root.iter():
        if _local_tag(node.tag) != "F135_3":
            continue
        code = ""
        val_text: str | None = None
        for child in node:
            tag = _local_tag(child.tag)
            if tag == "C3":
                code = (child.text or "").strip().upper()
            elif tag == "V3":
                val_text = child.text
        key = targets.get(code)
        if key is None:
            continue
        parsed = _parse_decimal(val_text)
        if parsed is not None:
            result[key] = parsed.quantize(Decimal("0.000001"))
    return result


def parse_f806_balance(xml_text: str) -> dict[str, Decimal]:
    """Ключевые итоги баланса (активы, обязательства, капитал) из ``GetF806Xml``, ₽."""
    root = _parse_xml_root(xml_text)
    if root is None:
        return {}
    out: dict[str, Decimal] = {}
    for node in root.iter():
        if _local_tag(node.tag) != "row":
            continue
        label = (node.attrib.get("LABEL") or "").strip().lower()
        amount = _parse_rub_from_thousands(node.attrib.get("KOL3"))
        if amount is None:
            continue
        if "всего активов" in label:
            out["total_assets_f806"] = amount
        elif "всего обязательств" in label:
            out["total_liabilities_f806"] = amount
        elif "всего источников собственных средств" in label:
            out["equity_f806"] = amount
    return out


def parse_f807_profit(xml_text: str) -> Decimal | None:
    """Прибыль (убыток) за отчётный период из ``GetF807Xml``, ₽."""
    root = _parse_xml_root(xml_text)
    if root is None:
        return None
    for node in root.iter():
        if _local_tag(node.tag) != "row":
            continue
        label = (node.attrib.get("LABEL") or "").strip().lower()
        if label.startswith("прибыль (убыток) за отчетный период") or label.startswith(
            "прибыль (убыток) за отчётный период"
        ):
            return _parse_rub_from_thousands(node.attrib.get("KOL3"))
    return None


@dataclass(frozen=True, slots=True)
class BankMetricsSnapshot:
    """Собранный срез форм ЦБ РФ для одного банка."""

    issuer_inn: str
    reg_number: int
    report_date: date
    capital_f123: Decimal | None = None
    total_assets_f806: Decimal | None = None
    total_liabilities_f806: Decimal | None = None
    equity_f806: Decimal | None = None
    net_profit_f807: Decimal | None = None
    n1_0: Decimal | None = None
    n1_1: Decimal | None = None
    n1_2: Decimal | None = None


@dataclass(frozen=True, slots=True)
class BankSyncReport:
    """Итог синхронизации банковских форм ЦБ РФ."""

    banks_checked: int = 0
    banks_skipped_no_regn: int = 0
    snapshots_stored: int = 0
    errors: tuple[str, ...] = ()

    def as_lines(self) -> list[str]:
        """Компактный отчёт для консоли."""
        lines = [
            f"банки ЦБ РФ: проверено {self.banks_checked}, "
            f"сохранено срезов {self.snapshots_stored}, "
            f"без регномера (НФО/КИБ) {self.banks_skipped_no_regn}, "
            f"ошибок {len(self.errors)}"
        ]
        lines.extend(f"  ! {err}" for err in self.errors)
        return lines


class CbrBanksClient:
    """Клиент ``CreditOrgInfo.asmx`` + справочника ``FullCoList``."""

    def __init__(self, client: MarketHttpClient, *, pause_seconds: float = 0.2) -> None:
        self._client = client
        self._pause_seconds = max(0.0, pause_seconds)

    async def _sleep(self) -> None:
        if self._pause_seconds > 0:
            await asyncio.sleep(self._pause_seconds)

    async def _soap(self, action: str, body_xml: str) -> str:
        await self._sleep()
        return await self._client.post_text(
            CBR_CREDIT_ORG_SOAP_URL,
            content=_soap_envelope(action, body_xml),
            headers={
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": f'"http://web.cbr.ru/{action}"',
            },
        )

    async def fetch_reg_number_map(self) -> dict[str, int]:
        """Загрузить актуальный словарь ``ИНН → регномер ЦБ РФ`` из ``FullCoList``."""
        html = await self._client.get_text(CBR_FULL_CO_LIST_URL)
        mapping = parse_full_co_list(html)
        for inn, regn in FALLBACK_BANK_REG_NUMBERS.items():
            mapping.setdefault(inn, regn)
        return mapping

    async def fetch_bank_snapshot(self, *, inn: str, reg_number: int) -> BankMetricsSnapshot | None:
        """Собрать свежий срез F123/F135 (последний месяц) + F806/F807 (последнее 1 января)."""
        # Внимание: в WSDL ЦБ РФ опечатка имени параметра — CredprgNumber!
        f123_dates_xml = await self._soap(
            "GetDatesForF123", f"<CredprgNumber>{reg_number}</CredprgNumber>"
        )
        f135_dates_xml = await self._soap(
            "GetDatesForF135", f"<CredprgNumber>{reg_number}</CredprgNumber>"
        )
        f123_dates = parse_form_dates(f123_dates_xml)
        f135_dates = parse_form_dates(f135_dates_xml)
        monthly_date = max((*f123_dates, *f135_dates), default=None)
        if monthly_date is None:
            return None

        capital: Decimal | None = None
        if f123_dates:
            f123_xml = await self._soap(
                "Data123FormFullXML",
                f"<CredorgNumber>{reg_number}</CredorgNumber>"
                f"<OnDate>{f123_dates[-1].isoformat()}T00:00:00</OnDate>",
            )
            capital = parse_f123_capital(f123_xml)

        ratios: dict[str, Decimal] = {}
        if f135_dates:
            f135_xml = await self._soap(
                "Data135FormFullXML",
                f"<CredorgNumber>{reg_number}</CredorgNumber>"
                f"<OnDate>{f135_dates[-1].isoformat()}T00:00:00</OnDate>",
            )
            ratios = parse_f135_ratios(f135_xml)

        annual_date = date(monthly_date.year, 1, 1)
        f806_xml = await self._soap(
            "GetF806Xml",
            f"<CredorgNumber>{reg_number}</CredorgNumber>"
            f"<dateTime>{annual_date.isoformat()}T00:00:00</dateTime>",
        )
        balance = parse_f806_balance(f806_xml)
        f807_xml = await self._soap(
            "GetF807Xml",
            f"<CredorgNumber>{reg_number}</CredorgNumber>"
            f"<dateTime>{annual_date.isoformat()}T00:00:00</dateTime><par>1</par>",
        )
        net_profit = parse_f807_profit(f807_xml)

        return BankMetricsSnapshot(
            issuer_inn=inn,
            reg_number=reg_number,
            report_date=monthly_date,
            capital_f123=capital,
            total_assets_f806=balance.get("total_assets_f806"),
            total_liabilities_f806=balance.get("total_liabilities_f806"),
            equity_f806=balance.get("equity_f806"),
            net_profit_f807=net_profit,
            n1_0=ratios.get("n1_0"),
            n1_1=ratios.get("n1_1"),
            n1_2=ratios.get("n1_2"),
        )


async def upsert_bank_metrics(
    session: AsyncSession,
    snapshot: BankMetricsSnapshot,
    *,
    fetched_at: datetime | None = None,
) -> None:
    """Идемпотентно сохранить срез форм ЦБ РФ по ключу ``(issuer_inn, report_date)``."""
    ts = fetched_at or now_utc()
    existing = await session.scalar(
        select(IssuerBankMetrics).where(
            IssuerBankMetrics.issuer_inn == snapshot.issuer_inn,
            IssuerBankMetrics.report_date == snapshot.report_date,
        )
    )
    if existing is None:
        existing = IssuerBankMetrics(
            issuer_inn=snapshot.issuer_inn,
            report_date=snapshot.report_date,
            reg_number=snapshot.reg_number,
        )
        session.add(existing)
    existing.reg_number = snapshot.reg_number
    existing.capital_f123 = snapshot.capital_f123
    existing.total_assets_f806 = snapshot.total_assets_f806
    existing.total_liabilities_f806 = snapshot.total_liabilities_f806
    existing.equity_f806 = snapshot.equity_f806
    existing.net_profit_f807 = snapshot.net_profit_f807
    existing.n1_0 = snapshot.n1_0
    existing.n1_1 = snapshot.n1_1
    existing.n1_2 = snapshot.n1_2
    existing.source = SOURCE_CBR_BANKS
    existing.fetched_at = ts
    await session.flush()


async def sync_bank_financials(
    session: AsyncSession,
    *,
    client: MarketHttpClient,
    pause_seconds: float = 0.2,
    limit: int = 0,
) -> BankSyncReport:
    """Синхронизировать отчётность и нормативы всех живых банков-эмитентов."""
    issuers = list(
        (
            await session.scalars(
                select(Issuer).where(Issuer.is_demo.is_(False)).order_by(Issuer.inn)
            )
        ).all()
    )
    banks = [
        issuer
        for issuer in issuers
        if classify_issuer(inn=issuer.inn, name=issuer.name, short_name=issuer.short_name).kind
        is IssuerKind.BANK
    ]
    if limit > 0:
        banks = banks[:limit]

    cbr = CbrBanksClient(client, pause_seconds=pause_seconds)
    reg_map = await cbr.fetch_reg_number_map()

    stored = 0
    skipped = 0
    errors: list[str] = []
    for bank in banks:
        reg_number = reg_map.get(bank.inn) or (reg_map.get(bank.ogrn) if bank.ogrn else None)
        if reg_number is None:
            # НФО/брокеры вроде Сбербанк КИБ (7710048970) не входят в FullCoList —
            # тихо пропускаем без ошибок.
            logger.info("cbr_bank_no_reg_number", inn=bank.inn, name=bank.short_name or bank.name)
            skipped += 1
            continue
        try:
            snap = await cbr.fetch_bank_snapshot(inn=bank.inn, reg_number=reg_number)
        except (MarketHttpError, ValueError) as exc:
            msg = f"ИНН {bank.inn} (regn={reg_number}): {type(exc).__name__}: {exc}"[:250]
            logger.warning("cbr_bank_sync_failed", inn=bank.inn, reg_number=reg_number, detail=msg)
            errors.append(msg)
            continue
        if snap is None:
            skipped += 1
            continue
        await upsert_bank_metrics(session, snap)
        stored += 1
    logger.info(
        "cbr_banks_sync_finished",
        checked=len(banks),
        stored=stored,
        skipped=skipped,
        errors=len(errors),
    )
    return BankSyncReport(
        banks_checked=len(banks),
        banks_skipped_no_regn=skipped,
        snapshots_stored=stored,
        errors=tuple(errors),
    )


__all__ = [
    "CBR_CREDIT_ORG_SOAP_URL",
    "CBR_FULL_CO_LIST_URL",
    "FALLBACK_BANK_REG_NUMBERS",
    "SOURCE_CBR_BANKS",
    "BankMetricsSnapshot",
    "BankSyncReport",
    "CbrBanksClient",
    "parse_f123_capital",
    "parse_f135_ratios",
    "parse_f806_balance",
    "parse_f807_profit",
    "parse_form_dates",
    "parse_full_co_list",
    "sync_bank_financials",
    "upsert_bank_metrics",
]
