# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The C15 check trigger sends the consumer's request shape once per tick and publishes nothing on a missing input (OMN-26963)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.models.overlay_documents.model_c15_check_trigger_overlay import (
    ModelC15CheckTriggerOverlay,
)
from omnimarket.nodes.node_c15_check_trigger_effect import (
    runtime_c15_check_trigger_tick as tick,
)
from omnimarket.nodes.node_c15_check_trigger_effect.handlers.handler_c15_check_trigger import (
    COMMAND_EVENT_TYPE,
    HandlerC15CheckTrigger,
    command_topic,
)
from omnimarket.nodes.node_c15_check_trigger_effect.models.model_c15_check_trigger import (
    ModelC15CheckCommand,
    ModelC15CheckTriggerRequest,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
INSTALLER = (
    REPO / "src/omnimarket/nodes/node_host_installer_registry_units/contract.yaml"
)
# the consumer's request model in omnibase_infra (extra="forbid"), less the fields this node leaves to the consumer's defaults.
CONSUMER_FIELDS_SENT = {
    "probe_url",
    "tenant",
    "task_type",
    "budget_ms",
    "terminal_bootstrap_servers",
    "quarantine_bootstrap_servers",
    "projection_dsn_env",
    "ledger_dsn_env",
    "expected_ledger_hops",
    "deploy_agent_url",
    "deploy_wait_seconds",
    "timeout_seconds",
}
CONSUMER_TOPIC = "onex.cmd.platform.chain-canary-check.v1"
SETTINGS = ModelC15CheckTriggerOverlay(
    probe_url="https://gateway.example.test",
    tenant="dev-canary-tenant",
    terminal_bootstrap_servers="broker.example.test:9092",
)
FULL_ENV: dict[str, str] = {}


class _Recorder:
    def __init__(self, accept: bool = True) -> None:
        self.sent: list[dict[str, object]] = []
        self._accept = accept

    def publish(self, **kwargs: object) -> bool:
        self.sent.append(dict(kwargs))
        return self._accept


def _request() -> ModelC15CheckTriggerRequest:
    request, reason = tick.request_from_inputs(FULL_ENV, SETTINGS)
    assert request is not None, reason
    return request


def test_the_command_carries_exactly_the_consumer_request_fields() -> None:
    assert set(ModelC15CheckCommand.model_fields) == CONSUMER_FIELDS_SENT


def test_the_contract_topic_is_the_one_the_consumer_subscribes_to() -> None:
    assert command_topic() == CONSUMER_TOPIC


def test_one_handle_publishes_one_command_with_the_consumer_event_type() -> None:
    recorder = _Recorder()
    result = HandlerC15CheckTrigger(recorder).handle(_request())
    assert result.published
    assert len(recorder.sent) == 1
    sent = recorder.sent[0]
    assert sent["topic"] == CONSUMER_TOPIC
    assert sent["event_type"] == COMMAND_EVENT_TYPE == "platform.chain-canary-check"
    payload = sent["payload"]
    assert isinstance(payload, Mapping)
    assert set(payload) == CONSUMER_FIELDS_SENT
    assert payload["tenant"] == "dev-canary-tenant"
    assert payload["terminal_bootstrap_servers"] == "broker.example.test:9092"
    assert payload["timeout_seconds"] == 900.0
    # an input the environment leaves unset is the empty value the consumer leaves off the skill command
    assert payload["deploy_agent_url"] == ""
    assert payload["budget_ms"] == 0


@pytest.mark.parametrize(
    "missing", ["probe_url", "tenant", "terminal_bootstrap_servers"]
)
def test_a_missing_setting_publishes_nothing_and_exits_3(
    missing: str, tmp_path: Path
) -> None:
    recorder = _Recorder()
    settings = SETTINGS.model_copy(update={missing: None})
    code = tick.main(
        ["--state-dir", str(tmp_path)],
        environ=FULL_ENV,
        publisher=recorder,
        settings=settings,
    )
    assert code == 3
    assert recorder.sent == []
    evidence = json.loads((tmp_path / "last-run.json").read_text())
    assert evidence["published"] is False
    assert missing in evidence["reason"]


def test_the_environment_alone_no_longer_supplies_the_required_inputs(
    tmp_path: Path,
) -> None:
    recorder = _Recorder()
    code = tick.main(
        ["--state-dir", str(tmp_path)],
        environ={"ONEX_C15_PROBE_URL": "https://gateway.example.test"},
        publisher=recorder,
        settings=ModelC15CheckTriggerOverlay(),
    )
    assert code == 3
    assert recorder.sent == []


def test_the_terminal_broker_comes_from_the_store_never_from_the_environment(
    tmp_path: Path,
) -> None:
    recorder = _Recorder()
    code = tick.main(
        ["--state-dir", str(tmp_path)],
        environ={"ONEX_C15_TERMINAL_BOOTSTRAP_SERVERS": "env-broker.example.test:9092"},
        publisher=recorder,
        settings=SETTINGS,
    )
    assert code == 0
    payload = recorder.sent[0]["payload"]
    assert isinstance(payload, Mapping)
    assert payload["terminal_bootstrap_servers"] == "broker.example.test:9092"


def test_a_full_environment_publishes_once_and_writes_the_evidence(
    tmp_path: Path,
) -> None:
    recorder = _Recorder()
    code = tick.main(
        ["--state-dir", str(tmp_path)],
        environ=FULL_ENV,
        publisher=recorder,
        settings=SETTINGS,
    )
    assert code == 0
    assert len(recorder.sent) == 1
    evidence = json.loads((tmp_path / "last-run.json").read_text())
    assert evidence["published"] is True
    assert evidence["topic"] == CONSUMER_TOPIC


def test_a_refusing_bus_exits_1_with_the_refusal_in_the_evidence(
    tmp_path: Path,
) -> None:
    code = tick.main(
        ["--state-dir", str(tmp_path)],
        environ=FULL_ENV,
        publisher=_Recorder(accept=False),
        settings=SETTINGS,
    )
    assert code == 1
    assert json.loads((tmp_path / "last-run.json").read_text())["published"] is False


def test_the_probe_flag_prints_one_line_and_publishes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    recorder = _Recorder()
    assert tick.main(["--probe"], environ={}, publisher=recorder) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "probe_ok"}
    assert recorder.sent == []


def test_the_host_installer_declares_the_unit_the_contract_names() -> None:
    contract = yaml.safe_load(
        (
            REPO / "src/omnimarket/nodes/node_c15_check_trigger_effect/contract.yaml"
        ).read_text()
    )
    unit_name = contract["runtime_dispatch"]["host_unit"]["unit"]
    unit = yaml.safe_load(INSTALLER.read_text())["units"][unit_name]
    assert unit["platform"] == "systemd"
    assert unit["schedule"]["start_interval"] == 3600
    assert unit["schedule"]["run_timeout_s"] == 150
    assert unit["schedule"]["run_timeout_s"] < unit["schedule"]["start_interval"]
    assert unit["environment_file"] == ".config/onex/c15-chain-canary-check.env"
    assert unit["module"].endswith("runtime_c15_check_trigger_tick")
    assert (REPO / unit["entry_file"]).is_file()
