"""One income event in reporting currency. Eligibility is always explicit."""

from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from .domain import Currency, Model, Number, Text
from .records import ONE, ZERO, Line, Record, cash, precise, record, seal
from .rules import decode

TREATIES = Path(__file__).with_name("treaties")
Entity = Literal["individual", "corporate", "pension", "sovereign", "ucits", "fund", "charity"]
Income = Literal["dividend", "interest"]
Relief = Literal["relief_at_source", "quick_refund", "standard_reclaim", "exempt"]
Ratio = Annotated[Number, Field(ge=0, le=1)]


class Route(Model):
    issuer_country: Text
    investor_domicile: Text
    entity_type: Entity
    income_type: Income

    def key(self) -> tuple[str, ...]:
        return self.issuer_country, self.investor_domicile, self.entity_type, self.income_type


class TreatyRow(Route):
    rate: Ratio
    relief_method: Relief
    etrc_present: bool
    cfi_intermediary: bool


class Treaty(Model):
    jurisdiction: Text
    tax_year: Text
    version: Text
    effective_from: date
    effective_to: date
    enacted_date: date
    currency: Currency
    authority: Text
    statutory_citation: Text
    source_url: Annotated[str, Field(pattern=r"^https://\S+$")]
    last_verified: date
    verification_status: Literal["illustrative", "community_verified", "adviser_reviewed"]
    rows: tuple[TreatyRow, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check(self) -> Self:
        if not self.effective_from <= self.effective_to < date.max or self.enacted_date > min(
            self.last_verified, self.effective_to
        ):
            raise ValueError("Invalid treaty dates")
        if len({r.key() for r in self.rows}) != len(self.rows) or any(
            r.issuer_country != self.jurisdiction or (r.relief_method == "exempt" and r.rate)
            for r in self.rows
        ):
            raise ValueError("Invalid or duplicate treaty row")
        return self


class Cashflow(Route):
    as_of_date: date
    knowledge_date: date | None = None
    currency: Currency
    capital: Number = Field(gt=0)
    gross_return: Number
    distribution: Number = Field(ge=0)
    statutory_rate: Ratio
    investor_tax: Number = Field(default=ZERO, ge=0)
    transaction_tax: Number = Field(default=ZERO, ge=0)
    fx_attribution: Number = ZERO
    holding_days: int = Field(default=365, gt=0)
    discount_rate: Number = Field(default=ZERO, ge=0)
    lag_days: int = Field(default=0, ge=0, le=36500)
    method: Relief | None = None
    eligible: bool = False
    documented: bool = False
    lob: bool = False
    ppt: bool = False
    etrc_present: bool = False
    cfi_intermediary: bool = False


class ReturnResult(Record):
    method: Relief | None
    treaty_version: str | None
    citation: str | None
    reclaim_face: Decimal
    cash_today: Decimal
    drag_bps: Decimal
    recovery_bps: Decimal


def resolve_treaty(q: Cashflow, path: Path) -> tuple[Treaty, TreatyRow, str] | None:
    matches = []
    for file in sorted(path.glob("*.yaml")):
        raw = file.read_bytes()
        pack = Treaty.model_validate_json(decode(raw))
        if pack.effective_from <= q.as_of_date <= pack.effective_to and pack.enacted_date <= (
            q.knowledge_date or q.as_of_date
        ):
            for row in pack.rows:
                if row.key() == q.key():
                    if pack.currency != q.currency:
                        raise ValueError("Convert to treaty currency")
                    matches.append((pack, row, sha256(raw).hexdigest()))
    if not matches:
        return None
    if len({(p.effective_from, p.effective_to) for p, _, _ in matches}) != 1 or len(
        {p.enacted_date for p, _, _ in matches}
    ) != len(matches):
        raise ValueError("Ambiguous treaty versions")
    return max(matches, key=lambda x: x[0].enacted_date)


@precise
def simulate_after_tax_return(
    request: Cashflow, *, path: Path = TREATIES, timestamp: datetime | None = None
) -> ReturnResult:
    q = request
    hit = resolve_treaty(q, path)
    method = None
    fingerprint = None
    citation = None
    version = None
    statutory = cash(q.distribution * q.statutory_rate)
    relief = ZERO
    face = ZERO
    reason = "No covered route. Domestic withholding retained."
    if hit:
        pack, row, fingerprint = hit
        citation = pack.statutory_citation
        version = pack.version
        reason = "Eligibility or documentation incomplete. Domestic withholding retained."
        if (
            q.eligible
            and q.documented
            and q.lob
            and q.ppt
            and (not row.etrc_present or q.etrc_present)
            and (not row.cfi_intermediary or q.cfi_intermediary)
        ):
            method = q.method or row.relief_method
            if method == "exempt" and row.rate:
                raise ValueError("This row is not exempt")
            savings = max(ZERO, statutory - cash(q.distribution * row.rate))
            if method in ("quick_refund", "standard_reclaim"):
                face = savings
            else:
                relief = savings
            reason = f"{version} via {method}"
    npv = cash(face / (ONE + q.discount_rate) ** (Decimal(q.lag_days) / 365))
    gross = cash(q.gross_return)
    investor = cash(q.investor_tax)
    transaction = cash(q.transaction_tax)
    fx = cash(q.fx_attribution)
    today = gross - statutory + relief - investor - transaction + fx
    net = today + npv
    annual = Decimal(3650000) / q.holding_days / q.capital
    entries: list[tuple[str, Decimal, str]] = [
        ("gross", gross, "Gross return including distribution"),
        ("statutory", -statutory, f"Domestic rate {q.statutory_rate}"),
        ("source", relief, reason),
        ("reclaim", npv, f"Face {face} discounted over {q.lag_days} days"),
        ("investor", -investor, "Investor income or gains tax"),
        ("transaction", -transaction, "Transaction taxes including SDRT"),
        ("fx", fx, "Supplied FX attribution"),
    ]
    lines = [Line(key=k, amount=v, explanation=s) for k, v, s in entries]
    base = record(q, "returns", q.currency, lines, net, timestamp, fingerprint)
    return seal(
        ReturnResult(
            **base.model_dump(),
            method=method,
            treaty_version=version,
            citation=citation,
            reclaim_face=face,
            cash_today=today,
            drag_bps=cash((gross + fx - net) * annual),
            recovery_bps=cash((relief + npv) * annual),
        )
    )
