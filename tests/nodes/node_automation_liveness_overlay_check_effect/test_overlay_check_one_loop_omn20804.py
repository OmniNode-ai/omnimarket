# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The completeness check reads both of its store documents on one event loop (OMN-20804).

CI failed on the private registry pull requests with ``got Future attached to a different loop`` and ``Event loop is closed``: the
settings store's redis client keeps its connection, bound to the loop of the first read, and the sources read ran on a
second ``asyncio.run``. A store that, like redis, binds to the loop of its first read must serve both reads.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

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


class _LoopBoundStore:
    """A store that binds to the loop of its first read, as redis's pooled connection does."""

    def __init__(self, documents: Mapping[str, dict[str, Any]]) -> None:
        self._documents = documents
        self._loop: asyncio.AbstractEventLoop | None = None

    async def write_version(self, record: Mapping[str, Any]) -> bool:
        raise AssertionError("the check never writes the store")

    async def read_current(self, overlay_id: str) -> Mapping[str, Any] | None:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        if loop is not self._loop:
            raise RuntimeError("got Future attached to a different loop")
        document = self._documents.get(overlay_id)
        if document is None:
            return None
        return ModelOverlayStoreRecord(
            overlay_id=overlay_id,
            digest=document_digest(document),
            document=document,
            source_ref=f"{overlay_id}@setting-set",
            loaded_by="setting-set",
            loaded_at=datetime(2026, 12, 12, tzinfo=UTC),
        ).model_dump(mode="json")


def _run(tmp_path: Path, documents: Mapping[str, dict[str, Any]]) -> Any:
    internal = tmp_path / "private_repo"
    write(internal, "declared/overlay.yaml", overlay_yaml(entry_yaml("onex-one")))
    write(
        internal,
        "declared/sources.yaml",
        sources_yaml(repositories=("private_repo",)),
    )
    return HandlerAutomationLivenessOverlayCheckRun(
        store=_LoopBoundStore(documents)  # type: ignore[arg-type]
    ).handle(
        ModelAutomationLivenessOverlayCheckRunRequest(
            internal_root=internal,
            registry_root=tmp_path,
            overlay=internal / "declared/overlay.yaml",
            sources=internal / "declared/sources.yaml",
        )
    )


def test_entries_and_sources_both_read_through_a_loop_bound_store(
    tmp_path: Path,
) -> None:
    documents = {
        OVERLAY_ID: yaml.safe_load(overlay_yaml(entry_yaml("onex-two"))),
        SOURCES_OVERLAY_ID: yaml.safe_load(
            sources_yaml(repositories=("private_repo",))
        ),
    }
    result = _run(tmp_path, documents)
    assert not any("different loop" in line for line in result.stdout_lines)


def test_a_store_holding_neither_document_still_reads_both(tmp_path: Path) -> None:
    result = _run(tmp_path, {})
    assert not any("different loop" in line for line in result.stdout_lines)
