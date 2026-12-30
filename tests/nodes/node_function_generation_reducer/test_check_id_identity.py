# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Within one run one check id means one typed check (OMN-28423)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from xml.etree import ElementTree

import pytest

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    TYPE_CHECK,
    EnumCheckFailure,
    EnumGenerationLevel,
    EnumRunOutcome,
    ModelArgument,
    ModelDoneCheck,
    ModelGenerationReduceOutput,
    ModelGenerationState,
    ModelTestRunRequest,
    ModelTypedValue,
)
from omnimarket.models.function_generation.model_messages import ModelRepairOrigin
from omnimarket.models.overlay_documents.model_function_generation_test_overlay import (
    ModelFunctionGenerationTestOverlay,
)
from omnimarket.nodes.node_function_generation_reducer.handlers.handler_function_generation_reducer import (
    _Run,
)
from omnimarket.nodes.node_function_generation_test_effect.handlers import (
    HandlerFunctionGenerationTest,
)
from omnimarket.nodes.node_function_generation_test_effect.handlers.handler_function_generation_test import (
    _grade,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    RIGHT,
    answer,
    request_for,
    run_tests,
    verdict,
)
from tests.nodes.node_function_generation_reducer.test_function_loop import (
    _HELPER_NO_INT,
    Run,
    _cart_data,
    _fold,
    _in_place,
    _old_message,
    _row,
    _tick,
    judged,
    proofs,
    start,
)

_NEW_ID = re.compile(r"gen_at_line_total_part_ten__[0-9a-f]{16}")
_HELPER_ARGS = {"price": "200", "quantity": "1"}


def _data(renamed: str = "") -> Any:
    """The cart contract; ``renamed`` is the id the declared discount check takes."""
    data = _in_place(_cart_data())
    if renamed:
        data["parts"][0]["functions"][1]["done"][0]["id"] = renamed
    return data


class _Loop:
    """Answer every call: line_total is wrong once, everything else is right."""

    def __init__(
        self,
        data: Any,
        *,
        restart: bool = False,
        budget: int | None = None,
        legacy_ids: bool = False,
    ) -> None:
        self.run = Run(3)
        self.restart = restart
        self.budget = budget
        self.legacy_ids = legacy_ids
        self.answers = 0
        request = request_for(data)
        if budget is not None:
            request = request.model_copy(update={"token_budget": budget})
        started = proofs(self.run, self.run.feed(request))
        self.queue: list[ModelTestRunRequest] = []
        tasks = self.run.tasks(started)
        order = ("line_total", "discounted", "cart_total")
        self.asks: list[tuple[str, ModelDelegationRequest]] = [
            (name, tasks[name]) for name in order
        ]

    def _reload(self) -> None:
        assert self.run.state is not None
        text = self.run.state.model_dump_json()
        if self.legacy_ids:
            # A row stored before this change holds generated ids without prefix and digest.
            text = re.sub(r"gen_(at_line_total_part_ten)__[0-9a-f]{16}", r"\1", text)
        self.run.state = ModelGenerationState.model_validate_json(text)

    def drive(self) -> None:
        wrong = True
        while self.asks or self.queue:
            if self.queue:
                test_run = self.queue.pop(0)
                assert self.run.state is not None
                call = self.run.state.pending.get(str(test_run.correlation_id))
                if call is None:
                    continue
                assert call.test_run is not None
                out = self.run.feed(run_tests(call.test_run))
            else:
                name, task = self.asks.pop(0)
                self.answers += 1
                body = RIGHT[name]
                if name == "line_total" and wrong:
                    body, wrong = _HELPER_NO_INT, False
                reply = answer(task.correlation_id, body)
                if self.budget is not None and self.answers == 3:
                    spent = {
                        "prompt_tokens": self.budget,
                        "total_tokens": self.budget,
                    }
                    reply = reply.model_copy(update=spent)
                out = self.run.feed(reply)
            if self.restart or self.legacy_ids:
                self._reload()
            self.queue += self.run.tests(out)
            self.asks += [(n, t) for n, t in self.run.tasks(out).items()]

    def requests(self) -> list[ModelTestRunRequest]:
        return [e for e in self.run.sent if isinstance(e, ModelTestRunRequest)]


