# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A hand-over lists the inputs a real caller can send, each run, with its result (OMN-28559)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckResult,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    _check,
    _contract,
    _repo,
)

pytestmark = pytest.mark.unit

ITEM = "contracts/OMN-1.yaml:caller-inputs:"
CASES = ("empty", "missing", "twice", "late", "too_large", "called_part_error")


def _with(cell: object) -> str:
    """The fixture contract with ``cell`` as its list; None leaves the list out."""
    document = yaml.safe_load(_contract())
    if cell is None:
        del document["context"]
    else:
        document["context"]["caller_inputs"] = cell
    return yaml.safe_dump(document, sort_keys=False)


def _entries(*cases: str) -> list[dict[str, str]]:
    return [{"case": c, "input": f"{c} sent", "result": "refused"} for c in cases]


@pytest.mark.parametrize(
    ("cell", "missing"),
    [
        (None, CASES),
        ([], CASES),
        ("empty, missing", CASES),
        (_entries(*CASES[:-1]), CASES[-1:]),
        ([*_entries(*CASES[:-1]), {"case": CASES[-1], "input": "x"}], CASES[-1:]),
        (
            [*_entries(*CASES[:-1]), {"case": CASES[-1], "input": "x", "result": "  "}],
            CASES[-1:],
        ),
        (_entries("empty", "empty"), CASES[1:]),
    ],
    ids=[
        "no list",
        "an empty list",
        "not a list",
        "a case left out",
        "no result",
        "a blank result",
        "one case twice",
    ],
)
def test_a_hand_over_without_the_whole_list_is_refused(
    tmp_path: Path, cell: object, missing: tuple[str, ...]
) -> None:
    result = _check(_repo(tmp_path, contract=_with(cell)))

    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    assert result.item == f"{ITEM}missing={','.join(missing)}"


def _follow_up(tmp_path: Path, rewrite: str) -> ModelRsdHandoverCheckResult:
    """A change to a contract the base already holds: one evidence item more, and its list."""
    earlier = _with(_entries(*CASES))
    document = yaml.safe_load(earlier)
    document["dod_evidence"].append(
        {**document["dod_evidence"][0], "id": "dod-fixture-follow-up"}
    )
    document["context"]["caller_inputs"] = [
        {**entry, "result": rewrite} for entry in _entries(*CASES)
    ]
    return _check(
        _repo(
            tmp_path,
            base_files={"contracts/OMN-1.yaml": earlier},
            change_files={
                "contracts/OMN-1.yaml": yaml.safe_dump(document, sort_keys=False)
            },
        )
    )


def test_the_list_of_an_earlier_change_does_not_count(tmp_path: Path) -> None:
    result = _follow_up(tmp_path, "refused")

    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    assert result.item == f"{ITEM}unchanged"


def test_a_list_this_change_wrote_anew_is_taken(tmp_path: Path) -> None:
    result = _follow_up(tmp_path, "survived")

    assert result.verdict is EnumHandoverVerdict.READY, result
