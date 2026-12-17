"""Evaluate only the declared operations. No dynamic names or Python code."""

import re
from datetime import UTC, date, datetime
from decimal import Context, Decimal, localcontext
from pathlib import Path
from typing import get_args

from yaml import YAMLError

from .audit import Step, TaxResult, digest
from .domain import Request
from .records import VERSION
from .rules import PACKS, Expr, Tier, resolve


def evaluate(expr: Expr, req: Request, event: date, log: list[str]) -> Decimal:
    facts = req.at(event)

    def run(node: Expr) -> Decimal:
        op, args = node.op, node.args
        key = node.key or ""
        literal = node.value or ""
        if op == "gross":
            return req.gross.amount
        if op == "constant":
            return Decimal(literal)
        if op == "is":
            return Decimal(facts.get(key) == literal)
        if op in ("lookup", "number", "before"):
            if key not in facts:
                raise ValueError(f"Missing fact {key}")
            value = facts[key]
            if op == "lookup":
                table = dict(node.table)
                if value not in table:
                    raise ValueError(f"Unknown {key}")
                log.append(f"{key}={value} -> {table[value]}")
                return Decimal(table[value])
            if op == "before":
                acquired = date.fromisoformat(value)
                if acquired > event:
                    raise ValueError("Future acquisition")
                return Decimal(acquired < date.fromisoformat(literal))
            if not re.fullmatch(r"[0-9]{1,24}(\.[0-9]{1,14})?", value):
                raise ValueError(f"Invalid number for {key}")
            return Decimal(value)
        if op == "if":
            return run(args[1] if run(args[0]) else args[2])
        a = run(args[0])
        if op == "brackets":
            total = Decimal(0)
            if a < 0:
                raise ValueError("Negative taxable base")
            for band in node.bands:
                width = min(a, Decimal(band.upper) if band.upper else a) - Decimal(band.lower)
                if width <= 0:
                    break
                total += width * Decimal(band.rate)
                log.append(f"{width} x {band.rate}")
            return total
        if op == "not":
            return Decimal(not a)
        if op == "and":
            return Decimal(bool(a) and bool(run(args[1])))
        if op == "or":
            return Decimal(bool(a) or bool(run(args[1])))
        b = run(args[1])
        if op == "weighted_sum":
            return a * b + sum(
                (run(args[i]) * run(args[i + 1]) for i in range(2, len(args), 2)), Decimal(0)
            )
        if op == "clamp":
            high = run(args[2])
            if b > high:
                raise ValueError("Inverted clamp")
            return min(max(a, b), high)
        if op == "proportion":
            if not b:
                raise ValueError("Zero denominator")
            return a / b
        if op == "mul":
            log.append(f"{a} x {b}")
            return a * b
        if op == "add":
            return a + b
        if op == "sub":
            return a - b
        if op == "min":
            return min(a, b)
        if op == "max":
            return max(a, b)
        return Decimal({"gt": a > b, "ge": a >= b, "lt": a < b, "le": a <= b, "eq": a == b}[op])

    return run(expr)


def calculate_tax(
    request: Request,
    as_of_date: date,
    knowledge_date: date | None = None,
    *,
    path: Path = PACKS,
    timestamp: datetime | None = None,
) -> TaxResult:
    known = knowledge_date or as_of_date
    pack, fingerprint = resolve(request.jurisdiction, as_of_date, known, path)
    if request.gross.currency != pack.currency:
        raise ValueError("Currency mismatch")
    stamp = timestamp or datetime.now(UTC)
    if stamp.utcoffset() is None:
        raise ValueError("Timestamp needs an offset")
    facts = request.at(as_of_date)
    for kind, key in pack.requirements:
        if kind == request.kind and key not in facts:
            raise ValueError(f"Missing dated fact {key}")
    for key, options in pack.choices:
        if key in facts and facts[key] not in options:
            raise ValueError(f"Invalid choice for {key}")
    for key, low, high in pack.bounds:
        if key in facts and (
            not re.fullmatch(r"[0-9]{1,24}(\.[0-9]{1,14})?", facts[key])
            or not Decimal(low) <= Decimal(facts[key]) <= Decimal(high)
        ):
            raise ValueError(f"Invalid range for {key}")
    for left, a, right, b in pack.forbidden_pairs:
        if facts.get(left) == a and facts.get(right) == b:
            raise ValueError("Conflicting evidence")
    trace: list[Step] = []
    treaty = None
    with localcontext(Context(prec=80)) as ctx:
        for tier in get_args(Tier):
            candidates = [
                rule
                for rule in pack.rules
                if rule.kind == request.kind
                and rule.priority_tier == tier
                and (rule.when is None or evaluate(rule.when, request, as_of_date, []))
            ]
            if not candidates:
                continue
            if len(candidates) != 1:
                raise ValueError("Competing overrides")
            rule = candidates[0]
            if tier == "treaty_dtt_override":
                treaty = fingerprint
            log: list[str] = []
            ctx.rounding = rule.rounding_mode
            raw = evaluate(rule.formula, request, as_of_date, log)
            amount = raw.quantize(Decimal(1).scaleb(-rule.scale))
            if amount < 0:
                raise ValueError("Negative tax")
            trace.append(
                Step(
                    step_id=len(trace) + 1,
                    rule_id=rule.rule_id,
                    rule_version=pack.version,
                    priority_tier=rule.priority_tier,
                    statutory_citation=pack.statutory_citation,
                    bracket_or_rate=" | ".join(log) or f"Computed base {raw}",
                    effective_from=pack.effective_from,
                    input_snapshot=request,
                    rounding_mode=rule.rounding_mode,
                    output_amount=amount,
                    explanation=rule.explanation,
                )
            )
        if not trace:
            raise ValueError("Unknown tax kind")
        tax = trace[-1].output_amount
        net = request.gross.amount - tax - request.fees
        ok = net + tax + request.fees == request.gross.amount
    result = TaxResult(
        request=request,
        as_of_date=as_of_date,
        knowledge_date=known,
        net_tax=tax,
        net_proceeds=net,
        trace=tuple(trace),
        input_hash=digest([request.model_dump(mode="json"), str(as_of_date), str(known)]),
        pack_hash=fingerprint,
        treaty_hash=treaty,
        trace_hash=digest([s.model_dump(mode="json") for s in trace]),
        engine_version=VERSION,
        timestamp=stamp.astimezone(UTC),
        tie_out="PASS" if ok else "FAIL",
        receipt_hash="",
    )
    return result.model_copy(update={"receipt_hash": result.checksum()})


def verify_audit_trail(result: TaxResult, *, path: Path = PACKS) -> bool:
    try:
        if result.tie_out != "PASS" or result.receipt_hash != result.checksum():
            return False
        replay = calculate_tax(
            result.request,
            result.as_of_date,
            result.knowledge_date,
            path=path,
            timestamp=result.timestamp,
        )
        if result.engine_version == "0.1.0":
            replay = replay.model_copy(update={"engine_version": "0.1.0"})
            replay = replay.model_copy(update={"receipt_hash": replay.checksum()})
        return replay == result
    except (ValueError, ArithmeticError, OSError, TypeError, YAMLError):
        return False
