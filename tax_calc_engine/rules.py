"""Closed expression language, bounded YAML reader and dated catalogue."""

import json
from datetime import date
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import Field, model_validator
from yaml.events import (
    AliasEvent,
    MappingEndEvent,
    MappingStartEvent,
    SequenceEndEvent,
    SequenceStartEvent,
)
from yaml.nodes import MappingNode, Node, SequenceNode

from .domain import Currency, Model, Text

Digits = Annotated[str, Field(pattern=r"^-?[0-9]{1,24}(\.[0-9]{1,14})?$")]
Tier = Literal[
    "base_domestic_rule",
    "status_or_holding_override",
    "treaty_dtt_override",
    "anti_abuse_or_missing_doc_fallback",
]
Rounding = Literal["ROUND_HALF_UP", "ROUND_HALF_EVEN", "ROUND_FLOOR", "ROUND_CEILING"]


class Band(Model):
    lower: Digits
    upper: Digits | None
    rate: Digits


class Expr(Model):
    op: Literal[
        "gross",
        "constant",
        "number",
        "lookup",
        "brackets",
        "if",
        "min",
        "max",
        "clamp",
        "proportion",
        "weighted_sum",
        "add",
        "sub",
        "mul",
        "gt",
        "ge",
        "lt",
        "le",
        "eq",
        "and",
        "or",
        "not",
        "is",
        "before",
    ]
    args: tuple["Expr", ...] = ()
    value: Text | None = None
    key: Text | None = None
    table: tuple[tuple[Text, Digits], ...] = ()
    bands: tuple[Band, ...] = ()

    @property
    def predicate(self) -> bool:
        return self.op in {"is", "before", "gt", "ge", "lt", "le", "eq", "and", "or", "not"}

    @model_validator(mode="after")
    def check(self) -> Self:
        op = self.op
        n = len(self.args)
        arity = {
            "constant": 0,
            "gross": 0,
            "number": 0,
            "is": 0,
            "before": 0,
            "lookup": 0,
            "brackets": 1,
            "not": 1,
            "if": 3,
            "clamp": 3,
            "weighted_sum": n,
        }
        if n != arity.get(op, 2) or (op == "weighted_sum" and (n < 2 or n % 2)):
            raise ValueError(f"Invalid arity for {op}")
        for i, child in enumerate(self.args):
            if child.predicate != (op in ("and", "or", "not") or (op == "if" and i == 0)):
                raise ValueError("Expected a different expression type")
        if (self.key is not None) != (op in ("is", "number", "before", "lookup")):
            raise ValueError("Invalid key")
        if (self.value is not None) != (op in ("constant", "is", "before")):
            raise ValueError("Invalid literal")
        if op == "constant":
            import re

            if not re.fullmatch(r"-?[0-9]{1,24}(\.[0-9]{1,14})?", self.value or ""):
                raise ValueError("Invalid decimal")
        if op == "before":
            date.fromisoformat(self.value or "")
        if (op == "lookup") != bool(self.table) or len(dict(self.table)) != len(self.table):
            raise ValueError("Invalid lookup table")
        if (op == "brackets") != bool(self.bands):
            raise ValueError("Invalid schedule")
        cursor: Decimal | None = Decimal(0)
        for b in self.bands:
            if Decimal(b.lower) != cursor or not 0 <= Decimal(b.rate) <= 1:
                raise ValueError("Invalid band, gap or overlap")
            cursor = Decimal(b.upper) if b.upper else None
            if cursor is not None and cursor <= Decimal(b.lower):
                raise ValueError("Non-increasing band")
        if self.bands and cursor is not None:
            raise ValueError("Missing final band")
        return self


class Rule(Model):
    rule_id: Text
    kind: Text
    priority_tier: Tier
    when: Expr | None = None
    formula: Expr
    explanation: Text
    rounding_mode: Rounding
    scale: int = Field(ge=0, le=8)

    @model_validator(mode="after")
    def check(self) -> Self:
        if (self.when is None) != (self.priority_tier == "base_domestic_rule"):
            raise ValueError("Only base rules are unconditional")
        if self.formula.predicate or (self.when and not self.when.predicate):
            raise ValueError("Invalid rule types")
        return self


