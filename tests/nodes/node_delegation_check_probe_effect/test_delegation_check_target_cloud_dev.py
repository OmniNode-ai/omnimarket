# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation checks take a declared check target; cloud dev is a target beside the lab (OMN-27115).

``delegation_check_gateway`` is the lab row and stays as it is. ``delegation_check_gateway_cloud_dev`` is the cloud dev row
(gateway URL, tenant slug, credential secret name, chosen provider and model); the tick reads it, and the cloud chain row
``delegation_check_responders_cloud_dev``, only when it is told the ``cloud_dev`` target.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from _gateway_fake import FakeGateway

from omnimarket.models.overlay_documents.model_delegation_check_gateway_overlay import (
    ModelDelegationCheckGatewayOverlay,
)
from omnimarket.models.overlay_documents.model_delegation_check_responders_overlay import (
    ModelDelegationCheckRespondersOverlay,
)
from omnimarket.nodes.node_delegation_check_probe_effect import (
    runtime_delegation_check_probe_tick as tick,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers import (
    adapter_gateway,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.adapter_delegation_check import (
    InMemoryCheckPublisher,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.handler_delegation_check_probe import (
    contract_topics,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
NODES = REPO / "src/omnimarket/nodes"
LAB_ROW = {
    "schema_version": 1,
    "gateway_url": "http://lab-gateway.example.test:8080",
    "tenant_slug": "lab-tenant",
    "credential_kind": "api_key",
}
CLOUD_ROW = {
    "schema_version": 1,
    "gateway_url": "https://cloud-dev.example.test",
    "tenant_slug": "cloud-tenant",
    "credential_kind": "api_key",
    "secret_name": "CLOUD_TENANT_SECRET_NAME",
    "chosen_provider": "openrouter",
    "chosen_model": "vendor/model-id",
}


class StoreReader:
    def __init__(self, documents: dict[str, dict[str, Any]]) -> None:
        self.documents = documents
        self.asked: list[str] = []

    def __call__(self, overlay_id: str) -> dict[str, Any] | None:
        self.asked.append(overlay_id)
        return self.documents.get(overlay_id)


def _documents() -> dict[str, dict[str, Any]]:
    return {
        tick.NODE: {
            "checks": ["C11"],
            "history_file": "runs.jsonl",
            "history_keep": 5,
            "result_topic": contract_topics()[0],
            "responder_timeout_s": 1,
        },
        "delegation_check_responders": {
            "schema_version": 1,
            "responders": [{"tier": "claude"}],
        },
        "delegation_check_responders_cloud_dev": {
            "schema_version": 1,
            "responders": [{"tier": "openrouter"}],
        },
        "delegation_check_gateway": LAB_ROW,
        "delegation_check_gateway_cloud_dev": CLOUD_ROW,
    }


def _bare_host(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        tick.OVERLAY_FILE_ENV,
        tick.RESPONDERS_FILE_ENV,
        "ONEX_DELEGATION_CHECK_GATEWAY_OVERLAY",
        "ONEX_SKILL_OVERLAY_ROOTS",
    ):
        monkeypatch.delenv(name, raising=False)


def _tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *extra: str
) -> tuple[StoreReader, list[Any]]:
    _bare_host(monkeypatch)
    reader = StoreReader(_documents())
    built: list[Any] = []
    monkeypatch.setattr(
        tick,
        "HttpGatewayCaller",
        lambda row, *_, **__: built.append(row) or FakeGateway(),
    )
    tick.main(
        [
            "--omni-home",
            str(tmp_path),
            "--state-dir",
            str(tmp_path / "state"),
            *extra,
        ],
        publisher=InMemoryCheckPublisher(),
        store_reader=reader,
    )
    return reader, built


def test_delegation_check_target_cloud_dev_reads_the_cloud_dev_row_and_not_the_lab_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader, built = _tick(tmp_path, monkeypatch, "--check-target", "cloud_dev")
    assert [r.gateway_url for r in built] == ["https://cloud-dev.example.test"]
    assert "delegation_check_gateway_cloud_dev" in reader.asked
    assert "delegation_check_gateway" not in reader.asked
    assert "delegation_check_responders_cloud_dev" in reader.asked
    assert "delegation_check_responders" not in reader.asked


def test_delegation_check_target_cloud_dev_leaves_the_lab_target_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader, built = _tick(tmp_path, monkeypatch)
    assert [r.gateway_url for r in built] == ["http://lab-gateway.example.test:8080"]
    assert "delegation_check_gateway" in reader.asked
    assert "delegation_check_gateway_cloud_dev" not in reader.asked
    assert "delegation_check_responders_cloud_dev" not in reader.asked


def test_delegation_check_target_cloud_dev_without_its_row_reads_precondition_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store with no cloud dev row never falls back to the lab row: the check reads absent, not the lab's answer."""
    _bare_host(monkeypatch)
    documents = _documents()
    del documents["delegation_check_gateway_cloud_dev"]
    reader = StoreReader(documents)
    tick.main(
        [
            "--omni-home",
            str(tmp_path),
            "--state-dir",
            str(tmp_path / "state"),
            "--check-target",
            "cloud_dev",
        ],
        publisher=InMemoryCheckPublisher(),
        store_reader=reader,
    )
    evidence = json.loads((tmp_path / "state" / tick.EVIDENCE_FILE).read_text())
    assert evidence["runs"][0]["verdict"] == "PRECONDITION-ABSENT"
    assert "delegation_check_gateway" not in reader.asked


def test_delegation_check_target_cloud_dev_row_names_url_tenant_secret_provider_and_model() -> (
    None
):
    row = ModelDelegationCheckGatewayOverlay.model_validate(CLOUD_ROW)
    assert row.gateway_url == "https://cloud-dev.example.test"
    assert row.tenant_slug == "cloud-tenant"
    assert row.secret_name == "CLOUD_TENANT_SECRET_NAME"
    assert (row.chosen_provider, row.chosen_model) == ("openrouter", "vendor/model-id")


def test_delegation_check_target_cloud_dev_row_still_refuses_a_portless_http_address() -> (
    None
):
    with pytest.raises(ValueError, match=r".+"):
        ModelDelegationCheckGatewayOverlay.model_validate(
            {**CLOUD_ROW, "gateway_url": "http://cloud-dev.example.test"}
        )
    with pytest.raises(ValueError, match="chosen_provider and chosen_model"):
        ModelDelegationCheckGatewayOverlay.model_validate(
            {k: v for k, v in CLOUD_ROW.items() if k != "chosen_provider"}
        )


def test_delegation_check_target_cloud_dev_cloud_chain_row_is_cloud_tiers_only() -> (
    None
):
    row = ModelDelegationCheckRespondersOverlay.model_validate(
        _documents()["delegation_check_responders_cloud_dev"]
    )
    assert [r.tier for r in row.responders] == ["openrouter"]


def test_delegation_check_target_cloud_dev_loader_maps_each_target_to_its_row() -> None:
    assert adapter_gateway.GATEWAY_OVERLAY_BY_TARGET == {
        "lab": "delegation_check_gateway",
        "cloud_dev": "delegation_check_gateway_cloud_dev",
    }
    row = adapter_gateway.load_gateway_row(explicit=CLOUD_ROW, target="cloud_dev")
    assert row.chosen_model == "vendor/model-id"


def test_delegation_check_target_cloud_dev_settings_are_declared_in_the_store() -> None:
    contract = yaml.safe_load(
        (NODES / "node_overlay_setting_set_effect/contract.yaml").read_text()
    )
    declared = {
        e["overlay_id"]: e
        for e in _find_overlay_entries(contract)
        if isinstance(e, dict) and "overlay_id" in e
    }
    gateway = declared["delegation_check_gateway_cloud_dev"]
    lab = declared["delegation_check_gateway"]
    for key in ("key", "path", "document_model", "whole_document"):
        assert gateway[key] == lab[key]
    chain = declared["delegation_check_responders_cloud_dev"]
    assert (
        chain["document_model"]
        == declared["delegation_check_responders"]["document_model"]
    )
    probe = yaml.safe_load(
        (NODES / "node_delegation_check_probe_effect/contract.yaml").read_text()
    )
    assert probe["check_targets"]["cloud_dev"]["gateway_overlay_id"] == (
        "delegation_check_gateway_cloud_dev"
    )
    assert probe["check_targets"]["lab"]["gateway_overlay_id"] == (
        "delegation_check_gateway"
    )


def _find_overlay_entries(node: Any) -> list[Any]:
    found: list[Any] = []
    if isinstance(node, dict):
        if "overlay_id" in node:
            found.append(node)
        for value in node.values():
            found.extend(_find_overlay_entries(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_find_overlay_entries(value))
    return found
