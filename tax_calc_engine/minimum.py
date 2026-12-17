"""Policy scenarios, with qualification determined outside the arithmetic engine."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field

from .domain import Currency, Model, Number
from .records import ZERO, Line, Record, cash, precise, record, seal


class Minimum(Model):
    start: date
    currency: Currency
    globe_income: Number
    covered_taxes: Number = Field(ge=0)
    exclusion: Number = Field(default=ZERO, ge=0)
    domestic: bool = False
    qdmtt_amount: Number | None = Field(default=None, ge=0)
    collection: Literal["IIR", "UTPR"] = "IIR"
    sbs: bool = False
    upe: bool = False
    upe_jurisdiction: bool = False
    simplified_etr: bool = False
    afsi_history: tuple[Number, Number, Number] | None = None
    current_afsi: Number | None = None
    regular_tax: Number = Field(default=ZERO, ge=0)
    camt_credit: Number = Field(default=ZERO, ge=0)
    already_applicable: bool = False


class MinimumResult(Record):
    etr: Decimal | None
    gross_topup: Decimal
    safe_harbour: str | None
    applicable: bool


@precise
def calculate_minimum_tax(
    request: Minimum, *, timestamp: datetime | None = None
) -> MinimumResult:
    q = request
    if ((q.sbs or q.upe) and q.start.year < 2026) or (q.simplified_etr and q.start.year < 2027):
        raise ValueError("Policy election outside supported years")
    if q.qdmtt_amount is not None and not q.domestic:
        raise ValueError("Enable domestic tax to specify its amount")
    rate = Decimal("0.15")
    etr = q.covered_taxes / q.globe_income if q.globe_income > 0 else None
    topup = (
        cash(max(ZERO, rate - etr) * max(ZERO, q.globe_income - q.exclusion))
        if etr is not None
        else ZERO
    )
    domestic = (
        (cash(q.qdmtt_amount) if q.qdmtt_amount is not None else topup) if q.domestic else ZERO
    )
    reason = None
    if q.sbs:
        reason = "SbS"
    elif q.simplified_etr:
        reason = "Simplified ETR"
    elif q.upe and q.upe_jurisdiction and q.collection == "UTPR":
        reason = "UPE"
    residual = ZERO if reason else max(ZERO, topup - domestic)
    camt = ZERO
    applicable = False
    if (
        q.current_afsi is not None
        or q.afsi_history is not None
        or q.already_applicable
        or q.camt_credit
        or q.regular_tax
    ):
        if (
            q.currency != "USD"
            or q.current_afsi is None
            or (not q.afsi_history and not q.already_applicable)
            or q.start.year < 2023
        ):
            raise ValueError(
                "CAMT requires USD, current AFSI and status or three previous periods"
            )
        applicable = q.already_applicable or sum(q.afsi_history or (), ZERO) > Decimal(
            3000000000
        )
        if applicable:
            camt = cash(max(ZERO, q.current_afsi * rate - q.camt_credit - q.regular_tax))
    lines = [
        Line(
            key="QDMTT",
            amount=domestic,
            explanation="Domestic floor before international relief",
        ),
        Line(
            key=q.collection,
            amount=residual,
            explanation=reason or "Residual after domestic credit",
        ),
        Line(
            key="CAMT",
            amount=camt,
            explanation="Increment above regular tax and supplied credit",
        ),
    ]
    result = record(q, "minimum", q.currency, lines, domestic + residual + camt, timestamp)
    return seal(
        MinimumResult(
            **result.model_dump(),
            etr=etr,
            gross_topup=topup,
            safe_harbour=reason,
            applicable=applicable,
        )
    )
