# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The routing overlay reads the host's kept copy of the store record first (OMN-28334).

Under a root that holds ``delegation_routing/overlay.yaml`` and no declared store, the copy the
host's overlay store keeps of the ``delegation_routing`` record is read in place of that file when
it is intact, bounded by the host's keep list and refreshed within the bound; a damaged, unbounded
or stale copy refuses both the load and the path. A declared store keeps the root file and adds
only its own local endpoints.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_infra.errors import ProtocolConfigurationError
from pydantic import JsonValue

from omnimarket.handlers import node_overlay_reader
from omnimarket.handlers.node_overlay_reader import OVERLAY_ROOTS_ENV
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.keep_list import KEEP_LIST_OVERLAY_ID
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.handlers.routing.routing_tiers_path import (
    DELEGATION_ROUTING_OVERLAY_PATH_ENV_KEY,
    ROUTING_OVERLAY_STORE_ID,
    load_delegation_routing_overlay,
    resolve_delegation_routing_overlay_path,
)
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    EMPTY_DELEGATION_ROUTING_OVERLAY,
)
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest

pytestmark = pytest.mark.unit
_KEY = DELEGATION_ROUTING_OVERLAY_PATH_ENV_KEY
_STORE_KIND = "ONEX_SETTINGS_STORE_KIND"

NOW = datetime(2026, 12, 24, 4, 0, tzinfo=UTC)
BOUND = timedelta(hours=1)
STALE_WRITTEN_AT = NOW - BOUND - timedelta(minutes=1)


@pytest.fixture(autouse=True)
def _a_process_with_no_store_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite hands a process that declares no store a stand-in one; these cases are about the process without it."""
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        inspect.unwrap(declared_source.resolve_declared_overlay_store),
    )


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No ambient overlay pin, roots or declared store kind: each test names its own."""
    monkeypatch.delenv(_KEY, raising=False)
    monkeypatch.delenv(OVERLAY_ROOTS_ENV, raising=False)
    monkeypatch.delenv(_STORE_KIND, raising=False)


def _document(task_class: str) -> dict[str, Any]:
    return {
        "schema_version": "delegation_routing_overlay.v1",
        "harness_backends": [
            {
                "backend_id": "harness-test-a",
                "provider": "example-provider",
                "kind": "harness",
                "harness": "claude",
                "surface": "internal",
                "tenant_scope": "house",
                "model_name": "example-model",
                "tier": "harness",
                "explicit_pin_only": True,
            }
        ],
        "harness_tiers": [
            {
                "name": "harness_a",
                "backend_id": "harness-test-a",
                "use_for": [task_class],
            }
        ],
        "escalation_chains": [
            {
                "task_class": task_class,
                "escalate_on": "acceptance_check",
                "rungs": ["harness_a", "local"],
            }
        ],
    }


_ONE_SERVER = "http://198.51.100.10:8000/v1/chat/completions"
_OTHER_SERVER = "http://198.51.100.20:8000/v1/chat/completions"


def _with_local(document: dict[str, Any], endpoint_url: str) -> dict[str, Any]:
    backend = {
        "backend_id": "local-coder",
        "provider": "local",
        "tier": "local",
        "endpoint_url": endpoint_url,
        "model_name": "example-local-model",
    }
    return {**document, "local_endpoints": {"backends": [backend]}}


class _Store:
    """The declared settings store: one record, no record, or no answer."""

    def __init__(self, document: dict[str, Any] | None, *, down: bool = False) -> None:
        self._document = document
        self._down = down

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self._down:
            raise ConnectionError("the store did not answer")
        assert overlay_id == ROUTING_OVERLAY_STORE_ID
        return None if self._document is None else {"document": self._document}


def _seconds(bound: timedelta) -> int:
    return int(bound.total_seconds())


def _host_root(tmp_path: Path) -> Path:
    return tmp_path / ".local" / "state" / "onex" / "overlay-store"


def _kept_file(root: Path) -> Path:
    """The kept copy's file: the snapshot of the routing record."""
    return FileOverlaySnapshot(root).path_of(ROUTING_OVERLAY_STORE_ID)


def _write_record(
    root: Path,
    overlay_id: str,
    document: dict[str, JsonValue],
    *,
    loaded_at: datetime,
    written_at: datetime,
) -> None:
    FileOverlaySnapshot(root).write(
        ModelOverlayStoreRecord(
            overlay_id=overlay_id,
            digest=document_digest(document),
            document=document,
            source_ref="x@1",
            loaded_by="loader",
            loaded_at=loaded_at,
        ),
        written_at=written_at,
    )


