# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay completeness check reads its sources declaration from the settings store (OMN-20804).

The overlay file only bootstraps (RULING 2026-12-10T12:18:31Z) and its private repository refuses an edit of it, so a line for a
new installer, or the end of a line for a deleted one, has to be a store write. A stored declaration replaces the file's whole: a
merge could add a line and never remove one.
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
    SOURCES_OVERLAY_ID,
)
from omnimarket.nodes.node_automation_liveness_overlay_check_effect.models import (
    ModelAutomationLivenessOverlayCheckRunRequest,
)
from tests.nodes.node_automation_liveness_overlay_check_compute.support import (
    PLANTED_LAUNCHD_INSTALLER,
    entry_yaml,
    overlay_yaml,
    sources_yaml,
    write,
)

pytestmark = pytest.mark.unit

_DECLARED = "declared"
_UNITS = ("onex-store-a", "onex-store-b")
_LAUNCHD_NAME = "ai.omninode.planted"
_ENTRIES = (
    *(entry_yaml(name) for name in _UNITS),
    entry_yaml("planted", native_id=_LAUNCHD_NAME, kind="launchd-interval"),
)


def _checkout(
    tmp_path: Path,
    *,
    file_entries: tuple[str, ...] = (),
    file_sources: str | None = None,
) -> Path:
    """A private checkout whose overlay file holds *file_entries* and whose sources
    file holds *file_sources* (default: empty sources).  Two systemd units are
    planted under ``omnibase_infra`` and a launchd installer is planted under
    ``private_repo``."""
    internal = tmp_path / "private_repo"
    write(
        internal,
        f"{_DECLARED}/overlay.yaml",
        overlay_yaml(*file_entries) if file_entries else _empty_overlay(),
    )
    write(
        internal,
        f"{_DECLARED}/sources.yaml",
        file_sources
        if file_sources is not None
        else sources_yaml(repositories=("private_repo", "omnibase_infra")),
    )
    for name in _UNITS:
        write(tmp_path / "omnibase_infra", f"deploy/{name}.timer", "[Timer]\n")
        write(tmp_path / "omnibase_infra", f"deploy/{name}.service", "[Service]\n")
    write(
        tmp_path / "private_repo",
        "installers/planted.sh",
        PLANTED_LAUNCHD_INSTALLER,
    )
    return internal


def _empty_overlay() -> str:
    return "schema_version: automation-liveness-overlay/v1\nprocesses: []\n"


async def _store_with_overlay(names: tuple[str, ...]) -> InMemoryOverlayStore:
    """Store populated with an overlay record for *names* (existing helper pattern)."""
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


async def _store_with_sources(
    store: InMemoryOverlayStore,
    document: dict[str, Any],
) -> None:
    """Write a sources declaration into *store* under ``SOURCES_OVERLAY_ID``."""
    await store.write_version(
        ModelOverlayStoreRecord(
            overlay_id=SOURCES_OVERLAY_ID,
            digest=document_digest(document),
            document=document,
            source_ref=f"{SOURCES_OVERLAY_ID}@setting-set",
            loaded_by="setting-set",
            loaded_at=datetime(2026, 12, 12, tzinfo=UTC),
        ).model_dump(mode="json")
    )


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


async def test_golden_stored_sources_declaration_replaces_file_and_exits_zero(
    tmp_path: Path,
) -> None:
    """The file declares a stale source for a deleted installer and lacks a line for
    the planted launchd installer.  The stored declaration drops the stale entry and
    adds the planted one, so the check passes."""
    file_sources = sources_yaml(
        ("private_repo", "installers/deleted.sh", (_LAUNCHD_NAME,)),
        repositories=("private_repo", "omnibase_infra"),
    )
    internal = _checkout(
        tmp_path,
        file_entries=_ENTRIES,
        file_sources=file_sources,
    )
    store = await _store_with_overlay(_UNITS)
    stored_doc: dict[str, Any] = yaml.safe_load(
        sources_yaml(
            ("private_repo", "installers/planted.sh", (_LAUNCHD_NAME,)),
            repositories=("private_repo", "omnibase_infra"),
        )
    )
    await _store_with_sources(store, stored_doc)

    result = _run(tmp_path, internal, store)

    assert result.exit_code == 0, result.stdout_lines


async def test_no_store_means_file_sources_are_in_force_and_both_findings_appear(
    tmp_path: Path,
) -> None:
    """With no store the file declaration is used.  It declares a stale source and
    misses the planted installer, so both ``stale_source`` and ``undeclared_source``
    appear in the output."""
    file_sources = sources_yaml(
        ("private_repo", "installers/deleted.sh", (_LAUNCHD_NAME,)),
        repositories=("private_repo", "omnibase_infra"),
    )
    internal = _checkout(
        tmp_path,
        file_entries=_ENTRIES,
        file_sources=file_sources,
    )

    result = _run(tmp_path, internal, None)

    assert result.exit_code == 1
    assert any("stale_source" in line for line in result.stdout_lines)
    assert any("undeclared_source" in line for line in result.stdout_lines)


async def test_store_with_only_overlay_record_leaves_sources_file_in_force(
    tmp_path: Path,
) -> None:
    """A store that holds only the ``automation_liveness`` overlay record (no sources
    record) does not replace the sources file; the file declaration is used as-is."""
    file_sources = sources_yaml(
        ("private_repo", "installers/planted.sh", (_LAUNCHD_NAME,)),
        repositories=("private_repo", "omnibase_infra"),
    )
    internal = _checkout(
        tmp_path,
        file_entries=_ENTRIES,
        file_sources=file_sources,
    )
    store = await _store_with_overlay(_UNITS)

    result = _run(tmp_path, internal, store)

    assert result.exit_code == 0, result.stdout_lines


async def test_stored_declaration_missing_a_needed_line_still_exits_one(
    tmp_path: Path,
) -> None:
    """The stored sources declaration does not include the planted installer, so the
    check still fails — the store does not excuse a finding."""
    internal = _checkout(
        tmp_path,
        file_entries=_ENTRIES,
        file_sources=sources_yaml(repositories=("private_repo", "omnibase_infra")),
    )
    store = await _store_with_overlay(_UNITS)
    # Stored declaration is valid but empty — it does not cover the planted installer.
    stored_doc: dict[str, Any] = yaml.safe_load(
        sources_yaml(repositories=("private_repo", "omnibase_infra"))
    )
    await _store_with_sources(store, stored_doc)

    result = _run(tmp_path, internal, store)

    assert result.exit_code == 1
    assert any("undeclared_source" in line for line in result.stdout_lines)


async def test_malformed_stored_declaration_exits_one_with_sources_invalid(
    tmp_path: Path,
) -> None:
    """A stored document that is not a valid sources declaration must fail the check
    with a ``sources_invalid`` line and must never fall back to the file."""
    internal = _checkout(
        tmp_path,
        file_entries=_ENTRIES,
        file_sources=sources_yaml(
            ("private_repo", "installers/planted.sh", (_LAUNCHD_NAME,)),
            repositories=("private_repo", "omnibase_infra"),
        ),
    )
    store = await _store_with_overlay(_UNITS)
    # Plant a document that is not a valid sources declaration.
    malformed: dict[str, Any] = {"schema_version": "not-a-sources-declaration"}
    await _store_with_sources(store, malformed)

    result = _run(tmp_path, internal, store)

    assert result.exit_code == 1
    assert any("sources_invalid" in line for line in result.stdout_lines)
