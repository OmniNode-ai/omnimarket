# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLaneDispatchIntake: read MSG rows to=labdispatch and place each carried lane, one at a time.

The orchestrator's lane placement crashed the operator workstation when many placements ran in parallel, each building a
lane brief and starting a remote lane. The dispatcher runs on a lab host and places strictly one lane at a time: the brief
of a request is built and checked, the lane is placed detached, one STATUS row is written, and only then does the next
request start. A request already placed (its key ``<msg id>#<lane>`` is in ``done``) is never placed twice.

The MSG row format is ``parse_dispatch_rows``: a row ``<ts> | MSG | from=<lane> | id=<ts>-<lane> | to=labdispatch | ...
| requests=<base64url of a JSON array> | text``. Each array item has the keys ``lane``, ``ticket``, ``host`` and ``task``.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from omnimarket.nodes.node_lane_dispatch_intake_effect.container.container_lane_dispatch import (
    CONTRACT_SECTION,
)
from omnimarket.nodes.node_lane_dispatch_intake_effect.models.model_lane_dispatch_intake import (
    EnumPlacementStatus,
    ModelDispatchMessage,
    ModelLaneDispatchBounds,
    ModelLaneDispatchIntakeRequest,
    ModelLaneDispatchIntakeResult,
    ModelLaneDispatchState,
    ModelPlacementOutcome,
    ModelPlacementRequest,
    ModelRejectedMessage,
)
from omnimarket.nodes.node_lane_dispatch_intake_effect.protocols import (
    BriefError,
    ProtocolBriefBuilder,
    ProtocolLanePlacer,
    ProtocolRowWriter,
    RowWriteError,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.protocols import (
    LedgerReadError,
    ProtocolLedgerRowsReader,
)

_log = logging.getLogger(__name__)

DISPATCHER_LANE = "labdispatch"
REQUESTS_CELL = "requests"
MAX_REQUESTS_PER_MESSAGE = 20
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _parse_stamp(text: str) -> datetime | None:
    try:
        return datetime.strptime(text.strip(), STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def _stamp(value: datetime) -> str:
    return value.strftime(STAMP_FORMAT)


def encode_requests(requests: Iterable[ModelPlacementRequest]) -> str:
    """The ``requests=`` cell value for a list of placement requests."""
    payload = json.dumps(
        [r.model_dump(mode="json") for r in requests],
        separators=(",", ":"),
        sort_keys=True,
    )
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_requests(cell: str) -> list[object]:
    try:
        raw = base64.urlsafe_b64decode(cell + "=" * (-len(cell) % 4))
        decoded = json.loads(raw.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"requests cell is not base64url JSON: {exc}") from exc
    if not isinstance(decoded, list) or not decoded:
        raise ValueError("requests cell is not a non-empty JSON array")
    if len(decoded) > MAX_REQUESTS_PER_MESSAGE:
        raise ValueError(
            f"requests cell holds {len(decoded)} requests, over {MAX_REQUESTS_PER_MESSAGE}"
        )
    return decoded


def _cells(row: str) -> dict[str, str]:
    cells: dict[str, str] = {}
    for part in row.split(" | ")[2:]:
        key, sep, value = part.partition("=")
        if sep and key.isidentifier():
            cells.setdefault(key, value.strip())
    return cells


def parse_dispatch_rows(
    rows: Iterable[str],
) -> tuple[list[ModelDispatchMessage], list[ModelRejectedMessage]]:
    """The valid dispatch messages in ledger order and the rejected ones; rows that are not MSG rows to the dispatcher are skipped."""
    messages: list[ModelDispatchMessage] = []
    rejected: list[ModelRejectedMessage] = []
    for row in rows:
        parts = row.split(" | ")
        if len(parts) < 3 or parts[1].strip() != "MSG":
            continue
        cells = _cells(row)
        if DISPATCHER_LANE not in [t.strip() for t in cells.get("to", "").split(",")]:
            continue
        msg_id = cells.get("id", "")
        if not msg_id:
            continue
        try:
            if REQUESTS_CELL not in cells:
                raise ValueError("no requests= cell")
            requests = tuple(
                ModelPlacementRequest.model_validate(item)
                for item in _decode_requests(cells[REQUESTS_CELL])
            )
            lanes = [r.lane for r in requests]
            if len(set(lanes)) != len(lanes):
                raise ValueError("a lane name appears twice in the message")
        except (ValueError, ValidationError) as exc:
            rejected.append(
                ModelRejectedMessage(
                    msg_id=msg_id, reason=str(exc).replace("\n", " ")[:300]
                )
            )
            continue
        messages.append(
            ModelDispatchMessage(
                msg_id=msg_id,
                sender=cells.get("from", ""),
                sent_at=_parse_stamp(parts[0]),
                requests=requests,
            )
        )
    return messages, rejected


def rejected_key(rejected: ModelRejectedMessage) -> str:
    return f"{rejected.msg_id}#rejected"


def status_row(
    outcome: ModelPlacementOutcome, msg_id: str, now: datetime | None = None
) -> str:
    stamp = _stamp(now or datetime.now(UTC))
    detail = " ".join(outcome.detail.split())[:200] or outcome.status.value
    return (
        f"{stamp} | STATUS | lane={DISPATCHER_LANE} | ticket={outcome.ticket} | placed={outcome.lane} "
        f"| status={outcome.status.value} | host={outcome.host} | exit={outcome.exit_code} "
        f"| msg={msg_id} | {detail}"
    )


def rejected_row(rejected: ModelRejectedMessage, now: datetime | None = None) -> str:
    stamp = _stamp(now or datetime.now(UTC))
    return (
        f"{stamp} | STATUS | lane={DISPATCHER_LANE} | status=rejected | msg={rejected.msg_id} "
        f"| {rejected.reason}"
    )


def _alarm_row(
    now: datetime, lane: str, recipient: str, ticket: str, since: datetime
) -> str:
    stamp = _stamp(now)
    return (
        f"{stamp} | MSG | from={DISPATCHER_LANE} | id={stamp}-{DISPATCHER_LANE} | to={recipient} "
        f"| ticket={ticket} | alarm=no-host | lane-without-host={lane} | since={_stamp(since)} | "
        f"Lane {lane} has had no host since {_stamp(since)}."
    )


class HandlerLaneDispatchIntake:
    """One tick: place at most ``max_placements`` pending requests, strictly one after another.

    A request refused for want of a host stays pending until its deadline. A request, or another sender's lane, that
    has been without a host for ``alarm_after_seconds`` is named by one MSG row.
    """

    def __init__(
        self,
        briefs: ProtocolBriefBuilder,
        placer: ProtocolLanePlacer,
        writer: ProtocolRowWriter,
        watched: ProtocolLedgerRowsReader,
    ) -> None:
        self._briefs = briefs
        self._placer = placer
        self._writer = writer
        self._watched = watched

    def handle(
        self, request: ModelLaneDispatchIntakeRequest
    ) -> ModelLaneDispatchIntakeResult:
        messages, rejected = parse_dispatch_rows(request.rows)
        pending = [
            (message, item)
            for message in messages
            for item in message.requests
            if message.key(item) not in request.done
        ]
        refused: dict[str, datetime] = dict(request.refused_since)
        alarmed: set[str] = set(request.alarmed)
        outcomes: list[ModelPlacementOutcome] = []
        placements = 0
        stopped = False
        now = request.now
        bounds = ModelLaneDispatchBounds.model_validate(
            CONTRACT_SECTION("node_lane_dispatch_intake_effect", "lane_dispatch")
        )
        for message, item in pending:
            key = message.key(item)
            deadline: datetime | None = item.deadline
            if deadline is None and message.sent_at is not None:
                deadline = message.sent_at + timedelta(
                    seconds=bounds.deadline_after_seconds
                )
            if now is not None and deadline is not None and deadline <= now:
                outcome = ModelPlacementOutcome(
                    key=key,
                    lane=item.lane,
                    ticket=item.ticket,
                    status=EnumPlacementStatus.EXPIRED,
                    exit_code=75,
                    detail="deadline passed",
                )
                self._writer.append(status_row(outcome, message.msg_id, now))
                outcomes.append(outcome)
                continue
            if stopped:
                if now is not None:
                    refused.setdefault(key, now)
                continue
            if placements >= request.max_placements:
                continue
            placements += 1
            outcome = self._place_one(item, key, message.sender)
            if not (
                outcome.status is EnumPlacementStatus.NO_HOST and key in request.noted
            ):
                self._writer.append(status_row(outcome, message.msg_id, now))
            outcomes.append(outcome)
            if outcome.status is EnumPlacementStatus.NO_HOST:
                if now is not None:
                    refused.setdefault(key, now)
                stopped = True  # no pool host admits a lane: the next request would meet the same refusal
        terminal_keys = {
            o.key
            for o in outcomes
            if o.status
            in (
                EnumPlacementStatus.PLACED,
                EnumPlacementStatus.FAILED,
                EnumPlacementStatus.EXPIRED,
            )
        }
        still_pending = [(m, it) for m, it in pending if m.key(it) not in terminal_keys]
        pending_keys = {m.key(it) for m, it in still_pending}
        refused = {k: v for k, v in refused.items() if k in pending_keys}
        # (waiting since, key, lane, recipient, ticket) of each lane that is due an alarm row.
        due: list[tuple[datetime, str, str, str, str]] = []
        if now is not None:
            for message, item in still_pending:
                key = message.key(item)
                since = refused.get(key)
                if (
                    since is not None
                    and now - since >= timedelta(seconds=bounds.alarm_after_seconds)
                    and key not in alarmed
                ):
                    due.append((since, key, item.lane, message.sender, item.ticket))
        if now is not None:
            watched = request.watched_rows
            if watched is None:
                watched = self._read_watched(now, bounds)
            if watched is not None:
                owned = {item.lane for message in messages for item in message.requests}
                due += self._watched_alarms(watched, now, bounds, owned, alarmed)
            self._raise_one_alarm(now, due, alarmed)
        fresh_rejected = tuple(
            r for r in rejected if rejected_key(r) not in request.done
        )
        for refusal in fresh_rejected:
            self._writer.append(rejected_row(refusal, now))
        done, noted = set(request.done), set(request.noted)
        for ended in outcomes:
            (noted if ended.status is EnumPlacementStatus.NO_HOST else done).add(
                ended.key
            )
        done.update(rejected_key(r) for r in fresh_rejected)
        return ModelLaneDispatchIntakeResult(
            state=ModelLaneDispatchState(
                done=frozenset(done),
                noted=frozenset(noted),
                refused_since=refused,
                alarmed=frozenset(alarmed),
            ),
            outcomes=tuple(outcomes),
            rejected=fresh_rejected,
            pending_after=len(pending) - len(outcomes),
            refused_since=refused,
            alarmed=frozenset(alarmed),
        )

    def _read_watched(
        self, now: datetime, bounds: ModelLaneDispatchBounds
    ) -> tuple[str, ...] | None:
        """The no-host STATUS rows and CLAIM rows of the window; None when they were not read whole."""
        since = now - timedelta(seconds=bounds.watched_window_seconds)
        rows: list[str] = []
        cursor: str | None = None
        try:
            for _ in range(bounds.watched_max_pages):
                page = self._watched.read_rows(
                    since=since, cursor=cursor, page_size=bounds.watched_page_size
                )
                rows.extend(
                    row.raw_row
                    for row in page.rows
                    if "status=no-host" in row.raw_row or " | CLAIM | " in row.raw_row
                )
                cursor = page.next_cursor
                if cursor is None:
                    return tuple(rows)
        except LedgerReadError as exc:
            _log.warning("watched rows unread: %s", exc)
            return None
        _log.warning(
            "watched rows unread: more than %d pages", bounds.watched_max_pages
        )
        return None

    def _watched_alarms(
        self,
        watched_rows: tuple[str, ...],
        now: datetime,
        bounds: ModelLaneDispatchBounds,
        owned: set[str],
        alarmed: set[str],
    ) -> list[tuple[datetime, str, str, str, str]]:
        """Drop the names whose lane has a host since, and return the other senders' lanes due an alarm row."""
        no_host: dict[str, list[tuple[datetime, dict[str, str]]]] = {}
        claims: dict[str, list[datetime]] = {}
        present: set[str] = set()
        for row in watched_rows:
            parts = row.split(" | ")
            if len(parts) < 2:
                continue
            stamp = _parse_stamp(parts[0])
            if stamp is None:
                continue
            row_type = parts[1].strip()
            cells = _cells(row)
            lane = cells.get("lane", "")
            if not lane:
                continue
            if row_type == "STATUS" and cells.get("status") == "no-host":
                if lane == DISPATCHER_LANE:
                    continue
                present.add(lane)
                no_host.setdefault(lane, []).append((stamp, cells))
            elif row_type == "CLAIM":
                present.add(lane)
                claims.setdefault(lane, []).append(stamp)
        # Retention of previously alarmed detached keys.
        for key in list(alarmed):
            if not key.startswith("detached:"):
                continue
            lane = key[len("detached:") :]
            if lane not in present:
                continue
            newest_claim = max(claims.get(lane, []), default=None)
            counting = [
                (s, c)
                for s, c in no_host.get(lane, [])
                if newest_claim is None or s > newest_claim
            ]
            if not counting:
                alarmed.discard(key)
        due: list[tuple[datetime, str, str, str, str]] = []
        for lane, rows in no_host.items():
            newest_claim = max(claims.get(lane, []), default=None)
            counting = [
                (s, c) for s, c in rows if newest_claim is None or s > newest_claim
            ]
            key = f"detached:{lane}"
            if not counting or key in alarmed or lane in owned:
                continue
            oldest = min(s for s, _ in counting)
            if now - oldest < timedelta(seconds=bounds.alarm_after_seconds):
                continue
            cells = max(counting, key=lambda sc: sc[0])[1]
            recipient = cells.get("to", "orchestrator")
            due.append((oldest, key, lane, recipient, cells.get("ticket", "none")))
        return due

    def _raise_one_alarm(
        self,
        now: datetime,
        due: list[tuple[datetime, str, str, str, str]],
        alarmed: set[str],
    ) -> None:
        """Write at most one alarm row a pass, longest wait first.

        The ledger takes a MSG id of the row's stamp and sender only, so a second row of the same pass would share
        the first one's id. A refused row is tried again on the next pass and never costs this one its placements.
        """
        for since, key, lane, recipient, ticket in sorted(due):
            try:
                self._writer.append(_alarm_row(now, lane, recipient, ticket, since))
            except RowWriteError as exc:
                _log.warning("alarm row for %s refused: %s", key, exc)
                continue
            alarmed.add(key)
            return

    def _place_one(
        self, item: ModelPlacementRequest, key: str, parent: str
    ) -> ModelPlacementOutcome:
        try:
            brief = self._briefs.build(item, parent)
        except BriefError as exc:
            return ModelPlacementOutcome(
                key=key,
                lane=item.lane,
                ticket=item.ticket,
                status=EnumPlacementStatus.FAILED,
                exit_code=2,
                detail=f"brief: {exc}",
            )
        return self._placer.place(item, brief, key, parent)


__all__ = [
    "BriefError",
    "HandlerLaneDispatchIntake",
    "RowWriteError",
    "encode_requests",
    "parse_dispatch_rows",
    "rejected_key",
    "rejected_row",
    "status_row",
]
