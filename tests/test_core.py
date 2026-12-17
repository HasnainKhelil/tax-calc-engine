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
        visited = set()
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
