# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26823: the worker brief file writer, through the contract and the in-memory bus.

Golden chain dispatches a write request through RuntimeLocal; error chains refuse a text that does not match
its digest and a file name that leaves the directory. Exemplar: the worker brief node's golden chain test.
"""

from __future__ import annotations

import hashlib
import json
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.enums.enum_workflow_result import EnumWorkflowResult
from pydantic import ValidationError

import omnimarket.nodes.node_lane_work_worker_brief_write_effect as node_package
from omnimarket.models.lane_work_worker_brief.model_worker_brief_write import (
    ModelWorkerBriefWriteRequest,
    ModelWorkerBriefWriteResult,
)
from omnimarket.nodes.node_lane_work_worker_brief_write_effect.handlers.handler_lane_work_worker_brief_write import (
    HandlerLaneWorkWorkerBriefWrite,
)
from tests.runtime_local_compat import RuntimeLocal

pytestmark = pytest.mark.unit

NODE_DIR = Path(node_package.__file__).parent
COMMAND_TOPIC = "onex.cmd.omnimarket.lane-work-worker-brief-write-requested.v1"
TERMINAL_TOPIC = "onex.evt.omnimarket.lane-work-worker-brief-written.v1"
TEXT = "# Worker brief\n\nRead the log.\n"


def request(directory: Path, **overrides: Any) -> dict[str, Any]:
    return {
        "workflow_id": "OmniNode-ai-omnimarket-7300-1",
        "directory": str(directory),
        "brief_file_name": "OmniNode-ai-omnimarket-7300-1.worker-brief.md",
        "brief_text": TEXT,
        "brief_sha256": hashlib.sha256(TEXT.encode()).hexdigest(),
        **overrides,
    }


def test_contract_declares_topics_models_handler_acl_and_profile() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    assert contract["runtime_dispatch"]["command_topic"] == COMMAND_TOPIC
    assert contract["terminal_event"] == TERMINAL_TOPIC
    assert contract["event_bus"]["subscribe_topics"] == [COMMAND_TOPIC]
    assert contract["event_bus"]["publish_topics"] == [TERMINAL_TOPIC]
    assert contract["runtime_profiles"] == ["effects"]
    grants = {
        (g["name"], g["operation"])
        for entry in contract["broker_acl_grants"]
        for g in entry["grants"]
    }
    assert (COMMAND_TOPIC, "READ") in grants
    assert (TERMINAL_TOPIC, "WRITE") in grants
    assert contract["handler"]["class"] == "HandlerLaneWorkWorkerBriefWrite"
    registered = {e.name for e in entry_points(group="onex.nodes")}
    assert "node_lane_work_worker_brief_write_effect" in registered


def test_the_brief_is_written_whole_and_read_back(tmp_path: Path) -> None:
    result = HandlerLaneWorkWorkerBriefWrite().handle(
        ModelWorkerBriefWriteRequest.model_validate(request(tmp_path / "briefs"))
    )
    path = Path(result.brief_path)
    assert path.parent == tmp_path / "briefs"
    assert path.read_text() == TEXT
    assert result.brief_sha256 == hashlib.sha256(TEXT.encode()).hexdigest()
    assert result.bytes_written == len(TEXT.encode())
    assert not list(path.parent.glob("*.tmp"))


def test_a_second_write_of_the_same_brief_leaves_one_file(tmp_path: Path) -> None:
    handler = HandlerLaneWorkWorkerBriefWrite()
    message = ModelWorkerBriefWriteRequest.model_validate(request(tmp_path))
    assert handler.handle(message) == handler.handle(message)
    assert len(list(tmp_path.glob("*"))) == 1


def test_a_text_that_does_not_match_its_digest_writes_nothing(tmp_path: Path) -> None:
    message = ModelWorkerBriefWriteRequest.model_validate(
        request(tmp_path / "briefs", brief_text=TEXT + "tampered")
    )
    with pytest.raises(ValueError, match="does not match its digest"):
        HandlerLaneWorkWorkerBriefWrite().handle(message)
    assert not (tmp_path / "briefs").exists()


@pytest.mark.parametrize(
    "bad",
    [
        {"brief_file_name": "../escape.md"},
        {"brief_file_name": "sub/dir.md"},
        {"brief_file_name": "notmarkdown.txt"},
        {"directory": "relative/briefs"},
        {"directory": "/briefs/../etc"},
        {"brief_sha256": "abc"},
        {"extra": 1},
    ],
)
def test_malformed_request_is_refused(bad: dict[str, Any], tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        ModelWorkerBriefWriteRequest.model_validate({**request(tmp_path), **bad})


async def _run(tmp_path: Path, payload: dict[str, Any]) -> tuple[RuntimeLocal, Any]:
    input_path = tmp_path / "request.json"
    input_path.write_text(json.dumps(payload))
    runtime = RuntimeLocal(
        workflow_path=NODE_DIR / "contract.yaml",
        input_path=input_path,
        state_root=tmp_path / "state",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )
    return runtime, await runtime.run_async()


@pytest.mark.asyncio
async def test_golden_chain_over_the_bus_writes_the_brief(tmp_path: Path) -> None:
    runtime, outcome = await _run(tmp_path, request(tmp_path / "briefs"))
    assert outcome is not EnumWorkflowResult.FAILED
    result = runtime.handler_result
    assert isinstance(result, ModelWorkerBriefWriteResult)
    assert Path(result.brief_path).read_text() == TEXT


@pytest.mark.asyncio
async def test_error_chain_over_the_bus_writes_no_file(tmp_path: Path) -> None:
    payload = request(tmp_path / "briefs", brief_file_name="../escape.md")
    runtime, outcome = await _run(tmp_path, payload)
    assert outcome is EnumWorkflowResult.FAILED
    assert runtime.handler_result is None
    assert not (tmp_path / "briefs").exists()
