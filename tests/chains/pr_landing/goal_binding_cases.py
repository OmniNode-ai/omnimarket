# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three replay cases of the landing goal binding (OMN-28612).

A case runs phases of ``goal_binding_replay`` in separate processes over a
private PostgreSQL server, each under a named source tree. A case answers the
list of things that did not hold; an empty list is a pass. A missing input (no
server tools, a process that imported another tree) raises ``NotJudgedError``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg

from tests.chains.pr_landing.goal_binding_replay import TABLE_DDL
from tests.chains.pr_landing.goal_binding_verdict import binding_differences

REPO_ROOT = Path(__file__).resolve().parents[3]
_REPLAY_MODULE = "tests.chains.pr_landing.goal_binding_replay"
_COMMAND = "ModelPrLandingGithubRequest"
# What the requirement says the winning arm dispatch of the scenario must name.
_SUBJECT = {
    "repository": "OmniNode-ai/omnimarket",
    "pr_number": 4242,
    "head_sha": "1" * 40,
}


@dataclass(frozen=True)
class _History:
    """A recorded history: what was fed, and each step before and after a restart."""

    messages: list[dict[str, Any]]
    settle: dict[str, Any]
    written: list[dict[str, Any]]
    restarted: list[dict[str, Any]]
    row_refusals: list[str]


class NotJudgedError(RuntimeError):
    """An input the case needs is missing, so there is no verdict."""


def _server_tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for pattern in ("usr/lib/postgresql/*/bin", "opt/homebrew/opt/postgresql@*/bin"):
        for candidate in sorted(Path("/").glob(pattern), reverse=True):
            if (candidate / name).exists():
                return str(candidate / name)
    msg = f"not judged: no PostgreSQL server tool {name}"
    raise NotJudgedError(msg)


class Cluster:
    """A private server on the loopback address, and one phase process per tree."""

    def __init__(self, port: int, log_dir: Path) -> None:
        self._base = f"postgresql://postgres@127.0.0.1:{port}"
        self._log_dir = log_dir
        self._phases: dict[Path, subprocess.Popen[str]] = {}

    def run_phase(self, tree: Path, phase: Mapping[str, Any]) -> dict[str, Any]:
        """One phase in a fresh process that imports ``omnimarket`` from ``tree``."""
        process = self._phases.get(tree)
        if process is None:
            process = self._phases[tree] = _phase_process(tree, self._log_dir)
        assert process.stdin is not None
        assert process.stdout is not None
        process.stdin.write(json.dumps(phase) + "\n")
        process.stdin.flush()
        for line in process.stdout:
            if line.startswith("PHASE-RESULT "):
                return _answer(tree, line)
            if line.startswith("PHASE-FAILED "):
                break
        errors = (self._log_dir / f"phase-{id(tree)}.err").read_text(encoding="utf-8")
        msg = f"the phase under {tree} did not answer: {errors[-2000:]}"
        raise RuntimeError(msg)

    def close(self) -> None:
        for process in self._phases.values():
            assert process.stdin is not None
            process.stdin.close()
            process.wait(timeout=60)

    def database(self, rows: Mapping[str, Any] | None = None) -> str:
        """A new database holding the landing table, and the given row if any."""
        name = f"replay_{uuid4().hex}"
        asyncio.run(self._create(name, rows))
        return f"{self._base}/{name}"

    async def _create(self, name: str, row: Mapping[str, Any] | None) -> None:
        admin = await asyncpg.connect(f"{self._base}/postgres")
        await admin.execute(f"CREATE DATABASE {name}")
        await admin.close()
        connection = await asyncpg.connect(f"{self._base}/{name}")
        await connection.execute(TABLE_DDL)
        if row is not None:
            payload = row["payload"]
            await connection.execute(
                "INSERT INTO public.pr_landing_workflow_state (landing_key, "
                "tenant_id, state, in_flight, payload, version, pending_emissions) "
                "VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7::jsonb)",
                payload["landing_key"],
                payload["tenant_id"],
                payload["state"],
                row["in_flight"],
                json.dumps(payload),
                row["version"],
                json.dumps(row["pending"]) if row["pending"] else None,
            )
        await connection.close()