class Pack(Model):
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
    settings: tuple[tuple[Text, Text], ...]
    requirements: tuple[tuple[Text, Text], ...] = ()
    forbidden_pairs: tuple[tuple[Text, Text, Text, Text], ...] = ()
    bounds: tuple[tuple[Text, Digits, Digits], ...] = ()
    choices: tuple[tuple[Text, tuple[Text, ...]], ...] = ()
    rules: tuple[Rule, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check(self) -> Self:
        if not (self.effective_from <= self.effective_to < date.max):
            raise ValueError("Invalid period")
        if self.enacted_date > self.last_verified or self.enacted_date > self.effective_to:
            raise ValueError("Invalid enactment or review date")
        if len(dict(self.settings)) != len(self.settings):
            raise ValueError("Duplicate setting")
        if len({r.rule_id for r in self.rules}) != len(self.rules):
            raise ValueError("Duplicate rule")
        for kind in {r.kind for r in self.rules}:
            if sum(r.kind == kind and r.when is None for r in self.rules) != 1:
                raise ValueError("Each kind needs one base")
        return self


@lru_cache(maxsize=32)
def decode(raw: bytes) -> str:
    if len(raw) > 1_000_000:
        raise ValueError("Oversized pack")
    depth = 0
    for event in yaml.parse(raw, Loader=yaml.SafeLoader):
        if isinstance(event, AliasEvent) or getattr(event, "anchor", None):
            raise ValueError("Aliases prohibited")
        if isinstance(event, (SequenceStartEvent, MappingStartEvent)):
            depth += 1
        elif isinstance(event, (SequenceEndEvent, MappingEndEvent)):
            depth -= 1
        if depth > 64 or getattr(event, "tag", None):
            raise ValueError("Unsupported YAML structure")
    root = yaml.compose(raw, Loader=yaml.SafeLoader)

    def inspect(node: Node) -> None:
        if isinstance(node, MappingNode):
            seen: set[str] = set()
            for key, val in node.value:
                if (
                    not isinstance(key.value, str)
                    or key.tag != "tag:yaml.org,2002:str"
                    or key.value in seen
                ):
                    raise ValueError("Duplicate or non-string key")
                seen.add(key.value)
                inspect(val)
        elif isinstance(node, SequenceNode):
            for child in node.value:
                inspect(child)
        elif node.tag.endswith(":float"):
            raise ValueError("Quote decimal literals")

    if root is None:
        raise ValueError("Empty pack")
    inspect(root)
    try:
        payload = json.dumps(yaml.safe_load(raw), allow_nan=False)
    except TypeError as exc:
        raise ValueError("Quote dates and use JSON-compatible scalars") from exc
    return payload


@lru_cache(maxsize=32)
def parse(raw: bytes) -> Pack:
    return Pack.model_validate_json(decode(raw))


PACKS = Path(__file__).with_name("packs")


def catalogue(path: Path = PACKS) -> list[tuple[Pack, str]]:
    rows = []
    for file in sorted(f for f in path.rglob("*") if f.suffix in {".yaml", ".yml", ".json"}):
        raw = file.read_bytes()
        rows.append((parse(raw), sha256(raw).hexdigest()))
    if not rows:
        raise ValueError("Empty catalogue")
    for country in {p.jurisdiction for p, _ in rows}:
        entries = [p for p, _ in rows if p.jurisdiction == country]
        periods = sorted({(p.effective_from, p.effective_to) for p in entries})
        for left, right in pairwise(periods):
            if (right[0] - left[1]).days != 1:
                raise ValueError("Date gap or overlap")
        if len({(p.effective_from, p.enacted_date) for p in entries}) != len(entries):
            raise ValueError("Ambiguous revision")
        if len({p.version for p in entries}) != len(entries):
            raise ValueError("Duplicate version")
    return rows


def resolve(country: str, event: date, known: date, path: Path) -> tuple[Pack, str]:
    choices = [
        (p, digest)
        for p, digest in catalogue(path)
        if p.jurisdiction == country
        and p.effective_from <= event <= p.effective_to
        and p.enacted_date <= known
    ]
    if not choices:
        raise ValueError("No enacted pack for this event and knowledge date")
    return max(choices, key=lambda item: item[0].enacted_date)
