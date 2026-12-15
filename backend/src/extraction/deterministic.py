"""Детерминированное извлечение параметров выпуска: диспетчер профилей.

Правила разбора разнесены по площадкам ОИС в пакет
:mod:`extraction.templates` (``cfahub``, ``tokeon``, ``spbexchange``, ``vtb``),
а здесь остаётся только:

* :func:`detect_template` — распознать шаблон документа по заголовкам;
* :func:`resolve_profile` — выбрать профиль (по ``ois_name`` из каталога, по
  шаблону документа или общий профиль-фолбэк);
* :class:`DeterministicPdfExtractor` — реализация ``BasePdfExtractor``.

Профили написаны под **реальные** шаблоны скачанных документов:

* **ЦФА Хаб** — «Решение о выпуске цифровых финансовых активов № N»;
* **Токеон** — «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ПРАВ» и «СПЕЦИАЛЬНЫЕ УСЛОВИЯ»;
* **СПБ Биржа** — «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № N»;
* **ВТБ** — «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ <ID>»;
* **Атомайз** — «РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № N»;
* **Сбер (Цифровые активы)** — тот же заголовок, что у Атомайза, но текст
  говорит про «Информационную систему Сбера» и веб-портал ``dfa.sber.ru``;
* **А-Токен (Альфа-Банк)** — «РЕШЕНИЕ № … О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ
  АКТИВОВ (цифровых прав, удостоверяющих денежные требования)» и сайт
  оператора ``alfabank.ru/corporate/a-token``.

Экстрактор возвращает только найденные значения: если формулировка не
распознана, поле остаётся ``None``, а валидатор домена переводит выпуск в
``needs_extraction``. Числа не выдумываются.
"""

from __future__ import annotations

from domain.extraction import ExtractedIssueTerms
from extraction.base import BasePdfExtractor
from extraction.reader import PdfDocument
from extraction.templates import PROFILE_CLASSES, TemplateProfile, resolve_profile_class
from extraction.templates.atoken import TEMPLATE as TEMPLATE_ATOKEN
from extraction.templates.atomyze import TEMPLATE as TEMPLATE_ATOMYZE
from extraction.templates.cfahub import TEMPLATE as TEMPLATE_CFAHUB
from extraction.templates.common import BaseTermsProfile
from extraction.templates.efbank import TEMPLATE as TEMPLATE_EFBANK
from extraction.templates.gazprombank import TEMPLATE as TEMPLATE_GAZPROMBANK
from extraction.templates.lighthouse import TEMPLATE as TEMPLATE_LIGHTHOUSE
from extraction.templates.masterchain import TEMPLATE as TEMPLATE_MASTERCHAIN
from extraction.templates.sber import TEMPLATE as TEMPLATE_SBER
from extraction.templates.spbexchange import TEMPLATE as TEMPLATE_SPBEXCHANGE
from extraction.templates.tokeon import TEMPLATE_DECISION as TEMPLATE_TOKEON
from extraction.templates.tokeon import TEMPLATE_SPECIAL as TEMPLATE_TOKEON_SPECIAL
from extraction.templates.uralsib import TEMPLATE as TEMPLATE_URALSIB
from extraction.templates.vtb import TEMPLATE as TEMPLATE_VTB
from extraction.templates.vtbcapital import TEMPLATE as TEMPLATE_VTBCAPITAL
from extraction.text import flatten

TEMPLATE_UNKNOWN = "unknown"

