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
from typing import Final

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
        # «УК» — управляющая компания: служебное сокращение, не различает юрлица
        # (ООО «УК «ТЕРМОЛЭНД» и «Термолэнд» — один эмитент).
        "ук",
    }
)

#: Минимальная длина латинского токена для транслитерации: короткие аббревиатуры
#: («TB», «AB», «MT») не должны получать ложные кириллические совпадения.
MIN_TRANSLIT_TOKEN_LENGTH = 4

#: Базовые диграфы латиницы → кириллица (порядок важен: `sh` раньше `s`).
_LATIN_DIGRAPHS: tuple[tuple[str, str], ...] = (
    ("sh", "ш"),
    ("ch", "ч"),
    ("zh", "ж"),
    ("kh", "х"),
    ("ts", "ц"),
    ("ph", "ф"),
    ("th", "т"),
    ("ya", "я"),
    ("yu", "ю"),
    ("ye", "е"),
    ("yo", "е"),
    ("ck", "к"),
)
_LATIN_LETTERS: dict[str, str] = {
    "a": "а",
    "b": "б",
    "c": "к",
    "d": "д",
    "e": "е",
    "f": "ф",
    "g": "г",
    "h": "х",
    "i": "и",
    "j": "дж",
    "k": "к",
    "l": "л",
    "m": "м",
    "n": "н",
    "o": "о",
    "p": "п",
    "q": "к",
    "r": "р",
    "s": "с",
    "t": "т",
    "u": "у",
    "v": "в",
    "w": "в",
    "x": "кс",
    "y": "и",
    "z": "з",
}
_LATIN_DIGRAPH_MAP: dict[str, str] = dict(_LATIN_DIGRAPHS)
_LATIN_RE = re.compile(r"[a-z]")


def _transliterate_word(word: str) -> str:
    """Пословная транслитерация латиницы в кириллицу (нижний регистр уже снят).

    Учитываются базовые диграфы ``sh/ch/zh/ya/yu/ye`` и позиционное правило
    ``c`` перед ``e/i/y`` → «с»; остальные символы (цифры, уже кириллица)
    сохраняются как есть.
    """
    result: list[str] = []
    index = 0
    length = len(word)
    while index < length:
        digraph = next((pair for pair, _ in _LATIN_DIGRAPHS if word.startswith(pair, index)), None)
        if digraph is not None:
            result.append(_LATIN_DIGRAPH_MAP[digraph])
            index += 2
            continue
        char = word[index]
        if char == "c" and index + 1 < length and word[index + 1] in "eiy":
            result.append("с")
        else:
            result.append(_LATIN_LETTERS.get(char, char))
        index += 1
    return "".join(result)


def transliteration_variants(token: str) -> tuple[str, ...]:
    """Варианты кириллического написания латинского бренда.

    Возвращает исходный токен (если он слишком короткий/не латинский) либо
    набор детерминированных вариантов. Для английского суффикса ``land``
    учитываются оба принятых в брендах написания («лэнд» и «ленд»), поэтому
    ``Termoland`` → ``термолэнд`` / ``термоленд``. Начальное ``e`` может
    читаться как «э», конечное ``y`` — как «й».
    """
    lowered = token.casefold()
    if (
        len(lowered) < MIN_TRANSLIT_TOKEN_LENGTH
        or not _LATIN_RE.search(lowered)
        or not lowered.isascii()
        or not lowered.isalpha()
    ):
        return (token,)
    base = _transliterate_word(lowered)
    variants: set[str] = {base}
    if lowered.endswith("land") and len(lowered) > 4:
        stem = _transliterate_word(lowered[:-4])
        variants.add(f"{stem}лэнд")
        variants.add(f"{stem}ленд")
    if lowered.startswith("e"):
        variants.add(f"э{base[1:]}")
    if lowered.endswith("y") and base:
        variants.add(f"{base[:-1]}й")
    return tuple(sorted(variants))


def _token_keys(token: str) -> frozenset[str]:
    """Ключи сравнения токена: сам токен и (для латинских брендов) его варианты."""
    return frozenset({token, *transliteration_variants(token)})


def _token_keys_match(left: frozenset[str], right: frozenset[str]) -> bool:
    """Совпадают ли два токена с учётом транслитерации."""
    return bool(left & right)


