# tax-calc-engine

[![Core](https://github.com/HasnainKhelil/tax-calc-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/HasnainKhelil/tax-calc-engine/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11–3.13-235575)
![License](https://img.shields.io/badge/license-MIT-067765)

**Answer two questions about a tax calculation. What changed the number? Could we have known it on the trade date?**

A Python library for replaying tax scenarios with dated rules. Each receipt includes the inputs, applied overrides, calculation steps and SHA-256 digests. Runs locally without a database or network calls.

> [!WARNING]
> Phase 2 research preview. All domestic and treaty packs are illustrative. See [review policy and limitations](DISCLAIMER.md) before using the results.

## Portfolio engines · 0.2

[Run the portfolio examples](PORTFOLIO.md) · [Inspect treaty data](tax_calc_engine/treaties) · [Review the tests](tests/test_portfolio.py)

| Decision | Python entry point | Result |
|---|---|---|
| Which shares were sold? | run_tax_lots | Dual ledgers, matched basis, wash deferrals and realized gains |
| What does a delayed refund cost? | simulate_after_tax_return | Cash today, reclaim value and annualized tax drag |
| Which loss expires first? | allocate_losses | Annual utilization and remaining balances |
| What remains after domestic top-up? | calculate_minimum_tax | ETR, QDMTT, residual top-up and CAMT scenarios |
| Why did the result move? | diff_scenarios | Replayable line-by-line attribution |

## Replay a withholding decision

Install from the repository with Python 3.11 or later.

```sh
git clone https://github.com/HasnainKhelil/tax-calc-engine.git
cd tax-calc-engine
python -m pip install .
```

```python
from datetime import date
from decimal import Decimal
from tax_calc_engine import Money, Request, calculate_tax, verify_audit_trail

trade = Request(
    jurisdiction="us",
    kind="dividend_wht",
    gross=Money(amount=Decimal("1000"), currency="USD"),
    facts=(("portfolio_uk_company", "yes"), ("lob", "pass"), ("ppt", "pass")),
)
result = calculate_tax(trade, date(2026, 12, 17))
assert verify_audit_trail(result)
for step in result.trace:
    print(step.priority_tier, step.output_amount)
print(result.model_dump_json(indent=2))
```

| Decision on the same $1,000 payment | Withholding | Why |
|---|---:|---|
| Domestic default | $300 | Statutory scenario |
| UK portfolio company claim | $150 | Provisional treaty rate |
| Missing W-8BEN-E | **$300** | Restore domestic rate |

Add `("w8bene", "valid")` to the facts and rerun. The last step drops out. Each step replaces the previous estimate. Only the final amount enters net proceeds.

## Select a calculation

| Pack | Kind | Input convention |
|---|---|---|
| UK 2026–27 | income | Annual gross, England, Wales or Northern Ireland. Assumes adjusted net income equals gross. |
| UK | dividend, gain | Provide prior_taxable after personal allowance. For dividends give the amount after any remaining personal allowance. For gains give net gains before annual exemption. |
| UK | badr, sdrt | Prequalified taxable gain within unused lifetime limit, or chargeable consideration. |
| Pakistan 2025–26 and 2026–27 | salary, dividend | Annual taxable salary or ordinary distribution. Provide atl for distributions. |
| Pakistan 2025–26 | deemed_income_tax | Previously determined taxable deemed income. |
| Pakistan 2026–27 | fund, debt_wht | Provide debt_share between 0 and 1 for eligible mixed funds. Debt input is qualifying gain. |
| Pakistan 2026–27 | listed_gain | Provide acquired (ISO date), atl and, for the 2022–24 cohort, holding_years including fractions. Default is a collection scenario. For recent Non-ATL assessments set basis to assessment and provide assessed_rate. |
| US 2026 | income_single, income_joint, income_head, income_separate | Ordinary taxable income including ordinary dividends and short gains. Joint includes qualifying surviving spouses. |
| US | gain_single, gain_joint, gain_head, gain_separate | Qualified dividends or eligible long gains. Set prior_taxable to ordinary taxable income. |
| US | dividend_wht | Foreign portfolio illustration above. A certified domestic w9 set to valid exits foreign withholding. |

### Dated evidence

```python
from datetime import date
from decimal import Decimal
from tax_calc_engine import Money, Request, calculate_tax

payment = Request(
    jurisdiction="pk",
    kind="dividend",
    gross=Money(amount=Decimal("1000"), currency="PKR"),
    history=(("atl", date(2026, 1, 1), "ATL"), ("atl", date(2026, 7, 1), "Non-ATL")),
)
assert calculate_tax(payment, date(2026, 6, 30)).net_tax == 150
assert calculate_tax(payment, date(2026, 7, 1)).net_tax == 300
```

The caller supplies the evidence. The engine uses the latest observation on or before the event. The optional third argument, knowledge_date, defaults to the event date. For restatements supply a later date and a path containing the original and revised packs. Revisions use identical effective periods with distinct enactment dates and versions. Missing coverage raises an error.

## Review the calculation

- [Rule packs](tax_calc_engine/packs) use the JSON subset of YAML. Quote dates and decimals. The [schema](schemas/pack.json) describes the closed expression vocabulary. Semantic validators also check arity, band continuity and precedence.
- Decimal operations run at 80 digits with explicit output rounding. Inputs accept up to 24 integer and 14 fractional digits. Supply an FX source, direction, factor and convention via Money.convert before mixing currencies.
- Audit hashes use RFC 8785 on JSON with decimal strings. Pack hashes cover original bytes. The demonstration treaty lives in the US pack and shares its file hash. The trace is stable across runs. The time-stamped receipt changes. Archive the receipt hash separately to detect replacement.
- [Golden cases](tests/golden.json) use country, kind, gross, facts and expected tax. For UK income of £50,000 the example taxes £37,430 at 20%, giving £7,486. For US single taxable income of $50,400 the first $12,400 contributes $1,240 and the next $38,000 contributes $4,560.

## Verify a checkout

```sh
python -m pip install -e ".[dev]"
python validate.py
ruff check
ruff format --check
mypy --strict tax_calc_engine tests validate.py
pytest -q --cov=tax_calc_engine --cov-branch
python -m build
```

Run `python validate.py --write` after an intentional model change. Review the schema diff and add boundary cases with primary citations before submitting a rule.

## Roadmap

Phase 3 adds FastAPI, CLI, batch processing and workpapers. Optional dependency groups reserve those environments. No service, filing adapter or CLI ships in this milestone.

[MIT license](LICENSE) · [Review policy](DISCLAIMER.md)
