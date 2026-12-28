# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The controller tick's GitHub read routing (OMN-28211).

When the node's contract or its settings-store overlay turns it on, the tick's ``PATH`` starts with the read-routing shim's directory and the two
routing variables are set; the shim itself keeps writes and admin-only reads on the login. Off, or with no shim or no
token command on the host, the tick's environment is what the installer declared.
"""

from __future__ import annotations

import io
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_landing_temporal_workflow.handlers.step_runner import (
    run_step_process,
)
from omnimarket.nodes.node_landing_temporal_workflow.runtime_landing_temporal import (
    NODE,
    build_controller_plan,
    cmd_controller_tick,
    contract_config,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    build,
)

pytestmark = pytest.mark.unit

FAKE_CONTROLLER = """
import json, os, sys
from pathlib import Path
names = ("PATH", "ONEX_GH_READ_ROUTING", "GH_READ_TOKEN_CMD")
Path(os.environ["FAKE_SEEN"]).write_text(json.dumps({n: os.environ.get(n) for n in names}), encoding="utf-8")
"""

FAKE_BEFORE = """
import os
from pathlib import Path
Path(os.environ["FAKE_BEFORE_SEEN"]).write_text(os.environ["PATH"], encoding="utf-8")
"""

BASE_PATH = os.pathsep.join(["/usr/bin", "/bin"])


STORE_RELPATH = ".local/state/onex/overlay-store"


def store_setting(root: Path, document: dict[str, JsonValue]) -> None:
    """This host's snapshot of the store holding ``document``, as the overlay store reader writes it."""
    now = datetime.now(UTC)
    FileOverlaySnapshot(root).write(
        ModelOverlayStoreRecord(
            overlay_id=NODE,
            digest=document_digest(document),
            document=document,
            source_ref=f"{NODE}@test",
            loaded_by="test",
            loaded_at=now,
        ),
        written_at=now,
    )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    routing: dict[str, Any] | None,
    tick_env: dict[str, str] | None = None,
    install_shim: bool = True,
    setting: dict[str, JsonValue] | None = None,
) -> dict[str, Any]:
    """One controller tick through the step's own command, answering what the fake controller saw."""
    shim_dir = tmp_path / "home" / "lane-bin"
    shim_dir.mkdir(parents=True)
    if install_shim:
        shim = shim_dir / "gh"
        shim.write_text("#!/bin/sh\n", encoding="utf-8")
        shim.chmod(0o755)
    controller = tmp_path / "landing_controller.py"
    controller.write_text(FAKE_CONTROLLER, encoding="utf-8")
    before = tmp_path / "before.py"
    before.write_text(FAKE_BEFORE, encoding="utf-8")
    command = {
        "argv": [sys.executable, str(controller)],
        "env": {
            "PATH": BASE_PATH,
            "HOME": str(tmp_path / "home"),
            "FAKE_SEEN": str(tmp_path / "seen.json"),
            "FAKE_BEFORE_SEEN": str(tmp_path / "before.txt"),
            **(tick_env or {}),
        },
        "cwd": str(tmp_path),
        "state_dir": str(tmp_path / "state"),
        "before": [[sys.executable, str(before)]],
    }
    path = tmp_path / "tick_command.json"
    path.write_text(json.dumps(command), encoding="utf-8")
    cfg = contract_config()
    if routing is not None:
        cfg["controller_tick"]["read_routing"] = routing
    step = {"step": "decide", "step_key": "k", "workflow_id": "p", "run_id": "r"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(step)))
    environ = {
        "ONEX_LANDING_CONTROLLER_TICK_COMMAND": str(path),
        "ONEX_LANDING_PASS_STEP_STATE_DIR": str(tmp_path / "steps"),
        "HOME": str(tmp_path / "home"),
    }
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if setting is not None:
        store_setting(tmp_path / "home" / STORE_RELPATH, setting)
    assert cmd_controller_tick(cfg, environ) == 0
    seen: dict[str, Any] = json.loads((tmp_path / "seen.json").read_text("utf-8"))
    seen["before_path"] = (tmp_path / "before.txt").read_text("utf-8")
    seen["shim_dir"] = str(shim_dir)
    return seen