def _the_generated_id() -> str:
    loop = _Loop(_data())
    loop.drive()
    return next(c for r in loop.requests() for c in r.check_ids if _NEW_ID.fullmatch(c))


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("renamed", ["", "at_line_total_part_ten"])
def test_generated_check_id_is_its_own_so_the_helper_gets_its_wrong_body_control(
    renamed: str, restart: bool
) -> None:
    loop = _Loop(_data(renamed), restart=restart)
    loop.drive()
    (end,) = loop.run.ended()
    assert end.outcome is EnumRunOutcome.TESTS_PASSED
    assert loop.answers == 5
    assert len(loop.requests()) == 18
    generated = {
        c for r in loop.requests() for c in r.check_ids if _NEW_ID.fullmatch(c)
    }
    (new,) = generated
    of_helper = [r for r in loop.requests() if new in r.check_ids]
    # The failing baseline, the passing repair and the wrong body put to this one check.
    assert any(r.check_ids == (new,) for r in of_helper)
    assert len(of_helper) == 3


def _boundary(run: _Run, **args: str) -> Any:
    (above,) = [c for c in run.contract.parts[0].level.done if c.id == "part_ten"]
    return run.boundary_check(above, "line_total", {**_HELPER_ARGS, **args})


def _admitted(data: Any = None) -> Run:
    """A run right after admission: its wrong-version test requests are pending."""
    run = Run(3)
    run.feed(request_for(_data() if data is None else data))
    return run


def test_generated_check_id_is_its_own_for_its_inputs_before_and_after_a_reload() -> (
    None
):
    run = _admitted()
    assert run.state is not None
    first = _boundary(_Run(run.state))
    other = _boundary(_Run(run.state), price="201")
    reloaded = ModelGenerationState.model_validate_json(run.state.model_dump_json())
    stored = reloaded.model_copy(update={"added_checks": {"line_total": (first,)}})
    assert _NEW_ID.fullmatch(first.id)
    assert _boundary(_Run(reloaded)).id == first.id
    assert _boundary(_Run(stored)).id == first.id
    assert other.id != first.id
    assert _boundary(_Run(stored), price="201").id == other.id


def _declared(run: Run, check_id: str) -> ModelDoneCheck:
    assert run.state is not None
    return next(c for c in run.state.contract.checks() if c.id == check_id)


def _probe(base: ModelDoneCheck, **changes: Any) -> ModelDoneCheck:
    return base.model_copy(update={"id": "probe", **changes})


def _with(run: Run, **updates: Any) -> None:
    assert run.state is not None
    run.state = run.state.model_copy(update=updates)


def _assert_refused_once(run: Run, named: str) -> None:
    assert run.state is not None
    before = run.state
    out = run.feed(_tick(0))
    (end,) = out.emissions
    assert end.outcome is EnumRunOutcome.REFUSED
    assert f"check id {named!r}" in end.error
    assert run.state is not None
    assert run.state.pending == before.pending
    assert run.state.sent == before.sent
    assert not run.feed(_tick(0)).emissions
    late = next(k for k, c in before.pending.items() if c.test_run is not None)
    call = before.pending[late]
    assert call.test_run is not None
    assert not run.feed(verdict(call.test_run)).emissions
    assert len(run.ended()) == 1


def _assert_goes_on(run: Run) -> None:
    assert run.state is not None
    before = run.state
    out = run.feed(_tick(0))
    assert not run.ended()
    assert not out.emissions
    assert run.state is not None
    assert run.state.outcome is None
    assert run.state.pending.keys() == before.pending.keys()


_DIFFERENCES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "function": ({}, {"function": "discounted"}),
    "arguments": ({}, {"arguments": ()}),
    "expected": ({}, {"expected": ModelTypedValue(type="int", value=7)}),
    "expected_error": (
        {"expected": None, "expected_error": "ValueError"},
        {"expected": None, "expected_error": "KeyError"},
    ),
    "returns_type": (
        {"expected": None, "returns_type": "int"},
        {"expected": None, "returns_type": "str"},
    ),
    "requirements": ({}, {"requirements": (2,)}),
    "source": ({}, {"source": "recorded_data"}),
    "calls": ({}, {"calls": ()}),
    "alternatives": ({}, {"alternatives": ()}),
}


@pytest.mark.parametrize("field", sorted(_DIFFERENCES))
def test_generated_check_id_is_its_own_over_every_field_of_a_stored_check(
    field: str,
) -> None:
    run = _admitted()
    base = _declared(run, "cart_ten")
    assert base.calls
    assert base.alternatives
    one, other = _DIFFERENCES[field]
    _with(
        run,
        added_checks={
            "cart_total": (_probe(base, **one),),
            "pricing": (_probe(base, **other),),
        },
    )
    _assert_refused_once(run, "probe")