def _write_keep_list(root: Path, *, kept: dict[str, JsonValue] | None = None) -> None:
    """A fresh keep-list record; by default it bounds the routing record."""
    if kept is None:
        kept = {
            ROUTING_OVERLAY_STORE_ID: {
                "stale_after_s": _seconds(BOUND),
                "on_stale": "read",
            }
        }
    _write_record(
        root,
        KEEP_LIST_OVERLAY_ID,
        {"kept": kept},
        loaded_at=NOW,
        written_at=NOW,
    )


def _write_kept_overlay(
    root: Path,
    task_class: str,
    *,
    loaded_at: datetime = NOW,
    written_at: datetime = NOW,
) -> Path:
    """A good kept copy: a bounding keep list and the routing record it bounds."""
    _write_keep_list(root)
    _write_record(
        root,
        ROUTING_OVERLAY_STORE_ID,
        _document(task_class),
        loaded_at=loaded_at,
        written_at=written_at,
    )
    return _kept_file(root)


def _folder_file(root: Path, task_class: str) -> Path:
    """The ``delegation_routing`` document the roots search reads under ``root``."""
    (root / ROUTING_OVERLAY_STORE_ID).mkdir(parents=True)
    document = root / ROUTING_OVERLAY_STORE_ID / "overlay.yaml"
    document.write_text(yaml.safe_dump(_document(task_class)))
    return document


def _pinned(path: Path, task_class: str) -> Path:
    path.write_text(yaml.safe_dump(_document(task_class)))
    return path


def _local_urls() -> list[str | None]:
    section = load_delegation_routing_overlay(now=NOW).local_endpoints
    return [] if section is None else [b.endpoint_url for b in section.backends]


def _assert_refusal(exc: Exception, tmp_path: Path, *, reason: str) -> None:
    """The refusal names the record id, the host's kept folder and why it refused."""
    text = str(exc)
    assert ROUTING_OVERLAY_STORE_ID in text
    assert str(_host_root(tmp_path)) in text
    assert reason in text


