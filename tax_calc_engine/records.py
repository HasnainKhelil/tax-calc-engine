"""Common, replayable phase-two workpapers."""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from functools import wraps
from typing import Literal, ParamSpec, TypeVar

from .audit import digest
from .domain import Currency, Model, Text

P = ParamSpec("P")
T = TypeVar("T")
ZERO = Decimal(0)
ONE = Decimal(1)

VERSION = "0.2.0"


def precise(fn: Callable[P, T]) -> Callable[P, T]:
    @wraps(fn)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        with localcontext(Context(prec=80, rounding=ROUND_HALF_UP)):
            return fn(*args, **kwargs)

    return wrapped


def cash(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Line(Model):
    key: Text
    amount: Decimal
    explanation: Text


class Record(Model):
    operation: Text
    currency: Currency
    lines: tuple[Line, ...]
    total: Decimal
    input_json: str
    input_hash: str
    trace_hash: str
    pack_hash: str | None
    engine_version: str
    timestamp: datetime
    tie_out: Literal["PASS", "FAIL"]
    receipt_hash: str

    def checksum(self) -> str:
        return digest(self.model_dump(mode="json", exclude={"receipt_hash"}))

    def intact(self) -> bool:
        return self.tie_out == "PASS" and self.checksum() == self.receipt_hash


def record(
    request: Model,
    operation: str,
    currency: str,
    lines: list[Line],
    target: Decimal,
    stamp: datetime | None,
    pack_hash: str | None = None,
) -> Record:
    moment = stamp or datetime.now(UTC)
    if moment.utcoffset() is None or len({x.key for x in lines}) != len(lines):
        raise ValueError("Naive timestamp or duplicate attribution key")
    return Record(
        operation=operation,
        currency=currency,
        lines=tuple(lines),
        total=target,
        input_json=request.model_dump_json(),
        input_hash=digest(request.model_dump(mode="json")),
        trace_hash=digest([x.model_dump(mode="json") for x in lines]),
        pack_hash=pack_hash,
        engine_version=VERSION,
        timestamp=moment.astimezone(UTC),
        receipt_hash="",
        tie_out="PASS" if sum((x.amount for x in lines), ZERO) == target else "FAIL",
    )


R = TypeVar("R", bound=Record)


def seal(result: R) -> R:
    return result.model_copy(update={"receipt_hash": result.checksum()})
