# Portfolio research guide

All examples run on the 0.2 checkout with `python -m pip install .`. Supply money and quantities as Decimal in Python, or decimal strings in JSON. Every input describes a single reporting currency. Amounts are **totals**, including any capitalized acquisition costs or netted disposal fees. Convert externally before importing mixed-currency histories.

## Reconcile two books

```python
from datetime import date
from decimal import Decimal as D
from tax_calc_engine import Event, Portfolio, run_tax_lots, diff_scenarios, verify_audit_trail

events = (
    Event(
        id="A",
        day=date(2024, 1, 1),
        symbol="ABC",
        account="main",
        action="BUY",
        quantity=D("10"),
        amount=D("100"),
        book_amount=D("130"),
    ),
    Event(
        id="B",
        day=date(2026, 1, 1),
        symbol="ABC",
        account="main",
        action="BUY",
        quantity=D("10"),
        amount=D("160"),
    ),
    Event(
        id="S",
        day=date(2026, 6, 1),
        symbol="ABC",
        account="main",
        action="SELL",
        quantity=D("10"),
        amount=D("250"),
    ),
)
fifo = run_tax_lots(Portfolio(currency="USD", events=events))
hifo = run_tax_lots(Portfolio(currency="USD", events=events, method="HIFO"))
delta = diff_scenarios(fifo, hifo)
assert fifo.book_gain == hifo.book_gain == 120
assert fifo.total == 150 and hifo.total == 90
assert delta.total == -60 and verify_audit_trail(delta)
print(delta.details)
```

BOOK uses FIFO and optional book_amount. TAX uses the selected method. The total is realized gain after deferrals, **not tax payable**. Input order breaks same-day ties. Each disposal must be covered by physical inventory in that entity, custodian, account and security. Use stable globally unique event IDs. A rejected batch returns no partial ledger.

| Method | Selection |
|---|---|
| FIFO / LIFO | Oldest / newest eligible purchases first |
| HIFO | Highest basis per unit first |
| MINTAX | Lowest marginal tax cost per unit given short_rate and long_rate. No portfolio-wide optimizer or automatic wash-sale forecasting. |
| SPECIFIC_ID | Set specific on each sale, e.g. `(("B", D(3)), ("A", D(7)))`. |
| WEIGHTED_AVERAGE | Account-level moving average. |
| HMRC_S104 | Same-day reservations, then purchases in the following 30 days, then average pooled basis. Pool by entity and symbol across accounts. |

Pass complete histories including the look-ahead window. Set through to the last fully observed date. Sales with less than 30 days of subsequent evidence are marked provisional when UK or wash matching is enabled. For UK matching, supply eligible UK-resident acquisitions only, normalize corporate actions beforehand, and use BOOK for physical balances. TAX lots represent identification units. Same-day sales are processed in supplied order.

For US wash modeling set wash_sales=True. Use a common symbol for substantially identical securities across all included accounts of the same entity. A replacement unit absorbs one loss at most. Only unsold prior units and subsequent buys within 30 calendar days qualify. The result shows disallowed loss and holding-period transfer. Retirement accounts, related parties, short sales, options and complex reorganizations need separate treatment.

| Action | Event fields |
|---|---|
| DRIP | Reinvested quantity and acquisition cost. Report dividend income separately. |
| SPLIT | New units per old unit in ratio. Fractional ratios model reverse splits. |
| ROC | Total cash distribution. Excess over basis becomes gain. |
| MERGER | New symbol in target and exchange ratio. Assumes tax-neutral exchange. |
| SPINOFF | Child target, quantity ratio and fraction of parent basis in allocation. |

Send one action per affected account. No cash boot or cash in lieu. Corporate actions affecting unresolved wash claims require prior normalization.

## Test the cost of delayed treaty relief

```python
from datetime import date
from decimal import Decimal as D
from tax_calc_engine import Cashflow, simulate_after_tax_return, diff_scenarios

terms = dict(
    issuer_country="us",
    investor_domicile="uk",
    entity_type="corporate",
    income_type="dividend",
    currency="USD",
    as_of_date=date(2026, 12, 17),
    capital=D(10000),
    gross_return=D(1200),
    distribution=D(1000),
    statutory_rate=D("0.30"),
    eligible=True,
    documented=True,
    lob=True,
    ppt=True,
)
now = simulate_after_tax_return(Cashflow(**terms))
later = simulate_after_tax_return(
    Cashflow(**terms, method="standard_reclaim", lag_days=365, discount_rate=D("0.10"))
)
assert later.cash_today == 900 and later.reclaim_face == 150
assert later.total == D("1036.36")
assert diff_scenarios(now, later).total == D("-13.64")
```

