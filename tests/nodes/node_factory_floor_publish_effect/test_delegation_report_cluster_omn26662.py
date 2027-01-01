# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
import subprocess

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_delegation_report import (
    HandlerDelegationReport,
    report_script,
)
from omnimarket.nodes.node_factory_floor_publish_effect.models.model_delegation_report import (
    ModelDelegationReadOverlay,
    ModelDelegationReportRequest,
)

BASE = {
    "ssh_host_env": "LAB_SSH",
    "compose_project": "lab",
    "postgres_service": "postgres",
    "runtime_service": "runtime",
    "database": "projection",
    "db_user": "reader",
    "contract_path": "/app/delegation.yaml",
}
K8S = dict(
    BASE,
    delegation_runtime="kubernetes",
    hook_events_kubectl="kubectl",
    hook_events_namespace="hook-events",
    runtime_namespace="runtime",
    hook_events_database="projection",
    hook_events_postgres_selector="app=postgres",
    runtime_selector="app=runtime",
)


def test_kubernetes_script_has_no_docker_and_selectors():
    script = report_script(ModelDelegationReadOverlay(**K8S), False)
    assert "docker" not in script
    assert "app=postgres" in script
    assert "app=runtime" in script
    assert "status.phase=Running" in script


def test_compose_still_gives_old_script():
    script = report_script(ModelDelegationReadOverlay(**BASE), False)
    assert "docker ps" in script
    assert "docker exec" in script


def test_missing_key_refused_by_name():
    bad = dict(K8S)
    del bad["runtime_selector"]
    with pytest.raises(ValidationError, match="runtime_selector"):
        ModelDelegationReadOverlay(**bad)


def test_failure_reason_carries_stderr_line():
    def run(argv, stdin, timeout):
        return subprocess.CompletedProcess(
            argv, 3, b"", b"first line\nboom happened\n\n"
        )

    result = HandlerDelegationReport(run).handle(
        ModelDelegationReportRequest(overlay=ModelDelegationReadOverlay(**BASE)),
        environ={"LAB_SSH": "h1"},
    )
    assert result.report["status"] == "unread"
    assert "lab projection read exited 3" in result.report["reason"]
    assert "boom happened" in result.report["reason"]
