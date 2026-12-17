import json
from datetime import date
from decimal import Decimal as D
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from tax_calc_engine import (
    Event,
    Money,
    OversellError,
    Portfolio,
    Request,
    calculate_tax,
    run_tax_lots,
)
from tax_calc_engine.api import app
from tax_calc_engine.audit import digest
from tax_calc_engine.cli import app as cli

client = TestClient(app)
runner = CliRunner()
day = date(2026, 12, 17)


def test_http() -> None:
    payload = {
        "request": {
            "kind": "income",
            "jurisdiction": "uk",
            "gross": {"currency": "GBP", "amount": "50000"},
        },
        "as_of_date": "2026-12-17",
    }
    url = "/v1/tax/calculate"
    res = client.post(url, json=payload, headers={"Idempotency-Key": "case-1"})
    assert res.status_code == 200, res.text
    assert res.headers["Idempotency-Key"] == "case-1"
    assert res.json()["net_tax"] == "7486.00"
    assert (
        client.post(url, json=payload, headers={"X-Request-Hash": "incorrect"}).status_code
        == 422
    )
    assert client.post(url, json={"bad": 1}).json()["error"]["code"] == "invalid_input"
    receipt = res.json()
    assert client.post("/v1/audit/verify", json={"result": receipt}).json()["valid"]
    delta = client.post("/v1/scenarios/diff", json={"left": receipt, "right": receipt})
    assert delta.status_code == 200 and D(delta.json()["total"]) == 0
    receipt["net_tax"] = "0"
    assert not client.post("/v1/audit/verify", json={"result": receipt}).json()["valid"]
    assert len(client.get("/v1/rules").json()) >= 4
    assert url in client.get("/openapi.json").json()["paths"]


def run(*args: Any) -> None:
    result = runner.invoke(cli, [str(x) for x in args])
    assert result.exit_code == 0, (result.output, result.exception)


def test_workpaper(tmp_path: Path) -> None:
    log = tmp_path / "flows.jsonl"
    book = tmp_path / "report.xlsx"
    run("simulate-wht", "--input", "cashflows.csv", "--output", log)
    run("verify-audit", "--audit", log)
    run("report", "--audit", log, "--output", book)
    wb = import_module("openpyxl").load_workbook(book)
    assert wb.sheetnames == ["Summary", "Calculation Detail", "Audit Trail", "Hashes"]
    assert wb["Summary"]["D4"].value == 1036.36
    run("report", "--audit", log, "--schedule", "1042-S", "--output", tmp_path / "form.csv")
    row = json.loads(log.read_text().splitlines()[0])
    assert (
        client.post("/v1/returns/simulate", json=json.loads(row["input_json"])).status_code
        == 200
    )
    log.write_text(log.read_text().replace('"PASS"', '"FAIL"'))
    assert runner.invoke(cli, ["verify-audit", "--audit", str(log)]).exit_code != 0


def test_trades(tmp_path: Path) -> None:
    log = tmp_path / "lots.jsonl"
    run(
        "batch-run",
        "--input",
        "trades.csv",
        "--jurisdiction",
        "uk",
        "--as-of",
        day,
        "--lot-method",
        "hmrc_s104",
        "--audit-out",
        log,
    )
    run("verify-audit", "--audit", log)
    for form in ("8949", "SA108"):
        run("report", "--audit", log, "--schedule", form, "--output", tmp_path / f"{form}.csv")
    run(
        "diff",
        "--input",
        "trades.csv",
        "--from-date",
        "2025-12-01",
        "--to-date",
        "2026-12-01",
        "--output",
        tmp_path / "diff.csv",
    )
    run("validate-rules")
    run("validate-rules", "--path", "tax_calc_engine/treaties")
    payload = json.loads(json.loads(log.read_text())["input_json"])
    assert client.post("/v1/lots/match", json=payload).status_code == 200


def test_columnar(tmp_path: Path) -> None:
    data = import_module("pyarrow").table(
        {"kind": ["income"], "amount": ["50000"], "currency": ["GBP"]}
    )
    filename = tmp_path / "income.parquet"
    import_module("pyarrow.parquet").write_table(data, filename)
    run(
        "batch-run",
        "--input",
        filename,
        "--jurisdiction",
        "uk",
        "--as-of",
        day,
        "--audit-out",
        tmp_path / "tax.jsonl",
    )
    run("verify-audit", "--audit", tmp_path / "tax.jsonl")


@settings(max_examples=40, deadline=None)
@given(st.integers(1, 500000), st.integers(1, 200))
def test_properties(n: int, q: int) -> None:
    def income(i: int) -> Request:
        return Request(
            kind="income", jurisdiction="uk", gross=Money(amount=D(i), currency="GBP")
        )

    assert calculate_tax(income(n), day).net_tax <= calculate_tax(income(n + 1), day).net_tax
    assert digest({"n": n, "q": q}) == digest({"q": q, "n": n})
    with pytest.raises(ValueError):
        _ = income(n).gross + Money(amount=D(n), currency="USD")
    buy = Event(
        id="buy", day=day, action="BUY", account="a", symbol="X", quantity=D(q), amount=D(n)
    )
    sale = buy.model_copy(update={"id": "sell", "action": "SELL", "quantity": D(q + 1)})
    base = Portfolio(currency="GBP", events=(buy,))
    with pytest.raises(OversellError):
        run_tax_lots(Portfolio(currency="GBP", events=(buy, sale)))
    assert run_tax_lots(base).tax[0].quantity == q
    good = sale.model_copy(update={"quantity": D(1)})
    ledger = run_tax_lots(Portfolio(currency="GBP", events=(buy, good)))
    assert sum(x.quantity for x in ledger.tax) + 1 == q
