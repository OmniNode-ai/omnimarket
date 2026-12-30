# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings record, the two functions over it, and their join in the closer (OMN-28224).

Every expectation was written before either function was generated. The last three cases are this change's own: the
frozen rules do not settle a comment, a ``$`` quote form or a backslash before a line end.
"""

from __future__ import annotations

import json
import sys
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    handler_sprint_closer_eligibility as eligibility,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_falsifier as closer,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_prefix import (
    EnumComparison,
    ModelPrefix,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    EnumFalsifierKind,
    ModelCheckResult,
    ModelCriterionFalsifier,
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
    return eligibility.answering_checks(falsifier, (check,))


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


# One test for each fault that stayed green, each through the way a closer pass goes: the falsifier is read from the
# ticket's own criterion line and a passing check bound to that criterion is asked whether it answers it.
_TEST = "uv run pytest tests/a.py"
_UNREAD = "the settings in front of its test command are not understood"
# What Python takes for a blank and a shell does not: the shell's blanks are space and tab, a newline ends a command.
_NOT_SHELL_BLANKS = [
    pytest.param(chr(code), id=f"U+{code:04X}")
    for code in range(sys.maxunicode + 1)
    if chr(code).isspace() and chr(code) not in " \t\n"
]


def _criterion(asked: str) -> ModelCriterionFalsifier:
    line = (
        f"- [ ] AC1: the sum is right -- falsifier: {asked}, failing at the merge base"
    )
    (falsifier,) = closer.parse_falsifiers(line)
    return falsifier


def _closes(asked: str, ran: str) -> tuple[str, ...] | None:
    check = ModelCheckResult(
        evidence_id="c1",
        status=EnumCheckStatus.PASS,
        binds=("AC1",),
        proof_class="behavior",
        test_commands=(ran,),
    )
    return eligibility.answering_checks(_criterion(asked), (check,))


@pytest.mark.parametrize(
    "prefix", ["", "A=1 ", "env -u A ", "env A=1 ", "env -u U A=1 "]
)
def test_a_run_with_exactly_the_asked_settings_is_counted(prefix: str) -> None:
    """The ticket is closed on a run made as its criterion asked."""
    assert _closes(prefix + _TEST, prefix + _TEST) == ("c1",)


def test_a_value_the_shell_expands_is_not_counted_without_env() -> None:
    """No ticket is closed on a run whose value was whatever the shell held in X."""
    assert _closes(f"A=$X {_TEST}", f"A=$X {_TEST}") is None


def test_a_value_the_shell_expands_is_not_counted_behind_env() -> None:
    """No ticket is closed on a run behind env whose value was whatever the shell held in X."""
    assert _closes(f"env A=$X {_TEST}", f"env A=$X {_TEST}") is None


@pytest.mark.parametrize(
    ("asked", "ran"),
    [("A=2", "A=1 A=2"), ("env A=2", "env A=1 A=2"), ("env -u U", "env -u U -u U")],
)
def test_a_run_that_names_a_setting_twice_is_not_counted(asked: str, ran: str) -> None:
    """No ticket is closed on a run that writes one setting twice."""
    assert _closes(f"{asked} {_TEST}", f"{ran} {_TEST}") is None


def test_an_asked_time_limit_is_not_met_by_a_run_without_one() -> None:
    """A criterion that asks for a time limit is not closed by a run that had none."""
    assert _closes(f"timeout 5 {_TEST}", _TEST) is None


def test_a_setting_beyond_the_asked_one_is_not_counted() -> None:
    """A criterion that asks for A=1 is not closed by a run that also set B."""
    assert _closes(f"A=1 {_TEST}", f"A=1 B=2 {_TEST}") is None


@pytest.mark.parametrize(
    ("asked", "ran"), [("env -u A", "env A=1"), ("env A=1", "env -u A")]
)
def test_set_and_unset_are_not_the_same(asked: str, ran: str) -> None:
    """A criterion that wants a name set is not closed by a run that removed it, nor the reverse."""
    assert _closes(f"{asked} {_TEST}", f"{ran} {_TEST}") is None


@pytest.mark.parametrize(
    ("asked", "ran"), [("", "PYTHONPATH=other "), ("PYTHONPATH=src ", "")]
)
def test_the_import_path_is_compared(asked: str, ran: str) -> None:
    """No ticket is closed on a run that imported other code than its criterion asked for."""
    assert _closes(asked + _TEST, ran + _TEST) is None


def test_an_unread_earlier_test_holds_the_later_one() -> None:
    """No ticket is closed on a test that ran after a step the closer could not read."""
    assert _closes(_TEST, f"A=$X uv run pytest tests/b.py && {_TEST}") is None


def test_only_a_plain_cd_is_passed_over() -> None:
    """No ticket is closed on a test run in a directory only the shell knew; a plain cd still counts."""
    assert _closes(_TEST, f"cd $D && {_TEST}") is None
    assert _closes(_TEST, f"cd sub && {_TEST}") == ("c1",)


def test_unread_asked_settings_are_named() -> None:
    """The report tells the ticket's owner that the settings are what was not read."""
    assert _criterion(f"A=$X {_TEST}").reason == _UNREAD


def test_unread_asked_settings_are_not_listed_as_a_test_run() -> None:
    """The report does not tell the owner that a test run is awaited when no run could ever answer."""
    falsifier = _criterion(f"A=$X {_TEST}")
    assert falsifier.kind is not EnumFalsifierKind.TEST_RUN
    assert falsifier.targets == ()


def test_an_asked_time_limit_is_refused_as_a_setting() -> None:
    """The owner is told the time limit in front is what was not read, not that no test command was found."""
    assert _criterion(f"timeout 5 {_TEST}").reason == _UNREAD


