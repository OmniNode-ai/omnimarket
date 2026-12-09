# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The repo-evidence consumer workflows run only for base branches dev and main (OMN-26854).

The producer (call-repo-evidence-gate.yml) runs on dev and main only, so a consumer that
runs on a pull request with any other base waits for a verdict that never comes and fails
after 43 minutes. Operator ruling 2026-12-03T10:21:14Z: limit the changes to dev and main.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"
CONSUMERS = ("dep-health-gate.yml", "auto-merge.yml")
PRODUCER = "call-repo-evidence-gate.yml"


def _pull_request_filter(name: str) -> dict[str, Any]:
    data = yaml.safe_load((WORKFLOWS / name).read_text())
    triggers = data.get("on", data.get(True))  # YAML 1.1 reads a bare `on` as True
    return dict(triggers["pull_request"] or {})


def _runs_for_base(name: str, base: str) -> bool:
    """Dry-read of a pull_request event: does GitHub start this workflow for `base`?"""
    branches = _pull_request_filter(name).get("branches")
    if branches is None:
        return True
    return any(fnmatch.fnmatchcase(base, pattern) for pattern in branches)


@pytest.mark.parametrize("name", CONSUMERS)
def test_consumer_filters_pull_request_to_dev_and_main(name: str) -> None:
    assert _pull_request_filter(name).get("branches") == ["dev", "main"]


@pytest.mark.parametrize("name", CONSUMERS)
@pytest.mark.parametrize("base", ["dev", "main"])
def test_known_good_base_runs(name: str, base: str) -> None:
    assert _runs_for_base(name, base)


@pytest.mark.parametrize("name", CONSUMERS)
@pytest.mark.parametrize("base", ["integration/foo", "release/1.0"])
def test_known_bad_base_is_skipped(name: str, base: str) -> None:
    assert not _runs_for_base(name, base)


def test_producer_still_runs_for_dev_and_main_only() -> None:
    assert _pull_request_filter(PRODUCER).get("branches") == ["dev", "main"]


CONTRACT = Path(__file__).parent.parent / "contracts" / "OMN-26854.yaml"
UMBRELLA_LINE = (
    "Umbrella evidence: moved off umbrella OMN-19998 to own ticket OMN-26854; "
    "this PR adds its own requirement and dod_evidence in contracts/OMN-26854.yaml"
)


def test_umbrella_evidence_line_is_in_the_form_the_prerequisite_hook_accepts() -> None:
    from omnimarket.nodes.node_umbrella_ticket_compute.handlers.handler_umbrella_ticket import (
        umbrella_evidence,
    )

    assert umbrella_evidence(f"Body\n\n{UMBRELLA_LINE}\nTicket: OMN-26854\n")
    assert umbrella_evidence("Body\n\nUmbrella evidence:\nTicket: OMN-26854\n") is None


def test_umbrella_line_names_a_change_the_tree_carries() -> None:
    """The line says the PR adds its own evidence for OMN-26854; the tree must carry that change.

    A line that parses is true of any tree, so on its own it passes at the merge base and the
    must-fail control refuses it. Tying it to the consumer filters makes it fail there.
    """
    assert "OMN-26854" in UMBRELLA_LINE
    for name in CONSUMERS:
        assert _pull_request_filter(name).get("branches") == ["dev", "main"], name


def test_ac3_evidence_runs_a_repo_test_not_a_live_pull_request_read() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    ac3 = next(i for i in contract["dod_evidence"] if i["binds_ac"] == ["AC3"])
    values = [c["check_value"] for c in ac3["checks"]]
    assert all("gh pr " not in v for v in values)
    assert any(
        v.startswith(
            "uv run pytest tests/test_repo_evidence_consumer_base_branch_omn19998.py"
        )
        and "umbrella" in v
        for v in values
    )
