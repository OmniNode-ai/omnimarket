# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings record, the two functions over it, and their join in the closer (OMN-28224).

Every expectation was written before either function was generated. The last three cases are this change's own: the
frozen rules do not settle a comment, a ``$`` quote form or a backslash before a line end.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_falsifier as closer,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_prefix import (
    EnumComparison,
    ModelPrefix,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    ModelCheckResult,
)

pytestmark = pytest.mark.unit

_IGNORED = frozenset({"PYTHONDONTWRITEBYTECODE"})
_ASKED = "env -u U -u V B=x=y A= PYTHONDONTWRITEBYTECODE=1"
_RAN = "env -u V -u U A= B=x=y timeout 1"
_WIRE: dict[str, Any] = {
    "set": {"B": "x=y", "A": ""},
    "unset": ["U", "V"],
    "time_limit": None,
}


def _exact(record: ModelPrefix, limit: int | None) -> None:
    assert type(record) is ModelPrefix
    assert type(record.set) is dict
    assert all(type(k) is str and type(v) is str for k, v in record.set.items())
    assert type(record.unset) is frozenset
    assert all(type(name) is str for name in record.unset)
    assert (
        record.time_limit is None if limit is None else type(record.time_limit) is int
    )
    assert record.set == {"B": "x=y", "A": ""}
    assert record.unset == frozenset({"U", "V"})
    assert record.time_limit == limit


@pytest.mark.parametrize("limit", [None, 1])
def test_the_record_round_trips_both_ways_in_any_order(limit: int | None) -> None:
    forward = json.dumps({**_WIRE, "time_limit": limit})
    backward = json.dumps(
        {"time_limit": limit, "unset": ["V", "U"], "set": {"A": "", "B": "x=y"}}
    )
    written = []
    for wire in (forward, backward):
        record = ModelPrefix.from_wire(wire)
        _exact(record, limit)
        written.append(record.model_dump_json())
        _exact(ModelPrefix.from_wire(written[-1]), limit)
    assert json.loads(written[0]) == json.loads(written[1])
    assert json.loads(written[0])["unset"] == ["U", "V"]


@pytest.mark.parametrize(
    ("change", "kind"),
    [
        ({"time_limit": True}, "int_type"),
        ({"time_limit": 1.0}, "int_type"),
        ({"time_limit": "1"}, "int_type"),
        ({"set": {"A": 1}}, "string_type"),
        ({"set": [["A", "1"]]}, "dict_type"),
        ({"extra": 1}, "extra_forbidden"),
        ({"unset": ["U", "U"]}, "value_error"),
        ({"unset": ["A"]}, "value_error"),
    ],
)
def test_a_malformed_record_is_refused(change: dict[str, object], kind: str) -> None:
    with pytest.raises(ValidationError) as refused:
        ModelPrefix.from_wire(json.dumps({**_WIRE, **change}))
    assert [error["type"] for error in refused.value.errors()] == [kind]


def test_a_record_without_its_time_limit_is_refused() -> None:
    wire = {k: v for k, v in _WIRE.items() if k != "time_limit"}
    with pytest.raises(ValidationError) as refused:
        ModelPrefix.from_wire(json.dumps(wire))
    assert [error["type"] for error in refused.value.errors()] == ["missing"]


@pytest.mark.parametrize(
    "wire",
    [
        '{"set": {"A": "1", "A": "2"}, "unset": [], "time_limit": null}',
        '{"set": {}, "unset": [], "time_limit": null, "time_limit": 1}',
    ],
)
def test_a_key_written_twice_is_refused_before_it_is_dropped(wire: str) -> None:
    with pytest.raises(ValueError, match="written twice"):
        ModelPrefix.from_wire(wire)


