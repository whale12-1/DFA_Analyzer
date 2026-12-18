"""Тесты консольного отчёта об аудите пробелов данных (`scripts.data_gaps`)."""

from __future__ import annotations

from datetime import date

from domain.issuer_kind import IssuerKind
from scripts.data_gaps import (
    DataGapsReport,
    IssuerGap,
    OisGap,
    UnlinkedNameGap,
    skip_reason_label,
)


def _report() -> DataGapsReport:
    return DataGapsReport(
        as_of=date(2026, 12, 18),
        live_issuers=10,
        issuers_with_financials=7,
        issuers_with_ratings=4,
        issuers_without_financials=(
            IssuerGap(
                inn="7702070139", name="БАНК ВТБ (ПАО)", kind=IssuerKind.BANK, issues=25, ratings=2
            ),
            IssuerGap(
                inn="1433000147",
                name="ПАО «АЛРОСА»",
                kind=IssuerKind.CORPORATE,
                issues=1,
                ratings=1,
            ),
        ),
        issues_total=100,
        issues_without_inn=20,
        issues_without_inn_cfarf=15,
        unlinked_names=(UnlinkedNameGap(issuer_name="ПАО «Промсвязьбанк»", issues=24),),
        skip_reasons=(("needs_extraction", 30), ("computed", 50), ("missing_benchmark", 20)),
        ois_gaps=(
            OisGap(
                ois_name="Токеон",
                issues=40,
                without_inn=20,
                needs_extraction=30,
                needs_review=1,
                with_metrics=5,
                missing_benchmark=4,
                matured=1,
            ),
        ),
    )


def test_report_lines_show_gaps_by_kind_and_metric_reasons() -> None:
    report = _report()
    lines = "\n".join(report.as_lines(top=5))

    assert report.financials_by_kind == {"bank": 1, "corporate": 1}
    assert "без БФО 2 (bank 1, corporate 1)" in lines
    assert "выпуски: всего 100, без ИНН 20 (из них цфа.рф 15)" in lines
    assert "метрики: рассчитаны 50, пропуски: needs_extraction 30, missing_benchmark 20" in lines
    assert "БАНК ВТБ (ПАО)" in lines
    assert "24 выпусков — ПАО «Промсвязьбанк»" in lines
    assert "Токеон" in lines


def test_skip_reason_label_maps_null_to_computed() -> None:
    assert skip_reason_label(None) == "computed"
    assert skip_reason_label("needs_review") == "needs_review"
