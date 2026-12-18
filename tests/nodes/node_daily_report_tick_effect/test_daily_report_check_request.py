# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily report tick sends today's report to node_daily_report_check_compute (OMN-27843)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_daily_report_tick_effect.handlers.handler_daily_report_check_request import (
    HandlerDailyReportCheckRequest,
)
from omnimarket.nodes.node_daily_report_tick_effect.models.model_daily_report_tick import (
    ModelDailyReportCheckRequestSend,
)
from omnimarket.nodes.node_daily_report_tick_effect.runtime_daily_report_tick import (
    check_container,
    command_topic,
    main,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-14T18:30:00Z"
NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
CHECK_TOPIC = "onex.cmd.omnimarket.daily-report-check-requested.v1"


class _Publisher:
    def __init__(self, accept: bool = True) -> None:
        self.accept = accept
        self.sent: list[dict[str, object]] = []

    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool:
        self.sent.append(
            {"topic": topic, "event_type": event_type, "payload": dict(payload)}
        )
        return self.accept


def _handler(publisher: _Publisher) -> HandlerDailyReportCheckRequest:
    return HandlerDailyReportCheckRequest(
        asyncio.run(check_container(publisher, command_topic()))
    )


def _contract(node: str) -> dict[str, object]:
    loaded = yaml.safe_load((NODES / node / "contract.yaml").read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_command_topic_is_the_one_the_check_node_subscribes_to() -> None:
    check = _contract("node_daily_report_check_compute")
    assert command_topic() == CHECK_TOPIC
    assert check["event_bus"]["subscribe_topics"] == [CHECK_TOPIC]  # type: ignore[index]
    sends = _contract("node_daily_report_tick_effect")["command_sends"]
    assert [entry["command_topic"] for entry in sends] == [CHECK_TOPIC]  # type: ignore[union-attr]


def test_the_handler_sends_the_report_in_the_check_nodes_request_shape() -> None:
    publisher = _Publisher()
    result = _handler(publisher).handle(
        ModelDailyReportCheckRequestSend(text="## 1. Milestone")
    )
    assert result.published is True
    assert result.topic == CHECK_TOPIC
    assert result.event_id
    assert publisher.sent == [
        {
            "topic": CHECK_TOPIC,
            "event_type": "omnimarket.daily-report-check-requested",
            "payload": {
                "text": "## 1. Milestone",
                "today_steps": (),
                "yesterday_steps": (),
            },
        }
    ]


def test_a_refused_send_reads_as_not_published() -> None:
    result = _handler(_Publisher(accept=False)).handle(
        ModelDailyReportCheckRequestSend(text="x")
    )
    assert result.published is False
    assert result.event_id == ""
    assert result.reason == "the bus refused the command"


def test_a_contract_with_no_check_declaration_is_an_error() -> None:
    with pytest.raises(ValueError, match="expected one request_daily_report_check"):
        command_topic("command_sends: []\n")


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "omni"
    root.mkdir()
    return root


def test_a_tick_sends_one_check_command_and_records_it(tmp_path: Path) -> None:
    publisher = _Publisher()
    state = tmp_path / "state"
    code = main(
        ["--omni-home", str(_root(tmp_path)), "--state-dir", str(state), "--now", NOW],
        publisher=publisher,
    )
    assert code == 0
    assert [sent["topic"] for sent in publisher.sent] == [CHECK_TOPIC]
    payload = publisher.sent[0]["payload"]
    assert isinstance(payload, dict)
    assert str(payload["text"]).startswith("# ")
    evidence = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert evidence["check_requested"] is True


def test_a_refused_check_never_fails_the_tick(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    code = main(
        ["--omni-home", str(_root(tmp_path)), "--state-dir", str(state), "--now", NOW],
        publisher=_Publisher(accept=False),
    )
    assert code == 0
    evidence = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert evidence["check_requested"] is False
    assert "check not requested" in capsys.readouterr().err


def test_a_dry_run_sends_nothing(tmp_path: Path) -> None:
    publisher = _Publisher()
    code = main(
        ["--omni-home", str(_root(tmp_path)), "--now", NOW, "--dry-run"],
        publisher=publisher,
    )
    assert code == 0
    assert publisher.sent == []


def test_a_refused_tick_sends_nothing(tmp_path: Path) -> None:
    publisher = _Publisher()
    code = main(
        ["--omni-home", str(tmp_path / "nope"), "--now", NOW], publisher=publisher
    )
    assert code == 2
    assert publisher.sent == []
