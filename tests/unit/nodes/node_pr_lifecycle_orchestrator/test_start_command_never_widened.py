# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A start command of the sweep is refused when its selection cannot be read (OMN-28698).

What was named is what is looked at, or nothing is. Each case runs through the
command model, the standalone reader, the module entry and the real orchestrator.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from pydantic import ValidationError

from tests.helpers import pr_sweep_start_world as world

_ONE = {"repos": "acme-test/widget"}

_REFUSED: dict[str, dict[str, Any]] = {
    "numbers-empty-list": {**_ONE, "pr_numbers": []},
    "numbers-null": {**_ONE, "pr_numbers": None},
    "numbers-empty-text": {**_ONE, "pr_numbers": ""},
    "numbers-blank-text": {**_ONE, "pr_numbers": "   "},
    "numbers-commas-only": {**_ONE, "pr_numbers": " , ,"},
    "numbers-boolean": {**_ONE, "pr_numbers": [True]},
    "numbers-seven-and-true": {**_ONE, "pr_numbers": [7, True]},
    "numbers-zero": {**_ONE, "pr_numbers": [0]},
    "numbers-negative": {**_ONE, "pr_numbers": [-1]},
    "numbers-text-item": {**_ONE, "pr_numbers": ["7"]},
    "numbers-float-item": {**_ONE, "pr_numbers": [7.0]},
    "numbers-word": {**_ONE, "pr_numbers": "seven"},
    "numbers-zero-in-text": {**_ONE, "pr_numbers": "0"},
    "repos-empty-list": {"repos": []},
    "repos-null": {"repos": None},
    "repos-empty-text": {"repos": ""},
    "repos-blank-text": {"repos": "  "},
    "repos-commas-only": {"repos": ",,"},
    "repos-blank-items": {"repos": ["", " "]},
    "repos-null-item": {"repos": [None]},
    "repos-number-item": {"repos": [7]},
    "repos-comma-in-item": {"repos": ["a,b"]},
    "numbers-without-repo": {"pr_numbers": [7]},
    "numbers-with-two-repos": {"repos": "a,b", "pr_numbers": [7]},
    "numbers-with-two-repo-items": {"repos": ["a", "b"], "pr_numbers": [7]},
    "unknown-field": {**_ONE, "pr_number": [7]},
    "unreadable-preview-choice": {**_ONE, "dry_run": "perhaps"},
    "unreadable-loop-choice": {**_ONE, "loop_until_done": None},
}

_ACCEPTED: dict[str, tuple[dict[str, Any], str, tuple[int, ...]]] = {
    "absent": ({}, "", ()),
    "named": ({"repos": "widget", "pr_numbers": [7, 8]}, "OmniNode-ai/widget", (7, 8)),
    "same-number-twice": ({**_ONE, "pr_numbers": [7, 7]}, "acme-test/widget", (7,)),
    "number-text-list": ({**_ONE, "pr_numbers": "7, 8"}, "acme-test/widget", (7, 8)),
    "two-repos": ({"repos": ["a", "b"]}, "OmniNode-ai/a,OmniNode-ai/b", ()),
}


@pytest.mark.unit
@pytest.mark.parametrize("fields", _REFUSED.values(), ids=_REFUSED)
def test_model_refuses(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        world.StartCommand.model_validate(world.payload(**fields))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fields", "repos", "numbers"), _ACCEPTED.values(), ids=_ACCEPTED
)
def test_model_reads_as_named(
    fields: dict[str, Any], repos: str, numbers: tuple[int, ...]
) -> None:
    command = world.StartCommand.model_validate(world.payload(**fields))

    assert (command.repos, command.pr_numbers) == (repos, numbers)


@pytest.mark.unit
def test_a_default_command_serialized_is_read_again() -> None:
    command = world.StartCommand(correlation_id=uuid4(), run_id="again")

    wire = command.model_dump_json()

    assert "repos" not in json.loads(wire), "an unset selection is left out"
    assert "pr_numbers" not in json.loads(wire)
    assert world.StartCommand.model_validate_json(wire) == command


@pytest.mark.unit
def test_contract_serializes_no_default_selection() -> None:
    contract = yaml.safe_load(
        (
            Path(world.orchestrator_module.__file__).parents[1] / "contract.yaml"
        ).read_text(encoding="utf-8")
    )

    for name in ("repos", "pr_numbers"):
        field = contract["inputs"][name]
        assert "default" not in field, f"{name} writes a default selection"
        assert "absent" in field["description"].lower()