#: Маркеры площадок, которые нельзя определить по заголовку решения.
_SPBEXCHANGE_MARKERS = ("спб биржа",)
#: Банк Уралсиб: заголовок «РЕШЕНИE о выпуске цифровых финансовых активов № …»
#: совпадает с ЦФА Хаб, а площадка определяется по оператору из раздела 3.
_URALSIB_MARKERS = ("банк уралсиб",)
#: Лайтхаус: «РЕШЕНИЕ № N О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ (ТОКЕНОВ) …» —
#: маркер «(ТОКЕНОВ)» проверяется до общего заголовка ЦФА Хаб.
_LIGHTHOUSE_MARKERS = ("финансовых активов (токенов)",)
_VTB_MARKERS = ("втб капитал трейдинг", "банк втб", "vtbcapital", "системы распределенного реестра")
#: Атомайз: заголовок первого листа «РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ
#: ФИНАНСОВЫХ АКТИВОВ № N» (тот же заголовок у «Специальных условий» Токеона —
#: они отсекаются раньше по маркеру «специальные условия»).
_ATOMYZE_MARKERS = ("решение о выпуске долговых цифровых финансовых активов",)
#: Сбер: заголовок совпадает с Атомайзом, площадка определяется по упоминанию
#: «Информационной системы Сбера» и веб-портала ``dfa.sber.ru``.
_SBER_MARKERS = ("информационной системе сбера", "dfa.sber.ru")
#: А-Токен: заголовок «…О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ (цифровых прав,
#: удостоверяющих денежные требования)» и сайт оператора `alfabank.ru/corporate/a-token`.
_ATOKEN_MARKERS = (
    "цифровых прав, удостоверяющих денежные требования",
    "alfabank.ru/corporate/a-token",
)
#: Газпромбанк: заголовок пересекается с Атомайзом, площадка определяется по
#: сайту оператора ``gazprombank.ru`` и эмитенту «ГПБ Финанс».
_GAZPROMBANK_MARKERS = (
    "gazprombank.ru",
    "гпб финанс",
)
#: Мастерчейн: макет близок к ВТБ, но эмитентом может быть сам Банк ВТБ —
#: площадка определяется по сайту оператора `masterchain.ru`.
_MASTERCHAIN_MARKERS = (
    "masterchain.ru",
    "мастерчейн",
)
#: Еврофинанс Моснарбанк: заголовок «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ
#: АКТИВОВ от «07» марта 2024 г.», оператор — АКБ «Еврофинанс Моснарбанк».
_EFBANK_MARKERS = (
    "еврофинанс моснарбанк",
    "evrofinance.ru",
    "ефмнб",
)


def detect_template(document: PdfDocument) -> str:
    """Определить шаблон документа по заголовкам первых страниц.

    Площадочные маркеры (СПБ Биржа, Банк Уралсиб, Лайтхаус, ВТБ, Атомайз)
    проверяются раньше общего заголовка «решение о выпуске цифровых финансовых
    активов»: он есть у всех этих шаблонов, а правила разбора у площадок разные.

    Решения ООО «ВТБ Капитал Трейдинг» и Банка ВТБ совпадают по макету
    («vtb_decision») — площадка различается по каталогу ОИС
    (:data:`extraction.templates.OIS_PROFILE_CLASSES`), а не по тексту.
    """
    head = flatten(" ".join(page.text for page in document.pages[:3])).lower()
    if "специальные условия" in head and (
        "долговых цифровых" in head or " цифровых финансовых активов" in head
    ):
        return TEMPLATE_TOKEON_SPECIAL
    if "решение о выпуске цифровых прав" in head:
        return TEMPLATE_TOKEON
    if any(marker in head for marker in _ATOKEN_MARKERS):
        # «…О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ (цифровых прав, удостоверяющих
        # денежные требования)» + сайт `alfabank.ru/corporate/a-token`.
        return TEMPLATE_ATOKEN
    if any(marker in head for marker in _SPBEXCHANGE_MARKERS):
        return TEMPLATE_SPBEXCHANGE
    if any(marker in head for marker in _URALSIB_MARKERS):
        # Раздел 3 решения — «СВЕДЕНИЯ ОБ ОПЕРАТОРЕ»: ПАО «БАНК УРАЛСИБ».
        return TEMPLATE_URALSIB
    if any(marker in head for marker in _LIGHTHOUSE_MARKERS):
        return TEMPLATE_LIGHTHOUSE
    if any(marker in head for marker in _MASTERCHAIN_MARKERS):
        # Проверяется до ВТБ: у Мастерчейна эмитентом может быть ПАО Банк ВТБ.
        return TEMPLATE_MASTERCHAIN
    if any(marker in head for marker in _EFBANK_MARKERS):
        return TEMPLATE_EFBANK
    if any(marker in head for marker in _VTB_MARKERS):
        return TEMPLATE_VTB
    if any(marker in head for marker in _SBER_MARKERS):
        # Тот же заголовок, что у Атомайза, но текст говорит про систему Сбера.
        return TEMPLATE_SBER
    if any(marker in head for marker in _GAZPROMBANK_MARKERS):
        # «…(ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ ДЕНЕЖНЫЕ ТРЕБОВАНИЯ)…» + сайт Газпромбанка.
        return TEMPLATE_GAZPROMBANK
    if any(marker in head for marker in _ATOMYZE_MARKERS):
        # Заголовок площадки — «РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ
        # АКТИВОВ», раздел 2 — «Сведения об Эмитенте», раздел 3 — «Сведения об
        # Операторе»; у СПБ Биржи и ВТБ заголовок другой, их маркеры проверены
        # выше.
        return TEMPLATE_ATOMYZE
    if "решение о выпуске цифровых финансовых активов" in head:
        # Каталог ЦФА Хаб: заголовок однозначно площадочный (в т.ч. вариант
        # «РЕШЕНИЕ О ВЫПУСКЕ ЦИФИНАНСОВЫХ АКТИВОВ» у ОЗОН Капитал).
        return TEMPLATE_CFAHUB
    if "токеон" in head or "токены" in head:
        return TEMPLATE_TOKEON
    return TEMPLATE_UNKNOWN


