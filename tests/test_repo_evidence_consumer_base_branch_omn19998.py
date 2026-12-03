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
