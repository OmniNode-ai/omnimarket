# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass's ledger writes (OMN-27687).

The node performs the four post-decision writes of the landing controller: the
escalation lane request, the gate report, the park evidence and the deferral note
to a handed-off pull request's parent lane. Each MSG is one typed row appended
through the ledger's bus append; the park evidence and the record of what was
already told are records on the bus, so no file of one host is read. The park
sends no MSG, as the controller's sends none.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from functools import cached_property
from importlib import resources
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, uuid5

import yaml

from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    ProtocolTopicLog,
)
from omnimarket.nodes.node_pr_landing_ledger_relay_effect.models.model_ledger_relay import (
    EnumRelayMode,
    ModelRelayEscalation,
    ModelRelayOutcome,
    ModelRelayPark,
    ModelRelayRequest,
    ModelRelayResult,
    ModelRelaySettings,
)
from omnimarket.nodes.node_pr_landing_ledger_relay_effect.protocols.protocol_ledger_relay import (
    ProtocolLandingLedgerAppender,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

_TS = "%Y-%m-%dT%H:%M:%SZ"
_QUEUE_GATES = frozenset({"STRICT_BASE"})
_LANE_WORD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_NO_PARENT = re.compile(r"^(?:OMN-\d+|ledger:\d+|none|n/a|-)$", re.IGNORECASE)
_ORCHESTRATOR = re.compile(r"\bparent=(orchestrator(?:-[A-Za-z0-9._]+)?)\b")
_GATE_PREFIXES = (
    ("release premise", "RELEASE_PREMISE"),
    ("node handover", "NODE_HANDOVER"),
    ("strict base", "STRICT_BASE"),
)


def load_relay_settings() -> ModelRelaySettings:
    """The values the contract declares."""
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_pr_landing_ledger_relay_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return ModelRelaySettings.model_validate(contract["relay"])


def _stamp_row(row: str, request_id: str, host: str) -> str:
    """``req=`` and ``via=bus:`` before the free text, as the ledger's bus write stamps a row."""
    head, _, text = row.rpartition(" | ")
    return " | ".join([head, f"req={request_id}", f"via=bus:{host}", text])


def _cell(value: object) -> str:
    return " ".join(str(value).replace("|", "/").split())


def _row_cell(row: str, name: str) -> str:
    for part in row.split("\n", 1)[0].split(" | "):
        key, sep, value = part.strip().partition("=")
        if sep and key == name:
            return value.strip()
    return ""


def _short(pr: str) -> str:
    return pr.rpartition("/")[2]


def _gate_of(detail: str) -> str:
    d = " ".join(detail.split())
    if d.startswith(("needs-proof", "pipeline: needs-proof")):
        return "NEEDS_PROOF"
    if d.startswith("criteria check not run"):
        return "CRITERIA_CHECK_NOT_RUN"
    for marker in ("CRITERIA_UNREADABLE", "CRITERIA_DRIFT"):
        if marker in d:
            return marker
    return next((g for p, g in _GATE_PREFIXES if d.startswith(p)), "MERGE_DEFERRED")


def _refusals(request: ModelRelayRequest) -> list[dict[str, str]]:
    found = [
        {
            "pr": _short(str(o["subject"])),
            "head": str(o.get("head_sha") or ""),
            "gate": _gate_of(str(o.get("detail") or "")),
            "detail": str(o.get("detail") or ""),
        }
        for o in request.merge_outcomes
        if o.get("kind") == "merge"
        and o.get("outcome") == "deferred"
        and not o.get("pipeline")
        and "#" in str(o.get("subject") or "")
    ]
    for d in request.kept_out:
        if not d.get("admitted"):
            chain = f", chain {d['chain']}" if d.get("chain") else ""
            found.append(
                {
                    "pr": _short(str(d["pr"])),
                    "head": str(d.get("head") or ""),
                    "gate": "KEPT_OUT",
                    "detail": "kept out of landing by the goal admission: via "
                    f"{d.get('via')}, exclusion {d.get('exclusion') or 'none'}{chain}",
                }
            )
    return [e for e in found if e["head"] and e["gate"] not in _QUEUE_GATES]


def _handoffs(rows: tuple[str, ...], sender_lane: str) -> dict[str, tuple[str, str]]:
    """``repo#n`` -> (hand-off lane, parent lane) from the ledger rows; the newest wins."""
    parents: dict[str, str] = {}
    handed: dict[str, str] = {}
    for row in sorted(rows):
        kind = row.split(" | ", 2)[1:2]
        if kind == ["CLAIM"] and (parent := _row_cell(row, "parent")):
            parents[_row_cell(row, "lane")] = parent
        elif kind == ["MSG"]:
            to = {t.strip().strip("`") for t in _row_cell(row, "to").split(",")}
            sender = _row_cell(row, "from") or _row_cell(row, "lane")
            pr = _short(_row_cell(row, "pr").strip("`"))
            if sender_lane in to and sender and sender != sender_lane and "#" in pr:
                handed[pr] = sender
    out: dict[str, tuple[str, str]] = {}
    for pr, lane in handed.items():
        words = parents.get(lane, "").split()
        first = words[0] if words else ""
        ok = _LANE_WORD.match(first) and not _NO_PARENT.match(first)
        out[pr] = (lane, first if ok else "")
    return out


def _orchestrator_lane(request: ModelRelayRequest) -> str:
    if request.orchestrator_lane:
        return request.orchestrator_lane
    for row in sorted(request.ledger_rows, reverse=True):
        if found := _ORCHESTRATOR.search(row):
            return found[1]
    return "orchestrator"


def _park_verdict(park: ModelRelayPark) -> tuple[str, dict[str, Any]]:
    """The episode's dedupe key and its PARKED receipt (the controller's ``park_verdict``)."""
    action, rec = park.action, park.record
    key = str(action.get("subject") or rec.get("key") or "")
    until = str(action.get("parked_until") or rec.get("parked_until") or "")
    escalated = rec.get("escalated")
    dedupe = str(
        action.get("dedupe_key")
        or (escalated if isinstance(escalated, str) and "@" in escalated else "")
        or f"{key}@{until}"
    )
    members = sorted(
        _short(str(m.get("pr") if isinstance(m, dict) else m))
        for m in action.get("members") or rec.get("members") or ()
    )
    fix_ref = rec.get("fix_ref")
    fixes = sorted(
        _short(str(f)) for f in action.get("fix_refs") or ([fix_ref] if fix_ref else ())
    )
    checks = sorted(
        {
            str(p.get("check"))
            for p in action.get("pairs") or rec.get("pairs") or ()
            if isinstance(p, dict) and p.get("check")
        }
    )
    return dedupe, {
        "verdict": "PARKED",
        "cause": key,
        "repository": str(rec.get("repo") or ""),
        "episode": dedupe,
        "members": members,
        "attempts": action.get("attempts", rec.get("attempts", "its")),
        "checks": checks,
        "fix_prs": fixes,
        "parked_until": until or dedupe.rpartition("@")[2],
        "retry_via": "next tick after base/head moves, blocker PR merges/closes, "
        "or 60 minutes; head budget applies",
    }


class HandlerPrLandingLedgerRelay:
    """The ledger appender, the topic log and the contract's settings are resolved from the container.

    They are resolved on the first ``handle``, not at construction: auto-wiring builds the handler in a
    boot container that binds none of them, and a refusal there stops a strict-wiring kernel. A request
    served by a container without them still raises.
    """

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @cached_property
    def _settings(self) -> ModelRelaySettings:
        key: Any = ModelRelaySettings
        settings: ModelRelaySettings = self._container.get_service(key)
        return settings

    @cached_property
    def _log(self) -> ProtocolTopicLog:
        key: Any = ProtocolTopicLog
        log: ProtocolTopicLog = self._container.get_service(key)
        return log

    @cached_property
    def _appender(self) -> ProtocolLandingLedgerAppender:
        key: Any = ProtocolLandingLedgerAppender
        appender: ProtocolLandingLedgerAppender = self._container.get_service(key)
        return appender

    async def handle(self, request: ModelRelayRequest) -> ModelRelayResult:
        act = request.mode is EnumRelayMode.ACT
        outcomes: list[ModelRelayOutcome] = []
        # one sender's second identifies one row: each row of a pass takes the next one
        stamp = datetime.strptime(request.now, _TS).replace(tzinfo=UTC)

        def next_stamp() -> str:
            nonlocal stamp
            current = stamp.strftime(_TS)
            stamp += timedelta(seconds=1)
            return current

        orchestrator = _orchestrator_lane(request)
        for item in request.escalations:
            outcomes.append(
                await self._escalate(request, item, orchestrator, next_stamp(), act)
            )
        outcomes.extend(self._park(request, park, act) for park in request.parks)
        if act and request.parked_causes is not None:
            self._reconcile(request)
        handoffs = _handoffs(request.ledger_rows, self._settings.sender_lane)
        for refusal in _refusals(request):
            key = f"{refusal['pr']}|{refusal['head']}|{refusal['gate']}"
            lane, parent = handoffs.get(refusal["pr"], ("", ""))
            if not parent or not self._due(key, refusal["gate"], request.now):
                continue
            text = (
                f"{refusal['pr']} at head {refusal['head']}, handed to the landing "
                f"controller by {lane}, is held at gate {refusal['gate']}: "
                f"{refusal['detail'][: self._settings.detail_chars]}"
            )
            retell = refusal["gate"] == "NEEDS_PROOF"
            for to in [parent] + ([lane] if retell and lane != parent else []):
                now = next_stamp()
                row = " | ".join(
                    [
                        now,
                        "MSG",
                        f"from={self._settings.sender_lane}",
                        f"id={now}-{self._settings.sender_lane}",
                        f"to={to}",
                        f"ticket={self._settings.ticket}",
                        f"pr={refusal['pr']}",
                        f"head={refusal['head']}",
                        f"gate={refusal['gate']}",
                        f"handoff-lane={lane}",
                        "kind=gate",
                        _cell(text),
                    ]
                )
                # a gate told once keeps one request id, so a resend is deduplicated
                identity = f"{key}|{to}|{now}" if retell else f"{key}|{to}"
                ok, detail = (
                    await self._append(request, row, identity) if act else (True, "")
                )
                if ok and act:
                    self.publish_record(
                        self._settings.told_topic, key, {"at": request.now}
                    )
                outcomes.append(
                    ModelRelayOutcome(
                        kind="parent_msg",
                        subject=refusal["pr"],
                        head_sha=refusal["head"],
                        gate=refusal["gate"],
                        to=to,
                        row=row,
                        outcome=("written" if ok else "failed") if act else "planned",
                        detail=detail,
                    )
                )
        return ModelRelayResult(
            correlation_id=request.correlation_id,
            mode=request.mode,
            outcomes=tuple(outcomes),
        )

    async def _escalate(
        self,
        request: ModelRelayRequest,
        item: ModelRelayEscalation,
        to: str,
        now: str,
        act: bool,
    ) -> ModelRelayOutcome:
        wording = self._settings.texts[item.stage]
        text = wording.template.format(
            pr=item.pr, short_head=item.head[:12], reason=_cell(item.reason)
        )
        row = " | ".join(
            [
                now,
                "MSG",
                f"from={self._settings.sender_lane}",
                f"id={now}-{self._settings.sender_lane}",
                f"to={to}",
                f"ticket={self._settings.ticket}",
                f"pr={item.pr}",
                f"head={item.head}",
                f"kind={wording.cell_kind}",
                text,
            ]
        )
        identity = f"{item.stage}|{item.pr}|{item.head}"
        ok, detail = await self._append(request, row, identity) if act else (True, "")
        return ModelRelayOutcome(
            kind=wording.decision_kind,
            subject=item.short,
            head_sha=item.head,
            to=to,
            row=row,
            outcome=("reported" if ok else "failed") if act else "planned",
            detail=detail,
        )

    async def _append(
        self, request: ModelRelayRequest, row: str, identity: str
    ) -> tuple[bool, str]:
        request_id = uuid5(NAMESPACE_URL, f"landing-ledger-relay|{identity}")
        append = ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows=_stamp_row(row, str(request_id), self._settings.requesting_host),
            requested_by_lane=self._settings.sender_lane,
            requesting_host=self._settings.requesting_host,
            requested_at=datetime.strptime(request.now, _TS).replace(tzinfo=UTC),
        )
        try:
            receipt = await self._appender.append(
                append, timeout_s=self._settings.append_timeout_seconds
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return False, f"{type(exc).__name__}: {exc}"[:200]
        if receipt is None:
            return False, "no receipt within the append timeout"
        if receipt.status in (
            EnumWorkLedgerAppendStatus.ACCEPTED,
            EnumWorkLedgerAppendStatus.DUPLICATE,
        ):
            return True, ""
        return False, str(receipt.message)[:200]

    def _park(
        self, request: ModelRelayRequest, park: ModelRelayPark, act: bool
    ) -> ModelRelayOutcome:
        dedupe, verdict = _park_verdict(park)
        key = f"{request.scope}:{dedupe}"
        detail = dedupe
        if not act:
            outcome = "planned"
        elif self._last(self._settings.evidence_topic, key) is not None:
            outcome = "deduped"
        else:
            try:
                self.publish_record(self._settings.evidence_topic, key, verdict)
                outcome = "delivered"
            except (OSError, RuntimeError, ValueError) as exc:
                outcome, detail = "undelivered", f"{type(exc).__name__}: {exc}"[:200]
        return ModelRelayOutcome(
            kind="escalate_operator",
            subject=str(verdict["cause"]),
            outcome=outcome,
            detail=detail,
        )

    def _reconcile(self, request: ModelRelayRequest) -> None:
        """Rebuild the evidence from what is true now, so an ended park drops out
        (the controller's ``reconcile_evidence``)."""
        verdicts: list[dict[str, Any]] = []
        for rec in request.parked_causes or ():
            until = str(rec.get("parked_until") or "")
            if not rec.get("key") or until <= request.now:
                continue
            _, verdict = _park_verdict(ModelRelayPark(action={}, record=rec))
            if (defect := request.defects.get(str(rec["key"]))) is not None:
                del verdict["fix_prs"], verdict["retry_via"]
                verdict |= {
                    "verdict": "CONTROLLER_DEFECT",
                    "worker_results": defect["results"],
                    "why": defect["why"],
                    "next": "controller defect (OMN-20068): fix the controller or the "
                    "cause worker from worker_results; not an operator question",
                }
            verdicts.append(verdict)
        for item in request.stalls:
            verdicts.append(
                {
                    "verdict": "OWNED_STALL",
                    "owner": self._settings.sender_lane,
                    **{
                        k: str(item.get(k) or "")
                        for k in ("repository", "pr", "next_action", "since", "row_id")
                    },
                    "age_minutes": item.get("age_minutes"),
                }
            )
        self.publish_record(
            self._settings.evidence_topic,
            f"{request.scope}:snapshot",
            {"written_at": request.now, "verdicts": verdicts},
        )

    def _due(self, key: str, gate: str, now: str) -> bool:
        told = self._last(self._settings.told_topic, key)
        if told is None:
            return True
        if gate != "NEEDS_PROOF":
            return False
        then = datetime.strptime(str(told["at"]), _TS)
        return (
            datetime.strptime(now, _TS) - then
        ).total_seconds() >= self._settings.retell_seconds

    def publish_record(self, topic: str, key: str, value: dict[str, Any]) -> None:
        self._log.append(topic, key, json.dumps(value, sort_keys=True).encode())

    def _last(self, topic: str, key: str) -> dict[str, Any] | None:
        records = self._log.tail(topic, self._settings.tail_records).keyed(key)
        if not records:
            return None
        value: dict[str, Any] = json.loads(records[-1].value)
        return value


__all__ = ["HandlerPrLandingLedgerRelay", "load_relay_settings"]
