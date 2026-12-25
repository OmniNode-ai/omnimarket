# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The structured overlay load resolves through the injected settings store; files only bootstrap (OMN-24052).

Exemplar followed: test_node_overlay_reader_structured.py (the file path, same model and helpers) and
tests/nodes/node_branch_deploy_command_effect/test_overlay_read_from_store_omn24052.py (a fake ProtocolOverlayStore).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)

pytestmark = pytest.mark.unit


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


def _file_root(root: Path, roles: str) -> dict[str, str]:
    path = root / "roles_overlay" / "overlay.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(f"roles: [{roles}]\n", encoding="utf-8")
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(root)}


def test_the_store_document_wins_over_the_file(tmp_path: Path) -> None:
    store = _FakeStore({"document": {"roles": ["from-store"]}})
    env = _file_root(tmp_path, "from-file")
    loaded = load_structured_overlay("roles_overlay", _Roles, env, store=store)
    assert loaded == _Roles(roles=("from-store",))
    assert store.reads == ["roles_overlay"]


def test_a_store_with_no_record_leaves_the_file_as_bootstrap(tmp_path: Path) -> None:
    env = _file_root(tmp_path, "from-file")
    loaded = load_structured_overlay(
        "roles_overlay", _Roles, env, store=_FakeStore(None)
    )
    assert loaded == _Roles(roles=("from-file",))


def test_a_store_that_does_not_answer_never_falls_back_to_the_file(
    tmp_path: Path,
) -> None:
    store = _FakeStore()
    store.fail = ConnectionError("private-host:1")
    env = _file_root(tmp_path, "from-file")
    with pytest.raises(NodeOverlayError) as error:
        load_structured_overlay("roles_overlay", _Roles, env, store=store)
    assert "ConnectionError" in str(error.value)
    assert "private-host" not in str(error.value)


def test_a_store_document_the_model_refuses_names_the_fields(tmp_path: Path) -> None:
    store = _FakeStore({"document": {"roles": ["a"], "private": "value"}})
    with pytest.raises(NodeOverlayError) as error:
        load_structured_overlay(
            "roles_overlay", _Roles, _file_root(tmp_path, "x"), store=store
        )
    assert "private" in str(error.value)
    assert "value" not in str(error.value).replace("settings store", "")


def test_an_explicit_document_never_reads_the_store() -> None:
    store = _FakeStore({"document": {"roles": ["from-store"]}})
    loaded = load_structured_overlay(
        "roles_overlay", _Roles, {}, explicit={"roles": ["given"]}, store=store
    )
    assert loaded == _Roles(roles=("given",))
    assert store.reads == []


def test_no_store_and_no_declared_source_reads_the_file_as_before(
    tmp_path: Path,
) -> None:
    env = _file_root(tmp_path, "from-file")
    assert load_structured_overlay("roles_overlay", _Roles, env) == _Roles(
        roles=("from-file",)
    )


async def test_the_read_works_inside_a_running_event_loop() -> None:
    store = _FakeStore({"document": {"roles": ["in-loop"]}})
    loaded = load_structured_overlay("roles_overlay", _Roles, {}, store=store)
    assert loaded == _Roles(roles=("in-loop",))
