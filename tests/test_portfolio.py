import unittest
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from typing import Any

import tax_calc_engine as t
from tax_calc_engine.returns import TREATIES

DAY = date(2026, 6, 1)


def event(code: str, offset: int, action: str, n: int, amount: int, **fields: Any) -> t.Event:
    return t.Event.model_validate(
        {
            "id": code,
            "day": DAY + timedelta(days=offset),
            "action": action,
            "symbol": "ABC",
            "account": "a",
            "amount": D(amount),
            "quantity": D(n),
            **fields,
        }
    )


def lots(*events: t.Event, **fields: Any) -> t.Ledger:
    return t.run_tax_lots(t.Portfolio(currency="USD", events=events, **fields))


class LedgerTests(unittest.TestCase):
    def test_methods(self) -> None:
        low = event("a", -400, "BUY", 10, 100, book_amount=D(130))
        high = event("b", -40, "BUY", 10, 160)
        sale = event("s", 0, "SELL", 10, 250)
        results = {}
        for method, expected in [
            ("FIFO", 150),
            ("LIFO", 90),
            ("HIFO", 90),
            ("WEIGHTED_AVERAGE", 120),
            ("MINTAX", 150),
        ]:
            result = lots(low, high, sale, method=method)
            self.assertEqual(result.total, expected)
            self.assertEqual(result.book_gain, 120)
            self.assertTrue(t.verify_audit_trail(result))
            results[method] = result
        diff = t.diff_scenarios(results["FIFO"], results["HIFO"])
        self.assertEqual(diff.total, -60)
        self.assertEqual(diff.details[0].change, -60)
        self.assertTrue(t.verify_audit_trail(diff))
        chosen = sale.model_copy(update={"specific": (("b", D(3)), ("a", D(7)))})
        self.assertEqual(lots(low, high, chosen, method="SPECIFIC_ID").total, 132)

    def test_atomic(self) -> None:
        start = event("a", -10, "BUY", 5, 60)
        original = t.Portfolio(currency="USD", events=(start,))
        before = t.run_tax_lots(original)
        broken = original.model_copy(update={"events": (start, event("s", 0, "SELL", 6, 200))})
        with self.assertRaises(t.OversellError):
            t.run_tax_lots(broken)
        self.assertEqual(before.tax, t.run_tax_lots(original).tax)
        with self.assertRaises(t.OversellError):
            lots(
                start,
                event("s", 0, "SELL", 4, 20, specific=(("a", D(2)), ("missing", D(2)))),
                method="SPECIFIC_ID",
            )

    def test_random_conservation(self) -> None:
        rng = Random(26)
        for method in ("FIFO", "LIFO", "HIFO", "WEIGHTED_AVERAGE", "MINTAX"):
            for _ in range(25):
                a, b = rng.randrange(1, 200), rng.randrange(1, 200)
                sold = rng.randint(1, a + b)
                result = lots(
                    event("a", -300, "BUY", a, 900),
                    event("b", -1, "BUY", b, 100),
                    event("s", 0, "SELL", sold, 1200),
                    method=method,
                )
                self.assertEqual(sum(x.quantity for x in result.tax), a + b - sold)
                self.assertEqual(sum(m.quantity for m in result.tax_matches), sold)
                self.assertEqual(
                    round(
                        sum(x.basis for x in result.tax)
                        + sum(m.basis for m in result.tax_matches),
                        8,
                    ),
                    1000,
                )

    def test_wash(self) -> None:
        sale = event("sell", 0, "SELL", 10, 60)
        history = [
            event("a", -400, "BUY", 10, 100),
            event("b", -30, "BUY", 3, 30, account="b"),
            sale,
            event("foreign", 1, "BUY", 5, 50, entity="other"),
            event("c", 30, "BUY", 4, 40, custodian="z"),
        ]
        result = lots(*history, event("d", 31, "BUY", 3, 30), wash_sales=True)
        self.assertEqual(result.total, -12)
        self.assertEqual(result.book_gain, -40)
        self.assertEqual([w.disallowed for w in result.wash], [12, 16])
        self.assertEqual(result.tax[0].held_from, DAY - timedelta(days=430))
        self.assertEqual(result.provisional, ())
        self.assertEqual(lots(*history[:3], wash_sales=True).provisional, ("sell",))
        self.assertTrue(t.verify_audit_trail(result))
        part = lots(history[0], sale, event("z", 2, "BUY", 12, 120), wash_sales=True)
        self.assertEqual([x.basis for x in part.tax], [140, 20])
        self.assertFalse(t.verify_audit_trail(part.model_copy(update={"tax": ()})))

    def test_hmrc(self) -> None:
        r = lots(
            event("old", -60, "BUY", 20, 200),
            event("s", 0, "SELL", 10, 200),
            event("today", 0, "BUY", 2, 30),
            event("later", 30, "BUY", 6, 72),
            event("next", 30, "SELL", 3, 48),
            method="HMRC_S104",
        )
        self.assertEqual(
            [(x.method, x.quantity) for x in r.tax_matches],
            [("SAME_DAY", 2), ("BED_30", 3), ("S104", 5), ("SAME_DAY", 3)],
        )
        self.assertEqual(r.total, 96)
        self.assertTrue(t.verify_audit_trail(r))

    def test_actions(self) -> None:
        result = lots(
            event("a", -6, "DRIP", 10, 100),
            event("split", -5, "SPLIT", 0, 0, ratio=D(2)),
            event(
                "spin", -4, "SPINOFF", 0, 0, target="DEF", ratio=D("0.5"), allocation=D("0.25")
            ),
            event("roc", -3, "ROC", 0, 90),
            event("m", -1, "MERGER", 0, 0, target="XYZ", ratio=D("0.5")),
        )
        self.assertEqual(
            [(x.symbol, x.quantity, x.basis) for x in result.tax],
            [("XYZ", 10, 0), ("DEF", 10, 25)],
        )
        self.assertEqual(result.total, 15)
        self.assertTrue(t.verify_audit_trail(result))


