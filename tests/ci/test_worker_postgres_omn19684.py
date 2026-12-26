# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19684: the Tests job runs four workers and each has its own Postgres server."""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import TypeGuard

import pytest
import yaml

from omnimarket.models.delegation import wire
from tests.worker_postgres import use_worker_postgres

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
JOB = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))[
    "jobs"
]["test"]


def _steps(prefix: str) -> list[dict[str, object]]:
    return [s for s in JOB["steps"] if str(s.get("name", "")).startswith(prefix)]


def _calls(node: ast.AST, *names: str) -> TypeGuard[ast.Call]:
    if not isinstance(node, ast.Call):
        return False
    called = node.func
    return getattr(called, "id", getattr(called, "attr", None)) in names


def test_both_pytest_steps_run_the_same_workers_and_keep_a_file_together() -> None:
    steps = _steps("Run pytest")
    assert len(steps) == 2
    for step in steps:
        run = str(step["run"])
        assert re.findall(r"-n (\d+) --dist (\w+)", run) == [("4", "loadfile")]


def test_every_worker_has_a_server_and_its_port_is_exported() -> None:
    (step,) = _steps("Resolve Postgres service host")
    named = re.findall(
        r"job\.services\.([\w-]+)\.ports", step["env"]["WORKER_POSTGRES_PORTS"]
    )
    assert named == list(JOB["services"])
    assert len(set(named)) == 4
    assert "INTEGRATION_POSTGRES_WORKER_PORTS=${WORKER_POSTGRES_PORTS}" in step["run"]
    services = list(JOB["services"].values())
    assert all(service == services[0] for service in services)


def test_a_worker_takes_its_own_port() -> None:
    seen = []
    for worker in ("gw0", "gw1"):
        env = {
            "PYTEST_XDIST_WORKER": worker,
            "INTEGRATION_POSTGRES_WORKER_PORTS": "5001 5002",
            "INTEGRATION_POSTGRES_PORT": "5001",
        }
        use_worker_postgres(env)
        seen.append(env["INTEGRATION_POSTGRES_PORT"])
    assert seen == ["5001", "5002"]


@pytest.mark.parametrize(
    "env",
    [
        {"INTEGRATION_POSTGRES_PORT": "5432"},
        {"INTEGRATION_POSTGRES_PORT": "5432", "PYTEST_XDIST_WORKER": "gw3"},
        {
            "INTEGRATION_POSTGRES_PORT": "5432",
            "INTEGRATION_POSTGRES_WORKER_PORTS": "5001 5002",
        },
    ],
    ids=["neither", "no-port-list", "no-worker"],
)
def test_the_port_stays_without_workers_or_without_a_list(env: dict[str, str]) -> None:
    before = dict(env)
    use_worker_postgres(env)
    assert env == before


def test_a_worker_without_a_server_refuses() -> None:
    env = {
        "PYTEST_XDIST_WORKER": "gw2",
        "INTEGRATION_POSTGRES_WORKER_PORTS": "5001 5002",
    }
    with pytest.raises(RuntimeError, match="gw2 has no Postgres server"):
        use_worker_postgres(env)


def test_the_cases_with_a_random_value_have_a_fixed_name() -> None:
    """Each worker collects for itself; a random value in a test's name stops the group."""
    files = (
        "tests/test_delegation_bus_probe.py",
        "tests/test_omn20651_terminal_missing_tenant_real_postgres.py",
        "tests/unit/delegation/test_omn25856_terminal_carries_provider_generation_id.py",
    )
    for name in files:
        tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
        marks = [
            d
            for f in ast.walk(tree)
            if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)
            for d in f.decorator_list
        ]
        random_calls = [
            n for m in marks for n in ast.walk(m) if _calls(n, "uuid4", "uuid1")
        ]
        named = [
            n
            for m in marks
            for p in ast.walk(m)
            if _calls(p, "param") and any(k.arg == "id" for k in p.keywords)
            for n in ast.walk(p)
            if _calls(n, "uuid4", "uuid1")
        ]
        assert random_calls, name
        assert len(named) == len(random_calls), name


def test_the_lane_switch_is_turned_on_by_one_test() -> None:
    """Pairs with the next test: the switch only ever turns on."""
    wire.allow_lane_overlay_files()
    assert wire.lane_overlay_files_allowed()


def test_the_lane_switch_is_off_again_in_the_next_test() -> None:
    assert not wire.lane_overlay_files_allowed()


@pytest.mark.parametrize("step", _steps("Run pytest"), ids=lambda s: str(s["name"]))
def test_the_files_that_read_a_clock_run_first_and_alone(
    step: dict[str, object],
) -> None:
    run = str(step["run"])
    alone, together = run.split('uv run pytest "${together[@]}"')
    assert re.findall(r"-n (\d+)", alone) == ["0"]
    assert re.findall(r"-n (\d+) --dist (\w+)", together) == [("4", "loadfile")]
    assert "--cov-append" in together


def test_the_full_suite_step_splits_its_files_by_who_reads_a_clock(
    tmp_path: Path,
) -> None:
    (step,) = [s for s in _steps("Run pytest") if "full suite" in str(s["name"])]
    split = [
        line.strip()
        for line in str(step["run"]).splitlines()
        if line.strip().startswith(("mapfile -t alone", "mapfile -t together"))
    ]
    assert len(split) == 2
    files = {
        "test_quick.py": "def test_a() -> None: ...\n",
        "test_limit.py": "start = time.perf_counter()\n",
        "test_wait.py": "deadline = time.monotonic() + 1\n",
        "test_meet.py": "barrier = threading.Barrier(4)\n",
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    script = "\n".join(
        [
            f"shard_files=({' '.join(files)})",
            *split,
            'echo "${alone[*]}"',
            'echo "${together[*]}"',
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert done.stdout.splitlines() == [
        "test_limit.py test_wait.py test_meet.py",
        "test_quick.py",
    ]
