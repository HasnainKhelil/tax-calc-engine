"""Explicit carry policy. A schedule consumes each loss once, in input claim order."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Self

from pydantic import Field, model_validator

from .domain import Currency, Model, Number, Text
from .records import ONE, ZERO, Line, Record, precise, record, seal

Bucket = Literal["ordinary", "capital", "ring_fenced"]


class Pool(Model):
    entity: Text
    bucket: Bucket
    fence: Text | None = None

    @model_validator(mode="after")
    def check(self) -> Self:
        if (self.bucket == "ring_fenced") != (self.fence is not None):
            raise ValueError("A ring-fenced loss requires a matching activity")
        return self


class Vintage(Pool):
    id: Text
    year: int = Field(ge=1, le=9999)
    expires: date
    amount: Number = Field(ge=0)
    carry_back: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def dates(self) -> Self:
        if self.expires.year < self.year:
            raise ValueError("Expiry precedes origin")
        return self


class Claim(Pool):
    day: date
    income: Number = Field(ge=0)
    cap: Number = Field(default=ONE, ge=0, le=1)


class LossPlan(Model):
    currency: Currency
    vintages: tuple[Vintage, ...]
    claims: tuple[Claim, ...]


class Use(Model):
    vintage: str
    day: date
    amount: Decimal
    direction: Literal["back", "forward"]


class LossResult(Record):
    uses: tuple[Use, ...]
    balances: tuple[tuple[str, Decimal], ...]


@precise
def allocate_losses(request: LossPlan, *, timestamp: datetime | None = None) -> LossResult:
    balances = {v.id: v.amount for v in request.vintages}
    if len(balances) != len(request.vintages):
        raise ValueError("Duplicate vintage")
    keys = set()
    uses = []
    lines = []
    for c in request.claims:
        key = (c.entity, c.bucket, c.fence, c.day.year)
        if key in keys:
            raise ValueError("Aggregate to one annual claim per bucket")
        keys.add(key)
        limit = c.income * c.cap
        used = ZERO
        for v in sorted(request.vintages, key=lambda v: (v.expires, v.year, v.id)):
            if (
                (v.entity, v.bucket, v.fence) != key[:3]
                or v.expires < c.day
                or v.year == c.day.year
                or c.day.year < v.year - v.carry_back
            ):
                continue
            amount = min(limit - used, balances[v.id])
            if amount:
                balances[v.id] -= amount
                used += amount
                uses.append(
                    Use(
                        vintage=v.id,
                        day=c.day,
                        amount=amount,
                        direction="back" if c.day.year < v.year else "forward",
                    )
                )
        lines.append(
            Line(
                key=str(key), amount=used, explanation=f"Annual utilization limited to {limit}"
            )
        )
    total = sum((v.amount for v in request.vintages), ZERO) - sum(balances.values(), ZERO)
    return seal(
        LossResult(
            **record(request, "losses", request.currency, lines, total, timestamp).model_dump(),
            uses=tuple(uses),
            balances=tuple(balances.items()),
        )
    )
