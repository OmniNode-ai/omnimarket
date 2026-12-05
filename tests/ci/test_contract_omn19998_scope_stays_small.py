# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-19998: the alarm digest evidence is one item that claims no criterion the ticket lacks.

The repo evidence gate verifies the items a change adds or changes, plus every item that
names, or is named by, one of them, and runs the same set a second time at the merge base as
a must-fail control. An item that retires the bindings of a hundred others names a hundred
ids, pulls all of them into both runs, and their regression-guard tests pass at the merge
base, so the control is red and the job outlives its timeout.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT_LOADER: type[yaml.SafeLoader] | type[yaml.CSafeLoader] = getattr(
    yaml, "CSafeLoader", yaml.SafeLoader
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_ITEM_ID = "dod-omn19998-alarm-channel-slack-timestamp"


def _items() -> list[dict[str, Any]]:
    contract: dict[str, Any] = yaml.load(
        (REPO_ROOT / "contracts" / "OMN-19998.yaml").read_text(encoding="utf-8"),
        Loader=_CONTRACT_LOADER,
    )
    items: list[dict[str, Any]] = contract["dod_evidence"]
    return items


def _item() -> dict[str, Any]:
    return next(item for item in _items() if item["id"] == _ITEM_ID)


def test_the_alarm_digest_item_claims_no_criterion() -> None:
    item = _item()
    assert not item.get("binds_ac"), item.get("binds_ac")
    assert not item.get("ac_bindings"), item.get("ac_bindings")


def test_the_alarm_digest_item_names_no_other_item() -> None:
    ids = {item["id"] for item in _items()} - {_ITEM_ID}
    text = yaml.dump(_item())
    tokens = set(re.split(r"[\s,:;]+", text))
    assert not tokens & ids, sorted(tokens & ids)[:5]


def test_no_item_retires_bindings_across_the_contract() -> None:
    fan_out = {
        item["id"]: len(item["supersedes_ac_binding"])
        for item in _items()
        if item.get("supersedes_ac_binding")
    }
    assert not fan_out, fan_out


def test_the_alarm_digest_item_runs_the_two_test_files_it_names() -> None:
    commands = [shlex.split(check["check_value"]) for check in _item()["checks"]]
    named = [arg for argv in commands for arg in argv if arg.startswith("tests/")]
    assert len(named) == 2, named
    for path in named:
        assert (REPO_ROOT / path).is_file(), path
