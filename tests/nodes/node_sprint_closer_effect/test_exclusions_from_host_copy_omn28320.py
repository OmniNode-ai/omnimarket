# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer reads its exclusion list from a declared store, else from the host's copy of it (OMN-28320).

A copy counts only when its file matches its stamp, the host's keep list bounds it and its last refresh is inside that bound.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.keep_list import KEEP_LIST_OVERLAY_ID
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
    EXCLUSION_SETTING_ID,
    read_exclusions,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 23, 4, 0, tzinfo=UTC)
BOUND = timedelta(hours=1)
YEARS_AGO = NOW - timedelta(days=365 * 3)
STALE_WRITTEN_AT = NOW - BOUND - timedelta(minutes=1)


@pytest.fixture(autouse=True)
def _a_process_with_no_store_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite hands a process that declares no store a stand-in one; these cases are about the process without it."""
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        inspect.unwrap(declared_source.resolve_declared_overlay_store),
    )


def _seconds(bound: timedelta) -> int:
    return int(bound.total_seconds())


def _host_root(tmp_path: Path) -> Path:
    return tmp_path / ".local" / "state" / "onex" / "overlay-store"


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


def _write_exclusions(
    root: Path,
    tickets: list[str],
    *,
    loaded_at: datetime = NOW,
    written_at: datetime = NOW,
) -> None:
    _write_record(
        root,
        EXCLUSION_SETTING_ID,
        {"excluded_ticket_ids": list(tickets)},
        loaded_at=loaded_at,
        written_at=written_at,
    )


def _write_keep_list(
    root: Path,
    *,
    kept: dict[str, JsonValue] | None = None,
    loaded_at: datetime = NOW,
    written_at: datetime = NOW,
) -> None:
    if kept is None:
        kept = {
            EXCLUSION_SETTING_ID: {"stale_after_s": _seconds(BOUND), "on_stale": "read"}
        }
    _write_record(
        root,
        KEEP_LIST_OVERLAY_ID,
        {"kept": kept},
        loaded_at=loaded_at,
        written_at=written_at,
    )


def _write_good_host_copy(
    root: Path,
    tickets: list[str],
    *,
    loaded_at: datetime = NOW,
    written_at: datetime = NOW,
) -> None:
    _write_keep_list(root)
    _write_exclusions(root, tickets, loaded_at=loaded_at, written_at=written_at)


def _store_record(
    tickets: list[str], *, loaded_at: datetime = NOW
) -> ModelOverlayStoreRecord:
    document: dict[str, JsonValue] = {"excluded_ticket_ids": list(tickets)}
    return ModelOverlayStoreRecord(
        overlay_id=EXCLUSION_SETTING_ID,
        digest=document_digest(document),
        document=document,
        source_ref="x@1",
        loaded_by="loader",
        loaded_at=loaded_at,
    )


class _Store:
    """A store whose async read_current returns a fixed record, or raises."""

    def __init__(
        self, record: ModelOverlayStoreRecord | None = None, *, raises: bool = False
    ) -> None:
        self._record = record
        self._raises = raises

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self._raises:
            raise RuntimeError("store unavailable")
        return None if self._record is None else self._record.model_dump(mode="json")


def _read(
    store: Any = None, *, environ: Mapping[str, str] | None = None
) -> tuple[str, ...] | None:
    return read_exclusions(store, now=NOW, environ={} if environ is None else environ)


def test_exclusions_from_host_copy_handled_in_store_wins_over_host_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(_host_root(tmp_path), ["OMN-HOST"])
    store = _Store(_store_record(["OMN-STORE-1", "OMN-STORE-2"]))
    assert _read(store) == ("OMN-STORE-1", "OMN-STORE-2")


def test_exclusions_from_host_copy_handled_in_store_empty_list_wins_over_host_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(_host_root(tmp_path), ["OMN-HOST"])
    store = _Store(_store_record([]))
    result = _read(store)
    assert result == ()
    assert result is not None


def test_exclusions_from_host_copy_handled_in_store_without_record_returns_none_despite_host_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(_host_root(tmp_path), ["OMN-HOST"])
    assert _read(_Store(None)) is None


def test_exclusions_from_host_copy_handled_in_store_that_raises_returns_none_despite_host_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(_host_root(tmp_path), ["OMN-HOST"])
    assert _read(_Store(raises=True)) is None


def test_exclusions_from_host_copy_handled_in_store_without_host_copy_returns_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    store = _Store(_store_record(["OMN-STORE"]))
    assert _read(store) == ("OMN-STORE",)


def test_exclusions_from_host_copy_declared_store_wins_over_host_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(_host_root(tmp_path), ["OMN-HOST"])
    store = _Store(_store_record(["OMN-DECLARED"]))
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        lambda *_args, **_kwargs: store,
    )
    assert _read(None, environ={"ONEX_SETTINGS_STORE_KIND": "any"}) == ("OMN-DECLARED",)


def test_exclusions_from_host_copy_environ_nonsense_kind_returns_none_despite_host_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(_host_root(tmp_path), ["OMN-HOST"])
    assert _read(None, environ={"ONEX_SETTINGS_STORE_KIND": "nonsense"}) is None


def test_exclusions_from_host_copy_environ_nonsense_kind_without_host_copy_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert _read(None, environ={"ONEX_SETTINGS_STORE_KIND": "nonsense"}) is None


def test_exclusions_from_host_copy_good_copy_with_bound_and_fresh_refresh_returns_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(_host_root(tmp_path), ["OMN-1", "OMN-2"])
    assert _read() == ("OMN-1", "OMN-2")


def test_exclusions_from_host_copy_empty_list_returns_empty_tuple_not_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(_host_root(tmp_path), [])
    result = _read()
    assert result == ()
    assert result is not None


def test_exclusions_from_host_copy_no_copy_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert _read() is None


def test_exclusions_from_host_copy_keep_list_only_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_keep_list(_host_root(tmp_path))
    assert _read() is None


def test_exclusions_from_host_copy_tampered_file_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = _host_root(tmp_path)
    _write_good_host_copy(root, ["OMN-1"])
    path = FileOverlaySnapshot(root).path_of(EXCLUSION_SETTING_ID)
    path.write_text('{"excluded_ticket_ids": ["OMN-TAMPERED"]}\n', encoding="utf-8")
    assert _read() is None


def test_exclusions_from_host_copy_keep_list_not_naming_exclusions_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = _host_root(tmp_path)
    _write_keep_list(
        root,
        kept={
            "some_other_setting": {"stale_after_s": _seconds(BOUND), "on_stale": "read"}
        },
    )
    _write_exclusions(root, ["OMN-1"])
    assert _read() is None


def test_exclusions_from_host_copy_no_keep_list_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_exclusions(_host_root(tmp_path), ["OMN-1"])
    assert _read() is None


def test_exclusions_from_host_copy_stale_written_at_with_old_loaded_at_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(
        _host_root(tmp_path),
        ["OMN-1"],
        loaded_at=YEARS_AGO,
        written_at=STALE_WRITTEN_AT,
    )
    assert _read() is None


def test_exclusions_from_host_copy_stale_written_at_with_fresh_loaded_at_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(
        _host_root(tmp_path),
        ["OMN-1"],
        loaded_at=NOW,
        written_at=STALE_WRITTEN_AT,
    )
    assert _read() is None


def test_exclusions_from_host_copy_old_loaded_at_with_fresh_written_at_returns_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_good_host_copy(
        _host_root(tmp_path),
        ["OMN-1", "OMN-2"],
        loaded_at=YEARS_AGO,
        written_at=NOW,
    )
    assert _read() == ("OMN-1", "OMN-2")


def test_exclusions_from_host_copy_written_at_older_than_keep_list_bound_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = _host_root(tmp_path)
    _write_keep_list(
        root,
        kept={
            EXCLUSION_SETTING_ID: {
                "stale_after_s": _seconds(timedelta(minutes=1)),
                "on_stale": "read",
            }
        },
    )
    _write_exclusions(
        root,
        ["OMN-1"],
        loaded_at=NOW,
        written_at=NOW - timedelta(minutes=2),
    )
    assert _read() is None


def test_exclusions_from_host_copy_written_at_within_large_keep_list_bound_returns_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = _host_root(tmp_path)
    _write_keep_list(
        root,
        kept={
            EXCLUSION_SETTING_ID: {
                "stale_after_s": _seconds(timedelta(days=1)),
                "on_stale": "read",
            }
        },
    )
    _write_exclusions(
        root,
        ["OMN-1"],
        loaded_at=NOW,
        written_at=NOW - timedelta(hours=2),
    )
    assert _read() == ("OMN-1",)