def test_an_explicit_path_beats_the_kept_copy_and_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_kept_overlay(_host_root(tmp_path), "kept_class")
    _folder_file(tmp_path / "root", "folder_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "root"))
    explicit = _pinned(tmp_path / "explicit.yaml", "explicit_class")
    overlay = load_delegation_routing_overlay(explicit, now=NOW)
    assert overlay.chain_for("explicit_class") is not None
    assert overlay.chain_for("kept_class") is None
    assert overlay.chain_for("folder_class") is None
    assert resolve_delegation_routing_overlay_path(explicit, now=NOW) == explicit


def test_kept_copy_first_supplies_the_overlay_and_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    kept = _write_kept_overlay(_host_root(tmp_path), "kept_class")
    _folder_file(tmp_path / "root", "folder_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "root"))
    overlay = load_delegation_routing_overlay(now=NOW)
    assert overlay.chain_for("kept_class") is not None
    assert overlay.chain_for("folder_class") is None
    assert resolve_delegation_routing_overlay_path(now=NOW) == kept


def test_kept_copy_refused_when_the_file_was_edited_after_its_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = _host_root(tmp_path)
    _write_kept_overlay(root, "kept_class")
    _kept_file(root).write_text(yaml.safe_dump(_document("tampered_class")))
    _folder_file(tmp_path / "root", "folder_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "root"))
    with pytest.raises(ProtocolConfigurationError) as exc:
        load_delegation_routing_overlay(now=NOW)
    _assert_refusal(exc.value, tmp_path, reason="unusable")
    with pytest.raises(ProtocolConfigurationError) as exc:
        resolve_delegation_routing_overlay_path(now=NOW)
    _assert_refusal(exc.value, tmp_path, reason="unusable")


def test_kept_copy_refused_when_the_keep_list_gives_it_no_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = _host_root(tmp_path)
    _write_keep_list(
        root,
        kept={
            "some_other_setting": {
                "stale_after_s": _seconds(BOUND),
                "on_stale": "read",
            }
        },
    )
    _write_record(
        root,
        ROUTING_OVERLAY_STORE_ID,
        _document("kept_class"),
        loaded_at=NOW,
        written_at=NOW,
    )
    _folder_file(tmp_path / "root", "folder_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "root"))
    with pytest.raises(ProtocolConfigurationError) as exc:
        load_delegation_routing_overlay(now=NOW)
    _assert_refusal(exc.value, tmp_path, reason="bound")
    with pytest.raises(ProtocolConfigurationError) as exc:
        resolve_delegation_routing_overlay_path(now=NOW)
    _assert_refusal(exc.value, tmp_path, reason="bound")


def test_kept_copy_refused_when_the_copy_is_older_than_its_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = _host_root(tmp_path)
    _write_kept_overlay(root, "kept_class", written_at=STALE_WRITTEN_AT)
    _folder_file(tmp_path / "root", "folder_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "root"))
    with pytest.raises(ProtocolConfigurationError) as exc:
        load_delegation_routing_overlay(now=NOW)
    _assert_refusal(exc.value, tmp_path, reason="refreshed")
    with pytest.raises(ProtocolConfigurationError) as exc:
        resolve_delegation_routing_overlay_path(now=NOW)
    _assert_refusal(exc.value, tmp_path, reason="refreshed")


def test_the_folder_file_is_read_when_there_is_no_kept_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    folder = _folder_file(tmp_path / "root", "folder_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "root"))
    assert resolve_delegation_routing_overlay_path(now=NOW) == folder
    overlay = load_delegation_routing_overlay(now=NOW)
    assert overlay.chain_for("folder_class") is not None


def test_declared_store_beats_file_supplies_the_local_endpoints_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    folder = _folder_file(tmp_path / "root", "folder_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "root"))
    stored = _with_local(_document("store_class"), _OTHER_SERVER)
    monkeypatch.setenv(_STORE_KIND, "any")
    monkeypatch.setattr(
        node_overlay_reader,
        "_declared_store",
        lambda *_args, **_kwargs: _Store(stored),
    )
    assert _local_urls() == [_OTHER_SERVER]
    overlay = load_delegation_routing_overlay(now=NOW)
    assert overlay.chain_for("folder_class") is not None
    # The store's harness tiers and chains belong to the house's own work; a gateway runtime must not gain them.
    assert overlay.chain_for("store_class") is None
    assert resolve_delegation_routing_overlay_path(now=NOW) == folder


def test_declared_store_beats_file_a_store_that_raises_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _folder_file(tmp_path / "root", "folder_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "root"))
    monkeypatch.setenv(_STORE_KIND, "any")
    monkeypatch.setattr(
        node_overlay_reader,
        "_declared_store",
        lambda *_args, **_kwargs: _Store(None, down=True),
    )
    with pytest.raises(ProtocolConfigurationError, match="settings store"):
        load_delegation_routing_overlay(now=NOW)


def test_declared_store_beats_file_a_good_kept_copy_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_kept_overlay(_host_root(tmp_path), "kept_class")
    folder = _folder_file(tmp_path / "root", "folder_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "root"))
    stored = _with_local(_document("store_class"), _OTHER_SERVER)
    monkeypatch.setenv(_STORE_KIND, "any")
    monkeypatch.setattr(
        node_overlay_reader,
        "_declared_store",
        lambda *_args, **_kwargs: _Store(stored),
    )
    assert _local_urls() == [_OTHER_SERVER]
    overlay = load_delegation_routing_overlay(now=NOW)
    assert overlay.chain_for("folder_class") is not None
    assert overlay.chain_for("kept_class") is None
    assert resolve_delegation_routing_overlay_path(now=NOW) == folder


def test_a_kept_copy_alone_supplies_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_kept_overlay(_host_root(tmp_path), "kept_class")
    assert resolve_delegation_routing_overlay_path(now=NOW) is None
    assert load_delegation_routing_overlay(now=NOW) is EMPTY_DELEGATION_ROUTING_OVERLAY


def test_the_pinned_file_is_read_despite_a_kept_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_kept_overlay(_host_root(tmp_path), "kept_class")
    pinned = _pinned(tmp_path / "pinned.yaml", "pinned_class")
    monkeypatch.setenv(_KEY, str(pinned))
    assert resolve_delegation_routing_overlay_path(now=NOW) == pinned
    overlay = load_delegation_routing_overlay(now=NOW)
    assert overlay.chain_for("pinned_class") is not None
    assert overlay.chain_for("kept_class") is None


def test_a_named_folder_that_is_itself_the_kept_folder_reads_its_fresh_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = _host_root(tmp_path)
    kept = _write_kept_overlay(root, "kept_class")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(root))
    assert resolve_delegation_routing_overlay_path(now=NOW) == kept
    overlay = load_delegation_routing_overlay(now=NOW)
    assert overlay.chain_for("kept_class") is not None


def test_kept_copy_refused_when_a_named_folder_is_the_kept_folder_and_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = _host_root(tmp_path)
    _write_kept_overlay(root, "kept_class", written_at=STALE_WRITTEN_AT)
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(root))
    with pytest.raises(ProtocolConfigurationError) as exc:
        load_delegation_routing_overlay(now=NOW)
    _assert_refusal(exc.value, tmp_path, reason="refreshed")
    with pytest.raises(ProtocolConfigurationError) as exc:
        resolve_delegation_routing_overlay_path(now=NOW)
    _assert_refusal(exc.value, tmp_path, reason="refreshed")
