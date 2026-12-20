# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily snapshot's kubectl engine and its engine-naming STATUS row (OMN-27588)."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_daily import (
    ContainerDumper,
    DailyReporter,
    ScratchRestorer,
    build_dump_script,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_daily import (
    HandlerWorkLedgerDaily,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    LEDGER_TABLES,
    EnumDailyOutcome,
    ModelDailyOverlay,
    ModelDailyRequest,
)

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_work_ledger_copy_effect"
)
RUN = "20261220T050001Z"
KUBERNETES = {
    "wrapper": "example-kubectl",
    "namespace": "example-ns",
    "workload": "example-db",
}


def _raw() -> dict[str, Any]:
    loaded = yaml.safe_load((NODE_DIR / "overlay.daily.example.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def _kubectl_overlay() -> ModelDailyOverlay:
    raw = _raw()
    raw["container_engine"] = "kubectl"
    raw["kubernetes"] = KUBERNETES
    raw["source"].pop("container")
    return ModelDailyOverlay.model_validate(raw)


def _done(
    argv: list[str], out: str = "", code: int = 0
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, code, out, "boom" if code else "")


def test_a_kubectl_overlay_builds_a_dump_script_with_no_docker_in_it() -> None:
    script = build_dump_script(_kubectl_overlay(), RUN)
    assert "example-kubectl -n example-ns exec" in script
    assert "deploy/example-db" in script
    assert "pg_dump" in script
    assert "docker" not in script
    assert "password" not in script.lower()


def test_a_kubectl_overlay_needs_its_namespace_and_workload() -> None:
    raw = _raw()
    raw["container_engine"] = "kubectl"
    with pytest.raises(ValidationError):
        ModelDailyOverlay.model_validate(raw)


def test_a_docker_overlay_still_needs_its_container() -> None:
    raw = _raw()
    raw["source"].pop("container")
    with pytest.raises(ValidationError):
        ModelDailyOverlay.model_validate(raw)


def test_the_kubectl_restore_drill_runs_through_the_wrapper_and_always_removes_its_pod() -> (
    None
):
    seen: list[str] = []

    def run(argv: Any, env: Any, timeout: int) -> subprocess.CompletedProcess[str]:
        command = argv[-1]
        seen.append(command)
        if "-c " in command and "select" in command:
            return _done(
                argv, "\n".join(f"{n}|5|{n}#z" for n, _o, _k in LEDGER_TABLES) + "\n"
            )
        return _done(argv)

    facts = ScratchRestorer(_kubectl_overlay(), run=run).restore(RUN)
    assert [f.table for f in facts] == [n for n, _o, _k in LEDGER_TABLES]
    assert all("docker" not in command for command in seen)
    assert all("example-kubectl -n example-ns" in command for command in seen)
    assert "delete pod" in seen[-1]


def test_a_docker_overlay_whose_container_is_absent_ends_dump_failed_and_the_row_names_the_engine() -> (
    None
):
    overlay = ModelDailyOverlay.model_validate(_raw())
    dumper = ContainerDumper(overlay)

    def gone(_script: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            [], 1, "", "Error response from daemon: No such container: example-postgres"
        )

    dumper._run_stdin = gone  # type: ignore[method-assign]  # the ssh seam, the one thing a unit test cannot reach
    rows: list[str] = []

    def append(argv: Any, env: Any, timeout: int) -> subprocess.CompletedProcess[str]:
        rows.append(argv[-1])
        return _done(argv)

    class Store:
        def free_bytes(self) -> int:
            return 10**12

    handler = HandlerWorkLedgerDaily(
        source_host=overlay.source.ssh_target,
        store_host=overlay.store.ssh_target,
        dumper=dumper,
        store=Store(),  # type: ignore[arg-type]
        restorer=None,  # type: ignore[arg-type]
        reporter=DailyReporter(overlay, run=append),
        keep=overlay.store.keep,
        min_free_bytes=overlay.store.min_free_bytes,
    )
    result = handler.handle(ModelDailyRequest(run_id=RUN, started_at=datetime.now(UTC)))
    assert result.outcome is EnumDailyOutcome.DUMP_FAILED
    assert "No such container" in result.detail
    assert "engine=docker" in rows[0]
    assert "alert=raised" in rows[0]
