"""Event-sourced, dual-book securities accounting. All working state is run-local."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from .domain import Currency, Model, Number, Text
from .records import ONE, ZERO, Line, Record, cash, precise, record, seal

Method = Literal[
    "FIFO", "LIFO", "HIFO", "MINTAX", "SPECIFIC_ID", "WEIGHTED_AVERAGE", "HMRC_S104"
]
Fraction = Annotated[Number, Field(ge=0, le=1)]
Book = Literal["BOOK", "TAX"]


class OversellError(ValueError):
    """The complete batch was rejected."""


class Event(Model):
    id: Text
    day: date
    action: Literal["BUY", "SELL", "DRIP", "SPLIT", "ROC", "MERGER", "SPINOFF"]
    symbol: Text
    account: Text
    entity: Text = "default"
    custodian: Text = "default"
    quantity: Number = Field(default=ZERO, ge=0)
    amount: Number = Field(default=ZERO, ge=0)
    book_amount: Number | None = Field(default=None, ge=0)
    ratio: Number = Field(default=ONE, gt=0)
    target: Text | None = None
    allocation: Fraction | None = None
    specific: tuple[tuple[Text, Number], ...] = ()

    @model_validator(mode="after")
    def valid(self) -> Self:
        if (self.action in ("BUY", "SELL", "DRIP")) != (self.quantity > 0):
            raise ValueError("Only trades take a positive quantity")
        if (self.action in ("MERGER", "SPINOFF")) != (
            self.target is not None
        ) or self.target == self.symbol:
            raise ValueError("Invalid target")
        if (self.action == "SPINOFF") != (self.allocation is not None):
            raise ValueError("Supply child basis fraction on spin-offs")
        if self.action not in ("SPLIT", "MERGER", "SPINOFF") and self.ratio != ONE:
            raise ValueError("Unexpected share ratio")
        if self.action in ("SPLIT", "MERGER", "SPINOFF") and (
            self.amount or self.book_amount is not None
        ):
            raise ValueError("Cash boot is unsupported")
        if self.specific and (
            self.action != "SELL"
            or any(n <= 0 for _, n in self.specific)
            or len(dict(self.specific)) != len(self.specific)
        ):
            raise ValueError("Invalid specific-lot instructions")
        return self


class Portfolio(Model):
    currency: Currency
    events: tuple[Event, ...]
    method: Method = "FIFO"
    wash_sales: bool = False
    short_rate: Fraction = Decimal("0.37")
    long_rate: Fraction = Decimal("0.20")
    through: date | None = None

    @model_validator(mode="after")
    def valid(self) -> Self:
        if len({e.id for e in self.events}) != len(self.events):
            raise ValueError("Duplicate event")
        if any(self.through and e.day > self.through for e in self.events):
            raise ValueError("Event outside the observation period")
        if self.wash_sales and self.method in ("HMRC_S104", "WEIGHTED_AVERAGE"):
            raise ValueError("Use identified US lots for wash sales")
        if self.method == "HMRC_S104" and any(
            e.action not in ("BUY", "SELL", "DRIP") for e in self.events
        ):
            raise ValueError("Normalize corporate actions before UK matching")
        if self.method != "SPECIFIC_ID" and any(e.specific for e in self.events):
            raise ValueError("Specific instructions require SPECIFIC_ID")
        return self


class Lot(Model):
    source: Event
    symbol: str
    quantity: Decimal
    basis: Decimal
    held_from: date
    replacement: bool = False

    @property
    def unit(self) -> Decimal:
        return self.basis / self.quantity


class Match(Model):
    sale: str
    lot: str
    quantity: Decimal
    basis: Decimal
    proceeds: Decimal
    method: str
    deferred: Decimal = ZERO
    long_term: bool = False


class Adjustment(Model):
    sale: str
    replacement: str
    quantity: Decimal
    disallowed: Decimal


class Ledger(Record):
    book_gain: Decimal
    book: tuple[Lot, ...]
    tax: tuple[Lot, ...]
    book_matches: tuple[Match, ...]
    tax_matches: tuple[Match, ...]
    wash: tuple[Adjustment, ...]
    provisional: tuple[str, ...]


def split(lot: Lot, n: Decimal) -> tuple[Lot, Lot | None]:
    if not ZERO < n <= lot.quantity:
        raise OversellError("Insufficient quantity")
    if n == lot.quantity:
        return lot, None
    cost = lot.basis * n / lot.quantity
    return lot.model_copy(update={"quantity": n, "basis": cost}), lot.model_copy(
        update={"quantity": lot.quantity - n, "basis": lot.basis - cost}
    )


def held_long(lot: Lot, day: date) -> bool:
    start = lot.held_from
    try:
        anniversary = start.replace(year=start.year + 1)
    except ValueError:
        anniversary = date(start.year + 1, 2, 28)
    return day > anniversary


def same_account(lot: Lot, e: Event) -> bool:
    s = lot.source
    return (lot.symbol, s.entity, s.account, s.custodian) == (
        e.symbol,
        e.entity,
        e.account,
        e.custodian,
    )


def take(lots: list[Lot], lot: Lot, n: Decimal) -> Lot:
    i = next(j for j, v in enumerate(lots) if v is lot)
    used, rest = split(lot, n)
    lots[i : i + 1] = [rest] if rest else []
    return used


def pool(group: list[Lot], lots: list[Lot]) -> list[Lot]:
    cost = sum((x.basis for x in group), ZERO)
    qty = sum((x.quantity for x in group), ZERO)
    out = []
    for old in group:
        basis = cost if old.quantity == qty else cost * old.quantity / qty
        new = old.model_copy(update={"basis": basis})
        lots[next(i for i, x in enumerate(lots) if x is old)] = new
        out.append(new)
        qty -= old.quantity
        cost -= basis
    return out


def select(lots: list[Lot], sale: Event, p: Portfolio, method: Method) -> list[Lot]:
    group = [x for x in lots if same_account(x, sale)]
    if sum((x.quantity for x in group), ZERO) < sale.quantity:
        raise OversellError(sale.id)
    if method == "SPECIFIC_ID":
        if sum((n for _, n in sale.specific), ZERO) != sale.quantity:
            raise OversellError("Specific instructions must cover disposal")
        result = []
        for key, n in sale.specific:
            for x in group:
                if x.source.id == key and n:
                    piece = take(lots, x, min(x.quantity, n))
                    result.append(piece)
                    n -= piece.quantity
            if n:
                raise OversellError(key)
        return result
    if method == "WEIGHTED_AVERAGE":
        group = pool(group, lots)
    elif method == "LIFO":
        group.reverse()
    elif method == "HIFO":
        group.sort(key=lambda x: x.unit, reverse=True)
    elif method == "MINTAX":
        group.sort(
            key=lambda x: (
                (sale.amount / sale.quantity - x.unit)
                * (p.long_rate if held_long(x, sale.day) else p.short_rate)
            )
        )
    remaining = sale.quantity
    pieces = []
    for x in group:
        if remaining:
            piece = take(lots, x, min(remaining, x.quantity))
            remaining -= piece.quantity
            pieces.append(piece)
    return pieces


def allocations(e: Event, parts: list[tuple[Lot, str]], amount: Decimal) -> list[Match]:
    if sum((x.quantity for x, _ in parts), ZERO) != e.quantity:
        raise OversellError(e.id)
    left = amount
    out = []
    for i, (x, method) in enumerate(parts):
        proceeds = left if i == len(parts) - 1 else amount * x.quantity / e.quantity
        left -= proceeds
        out.append(
            Match(
                sale=e.id,
                lot=x.source.id,
                quantity=x.quantity,
                basis=x.basis,
                proceeds=proceeds,
                method=method,
                long_term=held_long(x, e.day),
            )
        )
    return out


def acquisition(e: Event, amount: Decimal) -> Lot:
    return Lot(source=e, symbol=e.symbol, quantity=e.quantity, basis=amount, held_from=e.day)


def uk(events: list[Event]) -> tuple[list[Lot], list[Match]]:
    """Reserve same-day units globally, then forward purchases in disposal order."""
    buys = [acquisition(e, e.amount) for e in events if e.action in ("BUY", "DRIP")]
    sales = [e for e in events if e.action == "SELL"]
    reserved: dict[str, list[tuple[Lot, str]]] = {s.id: [] for s in sales}
    for entity, symbol, day in sorted(
        {(x.source.entity, x.symbol, x.source.day) for x in buys}
    ):
        pool(
            [
                x
                for x in buys
                if (x.source.entity, x.symbol, x.source.day) == (entity, symbol, day)
            ],
            buys,
        )
    for tier in ("SAME_DAY", "BED_30", "S104"):
        for s in sales:
            need = s.quantity - sum((x.quantity for x, _ in reserved[s.id]), ZERO)
            group = []
            for x in buys:
                gap = (x.source.day - s.day).days
                if (
                    x.source.entity == s.entity
                    and x.symbol == s.symbol
                    and (
                        (tier == "SAME_DAY" and gap == 0)
                        or (tier == "BED_30" and 1 <= gap <= 30)
                        or (tier == "S104" and gap < 0)
                    )
                ):
                    group.append(x)
            if tier == "S104" and need:
                group = pool(group, buys)
            for x in group:
                if need:
                    piece = take(buys, x, min(need, x.quantity))
                    reserved[s.id].append((piece, tier))
                    need -= piece.quantity
    matches = [m for s in sales for m in allocations(s, reserved[s.id], s.amount)]
    return buys, matches


def corporate(lots: list[Lot], e: Event, amount: Decimal) -> Decimal:
    group = [x for x in lots if same_account(x, e)]
    if not group:
        raise OversellError(e.id)
    total = sum((x.quantity for x in group), ZERO)
    excess = ZERO
    for x in group:
        i = next(j for j, y in enumerate(lots) if x is y)
        if e.action == "ROC":
            change = amount * x.quantity / total
            excess += max(ZERO, change - x.basis)
            lots[i] = x.model_copy(update={"basis": max(ZERO, x.basis - change)})
        elif e.action == "SPINOFF":
            child = x.basis * (e.allocation or ZERO)
            lots[i] = x.model_copy(update={"basis": x.basis - child})
            lots.append(
                x.model_copy(
                    update={
                        "symbol": e.target,
                        "quantity": x.quantity * e.ratio,
                        "basis": child,
                    }
                )
            )
        else:
            lots[i] = x.model_copy(
                update={"symbol": e.target or x.symbol, "quantity": x.quantity * e.ratio}
            )
    return excess


class Pending(Model):
    sale: Event
    index: int
    quantity: Decimal
    loss: Decimal
    holding_days: int


def replace_losses(
    lots: list[Lot],
    pending: list[Pending],
    matches: list[Match],
    adjustments: list[Adjustment],
    today: date,
) -> None:
    for loss in pending.copy():
        sale = loss.sale
        pending.remove(loss)
        if (today - sale.day).days > 30:
            continue
        need = loss.quantity
        remaining = loss.loss
        for lot in lots.copy():
            if not need:
                break
            if (
                lot.source.entity != sale.entity
                or lot.symbol != sale.symbol
                or lot.replacement
                or abs((lot.source.day - sale.day).days) > 30
            ):
                continue
            n = min(need, lot.quantity)
            delta = remaining if n == need else remaining * n / need
            piece, rest = split(lot, n)
            from datetime import timedelta

            adjusted = piece.model_copy(
                update={
                    "replacement": True,
                    "basis": piece.basis + delta,
                    "held_from": piece.held_from - timedelta(days=loss.holding_days),
                }
            )
            i = next(j for j, x in enumerate(lots) if x is lot)
            lots[i : i + 1] = [adjusted] + ([rest] if rest else [])
            m = matches[loss.index]
            matches[loss.index] = m.model_copy(update={"deferred": m.deferred + delta})
            adjustments.append(
                Adjustment(
                    sale=sale.id, replacement=lot.source.id, quantity=n, disallowed=delta
                )
            )
            remaining -= delta
            need -= n
        if need:
            pending.append(loss.model_copy(update={"quantity": need, "loss": remaining}))


def ledger(
    events: list[Event], p: Portfolio, book: Book
) -> tuple[list[Lot], list[Match], list[Adjustment], dict[str, Decimal]]:
    lots: list[Lot] = []
    matches: list[Match] = []
    pending: list[Pending] = []
    changes: list[Adjustment] = []
    extra: dict[str, Decimal] = {}
    method: Method = "FIFO" if book == "BOOK" else p.method
    if method == "HMRC_S104":
        lots, matches = uk(events)
        return lots, matches, changes, extra
    for e in events:
        amount = e.book_amount if book == "BOOK" and e.book_amount is not None else e.amount
        if e.action in ("BUY", "DRIP"):
            lots.append(acquisition(e, amount))
        elif e.action == "SELL":
            pieces = select(lots, e, p, method)
            for x, m in zip(
                pieces, allocations(e, [(x, method) for x in pieces], amount), strict=True
            ):
                if book == "TAX" and p.wash_sales and m.proceeds < m.basis:
                    pending.append(
                        Pending(
                            sale=e,
                            index=len(matches),
                            quantity=m.quantity,
                            loss=m.basis - m.proceeds,
                            holding_days=(e.day - x.held_from).days,
                        )
                    )
                matches.append(m)
        else:
            if any(
                v.sale.entity == e.entity
                and v.sale.symbol == e.symbol
                and (e.day - v.sale.day).days <= 30
                for v in pending
            ):
                raise ValueError("Normalize share actions inside open wash windows")
            if method == "WEIGHTED_AVERAGE":
                pool([x for x in lots if same_account(x, e)], lots)
            extra[e.id] = corporate(lots, e, amount)
        if pending:
            replace_losses(lots, pending, matches, changes, e.day)
    return lots, matches, changes, extra


@precise
def run_tax_lots(request: Portfolio, *, timestamp: datetime | None = None) -> Ledger:
    events = sorted(request.events, key=lambda e: e.day)
    book, bm, _, book_extra = ledger(events, request, "BOOK")
    tax, tm, wash, extra = ledger(events, request, "TAX")
    if request.method in ("WEIGHTED_AVERAGE", "HMRC_S104"):
        seen: set[tuple[str, str, str, str]] = set()
        for x in tax.copy():

            def pool_key(position: Lot) -> tuple[str, str, str, str]:
                if request.method == "HMRC_S104":
                    return position.source.entity, "", "", position.symbol
                return (
                    position.source.entity,
                    position.source.account,
                    position.source.custodian,
                    position.symbol,
                )

            key = pool_key(x)
            if key not in seen:
                pool(
                    [v for v in tax if pool_key(v) == key],
                    tax,
                )
                seen.add(key)
    end = request.through or (events[-1].day if events else date.min)
    provisional = []
    lines = []
    book_gain = ZERO
    for e in events:
        if e.action == "SELL":
            if (request.wash_sales or request.method == "HMRC_S104") and (
                end - e.day
            ).days < 30:
                provisional.append(e.id)
            matched = [x for x in tm if x.sale == e.id]
            gain = e.amount - sum((m.basis - m.deferred for m in matched), ZERO)
            book_gain += cash(sum((m.proceeds - m.basis for m in bm if m.sale == e.id), ZERO))
            lines.append(
                Line(
                    key=e.id,
                    amount=cash(gain),
                    explanation=f"{request.method} realized gain after deferral",
                )
            )
        elif e.action == "ROC":
            book_gain += cash(book_extra[e.id])
            lines.append(
                Line(
                    key=e.id,
                    amount=cash(extra[e.id]),
                    explanation="Return of capital above remaining basis",
                )
            )
    # Reconcile against individual match proceeds, independent of the sale lines.
    realized: dict[str, Decimal] = {}
    for match in tm:
        realized[match.sale] = (
            realized.get(match.sale, ZERO) + match.proceeds - match.basis + match.deferred
        )
    total = sum((cash(v) for v in realized.values()), ZERO) + sum(
        (cash(v) for v in extra.values()), ZERO
    )

    def balances(rows: list[Lot]) -> dict[tuple[str, str], Decimal]:
        totals: dict[tuple[str, str], Decimal] = {}
        for lot in rows:
            group = (lot.source.entity, lot.symbol)
            totals[group] = totals.get(group, ZERO) + lot.quantity
        return totals

    if balances(book) != balances(tax):
        raise ArithmeticError("Book and tax share totals diverged")
    if cash(sum((a.disallowed for a in wash), ZERO)) != cash(
        sum((m.deferred for m in tm), ZERO)
    ):
        raise ArithmeticError("Unbalanced wash deferral")
    base = record(request, "lots", request.currency, lines, total, timestamp)
    return seal(
        Ledger(
            **base.model_dump(),
            book=tuple(book),
            tax=tuple(tax),
            book_matches=tuple(bm),
            tax_matches=tuple(tm),
            wash=tuple(wash),
            provisional=tuple(provisional),
            book_gain=book_gain,
        )
    )
