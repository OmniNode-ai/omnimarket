# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Mac reader that declares the settings store resolves its credential from the host identity (OMN-26906).

Exemplar followed: tests/unit/handlers/test_node_overlay_reader_store_omn24052.py (fake store, same reader entry) and
tests/nodes/node_branch_deploy_command_effect/test_declared_source_autowired_omn24052.py (a fake registered backend).

The rule under test: a store that holds no record of an overlay leaves the file in force and says so on stderr; a
declared store that cannot be reached or built refuses and never reads the file; the store password comes from the
process environment first, then from the host's Infisical identity, and a missing identity refuses by name.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from omnimarket.adapters import host_identity_secrets
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store import declared_source, store_wiring
from omnimarket.models.overlay_store.model_store_backend import ModelStoreBackendSpec

pytestmark = pytest.mark.unit

PASSWORD = "ONEX_SETTINGS_STORE_PASSWORD"
IDENTITY = {
    "INFISICAL_ADDR": "http://store.example.invalid",
    "INFISICAL_PROJECT_ID": "project-id",
    "INFISICAL_ENVIRONMENT_SLUG": "dev",
    "INFISICAL_CLIENT_ID": "client-id",
    "INFISICAL_CLIENT_SECRET": "client-value",
}


class _Roles(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    roles: tuple[str, ...]


class _FakeStore:
    def __init__(self, record: dict[str, Any] | None) -> None:
        self.record = record
        self.fail: Exception | None = None

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self.fail is not None:
            raise self.fail
        return self.record


class _FakeBackend:
    spec = ModelStoreBackendSpec(kind="store_fake", secrets=(PASSWORD,))

    def __init__(self, store: _FakeStore) -> None:
        self.store = store
        self.built_with: Mapping[str, str] | None = None

    def build(
        self, inputs: Mapping[str, str], secrets: Mapping[str, str]
    ) -> _FakeStore:
        self.built_with = dict(secrets)
        return self.store


def _declare(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: _FakeStore,
    *,
    infisical: bool = True,
    file_roles: str = "from-file",
) -> tuple[dict[str, str], _FakeBackend]:
    """A host that declares the fake store through ONEX_BOOTSTRAP_FILE and holds one overlay file."""
    backend = _FakeBackend(store)
    # The suite's autouse fixture answers a process with no store kind in its own inputs from the test roots; this host
    # declares its store in a bootstrap file, so the real declared source is put back for it.
    real = declared_source.resolve_declared_overlay_store
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        getattr(real, "__wrapped__", real),
    )
    monkeypatch.setattr(
        store_wiring, "load_registered_backends", lambda: {"store_fake": backend}
    )
    bootstrap = tmp_path / "bootstrap.env"
    lines = ["ONEX_SETTINGS_STORE_KIND=store_fake"]
    if infisical:
        lines += [
            "ONEX_INFISICAL_KIND=infisical",
            "ONEX_INFISICAL_IDENTITY=INFISICAL_CLIENT_ID",
        ]
    bootstrap.write_text("\n".join(lines) + "\n", encoding="utf-8")
    overlay = tmp_path / "roots" / "roles_overlay_omn26906" / "overlay.yaml"
    overlay.parent.mkdir(parents=True)
    overlay.write_text(f"roles: [{file_roles}]\n", encoding="utf-8")
    return {
        "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots"),
        "ONEX_BOOTSTRAP_FILE": str(bootstrap),
    }, backend


def _identity_reader(
    monkeypatch: pytest.MonkeyPatch, answer: Mapping[str, str] | Exception
) -> list[tuple[str, tuple[str, ...]]]:
    asked: list[tuple[str, tuple[str, ...]]] = []

    def read(
        identity: Mapping[str, str],
        requests: Mapping[str, str],
        folder: str,
        timeout: float,
    ) -> dict[str, str]:
        asked.append((folder, tuple(requests)))
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    monkeypatch.setattr(host_identity_secrets, "read_host_store", read)
    return asked