def _cover_tokens(smaller: list[frozenset[str]], bigger: list[frozenset[str]]) -> bool:
    """Каждому токену меньшего списка находится взаимно-однозначное в большем."""
    used = [False] * len(bigger)
    for token in smaller:
        for index, other in enumerate(bigger):
            if not used[index] and _token_keys_match(token, other):
                used[index] = True
                break
        else:
            return False
    return True


def _transliterated_names_match(left: str, right: str) -> bool:
    """Сравнение наименований с транслитерацией латинских брендов в кириллицу."""
    left_tokens = [_token_keys(token) for token in normalize_company_name(left).split()]
    right_tokens = [_token_keys(token) for token in normalize_company_name(right).split()]
    if not left_tokens or not right_tokens:
        return False
    if len(left_tokens) == len(right_tokens) and _cover_tokens(left_tokens, right_tokens):
        return True
    smaller, bigger = (
        (left_tokens, right_tokens)
        if len(left_tokens) <= len(right_tokens)
        else (right_tokens, left_tokens)
    )
    return len(smaller) >= 2 and _cover_tokens(smaller, bigger)


_NON_WORD = re.compile(r"[^\w]+", flags=re.UNICODE)
#: Номер выпуска агрегатора `цфа.рф`, приклеенный после закрывающей кавычки:
#: ``АО "АЛЬФА-БАНК" №353``, ``АО "Банк ДОМ.РФ"№1``, ``АО "Дельта-Агро"№ 4``,
#: ``АО "Медскан" №7DD8348F``, ``АО «ЮЖМОРРЫБФЛОТ» №YMRF-1-DTPB-072027-00004``,
#: ``ООО "А7" №2-2``, висящий ``ПАО "ПСБ"№``.
#: Номера внутри кавычек («Клиника № 1») не затрагиваются.
_TRAILING_ISSUE_NUM_RE = re.compile(r'(?<=[»"”])\s*№\s*[0-9A-Za-zА-Яа-я/-]*\s*$')
#: Латинские двойники в кириллических ОПФ (``АO`` → ``АО``, ``OOО`` → ``ООО``).
_HOMOGLYPH_MAP = str.maketrans(
    {
        "a": "а",
        "c": "с",
        "e": "е",
        "k": "к",
        "m": "м",
        "o": "о",
        "p": "р",
        "t": "т",
        "x": "х",
        "y": "у",
    }
)
#: Консервативные канонические синонимы (применяются только к уже известным
#: живым эмитентам в `issuer_linking.py` и `domain.names`).
_EXACT_TOKEN_ALIASES: tuple[tuple[str, str], ...] = (
    ("управляющая компания", "ук"),
    ("специализированный застройщик", "сз"),
    ("спецзастройщик", "сз"),
    ("государственная корпорация", "госкорпорация"),
    ("промсвязьбанк", "банк псб"),
    ("псб", "банк псб"),
)
#: Слова-хвосты, которые не различают известный банк/корпорацию при точном
#: совпадении уникального бренда (``ПАО "ВТБ"`` ↔ ``БАНК ВТБ (ПАО)``,
#: ``ПАО "АК БАРС"`` ↔ ``ПАО «АК БАРС» БАНК``, ``… по атомной энергии Росатом``).
_BRAND_NOISE_PHRASES: tuple[str, ...] = (
    "по атомной энергии",
    "атомной энергии",
)
#: Утёкшие при разборе таблицы PDF соседние реквизиты (напр. «Карбон Зиро»).
_LEAKED_REG_TAIL_RE = re.compile(
    r"\s+(?:Дата государственной регистрации|Наименование регистрирующего органа)\b.*$",
    flags=re.IGNORECASE,
)


def clean_issuer_name(value: str) -> str:
    """Очистить наименование эмитента от суффиксов выпусков ``№1`` и утекших хвостов.

    Срезает:
    * хвостовой номер выпуска после закрывающей кавычки (``АО "Банк ДОМ.РФ"№1``
      → ``АО "Банк ДОМ.РФ"``), не затрагивая ``№ 1`` внутри кавычек («ДМК № 1»);
    * утекший из таблицы PDF хвост ``Дата государственной регистрации …`` /
      ``Наименование регистрирующего органа …``;
    * лишние пробелы по краям и внутри строки.
    """
    cleaned = " ".join(value.split())
    cleaned = _LEAKED_REG_TAIL_RE.sub("", cleaned).strip()
    cleaned = _TRAILING_ISSUE_NUM_RE.sub("", cleaned).strip()
    return " ".join(cleaned.split())