def _record(value: dict[str, Any]) -> tuple[ModelArgument, ...]:
    typed = ModelTypedValue.model_construct(type="shop.Line", value=value)
    return (ModelArgument.model_construct(name="line", value=typed),)


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ({"a": 1, "b": {"c": 2, "d": 3}}, {"b": {"d": 3, "c": 2}, "a": 1}, True),
        ({"a": {"flag": True}}, {"a": {"flag": 1}}, False),
        ({"a": [1, 2]}, {"a": [2, 1]}, False),
    ],
    ids=["key_order", "true_is_not_one", "array_order"],
)
def test_generated_check_id_is_its_own_over_the_value_not_its_writing(
    one: dict[str, Any], other: dict[str, Any], same: bool
) -> None:
    run = _admitted()
    base = _declared(run, "cart_ten")
    _with(
        run,
        added_checks={
            "cart_total": (_probe(base, arguments=_record(one)),),
            "pricing": (_probe(base, arguments=_record(other)),),
        },
    )
    if same:
        _assert_goes_on(run)
    else:
        _assert_refused_once(run, "probe")


def test_generated_check_id_is_its_own_and_equal_copies_are_one_check() -> None:
    run = _admitted()
    base = _declared(run, "cart_ten")
    origin = ModelRepairOrigin(gate="part:pricing", check=base, previous_body="pass")
    _with(
        run,
        added_checks={"cart_total": (base,), "pricing": (base,)},
        origins={"cart_total": origin},
    )
    _assert_goes_on(run)


def test_generated_check_id_is_its_own_and_two_requests_may_share_an_id() -> None:
    run = _admitted()
    assert run.state is not None
    first = next(iter(run.state.pending.values()))
    _with(run, pending={**run.state.pending, str(uuid4()): first})
    _assert_goes_on(run)


def test_generated_check_id_is_its_own_against_a_stored_addition() -> None:
    run = _admitted()
    _with(
        run,
        added_checks={
            "line_total": (
                _declared(run, "line_two").model_copy(update={"requirements": (2,)}),
            )
        },
    )
    _assert_refused_once(run, "line_two")


def test_generated_check_id_is_its_own_against_a_stored_repair_origin() -> None:
    run = _admitted()
    check = _declared(run, "disc_ten").model_copy(update={"requirements": (2,)})
    origin = ModelRepairOrigin(gate="part:pricing", check=check, previous_body="pass")
    _with(run, origins={"discounted": origin})
    _assert_refused_once(run, "disc_ten")


@pytest.mark.parametrize("where", ["addition", "origin"])
def test_generated_check_id_is_its_own_and_never_the_type_check(where: str) -> None:
    run = _admitted()
    check = _declared(run, "line_two").model_copy(update={"id": TYPE_CHECK})
    if where == "addition":
        _with(run, added_checks={"line_total": (check,)})
    else:
        origin = ModelRepairOrigin(
            gate="part:pricing", check=check, previous_body="pass"
        )
        _with(run, origins={"line_total": origin})
    _assert_refused_once(run, TYPE_CHECK)


def test_generated_check_id_is_its_own_and_the_smallest_conflict_is_named() -> None:
    run = _admitted()
    later = _declared(run, "line_two").model_copy(update={"requirements": (2,)})
    sooner = _declared(run, "disc_ten").model_copy(update={"requirements": (2,)})
    _with(run, added_checks={"line_total": (later,), "discounted": (sooner,)})
    _assert_refused_once(run, "disc_ten")


@pytest.mark.parametrize(
    ("ids", "named"), [(("line_two", "line_two"), "line_two"), (("", ""), "")]
)
def test_generated_check_id_is_its_own_within_one_pending_request(
    ids: tuple[str, ...], named: str
) -> None:
    run = _admitted()
    assert run.state is not None
    key, call = next(iter(run.state.pending.items()))
    assert call.test_run is not None
    extra = ("zz", "zz")
    request = call.test_run.model_copy(update={"check_ids": (*ids, *extra)})
    pending = {**run.state.pending, key: call.model_copy(update={"test_run": request})}
    _with(run, pending=pending)
    _assert_refused_once(run, named)


