# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Accept the bound-check count of two ticket contract versions (OMN-28374).

The expected counts are read by hand from the written rule, never from a model and never
from the node. ``fixtures/`` holds both versions of four contracts changed by merged pull
requests of this repository, as git held them before and after each change:
omn28325 248e8c269c, omn18296 ecd9944390, omn19260 974ec561d1, omn22182 eb262442fc.

A planted wrong decision is the node's decision with one condition of the rule taken away.
It is made by changing what the node is told, so no second implementation of the rule is
written here. Each must disagree with a hand-counted case.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_contract_bound_checks_compute.handlers.handler_contract_bound_checks_compute import (
    HandlerContractBoundChecksCompute,
)
from omnimarket.nodes.node_contract_bound_checks_compute.models.model_contract_bound_checks_compute import (
    ModelContractBoundChecksComputeRequest,
)

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).parent / "fixtures"
_HANDLER_MODULE_FILE = inspect.getfile(HandlerContractBoundChecksCompute)
_ID_LINE = re.compile(
    r"""^(?P<head>\s*(?:-\s+)?id:\s*)(?P<quote>["']?)(?P<id>dod-[\w-]+)(?P=quote)[ \t]*$""",
    re.MULTILINE,
)

Answer = tuple[int, list[str]]
Decide = Callable[[str, str], Answer]

# name, fixture stem, expected count, expected ids, why
_RECORDED: list[tuple[str, str, Answer]] = [
    # One new item binds a criterion and has one check. The other two new items are a
    # deploy probe that binds nothing and an item scoped local_done_gate.
    ("new_bound_item", "omn28325", (1, ["dod-omn28325-closer-unread-ticket"])),
    # One new item binds a criterion and has two checks; one repeats a check of another
    # item, which counts because the comparison is within the item of the same id.
    ("two_checks", "omn18296", (2, ["dod-omn18296-stored-bound-holds-run-alone"])),
    # One new bound item with one check. The command that changed is in an item scoped
    # local_done_gate, so it counts nothing.
    ("changed_gate_command", "omn19260", (1, ["dod-omn19260-delegation-path"])),
    # Two items changed their description and binds_ac, no check changed, and both
    # counted before.
    ("rebound_items_same_checks", "omn22182", (0, [])),
]


_ITEM_KEYS = ("id", "binds_ac", "execution_scope", "checks")
_CHECK_KEYS = ("check_type", "check_value")


def _selected(row: Any, keys: tuple[str, ...]) -> Any:
    """What a caller hands the part: the declared keys a row has, values untouched."""
    if not isinstance(row, dict):
        return row
    return {key: row[key] for key in keys if key in row}


def _selected_item(item: Any) -> Any:
    row = _selected(item, _ITEM_KEYS)
    if isinstance(row, dict) and isinstance(row.get("checks"), list):
        row["checks"] = [_selected(check, _CHECK_KEYS) for check in row["checks"]]
    return row


def _parsed_items(text: str) -> list[dict[str, object]]:
    """The dod_evidence list of a contract text, parsed and selected by the caller."""
    loaded = yaml.safe_load(text) if text.strip() else None
    return [_selected_item(i) for i in (loaded or {}).get("dod_evidence") or []]


def _decide(before_text: str, after_text: str) -> Answer:
    result = HandlerContractBoundChecksCompute().handle(
        ModelContractBoundChecksComputeRequest(
            before=_parsed_items(before_text), after=_parsed_items(after_text)
        )
    )
    return result.bound_checks, result.items


def _recorded_texts(stem: str) -> tuple[str, str]:
    return (
        (_FIXTURES / f"{stem}_before.txt").read_text(encoding="utf-8"),
        (_FIXTURES / f"{stem}_after.txt").read_text(encoding="utf-8"),
    )


def _flip_id_quotes(text: str) -> str:
    """Quote every plain item id and unquote every quoted one."""

    def flip(match: re.Match[str]) -> str:
        quote = "" if match["quote"] else '"'
        return f"{match['head']}{quote}{match['id']}{quote}"

    flipped, count = _ID_LINE.subn(flip, text)
    assert count == len(yaml.safe_load(text)["dod_evidence"]), "an item id was missed"
    assert flipped != text
    return flipped


