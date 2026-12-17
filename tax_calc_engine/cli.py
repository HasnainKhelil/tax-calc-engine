"""File adapters. Stream independent calculations, group trades for look-ahead."""

import csv
import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import typer
from rich import print

from . import (
    Cashflow,
    Event,
    Portfolio,
    Request,
    calculate_tax,
    diff_scenarios,
    run_tax_lots,
    simulate_after_tax_return,
    verify_audit_trail,
)
from .exports import Result, export, load
from .returns import Treaty
from .rules import PACKS, catalogue, decode

app = typer.Typer(
    no_args_is_help=True, help="Tax Calc Engine • illustrative research calculations"
)


def rows(path: Path) -> Iterator[dict[str, Any]]:
    if path.suffix == ".parquet":
        from importlib import import_module

        reader = import_module("pyarrow.parquet").ParquetFile(path)
        for batch in reader.iter_batches(batch_size=2048):
            for row in batch.to_pylist():
                if any(isinstance(v, float) for v in row.values()):
                    raise ValueError("Use decimal or string Parquet columns")
                yield {k: str(v) for k, v in row.items() if v is not None}
    elif path.suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader_csv = csv.DictReader(handle)
            names = reader_csv.fieldnames or []
            if not names or len(names) != len(set(names)):
                raise ValueError("Empty or duplicate headers")
            for item in reader_csv:
                if None in item or None in item.values():
                    raise ValueError("Ragged CSV row")
                yield {k: v.strip() for k, v in item.items() if v.strip()}
    else:
        raise ValueError("Expected CSV or Parquet")


def boolean(value: str) -> bool:
    if value.lower() not in ("true", "false", "1", "0"):
        raise ValueError("Expected true or false")
    return value.lower() in ("true", "1")


def calculate(
    path: Path, country: str, as_of: str, method: str, wash: bool
) -> Iterator[Result]:
    day = date.fromisoformat(as_of)
    currency = ""
    events = []
    mode = None
    for row in rows(path):
        current = "action" in row
        if mode is not None and current != mode:
            raise ValueError("Mixed input types")
        mode = current
        if current:
            code = row.pop("currency")
            if currency and currency != code:
                raise ValueError("Mixed reporting currencies")
            currency = code
            if "specific" in row:
                row["specific"] = json.loads(row["specific"])
            e = Event.model_validate_json(json.dumps(row))
            if e.day <= day:
                events.append(e)
        else:
            gross = {"amount": row.pop("amount"), "currency": row.pop("currency")}
            kind = row.pop("kind")
            fees = row.pop("fees", "0")
            jurisdiction = country or row.pop("jurisdiction", "")
            if "jurisdiction" in row and row.pop("jurisdiction") != country:
                raise ValueError("Conflicting jurisdiction")
            q = Request.model_validate_json(
                json.dumps(
                    {
                        "jurisdiction": jurisdiction,
                        "kind": kind,
                        "gross": gross,
                        "fees": fees,
                        "facts": list(row.items()),
                    }
                )
            )
            yield calculate_tax(q, day)
    if mode is None:
        raise ValueError("Empty batch")
    if mode:
        portfolio = Portfolio.model_validate(
            {
                "currency": currency,
                "events": tuple(events),
                "method": method.upper(),
                "wash_sales": wash,
                "through": day,
            }
        )
        yield run_tax_lots(portfolio)


@app.command()
def batch_run(
    input: Annotated[Path, typer.Option()],
    as_of: Annotated[str, typer.Option()],
    audit_out: Annotated[Path, typer.Option()],
    jurisdiction: str = "",
    lot_method: str = "FIFO",
    wash: bool = False,
) -> None:
    """Run trade events or independent domestic tax rows."""
    if input.resolve() == audit_out.resolve():
        raise ValueError("Choose a separate output")
    export(calculate(input, jurisdiction, as_of, lot_method, wash), audit_out)


@app.command()
def simulate_wht(
    input: Annotated[Path, typer.Option()],
    output: Annotated[Path, typer.Option()],
    investor_domicile: str = "",
    entity_type: str = "",
) -> None:
    """Simulate dividend and interest cash flows."""

    def flows() -> Iterator[Result]:
        found = False
        for row in rows(input):
            found = True
            for key, value in (
                ("investor_domicile", investor_domicile),
                ("entity_type", entity_type),
            ):
                if value:
                    row[key] = value
            for key in (
                "eligible",
                "documented",
                "lob",
                "ppt",
                "etrc_present",
                "cfi_intermediary",
            ):
                if key in row:
                    row[key] = boolean(row[key])
            for key in ("holding_days", "lag_days"):
                if key in row:
                    row[key] = int(row[key])
            yield simulate_after_tax_return(Cashflow.model_validate_json(json.dumps(row)))
        if not found:
            raise ValueError("Empty batch")

    if input.resolve() == output.resolve():
        raise ValueError("Choose a separate output")
    export(flows(), output)


@app.command()
def diff(
    input: Annotated[Path, typer.Option()],
    from_date: Annotated[str, typer.Option()],
    to_date: Annotated[str, typer.Option()],
    jurisdiction: str = "",
    lot_method: str = "FIFO",
    to_method: str = "",
    output: Path | None = None,
) -> None:
    """Compare date cutoffs or lot strategies."""
    a = calculate(input, jurisdiction, from_date, lot_method, False)
    b = calculate(input, jurisdiction, to_date, to_method or lot_method, False)
    changes = (diff_scenarios(x, y) for x, y in zip(a, b, strict=True))
    if output:
        if input.resolve() == output.resolve():
            raise ValueError("Choose a separate output")
        export(changes, output)
    else:
        for change in changes:
            typer.echo(change.model_dump_json())


@app.command()
def validate_rules(path: Path = PACKS) -> None:
    """Check a domestic catalogue or dedicated treaty directory."""
    files = [f for f in path.rglob("*") if f.suffix in (".yaml", ".yml", ".json")]
    if not files:
        raise ValueError("No rule files")
    if "rows" in json.loads(decode(files[0].read_bytes())):
        seen: set[tuple[tuple[str, ...], date, date]] = set()
        for file in files:
            pack = Treaty.model_validate_json(decode(file.read_bytes()))
            for row in pack.rows:
                key = (row.key(), pack.effective_from, pack.enacted_date)
                if key in seen:
                    raise ValueError("Duplicate treaty route")
                seen.add(key)
    else:
        catalogue(path)
    print(f"[green]PASS[/green] {len(files)} packs")


def receipts(path: Path) -> Iterator[Result]:
    with path.open(encoding="utf-8") as f:
        texts = (
            (line for line in f if line.strip())
            if path.suffix == ".jsonl"
            else iter([f.read()])
        )
        count = 0
        for text in texts:
            r = load(text)
            if not verify_audit_trail(r):
                raise ValueError(f"Receipt {count + 1} failed verification")
            count += 1
            yield r
        if not count:
            raise ValueError("No receipts")


@app.command()
def verify_audit(audit: Annotated[Path, typer.Option()]) -> None:
    """Replay a JSON receipt or JSONL batch."""
    count = sum(1 for _ in receipts(audit))
    print(f"[green]PASS[/green] {count} receipts")


@app.command()
def report(
    audit: Annotated[Path, typer.Option()],
    output: Annotated[Path, typer.Option()],
    schedule: str | None = None,
) -> None:
    """Export verified receipts to workpapers, summary or schedule CSV."""
    if audit.resolve() == output.resolve():
        raise ValueError("Choose a separate output")
    export(receipts(audit), output, schedule)


def main() -> None:
    try:
        app()
    except (ValueError, ArithmeticError, OSError, KeyError, ImportError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
