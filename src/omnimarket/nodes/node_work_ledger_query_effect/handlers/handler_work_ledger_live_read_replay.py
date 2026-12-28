# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replay the read shapes live callers sent against a proposed query runtime beside the old one (OMN-28116).

The shapes come from the member's counting line: reader, window, kind and request flags, never a
filter's value and never a row. A refusal only the proposed runtime gives stops the proposal and
names the reader and window. A read is compared only after the running runtime answered it. The two
runtimes are passed in; this handler opens no store or bus.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import uuid4

from omnimarket.models.work_ledger_query import (
    DEFAULT_POINT_PAGE_SIZE,
    POINT_QUERY_KINDS,
    WINDOW_POINT_KINDS,
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerLiveReadShape,
    ModelWorkLedgerLiveReadShapes,
    ModelWorkLedgerNewRefusal,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerReplayRequest,
    ModelWorkLedgerReplayVerdict,
)

_COUNTING_LINE = re.compile(
    r"ledger-query request kind=(?P<kind>\S+) status=\S+ sender=(?P<reader>\S+) "
    r"scope=(?P<scope>none|lane|lanes|ticket|pr) filters=(?P<filters>\S+) "
    r"full=(?P<full>True|False) paged=(?P<paged>True|False)(?: window_s=(?P<window>\S+))?"
)
# The sender of the replay's own requests, and the stand-in for a scope value no line records.
_REPLAY_NAME = "replay-gate"
_REPLAY_SCOPES: dict[str, dict[str, Any]] = {
    "none": {},
    "lane": {"lane": _REPLAY_NAME},
    "lanes": {"lanes": (_REPLAY_NAME,)},
    "ticket": {"ticket": "OMN-0"},
    "pr": {"pr": f"{_REPLAY_NAME}#0"},
}