def _contract(*items: dict[str, Any]) -> str:
    return yaml.safe_dump({"ticket_id": "T", "dod_evidence": list(items)})


def _item(
    item_id: str,
    *commands: str,
    binds: list[str] | None = None,
    scope: str | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": item_id,
        "checks": [{"check_type": "command", "check_value": c} for c in commands],
    }
    if binds is not None:
        item["binds_ac"] = binds
    if scope is not None:
        item["execution_scope"] = scope
    return item


# name, before, after, expected answer
_WRITTEN: list[tuple[str, str, str, Answer]] = [
    ("no_file_before", "", _contract(_item("a", "x", binds=["AC1"])), (1, ["a"])),
    ("item_without_criterion", "", _contract(_item("a", "x")), (0, [])),
    ("empty_binds_ac", "", _contract(_item("a", "x", binds=[])), (0, [])),
    (
        "local_done_gate_item",
        "",
        _contract(_item("a", "x", binds=["AC1"], scope="local_done_gate")),
        (0, []),
    ),
    (
        "unchanged_item",
        _contract(_item("a", "x", binds=["AC1"])),
        _contract(_item("a", "x", binds=["AC1"])),
        (0, []),
    ),
    # Each of the two has an equal check before, so neither is added or changed.
    (
        "repeated_unchanged_check",
        _contract(_item("a", "x", binds=["AC1"])),
        _contract(_item("a", "x", "x", binds=["AC1"])),
        (0, []),
    ),
    (
        "changed_command",
        _contract(_item("a", "x", binds=["AC1"])),
        _contract(_item("a", "y", binds=["AC1"])),
        (1, ["a"]),
    ),
    (
        "changed_check_type",
        _contract(_item("a", "x", binds=["AC1"])),
        _contract(
            {
                "id": "a",
                "binds_ac": ["AC1"],
                "checks": [{"check_type": "test_passes", "check_value": "x"}],
            }
        ),
        (1, ["a"]),
    ),
    (
        "reordered_checks",
        _contract(_item("a", "x", "y", binds=["AC1"])),
        _contract(_item("a", "y", "x", binds=["AC1"])),
        (0, []),
    ),
    (
        "newly_bound_item",
        _contract(_item("a", "x")),
        _contract(_item("a", "x", binds=["AC1"])),
        (1, ["a"]),
    ),
    (
        "left_local_done_gate",
        _contract(_item("a", "x", binds=["AC1"], scope="local_done_gate")),
        _contract(_item("a", "x", binds=["AC1"], scope="hosted_and_local")),
        (1, ["a"]),
    ),
    (
        "removed_item_and_check",
        _contract(_item("a", "x", "y", binds=["AC1"]), _item("b", "z", binds=["AC2"])),
        _contract(_item("a", "x", binds=["AC1"])),
        (0, []),
    ),
    (
        "two_equal_checks",
        "",
        _contract(_item("a", "x", "x", binds=["AC1"])),
        (2, ["a"]),
    ),
    (
        "ids_in_the_order_of_after",
        "",
        _contract(_item("b", "x", binds=["AC1"]), _item("a", "y", binds=["AC2"])),
        (2, ["b", "a"]),
    ),
]


@pytest.mark.parametrize(
    ("stem", "expected"),
    [(stem, expected) for _, stem, expected in _RECORDED],
    ids=[name for name, _, _ in _RECORDED],
)
def test_recorded_contract_count(stem: str, expected: Answer) -> None:
    assert _decide(*_recorded_texts(stem)) == expected


@pytest.mark.parametrize(
    ("stem", "expected"),
    [(stem, expected) for _, stem, expected in _RECORDED],
    ids=[name for name, _, _ in _RECORDED],
)
def test_recorded_quoted_and_plain_ids_count_the_same(
    stem: str, expected: Answer
) -> None:
    before, after = _recorded_texts(stem)
    twins = (
        (_flip_id_quotes(before), after),
        (before, _flip_id_quotes(after)),
        (_flip_id_quotes(before), _flip_id_quotes(after)),
    )
    for twin in twins:
        assert _decide(*twin) == expected


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [(before, after, expected) for _, before, after, expected in _WRITTEN],
    ids=[name for name, _, _, _ in _WRITTEN],
)
def test_written_rule_case(before: str, after: str, expected: Answer) -> None:
    assert _decide(before, after) == expected


