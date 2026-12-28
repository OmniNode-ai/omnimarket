# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rendered pod and account: an account that can only exec in its one pod, a backup volume, and store overrides."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_concord_bridge_effect.handlers.handler_concord_bridge import (
    OVERLAY_ID,
    HandlerConcordBridge,
    load_settings,
    manifest,
    pod_files,
    shim_config,
)
from omnimarket.nodes.node_concord_bridge_effect.models.model_concord_bridge_request import (
    ModelConcordBridgeRequest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[4] / "src" / "omnimarket" / "nodes"


def _store(document: dict[str, Any]) -> InMemoryOverlayStore:
    body = {"schema_version": 1, **document}
    store = InMemoryOverlayStore()
    record = ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(body),
        document=body,
        source_ref="test",
        loaded_by="test",
        loaded_at=datetime(2026, 12, 23, tzinfo=UTC),
    )
    asyncio.run(store.write_version(record.model_dump(mode="json")))
    return store


def _objects(documents: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [d for d in documents if d["kind"] == kind]


def test_the_store_overrides_a_contract_default_and_the_caller_overrides_the_store() -> (
    None
):
    store = _store({"ack_timeout_seconds": 45, "namespace": "from-store"})
    settings = load_settings({"namespace": "from-caller"}, {}, store=store)
    assert settings.ack_timeout_seconds == 45
    assert settings.namespace == "from-caller"
    assert settings.max_redeliveries == 1


def test_an_unknown_setting_is_refused() -> None:
    with pytest.raises(NodeOverlayError, match="ack_timeout"):
        load_settings({"ack_timeout": 45}, {})


def test_the_account_can_only_exec_in_the_one_pod() -> None:
    documents = manifest(load_settings({}, {}))
    [role] = _objects(documents, "Role")
    assert role["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["pods"],
            "resourceNames": ["concord-0"],
            "verbs": ["get"],
        },
        {
            "apiGroups": [""],
            "resources": ["pods/exec"],
            "resourceNames": ["concord-0"],
            "verbs": ["create", "get"],
        },
    ]
    assert not _objects(documents, "ClusterRole")
    assert not _objects(documents, "ClusterRoleBinding")


def test_the_pod_runs_the_pinned_package_and_backs_up_its_volume() -> None:
    documents = manifest(load_settings({}, {}))
    [workload] = _objects(documents, "StatefulSet")
    spec = workload["spec"]["template"]["spec"]
    assert "@concord-ai/concord-mcp@0.29.1" in spec["initContainers"][0]["command"][2]
    assert [c["name"] for c in spec["containers"]] == ["concord", "backup"]
    assert spec["automountServiceAccountToken"] is False
    assert "nodeSelector" not in spec
    claims = [
        d["metadata"]["name"] for d in _objects(documents, "PersistentVolumeClaim")
    ]
    assert claims == ["concord-state", "concord-backup"]
    [files] = _objects(documents, "ConfigMap")
    assert sorted(files["data"]) == [
        "backup.json",
        "backup.py",
        "delivery.json",
        "delivery.py",
        "package.json",
        "vendor_adapter.ts",
    ]
    assert json.loads(files["data"]["delivery.json"])["max_redeliveries"] == 1


def test_the_session_machine_reaches_the_pod_with_no_shell_on_any_host(
    tmp_path: Path,
) -> None:
    config = shim_config(load_settings({"kubeconfig": "/k/config"}, {}))
    assert config["transport_argv"][:3] == ["kubectl", "--kubeconfig", "/k/config"]
    assert not {"ssh", "sudo"} & set(config["transport_argv"])


def test_render_without_a_kubeconfig_refuses() -> None:
    with pytest.raises(NodeOverlayError, match="kubeconfig"):
        shim_config(load_settings({}, {}))


def test_render_writes_both_commands_and_the_manifest(tmp_path: Path) -> None:
    result = HandlerConcordBridge().handle(
        ModelConcordBridgeRequest(
            operation="render",
            output_dir=str(tmp_path),
            overrides={"kubeconfig": "/k/config"},
        )
    )
    assert len(result.written) == 4
    assert (tmp_path / "concord-mcp").resolve() == (tmp_path / "concord").resolve()
    assert yaml.safe_load_all((tmp_path / "manifest.yaml").read_text())
    done = subprocess.run(
        [str(tmp_path / "concord"), "inbox", "status"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads((tmp_path / "shim_config.json").read_text())["poll_seconds"] == 2


def test_the_overlay_is_settable_in_the_store() -> None:
    contract = yaml.safe_load(
        (_NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text()
    )
    declared = [
        s for s in load_settable_settings(contract) if s.overlay_id == OVERLAY_ID
    ]
    assert [(s.key, s.whole_document) for s in declared] == [("document", True)]


def test_the_account_request_names_its_curve_so_the_cluster_can_read_it(
    tmp_path: Path,
) -> None:
    HandlerConcordBridge().handle(
        ModelConcordBridgeRequest(operation="account-request", output_dir=str(tmp_path))
    )
    text = subprocess.run(
        ["openssl", "req", "-in", str(tmp_path / "account.csr"), "-noout", "-text"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "prime256v1" in text, "explicit curve parameters are refused by the signer"
    assert (tmp_path / "account.key").stat().st_mode & 0o077 == 0


def test_the_backup_copies_a_store_being_written_and_keeps_only_the_newest(
    tmp_path: Path,
) -> None:
    database = tmp_path / "concord.db"
    with closing(sqlite3.connect(database)) as store, store:
        store.execute("PRAGMA journal_mode = WAL")
        store.execute("CREATE TABLE agent_messages (id TEXT)")
        store.execute("INSERT INTO agent_messages VALUES ('m1')")
    program = tmp_path / "backup.py"
    program.write_text(pod_files(load_settings({}, {}))["backup.py"])
    (tmp_path / "backup.json").write_text(
        json.dumps(
            {
                "database": str(database),
                "directory": str(tmp_path / "copies"),
                "interval_seconds": 3600,
                "keep": 2,
            }
        )
    )
    for _ in range(3):
        done = subprocess.run(
            [sys.executable, str(program), "once"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
    assert "integrity=ok messages=1 kept=2" in done.stdout
    assert len(list((tmp_path / "copies").glob("*.db"))) == 2
    assert not list((tmp_path / "copies").glob("*.partial"))
