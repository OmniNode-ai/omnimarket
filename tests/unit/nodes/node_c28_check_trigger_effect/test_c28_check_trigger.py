# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The C28 check trigger sends the consumer's request shape once per tick and publishes nothing on a missing input (OMN-26963)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.models.overlay_documents.model_c28_check_trigger_overlay import (
    ModelC28CheckTriggerOverlay,
)
from omnimarket.nodes.node_c28_check_trigger_effect import (
    runtime_c28_check_trigger_tick as tick,
)
from omnimarket.nodes.node_c28_check_trigger_effect.handlers.handler_c28_check_trigger import (
    COMMAND_EVENT_TYPE,
    HandlerC28CheckTrigger,
    command_topic,
)
from omnimarket.nodes.node_c28_check_trigger_effect.models.model_c28_check_trigger import (
    ModelC28CheckCommand,
    ModelC28CheckTriggerRequest,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
INSTALLER = (
    REPO / "src/omnimarket/nodes/node_host_installer_registry_units/contract.yaml"
)
# the consumer's request model in omnibase_infra (extra="forbid"), less the fields this node leaves to the consumer's defaults.
CONSUMER_FIELDS_SENT = {"compose_project", "base_url", "timeout_seconds"}
CONSUMER_TOPIC = "onex.cmd.platform.c28-consumer-flow-check.v1"
SETTINGS = ModelC28CheckTriggerOverlay(
    compose_project="omnibase-infra",
    base_url="http://dev-runtime.example.test:8085",
)
FULL_ENV: dict[str, str] = {}


class _Recorder:
    def __init__(self, accept: bool = True) -> None:
        self.sent: list[dict[str, object]] = []
        self._accept = accept

    def publish(self, **kwargs: object) -> bool:
        self.sent.append(dict(kwargs))
        return self._accept


def _request() -> ModelC28CheckTriggerRequest:
    request, reason = tick.request_from_inputs(FULL_ENV, SETTINGS)
    assert request is not None, reason
    return request


def test_the_command_carries_exactly_the_consumer_request_fields() -> None:
    assert set(ModelC28CheckCommand.model_fields) == CONSUMER_FIELDS_SENT


def test_the_contract_topic_is_the_one_the_consumer_subscribes_to() -> None:
    assert command_topic() == CONSUMER_TOPIC


def test_one_handle_publishes_one_command_with_the_consumer_event_type() -> None:
    recorder = _Recorder()
    result = HandlerC28CheckTrigger(recorder).handle(_request())
    assert result.published
    assert len(recorder.sent) == 1
    sent = recorder.sent[0]
    assert sent["topic"] == CONSUMER_TOPIC
    assert (
        sent["event_type"] == COMMAND_EVENT_TYPE == "platform.c28-consumer-flow-check"
    )
    payload = sent["payload"]
    assert isinstance(payload, Mapping)
    assert set(payload) == CONSUMER_FIELDS_SENT
    assert payload["compose_project"] == "omnibase-infra"
    assert payload["timeout_seconds"] == 300.0


@pytest.mark.parametrize("missing", ["compose_project", "base_url"])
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
        environ={"ONEX_C28_COMPOSE_PROJECT": "omnibase-infra"},
        publisher=recorder,
        settings=ModelC28CheckTriggerOverlay(),
    )
    assert code == 3
    assert recorder.sent == []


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
            REPO / "src/omnimarket/nodes/node_c28_check_trigger_effect/contract.yaml"
        ).read_text()
    )
    unit_name = contract["runtime_dispatch"]["host_unit"]["unit"]
    unit = yaml.safe_load(INSTALLER.read_text())["units"][unit_name]
    assert unit["platform"] == "systemd"
    assert unit["schedule"]["start_interval"] == 1800
    assert unit["schedule"]["run_timeout_s"] == 150
    assert unit["schedule"]["run_timeout_s"] < unit["schedule"]["start_interval"]
    assert unit["environment_file"] == ".config/onex/c28-consumer-flow-check.env"
    assert unit["module"].endswith("runtime_c28_check_trigger_tick")
    assert (REPO / unit["entry_file"]).is_file()
