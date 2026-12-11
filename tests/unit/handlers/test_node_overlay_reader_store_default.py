# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The structured overlay loader reads the declared settings store first by default (OMN-27410).

A caller that passes no store reads the store the process's bootstrap declares: the store's record wins, a store with no
record (or a process that declares no store) leaves the file in force, and a declared store that does not answer
refuses without reading the file. ``store=None`` keeps a bootstrap reader on its file.

Exemplar followed: test_node_overlay_reader_store_omn24052.py (the fake store, the model and the file root). The store
is declared the way a process declares it, by ``ONEX_SETTINGS_STORE_KIND``, and built by the real declared source; only
the registered backends are replaced.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store import store_wiring
from omnimarket.models.overlay_store.model_store_backend import ModelStoreBackendSpec

pytestmark = pytest.mark.unit

KIND = "store_fake"


class _Roles(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    roles: tuple[str, ...]


class _FakeStore:
    def __init__(self, record: dict[str, Any] | None = None) -> None:
        self.record = record
        self.fail: Exception | None = None
        self.reads: list[str] = []

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.reads.append(overlay_id)
        if self.fail is not None:
            raise self.fail
        return self.record


class _FakeBackend:
    spec = ModelStoreBackendSpec(kind=KIND)

    def __init__(self, store: _FakeStore) -> None:
        self.store = store
        self.builds = 0

    def build(self, inputs: Mapping[str, str], secrets: Mapping[str, str]) -> Any:
        self.builds += 1
        return self.store


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> _FakeBackend:
    registered = _FakeBackend(_FakeStore())
    monkeypatch.setattr(
        store_wiring, "load_registered_backends", lambda: {KIND: registered}
    )
    return registered


def _file_root(root: Path, roles: str, *, declared: bool = True) -> dict[str, str]:
    path = root / "roles_overlay" / "overlay.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(f"roles: [{roles}]\n", encoding="utf-8")
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(root)}
    if declared:
        env["ONEX_SETTINGS_STORE_KIND"] = KIND
    return env


def test_store_record_wins_for_a_caller_that_passes_no_store(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    backend.store.record = {"document": {"roles": ["from-store"]}}
    env = _file_root(tmp_path, "from-file")
    assert load_structured_overlay("roles_overlay", _Roles, env) == _Roles(
        roles=("from-store",)
    )
    assert backend.store.reads == ["roles_overlay"]


def test_store_record_is_read_for_an_overlay_with_no_file(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    backend.store.record = {"document": {"roles": ["store-only"]}}
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path), "ONEX_SETTINGS_STORE_KIND": KIND}
    assert load_structured_overlay("roles_overlay", _Roles, env) == _Roles(
        roles=("store-only",)
    )


def test_store_record_wins_over_a_pinned_file(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    backend.store.record = {"document": {"roles": ["from-store"]}}
    env = _file_root(tmp_path, "from-file")
    env["ROLES_FILE"] = str(tmp_path / "roles_overlay" / "overlay.yaml")
    loaded = load_structured_overlay(
        "roles_overlay", _Roles, env, file_env="ROLES_FILE"
    )
    assert loaded == _Roles(roles=("from-store",))


def test_no_record_in_the_declared_store_reads_the_file(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    env = _file_root(tmp_path, "from-file")
    assert load_structured_overlay("roles_overlay", _Roles, env) == _Roles(
        roles=("from-file",)
    )
    assert backend.store.reads == ["roles_overlay"]


def test_no_store_declared_reads_the_file_and_builds_no_store(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    env = _file_root(tmp_path, "from-file", declared=False)
    assert load_structured_overlay("roles_overlay", _Roles, env) == _Roles(
        roles=("from-file",)
    )
    assert backend.builds == 0


def test_no_store_declared_and_no_file_still_names_the_missing_file(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}
    with pytest.raises(NodeOverlayNotFoundError, match="roles_overlay"):
        load_structured_overlay("roles_overlay", _Roles, env)


def test_declared_store_that_does_not_answer_refuses_and_never_reads_the_file(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    backend.store.fail = ConnectionError("private-host:1")
    env = _file_root(tmp_path, "from-file")
    with pytest.raises(NodeOverlayError) as error:
        load_structured_overlay("roles_overlay", _Roles, env)
    assert not isinstance(error.value, NodeOverlayNotFoundError)
    assert "roles_overlay" in str(error.value)
    assert "ConnectionError" in str(error.value)
    assert "private-host" not in str(error.value)


def test_declared_store_that_cannot_be_built_does_not_answer_and_never_reads_the_file(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    env = _file_root(tmp_path, "from-file")
    env["ONEX_SETTINGS_STORE_KIND"] = "store_nobody_registers"
    with pytest.raises(NodeOverlayError) as error:
        load_structured_overlay("roles_overlay", _Roles, env)
    assert "roles_overlay" in str(error.value)
    assert "StoreWiringRefusedError" in str(error.value)
    assert backend.builds == 0


def test_overlay_roots_that_cannot_be_searched_raise_the_oserror_of_a_file_read(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    """The declared source searches the roots for the provision overlay; a root that cannot be searched is the
    same OSError the file read raises, not a store that did not answer."""
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / ("r" * 300))}
    with pytest.raises(OSError, match=r"(?i)name too long"):
        load_structured_overlay("roles_overlay", _Roles, env)
    assert backend.builds == 0


def test_store_none_keeps_a_bootstrap_reader_on_its_file(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    backend.store.fail = ConnectionError("down")
    env = _file_root(tmp_path, "from-file")
    loaded = load_structured_overlay("roles_overlay", _Roles, env, store=None)
    assert loaded == _Roles(roles=("from-file",))
    assert backend.builds == 0


def test_an_explicit_document_never_builds_the_declared_store(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    env = _file_root(tmp_path, "from-file")
    env["ONEX_SETTINGS_STORE_KIND"] = "store_nobody_registers"
    loaded = load_structured_overlay(
        "roles_overlay", _Roles, env, explicit={"roles": ["given"]}
    )
    assert loaded == _Roles(roles=("given",))


def test_the_settings_store_provision_overlay_is_read_from_its_file_only(
    tmp_path: Path, backend: _FakeBackend
) -> None:
    """The provision overlay holds the store's address, so a declared store that is down cannot hide it."""
    from omnimarket.nodes.node_settings_store_provision_effect.overlay import (
        NODE_NAME,
        load_overlay,
    )

    backend.store.fail = ConnectionError("down")
    source = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_settings_store_provision_effect/overlay.example.yaml"
    )
    target = tmp_path / NODE_NAME / "overlay.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path), "ONEX_SETTINGS_STORE_KIND": KIND}
    assert load_overlay(env).lane
    assert backend.store.reads == []
