# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A check the probe cannot read names its missing part and counts red, never silent (OMN-28022)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _gateway_fake import FakeGateway
from test_tick_single_check import _overlays

from omnimarket.nodes.node_delegation_check_probe_effect import (
    runtime_delegation_check_probe_tick as tick,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.adapter_delegation_check import (
    InMemoryCheckPublisher,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.adapter_gateway import (
    DEV_TENANT_NODE,
    DevTenantCredential,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_gateway_check import (
    ModelGatewayObservation,
)


class _EmptySettingsStore:
    """A settings store that answers and holds no record: the lab reading of 2026-12-24."""

    async def write_version(self, record: object) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> None:
        return None


class _GatewayWithStoreCredential(FakeGateway):
    """An answering gateway whose tenant requests read the credential the live caller reads, from an empty store."""

    def call(
        self, method: str, path: str, *, auth: str, body: dict[str, Any] | None = None
    ) -> ModelGatewayObservation:
        if auth == "tenant":
            DevTenantCredential(
                secret_name="NAME_FROM_ROW", store=_EmptySettingsStore()
            ).token(self.tenant_slug)
        return super().call(method, path, auth=auth, body=body)


def _tick(tmp_path: Path, mp: pytest.MonkeyPatch) -> int:
    for key, value in _overlays(tmp_path, ["C11", "C16"]).items():
        mp.setenv(key, value)
    return tick.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "state")],
        publisher=InMemoryCheckPublisher(),
        gateway=_GatewayWithStoreCredential(),
    )


def test_each_unread_check_names_its_missing_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    _tick(tmp_path, monkeypatch)
    lines = capfd.readouterr().out.splitlines()
    for check in ("C11", "C16"):
        named = [
            line
            for line in lines
            if line.startswith(f"check={check} result=red missing=tenant_credential ")
        ]
        assert len(named) == 1, lines
        assert DEV_TENANT_NODE in named[0]


def test_an_unread_check_counts_as_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _tick(tmp_path, monkeypatch) == tick.EXIT_FAILED
