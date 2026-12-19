# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""R8 sends its synthetic probe again after a not-admitted refusal, and a probe never admitted still fails (OMN-27757).

The recorded R8 event of 2026-12-17T06:30:49Z ended with ``-runs_sent``: the delegate command answered the synthetic send with
``probe_not_admitted: reason=organic_work_in_flight`` and the run ended there. These cases run the whole scenario against the real
HTTP lane with an injected command runner, so each case shows what the run records, not only what the send step raises.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from omnimarket.models.model_delegation_scenario import EnumScenarioConclusion
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers import (
    adapter_r8_lane,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.adapter_r8_lane import (
    HttpLane,
)
from tests.nodes.node_delegation_scenario_r8_effect.test_golden_chain_scenario_r8_effect import (
    SETTINGS,
    FakeTenantApi,
    build,
)

pytestmark = pytest.mark.unit

ORGANIC_FLIGHT = (
    "probe_not_admitted: reason=organic_work_in_flight; a probe request runs once per check per minimum interval "
    "and never ahead of lane work, so no rung was run"
)
MINIMUM_INTERVAL = ORGANIC_FLIGHT.replace(
    "organic_work_in_flight", "check_ran_within_minimum_interval"
)


def _refusal(reason: str) -> str:
    return json.dumps(
        {
            SETTINGS.delegate_id_key: "refused-run",
            SETTINGS.delegate_status_key: SETTINGS.delegate_failed_status,
            "result": {"terminal_payload": {"payload": {"error_message": reason}}},
        }
    )


def _lane_answering(
    monkeypatch: pytest.MonkeyPatch, refusals: list[str], api: FakeTenantApi
) -> tuple[HttpLane, list[Sequence[str]]]:
    """A lane whose first sends answer ``refusals`` in order; every later send is the admitted answer of the tenant fake."""
    sent: list[Sequence[str]] = []
    monkeypatch.setattr(adapter_r8_lane.time, "sleep", lambda _seconds: None)

    def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        assert timeout > 0
        sent.append(argv)
        if len(sent) <= len(refusals):
            return 1, _refusal(refusals[len(sent) - 1])
        return api.run(argv, timeout)

    lane = HttpLane(
        SETTINGS,
        {
            "R8_PROBE_API_BASE_URL": "https://api.example",
            "R8_PROBE_TENANT_API_KEY": "probe-key",
        },
        http_get=api.get,
        run_command=run,
    )
    return lane, sent


@pytest.mark.parametrize("reason", [ORGANIC_FLIGHT, MINIMUM_INTERVAL])
def test_r8_probe_not_admitted_resend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reason: str
) -> None:
    """The first send is refused, the second is admitted: the run sends again and records a success."""
    api = FakeTenantApi()
    lane, sent = _lane_answering(monkeypatch, [reason], api)
    handler, _, _ = build(tmp_path, lane)
    result = handler.run()
    assert "-runs_sent" not in result.assertions
    assert "+runs_sent_distinct" in result.assertions
    assert result.conclusion is EnumScenarioConclusion.SUCCESS
    assert len(sent) == 3  # refused synthetic, admitted synthetic, organic control


@pytest.mark.parametrize("reason", [ORGANIC_FLIGHT, MINIMUM_INTERVAL])
def test_r8_probe_never_admitted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reason: str
) -> None:
    """Every send in the budget is refused: the run ends -runs_sent with the refusal text, never a pass."""
    api = FakeTenantApi()
    lane, sent = _lane_answering(monkeypatch, [reason] * 10_000, api)
    handler, _, _ = build(tmp_path, lane)
    result = handler.run()
    assert result.assertions[-1] == "-runs_sent"
    assert result.conclusion is not EnumScenarioConclusion.SUCCESS
    assert "probe_not_admitted" in result.detail
    assert reason.split("reason=")[1].split(";")[0] in result.detail
    assert len(sent) >= 2


def test_r8_probe_not_admitted_resend_recorded_event_of_2026_12_17(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The recorded event: an organic flight refuses the first send. The run recorded -runs_sent then; it sends again now."""
    api = FakeTenantApi()
    lane, _ = _lane_answering(monkeypatch, [ORGANIC_FLIGHT, ORGANIC_FLIGHT], api)
    handler, _, _ = build(tmp_path, lane)
    result = handler.run()
    assert result.assertions[-1] != "-runs_sent"
    assert result.conclusion is EnumScenarioConclusion.SUCCESS
