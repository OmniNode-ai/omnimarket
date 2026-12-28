# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A broker that runs on Kubernetes is reached inside its pod, never through docker (OMN-24005).

The fake ``kubectl`` below runs the in-pod script with a shell, as ``kubectl exec -i`` would, so the quoting, the
credential expansion and the exit code are the real ones. The fake ``rpk`` only records its arguments.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers import (
    driver_broker_acl as driver,
)
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.handler_broker_acl_reconcile import (
    contract,
)
from tests.nodes.node_broker_acl_reconcile_effect.test_scheduled_check_omn24005 import (
    FakeRemote,
    Recording,
    _env,
    _tick,
)

pytestmark = pytest.mark.unit

TARGET = {"namespace": "a-space", "deployment": "a-broker", "container": "redpanda"}


def _declaration(**extra: Any) -> dict[str, Any]:
    return {
        "lane": "dev",
        "host": "broker",
        "compose_project": "broker-stack",
        "broker_container": "a-container",
        "superuser_source_container": "credentials",
        **extra,
    }


def _connection(**extra: Any) -> driver.AclConnection:
    return driver.AclConnection.from_mapping(_declaration(**extra), "broker")


def test_a_kubernetes_target_builds_no_docker_command() -> None:
    script = driver.build_remote_script(
        _connection(broker_kubernetes=TARGET), [["security", "acl", "list"]]
    )
    assert "docker" not in script
    assert "kubectl exec -i -n a-space deploy/a-broker -c redpanda -- sh -s" in script


def test_the_contract_declares_the_development_broker_on_kubernetes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = Recording(FakeRemote())
    code, _ = _tick(tmp_path, capsys, _env(tmp_path), remote)
    target = contract()["broker_acl_declaration"]["broker_kubernetes"]
    assert code == 0
    assert remote.scripts
    for script in remote.scripts:
        assert "docker" not in script
        assert f"-n {target['namespace']} deploy/{target['deployment']}" in script


def test_an_overlay_replaces_the_declared_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = _env(tmp_path)
    scope = contract()["broker_acl_reconcile"]["derive_principals_scope"]
    path = tmp_path / "roots" / scope / "overlay.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["broker_kubernetes"] = TARGET
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    remote = Recording(FakeRemote())
    _tick(tmp_path, capsys, env, remote)
    assert remote.scripts
    assert all("-n a-space deploy/a-broker" in script for script in remote.scripts)


@pytest.mark.parametrize(
    "bad",
    [
        {**TARGET, "namespace": "-oops"},
        {**TARGET, "deployment": "a b"},
        {"namespace": "a-space", "deployment": "a-broker"},
        {**TARGET, "extra": "x"},
        "a-space/a-broker",
    ],
)
def test_a_malformed_target_is_refused(bad: object) -> None:
    with pytest.raises(driver.DeclarationError):
        _connection(broker_kubernetes=bad)


def _fake_cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A kubectl that runs what follows ``--`` with its stdin, and a rpk that records its argv."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("kubectl", 'while [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n'),
        ("rpk", 'printf \'%s|\' "$@" >> "$RPK_LOG"\necho >> "$RPK_LOG"\n'),
    ):
        tool = bin_dir / name
        tool.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
        tool.chmod(0o755)
    log = tmp_path / "rpk.log"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("RPK_LOG", str(log))
    return log


def test_the_pod_supplies_the_broker_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _fake_cluster(tmp_path, monkeypatch)
    monkeypatch.setenv("DEV_KAFKA_SASL_USERNAME", "pod-user")
    monkeypatch.setenv("DEV_KAFKA_SASL_PASSWORD", "pod pass'word")
    script = driver.build_remote_script(
        _connection(broker_kubernetes=TARGET),
        [["security", "acl", "list"], ["security", "acl", "create", "--topic", "a b"]],
    )
    assert "pod pass" not in script
    driver.run_local("-unused", script, timeout=30)
    first, second = log.read_text(encoding="utf-8").splitlines()
    assert first.startswith("security|acl|list|")
    assert second.startswith("security|acl|create|--topic|a b|")
    assert "user=pod-user|" in first
    assert "pass=pod pass'word|" in second


def test_a_pod_without_the_login_is_a_missing_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _fake_cluster(tmp_path, monkeypatch)
    monkeypatch.setenv("DEV_KAFKA_SASL_USERNAME", "pod-user")
    monkeypatch.delenv("DEV_KAFKA_SASL_PASSWORD", raising=False)
    script = driver.build_remote_script(
        _connection(broker_kubernetes=TARGET), [["security", "acl", "list"]]
    )
    with pytest.raises(
        driver.BrokerCredentialMissingError, match="DEV_KAFKA_SASL_PASSWORD"
    ):
        driver.run_local("-unused", script, timeout=30)
    assert not log.exists()
