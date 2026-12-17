"""Stateless HTTP boundary. Use JSON mode for strict dates and decimal strings."""

import json
from datetime import date
from typing import Any, TypeVar

from fastapi import FastAPI, Response
from fastapi import Request as HTTP
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import (
    Cashflow,
    Comparison,
    Ledger,
    LossPlan,
    LossResult,
    Minimum,
    MinimumResult,
    Portfolio,
    Request,
    ReturnResult,
    TaxResult,
    allocate_losses,
    calculate_minimum_tax,
    calculate_tax,
    diff_scenarios,
    run_tax_lots,
    simulate_after_tax_return,
    verify_audit_trail,
)
from .audit import digest
from .domain import Model
from .records import VERSION
from .rules import catalogue

app = FastAPI(
    title="Tax Calc Engine",
    version=VERSION,
    description="Illustrative research models. Send decimal values as strings.",
)
T = TypeVar("T", bound=BaseModel)


class Calculation(Model):
    request: Request
    as_of_date: date
    knowledge_date: date | None = None


Receipt = TaxResult | Ledger | ReturnResult | MinimumResult | LossResult


class Pair(Model):
    left: Receipt
    right: Receipt


class Verify(Model):
    result: Receipt | Comparison


@app.exception_handler(RequestValidationError)
@app.exception_handler(ValueError)
@app.exception_handler(ArithmeticError)
async def invalid(request: HTTP, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "invalid_input",
                "message": "Check the schema, dates, quantities, currencies and decimal strings.",
            }
        },
    )


def parse(model: type[T], payload: dict[str, Any], request: HTTP, response: Response) -> T:
    result = model.model_validate_json(json.dumps(payload, allow_nan=False))
    fingerprint = digest([request.url.path, result.model_dump(mode="json")])
    response.headers["X-Request-Hash"] = fingerprint
    expected = request.headers.get("X-Request-Hash")
    if expected and expected != fingerprint:
        raise ValueError("Hash mismatch")
    if key := request.headers.get("Idempotency-Key"):
        if not key.isascii() or not key.isprintable() or len(key) > 128:
            raise ValueError("Invalid key")
        response.headers["Idempotency-Key"] = key
    return result


def docs(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()

    def fix(obj: Any) -> None:
        if isinstance(obj, dict):
            if "$ref" in obj:
                obj["$ref"] = obj["$ref"].replace("#/$defs/", "#/components/schemas/")
            for value in obj.values():
                fix(value)
        elif isinstance(obj, list):
            for item in obj:
                fix(item)

    fix(schema)
    definitions.update(schema.pop("$defs", {}))
    return {"requestBody": {"content": {"application/json": {"schema": schema}}}}


definitions: dict[str, Any] = {}


@app.post("/v1/tax/calculate", openapi_extra=docs(Calculation))
def tax(payload: dict[str, Any], request: HTTP, response: Response) -> TaxResult:
    q = parse(Calculation, payload, request, response)
    return calculate_tax(q.request, q.as_of_date, q.knowledge_date)


@app.post("/v1/returns/simulate", openapi_extra=docs(Cashflow))
def returns(payload: dict[str, Any], request: HTTP, response: Response) -> ReturnResult:
    return simulate_after_tax_return(parse(Cashflow, payload, request, response))


@app.post("/v1/lots/match", openapi_extra=docs(Portfolio))
def lots(payload: dict[str, Any], request: HTTP, response: Response) -> Ledger:
    return run_tax_lots(parse(Portfolio, payload, request, response))


@app.post("/v1/minimum", openapi_extra=docs(Minimum))
def minimum(payload: dict[str, Any], request: HTTP, response: Response) -> MinimumResult:
    return calculate_minimum_tax(parse(Minimum, payload, request, response))


@app.post("/v1/losses", openapi_extra=docs(LossPlan))
def losses(payload: dict[str, Any], request: HTTP, response: Response) -> LossResult:
    return allocate_losses(parse(LossPlan, payload, request, response))


@app.post("/v1/scenarios/diff", openapi_extra=docs(Pair))
def diff(payload: dict[str, Any], request: HTTP, response: Response) -> Comparison:
    pair = parse(Pair, payload, request, response)
    if not (verify_audit_trail(pair.left) and verify_audit_trail(pair.right)):
        raise ValueError("Invalid receipts")
    return diff_scenarios(pair.left, pair.right)


@app.get("/v1/rules")
def rules() -> list[dict[str, Any]]:
    return [dict(**p.model_dump(mode="json"), sha256=h) for p, h in catalogue()]


@app.post("/v1/audit/verify", openapi_extra=docs(Verify))
def verify(payload: dict[str, Any], request: HTTP, response: Response) -> dict[str, bool]:
    return {"valid": verify_audit_trail(parse(Verify, payload, request, response).result)}


schema = app.openapi()
schema["components"]["schemas"].update(definitions)
app.openapi_schema = schema
