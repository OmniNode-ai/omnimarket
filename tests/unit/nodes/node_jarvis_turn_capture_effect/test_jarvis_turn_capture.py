# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""New OpenJarvis turns are published once each, and the read position outlives the process (OMN-28252)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes import node_jarvis_turn_capture_effect as node_package
from omnimarket.nodes.node_jarvis_turn_capture_effect.contract_settings import (
    contract_settings,
)
from omnimarket.nodes.node_jarvis_turn_capture_effect.handlers.handler_jarvis_turn_capture import (
    HandlerJarvisTurnCapture,
)
from omnimarket.nodes.node_jarvis_turn_capture_effect.models import (
    EnumJarvisTurnCaptureStatus,
    ModelJarvisTurnCaptureRequest,
    ModelJarvisTurnCaptureResult,
)
from omnimarket.nodes.node_jarvis_turn_capture_effect.runtime_jarvis_turn_capture import (
    main,
)
from tests.unit.nodes.node_jarvis_turn_capture_effect.support import (
    RecordingPublisher,
    add_turn,
    create_database,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omnimarket.agent-turn-captured.v1"


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = create_database(tmp_path / "traces.db")
    add_turn(
        path,
        "trace-1",
        query="what is in the folder",
        result="two files",
        steps=(
            ("generate", {"model": "fixture-model"}, {"content": ""}),
            (
                "tool_call",
                {"tool": "shell_exec", "arguments": {"command": "ls"}},
                {"success": True, "result": "a.txt b.txt"},
            ),
        ),
    )
    add_turn(path, "trace-2", query="thanks", result="welcome")
    return path


def _run(
    database: Path, tmp_path: Path, publisher: RecordingPublisher, **extra: object
) -> ModelJarvisTurnCaptureResult:
    """A fresh handler each call, as a restarted process would be."""
    return HandlerJarvisTurnCapture(
        publisher=publisher, settings=contract_settings()
    ).handle(
        ModelJarvisTurnCaptureRequest(
            database_path=str(database),
            position_path=str(tmp_path / "state" / "position.json"),
            **extra,
        )
    )


def test_each_turn_carries_prompt_reply_tool_calls_and_model(
    database: Path, tmp_path: Path
) -> None:
    publisher = RecordingPublisher()
    result = _run(database, tmp_path, publisher)
    assert result.status is EnumJarvisTurnCaptureStatus.OK
    assert result.published == 2
    assert [record["topic"] for record in publisher.published] == [TOPIC, TOPIC]
    first = publisher.published[0]["payload"]
    assert isinstance(first, dict)
    assert first["agent_platform"] == "openjarvis"
    assert first["turn_id"] == "trace-1"
    assert first["prompt"] == "what is in the folder"
    assert first["reply"] == "two files"
    assert first["model"] == "fixture-model"
    assert first["tool_calls"] == [
        {
            "name": "shell_exec",
            "arguments": '{"command": "ls"}',
            "result": "a.txt b.txt",
            "success": True,
        }
    ]


def test_tool_calls_the_model_asked_for_are_kept_when_no_tool_step_ran(
    tmp_path: Path,
) -> None:
    path = create_database(tmp_path / "traces.db")
    requested = {"id": "c1", "name": "web_search", "arguments": '{"q": "x"}'}
    add_turn(
        path,
        "trace-1",
        query="search x",
        result="",
        steps=(("generate", {}, {"tool_calls": [requested]}),),
    )
    publisher = RecordingPublisher()
    _run(path, tmp_path, publisher)
    payload = publisher.published[0]["payload"]
    assert isinstance(payload, dict)
    assert payload["tool_calls"] == [
        {
            "name": "web_search",
            "arguments": '{"q": "x"}',
            "result": None,
            "success": None,
        }
    ]


def test_a_restart_publishes_only_turns_added_since(
    database: Path, tmp_path: Path
) -> None:
    publisher = RecordingPublisher()
    _run(database, tmp_path, publisher)
    assert _run(database, tmp_path, publisher).published == 0
    add_turn(database, "trace-3", query="one more", result="ok")
    result = _run(database, tmp_path, publisher)
    assert result.turn_ids == ("trace-3",)
    event_ids = [record["event_id"] for record in publisher.published]
    assert len(event_ids) == len(set(event_ids)) == 3


def test_a_refused_publish_holds_the_position_at_that_turn(
    database: Path, tmp_path: Path
) -> None:
    publisher = RecordingPublisher()
    publisher.refuse_prompts = {"thanks"}
    refused = _run(database, tmp_path, publisher)
    assert refused.status is EnumJarvisTurnCaptureStatus.PUBLISH_REFUSED
    assert refused.turn_ids == ("trace-1",)
    publisher.refuse_prompts = set()
    assert _run(database, tmp_path, publisher).turn_ids == ("trace-2",)


def test_a_batch_bound_leaves_the_rest_for_the_next_run(
    database: Path, tmp_path: Path
) -> None:
    publisher = RecordingPublisher()
    assert _run(database, tmp_path, publisher, max_turns=1).turn_ids == ("trace-1",)
    assert _run(database, tmp_path, publisher, max_turns=1).turn_ids == ("trace-2",)


def test_a_recreated_database_is_read_from_its_start(
    database: Path, tmp_path: Path
) -> None:
    publisher = RecordingPublisher()
    _run(database, tmp_path, publisher)
    database.unlink()
    create_database(database)
    add_turn(database, "trace-new", query="after reset", result="yes")
    assert _run(database, tmp_path, publisher).turn_ids == ("trace-new",)


def test_a_missing_database_is_a_typed_failure_and_is_not_created(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "absent.db"
    result = _run(missing, tmp_path, RecordingPublisher())
    assert result.status is EnumJarvisTurnCaptureStatus.DATABASE_UNREADABLE
    assert not missing.exists()


def test_the_topic_and_the_broker_grant_are_declared_in_the_contract() -> None:
    contract = yaml.safe_load(
        (Path(node_package.__file__).parent / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert contract["event_bus"]["publish_topics"] == [TOPIC]
    granted = {
        (grant["name"], grant["operation"])
        for block in contract["broker_acl_grants"]
        for grant in block["grants"]
    }
    assert {(TOPIC, "WRITE"), (TOPIC, "DESCRIBE")} <= granted


def test_the_command_prints_the_result_and_exits_nonzero_on_a_refusal(
    database: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    publisher = RecordingPublisher()
    publisher.refuse_prompts = {"what is in the folder"}
    argv = [
        "--database-path",
        str(database),
        "--position-path",
        str(tmp_path / "position.json"),
    ]
    assert main(argv, publisher=publisher) == 3
    assert '"publish_refused"' in capsys.readouterr().out
    publisher.refuse_prompts = set()
    assert main(argv, publisher=publisher) == 0