@pytest.mark.parametrize("budget", [None, 1000])
def test_generated_check_id_is_its_own_or_the_proposal_refuses_the_run(
    budget: int | None,
) -> None:
    taken = _the_generated_id()
    loop = _Loop(_data(taken), budget=budget)
    loop.drive()
    (end,) = loop.run.ended()
    assert end.outcome is EnumRunOutcome.REFUSED
    assert end.test == taken
    assert f"check id {taken!r}" in end.error
    assert end.level is EnumGenerationLevel.PART
    # Nothing is asked after the part verdict: no baseline, no model call.
    assert loop.requests()[-1].level is EnumGenerationLevel.PART
    assert loop.run.state is not None
    assert not loop.run.state.pending
    assert not loop.run.state.origins
    assert not loop.run.state.added_checks
    assert not loop.run.state.gates["part:pricing"].asked
    assert loop.answers == 3


def test_generated_check_id_is_its_own_and_a_row_stored_before_goes_on() -> None:
    loop = _Loop(_data(), legacy_ids=True)
    loop.drive()
    (end,) = loop.run.ended()
    assert end.outcome is EnumRunOutcome.TESTS_PASSED
    assert len(loop.requests()) == 18
    assert loop.run.state is not None
    assert "at_line_total_part_ten" in loop.run.state.proven


def test_generated_check_id_is_its_own_for_a_long_name_through_the_report() -> None:
    check_id = (
        "gen_at_" + "a_very_long_name_of_a_level_check_" * 30 + "0123456789abcdef"
    )
    out = HandlerFunctionGenerationTest(
        time_limit=lambda: ModelFunctionGenerationTestOverlay(test_timeout_seconds=60)
    ).handle(
        _test_request(
            check_id,
            module="def double(x):\n    return x * 2\n",
            test=(
                "import module\n\n\n"
                f"def test_{check_id}() -> None:\n    assert module.double(2) == 4\n"
            ),
        )
    )
    (result,) = out.results
    assert (result.check_id, result.passed) == (check_id, True)


def test_generated_check_id_is_its_own_and_a_cut_name_is_a_missing_check(
    tmp_path: Path,
) -> None:
    check_id = "gen_at_" + "x" * 300 + "__0123456789abcdef"
    report = tmp_path / "report.xml"
    suite = ElementTree.Element("testsuite")
    ElementTree.SubElement(suite, "testcase", name=f"test_{check_id[:-4]}")
    ElementTree.ElementTree(suite).write(report)
    (result,) = _grade(_test_request(check_id), report, 0)
    assert result.failure is EnumCheckFailure.NOT_RUN
    assert not result.passed


def _test_request(
    check_id: str, *, module: str = "", test: str = ""
) -> ModelTestRunRequest:
    return ModelTestRunRequest(
        correlation_id=uuid4(),
        run_id=uuid4(),
        contract_hash="h",
        level=EnumGenerationLevel.FUNCTION,
        item="double",
        module_source=module,
        test_source=test,
        check_ids=(check_id,),
    )


# The limit of tries is asked only after the id of the new check: a refused run names its cause.

_HELPER_BLAMED = '["helper","discounted",1,"",{"amount":"200","percent":"10"}]'


def _second_blame(max_tries: int, data: Any) -> tuple[Run, ModelGenerationReduceOutput]:
    """line_total is repaired, the part then passes nothing, and ``discounted`` is blamed."""
    run, tasks = start(max_tries, data=data)
    for name in ("line_total", "discounted"):
        judged(
            run, tasks[name], _HELPER_NO_INT if name == "line_total" else RIGHT[name]
        )
    out = judged(run, tasks["cart_total"], RIGHT["cart_total"])
    (part,) = run.tests(out)
    (baseline,) = run.tests(run.feed(run_tests(part)))
    asked = run.feed(run_tests(baseline))
    out = judged(run, run.tasks(asked)["line_total"], RIGHT["line_total"])
    (part,) = run.tests(out)
    assert part.level is EnumGenerationLevel.PART
    # The repair reopened the part, so no check passes there now and none passing is no progress.
    failed = verdict(part, ("part_ten", "part_two"))
    results = tuple(
        r
        if r.check_id != "part_ten"
        else r.model_copy(update={"detail": _HELPER_BLAMED})
        for r in failed.results
    )
    return run, run.feed(failed.model_copy(update={"results": results}))


def _the_second_id() -> str:
    """With tries left the same verdict sends the new check of ``discounted``."""
    run, out = _second_blame(3, _data())
    (baseline,) = run.tests(out)
    (new,) = (
        c for c in baseline.check_ids if c.startswith("gen_at_discounted_part_ten__")
    )
    return new


