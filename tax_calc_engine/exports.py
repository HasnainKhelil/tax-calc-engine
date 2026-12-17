"""Streaming audit exports and illustrative schedule projections."""

import csv
import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from . import Comparison, Ledger, ReturnResult, TaxResult
from .records import Record
from .scenarios import components, unpack

Result = Record | TaxResult


def load(text: str) -> Result:
    op = json.loads(text).get("operation", "tax")
    if op == "diff":
        return Comparison.model_validate_json(text)
    return unpack(op, text)


def safe(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def schedule(result: Result, name: str) -> Iterator[dict[str, Any]]:
    if name == "8949" and isinstance(result, Ledger):
        from .lots import Portfolio

        events = {x.id: x for x in Portfolio.model_validate_json(result.input_json).events}
        for m in result.tax_matches:
            yield {
                "description": events[m.sale].symbol,
                "quantity": m.quantity,
                "lot": m.lot,
                "acquired": events[m.lot].day,
                "sold": events[m.sale].day,
                "proceeds": m.proceeds,
                "cost": m.basis,
                "adjustment": m.deferred,
                "code": "W" if m.deferred else "",
            }
    elif name == "SA108" and isinstance(result, Ledger):
        yield {
            "disposals": len({m.sale for m in result.tax_matches}),
            "gain": result.total,
            "currency": result.currency,
        }
    elif name == "1042-S" and isinstance(result, ReturnResult):
        from .returns import Cashflow

        q = Cashflow.model_validate_json(result.input_json)
        amounts = {x.key: x.amount for x in result.lines}
        yield {
            "income": q.income_type,
            "gross": q.distribution,
            "withheld": -amounts["statutory"] - amounts["source"],
            "currency": q.currency,
        }
    else:
        raise ValueError("Incompatible schedule or receipt")


def excel(rows: Iterable[Result], path: Path) -> None:
    from importlib import import_module

    Workbook = import_module("openpyxl").Workbook
    styles = import_module("openpyxl.styles")
    PatternFill, Font, Alignment = styles.PatternFill, styles.Font, styles.Alignment
    get_column_letter = import_module("openpyxl.utils").get_column_letter
    wb = Workbook()
    wb.remove(wb.worksheets[0])

    def sheet(title: str, headers: list[str], widths: list[int]) -> Any:
        sh = wb.create_sheet(title)
        sh.sheet_view.showGridLines = False
        sh.freeze_panes = "B2"
        sh.append(headers)
        sh.row_dimensions[1].height = 28
        for i, cell in enumerate(sh[1], 1):
            cell.fill = PatternFill("solid", fgColor="123048")
            cell.font = Font(bold=True, color="FFFFFF")
            cell.alignment = Alignment(vertical="center")
            sh.column_dimensions[get_column_letter(i)].width = widths[i - 1]
        return sh

    summary = sheet(
        "Summary",
        ["Run", "Measure", "Currency", "Result", "Tie-out", "UTC", "Version"],
        [10, 20, 14, 20, 14, 36, 14],
    )
    detail = sheet(
        "Calculation Detail", ["Run", "Driver", "Amount", "Explanation"], [10, 36, 20, 90]
    )
    audit = sheet(
        "Audit Trail", ["Run", "Part", "Receipt JSON • concatenate in order"], [10, 10, 108]
    )
    hashes = sheet(
        "Hashes", ["Run", "Inputs", "Rules / treaty", "Trace", "Receipt"], [10, 68, 68, 68, 68]
    )
    for i, r in enumerate(rows, 1):
        op, ccy, _, total = components(r)
        summary.append(
            [i, op, ccy, total, r.tie_out, r.timestamp.isoformat(), r.engine_version]
        )
        if isinstance(r, TaxResult):
            for step in r.trace:
                detail.append(
                    [i, safe(step.rule_id), step.output_amount, safe(step.explanation)]
                )
        else:
            for line in r.lines:
                detail.append([i, safe(line.key), line.amount, safe(line.explanation)])
        raw = json.dumps(r.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"))
        for j in range(0, len(raw), 30000):
            audit.append([i, j // 30000 + 1, raw[j : j + 30000]])
            audit.cell(audit.max_row, 3).data_type = "s"
        hashes.append([i, r.input_hash, r.pack_hash, r.trace_hash, r.receipt_hash])
    for sh in wb.worksheets:
        sh.auto_filter.ref = sh.dimensions
        for row in sh.iter_rows(min_row=2):
            for cell in row:
                if cell.row % 2 == 0:
                    cell.fill = PatternFill("solid", fgColor="EDF5F6")
                if (sh == summary and cell.column == 4) or (sh == detail and cell.column == 3):
                    cell.number_format = "#,##0.00;[Red](#,##0.00);0.00"
                if sh == summary and cell.column == 5:
                    cell.font = Font(
                        bold=True, color="007F71" if cell.value == "PASS" else "B43843"
                    )
    wb.save(path)


def export(rows: Iterable[Result], path: Path, form: str | None = None) -> None:
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(dir=path.parent) as tmp:
        target = Path(tmp) / path.name
        if form and path.suffix != ".csv":
            raise ValueError("Schedules require CSV")
        if path.suffix == ".xlsx":
            excel(rows, target)
        elif path.suffix in (".csv", ".jsonl"):
            with target.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                first = True
                for r in rows:
                    if path.suffix == ".jsonl":
                        handle.write(r.model_dump_json() + "\n")
                        continue
                    op, ccy, _, total = components(r)
                    records: Iterable[dict[str, Any]] = (
                        schedule(r, form)
                        if form
                        else [
                            {
                                "measure": op,
                                "currency": ccy,
                                "total": total,
                                "tie_out": r.tie_out,
                                "receipt": r.receipt_hash,
                            }
                        ]
                    )
                    for row in records:
                        if first:
                            writer.writerow(row.keys())
                            first = False
                        writer.writerow([safe(v) for v in row.values()])
        else:
            raise ValueError("Expected .csv, .jsonl or .xlsx")
        target.replace(path)
