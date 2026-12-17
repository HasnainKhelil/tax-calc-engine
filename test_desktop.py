from pathlib import Path
from tempfile import TemporaryDirectory

from tax_desktop import SAMPLE, evaluate, excel, pdf, read_cases


def test_reports() -> None:
    from openpyxl import Workbook, load_workbook

    cases = [evaluate(row) for row in SAMPLE] + read_cases(
        Path(__file__).with_name("scenarios.csv")
    )
    assert [r.net_tax for _, r in cases[:3]] == [3000, 1500, 7486]
    assert cases[-1][1].net_tax == 5800
    with TemporaryDirectory() as tmp:
        dest = Path(tmp) / "report.xlsx"
        book = Workbook()
        book.active.append(["jurisdiction", "kind", "date", "amount"])
        book.active.append(["uk", "income", "2026-12-17", 0])
        book.save(dest)
        assert read_cases(dest)[0][1].net_tax == 0
        excel(dest, cases)
        report = load_workbook(dest)
        assert report.active["H4"].value == 7486
        assert report["Rule trace"].max_row > 5
        doc = dest.with_suffix(".pdf")
        pdf(doc, cases)
        assert doc.read_bytes().startswith(b"%PDF")


if __name__ == "__main__":
    test_reports()
