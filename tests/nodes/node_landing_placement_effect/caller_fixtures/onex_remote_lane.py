# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import fcntl
import math
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_landing_placement_effect.handlers import (
    handler_landing_placement as landing_placement,
)
from omnimarket.nodes.node_lane_placement_recovery_effect import (
    NodeLanePlacementRecoveryEffect,
)

from . import codex_placement

_placement = NodeLanePlacementRecoveryEffect({})

node_run = subprocess.run


CODEX = "codex"


@dataclass(frozen=True)
class PluginSource:
    plugin: str  # name@marketplace
    slug: str  # owner/repo on GitHub
    sha: str
    subdir: str  # the plugin's directory inside the repo ("." for the repo root)
    dirty: bool  # the launching host's copy carries uncommitted changes, which are not shipped
    # The marketplace commit this source replaced with the merged one (OMN-17427); empty when the marketplace commit ships.
    behind: str = ""

    @property
    def url(self) -> str:
        return f"https://github.com/{self.slug}.git"

    @property
    def cache_name(self) -> str:
        """The bare repository name under ``$HOME/lab-run/repos`` (shared with fixture-lab-run)."""
        owner, repo = self.slug.split("/", 1)
        return repo if owner == "OmniNode-ai" else f"{owner}-{repo}"


def hook_trees(sources: Sequence[PluginSource]) -> tuple[str, ...]:
    """The shipped plugin trees, relative to the host's ``$HOME``, whose hooks a lane's Claude loads with ``--plugin-dir``."""
    return tuple(
        os.path.normpath(f"lab-run/plugins/{s.cache_name}-{s.sha[:12]}/{s.subdir}")
        for s in sources
    )


def place(
    engine: str,
    host: str | None,
    lane: str,
    marker_id: int,
    *,
    read: Callable[..., list[Any]] | None = None,
    pdir: Path | None = None,
    claude_login: bool = True,
    marks: dict[str, Any] | None = None,
    needs: Any = None,
    decision: dict[str, Any] | None = None,
    node_run: Run = subprocess.run,
    hook_trees: Sequence[str] = (),
    priority: str = "other",
    repo: str | None = None,
    provision_failed: Mapping[str, str] | None = None,
) -> tuple[Any, list[Any]]:
    """(placement or None, every reading). The pick is the placement node's (``node_remote_lane_compute``, asked
    through ``onex node`` on the readings and marks taken here, ``placement_request``); the runner holds no placement
    rule of its own. The readings, the node's answer and the marker are all made under the controller's placement
    lock, so a landing worker placed in the same second sees this lane's slot taken. ``marks``, when given, receives
    the usage-limit and auth-expired marks the request carried; ``decision`` receives the node record (verdict
    ``acted``, or ``unavailable`` with the error, when no pick is made for want of an answer). A host whose parity
    record fails for anything the unit needs is refused with the reason (OMN-20266): ``needs`` is the
    ``landing_placement.ParityNeeds`` of the unit, the clones the host's table row names and the installed plugins
    are judged for every unit; the latest record of each host read is kept in the placement directory for
    queue-status. ``hook_trees`` (the shipped plugin trees, OMN-20961) are parse-checked by the probe beside the
    installed plugins, so a host whose copy of them does not parse is refused. ``priority`` is the lane's class
    (OMN-20864): while the pool's free lane slots are within the share ``landing_placement.priority_holdback_refusal``
    holds for the classes above it that have a unit waiting (OMN-20074), nothing is placed and ``decision`` carries
    ``holdback`` with the reason; a lane no host takes is recorded as waiting, and cleared when it is placed. ``repo`` is the
    registry clone the lane is built from: a host without it, or with it behind its origin tip, is refused for this lane, unless
    the lane provisions (``ParityNeeds.provision``, OMN-19998): a missing clone, a stale clone and a missing hook are then
    ``Reading.parity_repairs`` for ``place_provisioning`` to fix on the host picked, and a host in ``provision_failed`` (host name
    to the error its provisioning ended with) is refused for that error."""
    lp = landing_placement
    clones = (repo,) if repo and lp.CLONE_NAME_RE.match(repo) else ()
    if needs is not None:
        needs = replace(
            needs,
            clones=clones or needs.clones,
            capabilities=needs.capabilities
            | lp.host_capability.unit_capabilities(repo),
        )
    hosts = lp.load_pool()
    pdir = pdir or lp.placement_dir()
    pdir.mkdir(parents=True, exist_ok=True)
    reader = read or lp.read_pool
    limited: Mapping[str, str] = {}
    expired: Mapping[str, str] = {}
    with (pdir / ".lock").open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        readings = reader(
            hosts,
            placed=lp.placed_counts(pdir),
            lane=f"{lane} remote-lane",
            **({"link_history": pdir / lp.LINK_HISTORY_FILE} if read is None else {}),
            **({"hook_trees": tuple(hook_trees)} if hook_trees else {}),
            **({"need_clones": clones} if clones else {}),
        )
        if not claude_login and engine != CODEX:
            readings = _placement.engine_readings(readings)
        if needs is not None:
            readings = [replace(r, parity_needs=needs) for r in readings]
        if provision_failed:
            readings = [
                replace(r, provision_error=provision_failed[r.host.name])
                if r.host.name in provision_failed
                else r
                for r in readings
            ]
        lp.record_parity(pdir, readings)
        if engine != CODEX and claude_login:
            expired = lp.auth_expired_hosts(pdir)
            limited = lp.limited_hosts(pdir)
        # OMN-17427: a Codex lane's free slots are the Codex hosts', not the Claude-login hosts' (a limited host holds none).
        holdback = lp.priority_holdback_refusal(
            priority,
            lp.pool_lane_slots(
                readings,
                codex_allowed=codex_placement.codex_hosts(os.environ)
                if engine == CODEX
                else None,
            ),
            lp.waiting_priority_classes(pdir),
        )
        if holdback is not None:
            record: dict[str, Any] = {
                "decision": "placement",
                "node": NODE_PLACEMENT,
                "verdict": "held",
                "holdback": holdback,
                "priority_class": priority,
            }
            pick = None
        else:
            request = placement_request(
                engine, host, readings, {"limited": limited, "auth_expired": expired}
            )
            answer, record = node_decision(
                "placement",
                NODE_PLACEMENT,
                request,
                ("host", "engine", "local"),
                run=node_run,
            )
            pick = placement_pick(answer, readings, record)
        if pick is not None:
            lp.mark(pdir, pick.host.name, marker_id, os.getpid())
            lp.clear_priority_waiting(pdir, f"lane-{lane}")
        else:
            # A lane nothing took waits: the lower classes leave it a slot for the window (OMN-20074).
            lp.note_priority_waiting(pdir, priority, f"lane-{lane}")
    if marks is not None:
        marks.update(limited=dict(limited), auth_expired=dict(expired))
    if decision is not None:
        decision.update(record)
    return pick, readings


