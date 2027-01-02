# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation tracker's three stages, run as steps of the factory floor publish (OMN-23081, OMN-23381).

``scenarios`` reads the latest scheduled runs of every delegation scenario's workflow and writes them to the node's state
file; it needs no other record, so it runs with the publish's other input steps. ``routes`` reads the delegations per hour by
route from the lab's database and writes them to its own state file. ``build`` reads the ticket mirror, the pull request watcher,
the factory floor record and those state files, and writes delegation-tracker.json for the page.
"""

from __future__ import annotations

import asyncio
import os
import shlex
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

import yaml

from omnimarket.handlers.floor_projection import (
    max_record_bytes,
    publish_with_overlay,
    split_envelope,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.nodes.node_floor_delegation_effect.handlers.adapter_delegation_routes import (
    load_route_reads,
    read_routes,
    routes_block,
)
from omnimarket.nodes.node_floor_delegation_effect.handlers.adapter_delegation_sources import (
    CommandRunner,
    load_scenario_reads,
    read_lanes,
    read_mirror_with_references,
    read_scenarios,
    read_watcher,
    run_command,
)
from omnimarket.nodes.node_floor_delegation_effect.handlers.adapter_delegation_tracker import (
    build_tracker,
    plan_ticket_ids,
)
from omnimarket.nodes.node_floor_delegation_effect.models.model_floor_delegation import (
    ModelDelegationContractRuntime,
    ModelDelegationInputs,
    ModelDelegationOverlay,
    ModelDelegationRuntime,
    ModelDelegationTracker,
    ModelFloorDelegationRequest,
    ModelFloorDelegationResult,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    CommandPointRead,
)
from omnimarket.nodes.node_work_ledger_reader_effect.protocols import (
    ProtocolLedgerPointRead,
)

OWN_CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"
PRODUCER = "node_floor_delegation_effect"

PublishPart = Callable[
    [
        ModelFloorProjectionPublishOverlay,
        Mapping[str, str],
        str,
        ModelFloorProjectionEnvelope,
    ],
    Awaitable[bool],
]


def load_runtime(
    contract_path: Path = OWN_CONTRACT,
    environ: Mapping[str, str] | None = None,
    overlay: ModelDelegationOverlay | None = None,
) -> ModelDelegationRuntime:
    """The contract's runtime block with the deployment overlay: the file the contract's variable names, else the overlay root's.

    A node with no overlay refuses by name (there is no packaged fallback), so the tracker never follows repositories nobody declared.
    """
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    contract = ModelDelegationContractRuntime.model_validate(raw["runtime"])
    declared = load_structured_overlay(
        contract.overlay_id,
        ModelDelegationOverlay,
        environ,
        explicit=overlay,
        file_env=contract.overlay_file_env,
    )
    return ModelDelegationRuntime(**contract.model_dump(), **declared.model_dump())


def write_atomic(path: Path, data: bytes) -> None:
    """Write beside the target and rename into place, so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class HandlerFloorDelegation:
    """Runs one stage of the delegation tracker."""

    def __init__(
        self,
        runtime: ModelDelegationRuntime | None = None,
        run: CommandRunner = run_command,
        clock: Callable[[], datetime] | None = None,
        environ: Mapping[str, str] | None = None,
        ledger: ProtocolLedgerPointRead | None = None,
        publish: PublishPart = publish_with_overlay,
    ) -> None:
        self._publish_part = publish
        self._rt = runtime or load_runtime()
        self._run = run
        self._environ = os.environ if environ is None else environ
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ledger = ledger

    def _ledger_read(
        self, rt: ModelDelegationRuntime
    ) -> ProtocolLedgerPointRead | None:
        """The injected read, else the bus read command the contract names; none when a lab-node scenario has no route to read."""
        if self._ledger is not None:
            return self._ledger
        argv = shlex.split(
            os.environ.get(rt.ledger_read_command_env, "")
        )  # ONEX_FLAG_EXEMPT
        return CommandPointRead(argv, rt.ledger_read_timeout_seconds) if argv else None

    def handle(
        self, request: ModelFloorDelegationRequest
    ) -> ModelFloorDelegationResult:
        rt = self._rt
        home_text = request.home or os.environ.get(rt.home_env)
        if not home_text:
            return ModelFloorDelegationResult(
                ok=False,
                stage=request.stage,
                detail=f"no registry home: pass --home or set {rt.home_env}",
            )
        home = Path(home_text)
        now = self._clock()
        if request.stage == "routes":
            return self._routes(rt, home, now)
        if request.stage in ("scenarios", "run"):
            routes_done = (
                self._routes(rt, home, now) if request.stage == "run" else None
            )
            reads = read_scenarios(
                rt, home, now, self._run, self._clock, self._ledger_read(rt)
            )
            target = home / rt.scenario_reads_relpath
            write_atomic(target, reads.model_dump_json(indent=1).encode())
            unread = sum(1 for r in reads.reads if r.read == "unread")
            scenarios_done = ModelFloorDelegationResult(
                ok=True,
                stage="scenarios",
                wrote=str(target),
                detail=f"{len(reads.reads)} workflows read, {unread} unread",
            )
            if request.stage == "scenarios":
                return scenarios_done
            built = self._build(rt, home, self._clock())
            routes_text = f"{routes_done.detail}; " if routes_done else ""
            return ModelFloorDelegationResult(
                ok=built.ok,
                stage="run",
                wrote=built.wrote,
                detail=f"{routes_text}{scenarios_done.detail}; {built.detail}",
                shippable=built.shippable,
                projection=built.projection,
            )
        return self._build(rt, home, now)

    def _routes(
        self, rt: ModelDelegationRuntime, home: Path, now: datetime
    ) -> ModelFloorDelegationResult:
        """Read the delegations per hour by route and write them; a failed read is written with its reason, never as empty rows."""
        reads = read_routes(rt, now, self._run, self._environ)
        target = home / rt.route_reads_relpath
        write_atomic(target, reads.model_dump_json(indent=1).encode())
        return ModelFloorDelegationResult(
            ok=True,
            stage="routes",
            wrote=str(target),
            detail=(
                f"routes: {len(reads.hours)} hours read"
                if reads.ok
                else f"routes unread: {reads.reason}"
            ),
        )

    def _build(
        self, rt: ModelDelegationRuntime, home: Path, now: datetime
    ) -> ModelFloorDelegationResult:
        wanted = set(plan_ticket_ids(rt))
        mirror, mirror_source = read_mirror_with_references(
            home / rt.ticket_mirror_relpath, rt
        )
        prs, watcher_source = read_watcher(
            home / rt.watcher_relpath,
            wanted | {m.id for m in mirror},
            f"{rt.github_url}/{rt.github_org}",
            rt.watcher_max_age_seconds,
            now,
        )
        lanes, record_source = read_lanes(
            home / rt.record_relpath, rt.record_max_age_seconds, now
        )
        reads, reads_source = load_scenario_reads(home / rt.scenario_reads_relpath, now)
        route_reads, route_problem = load_route_reads(home / rt.route_reads_relpath)
        tracker = build_tracker(
            rt,
            ModelDelegationInputs(
                scenario_reads=reads,
                mirror=mirror,
                prs=prs,
                lanes=lanes,
                sources=(reads_source, mirror_source, watcher_source, record_source),
                routes=routes_block(rt, route_reads, route_problem, now),
            ),
            now,
        )
        target = home / rt.output_relpath
        write_atomic(target, tracker.model_dump_json(indent=1).encode())
        return ModelFloorDelegationResult(
            ok=True,
            stage="build",
            wrote=str(target),
            detail=tracker.shippable_line,
            shippable=tracker.shippable,
            projection=self._publish_projection(rt, tracker, now),
        )

    def _publish_projection(
        self,
        rt: ModelDelegationRuntime,
        tracker: ModelDelegationTracker,
        now: datetime,
    ) -> str:
        """Publish the tracker as its floor projection, as of the time it was built; say what happened.

        A publication that fails is a reading, not a failed stage: the projection ages and the page reads unread.
        """
        cfg = rt.publish
        try:
            overlay = load_structured_overlay(
                cfg.overlay_id,
                ModelFloorProjectionPublishOverlay,
                self._environ,
                file_env=cfg.file_env,
            )
        except NodeOverlayError as exc:
            return f"not configured ({type(exc).__name__})"

        async def send() -> bool:
            envelope = ModelFloorProjectionEnvelope(
                projection_id=overlay.projection_id,
                as_of=now,
                producer=PRODUCER,
                payload=tracker.model_dump(mode="json"),
            )
            sent = False
            for part in split_envelope(
                envelope, max_record_bytes(cfg.envelope_headroom_bytes)
            ):
                sent = await self._publish_part(overlay, self._environ, cfg.topic, part)
            return sent

        try:
            published = asyncio.run(asyncio.wait_for(send(), cfg.timeout_seconds))
        except Exception as exc:
            return f"not published ({type(exc).__name__}: {exc})"
        return "published" if published else "not published"
