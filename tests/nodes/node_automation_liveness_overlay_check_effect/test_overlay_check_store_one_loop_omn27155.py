# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay completeness check reads both store documents in one event loop (OMN-27155).

The Valkey store's asyncio client binds its connections to the event loop that first uses it. The check read the declared
entries and the sources declaration each in its own ``asyncio.run``, so on a private repository's ci liveness step the second
read failed with "got Future attached to a different loop" and the step never judged the overlay. The double below binds the
same way: a read from a second loop raises.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.types import JsonType

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_automation_liveness_overlay_check_effect.handlers import (
    HandlerAutomationLivenessOverlayCheckRun,
)
from omnimarket.nodes.node_automation_liveness_overlay_check_effect.handlers.handler_automation_liveness_overlay_check_run import (
    OVERLAY_ID,
    SOURCES_OVERLAY_ID,
)
from omnimarket.nodes.node_automation_liveness_overlay_check_effect.models import (
    ModelAutomationLivenessOverlayCheckRunRequest,
)
from tests.nodes.node_automation_liveness_overlay_check_compute.support import (
    entry_yaml,
    overlay_yaml,
    sources_yaml,
    write,
)

pytestmark = pytest.mark.unit

_UNIT = "onex-store-a"


class _LoopBoundStore(InMemoryOverlayStore):
    """An in-memory store that, like a Valkey asyncio client, refuses a read from a loop other than its first."""

    def __init__(self) -> None:
        super().__init__()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.reads: list[str] = []

    async def read_current(self, overlay_id: str) -> Mapping[str, JsonType] | None:
        loop = asyncio.get_running_loop()
        if self.loop is None:
            self.loop = loop
        elif self.loop is not loop:
            raise RuntimeError(
                "got Future <Future pending> attached to a different loop"
            )
        self.reads.append(overlay_id)
        return await super().read_current(overlay_id)


async def _write(
    store: InMemoryOverlayStore, overlay_id: str, document: dict[str, Any]
) -> None:
    await store.write_version(
        ModelOverlayStoreRecord(
            overlay_id=overlay_id,
            digest=document_digest(document),
            document=document,
            source_ref=f"{overlay_id}@setting-set",
            loaded_by="setting-set",
            loaded_at=datetime(2026, 12, 16, tzinfo=UTC),
        ).model_dump(mode="json")
    )


def _checkout(tmp_path: Path) -> Path:
    internal = tmp_path / "private_repo"
    write(
        internal,
        "declared/overlay.yaml",
        "schema_version: automation-liveness-overlay/v1\nprocesses: []\n",
    )
    write(
        internal,
        "declared/sources.yaml",
        sources_yaml(repositories=("private_repo", "omnibase_infra")),
    )
    write(tmp_path / "omnibase_infra", f"deploy/{_UNIT}.timer", "[Timer]\n")
    write(tmp_path / "omnibase_infra", f"deploy/{_UNIT}.service", "[Service]\n")
    return internal


def _run(tmp_path: Path, internal: Path, store: InMemoryOverlayStore) -> Any:
    return HandlerAutomationLivenessOverlayCheckRun(store=store).handle(
        ModelAutomationLivenessOverlayCheckRunRequest(
            internal_root=internal,
            registry_root=tmp_path,
            overlay=internal / "declared" / "overlay.yaml",
            sources=internal / "declared" / "sources.yaml",
        )
    )


async def test_both_store_documents_are_read_in_one_loop(tmp_path: Path) -> None:
    internal = _checkout(tmp_path)
    store = _LoopBoundStore()
    await _write(store, OVERLAY_ID, yaml.safe_load(overlay_yaml(entry_yaml(_UNIT))))
    await _write(
        store,
        SOURCES_OVERLAY_ID,
        yaml.safe_load(sources_yaml(repositories=("private_repo", "omnibase_infra"))),
    )

    result = _run(tmp_path, internal, store)

    assert result.exit_code == 0, result.stdout_lines
    assert sorted(store.reads) == sorted([OVERLAY_ID, SOURCES_OVERLAY_ID])


async def test_a_store_with_no_record_of_either_leaves_both_files_in_force(
    tmp_path: Path,
) -> None:
    internal = _checkout(tmp_path)
    store = _LoopBoundStore()

    result = _run(tmp_path, internal, store)

    assert result.exit_code == 1
    assert any("undeclared" in line for line in result.stdout_lines)
    assert sorted(store.reads) == sorted([OVERLAY_ID, SOURCES_OVERLAY_ID])


def test_failing_control_the_double_refuses_a_second_loop() -> None:
    store = _LoopBoundStore()
    asyncio.run(store.read_current(OVERLAY_ID))
    with pytest.raises(RuntimeError, match="different loop"):
        asyncio.run(store.read_current(SOURCES_OVERLAY_ID))