def resolve_profile(document: PdfDocument, *, ois_name: str | None = None) -> TemplateProfile:
    """Выбрать профиль разбора: по площадке ОИС, иначе по шаблону документа.

    Если площадка известна и шаблон принадлежит ей — берётся профиль шаблона
    (у Токеона их два). Если шаблон не распознан и площадки нет в реестре —
    общий профиль :class:`BaseTermsProfile` (правила без площадочной специфики).
    """
    template = detect_template(document)
    profile_class = resolve_profile_class(ois_name, template)
    if profile_class is not None:
        return profile_class()
    return BaseTermsProfile()


class DeterministicPdfExtractor(BasePdfExtractor):
    """Локальный экстрактор на правилах (PyMuPDF + регулярные выражения).

    Работает полностью офлайн: ни сети, ни LLM, ни платных API. Результат —
    кандидатные значения и цитаты из документа; решение о полноте принимает
    доменный валидатор :func:`domain.extraction.validate_extracted_terms`.
    """

    slug = "deterministic"

    def extract(self, document: PdfDocument, *, ois_name: str | None = None) -> ExtractedIssueTerms:
        """Извлечь параметры выпуска и юридические оговорки из текста PDF.

        :param ois_name: информационная система из каталога (``dfa_issues.ois_name``):
            по ней выбирается профиль площадки. Без неё профиль определяется по
            шаблону документа.
        """
        return resolve_profile(document, ois_name=ois_name).extract(document)


__all__ = [
    "PROFILE_CLASSES",
    "TEMPLATE_ATOKEN",
    "TEMPLATE_ATOMYZE",
    "TEMPLATE_CFAHUB",
    "TEMPLATE_EFBANK",
    "TEMPLATE_GAZPROMBANK",
    "TEMPLATE_LIGHTHOUSE",
    "TEMPLATE_MASTERCHAIN",
    "TEMPLATE_SBER",
    "TEMPLATE_SPBEXCHANGE",
    "TEMPLATE_TOKEON",
    "TEMPLATE_TOKEON_SPECIAL",
    "TEMPLATE_UNKNOWN",
    "TEMPLATE_URALSIB",
    "TEMPLATE_VTB",
    "TEMPLATE_VTBCAPITAL",
    "DeterministicPdfExtractor",
    "detect_template",
    "resolve_profile",
]
