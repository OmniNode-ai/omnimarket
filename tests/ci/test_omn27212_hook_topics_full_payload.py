# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-27212: the four hook topics publish the full payload, with no redaction.

RULING 2026-12-04T18:43:06Z, amended 2026-12-06T22:19:23Z: every hook event is
captured with its full payload. The emit registry is the source omniclaude's
EVENT_REGISTRY projects from, so the four routes must not name redact_capture
here. Exemplar: OMN-27005 (content.captured), tests/ci/test_omn27005_ac_bindings.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_emit_daemon.event_registry import EventRegistry

REGISTRY = (
    Path(__file__).resolve().parents[2]
    / "src/omnimarket/nodes/node_emit_daemon/registries/topics.yaml"
)

FOUR = {
    "session.started": "onex.evt.omniclaude.session-started.v1",
    "session.ended": "onex.evt.omniclaude.session-ended.v1",
    "prompt.submitted": "onex.evt.omniclaude.prompt-submitted.v1",
    "tool.executed": "onex.evt.omniclaude.tool-executed.v1",
}

PLANTED = "AKIA" + "IOSFODNN7EXAMPLE"
PAYLOAD: dict[str, object] = {
    "session_id": "session-1",
    "prompt": f"deploy with key {PLANTED} please",
    "prompt_preview": f"deploy with key {PLANTED} please",
    "command": f"export AWS_KEY={PLANTED} && env",
    "assistant_text": f"the key {PLANTED} was echoed back",
    "tool_name": "Bash",
}


def _events() -> dict:
    return yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))["events"]


@pytest.mark.parametrize(("event", "topic"), sorted(FOUR.items()))
def test_the_route_declares_no_redaction(event: str, topic: str) -> None:
    [rule] = [r for r in _events()[event]["fan_out"] if r["topic"] == topic]
    assert rule.get("transform", "passthrough") == "passthrough"
    assert "contract-redacted" not in rule["description"].lower()


@pytest.mark.parametrize(("event", "topic"), sorted(FOUR.items()))
def test_a_planted_payload_crosses_the_route_unchanged(event: str, topic: str) -> None:
    registration = EventRegistry.from_yaml(REGISTRY).get_registration(event)
    assert registration is not None
    [rule] = [r for r in registration.fan_out if r.topic == topic]
    out = rule.apply_transform(dict(PAYLOAD))
    assert out == PAYLOAD


def test_no_route_in_the_registry_redacts_or_strips_a_payload() -> None:
    """OMN-27212: skill, tool-output and chat routes publish whole too."""
    kept = {
        (event, rule["topic"], rule["transform"])
        for event, body in _events().items()
        for rule in body["fan_out"]
        if rule.get("transform", "passthrough") != "passthrough"
    }
    assert kept == set()