def placement_pick(
    answer: Mapping[str, Any] | None, readings: Sequence[Any], record: dict[str, Any]
) -> Any:
    """The placement the node's answer names, or None. An answer naming a host that was not read is no answer: the
    record turns ``unavailable`` with the reason, so nothing is placed on a host nobody measured."""
    if answer is None or answer.get("host") is None:
        return None
    reading = next((r for r in readings if r.host.name == answer["host"]), None)
    if reading is None or not isinstance(answer.get("engine"), str):
        record.update(
            verdict="unavailable",
            error=f"{NODE_PLACEMENT} named host {answer['host']!r}, "
            f"engine {answer.get('engine')!r}, which no reading matches",
        )
        return None
    return landing_placement.Placement(
        host=reading.host,
        engine=answer["engine"],
        reading=reading,
        readings=tuple(readings),
    )


NODE_PLACEMENT = "node_remote_lane_compute"


def node_decision(
    decision: str,
    node: str,
    request: Mapping[str, Any],
    keys: Sequence[str],
    *,
    run: Run = subprocess.run,
    environ: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """(the node's answer read on ``keys``, the record), or (None, the record of why it gave none). The runner has
    no answer of its own to fall back on: the caller refuses or closes conservatively on None."""
    answer, error = ask_node(node, request, run=run, environ=environ)
    record: dict[str, Any] = {"decision": decision, "node": node}
    if answer is None:
        record.update(verdict="unavailable", error=error)
        return None, record
    seen = {key: answer.get(key) for key in keys}
    record.update(answer=seen, verdict="acted")
    return seen, record


def placement_request(
    engine: str,
    host: str | None,
    readings: Sequence[Any],
    marks: Mapping[str, Any],
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The placement node's request: every reading as the placement reader evaluated it (the admission bar, the
    Codex bar, the lane slots, the free capacity) and the marks taken under the placement lock. Each reading is judged for a
    lane: its reserved share counts the lanes placed on its host (``marks["lanes"]``, else the placement directory's
    ``landing_placement.lane_counts``), not the landing workers there (OMN-20864)."""
    lanes = marks.get("lanes")
    if lanes is None:
        lanes = landing_placement.lane_counts(landing_placement.placement_dir(environ))
    readings = [
        replace(r, lanes_placed=int(lanes.get(r.host.name, 0))) for r in readings
    ]
    codex = engine == CODEX
    allowed = (
        codex_placement.codex_hosts(os.environ if environ is None else environ)
        if codex
        else frozenset()
    )
    return {
        "engine": CODEX if codex else landing_placement.resolve_engine(engine),
        "pinned_host": host,
        "limited_hosts": sorted(marks.get("limited", {})),
        "auth_expired_hosts": sorted(marks.get("auth_expired", {})),
        "readings": [
            {
                "name": r.host.name,
                "local": r.host.local,
                "engines": list(r.host.engines),
                "lane_admission_refusal": r.lane_admission_refusal,
                "codex_refusal": r.codex_refusal(allowed, lane=True) if codex else None,
                "lane_slots": r.lane_slots,
                "lane_cap": r.lane_cap,
                "placed": r.placed,
                # An unreadable host's rank is -inf, which a JSON envelope cannot carry: it travels as None.
                "rank_free": r.rank_free if math.isfinite(r.rank_free) else None,
                "mem_avail_gb": r.mem_avail_gb,
            }
            for r in readings
        ],
    }


def ask_node(node, request, **kwargs):
    from omnimarket.nodes.node_remote_lane_compute.handlers.handler_remote_lane_placement import (
        HandlerRemoteLanePlacement,
    )
    from omnimarket.nodes.node_remote_lane_compute.models import (
        ModelRemoteLanePlacementRequest,
    )

    answer = HandlerRemoteLanePlacement().handle(
        ModelRemoteLanePlacementRequest.model_validate(request)
    )
    return answer.model_dump(mode="json"), None


Run = Callable[..., subprocess.CompletedProcess[str]]
