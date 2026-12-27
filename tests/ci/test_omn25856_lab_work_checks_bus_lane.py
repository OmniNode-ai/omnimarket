# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Every lab-work check in the closer's contracts names a lane and a servable command.

The local Done gate runs each integration-proof check as written. An explicit
dev bus lane selects the broker. A direct executable from the lab worker's
allowlist runs across deployed worker revisions.
"""

from __future__ import annotations

import shlex
from itertools import pairwise
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_work_unit_effect import (
    DEFAULT_ALLOWED_EXECUTABLES,
)

pytestmark = pytest.mark.unit

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
TICKETS = (
    "OMN-22164",
    "OMN-22403",
    "OMN-25827",
    "OMN-25856",
    "OMN-25912",
    "OMN-26121",
    "OMN-26219",
    "OMN-26316",
    "OMN-26520",
    "OMN-26534",
    "OMN-26678",
    "OMN-26726",
    "OMN-26887",
)


def _lab_work_values(contract: dict) -> list[str]:
    values: list[str] = []
    for item in contract.get("dod_evidence", []):
        for check in item.get("checks", []):
            value = " ".join(str(check.get("check_value", "")).split())
            if (
                check.get("check_type") == "command"
                and " onex lab-work run " in f" {value} "
            ):
                values.append(value)
    return values


def _problems(value: str) -> list[str]:
    words = shlex.split(value)
    separator = words.index("--") if "--" in words else len(words)
    outer = words[:separator]
    inner = words[separator + 1 :]
    lanes = [
        word.removeprefix("--bus-lane=") if "=" in word else following
        for word, following in pairwise([*outer, ""])
        if word == "--bus-lane" or word.startswith("--bus-lane=")
    ]

    found: list[str] = []
    if lanes != ["dev"]:
        found.append("expected one --bus-lane dev")
    if not inner:
        found.append("missing inner command")
    elif Path(inner[0]).name == "env":
        found.append("inner command starts with env")
    elif Path(inner[0]).name not in DEFAULT_ALLOWED_EXECUTABLES:
        found.append(f"unsupported inner executable {inner[0]!r}")
    return found


@pytest.mark.parametrize("ticket", TICKETS)
def test_every_lab_work_check_is_servable(ticket: str) -> None:
    contract = yaml.safe_load((CONTRACTS / f"{ticket}.yaml").read_text())
    values = _lab_work_values(contract)
    assert values, f"{ticket} holds no lab-work check"
    for value in values:
        assert _problems(value) == [], value


@pytest.mark.parametrize(
    "lane",
    [
        "",
        "--bus-lane",
        "--bus-lane=",
        "--bus-lane wrong",
        "--bus-lane dev --bus-lane wrong",
    ],
)
def test_a_check_without_one_dev_bus_lane_is_refused(lane: str) -> None:
    planted = f"onex lab-work run --repo r --kind test {lane} -- uv run pytest x"
    assert _problems(planted) == ["expected one --bus-lane dev"]


def test_a_check_with_an_env_inner_command_is_refused() -> None:
    planted = "onex lab-work run --bus-lane dev --repo r --kind test -- env X=1 uv run pytest x"
    assert _problems(planted) == ["inner command starts with env"]


def test_a_check_with_another_disallowed_executable_is_refused() -> None:
    planted = (
        "onex lab-work run --bus-lane dev --repo r --kind test -- bash -c 'echo x'"
    )
    assert _problems(planted) == ["unsupported inner executable 'bash'"]


def test_a_missing_inner_command_is_refused() -> None:
    planted = "onex lab-work run --bus-lane dev --repo r --kind test --"
    assert _problems(planted) == ["missing inner command"]


def test_an_inner_lane_flag_is_not_an_outer_lane() -> None:
    planted = "onex lab-work run --repo r --kind test -- uv run pytest x --bus-lane dev"
    assert _problems(planted) == ["expected one --bus-lane dev"]


@pytest.mark.parametrize("lane", ["--bus-lane dev", "--bus-lane=dev"])
def test_a_servable_check_passes(lane: str) -> None:
    planted = f"env X=1 onex lab-work run {lane} --repo r --kind test -- /usr/bin/uv run pytest x"
    assert _problems(planted) == []
