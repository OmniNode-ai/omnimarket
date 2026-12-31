# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3: the facts the fill relies on, with a real POSIX leader process (OMN-22848, plan T15).

The leader is the node's entry, run as its own process. The host is this machine (the transport's
local mode, no ssh); the engine is a stub that records its session and process group, started by
the transport under a ``setsid()`` exec shim so the test runs the same on macOS (no ``setsid``
binary) and Linux. The ledger writer is a fixture command that appends to a ledger file and
records which process called it.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lane_place_effect.handlers.handler_lane_place import (
    HandlerLanePlace,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.adapter_host_pool import (
    InMemoryLaneHostPool,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_start import (
    build_real,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start import (
    EnumRemoteLaneStartOutcome,
    ModelRemoteLaneStartResult,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.lane_start_fixtures import (
    PRINCIPAL,
    cells,
    request,
    settings,
    snapshot,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.test_remote_lane_start_observe_real_wiring import (
    SpyHostCommands,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(os.name != "posix", reason="POSIX sessions only"),
]

SETSID_SHIM = [
    sys.executable,
    "-c",
    "import os,sys;os.setsid();os.execvp(sys.argv[1],sys.argv[1:])",
]
WRITER = """
import os, sys
ledger, rows = sys.argv[1], sys.argv[sys.argv.index("--append") + 1]
with open(ledger, "a", encoding="utf-8") as fh:
    fh.write(rows.rstrip("\\n") + "\\n")
with open(ledger + ".writers", "a", encoding="utf-8") as fh:
    fh.write(f"{os.getppid()} {rows.split(' | ')[1]}\\n")
"""
ENGINE = """
import json, os, time
with open(os.environ["LANE_FACTS"], "w", encoding="utf-8") as fh:
    json.dump({"pid": os.getpid(), "sid": os.getsid(0), "pgid": os.getpgid(0)}, fh)
time.sleep(1)
print(json.dumps({"type": "result", "result": "LANE_RESULT outcome=done\\nDELEGATION delegated=0 reason=no-text-or-code"}))
"""


def test_fill_contract_facts(tmp_path: Path) -> None:
    writer = tmp_path / "writer.py"
    writer.write_text(WRITER, encoding="utf-8")
    engine = tmp_path / "engine.py"
    engine.write_text(ENGINE, encoding="utf-8")
    facts = tmp_path / "engine-facts.json"
    ledger = tmp_path / "ledger.md"
    ledger.write_text("# fixture ledger\n", encoding="utf-8")
    host = socket.gethostname().split(".", 1)[0]
    pool = tmp_path / "pool.json"
    pool.write_text(snapshot(name=host, local=True).model_dump_json(), encoding="utf-8")
    overlay = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "overlay.example.yaml").read_text(
            encoding="utf-8"
        )
    )
    overlay["remote_lane_start"] |= {
        "engine_argv": [sys.executable, str(engine), "{lane}"],
        "engine_environment": {"LANE_FACTS": str(facts)},
        "poll_interval_seconds": 0.2,
        "receipt_dir": str(tmp_path / "receipts"),
        "host_run_root": str(tmp_path / "runs"),
        "detach_argv": SETSID_SHIM,
        "ledger_append_argv": [sys.executable, str(writer)],
        "ledger_write_via": "local",
        "ledger_writer_principal": PRINCIPAL,
        # This test proves the fill's facts, not the provisioning (test_remote_lane_start_provisioning does).
        "provisioning": {"steps": []},
    }
    overlay_path = tmp_path / "overlay.yaml"
    overlay_path.write_text(yaml.safe_dump(overlay), encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text("print the host name and stop\n", encoding="utf-8")
    # The leader reads the lab host table at each start (OMN-22847); this one holds the host the pool names, in service.
    table = tmp_path / "lab-hosts.yaml"
    table.write_text(
        yaml.safe_dump({"hosts": [{"name": host, "target": host}]}), encoding="utf-8"
    )

    leader = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_remote_lane_start_orchestrator.runtime_remote_lane_start",
            "--overlay",
            str(overlay_path),
            "--ledger",
            str(ledger),
            "--pool-snapshot",
            str(pool),
            "--lane",
            "floor-alpha-a1",
            "--key",
            "floor:alpha:alpha-t1",
            "--ticket",
            "OMN-22848",
            "--model",
            "sonnet",
            "--brief",
            str(brief),
            "--run-id",
            "rlane-floor-alpha-a1-fact01",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        # The leader resolves overlay roots from the registry and home as well
        # as explicit roots. This fixture declares only its own local host table.
        env={
            "HOME": str(tmp_path),
            "ONEX_LAB_RUN_HOSTS": str(table),
            "PATH": os.defpath,
            "PYTHONPATH": str(Path(__file__).resolve().parents[4]),
            "TMPDIR": str(tmp_path),
        },
    )
    out, err = leader.communicate(timeout=120)
    assert leader.returncode == 0, out + err

    [claim] = [
        r for r in ledger.read_text(encoding="utf-8").splitlines() if " | CLAIM | " in r
    ]
    assert cells(claim)["lane"] == "floor-alpha-a1"
    assert cells(claim)["key"] == "floor:alpha:alpha-t1"
    writers = (tmp_path / "ledger.md.writers").read_text(encoding="utf-8").split()
    assert writers[0::2] == [str(leader.pid)] * (len(writers) // 2), (
        "only the leader appends"
    )
    assert writers[1::2] == ["CLAIM", "TERMINAL"]

    engine_facts = json.loads(facts.read_text(encoding="utf-8"))
    leader_sid, leader_pgid = (
        os.getsid(0),
        os.getpgid(0),
    )  # the leader inherited both from this test
    assert engine_facts["sid"] != leader_sid, "the engine runs in a session of its own"
    assert engine_facts["pgid"] != leader_pgid, (
        "the engine is not in the leader's process group"
    )
    receipt = json.loads(
        (
            tmp_path / "receipts/floor-alpha-a1/rlane-floor-alpha-a1-fact01.json"
        ).read_text()
    )
    assert receipt["final"]
    assert receipt["engine_rc"] == 0
    assert " lane=floor-alpha-a1 host=" in next(
        line for line in out.splitlines() if line.startswith("CLAIM ")
    )  # the script's own CLAIM line


def test_placement_picks_free_place_for_waiting_fill_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fill that cannot place its reserved line keeps it for its own retry."""
    writer = tmp_path / "writer.py"
    writer.write_text(WRITER, encoding="utf-8")
    ledger = tmp_path / "ledger.md"
    ledger.write_text("# fixture ledger\n", encoding="utf-8")
    store = InMemoryFloorStateStore()
    spy = SpyHostCommands()
    output: list[str] = []

    line = request(ledger_path=str(ledger))
    direct = line.model_copy(update={"key": None})

    def start(
        launcher: str, slots: int, *, queued: bool = True
    ) -> ModelRemoteLaneStartResult:
        monkeypatch.setattr(socket, "gethostname", lambda: launcher)
        handler = build_real(
            settings(
                ledger_append_argv=[sys.executable, str(writer)],
                ledger_write_via="local",
                receipt_dir=str(tmp_path / "receipts"),
            ),
            InMemoryLaneHostPool(snapshot(name="worker", slots=slots)),
            places=HandlerLanePlace(),
            places_store=store,
            stop_requested=lambda: False,
            sleep=lambda _s: None,
            echo=output.append,
            host_availability=lambda: {},
            host_runner=spy,
        )
        return handler.handle(line if queued else direct)

    # A one-off request can see a waiting fill but cannot reserve the lane.
    standalone = start("second", 0, queued=False)
    assert standalone.outcome is EnumRemoteLaneStartOutcome.NO_HOST
    full = start("first", 0)
    assert full.outcome is EnumRemoteLaneStartOutcome.NO_HOST
    peer = start("second", 1)
    assert peer.outcome is EnumRemoteLaneStartOutcome.NO_HOST
    direct_peer = start("second", 1, queued=False)
    assert direct_peer.outcome is EnumRemoteLaneStartOutcome.NO_HOST
    assert "lane-waiting: queued by first" in "\n".join(output)
    assert not spy.argvs
    assert " | CLAIM | " not in ledger.read_text(encoding="utf-8")

    owner = start("first", 1)
    assert owner.host == "worker"
    assert spy.argvs
    assert " | CLAIM | " in ledger.read_text(encoding="utf-8")
    waiting = store.load(f"lane-waiting:{line.lane}")
    assert json.loads(waiting.payload or "null") == {}