class PolicyTests(unittest.TestCase):
    def test_losses(self) -> None:
        v = t.Vintage(
            id="v",
            entity="a",
            bucket="capital",
            year=2025,
            amount=D(90),
            expires=date(2030, 1, 1),
            carry_back=1,
        )
        prior = v.model_copy(
            update={
                "id": "p",
                "year": 2022,
                "expires": date(2026, 12, 31),
                "amount": D(40),
                "carry_back": 0,
            }
        )
        claim = t.Claim(entity="a", bucket="capital", day=DAY, income=D(100), cap=D("0.5"))
        back = claim.model_copy(update={"day": date(2024, 12, 31)})
        req = t.LossPlan(currency="USD", vintages=(v, prior), claims=(claim, back))
        r = t.allocate_losses(req)
        self.assertEqual(
            [(x.vintage, x.amount, x.direction) for x in r.uses],
            [("p", 40, "forward"), ("v", 10, "forward"), ("v", 50, "back")],
        )
        self.assertEqual(r.total, 100)
        self.assertTrue(t.verify_audit_trail(r))
        with self.assertRaises(ValueError):
            t.allocate_losses(req.model_copy(update={"claims": (claim, claim)}))

    def test_returns(self) -> None:
        flow = t.Cashflow(
            issuer_country="us",
            investor_domicile="uk",
            entity_type="corporate",
            income_type="dividend",
            currency="USD",
            as_of_date=DAY,
            capital=D(10000),
            gross_return=D(1200),
            distribution=D(1000),
            statutory_rate=D("0.3"),
            eligible=True,
            documented=True,
            lob=True,
            ppt=True,
            transaction_tax=D(5),
            investor_tax=D(50),
            fx_attribution=D(10),
        )
        base = t.simulate_after_tax_return(flow.model_copy(update={"lob": False}))
        source = t.simulate_after_tax_return(flow)
        reclaim = t.simulate_after_tax_return(
            flow.model_copy(
                update={
                    "method": "standard_reclaim",
                    "discount_rate": D("0.10"),
                    "lag_days": 365,
                }
            )
        )
        self.assertEqual(base.total, 855)
        self.assertEqual(source.total, 1005)
        self.assertEqual(reclaim.cash_today, 855)
        self.assertEqual(reclaim.total, D("991.36"))
        self.assertEqual(reclaim.recovery_bps, D("136.36"))
        self.assertEqual(reclaim.drag_bps, D("218.64"))
        self.assertTrue(t.verify_audit_trail(t.diff_scenarios(base, reclaim)))
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "route.yaml"
            f.write_bytes((TREATIES / "us_uk.yaml").read_bytes() + b" ")
            self.assertFalse(t.verify_audit_trail(source, path=Path(tmp)))
        for update in ({"entity_type": "pension"}, {"income_type": "interest"}):
            self.assertEqual(
                t.simulate_after_tax_return(flow.model_copy(update=update)).total, 1155
            )
        self.assertIsNone(
            t.simulate_after_tax_return(
                flow.model_copy(update={"knowledge_date": date(2000, 1, 1)})
            ).method
        )

    def test_floor(self) -> None:
        req = t.Minimum(
            start=DAY,
            currency="USD",
            globe_income=D(1000),
            covered_taxes=D(100),
            domestic=True,
            qdmtt_amount=D(25),
            upe=True,
            upe_jurisdiction=True,
        )
        normal = t.calculate_minimum_tax(req)
        self.assertEqual(normal.total, 50)
        self.assertEqual(normal.etr, D("0.1"))
        for changes in (
            {"collection": "UTPR"},
            {"sbs": True},
            {"simplified_etr": True, "start": date(2027, 1, 1)},
        ):
            r = t.calculate_minimum_tax(req.model_copy(update=changes))
            self.assertEqual(r.total, 25)
            self.assertTrue(t.verify_audit_trail(r))
        with self.assertRaises(ValueError):
            t.calculate_minimum_tax(req.model_copy(update={"simplified_etr": True}))
        self.assertIsNone(
            t.calculate_minimum_tax(req.model_copy(update={"globe_income": D(0)})).etr
        )
        billion = D(10) ** 9
        for extra, tax in [(0, 0), (1, 50)]:
            camt = req.model_copy(
                update={
                    "afsi_history": (billion, billion, billion + extra),
                    "current_afsi": D(1000),
                    "regular_tax": D(100),
                }
            )
            self.assertEqual(t.calculate_minimum_tax(camt).total, 50 + tax)

    def test_tax_diff(self) -> None:
        req = t.Request(
            jurisdiction="pk",
            kind="dividend",
            gross=t.Money(amount=D(100), currency="PKR"),
            facts=(("atl", "ATL"),),
        )
        result = t.diff_scenarios(
            t.calculate_tax(req, DAY),
            t.calculate_tax(req.model_copy(update={"facts": (("atl", "Non-ATL"),)}), DAY),
        )
        self.assertEqual(result.total, 15)
        self.assertTrue(t.verify_audit_trail(result))
