# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The C16 check trigger sends the consumer's request shape once per tick and publishes nothing on a missing input (OMN-26963)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_c16_check_trigger_effect import (
    runtime_c16_check_trigger_tick as tick,
)
from omnimarket.nodes.node_c16_check_trigger_effect.handlers.handler_c16_check_trigger import (
    COMMAND_EVENT_TYPE,
    HandlerC16CheckTrigger,
    command_topic,
)
from omnimarket.nodes.node_c16_check_trigger_effect.models.model_c16_check_trigger import (
    ModelC16CheckCommand,
    ModelC16CheckTriggerRequest,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
INSTALLER = (
    REPO / "src/omnimarket/nodes/node_host_installer_registry_units/contract.yaml"
)
# omnibase_infra ModelC16ReceiptIdentityRequest (extra="forbid") at origin/dev d29e30804, less the fields this node leaves
# to the consumer's defaults (probe_script, replay_path, record_path).
CONSUMER_FIELDS_SENT = {
    "base_url",
    "credential_ref",
    "terminal_topic",
    "runner_identity",
    "budget_seconds",
    "timeout_seconds",
}
CONSUMER_TOPIC = "onex.cmd.platform.c16-receipt-identity-check.v1"
FULL_ENV = {
    "ONEX_C16_BASE_URL": "https://gateway.example.test",
    "ONEX_C16_CREDENTIAL_REF": "ONEX_C16_API_KEY",
    "ONEX_C16_TERMINAL_TOPIC": "onex.evt.platform.delegation-terminal.v1",
    "ONEX_C16_RUNNER_IDENTITY": "lab-h202",
}


class _Recorder:
    def __init__(self, accept: bool = True) -> None:
        self.sent: list[dict[str, object]] = []
        self._accept = accept

    def publish(self, **kwargs: object) -> bool:
        self.sent.append(dict(kwargs))
        return self._accept


def _request() -> ModelC16CheckTriggerRequest:
    request, reason = tick.request_from_environment(FULL_ENV)
    assert request is not None, reason
    return request


def test_the_command_carries_exactly_the_consumer_request_fields() -> None:
    assert set(ModelC16CheckCommand.model_fields) == CONSUMER_FIELDS_SENT


def test_the_contract_topic_is_the_one_the_consumer_subscribes_to() -> None:
    assert command_topic() == CONSUMER_TOPIC


def test_one_handle_publishes_one_command_with_the_consumer_event_type() -> None:
    recorder = _Recorder()
    result = HandlerC16CheckTrigger(recorder).handle(_request())
    assert result.published
    assert len(recorder.sent) == 1
    sent = recorder.sent[0]
    assert sent["topic"] == CONSUMER_TOPIC
    assert (
        sent["event_type"]
        == COMMAND_EVENT_TYPE
        == "platform.c16-receipt-identity-check"
    )
    payload = sent["payload"]
    assert isinstance(payload, Mapping)
    assert set(payload) == CONSUMER_FIELDS_SENT
    assert payload["credential_ref"] == "ONEX_C16_API_KEY"


@pytest.mark.parametrize("missing", sorted(FULL_ENV))
def test_a_missing_input_publishes_nothing_and_exits_3(
    missing: str, tmp_path: Path
) -> None:
    recorder = _Recorder()
    env = {k: v for k, v in FULL_ENV.items() if k != missing}
    code = tick.main(["--state-dir", str(tmp_path)], environ=env, publisher=recorder)
    assert code == 3
    assert recorder.sent == []
    evidence = json.loads((tmp_path / "last-run.json").read_text())
    assert evidence["published"] is False
    assert missing in evidence["reason"]


def test_a_full_environment_publishes_once_and_writes_the_evidence(
    tmp_path: Path,
) -> None:
    recorder = _Recorder()
    code = tick.main(
        ["--state-dir", str(tmp_path)], environ=FULL_ENV, publisher=recorder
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
            REPO / "src/omnimarket/nodes/node_c16_check_trigger_effect/contract.yaml"
        ).read_text()
    )
    unit_name = contract["runtime_dispatch"]["host_unit"]["unit"]
    unit = yaml.safe_load(INSTALLER.read_text())["units"][unit_name]
    assert unit["platform"] == "systemd"
    assert unit["schedule"]["start_interval"] == 1800
    assert unit["schedule"]["run_timeout_s"] == 60
    assert unit["schedule"]["run_timeout_s"] < unit["schedule"]["start_interval"]
    assert unit["environment_file"] == ".config/onex/c16-receipt-identity-check.env"
    assert unit["module"].endswith("runtime_c16_check_trigger_tick")
    assert (REPO / unit["entry_file"]).is_file()
