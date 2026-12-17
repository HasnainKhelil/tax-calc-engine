"""Replay and compare completed calculations. Deltas are always right minus left."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

from yaml import YAMLError

from .audit import TaxResult
from .domain import Model
from .engine import verify_audit_trail as verify_tax
from .losses import LossPlan, allocate_losses
from .lots import Portfolio, run_tax_lots
from .minimum import Minimum, calculate_minimum_tax
from .records import ZERO, Line, Record, precise, record, seal
from .returns import TREATIES, Cashflow, simulate_after_tax_return
from .rules import PACKS


class Pair(Model):
    left: str
    right: str
    metric: str


class Delta(Model):
    key: str
    before: Decimal
    after: Decimal
    change: Decimal


class Comparison(Record):
    details: tuple[Delta, ...]


def components(value: Record | TaxResult) -> tuple[str, str, dict[str, Decimal], Decimal]:
    if isinstance(value, TaxResult):
        previous = ZERO
        changes = {}
        for step in value.trace:
            changes[step.rule_id] = step.output_amount - previous
            previous = step.output_amount
        return "tax", value.request.gross.currency, changes, value.net_tax
    return value.operation, value.currency, {x.key: x.amount for x in value.lines}, value.total


@precise
def diff_scenarios(
    left: Record | TaxResult, right: Record | TaxResult, *, timestamp: datetime | None = None
) -> Comparison:
    op, ccy, a, first = components(left)
    other, currency, b, last = components(right)
    if (op, ccy) != (other, currency) or op == "diff":
        raise ValueError("Compare like measures in the same currency")
    if any(v.receipt_hash != v.checksum() or v.tie_out != "PASS" for v in (left, right)):
        raise ValueError("Invalid receipt")
    pair = Pair(left=left.model_dump_json(), right=right.model_dump_json(), metric=op)
    rows = tuple(
        Delta(
            key=k,
            before=a.get(k, ZERO),
            after=b.get(k, ZERO),
            change=b.get(k, ZERO) - a.get(k, ZERO),
        )
        for k in sorted(a.keys() | b.keys())
    )
    lines = [
        Line(key=d.key, amount=d.change, explanation=f"{d.after} less {d.before}") for d in rows
    ]
    return seal(
        Comparison(
            **record(pair, "diff", ccy, lines, last - first, timestamp).model_dump(),
            details=rows,
        )
    )


def unpack(op: str, payload: str) -> Record | TaxResult:
    from .losses import LossResult
    from .lots import Ledger
    from .minimum import MinimumResult
    from .returns import ReturnResult

    types: dict[str, type[Record | TaxResult]] = {
        "tax": TaxResult,
        "lots": Ledger,
        "returns": ReturnResult,
        "losses": LossResult,
        "minimum": MinimumResult,
    }
    return types[op].model_validate_json(payload)


def verify_audit_trail(result: Record | TaxResult, *, path: Path | None = None) -> bool:
    if isinstance(result, TaxResult):
        return verify_tax(result, path=path or PACKS)
    try:
        if not result.intact():
            return False
        raw = result.input_json
        stamp = result.timestamp
        replay: Record
        match result.operation:
            case "lots":
                replay = run_tax_lots(Portfolio.model_validate_json(raw), timestamp=stamp)
            case "returns":
                replay = simulate_after_tax_return(
                    Cashflow.model_validate_json(raw), path=path or TREATIES, timestamp=stamp
                )
            case "losses":
                replay = allocate_losses(LossPlan.model_validate_json(raw), timestamp=stamp)
            case "minimum":
                replay = calculate_minimum_tax(
                    Minimum.model_validate_json(raw), timestamp=stamp
                )
            case "diff":
                pair = Pair.model_validate_json(raw)
                a, b = unpack(pair.metric, pair.left), unpack(pair.metric, pair.right)
                if not (verify_audit_trail(a, path=path) and verify_audit_trail(b, path=path)):
                    return False
                replay = diff_scenarios(a, b, timestamp=stamp)
            case _:
                return False
        if result.engine_version == "0.2.0":
            replay = replay.model_copy(update={"engine_version": "0.2.0"})
            replay = replay.model_copy(update={"receipt_hash": replay.checksum()})
        return replay == result
    except (ValueError, TypeError, KeyError, ArithmeticError, OSError, YAMLError):
        return False