def test_a_time_limit_too_long_to_be_a_number_is_not_understood() -> None:
    """One absurd check command leaves its criterion open and does not stop the closer pass."""
    ran = f"timeout {'9' * 5000} {_TEST}"
    assert _closes(_TEST, ran) is None
    assert closer.judge_wrapping(_TEST, ran, _IGNORED) == ("ran_not_understood",)


@pytest.mark.parametrize("blank", _NOT_SHELL_BLANKS)
def test_a_blank_a_shell_does_not_split_on_is_not_read_as_one(blank: str) -> None:
    """No ticket is closed on a run whose value holds the character, or which never set the second name."""
    assert _closes(f"A=1 {_TEST}", f"A=1{blank} {_TEST}") is None
    assert _closes(f"A=1 B=2 {_TEST}", f"A=1{blank}B=2 {_TEST}") is None
    for ran in (f"{blank}{_TEST}", f"{_TEST}{blank}"):
        assert closer.command_targets(ran) == ()
        assert closer.judge_wrapping(_TEST, ran, _IGNORED) == ("ran_not_understood",)
    assert closer.judge_wrapping(f"A=1{blank} {_TEST}", _TEST, _IGNORED) == (
        "asked_not_understood",
    )


@pytest.mark.parametrize("blank", _NOT_SHELL_BLANKS)
def test_inside_quotes_the_character_is_an_ordinary_one(blank: str) -> None:
    """A run that selects tests by a quoted expression is read as before."""
    for quote in ("'", '"'):
        ran = f"{_TEST} -k {quote}x{blank}y{quote}"
        assert [t.keyword for t in closer.command_targets(ran)] == [f"x{blank}y"]


@pytest.mark.parametrize("blank", _NOT_SHELL_BLANKS)
def test_the_character_in_an_asked_command_leaves_the_criterion_open(
    blank: str,
) -> None:
    """A ticket is not closed on a run of less than, or other than, what its criterion line holds."""
    for asked in (
        f"A=1{blank} {_TEST}",
        f"A=1{blank}B=2 {_TEST}",
        f"{_TEST} -n 4{blank}tests/b.py",
    ):
        falsifier = _criterion(asked)
        assert falsifier.kind is not EnumFalsifierKind.TEST_RUN
        assert falsifier.targets == ()


@pytest.mark.parametrize("blank", _NOT_SHELL_BLANKS)
def test_the_character_around_the_asked_command_changes_nothing(blank: str) -> None:
    """A criterion line an editor left such a character in, outside its command, is read as before."""
    line = f"- [ ] AC1: sum -- falsifier:{blank}{_TEST} -q, failing{blank}at the merge base{blank}"
    (falsifier,) = closer.parse_falsifiers(line)
    assert falsifier.kind is EnumFalsifierKind.TEST_RUN
    assert [t.path for t in falsifier.targets] == ["tests/a.py"]


@pytest.mark.parametrize(
    "ran",
    [
        pytest.param(
            r"uv run pytest tests/a.py -p $'x\'' || true #'",
            id="dollar-single-quote",
        ),
        pytest.param(
            r'uv run pytest tests/a.py -p $"x"',
            id="dollar-double-quote",
        ),
    ],
)
def test_a_run_with_an_ununderstood_quote_form_is_not_counted(ran: str) -> None:
    """A ticket must not be closed by a run whose quoting the checker cannot understand."""
    assert _closes(_TEST, ran) is None
    assert closer.command_targets(ran) == ()
    assert closer.judge_wrapping(_TEST, ran, _IGNORED) == ("ran_not_understood",)


@pytest.mark.parametrize(
    "status",
    [
        pytest.param(member, id=member.name)
        for member in EnumCheckStatus
        if member is not EnumCheckStatus.PASS
    ],
)
def test_a_non_passing_check_does_not_answer_the_criterion(
    status: EnumCheckStatus,
) -> None:
    """A ticket must not be closed by a check that did not pass."""
    check = ModelCheckResult(
        evidence_id="c1",
        status=status,
        binds=("AC1",),
        proof_class="behavior",
        test_commands=(_TEST,),
    )
    assert eligibility.answering_checks(_criterion(_TEST), (check,)) is None


def test_a_passing_check_bound_to_another_criterion_does_not_answer() -> None:
    """A ticket must not be closed by evidence bound to a different criterion."""
    check = ModelCheckResult(
        evidence_id="c1",
        status=EnumCheckStatus.PASS,
        binds=("AC2",),
        proof_class="behavior",
        test_commands=(_TEST,),
    )
    assert eligibility.answering_checks(_criterion(_TEST), (check,)) is None


def test_a_passing_check_bound_to_the_criterion_answers() -> None:
    """A ticket is closed by a passing check bound to its own criterion."""
    check = ModelCheckResult(
        evidence_id="c1",
        status=EnumCheckStatus.PASS,
        binds=("AC1",),
        proof_class="behavior",
        test_commands=(_TEST,),
    )
    assert eligibility.answering_checks(_criterion(_TEST), (check,)) == ("c1",)


def test_a_setting_unset_then_set_in_one_env_is_not_understood() -> None:
    """A ticket must not be closed when the asked settings cannot be understood."""
    asked = f"env -u U U=1 {_TEST}"
    assert _closes(asked, asked) is None
    assert _criterion(asked).reason == _UNREAD


def test_a_run_with_an_ununderstood_operator_sequence_is_not_counted() -> None:
    """A ticket must not be closed by a run whose operators the checker cannot understand."""
    ran = r"uv run pytest tests/a.py -n x&&\&&echo \$"
    assert _closes(_TEST, ran) is None
    assert closer.command_targets(ran) == ()
    assert closer.judge_wrapping(_TEST, ran, _IGNORED) == ("ran_not_understood",)
