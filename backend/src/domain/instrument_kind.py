"""Консервативная детерминированная классификация типа инструмента ЦФА.

Модуль **чистый** (никакого I/O): по заголовку, тикеру, имени эмитента, тексту
«Решения о выпуске» и кодам замечаний валидатора определяет недолговые и
нестандартные инструменты, для которых классическая доходность к погашению
(XIRR) не определена или пока не поддерживается доменом.

Принцип **высокой точности (no false positives)**:
- классификатор вызывается только для выпусков, которые **не** стали ``complete``;
- при отсутствии однозначных маркеров возвращается ``None`` — выпуск остаётся
  честным пробелом ``needs_extraction``, а не маскируется под недолговой.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Final

from domain.types import InstrumentKind

_MINETOKEN_RE: Final = re.compile(r"\bMINETOKEN\b|MINETOKEN[_-]", re.IGNORECASE)

_COMMODITY_HYBRID_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"гибридн\w*\s+цифров\w*\s+прав", re.IGNORECASE),
    re.compile(
        r"прав\w*\s+требовани\w*\s+передач\w*\s+"
        r"(?:товар|драгоценн\w*\s+металл|золот|серебр|продукц|слитк|нефтепродукт|зерн|черешн|металл)",
        re.IGNORECASE,
    ),
    re.compile(r"передач\w*\s+товар\w*\s+(?:либо|или)\s+денежн", re.IGNORECASE),
    re.compile(
        r"физическ\w*\s+поставк\w*\s+(?:товар|золот|металл|драгоценн)",
        re.IGNORECASE,
    ),
)

_EQUITY_LIKE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"цифров\w*\s+акци\w*", re.IGNORECASE),
    re.compile(
        r"прав\w*\s+участия\s+в\s+капитал\w*\s+непубличн\w*\s+акционерн",
        re.IGNORECASE,
    ),
    re.compile(r"удостоверяющ\w*\s+прав\w*\s+участия\s+в\s+капитал", re.IGNORECASE),
    re.compile(r"инвестиционн\w*\s+па[ийя]\b|па[ийя]\s+инвестиционн\w*\s+фонд", re.IGNORECASE),
)

_CHARITY_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"благотворительн\w*\s+фонд", re.IGNORECASE),
    re.compile(r"(?:^|\s)бф\s*[«\"']", re.IGNORECASE),
)

_STRUCTURED_PAYOFF_RE: Final = re.compile(
    r"(?:размер|сумма)\s+(?:дополнительн\w*\s+)?(?:дохода|выплаты|денежных\s+средств)\s+"
    r"(?:определяется|зависит|рассчитывается)\s+(?:в\s+зависимости\s+от|исходя\s+из|от)\s+"
    r"(?:значени\w*|курса|цены|котировк\w*|динамик\w*|стоимост\w*)\s+"
    r"(?:базового\s+актива|индекса|акци[йя]|офз|валют|доллар|юан|евро|нефт|золот|биржев)",
    re.IGNORECASE,
)
_STRUCTURED_BASE_ASSET_RE: Final = re.compile(r"базов\w*\s+актив\w*", re.IGNORECASE)
_STRUCTURED_UNDERLYING_RE: Final = re.compile(
    r"индекс\w*\s+мосбирж|imoex|rgbi|курс\w*\s+(?:доллара|юаня|евро|цб\s+рф)|"
    r"цен\w*\s+(?:золота|нефти|акций|офз)",
    re.IGNORECASE,
)
_STRUCTURED_EXPLICIT_RE: Final = re.compile(
    r"структурн\w*\s+(?:доход|цфа|нота|облигац)",
    re.IGNORECASE,
)

_AMORTIZING_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"частичн\w*\s+(?:досрочн\w*\s+)?погашени\w*\s+"
        r"(?:номинальн\w*\s+стоимост|основного\s+долга)",
        re.IGNORECASE,
    ),
    re.compile(
        r"амортизаци\w*\s+(?:номинал|основного\s+долга|выпуска|цфа)",
        re.IGNORECASE,
    ),
    re.compile(r"график\s+(?:частичного\s+)?погашения\s+номинальн", re.IGNORECASE),
)


def classify_instrument_kind(
    *,
    title: str = "",
    external_id: str = "",
    issuer_name: str | None = None,
    text: str = "",
    note_codes: Collection[str] = (),
) -> InstrumentKind | None:
    """Консервативно определить недолговой/нестандартный тип инструмента ЦФА.

    Возвращает ``None``, если в метаданных и тексте нет однозначных маркеров
    недолгового инструмента.
    """
    meta = " ".join(part for part in (external_id, title, issuer_name or "") if part)

    if _MINETOKEN_RE.search(meta) or _MINETOKEN_RE.search(text):
        return InstrumentKind.COMMODITY_HYBRID

    if any(pattern.search(meta) or pattern.search(text) for pattern in _EQUITY_LIKE_PATTERNS):
        return InstrumentKind.EQUITY_LIKE

    if any(pattern.search(meta) or pattern.search(text) for pattern in _COMMODITY_HYBRID_PATTERNS):
        return InstrumentKind.COMMODITY_HYBRID

    if any(pattern.search(meta) for pattern in _CHARITY_PATTERNS):
        return InstrumentKind.CHARITY_OR_NON_DEBT

    if (
        _STRUCTURED_PAYOFF_RE.search(text)
        or _STRUCTURED_EXPLICIT_RE.search(meta)
        or _STRUCTURED_EXPLICIT_RE.search(text)
        or (_STRUCTURED_BASE_ASSET_RE.search(text) and _STRUCTURED_UNDERLYING_RE.search(text))
    ):
        return InstrumentKind.STRUCTURED

    if "missing_schedule" in note_codes and any(
        pattern.search(text) for pattern in _AMORTIZING_PATTERNS
    ):
        return InstrumentKind.AMORTIZING

    return None