ON = {"enabled": True, "shim_file": "lane-bin/gh"}
TOKEN = {"GH_READ_TOKEN_CMD": "reader-token-command"}


def test_contract_on_puts_the_shim_first_and_sets_both_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _run(tmp_path, monkeypatch, routing=ON, tick_env=TOKEN)

    assert seen["PATH"] == os.pathsep.join([seen["shim_dir"], BASE_PATH])
    assert seen["ONEX_GH_READ_ROUTING"] == "1"
    assert seen["GH_READ_TOKEN_CMD"] == "reader-token-command"
    # the steps before the tick (the watcher mirror copy) are not GitHub readers and stay as installed
    assert seen["before_path"] == BASE_PATH


def test_the_token_command_can_come_from_the_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _run(
        tmp_path, monkeypatch, routing={**ON, "token_command": "declared-command"}
    )

    assert seen["GH_READ_TOKEN_CMD"] == "declared-command"
    assert seen["ONEX_GH_READ_ROUTING"] == "1"


def test_the_shipped_contract_leaves_routing_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _run(tmp_path, monkeypatch, routing=None, tick_env=TOKEN)

    assert seen["PATH"] == BASE_PATH
    assert seen["ONEX_GH_READ_ROUTING"] is None


@pytest.mark.parametrize(
    ("tick_env", "install_shim"),
    [
        ({}, True),
        (TOKEN, False),
        ({**TOKEN, "ONEX_GH_READ_ROUTING": "0"}, True),
    ],
    ids=["no-token-command", "no-shim-on-host", "host-turns-it-off"],
)
def test_contract_on_stays_off_when_the_host_cannot_or_will_not_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tick_env: dict[str, str],
    install_shim: bool,
) -> None:
    seen = _run(
        tmp_path,
        monkeypatch,
        routing=ON,
        tick_env=tick_env,
        install_shim=install_shim,
    )

    assert seen["PATH"] == BASE_PATH
    assert seen["ONEX_GH_READ_ROUTING"] == tick_env.get("ONEX_GH_READ_ROUTING")


SHIPPED = {
    "enabled": False,
    "store_snapshot_root": f"~/{STORE_RELPATH}",
    "shim_file": "lane-bin/gh",
    "token_command": "",
}


def test_the_store_setting_turns_routing_on_over_the_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _run(
        tmp_path,
        monkeypatch,
        routing=SHIPPED,
        setting={"read_routing": {"enabled": True, "token_command": "stored-command"}},
    )

    assert seen["PATH"] == os.pathsep.join([seen["shim_dir"], BASE_PATH])
    assert seen["GH_READ_TOKEN_CMD"] == "stored-command"


@pytest.mark.parametrize(
    "setting",
    [{"read_routing": {"enabled": False}}, {"read_routing": {"enable": True}}],
    ids=["turned-off", "unknown-key"],
)
def test_the_store_setting_turns_routing_off_and_a_broken_one_never_stops_the_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: dict[str, JsonValue]
) -> None:
    seen = _run(
        tmp_path,
        monkeypatch,
        routing={**SHIPPED, "enabled": True},
        tick_env=TOKEN,
        setting=setting,
    )

    assert seen["PATH"] == BASE_PATH
    assert seen["ONEX_GH_READ_ROUTING"] is None


async def test_the_setting_is_settable_and_a_first_set_creates_the_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": NODE,
                "key": "read_routing.enabled",
                "value": True,
                "actor": ACTOR,
            }
        )
    )

    ((_, raw),) = bus.on(result.loaded_topic)
    assert json.loads(raw)["document"]["read_routing"]["enabled"] is True


async def test_a_stored_controller_plan_runs_the_step_with_the_serving_interpreter() -> (
    None
):
    """The schedule kept the interpreter of the checkout that created it, so a merged tick step never ran (OMN-28211)."""
    plan = build_controller_plan(contract_config())

    assert plan.steps.decide[0] == "{python}"
    result = await run_step_process(
        (plan.steps.decide[0], "-c", "import sys; print(sys.executable)"),
        "",
        step_name="decide",
        step_key="k",
        attempt=1,
        base_env=dict(os.environ),
    )
    assert result.output == sys.executable
