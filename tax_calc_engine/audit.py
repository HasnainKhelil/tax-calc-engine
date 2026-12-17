"""Stable trace hashes are separate from the time-stamped receipt."""

from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any, Literal

import rfc8785

from .domain import Model, Request
from .rules import Rounding, Tier


def digest(obj: Any) -> str:
    return sha256(rfc8785.dumps(obj)).hexdigest()


class Step(Model):
    step_id: int
    rule_id: str
    rule_version: str
    priority_tier: Tier
    statutory_citation: str
    bracket_or_rate: str
    effective_from: date
    input_snapshot: Request
    rounding_mode: Rounding
    output_amount: Decimal
    explanation: str


class TaxResult(Model):
    request: Request
    as_of_date: date
    knowledge_date: date
    net_tax: Decimal
    net_proceeds: Decimal
    trace: tuple[Step, ...]
    input_hash: str
    pack_hash: str
    treaty_hash: str | None
    trace_hash: str
    engine_version: str
    timestamp: datetime
    tie_out: Literal["PASS", "FAIL"]
    receipt_hash: str

    def checksum(self) -> str:
        return digest(self.model_dump(mode="json", exclude={"receipt_hash"}))
