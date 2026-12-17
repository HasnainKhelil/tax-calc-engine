import json
import unittest
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from tax_calc_engine import (
    FX,
    Money,
    Quantity,
    Rate,
    Request,
    TaxResult,
    calculate_tax,
    verify_audit_trail,
)
from tax_calc_engine.rules import PACKS, Expr, catalogue, parse

DAY = date(2026, 12, 17)
USD = Money(amount=Decimal(1000), currency="USD")
REQ = Request(jurisdiction="us", kind="income_single", gross=USD, fees=Decimal(5))


class Core(unittest.TestCase):
    def test_golden(self) -> None:
        currencies = {"uk": "GBP", "us": "USD", "pk": "PKR"}
        visited: set[tuple[str, str]] = set()
        for country, kind, value, facts, expected in json.loads(
            Path(__file__).with_name("golden.json").read_text()
        ):
            with self.subTest(kind=kind, facts=facts):
                req = Request(
                    jurisdiction=country,
                    kind=kind,
                    gross=Money(amount=Decimal(value), currency=currencies[country]),
                    facts=tuple(facts.items()),
                )
                result = calculate_tax(req, DAY)
                self.assertEqual(result.net_tax, Decimal(expected))
                self.assertEqual(result.tie_out, "PASS")
                self.assertTrue(
                    verify_audit_trail(TaxResult.model_validate_json(result.model_dump_json()))
                )
                visited.update((s.rule_version, s.rule_id) for s in result.trace)
        self.assertEqual(
            visited,
            {
                (p.version, r.rule_id)
                for p, _ in catalogue()
                if p.effective_from <= DAY <= p.effective_to
                for r in p.rules
            },
        )

    def test_history(self) -> None:
        req = Request(
            jurisdiction="pk",
            kind="dividend",
            gross=Money(amount=Decimal(1000), currency="PKR"),
            history=(("atl", date(2026, 1, 1), "ATL"), ("atl", date(2026, 7, 1), "Non-ATL")),
        )
        self.assertEqual(calculate_tax(req, date(2026, 6, 30)).net_tax, 150)
        self.assertEqual(calculate_tax(req, date(2026, 7, 1)).net_tax, 300)
        with self.assertRaises(ValueError):
            calculate_tax(req, DAY, date(2026, 5, 1))
        for kind, expected in [("salary", 0), ("deemed_income_tax", 200)]:
            self.assertEqual(
                calculate_tax(req.model_copy(update={"kind": kind}), date(2026, 6, 30)).net_tax,
                expected,
            )

    def test_restatement(self) -> None:
        raw = (PACKS / "us_irs_2026.yaml").read_bytes()
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "v1.yaml").write_bytes(raw)
            d = json.loads(raw)
            d.update(version="v2", enacted_date="2026-06-01")
            d["rules"][0]["formula"]["bands"][0]["rate"] = "0.11"
            (path / "v2.yaml").write_text(json.dumps(d))
            event = date(2026, 2, 1)
            old = calculate_tax(REQ, event, path=path)
            self.assertEqual(old.net_tax, 100)
            self.assertEqual(calculate_tax(REQ, event, DAY, path=path).net_tax, 110)
            (path / "v1.yaml").write_bytes(raw + b" ")
            self.assertFalse(verify_audit_trail(old, path=path))
            for start in ("2026-05-01", "2027-01-02"):
                d.update(effective_from=start, effective_to="2027-12-31")
                (path / "v2.yaml").write_text(json.dumps(d))
                with self.assertRaises(ValueError):
                    catalogue(path)

    def test_replay(self) -> None:
        r = calculate_tax(REQ, DAY)
        self.assertEqual(r.net_proceeds, 895)
        with localcontext() as ctx:
            ctx.prec = 3
            self.assertEqual(r.trace_hash, calculate_tax(REQ, DAY).trace_hash)
        for key in ("trace_hash", "pack_hash", "input_hash", "receipt_hash", "engine_version"):
            self.assertFalse(verify_audit_trail(r.model_copy(update={key: "forged"})))
        forged = r.model_copy(update={"net_tax": Decimal(0), "net_proceeds": Decimal(995)})
        self.assertFalse(
            verify_audit_trail(forged.model_copy(update={"receipt_hash": forged.checksum()}))
        )

    def test_decimal(self) -> None:
        for invalid in (0.1, "0.1", True, Decimal("NaN")):
            with self.assertRaises(ValueError):
                Rate.model_validate({"value": invalid})
        with self.assertRaises(ValueError):
            Quantity(value=Decimal(-1))
        fx = FX(
            source="fixture", base="USD", quote="GBP", convention="spot", factor=Decimal("0.8")
        )
        gbp = USD.convert(fx)
        self.assertEqual(gbp.amount, 800)
        with self.assertRaises(ValueError):
            USD + gbp
        with self.assertRaises(ValueError):
            calculate_tax(REQ.model_copy(update={"gross": gbp}), DAY)

    def test_loader(self) -> None:
        for raw in [
            b"a: 1\na: 2",
            b"a: &x [1]\nb: *x",
            b"a: !!python/object:foo {}",
            b"a: 1.2",
        ]:
            with self.assertRaises(ValueError):
                parse(raw)
        for expr in [
            {"op": "import"},
            {"op": "constant", "value": "NaN"},
            {"op": "mul"},
            {"op": "not", "args": [{"op": "gross"}]},
        ]:
            with self.assertRaises(ValueError):
                Expr.model_validate_json(json.dumps(expr))
        for lower in ["12000", "13000"]:
            data = json.loads((PACKS / "us_irs_2026.yaml").read_bytes())
            data["rules"][0]["formula"]["bands"][1]["lower"] = lower
            with self.assertRaises(ValueError):
                parse(json.dumps(data).encode())

    def test_documentation(self) -> None:
        facts = {"portfolio_uk_company": "yes", "w8bene": "valid", "lob": "pass", "ppt": "pass"}
        for key in ("lob", "ppt", "w8bene"):
            doc = facts | {key: "fail"}
            req = Request(
                jurisdiction="us", kind="dividend_wht", gross=USD, facts=tuple(doc.items())
            )
            result = calculate_tax(req, DAY)
            self.assertEqual([s.output_amount for s in result.trace], [300, 150, 300])
            self.assertEqual(result.treaty_hash, result.pack_hash)
        with self.assertRaises(ValueError):
            calculate_tax(
                Request(
                    jurisdiction="us",
                    kind="dividend_wht",
                    gross=USD,
                    facts=(("w9", "valid"), ("w8bene", "valid")),
                ),
                DAY,
            )

    def test_boundaries(self) -> None:
        for country, kind, ccy, thresholds in [
            ("us", "income_single", "USD", [12400, 50400, 105700, 201775, 256225, 640600]),
            ("uk", "income", "GBP", [12570, 50270, 100000, 125140]),
            (
                "pk",
                "salary",
                "PKR",
                [600000, 1200000, 2200000, 3200000, 4100000, 5600000, 7000000],
            ),
        ]:
            for threshold in thresholds:
                taxes: list[Decimal] = []
                for delta in ("-0.01", "0", "0.01"):
                    gross = Money(amount=Decimal(threshold) + Decimal(delta), currency=ccy)
                    taxes.append(
                        calculate_tax(
                            Request(jurisdiction=country, kind=kind, gross=gross), DAY
                        ).net_tax
                    )
                self.assertEqual(taxes, sorted(taxes))

    def test_acquisitions(self) -> None:
        gross = Money(amount=Decimal(1000), currency="PKR")
        for acquired, years, tax in [
            ("2013-06-30", "13", 0),
            ("2013-07-01", "13", 125),
            ("2022-07-01", "4.46", 50),
            ("2023-01-01", "3.96", 75),
            ("2024-06-30", "2.47", 100),
            ("2024-07-01", "2.47", 150),
        ]:
            req = Request(
                jurisdiction="pk",
                kind="listed_gain",
                gross=gross,
                facts=(("atl", "ATL"), ("acquired", acquired), ("holding_years", years)),
            )
            self.assertEqual(calculate_tax(req, DAY).net_tax, tax)
        for kind, facts in [
            ("listed_gain", {"acquired": "2024-01-01"}),
            ("listed_gain", {"acquired": "2027-01-01", "atl": "ATL"}),
            ("fund", {"debt_share": "1.1"}),
            ("fund", {"debt_share": "NaN"}),
            ("dividend", {"atl": "unknown"}),
            ("dividend", {}),
            ("unknown", {}),
        ]:
            with self.assertRaises(ValueError):
                calculate_tax(
                    Request(
                        jurisdiction="pk", kind=kind, gross=gross, facts=tuple(facts.items())
                    ),
                    DAY,
                )

    def test_rounding(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            data = json.loads((PACKS / "us_irs_2026.yaml").read_bytes())
            f = path / "example.yaml"
            for mode, expected in [
                ("HALF_UP", "1.01"),
                ("HALF_EVEN", "1.00"),
                ("FLOOR", "1.00"),
                ("CEILING", "1.01"),
            ]:
                data["rules"][0].update(
                    rounding_mode="ROUND_" + mode, formula={"op": "constant", "value": "1.005"}
                )
                f.write_text(json.dumps(data))
                self.assertEqual(calculate_tax(REQ, DAY, path=path).net_tax, Decimal(expected))

    def test_json(self) -> None:
        with self.assertRaises(ValueError):
            Money.model_validate_json('{"amount":1.01,"currency":"USD"}')
        with self.assertRaises(ValueError):
            Money.model_validate_json('{"amount":"1.01","currency":"USD","unknown":1}')
        self.assertEqual(Money.model_validate_json(USD.model_dump_json()), USD)
