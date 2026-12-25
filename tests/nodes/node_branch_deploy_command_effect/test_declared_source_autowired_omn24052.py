# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The auto-wired branch deploy command handler reads the store its declared settings source names (OMN-24052).

Exemplar followed: test_overlay_read_from_store_omn24052.py (fake store, fake secrets). The runtime builds the handler
from its contract with the bus alone, so these handlers are built without an overlay_store and with no
ONEX_SETTINGS_STORE_KIND in the environment, exactly as the runtime builds them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.handlers.overlay_store import store_wiring
from omnimarket.handlers.overlay_store.declared_source import PROVISION_NODE
from omnimarket.models.overlay_store.model_store_backend import ModelStoreBackendSpec
from omnimarket.nodes.node_branch_deploy_command_effect.handlers.handler_branch_deploy_command import (
    HandlerBranchDeployCommand,
)
from tests.nodes.node_branch_deploy_command_effect.support import (
    SIGNING_KEY,
    FakeBus,
    matching_reader,
    overlay,
    request,
)

pytestmark = pytest.mark.unit


class FakeStore:
    def __init__(self, record: dict[str, Any] | None) -> None:
        self.record = record
        self.reads: list[str] = []

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("the node never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.reads.append(overlay_id)
        return self.record


class FakeBackend:
    spec = ModelStoreBackendSpec(kind="store_fake")

    def __init__(self, store: FakeStore) -> None:
        self._store = store

    def build(self, inputs: Any, secrets: Any) -> FakeStore:
        return self._store


class FakeSecrets:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    async def read(self, folder: str, name: str) -> SecretStr | None:
        self.asked.append((folder, name))
        return SecretStr(SIGNING_KEY)


def _declare_source(tmp_path: Path, kind: str) -> dict[str, str]:
    """A provision overlay under the roots that declares a bootstrap file naming ``kind``; returns the environment."""
    bootstrap = tmp_path / "bootstrap.env"
    bootstrap.write_text(f"ONEX_SETTINGS_STORE_KIND={kind}\n", encoding="utf-8")
    folder = tmp_path / "roots" / PROVISION_NODE
    folder.mkdir(parents=True)
    (folder / "overlay.yaml").write_text(
        yaml.safe_dump({"bootstrap_file": str(bootstrap)}), encoding="utf-8"
    )
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")}


def _autowired(environ: dict[str, str], secrets: FakeSecrets, bus: FakeBus) -> Any:
    return HandlerBranchDeployCommand(
        event_bus=bus,
        overlay=overlay(),
        environ=environ,
        settings_store=secrets,
        key_check_reader=matching_reader(),
    )


async def test_known_good_the_declared_source_supplies_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeStore(
        {
            "document": {
                **overlay().model_dump(mode="json", exclude_none=True),
                "hmac_secret_key": "STORE_NAME",
            }
        }
    )
    monkeypatch.setattr(
        store_wiring,
        "load_registered_backends",
        lambda: {"store_fake": FakeBackend(store)},
    )
    secrets = FakeSecrets()
    result = await _autowired(
        _declare_source(tmp_path, "store_fake"), secrets, FakeBus()
    ).handle(request())
    assert result.status == "published"
    assert store.reads == ["node_branch_deploy_command_effect"]
    assert secrets.asked == [("/shared/env", "STORE_NAME")]


async def test_known_bad_a_declared_source_that_cannot_be_built_refuses(
    tmp_path: Path,
) -> None:
    bus = FakeBus()
    result = await _autowired(
        _declare_source(tmp_path, "store_nobody_registers"), FakeSecrets(), bus
    ).handle(request())
    assert result.status == "refused"
    assert "declared settings source" in result.detail
    assert bus.published == []


async def test_a_process_declaring_no_source_keeps_the_overlay_file(
    tmp_path: Path,
) -> None:
    secrets = FakeSecrets()
    result = await _autowired(
        {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}, secrets, FakeBus()
    ).handle(request())
    assert result.status == "published"
