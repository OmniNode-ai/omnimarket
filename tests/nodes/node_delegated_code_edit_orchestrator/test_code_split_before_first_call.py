# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The code edit loop measures and splits before its first model call (OMN-28244 AC5)."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from typing import Any, cast

import pytest

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.model_code_job import ModelCodeInterface, ModelCodeName
from omnimarket.models.model_code_limit_record import CODE_ANSWER_LIMITS_OVERLAY_ID
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    EnumCodeEditStatus,
    HandlerDelegatedCodeEditOrchestrator,
    ModelTurnReply,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    FakePorts,
    _a,
    _reply,
    _request,
)

pytestmark = pytest.mark.unit

BASE = "def keep() -> int:\n    return 1\n"


def interface(*names: str) -> ModelCodeInterface:
    return ModelCodeInterface(
        model="served-model",
        summary="add helpers",
        names=tuple(
            ModelCodeName(
                name=name,
                signature=f"def {name}() -> int:",
                requirement=f"Return the number of {name}.",
                node_kind="compute",
                path="src/m.py",
            )
            for name in names
        ),
    )


STORE_SEAM = "omnimarket.handlers.overlay_store.customer_path_settings.declared_store_from_inputs"


def hold_limit(
    patch: pytest.MonkeyPatch, limit: int | None, seen: list[str] | None = None
) -> None:
    """A settings store that holds ``limit`` for the served model, or nothing."""
    store = InMemoryOverlayStore()

    async def read_current(overlay_id: str) -> Mapping[str, object] | None:
        if overlay_id != CODE_ANSWER_LIMITS_OVERLAY_ID:
            return None
        if seen is not None:
            seen.append("measured")
        if limit is None:
            return None
        entry = {"model": "served-model", "expected_answer_tokens": limit}
        return {"document": {"limits": [entry]}}

    patch.setattr(store, "read_current", read_current)
    patch.setattr(STORE_SEAM, lambda *_: store)


CHANGED = BASE + "\nY = 1\n"


def part(n: int, *names: str) -> ModelTurnReply:
    source = "\n\n".join(f"def {name}() -> int:\n    return {n}\n" for name in names)
    return _reply(n, _a("write", file_path="src/m.py", content=source))


def run(
    turns: list[ModelTurnReply],
    *,
    limit: int | None,
    names: tuple[str, ...] = ("one", "two"),
    check_passes: tuple[bool, ...] = (True,),
    max_turns: int = 6,
) -> tuple[Any, FakePorts, dict[str, Any]]:
    ports = FakePorts(turns, files={"src/m.py": BASE}, check_passes=check_passes)
    request = _request(code_interface=interface(*names), max_turns=max_turns)
    with pytest.MonkeyPatch.context() as patch:
        hold_limit(patch, limit)
        result = HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    receipt = ports.receipts[request.correlation_id]
    return result, ports, cast("dict[str, Any]", receipt["code_job"])


def test_code_split_before_first_call_measures_before_the_model_is_asked() -> None:
    seen: list[str] = []

    class Ports(FakePorts):
        def delegate(self, *args: Any, **kwargs: Any) -> ModelTurnReply:
            seen.append("model_call")
            return super().delegate(*args, **kwargs)

    ports = Ports(
        [part(1, "one"), part(2, "two")], files={"src/m.py": BASE}, check_passes=(True,)
    )
    with pytest.MonkeyPatch.context() as patch:
        hold_limit(patch, 1, seen)
        HandlerDelegatedCodeEditOrchestrator(ports).run(
            _request(code_interface=interface("one", "two"))
        )
    assert seen[0] == "measured"
    assert seen.count("model_call") == 2


def test_code_split_before_first_call_joins_the_parts_and_runs_the_parent_tests() -> (
    None
):
    result, ports, job = run([part(1, "one"), part(2, "two")], limit=1)
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert result.turns == 2
    assert ports.checks_run == ["tests"]
    names = [
        n.name
        for n in ast.parse(ports.files["src/m.py"]).body
        if isinstance(n, ast.FunctionDef)
    ]
    assert names == ["keep", "one", "two"]
    assert "Return the number of one." in ports.prompts[0]
    assert "Return the number of two." not in ports.prompts[0]
    assert job["fit"] == "over"
    assert job["size_of_work"]["functions_to_write"] == 2
    assert job["limit"]["expected_answer_tokens"] == 1
    assert [p["owned_names"] for p in job["split"]["parts"]] == [["one"], ["two"]]
    assert [p["turn"] for p in job["split"]["parts"]] == [1, 2]
    assert job["split"]["planned_before_turn"] == 1
    assert job["join"]["status"] == "joined"
    assert job["parent_checks"] == [{"name": "tests", "status": "passed"}]