def _normalize_legal_homoglyphs(token: str) -> str:
    """Исправить латинские двойники в кириллических ОПФ (``аo`` → ``ао``)."""
    if len(token) <= 4 and not token.isascii():
        return token.translate(_HOMOGLYPH_MAP)
    if token in {"ooo", "ao", "pao", "zao", "oao"}:
        return token.translate(_HOMOGLYPH_MAP)
    return token


def _canonicalize_phrase(text: str) -> str:
    """Заменить однозначные длинные формы и брендовые синонимы на канонический вид."""
    result = f" {text} "
    for source, target in _EXACT_TOKEN_ALIASES:
        result = result.replace(f" {source} ", f" {target} ")
    for noise in _BRAND_NOISE_PHRASES:
        result = result.replace(f" {noise} ", " ")
    # Избавляемся от дублирования «банк банк псб».
    result = re.sub(r"\bбанк\s+банк\b", "банк", result)
    return " ".join(result.split())


def normalize_company_name(value: str) -> str:
    """Привести наименование к сравнимому виду: нижний регистр, без ОПФ и пунктуации."""
    text = clean_issuer_name(value).casefold().replace("ё", "е")
    text = _NON_WORD.sub(" ", text)
    raw_tokens = [_normalize_legal_homoglyphs(token) for token in text.split() if token]
    filtered = [token for token in raw_tokens if token not in LEGAL_FORM_TOKENS]
    canonical = _canonicalize_phrase(" ".join(filtered))
    tokens = [token for token in canonical.split() if token and token not in LEGAL_FORM_TOKENS]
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


#: Консервативный список известных пар без слова «банк» (``ПАО "ВТБ"`` ↔ ``БАНК ВТБ``).
_BANK_BRAND_ALIASES: Final[frozenset[str]] = frozenset({"втб", "ак барс"})


def _strip_known_bank_word(tokens: list[str]) -> set[str]:
    """Для однозначных брендов банков (ВТБ, АК БАРС) слово ``банк`` не обязательно."""
    joined = " ".join(t for t in tokens if t != "банк")
    if joined in _BANK_BRAND_ALIASES:
        return set(joined.split())
    return set(tokens)


def company_names_match(left: str, right: str) -> bool:
    """Проверить, что два наименования обозначают одно юрлицо.

    Сравнение по множествам значимых токенов: ``«МТС-Банк»`` и
    ``Публичное акционерное общество «МТС-Банк»`` совпадают; ``МТС`` и
    ``МТС Банк`` — нет (одно короткое слово слишком слабый признак).
    Дополнительно раскрываются сокращения из инициалов: ``АБ «Россия»`` и
    ``Акционерный Банк «Россия»`` — одно юрлицо. Для коротких 2-буквенных
    сокращений требуется **полное** совпадение множеств (без вложенности),
    чтобы избежать ложных срабатываний на ``КБ``/``ПК`` и ``завод``.
    """
    left_tokens = normalize_company_name(left).split()
    right_tokens = normalize_company_name(right).split()
    if not left_tokens or not right_tokens:
        return False
    if set(left_tokens) == set(right_tokens):
        return True
    if _strip_known_bank_word(left_tokens) == _strip_known_bank_word(right_tokens):
        return True
    if _transliterated_names_match(left, right):
        return True

    expanded_left = _expand_acronym(left_tokens, right_tokens)
    expanded_right = _expand_acronym(right_tokens, left_tokens)

    for orig_tokens, expanded, other in (
        (left_tokens, expanded_left, right_tokens),
        (right_tokens, expanded_right, left_tokens),
    ):
        if expanded is None:
            continue
        if set(expanded) == set(other):
            return True
        # Для 2-буквенных аббревиатур («КБ», «ПК») запрещаем частичную вложенность:
        # иначе «ПК Даймонд» ложно цепляется к чужим заводам/компаниям.
        had_two_letter = any(len(t) == 2 and t not in other for t in orig_tokens)
        if had_two_letter:
            continue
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
