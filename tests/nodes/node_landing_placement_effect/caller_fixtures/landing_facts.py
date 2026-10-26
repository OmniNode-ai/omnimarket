# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_landing_placement_effect.handlers import (
    handler_landing_placement as landing_placement,
)

from .capacity import HandlerLandingPoolCapacity, ModelLandingPoolCapacityRequest

OPERATOR_GATED_MAIN = frozenset({"repo-change-control", "repo-deploy"})


def repo_of(short: str) -> str:
    return short.partition("#")[0]


def hold_reasons_of(short: str, live: Any) -> list[str]:
    """Why the controller holds this PR, each one of ``HOLD_ALLOWED`` (RULING 2026-10-16T03:58:15Z): ``draft`` for
    a draft, ``grant`` for a base=main PR in an operator-gated repository. Nothing else holds a PR: no label, no
    ledger HOLD row and no auto-merge disable."""
    out: list[str] = []
    if getattr(live, "draft", False):
        out.append("draft")
    if (
        repo_of(short) in OPERATOR_GATED_MAIN
        and str(getattr(live, "base", "") or "") == "main"
    ):
        out.append("grant")
    return out


def held_reasons(live: Any, *, short: str = "") -> list[str]:
    """Why the controller may not work, arm or merge this PR, or [] (OMN-20249). A landing worker reads this live
    just before its engine starts, so a PR turned draft after the controller's tick still stops it. Only a draft or
    a grant holds a PR (``hold_reasons_of``, RULING 2026-10-16T03:58:15Z): a hold-family label, a do-not-land label
    and an auto-merge disable by hand do not."""
    return hold_reasons_of(short, live)


POOL_BOUNDED = None

GOVERNOR = ((2500, POOL_BOUNDED), (1200, 8), (500, 3))


def quota_cap(remaining: int | None, *, top: int) -> int:
    """The drain's quota governor (top/8/3/0), from the lower of REST core and GraphQL remaining.

    The pool-bounded top tier returns ``top``; an unread quota falls back to 3."""
    if remaining is None:
        return 3
    for floor, cap in GOVERNOR:
        if remaining >= floor:
            return top if cap is POOL_BOUNDED else cap
    return 0


MAX_WORKERS = (
    6  # decision D5: six workers in total, when every worker runs on this host
)

LEASE_SECONDS = 45 * 60  # T5: a lease deadline of 45 minutes

ENGINE_LADDER: tuple[str, ...] = ("claude_sonnet", "claude_opus", "claude_opus")

MECHANICAL_BRIEF_CLASSES: frozenset[str] = frozenset(
    {
        "behind",
        "conflict_mechanical",
        "cascade_red",
        "companion_red",
        "companion_orphan",
    }
)

CODE_BRIEF_CLASSES: frozenset[str] = frozenset(
    {"real_red", "conflict_substantive", "runtime"}
)

CODEX_FIRST_BRIEF_CLASSES: frozenset[str] = (
    MECHANICAL_BRIEF_CLASSES | CODE_BRIEF_CLASSES
)

CODEX_MECHANICAL_ENV = "LANDING_CODEX_MECHANICAL"

CODEX_CODE_ENV = "LANDING_CODEX_CODE"


def codex_first(brief: Mapping[str, Any], env: Mapping[str, str] | None = None) -> bool:
    """Whether this worker's brief goes to the Codex engine first: its class is one whose fix is code in the PR
    (``CODEX_FIRST_BRIEF_CLASSES``) and the node put it on the first rung of ``ENGINE_LADDER`` (a later rung is an escalation after a
    failed attempt, and stays on Claude). ``brief`` is the worker's brief file (the node's brief under ``brief``). A cause brief has
    no such class and never matches."""
    inner = brief.get("brief") if isinstance(brief.get("brief"), Mapping) else brief
    env = os.environ if env is None else env
    if env.get(CODEX_MECHANICAL_ENV, "1").strip() == "0":
        return False
    brief_class = str(inner.get("brief_class") or "")
    if (
        brief_class in CODE_BRIEF_CLASSES
        and env.get(CODEX_CODE_ENV, "1").strip() == "0"
    ):
        return False
    return (
        brief_class in CODEX_FIRST_BRIEF_CLASSES
        and str(inner.get("engine") or "") == ENGINE_LADDER[0]
    )


LOAD_PAUSE_PER_CORE = 2.5

BUSY_WORKER_CAP = 2

LAB_PAUSE_PER_CORE = 4.0


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _path_dirs(env: Mapping[str, str]) -> list[Path]:
    return [Path(p) for p in env.get("PATH", "").split(os.pathsep) if p]


def _executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _first_executable(name: str, env: Mapping[str, str]) -> Path | None:
    for directory in _path_dirs(env):
        cand = directory / name
        if _executable(cand):
            return cand
    home = env.get("HOME")
    if home:
        cand = Path(home) / ".local" / "bin" / name
        if _executable(cand):
            return cand
    return None


def _uv_argv(env: Mapping[str, str]) -> str | None:
    uv = _first_executable("uv", env)
    if uv is not None:
        return str(uv)
    cand = Path("/opt/homebrew/bin/uv")
    if _executable(cand):
        return str(cand)
    return None