@pytest.mark.unit
@pytest.mark.parametrize("fields", _REFUSED.values(), ids=_REFUSED)
def test_reader_refuses_with_one_failed_event(
    monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    body = world.payload(**fields)

    for message in (body, world.envelope(body)):
        arms, completed, failed = world.run_consumer(monkeypatch, message)

        assert arms.commands == [], "a sweep started"
        assert arms.inventory == [], "a sweep started"
        assert completed == []
        assert [f["correlation_id"] for f in failed] == [body["correlation_id"]]


@pytest.mark.unit
@pytest.mark.parametrize("fields", _REFUSED.values(), ids=_REFUSED)
def test_module_entry_refuses(
    monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    arms, code = world.run_module(
        monkeypatch, json.dumps(world.envelope(world.payload(**fields)))
    )

    assert code != 0
    assert arms.commands == [], "a sweep started"
    assert arms.inventory == [], "a sweep started"


@pytest.mark.unit
def test_reader_id_is_set_before_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    body = world.payload(repos=[])
    del body["correlation_id"]

    arms, completed, failed = world.run_consumer(monkeypatch, body)

    assert arms.commands == []
    assert completed == []
    assert len(failed) == 1
    UUID(failed[0]["correlation_id"])


_OUTER = {
    "outer-numbers-differ": ({"pr_numbers": [7]}, {"pr_numbers": [7, 8], **_ONE}),
    "outer-numbers-none-inside": ({"pr_numbers": [7]}, dict(_ONE)),
    "outer-repos": ({"repos": "acme-test/widget"}, {}),
    "outer-preview": ({"dry_run": True}, {}),
    "outer-one-pass": ({"loop_until_done": False}, {}),
}


@pytest.mark.unit
@pytest.mark.parametrize(("outer", "inner"), _OUTER.values(), ids=_OUTER)
def test_a_choice_beside_the_inner_object_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    outer: dict[str, Any],
    inner: dict[str, Any],
) -> None:
    message = world.envelope(world.payload(**inner), **outer)

    arms, completed, failed = world.run_consumer(monkeypatch, message)
    assert arms.commands == []
    assert completed == []
    assert len(failed) == 1
    arms, code = world.run_module(monkeypatch, json.dumps(message))
    assert arms.commands == []
    assert code != 0


@pytest.mark.unit
def test_different_tracing_ids_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    message = world.envelope(world.payload(), correlation_id=str(uuid4()))

    arms, completed, failed = world.run_consumer(monkeypatch, message)
    assert arms.commands == []
    assert completed == []
    assert len(failed) == 1
    arms, code = world.run_module(monkeypatch, json.dumps(message))
    assert arms.commands == []
    assert code != 0


@pytest.mark.unit
def test_reader_keeps_an_id_only_the_envelope_carries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = world.payload(dry_run=True)
    trace = body.pop("correlation_id")

    arms, completed, failed = world.run_consumer(
        monkeypatch, world.envelope(body, correlation_id=trace)
    )

    assert failed == []
    assert [str(c.correlation_id) for c in arms.commands] == [trace]
    assert [c["correlation_id"] for c in completed] == [trace]


@pytest.mark.unit
@pytest.mark.parametrize(
    "broken",
    [b'{"repos": ', b"\xff\xfe", b"[1]", b'"text"', b'{"payload": null}'],
    ids=["damaged-json", "invalid-utf8", "a-list", "a-string", "null-payload"],
)
def test_an_unreadable_message_fails_and_the_next_one_runs(
    monkeypatch: pytest.MonkeyPatch, broken: bytes
) -> None:
    good = world.payload(dry_run=True, **_ONE)

    arms, completed, failed = world.run_consumer(monkeypatch, broken, good)

    assert len(failed) == 1
    UUID(failed[0]["correlation_id"])
    assert [c.run_id for c in arms.commands] == ["start-case"]
    assert len(completed) == 1


@pytest.mark.unit
@pytest.mark.parametrize("fields", _REFUSED.values(), ids=_REFUSED)
def test_orchestrator_is_never_asked(
    monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    arms = world.use_recording(monkeypatch)

    with pytest.raises(ValidationError):
        world.run_handler(monkeypatch, world.StartCommand(**world.payload(**fields)))

    assert arms.touched() == set()


@pytest.mark.unit
def test_orchestrator_asks_every_arm_for_named_changes_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = world.StartCommand(**world.every_arm(repos=world.REPO, pr_numbers=[7, 8]))

    arms = world.run_handler(monkeypatch, command)

    assert arms.enumerated == [], "a named selection lists no open changes"
    assert arms.inventory == [(world.REPO, (7, 8))]
    assert arms.merge == [(world.REPO, 7)]
    assert arms.fix == [(world.REPO, 8)]
    assert arms.verify == [(world.REPO, 7)]
    assert arms.prune == [(world.REPO, 7)]
    assert set(arms.stall) == world.named(world.REPO, 7, 8)


@pytest.mark.unit
def test_orchestrator_asks_every_named_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = world.StartCommand(
        **world.every_arm(repos=f"{world.REPO},{world.OTHER_REPO}")
    )

    arms = world.run_handler(monkeypatch, command)

    assert [repo for repo, _ in arms.inventory] == [world.REPO, world.OTHER_REPO]
    assert "*" not in arms.enumerated, "the organisation was listed"


@pytest.mark.unit
def test_not_done_with_no_preview_and_no_loop_is_one_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = world.payload(dry_run=False, loop_until_done=False, **_ONE)

    arms, completed, failed = world.run_consumer(monkeypatch, body, not_done=True)

    assert failed == []
    assert len(completed) == 1
    assert completed[0]["final_state"] == "NOT_DONE"
    assert len(arms.inventory) == 1


@pytest.mark.unit
@pytest.mark.parametrize("preview", [True, False], ids=["preview", "live"])
def test_a_finished_sweep_of_two_named_changes_answers_these_two(
    monkeypatch: pytest.MonkeyPatch, preview: bool
) -> None:
    body = world.every_arm(repos=world.REPO, pr_numbers=[7, 9], dry_run=preview)

    arms, completed, failed = world.run_consumer(monkeypatch, world.envelope(body))

    assert failed == []
    [done] = completed
    assert done["final_state"] == "COMPLETE"
    assert arms.enumerated == [], "open changes were listed"
    assert arms.inventory == [(world.REPO, (7, 9))]
    assert done["prs_inventoried"] == 2
    answered = {(c["repo"], c["pr_number"]) for c in done["conclusions"]}
    if preview:
        # A preview only classifies for verification; nothing is written.
        assert arms.merge + arms.fix + arms.prune + arms.stall == [], "a preview wrote"
        assert answered == set()
        assert done["prs_merged"] == 0
    else:
        assert answered == world.named(world.REPO, 7, 9)
        assert arms.merge == [(world.REPO, 7), (world.REPO, 9)]
        assert arms.fix == []
        assert done["prs_merged"] == 2
