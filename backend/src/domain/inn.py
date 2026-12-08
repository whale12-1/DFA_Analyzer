"""Валидация ИНН (10 цифр — организация, 12 цифр — ИП/физлицо/обособленное подразделение).

Алгоритм — приказ ФНС (контрольные суммы по весовым коэффициентам).
Функции чистые: без ввода-вывода, проверка через bool или исключение.
"""

from __future__ import annotations

INN_10_WEIGHTS = (2, 4, 10, 3, 5, 9, 4, 6, 8)
INN_12_WEIGHTS_11 = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
INN_12_WEIGHTS_12 = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)


class InvalidInnError(ValueError):
    """ИНН не прошёл проверку формата или контрольной суммы."""


def _checksum(digits: str, weights: tuple[int, ...]) -> int:
    total = sum(int(digit) * weight for digit, weight in zip(digits, weights, strict=True))
    return total % 11 % 10


def normalize_inn(value: object) -> str:
    """Убрать пробелы/дефисы и вернуть строку цифр.

    :raises InvalidInnError: если после нормализации остались не-цифры или длина вне 10/12.
    """
    if not isinstance(value, str):
        msg = f"ИНН должен быть строкой, получено {type(value).__name__}"
        raise InvalidInnError(msg)
    cleaned = value.replace(" ", "").replace("-", "").strip()
    if not cleaned:
        msg = "ИНН не может быть пустым"
        raise InvalidInnError(msg)
    if not cleaned.isdigit():
        msg = f"ИНН должен содержать только цифры: {value!r}"
        raise InvalidInnError(msg)
    if len(cleaned) not in (10, 12):
        msg = f"ИНН должен содержать 10 или 12 цифр, получено {len(cleaned)}"
        raise InvalidInnError(msg)
    return cleaned


def validate_inn(value: str) -> str:
    """Проверить контрольную сумму ИНН и вернуть нормализованное значение.

    :raises InvalidInnError: при неверной длине или контрольной сумме.
    """
    inn = normalize_inn(value)
    if len(inn) == 10:
        expected = _checksum(inn[:9], INN_10_WEIGHTS)
        if expected != int(inn[9]):
            msg = f"Неверная контрольная сумма ИНН {inn}: ожидалось {expected}, получено {inn[9]}"
            raise InvalidInnError(msg)
        return inn

    expected_11 = _checksum(inn[:10], INN_12_WEIGHTS_11)
    if expected_11 != int(inn[10]):
        msg = f"Неверная контрольная сумма ИНН {inn} (11-й разряд)"
        raise InvalidInnError(msg)
    expected_12 = _checksum(inn[:11], INN_12_WEIGHTS_12)
    if expected_12 != int(inn[11]):
        msg = f"Неверная контрольная сумма ИНН {inn} (12-й разряд)"
        raise InvalidInnError(msg)
    return inn


def is_valid_inn(value: str) -> bool:
    """Проверить ИНН, не выбрасывая исключение."""
    try:
        validate_inn(value)
    except InvalidInnError:
        return False
    return True


def format_inn(value: str) -> str:
    """Человекочитаемый формат для UI: `8401005730` -> `8401 005 730`."""
    inn = normalize_inn(value)
    if len(inn) == 10:
        return f"{inn[:4]} {inn[4:7]} {inn[7:]}"
    return f"{inn[:4]} {inn[4:10]} {inn[10:]}"
