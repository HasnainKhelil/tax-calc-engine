"""Public entry points for replayable tax and portfolio simulations."""

from .audit import TaxResult
from .domain import FX, Money, Quantity, Rate, Request
from .engine import calculate_tax
from .losses import Claim, LossPlan, LossResult, Vintage, allocate_losses
from .lots import Event, Ledger, OversellError, Portfolio, run_tax_lots
from .minimum import Minimum, MinimumResult, calculate_minimum_tax
from .returns import Cashflow, ReturnResult, simulate_after_tax_return
from .scenarios import Comparison, diff_scenarios, verify_audit_trail

__all__ = [
    "FX",
    "Cashflow",
    "Claim",
    "Comparison",
    "Event",
    "Ledger",
    "LossPlan",
    "LossResult",
    "Minimum",
    "MinimumResult",
    "Money",
    "OversellError",
    "Portfolio",
    "Quantity",
    "Rate",
    "Request",
    "ReturnResult",
    "TaxResult",
    "Vintage",
    "allocate_losses",
    "calculate_minimum_tax",
    "calculate_tax",
    "diff_scenarios",
    "run_tax_lots",
    "simulate_after_tax_return",
    "verify_audit_trail",
]
