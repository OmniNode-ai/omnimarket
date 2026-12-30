# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One small shop contract and the recorded answers the tests replay (OMN-28423)."""

from __future__ import annotations

import hashlib
import sys
import traceback
from datetime import UTC, datetime
from enum import Enum
from types import ModuleType
from typing import NamedTuple
from uuid import UUID

from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)
from pydantic import BaseModel, ConfigDict, Field, create_model

from omnimarket.models.function_generation import (
    TYPE_CHECK,
    ModelCheckResult,
    ModelGenerationContract,
    ModelGenerationRunRequest,
    ModelTestRunCompleted,
    ModelTestRunRequest,
    ModelTypeIdentity,
    failure_of,
    sources_digest,
)

RUN_ID = UUID("00000000-0000-4000-8000-000000028423")
AT = datetime(2026, 12, 26, tzinfo=UTC)


class Item(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    price: int = Field(ge=0)


class Kind(Enum):
    CHEAP = "cheap"
    DEAR = "dear"


class Priced(NamedTuple):
    name: str
    taxed: bool
    price: int


class EnumShelfReason(Enum):
    CONTRADICTION = "contradiction"
    MISSING = "missing"


class Bag(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    items: frozenset[int]


class Shelf(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reasons: tuple[EnumShelfReason, ...]
    note: str


class Audit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    shelves: tuple[Shelf, ...]


# A field type nothing defines: the type cannot be read.
Unreadable = create_model("Unreadable", other=("NoSuchType", ...))


RIGHT = {
    "line_total": "return price * quantity",
    "discounted": "return amount - amount * percent // 100",
    "cart_total": "return discounted(sum(line_total(p, 1) for p in prices), percent)",
    "receipt": "return 'total ' + str(cart_total(prices, percent))",
}


def _value(kind: str, value: object) -> dict[str, object]:
    return {"type": kind, "value": value}


def _check(
    check_id: str,
    function: str,
    requirements: list[int],
    arguments: dict[str, dict[str, object]],
    expected: dict[str, object],
    calls: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    stated = {} if calls is None else {"calls": calls}
    return {
        **stated,
        "id": check_id,
        "function": function,
        "requirements": requirements,
        "arguments": [{"name": k, "value": v} for k, v in arguments.items()],
        "expected": expected,
        "source": "rule",
    }


def _call(function: str, **arguments: dict[str, object]) -> dict[str, object]:
    return {
        "function": function,
        "arguments": [{"name": k, "value": v} for k, v in arguments.items()],
    }


def _ints(value: list[int]) -> dict[str, object]:
    return _value("list[int]", value)


def _int(value: int) -> dict[str, object]:
    return _value("int", value)


def _function(
    name: str,
    parameters: dict[str, str],
    result: str,
    rules: list[str],
    done: list[dict[str, object]],
    calls: tuple[str, ...] = (),
    wrong: str = "return 0",
) -> dict[str, object]:
    return {
        "name": name,
        "parameters": [{"name": k, "type": v} for k, v in parameters.items()],
        "result": result,
        "calls": list(calls),
        "requirements": [{"number": i + 1, "text": t} for i, t in enumerate(rules)],
        "done": done,
        "wrong_body": wrong,
    }


def contract_data() -> dict[str, object]:
    line_total = _function(
        "line_total",
        {"price": "int", "quantity": "int"},
        "int",
        ["Return price times quantity."],
        [
            _check(
                "line_two",
                "line_total",
                [1],
                {"price": _int(3), "quantity": _int(2)},
                _int(6),
            ),
            _check(
                "line_one",
                "line_total",
                [1],
                {"price": _int(100), "quantity": _int(1)},
                _int(100),
            ),
            _check(
                "line_one_b",
                "line_total",
                [1],
                {"price": _int(50), "quantity": _int(1)},
                _int(50),
            ),
        ],
    )
    discounted = _function(
        "discounted",
        {"amount": "int", "percent": "int"},
        "int",
        ["Return amount less percent per hundred of it, the discount rounded down."],
        [
            _check(
                "disc_ten",
                "discounted",
                [1],
                {"amount": _int(150), "percent": _int(10)},
                _int(135),
            ),
            _check(
                "disc_none",
                "discounted",
                [1],
                {"amount": _int(150), "percent": _int(0)},
                _int(150),
            ),
        ],
    )
    cart_total = _function(
        "cart_total",
        {"prices": "list[int]", "percent": "int"},
        "int",
        ["Sum line_total of each price with quantity 1, then apply discounted."],
        [
            _check(
                "cart_ten",
                "cart_total",
                [1],
                {"prices": _ints([100, 50]), "percent": _int(10)},
                _int(135),
                calls=[
                    _call("line_total", price=_int(100), quantity=_int(1)),
                    _call("line_total", price=_int(50), quantity=_int(1)),
                    _call("discounted", amount=_int(150), percent=_int(10)),
                ],
            ),
            _check(
                "cart_none",
                "cart_total",
                [1],
                {"prices": _ints([100, 50]), "percent": _int(0)},
                _int(150),
                calls=[
                    _call("line_total", price=_int(100), quantity=_int(1)),
                    _call("line_total", price=_int(50), quantity=_int(1)),
                    _call("discounted", amount=_int(150), percent=_int(0)),
                ],
            ),
        ],
        calls=("line_total", "discounted", "sum"),
    )
    receipt = _function(
        "receipt",
        {"prices": "list[int]", "percent": "int"},
        "str",
        ["Return the word total, a space, then cart_total."],
        [
            _check(
                "rec_one",
                "receipt",
                [1],
                {"prices": _ints([100, 50]), "percent": _int(10)},
                _value("str", "total 135"),
                calls=[_call("cart_total", prices=_ints([100, 50]), percent=_int(10))],
            ),
        ],
        calls=("cart_total", "str"),
        wrong="return ''",
    )
    part_level = {
        "requirements": [
            {"number": 1, "text": "The joined cart applies the discount once."}
        ],
        "done": [
            _check(
                "part_ten",
                "cart_total",
                [1],
                {"prices": _ints([200]), "percent": _int(10)},
                _int(180),
            ),
            _check(
                "part_two",
                "cart_total",
                [1],
                {"prices": _ints([1, 2]), "percent": _int(0)},
                _int(3),
            ),
        ],
    }
    return {
        "task": "A shop prices a cart and prints its receipt.",
        "parts": [
            {
                "name": "pricing",
                "functions": [line_total, discounted, cart_total],
                "level": part_level,
            },
            {
                "name": "printing",
                "functions": [receipt],
                "level": {
                    "requirements": [
                        {"number": 1, "text": "A receipt shows the total."}
                    ],
                    "done": [
                        _check(
                            "print_one",
                            "receipt",
                            [1],
                            {"prices": _ints([200]), "percent": _int(10)},
                            _value("str", "total 180"),
                        ),
                    ],
                },
            },
        ],
        "workflow": {
            "requirements": [
                {"number": 1, "text": "A cart of two goes from prices to receipt."}
            ],
            "done": [
                _check(
                    "flow_one",
                    "receipt",
                    [1],
                    {"prices": _ints([10, 10]), "percent": _int(50)},
                    _value("str", "total 10"),
                ),
            ],
        },
        "runtime": {
            "requirements": [{"number": 1, "text": "The run answers over the bus."}],
            "done": [
                _check(
                    "run_one",
                    "receipt",
                    [1],
                    {"prices": _ints([5]), "percent": _int(0)},
                    _value("str", "total 5"),
                ),
            ],
        },
    }


def frame_of(data: dict[str, object]) -> str:
    """The frame of a contract's data: its imports and one typed stub per function."""
    unpinned = ModelGenerationContract.model_validate(data)
    stubs = "".join(
        f"\n\n{spec.signature()}\n    raise NotImplementedError\n"
        for spec in unpinned.functions().values()
    )
    extra = ["from datetime import datetime"] if unpinned.uses_datetime() else []
    return "\n".join([*unpinned.imports, *extra]) + stubs


def pinned(data: dict[str, object], frame: str) -> ModelGenerationContract:
    digest = hashlib.sha256(frame.encode("utf-8")).hexdigest()
    return ModelGenerationContract.model_validate({**data, "frame_digest": digest})


def request_for(data: dict[str, object]) -> ModelGenerationRunRequest:
    frame = frame_of(data)
    return ModelGenerationRunRequest(
        correlation_id=RUN_ID,
        emitted_at=AT,
        contract=pinned(data, frame),
        frame_source=frame,
    )


def contract() -> ModelGenerationContract:
    data = contract_data()
    return pinned(data, frame_of(data))


def run_request() -> ModelGenerationRunRequest:
    return request_for(contract_data())


def answer(correlation_id: UUID, content: str) -> ModelDelegationResult:
    return ModelDelegationResult(
        correlation_id=correlation_id,
        task_type="code_generation",
        model_used="recorded",
        endpoint_url="recorded",
        content=content,
        quality_passed=True,
        quality_score=1.0,
        latency_ms=1,
        fallback_to_claude=False,
    )


def typed(run: ModelTestRunRequest, passed: bool = True) -> ModelCheckResult:
    """The type verdict of the stand-in: the sources bound, a named fake tool."""
    identity = ModelTypeIdentity(
        sources=sources_digest(run.type_sources), settings="s", tool="stand-in"
    )
    return ModelCheckResult(
        check_id=TYPE_CHECK,
        passed=passed,
        error="" if passed else "artifact.py:1: error: refused",
        detail=identity.model_dump_json(),
    )


def behaviour(done: ModelTestRunCompleted) -> list[ModelCheckResult]:
    """The results of the contract's checks, without the type verdict."""
    return [r for r in done.results if r.check_id != TYPE_CHECK]


def verdict(
    run: ModelTestRunRequest, failing: tuple[str, ...] = ()
) -> ModelTestRunCompleted:
    return ModelTestRunCompleted(
        correlation_id=run.correlation_id,
        run_id=run.run_id,
        contract_hash=run.contract_hash,
        request_digest=run.digest(),
        results=tuple(
            typed(run, c not in failing)
            if c == TYPE_CHECK
            else ModelCheckResult(
                check_id=c,
                passed=c not in failing,
                error="assert failed" if c in failing else "",
            )
            for c in run.check_ids
        ),
    )


def run_tests(run: ModelTestRunRequest) -> ModelTestRunCompleted:
    """Stand in for the test effect node in process: only the recorded answers of these tests reach it."""
    modules: dict[str, ModuleType] = {}
    for name, source in (
        ("module", run.module_source),
        ("joined", run.joined_source or run.module_source),
    ):
        modules[name] = ModuleType(name)
        exec(compile(source, name, "exec"), modules[name].__dict__)
    cases = ModuleType("test_level")
    saved = {name: sys.modules.get(name) for name in modules}
    sys.modules.update(modules)
    try:
        exec(compile(run.test_source, "test_level", "exec"), cases.__dict__)
        results = []
        for check_id in run.check_ids:
            if check_id == TYPE_CHECK:
                results.append(typed(run))
                continue
            error = ""
            said: list[str] = []
            case = getattr(cases, f"test_{check_id}")
            try:
                if case.__code__.co_argcount:
                    case(
                        lambda _name, value, said=said: (
                            said.append(value) if _name != "observation" else None
                        )
                    )
                else:
                    case()
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                # As the runner does: only an assertion raised by the test file proves.
                frames = traceback.extract_tb(exc.__traceback__)
                asserted = isinstance(exc, AssertionError)
                asserted = asserted and frames[-1].filename == "test_level"
                failed = failure_of(error if asserted else "", check_id)
            results.append(
                ModelCheckResult(
                    check_id=check_id,
                    passed=not error,
                    error=error,
                    failure=failed if error else "",
                    **({"detail": said[0]} if said else {}),
                )
            )
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    return ModelTestRunCompleted(
        correlation_id=run.correlation_id,
        run_id=run.run_id,
        contract_hash=run.contract_hash,
        request_digest=run.digest(),
        results=tuple(results),
    )
