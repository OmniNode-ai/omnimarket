# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily snapshot's kubectl engine and its engine-naming STATUS row (OMN-27588)."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_daily import (
    DailyReporter,
    DsnDumper,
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
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import (
    ProtocolDailyRestorer,
    ProtocolDailyStore,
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
}


def _raw() -> dict[str, Any]:
    loaded = yaml.safe_load((NODE_DIR / "overlay.daily.example.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def _kubectl_overlay() -> ModelDailyOverlay:
    raw = _raw()
    raw["container_engine"] = "kubectl"
    raw["kubernetes"] = KUBERNETES
    return ModelDailyOverlay.model_validate(raw)


def _done(
    argv: list[str], out: str = "", code: int = 0
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, code, out, "boom" if code else "")


def test_a_kubectl_overlay_still_dumps_over_the_network() -> None:
    script = build_dump_script(_kubectl_overlay(), RUN)
    assert "pg_dump" in script
    assert "docker" not in script
    assert "example-kubectl" not in script
    assert "password" not in script.lower()


def test_a_kubectl_overlay_needs_its_namespace() -> None:
    raw = _raw()
    raw["container_engine"] = "kubectl"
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


def test_a_failed_dump_row_names_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    overlay = ModelDailyOverlay.model_validate(_raw())
    login = f"postgresql://u:x@{overlay.source.host}:5432/d"
    dumper = DsnDumper(overlay, login)

    def gone(
        _script: str, _libpq: Mapping[str, str]
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 1, "", "could not connect to server")

    # The process seam: the one thing a unit test cannot reach.
    monkeypatch.setattr(dumper, "_run_stdin", gone)
    rows: list[str] = []

    def append(argv: Any, env: Any, timeout: int) -> subprocess.CompletedProcess[str]:
        rows.append(argv[-1])
        return _done(argv)

    class Store:
        def free_bytes(self) -> int:
            return 10**12

    handler = HandlerWorkLedgerDaily(
        source_host=overlay.source.host,
        store_host=overlay.store.ssh_target,
        dumper=dumper,
        store=cast(ProtocolDailyStore, Store()),
        restorer=cast(ProtocolDailyRestorer, None),
        reporter=DailyReporter(overlay, run=append),
        keep=overlay.store.keep,
        min_free_bytes=overlay.store.min_free_bytes,
    )
    result = handler.handle(ModelDailyRequest(run_id=RUN, started_at=datetime.now(UTC)))
    assert result.outcome is EnumDailyOutcome.DUMP_FAILED
    assert "could not connect" in result.detail
    assert "engine=docker" in rows[0]
    assert "alert=raised" in rows[0]
