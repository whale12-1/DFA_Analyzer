"""Живой коннектор ОИС «ЦФА Хаб» (публичный каталог эмиссий).

Площадка публикует каталог эмиссий и подписанные PDF «Решений о выпуске»:

* ``GET https://cfahub.ru/api/Emission`` — массив эмиссий: эмитент, статус,
  срок обращения, ссылки на PDF решения и его подпись (``p7s``);
* документ лежит на ``https://img.cfahub.ru/files/emission/<номер>/<файл>.pdf``
  (часть карточек отдаёт вместо PDF **zip** — такой ответ распаковывается
  `ingestion.archive`, см. `ArchiveDocumentConnector`).

Каталог **не содержит** номинала, ставки, дат размещения/погашения и ИНН —
эти параметры есть только внутри PDF, поэтому выпуски нормализуются со
статусом ``needs_extraction`` (разбор PDF — этап 2В). Числа не выдумываются.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, ClassVar

from ingestion.ois.base import (
    OisCatalog,
    OisParseError,
    RawOisIssue,
    as_dict,
)
from ingestion.ois.documents import ArchiveDocumentConnector

CFAHUB_API_BASE = "https://cfahub.ru"
CFAHUB_SITE_BASE = "https://cfahub.ru"

#: Статусы, при которых эмиссия ещё живёт (закрытые/неудавшиеся не нужны скринеру).
ACTIVE_STATUSES = frozenset({"active", "acception", "upcoming"})
#: Статус площадки → нормализованный статус проекта: ``acception`` — открытый
#: сбор заявок (``lifecycle=upcoming`` скринера видит его как ``open``).
#: ``active``/``closed``/``failed`` остаются как есть: это исторические значения,
#: на которых завязаны фильтры и тесты.
CFAHUB_STATUS_MAP: dict[str, str] = {"acception": "open"}

_CAPTION_DATE_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")


def parse_caption_date(caption: str | None) -> date | None:
    """Вытащить дату из подписи вида «Решение № 38 от 01.12.2026»."""
    if not caption:
        return None
    match = _CAPTION_DATE_RE.search(caption)
    if match is None:
        return None
    day, month, year = (int(group) for group in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def emission_external_id(pdf_url: str) -> str | None:
    """Стабильный идентификатор эмиссии из URL PDF: ``99641/IssueDecision_AFKS_38``."""
    if not pdf_url:
        return None
    path = pdf_url.split("?", 1)[0]
    stem = path.rsplit("/", 1)[-1]
    if not stem:
        return None
    folder = path.rsplit("/", 2)[-2] if path.count("/") >= 2 else ""
    name = stem[:-4] if stem.lower().endswith(".pdf") else stem
    return f"{folder}/{name}" if folder else name


class CfahubConnector(ArchiveDocumentConnector):
    """Каталог эмиссий площадки «ЦФА Хаб» (`cfahub.ru`)."""

    ois_name: ClassVar[str] = "ЦФА Хаб"
    source: ClassVar[str] = "ois_cfahub"
    slug: ClassVar[str] = "cfahub"
    request_pause_seconds: ClassVar[float] = 0.2

    def parse_catalog(self, payload: Any) -> tuple[RawOisIssue, ...]:
        """Разобрать ``/api/Emission`` в отобранные выпуски (сначала свежие)."""
        if not isinstance(payload, list):
            msg = "cfahub: ожидался JSON-массив эмиссий в /api/Emission"
            raise OisParseError(msg)

        issues: list[RawOisIssue] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            status = str(item.get("status") or "")
            if status not in ACTIVE_STATUSES:
                continue
            issue = self._parse_item(item, status=status)
            if issue is not None:
                issues.append(issue)
        issues.sort(key=lambda issue: issue.placement_date or date.min, reverse=True)
        return tuple(issues)

    def _parse_item(self, item: dict[str, Any], *, status: str) -> RawOisIssue | None:
        """Один элемент каталога → DTO сырого выпуска (без числовых параметров)."""
        decision = as_dict(item.get("decision"))
        file_info = as_dict(decision.get("file"))
        pdf_url = str(file_info.get("url") or "").strip() or None
        external_id = emission_external_id(pdf_url or "")
        if external_id is None:
            return None

        caption = str(decision.get("caption") or "").strip()
        issuer = str(item.get("issuer") or "").strip()
        title = f"{issuer}: {caption}" if issuer and caption else (caption or issuer or external_id)

        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=external_id,
            title=title[:512],
            source_url=CFAHUB_SITE_BASE,
            pdf_url=pdf_url,
            issuer_name=issuer or None,
            # Даты размещения в каталоге нет: дата решения — единственная опорная дата.
            placement_date=parse_caption_date(caption),
            status=CFAHUB_STATUS_MAP.get(status, status),
            payload=item,
        )

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать каталог эмиссий (одним запросом, без карточек)."""
        source_url = f"{CFAHUB_API_BASE}/api/Emission"
        payload = await self._get_json(source_url)
        issues = self.parse_catalog(payload)
        selected = issues[:limit] if limit > 0 else issues
        return OisCatalog(source_url=source_url, payload=payload, issues=tuple(selected))
