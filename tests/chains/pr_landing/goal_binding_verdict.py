# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a published command and the flight in its row carry one binding (OMN-28612)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

BINDING_FIELDS = ("generation", "judgment_id", "repository", "pr_number", "head_sha")


def binding_differences(
    command: Mapping[str, Any], flight: Mapping[str, Any] | None, expect_bound: bool
) -> list[str]:
    """Name each way the command and the flight disagree; empty means they agree."""
    if flight is None:
        return ["no flight"]
    if not expect_bound:
        differences: list[str] = []
        if "goal_binding" in command:
            differences.append("field present while unbound: command")
        if "goal_binding" in flight:
            differences.append("field present while unbound: flight")
        return differences
    differences = []
    command_binding = command.get("goal_binding")
    flight_binding = flight.get("goal_binding")
    if command_binding is None:
        differences.append("missing in command")
    if flight_binding is None:
        differences.append("missing in flight")
    if differences:
        return differences
    for name in BINDING_FIELDS:
        if name not in command_binding or name not in flight_binding:
            differences.append(f"incomplete: {name}")
        elif command_binding[name] != flight_binding[name]:
            differences.append(f"differs: {name}")
    for key in sorted(command_binding):
        if key not in BINDING_FIELDS:
            differences.append(f"unexpected: {key}")
    return differences