Gross return includes the distribution. The bridge adds supplied FX attribution and subtracts statutory WHT, investor tax and transaction taxes. It credits relief at source or the discounted reclaim once. Present value uses annual effective discounting on ACT/365. Drag and recovery use simple annualization on capital. Quick refunds and standard reclaims use explicit lag assumptions.

The [matrix](tax_calc_engine/treaties/us_uk.yaml) covers six illustrative US-to-UK routes for ordinary dividends and eligible interest. Corporate dividend rows assume portfolio holdings below the direct participation threshold. Pension exemptions require independent eligibility checks. No automatic entitlement determination. A missing route or failed gate retains statutory withholding. Eligibility, documents, LOB, PPT and optional eTRC / intermediary evidence are caller assertions. The PPT control is a scenario screen. Supply a directory of validated matrices via path for another policy version. The engine resolves the latest eligible enactment by knowledge_date.

## Carry losses and test a minimum tax

```python
from datetime import date
from decimal import Decimal as D
from tax_calc_engine import (
    Claim,
    LossPlan,
    Vintage,
    Minimum,
    allocate_losses,
    calculate_minimum_tax,
)

v = Vintage(
    id="2025-A",
    entity="A",
    bucket="capital",
    year=2025,
    amount=D(90),
    expires=date(2030, 12, 31),
)
claim = Claim(entity="A", bucket="capital", day=date(2026, 12, 31), income=D(100), cap=D("0.5"))
losses = allocate_losses(LossPlan(currency="USD", vintages=(v,), claims=(claim,)))
assert losses.total == 50 and losses.balances[0][1] == 40

tax = calculate_minimum_tax(
    Minimum(
        start=date(2026, 1, 1),
        currency="USD",
        globe_income=D(1000),
        covered_taxes=D(100),
        domestic=True,
        qdmtt_amount=D(25),
        collection="UTPR",
        upe=True,
        upe_jurisdiction=True,
    )
)
assert tax.etr == D("0.1") and tax.gross_topup == 50 and tax.total == 25
```

Losses consume earliest expiry, then oldest vintage. Supply one claim per year, entity, bucket and fence, in desired priority order. Set carry_back on the originating vintage for earlier claims. Same-year offsets are outside this carry schedule. Balances retain unused expired amounts for reconciliation. Ordinary, capital and ring_fenced pools remain separate.

Minimum-tax inputs represent one jurisdiction. The simplified floor uses positive GloBE income less exclusion and a 15% rate gap. Domestic mode defaults to the full estimated top-up unless qdmtt_amount is supplied. SbS and simplified ETR flags assume confirmed qualification. UPE affects only UTPR for the UPE jurisdiction. The scenario supports simplified ETR from 2027. Domestic tax remains intact. Optional CAMT uses USD, the prior three annual AFSI amounts or an existing applicable status, current AFSI, regular tax and supplied credit. No consolidated group determination, deferred tax recapture, losses, transition adjustments or automatic interaction between CAMT and covered taxes.

## Review and replay

All phase-two results include input_json, dated receipt, canonical trace and input hashes, total and component lines. Serialize with model_dump_json and reload with the result class's model_validate_json. Pass the same treaty directory when verifying custom data. Preserve the original bytes and trusted digest outside the calculation process. Differences use right minus left by stable line ID. Compare the same economic scope. The engine checks currency and operation but cannot establish whether two portfolios are economically comparable.

### Primary references

- [HMRC share identification](https://www.gov.uk/hmrc-internal-manuals/capital-gains-manual/cg51555)
- [IRS Publication 550](https://www.irs.gov/publications/p550)
- [US–UK tax convention, Articles 10, 11 and 23](https://www.gov.uk/government/publications/usa-tax-treaties/2001-uk-usa-double-taxation-convention-as-amended-by-the-2002-protocol-in-force)
- [OECD Side-by-Side package](https://www.oecd.org/content/dam/oecd/en/events/2026/01/global-minimum-tax--understanding-the-side-by-side-package/presentation-side-by-side-package-webinar-january-2026.pdf)
- [IRS CAMT overview](https://www.irs.gov/about-irs/new-simplified-method-for-determining-status-for-corporate-alternative-minimum-tax)

[Research limitations](DISCLAIMER.md)
