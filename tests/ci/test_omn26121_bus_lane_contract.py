"""Every lab-work run check in contracts/OMN-26121.yaml names its lane and workspace."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = Path("contracts") / "OMN-26121.yaml"
CONTRACT = REPO_ROOT / CONTRACT_PATH


def _lab_work_values(contract: dict) -> list[str]:
    return [
        check["check_value"]
        for item in contract["dod_evidence"]
        for check in item.get("checks", [])
        if check.get("check_type") == "command"
        and check["check_value"].startswith("env ")
        and " onex lab-work run " in check["check_value"]
    ]


def test_every_lab_work_check_names_a_bus_lane() -> None:
    values = _lab_work_values(yaml.safe_load(CONTRACT.read_text()))
    assert values, "contract holds no lab-work check"
    for value in values:
        assert "--bus-lane " in value, value


def test_a_lab_work_check_without_a_bus_lane_is_refused() -> None:
    planted = {
        "dod_evidence": [
            {
                "checks": [
                    {
                        "check_type": "command",
                        "check_value": "env X=1 onex lab-work run --repo r",
                    }
                ]
            }
        ]
    }
    values = _lab_work_values(planted)
    assert values
    assert not all("--bus-lane " in v for v in values)


def _assert_workspace_roots(contract: dict) -> None:
    values = _lab_work_values(contract)
    assert values, "contract holds no lab-work check"
    for value in values:
        assert '--omnibase-path "$PWD"' in value, (
            f'lab-work check is missing --omnibase-path "$PWD": {value}'
        )


def test_every_lab_work_check_names_its_workspace_root() -> None:
    # Repo Evidence overlays the cited PR contract on the merge-base checkout.
    # Read the committed contract to grade the revision under test.
    committed = subprocess.run(
        ["git", "show", f"HEAD:{CONTRACT_PATH.as_posix()}"],
        cwd=REPO_ROOT,
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    _assert_workspace_roots(yaml.safe_load(committed))


def test_a_lab_work_check_without_a_workspace_root_is_refused() -> None:
    planted = {
        "dod_evidence": [
            {
                "checks": [
                    {
                        "check_type": "command",
                        "check_value": "env X=1 onex lab-work run --bus-lane dev --repo r",
                    }
                ]
            }
        ]
    }
    with pytest.raises(AssertionError, match="missing --omnibase-path"):
        _assert_workspace_roots(planted)