def test_the_two_functions_join_on_their_own_results() -> None:
    asked = closer.read_prefix(_ASKED, ran=False)
    ran = closer.read_prefix(_RAN, ran=True)
    assert asked is not None
    assert ran is not None
    assert type(asked) is ModelPrefix
    assert type(ran) is ModelPrefix
    assert asked.set == {"B": "x=y", "A": "", "PYTHONDONTWRITEBYTECODE": "1"}
    assert ran.set == {"A": "", "B": "x=y"}
    assert asked.unset == ran.unset == frozenset({"U", "V"})
    assert asked.time_limit is None
    assert type(ran.time_limit) is int
    assert ran.time_limit == 1
    assert closer.compare(asked, ran, _IGNORED) is EnumComparison.SAME
    assert closer.compare(asked, ran, frozenset()) is EnumComparison.SETTING_MISSING
    changed = closer.read_prefix(_RAN.replace("A=", "A=z"), ran=True)
    assert closer.compare(asked, changed, _IGNORED) is EnumComparison.SETTING_DIFFERS


@pytest.mark.parametrize(
    ("asked_more", "ran_more", "expected"),
    [
        (" PYTHONDONTWRITEBYTECODE=1", "", EnumComparison.ASKED_NOT_UNDERSTOOD),
        ("", " -u U", EnumComparison.RAN_NOT_UNDERSTOOD),
        (
            " PYTHONDONTWRITEBYTECODE=1",
            " -u U",
            EnumComparison.ASKED_NOT_UNDERSTOOD,
        ),
    ],
)
def test_a_failed_read_is_named_for_its_side(
    asked_more: str, ran_more: str, expected: EnumComparison
) -> None:
    bad_asked = _ASKED + asked_more
    bad_ran = _RAN.replace("env", "env" + ran_more)
    asked = closer.read_prefix(bad_asked, ran=False)
    ran = closer.read_prefix(bad_ran, ran=True)
    assert (asked is None) is bool(asked_more)
    assert (ran is None) is bool(ran_more)
    assert closer.compare(asked, ran, _IGNORED) is expected


def _answers(asked: str, ran: str) -> tuple[str, ...] | None:
    falsifier = closer.parse_falsifier("AC1", f"{asked} pytest tests/a.py")
    check = ModelCheckResult(
        evidence_id="c1",
        status=EnumCheckStatus.PASS,
        binds=("AC1",),
        proof_class="behavior",
        test_commands=(f"{ran} pytest tests/a.py",),
    )
    return closer.answering_checks(falsifier, (check,))


@pytest.mark.parametrize(
    ("asked", "ran", "answers"),
    [
        (_ASKED, _RAN, ("c1",)),
        (_ASKED, _RAN.replace("A=", "A=z"), None),
        (_ASKED + " PYTHONDONTWRITEBYTECODE=1", _RAN, None),
        (_ASKED, _RAN.replace("env", "env -u U"), None),
    ],
)
def test_the_closer_counts_only_a_run_with_the_asked_settings(
    asked: str, ran: str, answers: tuple[str, ...] | None
) -> None:
    assert _answers(asked, ran) == answers


def test_a_held_command_says_why() -> None:
    held = "set -a && pytest tests/a.py"
    assert closer.judge_wrapping("pytest tests/a.py", held, _IGNORED) == (
        "no_test_command",
        "ran_not_understood",
    )
    assert closer.judge_wrapping(
        "pytest tests/a.py", "A=1 pytest tests/a.py", _IGNORED
    ) == ("setting_extra",)


@pytest.mark.parametrize(
    "command",
    [
        "pytest tests/a.py # && pytest tests/b.py",
        "A=$'x' pytest tests/a.py",
        "pytest tests/a.py \\\n && pytest tests/b.py",
    ],
)
def test_own_case_a_form_the_rules_do_not_settle_is_held(command: str) -> None:
    assert closer.command_targets(command) == ()
    assert closer.judge_wrapping("pytest tests/a.py", command, _IGNORED) == (
        "ran_not_understood",
    )


def test_own_case_a_quoted_hash_is_an_ordinary_character() -> None:
    command = "pytest tests/a.py -k '# one' && pytest tests/b.py"
    assert [t.path for t in closer.command_targets(command)] == [
        "tests/a.py",
        "tests/b.py",
    ]


def test_the_order_of_settings_never_matters() -> None:
    asked = ModelPrefix(set={"A": "1", "B": "2"}, unset=frozenset(), time_limit=None)
    ran = ModelPrefix(set={"B": "2", "A": "1"}, unset=frozenset(), time_limit=60)
    assert closer.compare(asked, ran, _IGNORED) is EnumComparison.SAME