def test_code_split_before_first_call_unknown_limit_goes_on_as_today() -> None:
    fix = _reply(
        1,
        _a("write", file_path="src/m.py", content=CHANGED),
        _a("finish", summary="done"),
    )
    result, ports, job = run([fix], limit=None)
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert "TASK" in ports.prompts[0]
    assert job["limit"]["state"] == "unknown"
    assert job["fit"] == "limit_unknown"
    assert job["split"]["status"] == "not_needed"
    assert job["size_of_work"]["functions_to_write"] == 2
    assert job["parent_checks"] == [{"name": "tests", "status": "passed"}]


def test_code_split_before_first_call_records_a_job_with_no_interface() -> None:
    fix = _reply(
        1,
        _a("write", file_path="src/m.py", content=CHANGED),
        _a("finish", summary="done"),
    )
    ports = FakePorts([fix], files={"src/m.py": BASE}, check_passes=(True,))
    request = _request()
    HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    job = cast("dict[str, Any]", ports.receipts[request.correlation_id]["code_job"])
    assert job["size_of_work"] is None
    assert job["limit"]["state"] == "unknown"
    assert job["fit"] == "limit_unknown"


def test_code_split_before_first_call_asks_only_the_refused_part_again() -> None:
    result, ports, job = run(
        [part(1, "one"), part(2, "one", "two"), part(3, "two")], limit=1
    )
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert result.turns == 3
    assert "foreign_name" in ports.prompts[2]
    assert job["join"]["status"] == "joined"
    assert [r["name"] for r in job["join"]["first_refusals"]] == ["one"]


def test_code_split_before_first_call_writes_nothing_when_the_join_is_refused() -> None:
    result, ports, job = run(
        [part(1, "one"), part(2, "nope"), part(3, "nope")], limit=1
    )
    assert result.status == EnumCodeEditStatus.CHECKS_FAILED
    assert ":1 two missing_name" in result.detail
    assert ports.writes == []
    assert ports.checks_run == []
    assert job["join"]["status"] == "refused"
    assert job["join"]["refusals"][0]["name"] == "two"


def test_code_split_before_first_call_failed_parent_tests_go_on_in_the_loop() -> None:
    repair = _reply(
        3,
        _a("edit", file_path="src/m.py", old_string="return 2", new_string="return 3"),
        _a("finish", summary="repaired"),
    )
    result, ports, job = run(
        [part(1, "one"), part(2, "two"), repair], limit=1, check_passes=(False, True)
    )
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert ports.delegate_turns == [1, 2, 3]
    assert "these checks did not pass" in ports.prompts[2]
    assert job["parent_checks"] == [{"name": "tests", "status": "failed"}]


def test_code_split_before_first_call_refuses_an_unwritable_module() -> None:
    ports = FakePorts([], files={"src/m.py": BASE})
    code = ModelCodeInterface(
        model="served-model",
        names=(
            ModelCodeName(
                name="one",
                signature="def one() -> int:",
                requirement="one",
                node_kind="compute",
                path="docs/m.py",
            ),
        ),
    )
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(
        _request(code_interface=code)
    )
    assert result.status == EnumCodeEditStatus.INFRA_ERROR
    assert ports.delegate_turns == []


def test_code_split_before_first_call_is_not_made_when_turns_cannot_hold_it() -> None:
    fix = _reply(
        1,
        _a("write", file_path="src/m.py", content=CHANGED),
        _a("finish", summary="done"),
    )
    result, _, job = run([fix], limit=1, max_turns=1)
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert job["fit"] == "over"
    assert job["split"]["status"] == "not_run"
    assert job["split"]["reason"] == "more_parts_than_turns"
