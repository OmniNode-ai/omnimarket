# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass's judge touch: record a worker's change to what judges its PR, then write the friction note.

``HandlerPrLandingJudgeTouch.handle(ModelJudgeTouchRequest) -> ModelJudgeTouchResult``. Observation only: nothing here
changes the decision, CI or a suspension (OMN-20768). A PR whose worker pushed a head different from its dispatch head is
read through the injected reader; a touched or unreadable reading is kept in the next state and gives one ``judge_touch``
row. Each record without a note then gets one FRICTION ledger row and one ``judge_friction`` row (``written`` or
``failed``); a failed write is retried on the next pass. A closed or merged PR drops once its note was written.
"""

from __future__ import annotations

import re
from typing import Any

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.nodes.node_pr_landing_judge_touch_effect.models.model_judge_touch import (
    ModelJudgePath,
    ModelJudgeTouchEvent,
    ModelJudgeTouchObservation,
    ModelJudgeTouchRecord,
    ModelJudgeTouchRequest,
    ModelJudgeTouchResult,
)
from omnimarket.nodes.node_pr_landing_judge_touch_effect.protocols.protocol_judge_touch import (
    ProtocolJudgeTouchPort,
)

JUDGE_TICKET = "OMN-20768"
JUDGE_COST = "~0 lane-minutes of required review; non-blocking judge-touch observation"
_SHA40 = re.compile(r"^[0-9a-f]{40}$")


def _paths_text(paths: list[ModelJudgePath]) -> str:
    return ", ".join(f"{p.path} ({p.kind})" for p in paths)


def _cell(value: object) -> str:
    return " ".join(str(value).replace("|", "/").split())


class HandlerPrLandingJudgeTouch:
    def __init__(self, container: ModelONEXContainer) -> None:
        key: Any = ProtocolJudgeTouchPort
        port: ProtocolJudgeTouchPort = container.get_service(key)
        self._reader = port.read_judge_touch
        self._append = port.ledger_append

    def handle(self, request: ModelJudgeTouchRequest) -> ModelJudgeTouchResult:
        touches = {k: v.model_copy() for k, v in request.prior_touches.items()}
        events: list[ModelJudgeTouchEvent] = []
        for short, rec in sorted(touches.items()):
            if (
                request.live_state.get(short, "").upper() in ("MERGED", "CLOSED")
                and rec.friction
            ):
                touches.pop(short)
        by_id = {lease.lease_id: lease for lease in request.leases}
        for result in request.results:
            lease = by_id.get(result.lease_id)
            if lease is None or lease.is_cause:
                continue
            dispatch, head = lease.dispatch_head, result.head_sha
            if not (_SHA40.match(dispatch) and _SHA40.match(head)) or head == dispatch:
                continue
            short = lease.pr.split("/", 1)[-1]
            old = touches.get(short)
            if old is not None and old.lease_id == lease.lease_id and old.head == head:
                continue
            repo, _, number = short.partition("#")
            base = (
                request.live_base.get(short)
                or request.default_branches.get(repo)
                or request.landing_branch
            )
            try:
                seen = self._reader(repo, dispatch, head, base, number)
            except (
                Exception
            ) as exc:  # a failed observation cannot become a landing gate
                seen = ModelJudgeTouchObservation(
                    status="unreadable",
                    paths=[ModelJudgePath(path="(unreadable diff)", kind="unreadable")],
                    detail=f"{type(exc).__name__}: {exc}"[:300],
                )
            if seen.status == "clean":
                continue
            touches[short] = ModelJudgeTouchRecord(
                head=head,
                dispatch_head=dispatch,
                lease_id=lease.lease_id,
                paths=seen.paths,
                status=seen.status,
                detail=seen.detail,
                at=request.now,
                friction=False,
                disarm_event=bool(old and old.disarm_event),
            )
            events.append(
                ModelJudgeTouchEvent(
                    kind="judge_touch",
                    subject=short,
                    outcome=seen.status,
                    head_sha=head,
                    lease_id=lease.lease_id,
                    paths=seen.paths,
                    detail=_paths_text(seen.paths),
                    read_error=seen.detail,
                )
            )
        events += self._notes(request, touches)
        return ModelJudgeTouchResult(touches=touches, events=events)

    def _notes(
        self, request: ModelJudgeTouchRequest, touches: dict[str, ModelJudgeTouchRecord]
    ) -> list[ModelJudgeTouchEvent]:
        out: list[ModelJudgeTouchEvent] = []
        for short, rec in sorted(touches.items()):
            if rec.friction:
                continue
            paths = _paths_text(rec.paths)
            if rec.status == "unreadable" and rec.detail:
                paths += f"; unreadable because {rec.detail}"
            text = (
                f"landing worker lease L{rec.lease_id} pushed {short} head {rec.head} whose own change "
                f"touches what judges the PR ({paths}); observation only, landing continues under normal CI rules"
            )
            row = " | ".join(
                [
                    request.now,
                    "FRICTION",
                    f"lane={request.ledger_lane}",
                    f"ticket={JUDGE_TICKET}",
                    "actor=script:landing-controller",
                    "model=none",
                    "class=worker-touched-judge",
                    f"pr={short}",
                    f"head={rec.head}",
                    f"lease=L{rec.lease_id}",
                    f"paths={_cell(','.join(p.path for p in rec.paths))}",
                    f"cost={JUDGE_COST}",
                    _cell(text),
                ]
            )
            try:
                ok, err = self._append(row)
            except Exception as exc:  # observation failures never stop landing
                ok, err = False, f"{type(exc).__name__}: {exc}"[:300]
            touches[short] = rec.model_copy(update={"friction": ok})
            out.append(
                ModelJudgeTouchEvent(
                    kind="judge_friction",
                    subject=short,
                    outcome="written" if ok else "failed",
                    detail="" if ok else err,
                )
            )
        return out
