# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A node whose only trigger is a command-topic subscription must declare what sends the command (OMN-22478).

A node that subscribes to command topics only, with no runtime-tick subscription and no schedule, runs when something
publishes its command. Nothing does unless the contract says what: a valid ``smoke_request`` cell, an on-demand entry
with an owner, or callers that exist.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_trigger_declaration_check_effect.handlers import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    EnumTriggerFindingReason,
    ModelTriggerCheckRequest,
    ModelTriggerCheckResult,
)

pytestmark = pytest.mark.unit

NODE = "node_command_only_probe"
CMD_TOPIC = "onex.cmd.omnimarket.probe-requested.v1"
TICK_TOPIC = "onex.evt.platform.runtime-tick.v1"
CELL: dict[str, Any] = {
    "topic": CMD_TOPIC,
    "tenant_role": "smoke",
    "payload_shape": {"as_of": "datetime"},
    "service_principal_ref": "settings:smoke/probe",
}


def _check(tmp_path: Path, **contract: Any) -> ModelTriggerCheckResult:
    path = tmp_path / "src" / "omnimarket" / "nodes" / NODE / "contract.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    body: dict[str, Any] = {
        "name": NODE,
        "event_bus": {"subscribe_topics": [CMD_TOPIC]},
    }
    body.update(contract)
    path.write_text(yaml.safe_dump(body), encoding="utf-8")
    return HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(
            root=str(tmp_path), contracts=(path.relative_to(tmp_path).as_posix(),)
        )
    )


def _reasons(result: ModelTriggerCheckResult) -> list[EnumTriggerFindingReason]:
    return [f.reason for f in result.findings]


def test_a_command_only_node_with_nothing_declared_is_refused(tmp_path: Path) -> None:
    result = _check(tmp_path)
    assert result.needing_trigger == 1
    assert _reasons(result) == [EnumTriggerFindingReason.NO_TRIGGER_DECLARED]


def test_a_declared_smoke_request_is_a_trigger(tmp_path: Path) -> None:
    result = _check(tmp_path, smoke_request=CELL)
    assert result.needing_trigger == 1
    assert result.findings == ()


def test_a_smoke_request_with_a_value_for_the_principal_is_no_declaration(
    tmp_path: Path,
) -> None:
    result = _check(
        tmp_path, smoke_request={**CELL, "service_principal_ref": "hunter2"}
    )
    assert _reasons(result) == [EnumTriggerFindingReason.INVALID_DECLARATION]
    assert "service_principal_ref" in result.findings[0].detail


def test_an_on_demand_entry_with_an_owner_is_a_trigger(tmp_path: Path) -> None:
    on_demand = {
        "command": "onex run-node node_command_only_probe",
        "owner": "Platform",
    }
    result = _check(tmp_path, runtime_dispatch={"on_demand": on_demand})
    assert result.needing_trigger == 1
    assert result.findings == ()


def test_callers_that_exist_are_a_trigger_and_missing_ones_are_refused(
    tmp_path: Path,
) -> None:
    caller = tmp_path / "src" / "omnimarket" / "handlers" / "sender.py"
    caller.parent.mkdir(parents=True)
    caller.write_text(f"# publishes the command of {NODE}\n", encoding="utf-8")
    declared = {"callers": [{"path": "src/omnimarket/handlers/sender.py"}]}
    assert _check(tmp_path, runtime_dispatch=declared).findings == ()
    missing = {"callers": [{"path": "src/omnimarket/handlers/nobody.py"}]}
    assert _reasons(_check(tmp_path, runtime_dispatch=missing)) == [
        EnumTriggerFindingReason.INVALID_DECLARATION
    ]


def test_a_tick_subscription_with_a_schedule_needs_nothing_more(tmp_path: Path) -> None:
    result = _check(
        tmp_path,
        event_bus={"subscribe_topics": [CMD_TOPIC, TICK_TOPIC]},
        schedule={"cron": "0 * * * *"},
    )
    assert result.needing_trigger == 0
    assert result.findings == ()


def test_a_node_that_subscribes_to_events_only_is_not_newly_judged(
    tmp_path: Path,
) -> None:
    result = _check(
        tmp_path,
        event_bus={"subscribe_topics": ["onex.evt.omnimarket.probe-done.v1"]},
    )
    assert result.needing_trigger == 0
    assert result.findings == ()
