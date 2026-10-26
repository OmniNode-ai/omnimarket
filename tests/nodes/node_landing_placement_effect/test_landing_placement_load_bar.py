"""Placement never reaches a host the table marks ``available: false`` and refuses a host over its load bar whatever its
cap says (OMN-20366, plan item P7). Offline: ssh and ping are replaced by a recorder."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.nodes.node_landing_placement_effect.caller_loader import (
    fixture_spec,
)

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "plugins/omni/skills/merge-drain/scripts"
REMOTE_LANE = ROOT / "plugins/omni/skills/remote-lane/scripts/onex_remote_lane.py"


def _load(name: str, path: Path) -> ModuleType:
    spec = fixture_spec(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rl = _load("onex_remote_lane_load_bar_under_test", REMOTE_LANE)
lp = rl.landing_placement
lf = _load("landing_facts_load_bar_under_test", SCRIPTS / "landing_facts.py")

UNAVAILABLE = "192.0.2.12"
# The shape of repo_private_data's lab_run_hosts.yaml on 2026-10-02: n12 out of the mix, n15 with a declared cap of 28.
TABLE = """\
hosts:
  - name: n13
    target: local
    local: true
  - name: n12
    target: 192.0.2.12
    available: false
    unavailable_reason: "operator: out of the mix"
  - name: n11
    target: 192.0.2.11
  - name: n15
    target: 192.0.2.15
    penalty: 0.1
    cap: 28
  - name: n14
    target: 192.0.2.14
    penalty: 0.25
"""


@pytest.fixture
def table_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    table = tmp_path / "lab_run_hosts.yaml"
    table.write_text(TABLE, encoding="utf-8")
    monkeypatch.delenv("LANDING_POOL_HOSTS", raising=False)
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
    monkeypatch.setenv("LANDING_PLACEMENT_DIR", str(tmp_path / "placement"))
    return table


@pytest.fixture
def trace(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every subprocess the placement starts (a probe over ssh, a ping, the local probe), as one string each."""
    seen: list[str] = []

    def run(argv: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(" ".join(str(a) for a in argv))
        return subprocess.CompletedProcess(argv, 255, "", "unreachable")

    monkeypatch.setattr(subprocess, "run", run)
    return seen


def test_a_controller_tick_pool_read_sends_nothing_to_an_unavailable_host(
    table_env: Path, trace: list[str]
) -> None:
    readings = lf.pool_readings_for()
    assert {r.host.name for r in readings} == {
        "n13",
        "n11",
        "n15",
        "n14",
    }
    assert any("192.0.2.15" in line for line in trace)
    assert any("192.0.2.14" in line for line in trace)
    assert not [line for line in trace if UNAVAILABLE in line], (
        "ssh or ping reached n12"
    )


def test_a_remote_lane_placement_sends_nothing_to_an_unavailable_host(
    table_env: Path, trace: list[str]
) -> None:
    pick, readings = rl.place("claude_sonnet", None, "rl-test", 11)
    assert pick is None
    assert "n12" not in {r.host.name for r in readings}
    assert not [line for line in trace if UNAVAILABLE in line], (
        "ssh or ping reached n12"
    )


def test_pinning_an_unavailable_host_places_nothing_and_probes_nothing_there(
    table_env: Path, trace: list[str]
) -> None:
    pick, readings = rl.place("claude_sonnet", "n12", "rl-test", 12)
    assert pick is None
    assert all(r.host.name != "n12" for r in readings)
    assert not [line for line in trace if UNAVAILABLE in line]


def test_a_landing_pool_hosts_override_honors_available_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        {
            "name": "n12",
            "target": UNAVAILABLE,
            "engines": "live",
            "available": False,
        },
        {"name": "n14", "target": "192.0.2.14", "engines": "live"},
    ]
    monkeypatch.setenv("LANDING_POOL_HOSTS", json.dumps(rows))
    assert [h.name for h in lp.load_pool()] == ["n14"]


def lab(name: str, **over: Any) -> Any:
    host = next(
        h
        for h in lp.load_pool(
            {
                "LANDING_POOL_HOSTS": json.dumps(
                    [
                        {
                            "name": "mac",
                            "local": True,
                            "engines": ["claude_sonnet", "claude_opus"],
                        },
                        {
                            "name": "n14",
                            "target": "198.51.100.14",
                            "engines": ["claude_sonnet", "claude_opus"],
                            "penalty": 0.25,
                        },
                        {
                            "name": "n15",
                            "target": "198.51.100.15",
                            "engines": ["claude_sonnet", "claude_opus"],
                            "penalty": 0.1,
                            "cap": 28,
                        },
                        {
                            "name": "n11",
                            "target": "198.51.100.11",
                            "engines": ["claude_sonnet", "claude_opus"],
                        },
                    ]
                )
            }
        )
        if h.name == name
    )
    return lp.Reading(host=host, **over)


def test_description_round_trip_preserves_admission_refusal() -> None:
    r = lab(
        "n15",
        cores=32,
        load1=59.0,
        busy_cores=5.0,
        mem_avail_gb=40.0,
        swap_used_frac=0.3,
        mem_psi_avg60=6.0,
        cpu_temp_c=92.8,
        dimm_temp_c=71.0,
        placed=3,
    )
    h = r.host
    parsed = lp.Reading.from_description(h, r.describe())
    assert parsed is not None
    assert parsed.admission_refusal == r.admission_refusal


