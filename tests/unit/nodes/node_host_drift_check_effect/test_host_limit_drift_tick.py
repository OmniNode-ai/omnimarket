# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled caller of the host limit check: a merged runner pool limit a host does not run reads as drift (OMN-28045)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.handler_host_shell import HandlerHostShell
from omnimarket.models.model_host_profile import EnumDriftKind
from omnimarket.nodes.node_host_drift_check_effect import (
    runtime_host_limit_drift_tick as tick,
)
from omnimarket.nodes.node_host_drift_check_effect.handlers.handler_host_drift_check import (
    HandlerHostDriftCheck,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

pytestmark = pytest.mark.unit

NODE = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_host_drift_check_effect"
)
GIB = 1024**3
POOL = [{"unit": "pool.slice", "declared_path": "$OMNI_HOME/p.slice"}]


def environ(tmp_path: Path, hosts: dict[str, object]) -> dict[str, str]:
    overlay = tmp_path / "cfg" / "node_host_drift_check_effect"
    overlay.mkdir(parents=True)
    (overlay / "overlay.yaml").write_text(
        yaml.safe_dump({"hosts": hosts}), encoding="utf-8"
    )
    return {
        "ONEX_SKILL_OVERLAY_ROOTS": str(overlay.parent),
        tick.host_env(): "pool-host",
    }


def run(
    tmp_path: Path, env: dict[str, str], host_output: str = ""
) -> tuple[int, list[str]]:
    state = tmp_path / "state"
    check = HandlerHostDriftCheck(HandlerHostShell(lambda _p, _s: host_output))
    argv = ["--omni-home", str(tmp_path), "--state-dir", str(state)]
    code = tick.main(check, argv, env)
    return code, json.loads((state / "last-run.json").read_text("utf-8"))["lines"]


@pytest.mark.parametrize(("live_gib", "verdict"), [(20, "DRIFTED"), (36, "IN_SYNC")])
def test_merged_limit_no_one_installed_reads_as_drift_in_one_pass(
    tmp_path: Path, live_gib: int, verdict: str
) -> None:
    output = (
        "D\tpool.slice\tMemoryHigh=36G\n"
        f"M\tpool.slice\tMemoryHigh={live_gib * GIB}\n"
        # A clone and a unit nothing here declares are not this pass's findings.
        "G\tsome-clone\nU\tonex-some.timer\n"
    )

    code, lines = run(tmp_path, environ(tmp_path, {"pool-host": POOL}), output)

    assert code == 0
    assert lines[-1] == f"VERDICT pool-host: {verdict} limit_units=1"
    assert len(lines) == (2 if verdict == "DRIFTED" else 1)
    if verdict == "DRIFTED":
        assert EnumDriftKind.UNIT_LIMIT_DIFFERS.value in lines[0]


def test_an_unread_limit_is_never_in_sync(tmp_path: Path) -> None:
    output = "E\tpool.slice declared limits unreadable\n"

    code, lines = run(tmp_path, environ(tmp_path, {"pool-host": POOL}), output)

    assert code == tick.EXIT_UNREAD
    assert lines[-1] == "VERDICT pool-host: UNREAD limit_units=1"


def test_a_host_with_no_declaration_is_refused(tmp_path: Path) -> None:
    code, lines = run(tmp_path, environ(tmp_path, {"another-host": []}))

    assert code == tick.EXIT_UNREAD
    assert lines == ["REFUSED pool-host: no limit unit declaration"]


def test_the_check_node_names_the_unit_that_runs_it() -> None:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text("utf-8"))
    unit = load_units()[contract["runtime_dispatch"]["host_unit"]["unit"]]

    assert unit["module"] == tick.__name__
    assert unit["environment"][tick.host_env()] == "{host_name}"
    assert unit["schedule"]["start_interval"] <= 900
