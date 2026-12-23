# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled read-only broker permission check (OMN-24005 AC6).

A declared timer runs the development broker grant check read-only, names each missing row and ends failed when a row is
missing or the broker is unread. Exemplar followed: test_readiness_check.py (overlay on tmp roots, FakeRemote broker).
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers import (
    driver_broker_acl as driver,
)
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.handler_broker_acl_reconcile import (
    contract,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from tests.nodes.node_broker_acl_reconcile_effect.test_aggregates_declared_grants import (
    ENV,
    ENV_FILLS,
    FakeRemote,
)

pytestmark = pytest.mark.unit

NODE = "node_broker_acl_reconcile_effect"
RENDER = "node_broker_acl_overlay_render_compute"
UNIT = "broker-acl-check-systemd"
TICK = f"omnimarket.nodes.{NODE}.runtime_broker_acl_check_tick"
LOGIN = "User:check-login"


def _env(tmp_path: Path) -> dict[str, str]:
    scope = contract()["broker_acl_reconcile"]["derive_principals_scope"]
    target = tmp_path / "roots" / scope
    target.mkdir(parents=True, exist_ok=True)
    document = {
        "scope": scope,
        "ticket": "OMN-19998",
        "why": "a test scope",
        "placeholder_values": dict(ENV_FILLS),
        "principals": [{"principal": LOGIN, "role": "a login", "nodes": [RENDER]}],
    }
    (target / "overlay.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    return {**ENV, "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")}


def _tick(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
    remote: Any,
) -> tuple[int, dict[str, Any]]:
    module = importlib.import_module(TICK)
    code = module.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "state")],
        environ=env,
        remote_runner=remote,
    )
    printed = capsys.readouterr().out
    assert len(printed.splitlines()) == 1
    assert (tmp_path / "state" / "last-run.json").read_text(encoding="utf-8") == printed
    return code, json.loads(printed)


class Recording:
    """A broker that remembers every script it was sent."""

    def __init__(self, remote: FakeRemote) -> None:
        self.remote = remote
        self.scripts: list[str] = []

    def __call__(self, target: str, script: str) -> str:
        self.scripts.append(script)
        return self.remote(target, script)


def test_a_declared_timer_runs_the_check() -> None:
    unit = load_units()[UNIT]
    assert unit["module"] == TICK
    assert unit["platform"] == "systemd"
    # The onex- prefix is what the host's unit failure drop-in covers.
    assert unit["label"].startswith("onex-")
    assert unit["schedule"]["start_interval"] > 0
    declared = yaml.safe_load(
        Path(driver.__file__)
        .parents[1]
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    triggers = ModelRuntimeDispatchTriggers.model_validate(declared["runtime_dispatch"])
    assert triggers.host_unit is not None
    assert triggers.host_unit.unit == UNIT
    assert triggers.host_unit.runs_node(load_units(), NODE)
    assert set(unit["environment"]) == {"ONEX_SKILL_OVERLAY_ROOTS"}
    assert "environment_file" not in unit


def test_each_missing_row_is_named_and_the_run_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = Recording(FakeRemote())
    code, line = _tick(tmp_path, capsys, _env(tmp_path), remote)
    assert (code, line["status"]) == (1, "missing")
    assert line["missing"] == len(line["missing_rows"]) > 0
    assert any(row.startswith(f"{LOGIN} ") for row in line["missing_rows"])
    assert remote.remote.live == set()


def test_the_check_only_lists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = Recording(FakeRemote())
    env = {**_env(tmp_path), "ONEX_ACL_RECONCILE_COMMAND": "false"}
    _tick(tmp_path, capsys, env, remote)
    assert remote.scripts
    for script in remote.scripts:
        assert "security acl list" in script
        assert "acl create" not in script
        assert "acl delete" not in script


def test_no_missing_row_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broker = FakeRemote()
    env = _env(tmp_path)
    code, line = _tick(tmp_path, capsys, env, broker)
    # A declared moved write owes rows only once its holders are live, so grant what each run names until none is named.
    for _ in range(3):
        if not line["missing_rows"]:
            break
        broker.live |= {
            driver.AclGrant(*row.split(" ")) for row in line["missing_rows"]
        }
        code, line = _tick(tmp_path, capsys, env, broker)
    assert (code, line["status"], line["missing_rows"]) == (0, "ok", [])


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("remote ACL command failed (exit 1)"),
        driver.BrokerCredentialMissingError("no readable declared secret source"),
        OSError("sh is not there"),
    ],
)
def test_an_unread_broker_fails_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    def broken(target: str, script: str) -> str:
        raise error

    code, line = _tick(tmp_path, capsys, _env(tmp_path), broken)
    assert (code, line["status"]) == (2, "unread")
    assert str(error) in line["error"]


def test_unread_logins_are_never_read_as_nothing_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no principals overlay nothing is derived, so an empty missing list would answer nothing."""
    empty = tmp_path / "no-overlays"
    empty.mkdir()
    env = {**ENV, **ENV_FILLS, "ONEX_SKILL_OVERLAY_ROOTS": str(empty)}
    code, line = _tick(tmp_path, capsys, env, FakeRemote())
    assert (code, line["status"]) == (2, "unread")


def test_the_local_runner_runs_the_script_on_this_host_without_ssh() -> None:
    assert driver.run_local("-unused", "printf '%s' \"$0\"\n", timeout=30) == "sh"
    with pytest.raises(RuntimeError, match="exit 7"):
        driver.run_local("-unused", "exit 7\n", timeout=30)


def test_the_start_check_reads_no_broker() -> None:
    def never(target: str, script: str) -> str:
        raise AssertionError("the probe read the broker")

    assert importlib.import_module(TICK).main(["--probe"], remote_runner=never) == 0