@contextmanager
def cluster(root: Path) -> Iterator[Cluster]:
    initdb, pg_ctl = _server_tool("initdb"), _server_tool("pg_ctl")
    data = root / "data"
    env = {"PATH": os.environ.get("PATH", ""), "LANG": "C", "LC_ALL": "C"}
    subprocess.run(
        [initdb, "-D", str(data), "-U", "postgres", "--auth=trust", "--no-sync"],
        check=True,
        capture_output=True,
        env=env,
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    options = (
        f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories=''"
        " -c fsync=off"
    )
    subprocess.run(
        [
            pg_ctl,
            "-D",
            str(data),
            "-w",
            "-o",
            options,
            "-l",
            str(root / "log"),
            "start",
        ],
        check=True,
        capture_output=True,
        env=env,
    )
    server = Cluster(port, root)
    try:
        yield server
    finally:
        server.close()
        subprocess.run(
            [pg_ctl, "-D", str(data), "-m", "immediate", "stop"],
            check=True,
            capture_output=True,
            env=env,
        )


def _phase_process(tree: Path, log_dir: Path) -> subprocess.Popen[str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("ONEX_SETTINGS_STORE_URL", "ONEX_SKILL_OVERLAY_ROOTS")
    }
    env["PYTHONPATH"] = os.pathsep.join((str(tree), str(REPO_ROOT)))
    with (log_dir / f"phase-{id(tree)}.err").open("w", encoding="utf-8") as errors:
        return subprocess.Popen(
            [sys.executable, "-m", _REPLAY_MODULE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
            cwd=REPO_ROOT,
            env=env,
        )


def _answer(tree: Path, line: str) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(line.removeprefix("PHASE-RESULT "))
    expected = (tree / "omnimarket").resolve()
    if Path(result["tree"]) != expected:
        msg = f"not judged: the phase imported {result['tree']}, not {expected}"
        raise NotJudgedError(msg)
    return result


def record(tree: Path, server: Cluster, setting: str) -> dict[str, Any]:
    """Write a history under ``tree``, then restart and redeliver the lost arm."""
    dsn = server.database()
    written = server.run_phase(tree, {"dsn": dsn, "setting": setting, "deliver": None})
    restarted = server.run_phase(
        tree,
        {
            "dsn": dsn,
            "setting": setting,
            "deliver": [written["messages"][-1]],
            "then_settle": True,
        },
    )
    return asdict(
        _History(
            messages=written["messages"],
            settle=restarted["messages"][-1],
            written=written["steps"],
            restarted=restarted["steps"],
            row_refusals=written["row_refusals"] + restarted["row_refusals"],
        )
    )


def replay(
    tree: Path, server: Cluster, history: Mapping[str, Any], setting: str
) -> dict[str, Any]:
    """Feed a recorded history into an empty table under ``tree``."""
    arm = history["messages"][-1]
    return server.run_phase(
        tree,
        {
            "dsn": server.database(),
            "setting": setting,
            "deliver": [*history["messages"], arm, history["settle"]],
            "lose_clearing": arm["envelope_id"],
        },
    )


def resume(
    tree: Path, server: Cluster, history: Mapping[str, Any], setting: str
) -> dict[str, Any]:
    """Load the row a history left mid-dispatch, then restart over it."""
    return server.run_phase(
        tree,
        {
            "dsn": server.database(history["written"][-1]["row"]),
            "setting": setting,
            "deliver": [history["messages"][-1], history["settle"]],
        },
    )


def _refusals(name: str, steps: list[dict[str, Any]], rows: list[str]) -> list[str]:
    found = [f"{name} refused: {s['refused']}" for s in steps if s["refused"]]
    return found + [f"{name} row refused: {text}" for text in rows]


def _compare(
    name: str, expected: list[dict[str, Any]], read: list[dict[str, Any]]
) -> list[str]:
    if len(expected) != len(read):
        return [f"{name}: {len(read)} steps, expected {len(expected)}"]
    found: list[str] = []
    for index, (want, got) in enumerate(zip(expected, read, strict=True)):
        for part in ("row", "published"):
            if want[part] != got[part]:
                found.append(f"{name}: step {index} {part} differs")
    return found


def _arm_command(step: Mapping[str, Any]) -> dict[str, Any] | None:
    """The arm command of a step: still pending in the row, or published."""
    commands = [e["payload"] for e in step["published"]] + [
        e["payload"]
        for e in (step["row"]["pending"] or [])
        if e["class_name"] == _COMMAND
    ]
    for command in commands:
        if command.get("operation") == "arm_auto_merge":
            return dict(command)
    return None


def _agreement(
    name: str, step: Mapping[str, Any], *, bound: bool
) -> tuple[list[str], dict[str, Any] | None]:
    command = _arm_command(step)
    if command is None:
        return [f"{name}: no arm command"], None
    flight = step["row"]["payload"].get("effect_in_flight")
    found = binding_differences(command, flight, bound)
    return [f"{name}: {text}" for text in found], command


def mentions_binding(value: object) -> bool:
    if isinstance(value, dict):
        return "goal_binding" in value or any(map(mentions_binding, value.values()))
    if isinstance(value, list):
        return any(map(mentions_binding, value))
    return False


def case_before(
    head: Path, server: Cluster, before: Mapping[str, Any], *, same_rows: bool
) -> list[str]:
    """(a) The head reads and replays what the version before wrote: unbound.

    ``same_rows`` also holds the head to the old rows and commands byte for
    byte. It is true for the run beside the version before, and false for a
    stored recording, which later changes of the lander may still read.
    """
    found: list[str] = []
    for setting in ("unset", "on"):
        read = resume(head, server, before, setting)
        name = f"head, setting {setting}, over old rows"
        found += _refusals(name, read["steps"], read["row_refusals"])
        first = read["steps"][0]
        if first["row"] is None:
            return [*found, f"{name}: no row"]
        found += _agreement(name, first, bound=False)[0]
        if same_rows:
            found += _compare(name, before["restarted"], read["steps"])
        if read["steps"][-1]["row"]["payload"].get("effect_in_flight") is not None:
            found.append(f"{name}: the late answer did not clear the flight")
    again = replay(head, server, before, "unset")
    found += _refusals(
        "head replay of the old history", again["steps"], again["row_refusals"]
    )
    if same_rows:
        found += _compare(
            "head replay of the old history",
            [*before["written"], *before["restarted"]],
            again["steps"],
        )
    return found


def case_bound(head: Path, server: Cluster) -> list[str]:
    """(b) Written with the setting on, replayed after a restart: one binding."""
    history = record(head, server, "on")
    found = _refusals(
        "head, setting on",
        [*history["written"], *history["restarted"]],
        history["row_refusals"],
    )
    lost = history["written"][-1]
    if not lost["lost_clearing"] or lost["row"] is None:
        return [*found, "the arm's clearing step was not lost"]
    differences, sent = _agreement("committed", lost, bound=True)
    found += differences
    if sent is None or not history["restarted"]:
        return found
    differences, published = _agreement(
        "after restart", history["restarted"][0], bound=True
    )
    found += differences
    binding = sent.get("goal_binding") or {}
    wanted = {**_SUBJECT, "generation": lost["row"]["payload"]["dispatches"]}
    found += [
        f"binding {key} is {binding.get(key)!r}, expected {value!r}"
        for key, value in wanted.items()
        if binding.get(key) != value
    ]
    if published is not None and (published.get("goal_binding") or {}) != binding:
        found.append("the binding changed across the restart")
    again = replay(head, server, history, "on")
    found += _refusals(
        "head replay of its own history", again["steps"], again["row_refusals"]
    )
    found += _compare(
        "head replay of its own history",
        [*history["written"], *history["restarted"]],
        again["steps"],
    )
    return found


def case_never_on(head: Path, reader: Path, server: Cluster) -> list[str]:
    """(c) Written with the setting never on, read by the version before."""
    found: list[str] = []
    for setting in ("unset", "off"):
        history = record(head, server, setting)
        steps = [*history["written"], *history["restarted"]]
        name = f"head, setting {setting}"
        found += _refusals(name, steps, history["row_refusals"])
        if mentions_binding(steps):
            found.append(f"{name}: a row or command carries the field goal_binding")
        read = resume(reader, server, history, "unset")
        found += _refusals("reader over head rows", read["steps"], read["row_refusals"])
        found += _compare("reader over head rows", history["restarted"], read["steps"])
        again = replay(reader, server, history, "unset")
        found += _refusals("reader replay", again["steps"], again["row_refusals"])
        found += _compare("reader replay", steps, again["steps"])
    return found
