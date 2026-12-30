"""The dev tenant credential reads the overlay the declared way, and names where it looked when none is served (OMN-26043)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.nodes.node_delegation_check_probe_effect.handlers.adapter_gateway import (
    DEV_TENANT_NODE,
    DevTenantCredential,
)
from omnimarket.nodes.node_delegation_check_probe_effect.protocols.protocol_delegation_check import (
    CollectorAbsentError,
)

EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_dev_proof_tenant_token_effect/overlay.example.yaml"
)


class _Reader:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    async def read(self, folder: str, name: str) -> SecretStr | None:
        self.asked.append((folder, name))
        return SecretStr("placeholder-value")


class _SettingsStore:
    def __init__(self, document: dict[str, object] | None) -> None:
        self.document = document

    async def write_version(self, record: object) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == DEV_TENANT_NODE
        return None if self.document is None else {"document": self.document}


def test_overlay_in_the_settings_store_is_read() -> None:
    store = _SettingsStore(yaml.safe_load(EXAMPLE.read_text()))
    reader = _Reader()
    credential = DevTenantCredential(
        reader=reader, secret_name="NAME_FROM_ROW", store=store
    )
    assert credential.token("cli-run-a") == "placeholder-value"
    assert reader.asked[0][1] == "NAME_FROM_ROW"


def test_absent_overlay_names_the_setting_the_store_lacks() -> None:
    with pytest.raises(CollectorAbsentError) as raised:
        DevTenantCredential(
            reader=_Reader(), secret_name="N", store=_SettingsStore(None)
        ).token("cli-run-a")
    text = str(raised.value)
    assert "NodeOverlayNotFoundError" in text
    assert DEV_TENANT_NODE in text
    assert "the settings store holds no record" in text