class ProtocolLedgerReadRuntime(Protocol):
    """One query runtime the replay asks; the query node's own handlers satisfy it."""

    def handle(
        self, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult | None: ...


class HandlerWorkLedgerLiveReadReplay:
    """Ask each live read shape of the running runtime and of the proposed one."""

    def __init__(
        self,
        *,
        old: ProtocolLedgerReadRuntime,
        new: ProtocolLedgerReadRuntime,
    ) -> None:
        self._old = old
        self._new = new

    def handle(
        self, request: ModelWorkLedgerReplayRequest
    ) -> ModelWorkLedgerReplayVerdict:
        """Compare, for each reader, kind and flags, the longest window the running runtime answers.

        A window bound refuses the longest window first, so a proposed runtime that answers it
        answers the shorter ones. A read with no since asks for the runtime's own default window,
        which no stated window stands in for, so it is compared on its own. A shape counts as replayed
        only when the running runtime answered it, so the proposed one was asked too. Passes only when
        something was compared, every window was readable and the proposed runtime refused nothing the
        running one answered. A reader of whom nothing was compared because the running runtime failed
        (an error, a raise or no answer, not a refusal) also stops the proposal.
        """
        shapes = self.shapes(request.lines)
        groups: dict[tuple[object, ...], list[ModelWorkLedgerLiveReadShape]] = {}
        for shape in shapes.shapes:
            key = (
                shape.reader,
                shape.kind,
                shape.scope,
                shape.full,
                shape.paged,
                shape.window_s is None,
            )
            groups.setdefault(key, []).append(shape)
        new_refusals: list[ModelWorkLedgerNewRefusal] = []
        uncompared: list[str] = []
        replayed = 0
        unreadable = shapes.unreadable
        for group in groups.values():
            failed: str | None = None
            for shape in sorted(group, key=lambda s: s.window_s or 0, reverse=True):
                try:
                    asked = self._request(shape, request.now)
                except ValueError:
                    unreadable += 1
                    continue
                code, refused = self._refusal_of(self._old, asked)
                if code is not None:
                    # A refusal is the running runtime's answer to this window; a shorter
                    # one may still compare. A failure says nothing about the reader.
                    if not refused:
                        failed = failed or (
                            f"reader={shape.reader} "
                            f"window_s={'none' if shape.window_s is None else shape.window_s} "
                            f"kind={shape.kind.value} was not compared ({code})"
                        )
                    continue
                replayed += 1
                code, _ = self._refusal_of(self._new, asked)
                if code is not None:
                    new_refusals.append(
                        ModelWorkLedgerNewRefusal(
                            reader=shape.reader,
                            window_s=shape.window_s,
                            kind=shape.kind,
                            code=code,
                        )
                    )
                break
            else:
                if failed is not None:
                    uncompared.append(failed)
        reasons = [
            f"reader={r.reader} window_s={'none' if r.window_s is None else r.window_s} "
            f"kind={r.kind.value} is refused by the new runtime only ({r.code})"
            for r in new_refusals
        ]
        reasons.extend(uncompared)
        if unreadable:
            reasons.append(f"{unreadable} read(s) could not be rebuilt from their line")
        if not replayed:
            reasons.append("no read shape was compared")
        return ModelWorkLedgerReplayVerdict(
            passed=not reasons,
            reason="; ".join(reasons) or f"{replayed} read shape(s) replayed",
            replayed=replayed,
            unreadable=unreadable,
            new_refusals=tuple(new_refusals),
        )

    def shapes(self, lines: Iterable[str]) -> ModelWorkLedgerLiveReadShapes:
        """The distinct read shapes in the counting lines; any other line is skipped.

        A line whose read had a start and whose window is not a number (a runtime that does not
        print it) is counted, never guessed.
        """
        kinds = {kind.value for kind in EnumWorkLedgerQueryKind}
        found: dict[ModelWorkLedgerLiveReadShape, None] = {}
        unreadable = 0
        for line in lines:
            match = _COUNTING_LINE.search(line)
            if match is None or match["reader"] == _REPLAY_NAME:
                continue
            window = int(match["window"]) if (match["window"] or "").isdigit() else None
            if match["kind"] not in kinds or (
                window is None and "since" in match["filters"].split(",")
            ):
                unreadable += 1
                continue
            shape = ModelWorkLedgerLiveReadShape(
                reader=match["reader"],
                kind=EnumWorkLedgerQueryKind(match["kind"]),
                window_s=window,
                scope=match["scope"],
                full=match["full"] == "True",
                paged=match["paged"] == "True",
            )
            found[shape] = None
        return ModelWorkLedgerLiveReadShapes(shapes=tuple(found), unreadable=unreadable)

    def _request(
        self, shape: ModelWorkLedgerLiveReadShape, now: datetime
    ) -> ModelWorkLedgerQueryRequest:
        """A read of the shape's kind, window and flags, with stand-ins for unrecorded values."""
        kind = shape.kind
        fields: dict[str, Any] = dict(_REPLAY_SCOPES[shape.scope])
        if shape.window_s is not None:
            fields["since"] = now - timedelta(seconds=shape.window_s)
        if shape.paged and (
            kind in POINT_QUERY_KINDS
            or kind in WINDOW_POINT_KINDS
            or kind
            in (EnumWorkLedgerQueryKind.ROWS, EnumWorkLedgerQueryKind.LATEST_STATE)
        ):
            fields["page_size"] = DEFAULT_POINT_PAGE_SIZE
        if kind is EnumWorkLedgerQueryKind.INBOX and not fields.keys() & {
            "lane",
            "lanes",
        }:
            fields["lane"] = _REPLAY_NAME
        if kind is EnumWorkLedgerQueryKind.OPEN_RULINGS and not fields.keys() & {
            "ticket",
            "lane",
        }:
            fields.pop("lanes", None)
            fields.pop("pr", None)
            fields["lane"] = _REPLAY_NAME
        if kind is EnumWorkLedgerQueryKind.REPO_ROWS:
            fields["repo"] = _REPLAY_NAME
        if kind is EnumWorkLedgerQueryKind.LATE_ROWS and shape.window_s:
            fields["stored_delay_over_seconds"] = shape.window_s
        return ModelWorkLedgerQueryRequest(
            correlation_id=uuid4(),
            query=kind,
            full=shape.full,
            sender=_REPLAY_NAME,
            **fields,
        )

    @staticmethod
    def _refusal_of(
        runtime: ProtocolLedgerReadRuntime, asked: ModelWorkLedgerQueryRequest
    ) -> tuple[str | None, bool]:
        """Why the runtime gave the read no answer (None when it answered), and whether it refused it."""
        try:
            result = runtime.handle(asked)
        except Exception as exc:  # any raise leaves the reader unanswered
            return f"raised_{type(exc).__name__}", False
        if result is None:
            return "no_answer", False
        if result.status == "refused":
            code = result.refusal.code if result.refusal is not None else "refused"
            return code, True
        if result.status == "error" or result.error is not None:
            return "error", False
        return None, False


__all__ = ["HandlerWorkLedgerLiveReadReplay", "ProtocolLedgerReadRuntime"]