def lab_run_argv(env: Mapping[str, str] | None = None) -> list[str] | None:
    """Resolve the least-loaded-host runner argv, or None when workers must run locally."""
    env = _env(env)
    if "LANDING_LAB_RUN_CMD" in env:
        raw = env["LANDING_LAB_RUN_CMD"]
        if not raw.strip():
            return None
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, list) and all(isinstance(x, str) and x for x in parsed):
            return list(parsed)
        return None

    runner = _first_executable("fixture-lab-run", env)
    if runner is not None:
        return [str(runner)]

    clone: Path | None = None
    if env.get("OMNIBASE_INTERNAL_PATH"):
        clone = Path(env["OMNIBASE_INTERNAL_PATH"])
    elif env.get("ONEX_REGISTRY_ROOT"):
        clone = Path(env["ONEX_REGISTRY_ROOT"]).parent / "repo_private_data"
    if clone is None:
        return None

    lab_run = clone / "src" / "repo_private_data" / "lab_run.py"
    uv = _uv_argv(env)
    if lab_run.is_file() and uv is not None:
        return [uv, "run", "--project", str(clone), "fixture-lab-run"]
    return None


def host_cpus(env: Mapping[str, str] | None = None) -> int:
    """``LANDING_CPUS`` when a test sets it, else this host's core count."""
    env = _env(env)
    try:
        n = int(env.get("LANDING_CPUS", ""))
    except ValueError:
        n = 0
    if n > 0:
        return n
    return os.cpu_count() or 1


def host_load1(env: Mapping[str, str] | None = None) -> float:
    """This host's one-minute load, or ``LANDING_LOAD1`` when a test sets it (the controller reads the same)."""
    override = _env(env).get("LANDING_LOAD1")
    return float(override) if override is not None else float(os.getloadavg()[0])


POOL_LOAD_PAUSE = 1_000_000.0


def pool_readings_for(env: Mapping[str, str] | None = None) -> list[Any]:
    """Probe the worker pool, or return [] when no pool is configured (``LANDING_POOL_HOSTS=[]``).

    A caller that passes an explicit ``env`` without ``LANDING_POOL_HOSTS`` gets no pool: tests that
    pin the load and the core count never reach a real host."""
    if env is not None and "LANDING_POOL_HOSTS" not in env:
        return []
    lp = _placement_module()
    hosts = lp.load_pool(env)
    if not hosts:
        return []
    pdir = lp.placement_dir(env)
    readings = lp.read_pool(
        hosts,
        placed=lp.placed_counts(pdir),
        fresh=lp.fresh_counts(pdir),
        limited=lp.reprobe_limited(pdir, hosts),
        auth_expired=lp.auth_expired_hosts(pdir),
        link_history=pdir / lp.LINK_HISTORY_FILE,
    )
    lp.record_parity(
        pdir, readings
    )  # the latest parity record of each host, for queue-status (OMN-20266)
    return readings


def pool_capacity(
    readings: list[Any],
    *,
    codex_allowed: frozenset[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, int]:
    """Placed, free and bound over every host a landing worker can run on, Codex-only lab hosts included (OMN-19998):
    ``node_landing_pool_capacity_compute``. ``codex_allowed`` None takes each host's table ``codex`` column."""
    routing = _env(env).get(CODEX_MECHANICAL_ENV, "1").strip() != "0"
    return (
        HandlerLandingPoolCapacity()
        .handle(
            ModelLandingPoolCapacityRequest(tuple(readings), codex_allowed, routing)
        )
        .as_dict()
    )


def policy_for(
    remaining: int | None,
    *,
    load1: float | None = None,
    cpus: int | None = None,
    env: Mapping[str, str] | None = None,
    pool: list[Any] | None = None,
    codex_allowed: frozenset[str] | None = None,
) -> dict[str, Any]:
    """The node's policy for this tick: D5's six workers, capped by the quota governor and, while load1
    is above the core count, by ``BUSY_WORKER_CAP``. Dispatch pauses above ``LOAD_PAUSE_PER_CORE`` x
    cores, or above ``LAB_PAUSE_PER_CORE`` x cores when a lab runner resolves and workers run their
    tests on the lab. With a worker pool (``pool``, or read live when ``LANDING_POOL_HOSTS`` resolves),
    the cap is the pool's placed workers plus its free slots, bounded by ``pool_capacity`` and the quota
    governor, and this host's load does not pause anything. The keys are exactly the node's policy fields (its model forbids extras)."""
    readings = pool_readings_for(env) if pool is None else pool
    if readings:
        # The pause is the pool's capacity: running placed workers plus the slots every host with an
        # engine login still has. Zero free slots anywhere pauses the dispatch.
        cap = pool_capacity(readings, codex_allowed=codex_allowed, env=env)
        return {
            "max_workers": min(
                quota_cap(remaining, top=cap["bound"]), cap["placed"] + cap["free"]
            ),
            "load_pause_threshold": POOL_LOAD_PAUSE,
            "lease_seconds": LEASE_SECONDS,
            "engine_ladder": list(ENGINE_LADDER),
        }
    cores = cpus or host_cpus(env)
    load = host_load1(env) if load1 is None else load1
    workers = min(MAX_WORKERS, quota_cap(remaining, top=MAX_WORKERS))
    if load > cores:
        workers = min(workers, BUSY_WORKER_CAP)
    per_core = (
        LAB_PAUSE_PER_CORE if lab_run_argv(env) is not None else LOAD_PAUSE_PER_CORE
    )
    return {
        "max_workers": workers,
        "load_pause_threshold": per_core * cores,
        "lease_seconds": LEASE_SECONDS,
        "engine_ladder": list(ENGINE_LADDER),
    }


def _placement_module():
    return landing_placement
