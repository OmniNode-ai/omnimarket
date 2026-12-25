# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared producer emits the restore measure command (OMN-27492).

The SessionStart recovery path of the hook adapter is where a compaction restore
happens. The record it journals is followed here as the drainer and the runtime
follow it: the emit registry names the topic, the drainer's enrichment is applied,
and the result is validated and measured by the node that consumes the command.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.handlers import session_opt_in
from omnimarket.nodes.node_claude_code_hook_adapter_effect.handlers.handler_claude_code_hook_adapter import (
    HandlerClaudeCodeHookAdapter,
)
from omnimarket.nodes.node_claude_code_hook_adapter_effect.handlers.handler_client_bindings_loader import (
    load_client_section,
)
from omnimarket.nodes.node_claude_code_hook_adapter_effect.models import (
    ModelHookAdapterRequest,
    ModelReceiptEvent,
)
from omnimarket.nodes.node_compaction_loss_compute.handlers.handler_compaction_restore import (
    HandlerCompactionRestore,
)
from omnimarket.nodes.node_compaction_loss_compute.models.model_compaction_restore import (
    EnumRestoreStatus,
    ModelCompactionRestoreRequest,
)
from omnimarket.nodes.node_event_emit_effect.enrichment import inject_metadata

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
ADAPTER_CONTRACT = NODES / "node_claude_code_hook_adapter_effect/contract.yaml"
CONSUMER_CONTRACT = NODES / "node_compaction_loss_compute/contract.yaml"
REGISTRY = NODES / "node_emit_daemon/registries/topics.yaml"
SESSION_ID = "session-restore-1"
BLOCK = '2026-12-18T14:00:00Z | RULING | "never restart the lane by hand"'


def _yaml(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _command_topic() -> str:
    for row in _yaml(CONSUMER_CONTRACT)["handler_routing"]["handlers"]:
        if row["operation"] == "measure_compaction_restore":
            return str(row["topic"])
    raise AssertionError("no restore operation")


class _Client:
    """Answers the recovery command with a block, or with nothing."""

    def __init__(self, block: str | None) -> None:
        self.block = block

    def publish_and_await(self, **kwargs: Any) -> tuple[ModelReceiptEvent, ...]:
        if self.block is None:
            return ()
        return (
            ModelReceiptEvent(
                topic=kwargs["awaited_events"][0],
                payload={
                    "block_text": self.block,
                    "block_sha256": hashlib.sha256(self.block.encode()).hexdigest(),
                },
            ),
        )


def _restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    block: str | None,
    opted_in: bool = True,
    source: str = "compact",
) -> list[dict[str, Any]]:
    journal = tmp_path / "journal"
    monkeypatch.setenv("ONEX_HOOK_EMIT_JOURNAL_DIR", str(journal))
    monkeypatch.setenv(session_opt_in.OPTIN_ENV, "1" if opted_in else "0")
    binding = next(
        b
        for b in load_client_section(ADAPTER_CONTRACT).bindings
        if b.name == "session_recovery"
    )
    HandlerClaudeCodeHookAdapter(_Client(block), invocation_ids=uuid4).handle(
        ModelHookAdapterRequest(
            binding=binding,
            hook_input={
                "session_id": SESSION_ID,
                "cwd": str(tmp_path),
                "source": source,
            },
        )
    )
    return [json.loads(p.read_text()) for p in sorted(journal.glob("*.json"))]


def _consume(record: dict[str, Any]) -> ModelCompactionRestoreRequest:
    """The wire payload: registry topic, then the drainer's added fields."""
    registration = _yaml(REGISTRY)["events"][record["event_type"]]
    assert [leg["topic"] for leg in registration["fan_out"]] == [_command_topic()]
    assert all(record["payload"].get(k) for k in registration["required_fields"])
    wire = inject_metadata(record["payload"], record["correlation_id"])
    wire["hook_fired_at"] = record["queued_at"]
    return ModelCompactionRestoreRequest.model_validate(wire)


def test_restore_measure_has_a_producer_after_a_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = _restore(tmp_path, monkeypatch, block=BLOCK)

    assert len(records) == 1
    request = _consume(records[0])
    assert request.session_id == SESSION_ID
    assert request.restored is not None
    assert BLOCK in request.restored.injected_text
    assert (
        request.overlay.model_dump()
        == (_yaml(CONSUMER_CONTRACT)["config"]["compaction_restore"])
    )
    measured = HandlerCompactionRestore().handle(request)
    # The restore path holds no precompact or compact item, so it claims no share.
    assert measured.status is EnumRestoreStatus.INCOMPLETE
    assert measured.share is None
    assert "restore event missing" not in measured.reading


def test_restore_measure_has_a_producer_when_the_restore_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = _restore(tmp_path, monkeypatch, block=None)

    assert len(records) == 1
    measured = HandlerCompactionRestore().handle(_consume(records[0]))
    assert "restore event missing" in measured.reading


@pytest.mark.parametrize(
    ("opted_in", "source"), [(False, "compact"), (True, "startup")]
)
def test_restore_measure_has_a_producer_only_for_a_compaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opted_in: bool, source: str
) -> None:
    assert not _restore(
        tmp_path, monkeypatch, block=BLOCK, opted_in=opted_in, source=source
    )


def test_restore_measure_has_a_producer_declared_in_a_contract() -> None:
    topic = _command_topic()

    assert topic in [e["topic"] for e in _yaml(ADAPTER_CONTRACT)["published_events"]]
    assert topic not in [
        row["topic"]
        for row in _yaml(CONSUMER_CONTRACT).get("externally_produced_topics", [])
    ]