@pytest.mark.parametrize("taken", [True, False], ids=["id_taken", "id_usable"])
def test_generated_check_id_is_its_own_and_is_asked_before_the_limit_of_tries(
    taken: bool,
) -> None:
    new = _the_second_id()
    data = _data()
    if taken:
        data["parts"][0]["functions"][0]["done"][0]["id"] = new
    run, out = _second_blame(1, data)
    (end,) = run.ended()
    assert run.state is not None
    assert run.state.gates["part:pricing"].tries == 1
    assert not run.tests(out)
    if taken:
        assert end.outcome is EnumRunOutcome.REFUSED
        assert end.test == new
        assert f"check id {new!r} does not name one check" in end.error
    else:
        assert end.outcome is EnumRunOutcome.STUCK
        assert (end.function, end.test) == ("discounted", "part_ten")


# The refusals of a stored open run, in the order the code has them. Each case holds one stored run that
# fits two neighbouring refusals and says which one its reader is told.

_OTHER_RUN = "another run"


def _stored_run(changes: dict[str, Any], *, clash: bool) -> tuple[Run, dict[str, Any]]:
    run = _admitted()
    assert run.state is not None
    row = _row(run.state)
    row["job_key"] = run.state.run_id.hex[:24]
    stored = row["run"]
    if clash:
        second = _declared(run, "line_two").model_copy(update={"requirements": (2,)})
        stored["added_checks"] = {"line_total": [second.model_dump(mode="json")]}
    stored.update(changes)
    return run, row


def _admission(run: Run, kind: str) -> Any:
    """The run command again, with another contract or with another run id under the same key."""
    assert run.state is not None
    message = _old_message("start", run.state)
    if kind == _OTHER_RUN:
        other = UUID(run.state.run_id.hex[:24] + "f" * 8)
        assert other != run.state.run_id
        changed: dict[str, object] = {"correlation_id": other}
    else:
        changed = {"contract": request_for(_data("renamed")).contract}
    return message.model_copy(
        update={"request": message.request.model_copy(update=changed)}
    )


@pytest.mark.parametrize(
    ("changes", "clash", "said"),
    [
        # Readable rows: version, digest, phase, check ids.
        ({"state_version": None}, False, "carries no version"),
        ({"state_version": 1, "contract_hash": "0" * 64}, False, "has version 1"),
        ({"contract_hash": "0" * 64, "phase": None}, False, "contract digest"),
        ({"phase": "closed"}, True, "phase does not fit"),
        # Rows this code cannot read ("lease" is a field it does not know).
        ({"state_version": None, "lease": "x"}, False, "carries no version"),
        ({"state_version": 3, "phase": "frozen"}, False, "has version 3"),
        ({"phase": "frozen", "lease": "x"}, False, "phase 'frozen' is not known"),
    ],
    ids=[
        "none_before_other_version",
        "version_before_digest",
        "digest_before_phase",
        "phase_before_check_id",
        "unread_none_before_other_version",
        "unread_version_before_phase",
        "unread_phase_before_the_rest",
    ],
)
def test_generated_check_id_is_its_own_and_the_stored_refusals_keep_their_order(
    changes: dict[str, Any], clash: bool, said: str
) -> None:
    run, row = _stored_run(changes, clash=clash)
    assert run.state is not None
    reduced, staged = _fold(json.dumps(row), _old_message("tick", run.state))
    (end,) = reduced.emissions
    assert end.outcome is EnumRunOutcome.REFUSED
    assert said in end.error
    assert staged is not None
    assert staged.state == "COMPLETED"


def test_generated_check_id_is_its_own_and_a_stored_clash_is_told_before_the_command() -> (
    None
):
    run, row = _stored_run({}, clash=True)
    reduced, staged = _fold(json.dumps(row), _admission(run, "another contract"))
    (end,) = reduced.emissions
    assert "check id 'line_two' does not name one check" in end.error
    assert staged is not None
    assert staged.state == "COMPLETED"


def test_generated_check_id_is_its_own_and_another_run_is_refused_before_an_unread_row() -> (
    None
):
    run, row = _stored_run({"state_version": None, "lease": "x"}, clash=False)
    assert run.state is not None
    reduced, staged = _fold(json.dumps(row), _admission(run, _OTHER_RUN))
    (end,) = reduced.emissions
    assert end.error == (
        f"the key of this run id is held by another run, {run.state.run_id}"
    )
    assert end.run_id != run.state.run_id
    assert staged is None