def _rewrite(text: str, change: Callable[[dict[str, Any]], None]) -> str:
    if not text:
        return text
    loaded = yaml.safe_load(text)
    for item in loaded["dod_evidence"]:
        change(item)
    return yaml.safe_dump(loaded)


def _counts_item_without_criterion(before: str, after: str) -> Answer:
    def bind(item: dict[str, Any]) -> None:
        item["binds_ac"] = item.get("binds_ac") or ["ANY"]

    return _decide(_rewrite(before, bind), _rewrite(after, bind))


def _counts_local_done_gate_item(before: str, after: str) -> Answer:
    def unscope(item: dict[str, Any]) -> None:
        item.pop("execution_scope", None)

    return _decide(_rewrite(before, unscope), _rewrite(after, unscope))


def _counts_unchanged_item(before: str, after: str) -> Answer:
    return _decide("", after)


def _misses_changed_command(before: str, after: str) -> Answer:
    def forget_command(item: dict[str, Any]) -> None:
        for check in item["checks"]:
            check["check_value"] = ""

    return _decide(_rewrite(before, forget_command), _rewrite(after, forget_command))


def _refusing_cases(decide: Decide) -> list[str]:
    """The names of the hand-counted cases a decision answers wrongly."""
    cases = [
        (name, *_recorded_texts(stem), expected) for name, stem, expected in _RECORDED
    ] + _WRITTEN
    return [
        name
        for name, before, after, expected in cases
        if decide(before, after) != expected
    ]


@pytest.mark.parametrize(
    ("planted", "refused_by"),
    [
        (_counts_item_without_criterion, "item_without_criterion"),
        (_counts_local_done_gate_item, "local_done_gate_item"),
        (_counts_unchanged_item, "unchanged_item"),
        (_misses_changed_command, "changed_command"),
    ],
    ids=[
        "item_without_criterion",
        "local_done_gate_item",
        "unchanged_item",
        "changed_command",
    ],
)
def test_planted_wrong_decision_is_refused(planted: Decide, refused_by: str) -> None:
    assert _refusing_cases(_decide) == []
    assert refused_by in _refusing_cases(planted)


def test_contract_names_the_terminal_topic() -> None:
    path = Path(_HANDLER_MODULE_FILE).parents[1] / "contract.yaml"
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    topic = "onex.evt.omnimarket.contract-bound-checks-counted.v1"
    assert contract["event_bus"]["publish_topics"] == [topic]
    assert contract["terminal_event"] == topic


_GOOD_CHECK = {"check_type": "command", "check_value": "x"}
_GOOD = {"id": "a", "binds_ac": ["AC1"], "checks": [_GOOD_CHECK]}
_MALFORMED: list[tuple[str, Any]] = [
    ("checks_is_text", {**_GOOD, "checks": "x"}),
    ("checks_is_missing", {"id": "a", "binds_ac": ["AC1"]}),
    ("binds_ac_is_text", {**_GOOD, "binds_ac": "AC1"}),
    ("checks_is_null", {**_GOOD, "checks": None}),
    ("check_is_text", {**_GOOD, "checks": ["x"]}),
    ("check_value_is_missing", {**_GOOD, "checks": [{"check_type": "command"}]}),
    (
        "check_value_is_a_number",
        {**_GOOD, "checks": [{**_GOOD_CHECK, "check_value": 1}]},
    ),
    ("id_is_missing", {"binds_ac": ["AC1"], "checks": [_GOOD_CHECK]}),
    ("item_is_text", "a"),
]


@pytest.mark.parametrize("side", ["before", "after"])
@pytest.mark.parametrize(
    "item",
    [item for _, item in _MALFORMED],
    ids=[name for name, _ in _MALFORMED],
)
def test_malformed_row_is_refused_and_never_counted(item: Any, side: str) -> None:
    texts = {"before": "", "after": ""}
    texts[side] = _contract(item)

    with pytest.raises(ValidationError):
        _decide(texts["before"], texts["after"])
