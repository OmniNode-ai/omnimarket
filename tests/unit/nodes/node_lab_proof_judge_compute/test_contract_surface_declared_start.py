# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28363: the contract-surface command reads what a node's contract declares about who starts it."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_proof_judge_compute import (
    runtime_lab_proof_judge as judge,
)

ROOT = Path(__file__).resolve().parents[4]
NODES = Path("src/omnimarket/nodes")
NODE = "node_planted_effect"
TOPIC = "onex.cmd.omnimarket.planted-start.v1"
CONTRACT = NODES / NODE / "contract.yaml"
REGISTRY = NODES / "node_host_installer_registry_units" / "contract.yaml"
CALLER = Path("scripts/start_planted.sh")
UNITS = {
    "planted-timer": {
        "module": f"omnimarket.nodes.{NODE}.runtime_planted",
        "schedule": "daily",
    },
    "other-timer": {
        "module": f"omnimarket.nodes.{NODE}_other.runtime",
        "schedule": "daily",
    },
}
OWNER = "Platform Team"


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, env=scrub_git_location_env(os.environ))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _contract(**extra: Any) -> dict[str, Any]:
    return {"event_bus": {"subscribe_topics": [TOPIC]}, **extra}


def _dispatch(**keys: Any) -> dict[str, Any]:
    return _contract(runtime_dispatch=keys)


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    _git("init", "-q")
    _write(REGISTRY, yaml.safe_dump({"units": UNITS}))
    _write(CALLER, f"onex run-node {NODE}\n")
    _write(Path("scripts/other.sh"), "onex run-node node_other\n")
    return tmp_path


def _judge(
    contract: Mapping[str, Any],
    capsys: pytest.CaptureFixture[str],
    *flags: str,
) -> tuple[int, str]:
    _write(CONTRACT, yaml.safe_dump(dict(contract)))
    if flags:
        _git("add", "--", str(CONTRACT))
    code = judge.main(["contract-surface", *flags, str(CONTRACT)])
    return code, capsys.readouterr().err


HOLDING = {
    "host_unit": _dispatch(host_unit={"unit": "planted-timer"}),
    "callers": _dispatch(callers=[{"path": str(CALLER)}]),
    "smoke_request": _contract(
        smoke_request={
            "topic": TOPIC,
            "tenant_role": "tester",
            "payload_shape": {"name": "str"},
            "service_principal_ref": "settings:smoke.principal",
        }
    ),
    "schedule": _contract(schedule={"every": "1d"}),
    "on_demand": _dispatch(
        on_demand={"command": f"onex run-node {NODE}", "owner": OWNER}
    ),
}


@pytest.mark.parametrize("kind", sorted(HOLDING))
def test_declared_start_holds(
    kind: str, tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, err = _judge(HOLDING[kind], capsys)
    assert (code, err) == (0, "")


def test_declared_start_holds_in_the_staged_snapshot(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git("add", "--", str(CALLER))
    code, err = _judge(HOLDING["callers"], capsys, "--staged")
    assert (code, err) == (0, "")


def test_declared_start_holds_when_one_of_two_declarations_holds(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    contract = _dispatch(
        host_unit={"unit": "no-such-timer"}, callers=[{"path": str(CALLER)}]
    )
    assert _judge(contract, capsys) == (0, "")


WRONG = {
    "unit_does_not_exist": (
        _dispatch(host_unit={"unit": "no-such-timer"}),
        "host unit no-such-timer",
    ),
    "unit_runs_another_node": (
        _dispatch(host_unit={"unit": "other-timer"}),
        "host unit other-timer",
    ),
    "caller_file_is_missing": (
        _dispatch(callers=[{"path": "scripts/gone.sh"}]),
        "scripts/gone.sh: no such readable file",
    ),
    "caller_does_not_name_the_node": (
        _dispatch(callers=[{"path": "scripts/other.sh"}]),
        f"scripts/other.sh: does not name {NODE}",
    ),
    "caller_is_a_directory": (
        _dispatch(callers=[{"path": "src/omnimarket/nodes"}]),
        "src/omnimarket/nodes: no such readable file",
    ),
    "command_does_not_name_the_node": (
        _dispatch(on_demand={"command": "onex run-node node_other", "owner": OWNER}),
        "on_demand command does not name",
    ),
    "command_names_a_longer_name": (
        _dispatch(on_demand={"command": f"onex run-node {NODE}_v2", "owner": OWNER}),
        "on_demand command does not name",
    ),
    "field_is_invalid": (
        _dispatch(on_demand={"command": f"onex run-node {NODE}"}),
        "invalid field: on_demand.owner",
    ),
}


@pytest.mark.parametrize("case", sorted(WRONG))
def test_declared_start_wrong(
    case: str, tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    contract, reason = WRONG[case]
    code, err = _judge(contract, capsys)
    assert code == 1
    assert f"REFUSED {NODE}" in err
    assert reason in err


@pytest.mark.parametrize("flag", ["--staged", "--changed-since"])
def test_declared_start_wrong_when_the_caller_is_not_in_the_judged_snapshot(
    flag: str, tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A file that is only in the working tree is not read for the index or for HEAD."""
    flags = [flag]
    if flag == "--changed-since":
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        _git(*identity, "commit", "-q", "--allow-empty", "-m", "base")
        _write(CONTRACT, yaml.safe_dump(HOLDING["callers"]))
        _git("add", "--", str(CONTRACT), str(REGISTRY))
        _git(*identity, "commit", "-q", "-m", "node")
        flags = [flag, "HEAD~1"]
        assert judge.main(["contract-surface", *flags]) == 1
        err = capsys.readouterr().err
    else:
        _, err = _judge(HOLDING["callers"], capsys, *flags)
    assert f"{CALLER}: no such readable file" in err


def test_refusal_prints_block_that_passes_once_the_file_holds(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, err = _judge(_contract(), capsys)
    assert code == 1
    assert "runtime_dispatch:" in err
    block = err[err.index("runtime_dispatch:") :]
    assert NODE in block
    pasted = yaml.safe_load(block)
    contract = _contract(**pasted)
    # Pasted as printed, it names no file and earns nothing.
    assert _judge(contract, capsys)[0] == 1
    contract["runtime_dispatch"]["callers"][0]["path"] = str(CALLER)
    assert _judge(contract, capsys) == (0, "")


def test_ci_watch_start_is_declared_and_passes_both_checks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
        HandlerTriggerDeclarationCheck,
    )
    from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
        ModelTriggerCheckRequest,
    )

    path = NODES / "node_ci_watch" / "contract.yaml"
    contract = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    assert "caller_owed" not in contract
    assert "node_ci_watch" in contract["runtime_dispatch"]["on_demand"]["command"]
    monkeypatch.chdir(ROOT)
    assert judge.main(["contract-surface", str(path)]) == 0
    assert capsys.readouterr().err == ""
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(str(path),))
    )
    assert result.findings == ()
