# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay completeness check reads declared liveness entries from the settings store (OMN-20804).

The overlay file only bootstraps (RULING 2026-12-10T12:18:31Z), so a new unit's entry is set in the settings store
and no overlay file is edited. These tests feed a store record carrying four entries and plant four units.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_automation_liveness_overlay_check_effect.handlers import (
    HandlerAutomationLivenessOverlayCheckRun,
)
from omnimarket.nodes.node_automation_liveness_overlay_check_effect.handlers.handler_automation_liveness_overlay_check_run import (
    OVERLAY_ID,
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

_DECLARED = "declared"
_UNITS = ("onex-store-a", "onex-store-b", "onex-store-c", "onex-store-d")


def _checkout(tmp_path: Path, *, file_entries: tuple[str, ...] = ()) -> Path:
    """A private checkout whose overlay file holds ``file_entries`` and a registry with four planted timers."""
    internal = tmp_path / "private_repo"
    write(
        internal,
        f"{_DECLARED}/overlay.yaml",
        overlay_yaml(*file_entries) if file_entries else _empty_overlay(),
    )
    write(
        internal,
        f"{_DECLARED}/sources.yaml",
        sources_yaml(repositories=("private_repo", "omnibase_infra")),
    )
    for name in _UNITS:
        write(tmp_path / "omnibase_infra", f"deploy/{name}.timer", "[Timer]\n")
        write(tmp_path / "omnibase_infra", f"deploy/{name}.service", "[Service]\n")
    return internal


def _empty_overlay() -> str:
    return "schema_version: automation-liveness-overlay/v1\nprocesses: []\n"


async def _store_with(names: tuple[str, ...]) -> InMemoryOverlayStore:
    entries = "\n".join(entry_yaml(name) for name in names)
    document: dict[str, Any] = yaml.safe_load(overlay_yaml(entries))
    store = InMemoryOverlayStore()
    await store.write_version(
        ModelOverlayStoreRecord(
            overlay_id=OVERLAY_ID,
            digest=document_digest(document),
            document=document,
            source_ref=f"{OVERLAY_ID}@setting-set",
            loaded_by="setting-set",
            loaded_at=datetime(2026, 12, 12, tzinfo=UTC),
        ).model_dump(mode="json")
    )
    return store


def _run(
    tmp_path: Path,
    internal: Path,
    store: InMemoryOverlayStore | None,
) -> Any:
    return HandlerAutomationLivenessOverlayCheckRun(store=store).handle(
        ModelAutomationLivenessOverlayCheckRunRequest(
            internal_root=internal,
            registry_root=tmp_path,
            overlay=internal / _DECLARED / "overlay.yaml",
            sources=internal / _DECLARED / "sources.yaml",
        )
    )


async def test_four_store_entries_satisfy_the_check_with_no_overlay_file_edit(
    tmp_path: Path,
) -> None:
    internal = _checkout(tmp_path)
    store = await _store_with(_UNITS)

    result = _run(tmp_path, internal, store)

    assert result.exit_code == 0, result.stdout_lines
    assert "4 entries" in result.stdout_lines[-1]


async def test_the_same_four_units_fail_without_the_store_entries(
    tmp_path: Path,
) -> None:
    internal = _checkout(tmp_path)

    result = _run(tmp_path, internal, None)

    assert result.exit_code == 1
    undeclared = [line for line in result.stdout_lines if "undeclared_source" in line]
    assert len(undeclared) == 8  # four timers and four services, none declared


async def test_store_entries_add_to_the_overlay_files_entries(tmp_path: Path) -> None:
    internal = _checkout(tmp_path, file_entries=(entry_yaml("onex-store-a"),))
    store = await _store_with(_UNITS[1:])

    result = _run(tmp_path, internal, store)

    assert result.exit_code == 0, result.stdout_lines
    assert "4 entries" in result.stdout_lines[-1]


async def test_a_store_that_holds_no_record_leaves_the_overlay_file_in_force(
    tmp_path: Path,
) -> None:
    internal = _checkout(tmp_path, file_entries=tuple(entry_yaml(n) for n in _UNITS))

    result = _run(tmp_path, internal, InMemoryOverlayStore())

    assert result.exit_code == 0, result.stdout_lines
    assert "4 entries" in result.stdout_lines[-1]


async def test_a_store_entry_with_a_broken_deadline_fails_the_check(
    tmp_path: Path,
) -> None:
    internal = _checkout(tmp_path)
    store = InMemoryOverlayStore()
    broken = entry_yaml("onex-store-a", alarm_deadline_seconds="1")
    document: dict[str, Any] = yaml.safe_load(
        overlay_yaml(broken, *(entry_yaml(n) for n in _UNITS[1:]))
    )
    await store.write_version(
        ModelOverlayStoreRecord(
            overlay_id=OVERLAY_ID,
            digest=document_digest(document),
            document=document,
            source_ref="x",
            loaded_by="setting-set",
            loaded_at=datetime(2026, 12, 12, tzinfo=UTC),
        ).model_dump(mode="json")
    )

    result = _run(tmp_path, internal, store)

    assert result.exit_code == 1
    assert any("overlay_invalid" in line for line in result.stdout_lines)
