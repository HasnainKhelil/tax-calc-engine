"""Immutable decimal values at the public boundary."""

from datetime import date
from decimal import Context, Decimal, localcontext
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationInfo,
    model_validator,
)

Currency = Annotated[str, Field(pattern="^[A-Z]{3}$")]


def exact(value: object, info: ValidationInfo) -> object:
    if info.mode == "json":
        if not isinstance(value, str):
            raise ValueError("Supply decimals as strings")
        try:
            return Decimal(value)
        except ArithmeticError as exc:
            raise ValueError("Invalid decimal string") from exc
    return value


Number = Annotated[Decimal, BeforeValidator(exact), Field(max_digits=38, decimal_places=14)]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)


class Rate(Model):
    value: Number = Field(ge=0, le=1)


class Quantity(Model):
    value: Number = Field(ge=0)


class FX(Model):
    source: Text
    convention: Literal["spot", "period_average", "tax_authority_rate"]
    base: Currency
    quote: Currency
    factor: Number = Field(gt=0)


class Money(Model):
    amount: Number
    currency: Currency

    def __add__(self, other: "Money") -> "Money":
        if self.currency != other.currency:
            raise ValueError("Currency mismatch. Supply a conversion first.")
        with localcontext(Context(prec=80)):
            return Money(amount=self.amount + other.amount, currency=self.currency)

    def __sub__(self, other: "Money") -> "Money":
        return self + Money(amount=other.amount.copy_negate(), currency=other.currency)

    def convert(self, fx: FX) -> "Money":
        if fx.base != self.currency:
            raise ValueError("Wrong FX direction")
        with localcontext(Context(prec=80)):
            return Money(amount=self.amount * fx.factor, currency=fx.quote)


class Request(Model):
    jurisdiction: Text
    kind: Text
    gross: Money
    fees: Number = Field(default=Decimal(0), ge=0)
    history: tuple[tuple[Text, date, Text], ...] = ()
    facts: tuple[tuple[Text, Text], ...] = ()

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len(dict(self.facts)) != len(self.facts) or self.gross.amount < 0:
            raise ValueError("Duplicate fact or negative gross")
        keys = {(key, day) for key, day, _ in self.history}
        if len(keys) != len(self.history) or any(key in dict(self.facts) for key, _ in keys):
            raise ValueError("Overlapping fact sources")
        return self

    def at(self, event: date) -> dict[str, str]:
        facts = dict(self.facts)
        for key, day, value in sorted(self.history):
            if day <= event:
                facts[key] = value
        return facts