def test_description_round_trip_preserves_healthy_admission() -> None:
    r = lab("n14", cores=32, load1=4.0, mem_avail_gb=40.0, cpu_temp_c=70.0)
    parsed = lp.Reading.from_description(r.host, r.describe())
    assert parsed is not None
    assert parsed.admission_refusal == r.admission_refusal is None
    assert lp.Reading.from_description(r.host, "n14:UNREADABLE(probe failed)") is None


def test_a_host_over_its_load_bar_is_refused_whatever_its_cap_and_busy_sample_say() -> (
    None
):
    """n15 on 2026-10-02 ~12:30 ET: load1 59 on 32 cores, 20 sessions placed, cap 28. The busy sample reads the host
    as nearly idle (iowait), so the slot arithmetic alone admitted more work."""
    n15 = lab("n15", cores=32, load1=59.0, busy_cores=5.0, mem_avail_gb=40.0, placed=20)
    assert n15.cap == 28, "the arithmetic alone would still admit work here"
    assert n15.free_cores > 0, "the arithmetic alone would still admit work here"
    assert n15.load_refusal is not None
    assert "LOAD-OVER-BAR" in n15.load_refusal
    assert n15.admission_refusal == n15.lane_admission_refusal == n15.load_refusal
    assert n15.slots == 0
    assert n15.lane_slots == 0
    assert "ADMISSION-REFUSED(LOAD-OVER-BAR" in n15.describe()


def test_the_bar_leaves_an_iowait_bound_host_that_the_busy_sample_admits() -> None:
    """n15 on 2026-09-30: load 40 on 32 cores (1.25 per core) with the CPU mostly idle is not overload."""
    n15 = lab("n15", cores=32, load1=40.0, busy_cores=6.4, mem_avail_gb=40.0, placed=3)
    assert n15.load_refusal is None
    assert n15.slots > 0


def test_the_launching_host_over_the_load_bar_takes_no_lane() -> None:
    mac = lab("mac", cores=24, load1=40.0, busy_cores=2.0, mem_avail_gb=40.0)
    assert mac.load_refusal is not None
    assert mac.lane_slots == 0


def test_remote_lane_placement_refuses_the_over_loaded_host_and_takes_the_least_loaded(
    table_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loads = {
        "n13": (24, 2.0, None),
        "n11": (12, 0.2, None),
        "n15": (32, 59.0, 5.0),
        "n14": (32, 10.0, None),
    }

    def read(hosts: list[Any], *, placed: Any = None, lane: str = "") -> list[Any]:
        out = []
        for host in hosts:
            cores, load1, busy = loads[host.name]
            logged_in = replace(
                host, engines=frozenset({"claude_sonnet", "claude_opus"})
            )
            out.append(
                lp.Reading(
                    host=logged_in,
                    cores=cores,
                    load1=load1,
                    busy_cores=busy,
                    mem_avail_gb=62.0,
                    placed=20 if host.name == "n15" else 0,
                )
            )
        return out

    pick, readings = rl.place("claude_sonnet", None, "rl-test", 13, read=read)
    assert pick is not None, "the least-loaded lab host with room, not n15 or the Mac"
    assert pick.host.name == "n14", (
        "the least-loaded lab host with room, not n15 or the Mac"
    )
    n15 = next(r for r in readings if r.host.name == "n15")
    assert "LOAD-OVER-BAR" in (n15.lane_admission_refusal or "")
    pinned, _ = rl.place("claude_sonnet", "n15", "rl-test", 14, read=read)
    assert pinned is None, "a pinned over-loaded host is refused too"


def test_codex_placement_refuses_the_over_loaded_host(table_env: Path) -> None:
    ready = {"codex_login": True, "codex_sandbox": "ok", "workdir": "ok"}
    rows = [
        lab(
            "n15",
            cores=32,
            load1=59.0,
            busy_cores=5.0,
            mem_avail_gb=40.0,
            placed=20,
            **ready,
        ),
        lab("n14", cores=32, load1=10.0, mem_avail_gb=62.0, **ready),
    ]
    env = {"ONEX_CODEX_HOSTS": "n14,n15"}

    def node_pick(readings: list[Any]) -> str | None:
        # The placement node's host (OMN-20669): its real handler, through the conftest's ``onex node`` double.
        answer, record = rl.node_decision(
            "placement",
            rl.NODE_PLACEMENT,
            rl.placement_request(rl.CODEX, None, readings, {}, environ=env),
            ("host",),
        )
        assert answer is not None, record
        return answer["host"]

    assert node_pick(rows) == "n14"
    assert node_pick(rows[:1]) is None


def test_ranking_follows_load1_so_an_iowait_bound_host_does_not_outrank_an_idle_one() -> (
    None
):
    busy_looking_idle = lab(
        "n15", cores=32, load1=45.0, busy_cores=3.0, mem_avail_gb=40.0, placed=2
    )
    idle = lab("n14", cores=32, load1=10.0, mem_avail_gb=62.0)
    assert busy_looking_idle.slots > 0, "both pass the bar"
    assert idle.slots > 0, "both pass the bar"
    pick = lp.choose_lane("claude_sonnet", [busy_looking_idle, idle])
    assert pick is not None
    assert pick.host.name == "n14"
    pick = lp.choose("claude_sonnet", [busy_looking_idle, idle])
    assert pick is not None
    assert pick.host.name == "n14"