def test_no_record_falls_back_to_the_file_and_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env, _ = _declare(tmp_path, monkeypatch, _FakeStore(None))
    _identity_reader(monkeypatch, {PASSWORD: "store-pass"})
    loaded = load_structured_overlay(
        "roles_overlay_omn26906", _Roles, {**IDENTITY, **env}
    )
    assert loaded == _Roles(roles=("from-file",))
    err = capsys.readouterr().err
    assert "roles_overlay_omn26906" in err
    assert "holds no record" in err
    assert "from-file" not in err
    assert "store-pass" not in err


def test_a_record_the_store_holds_wins_and_warns_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env, _ = _declare(
        tmp_path, monkeypatch, _FakeStore({"document": {"roles": ["from-store"]}})
    )
    _identity_reader(monkeypatch, {PASSWORD: "store-pass"})
    loaded = load_structured_overlay(
        "roles_overlay_omn26906", _Roles, {**IDENTITY, **env}
    )
    assert loaded == _Roles(roles=("from-store",))
    assert capsys.readouterr().err == ""


def test_an_unreachable_store_refuses_and_never_reads_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _FakeStore({"document": {"roles": ["from-store"]}})
    store.fail = ConnectionError("private-host:1")
    env, _ = _declare(tmp_path, monkeypatch, store)
    _identity_reader(monkeypatch, {PASSWORD: "store-pass"})
    with pytest.raises(NodeOverlayError) as error:
        load_structured_overlay("roles_overlay_omn26906", _Roles, {**IDENTITY, **env})
    assert "ConnectionError" in str(error.value)
    assert "from-file" not in str(error.value)
    assert "private-host" not in str(error.value)


def test_the_password_comes_from_the_host_identity_when_the_process_has_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, backend = _declare(
        tmp_path, monkeypatch, _FakeStore({"document": {"roles": ["from-store"]}})
    )
    asked = _identity_reader(monkeypatch, {PASSWORD: "store-pass"})
    load_structured_overlay("roles_overlay_omn26906", _Roles, {**IDENTITY, **env})
    assert backend.built_with == {PASSWORD: "store-pass"}
    assert asked == [("/shared/env", (PASSWORD,))]


def test_a_password_in_the_process_environment_never_reaches_the_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, backend = _declare(
        tmp_path, monkeypatch, _FakeStore({"document": {"roles": ["from-store"]}})
    )
    asked = _identity_reader(monkeypatch, {PASSWORD: "unused"})
    load_structured_overlay(
        "roles_overlay_omn26906", _Roles, {**env, PASSWORD: "from-env"}
    )
    assert backend.built_with == {PASSWORD: "from-env"}
    assert asked == []


def test_an_incomplete_identity_refuses_by_name_and_never_reads_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, _ = _declare(tmp_path, monkeypatch, _FakeStore(None))
    asked = _identity_reader(monkeypatch, {PASSWORD: "unused"})
    incomplete = {
        k: v for k, v in IDENTITY.items() if k != "INFISICAL_ENVIRONMENT_SLUG"
    }
    with pytest.raises(NodeOverlayError) as error:
        load_structured_overlay("roles_overlay_omn26906", _Roles, {**incomplete, **env})
    assert "INFISICAL_ENVIRONMENT_SLUG" in str(error.value)
    assert "client-value" not in str(error.value)
    assert asked == []


def test_a_store_the_identity_cannot_reach_refuses_without_the_message_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, _ = _declare(tmp_path, monkeypatch, _FakeStore(None))
    _identity_reader(monkeypatch, RuntimeError("private-detail"))
    with pytest.raises(NodeOverlayError) as error:
        load_structured_overlay("roles_overlay_omn26906", _Roles, {**IDENTITY, **env})
    assert "private-detail" not in str(error.value)


def test_a_bootstrap_that_does_not_declare_infisical_gets_no_identity_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, _ = _declare(tmp_path, monkeypatch, _FakeStore(None), infisical=False)
    asked = _identity_reader(monkeypatch, {PASSWORD: "unused"})
    with pytest.raises(NodeOverlayError):
        load_structured_overlay("roles_overlay_omn26906", _Roles, {**IDENTITY, **env})
    assert asked == []
