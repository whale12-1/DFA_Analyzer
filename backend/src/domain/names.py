"""Сопоставление наименований юридических лиц (чистые функции, без I/O).

Зачем: у коннекторов ОИС часто нет ИНН (он спрятан в PDF «Решения о выпуске»),
но есть полное и краткое наименование эмитента. ИНН можно получить из
официального индекса MOEX ISS — но только если наименование из ОИС и
наименование эмитента из ISS действительно обозначают одно юридическое лицо.

Правила намеренно консервативные: лучше не связать эмитента, чем связать
чужой ИНН (ложная связь испортит спред и риск-скоринг).
"""

from __future__ import annotations

import re

#: Организационно-правовые формы и служебные слова: не различают юрлица.
#: Внимание: слова «корпорация», «компания», «группа» здесь НЕ перечислены —
#: они часто входят в само наименование («Государственная транспортная
#: лизинговая компания») и участвуют в раскрытии сокращений (ГТЛК).
LEGAL_FORM_TOKENS = frozenset(
    {
        "пао",
        "ао",
        "оао",
        "зао",
        "ооо",
        "одо",
        "ип",
        "публичное",
        "непубличное",
        "акционерное",
        "общество",
        "открытое",
        "закрытое",
        "inc",
        "ltd",
        "llc",
    }
)


_NON_WORD = re.compile(r"[^\w]+", flags=re.UNICODE)


def normalize_company_name(value: str) -> str:
    """Привести наименование к сравнимому виду: нижний регистр, без ОПФ и пунктуации."""
    text = value.casefold().replace("ё", "е")
    text = _NON_WORD.sub(" ", text)
    tokens = [token for token in text.split() if token and token not in LEGAL_FORM_TOKENS]
    return " ".join(tokens)


def _initials(words: list[str]) -> str:
    """Инициалы слов: ["акционерный", "банк"] → "аб"."""
    return "".join(word[0] for word in words)


def _expand_acronym(tokens: list[str], vocabulary: list[str]) -> list[str] | None:
    """Раскрыть сокращение («АБ» → «Акционерный Банк») по словам другого названия."""
    for index, token in enumerate(tokens):
        if token in vocabulary or not 2 <= len(token) <= 6:
            continue
        for size in range(2, len(vocabulary) + 1):
            for start in range(0, len(vocabulary) - size + 1):
                window = vocabulary[start : start + size]
                if _initials(window) == token:
                    return [*tokens[:index], *window, *tokens[index + 1 :]]
    return None


def company_names_match(left: str, right: str) -> bool:
    """Проверить, что два наименования обозначают одно юрлицо.

    Сравнение по множествам значимых токенов: ``«МТС-Банк»`` и
    ``Публичное акционерное общество «МТС-Банк»`` совпадают; ``МТС`` и
    ``МТС Банк`` — нет (одно короткое слово слишком слабый признак).
    Дополнительно раскрываются сокращения из инициалов: ``АБ «Россия»`` и
    ``Акционерный Банк «Россия»`` — одно юрлицо.
    """
    left_tokens = normalize_company_name(left).split()
    right_tokens = normalize_company_name(right).split()
    if not left_tokens or not right_tokens:
        return False
    if set(left_tokens) == set(right_tokens):
        return True

    expanded_left = _expand_acronym(left_tokens, right_tokens)
    expanded_right = _expand_acronym(right_tokens, left_tokens)

    for expanded, other in (
        (expanded_left, right_tokens),
        (expanded_right, left_tokens),
    ):
        if expanded is None:
            continue
        if set(expanded) == set(other):
            return True
        # Сравнение по «вложенности» после раскрытия сокращения.
        smaller, bigger = (
            (set(expanded), set(other))
            if len(set(expanded)) <= len(set(other))
            else (set(other), set(expanded))
        )
        if smaller <= bigger and len(smaller) >= 2:
            return True

    left_set = set(left_tokens)
    right_set = set(right_tokens)
    smaller, bigger = (
        (left_set, right_set) if len(left_set) <= len(right_set) else (right_set, left_set)
    )
    # Одно короткое слово («Газпром» vs «Газпром нефть») — слишком слабый признак:
    # связи по одному токену не создаём, чтобы не приписать чужой ИНН.
    return smaller <= bigger and len(smaller) >= 2
