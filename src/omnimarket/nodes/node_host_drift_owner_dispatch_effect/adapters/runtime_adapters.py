# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime backend: the checker's state file, the ledger read over the bus, files for the record and briefs, a detached runner."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from omnimarket.handlers.adapter_drift_state_file import FileDriftOpenItems
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelBriefPrepared,
    ModelLaneEnd,
    ModelLiveLanes,
    ModelPlaceOutcome,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.overlay import (
    ModelBriefSettings,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.protocols import (
    LiveLanesUnreadableError,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
# The seconds the subprocess limit runs past the command's own bus bound, so the command's typed refusal (not a kill) is what a slow read leaves.
_SUBPROCESS_GRACE_SECONDS = 15
_OPEN_CLAIM_LANE = re.compile(r"^OPEN-CLAIM lane=(\S+)")
_CAUSE_CELL = re.compile(r"\| cause=([^|]+)")

Run = Callable[..., "subprocess.CompletedProcess[str]"]


class FileDispatchRecord:
    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> dict[str, str]:
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return {str(k): str(v) for k, v in document.items()}

    def save(self, record: dict[str, str]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", dir=self._path.parent, delete=False, encoding="utf-8"
        ) as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
            temp = Path(handle.name)
        temp.replace(self._path)


_REFUSED_LINE = re.compile(r"^REFUSED (.+)$", re.MULTILINE)
_ROUTE_LINE = re.compile(r"^ROUTE: band=.*$", re.MULTILINE)
_REGENERATE = "regenerate 3a"
#: What a check prints as a refusal when it reached no verdict on the brief (no lab host could run it): not the brief's fault.
_NO_VERDICT = (
    "the check did not run on a lab host",
    "lab host could not check",
    "lab check could not be prepared",
    "check queue: all",
)


class LaneBriefPreparer:
    """Completes a task text into a lane brief through the lane-brief path and checks it, as the lab fill's briefs are.

    The standing rules block, the ticket's text and the 3a constraints are read with the plugin's own scripts
    (``lane_rules_block.py``, ``lane_brief.py ticket-text`` and ``constraints``), the brief is written, and
    ``lane_brief.py check`` runs on the written bytes. A passing check leaves the stamp, keyed by the brief's
    sha256, that the remote-lane runner reads before it places anything. A command that timed out, did not start or
    reached no verdict is a brief that did not pass, with its reason.
    """

    def __init__(
        self,
        directory: Path,
        plugin_root: Path,
        settings: ModelBriefSettings,
        *,
        model: str,
        ticket: str,
        environ: Mapping[str, str],
        run: Run = subprocess.run,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._directory = directory
        self._root = plugin_root
        self._settings = settings
        self._model = model
        self._ticket = ticket
        self._environ = dict(environ)
        self._run = run
        self._monotonic = monotonic
        #: The monotonic moment the pass's remaining time ends for the brief being prepared; None: no bound.
        self._ends_at: float | None = None
        #: True once a command was refused or cut short by that end.
        self._cut = False

    def _command(self, argv: list[str]) -> tuple[int, str, str]:
        timeout = self._settings.command_timeout_seconds
        clipped = False
        if self._ends_at is not None:
            left = self._ends_at - self._monotonic()
            if left <= 0:
                self._cut = True
                return -2, "", "not run: the pass budget is spent"
            if left < timeout:
                timeout, clipped = left, True
        try:
            done = self._run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                env=self._environ,
            )
        except subprocess.TimeoutExpired:
            self._cut = self._cut or clipped
            return (
                -2,
                "",
                f"timed out after {timeout:g} s",
            )
        except OSError as exc:
            return -1, "", f"did not start: {exc}"
        return done.returncode, done.stdout, done.stderr

    def _unread(self, what: str, rc: int, out: str, err: str) -> str:
        said = _last_line(err or out or "")
        return f"{what} exited {rc}: {said}" if rc >= 0 else f"{what} {said}"

    def _constraints(self, lane: str, lane_brief: list[str]) -> list[str]:
        settings = self._settings
        score = sum(int(digit) for digit in settings.route_dims[1::2])
        return [
            *lane_brief,
            "constraints",
            "--lane",
            lane,
            "--parent",
            settings.parent,
            "--landing-lane",
            settings.landing_lane,
            "--landing-ruling-lane",
            settings.landing_ruling_lane,
            "--landing-ruling",
            settings.landing_ruling,
            "--ticket",
            self._ticket,
            "--model",
            self._model,
            "--effort",
            settings.effort,
            "--repo",
            settings.repo,
            "--out-of-scope",
            settings.out_of_scope,
            "--band",
            settings.route_band,
            "--score",
            str(score),
            "--dims",
            settings.route_dims,
        ]

    def prepare(
        self, *, lane: str, name: str, text: str, budget_seconds: float | None = None
    ) -> ModelBriefPrepared:
        """Prepare one brief with no command running past ``budget_seconds`` (the pass's remaining time).

        A brief the budget cut short is ``deferred``: the 2026-12-18 passes on two hosts spent the unit's whole
        600 s on one brief's commands (each given 240 s, four to a lane) and were killed (exit 143), their started
        lanes unrecorded (OMN-24239).
        """
        self._cut = False
        self._ends_at = (
            None if budget_seconds is None else self._monotonic() + budget_seconds
        )
        try:
            prepared = self._prepare(lane=lane, name=name, text=text)
        finally:
            self._ends_at = None
        if self._cut and not prepared.passed:
            return prepared.model_copy(update={"deferred": True})
        return prepared

    def _prepare(self, *, lane: str, name: str, text: str) -> ModelBriefPrepared:
        settings = self._settings
        path = self._directory / name
        unwritten = ModelBriefPrepared(
            path=str(path), passed=False, sha256="", detail=""
        )
        ledger = self._environ.get(settings.ledger_env, "")
        if not ledger:
            return unwritten.model_copy(
                update={
                    "detail": f"{settings.ledger_env} is not set: the lane-brief reads the ledger"
                }
            )
        lane_brief = [
            sys.executable,
            "-B",
            str(self._root / settings.lane_brief_script),
            "--ledger",
            ledger,
        ]
        rc, rules, err = self._command(
            [sys.executable, "-B", str(self._root / settings.rules_block_script)]
        )
        if rc != 0:
            return unwritten.model_copy(
                update={"detail": self._unread("lane_rules_block.py", rc, rules, err)}
            )
        rc, ticket_text, err = self._command(
            [*lane_brief, "ticket-text", "--ticket", self._ticket]
        )
        if rc != 0:
            return unwritten.model_copy(
                update={
                    "detail": self._unread(
                        f"lane_brief.py ticket-text {self._ticket}",
                        rc,
                        ticket_text,
                        err,
                    )
                }
            )
        reasons = "the lane-brief check ran no attempt"
        digest = ""
        for _ in range(settings.regenerate_attempts):
            rc, block, err = self._command(self._constraints(lane, lane_brief))
            if rc != 0:
                return unwritten.model_copy(
                    update={
                        "detail": self._unread(
                            "lane_brief.py constraints", rc, block, err
                        )
                    }
                )
            body = text.rstrip()
            route = _ROUTE_LINE.search(block)
            rows = body.splitlines()
            first = next(
                (i for i, row in enumerate(rows) if row.startswith("ROUTE: ")), None
            )
            if route and first is not None:
                rows[first] = route.group(0)
                body = "\n".join(rows)
            whole = (
                f"{body}\n\n## 3. Rules (committed standing block, verbatim)\n\n{rules.strip()}\n\n"
                f"{ticket_text.strip()}\n\n{block.strip()}\n"
            )
            try:
                self._directory.mkdir(parents=True, exist_ok=True)
                path.write_text(whole, encoding="utf-8")
            except OSError as exc:
                return unwritten.model_copy(
                    update={"detail": f"brief not written: {exc}"}
                )
            digest = hashlib.sha256(whole.encode("utf-8")).hexdigest()
            rc, out, err = self._command(
                [
                    *lane_brief,
                    "check",
                    str(path),
                    "--recompute",
                    "--lab",
                    "--where",
                    settings.check_where,
                ]
            )
            if rc == 0:
                return ModelBriefPrepared(
                    path=str(path), passed=True, sha256=digest, detail=""
                )
            if rc < 0:
                reasons = self._unread("lane_brief.py check", rc, out, err)
                break
            refused = _REFUSED_LINE.findall(out) or [_last_line(err or out)]
            reasons = "; ".join(refused)
            if any(marker in reasons for marker in _NO_VERDICT):
                reasons = f"no verdict on the brief: {reasons}"
                break
            if not any(_REGENERATE in line for line in refused):
                break
        return ModelBriefPrepared(
            path=str(path), passed=False, sha256=digest, detail=reasons[:2000]
        )


_BLOCKER_CELL = re.compile(r"\|\s*blocker=([^|]+)")
_BLOCKER_LINE = re.compile(r"BLOCKER:\s*([^|]+)")
_OUTCOME_CELL = re.compile(r"\|\s*outcome=([^|\s]+)")


def _blocker_of(text: str) -> str:
    """The ``blocker=`` cell of a row, else its ``BLOCKER:`` line; empty when it has neither."""
    found = _BLOCKER_CELL.search(text) or _BLOCKER_LINE.search(text)
    return " ".join(found.group(1).split()) if found else ""


def _blocker_text(terminals: list[dict[str, str]]) -> str:
    """The blocker of a stopped lane: the ``BLOCKER:`` line of a TERMINAL row, or the ``blocker=`` cell of a blocked
    one. Never the rest of the row: its other words change with any new prose (OMN-24239)."""
    for row in terminals:
        outcome = _OUTCOME_CELL.search(row["text"])
        if _BLOCKER_LINE.search(row["text"]) or (
            outcome and outcome.group(1) == "blocked"
        ):
            blocker = _blocker_of(row["text"])
            if blocker:
                return blocker
    return ""


class LedgerQueryLiveLanes:
    """Reads the lanes live for a cause from the rolling ledger over the bus (``onex ledger query --stdin``).

    A lane covers a cause when an open CLAIM of the lookback window names the cause key in its ``cause=`` cell. The
    open claims are one read on the query node's point lane (about a second on 2026-12-18), never one rows window read
    per cause key: on that day those rows reads, up to nine to twelve seconds each when the node was quiet, stalled
    behind each other and every host's pass ended UNREADABLE (``Work-ledger read refused (TimeoutError)``, exit 3,
    OMN-24239). A cause no open claim names is then read for a lane that stopped (its CLAIM, then that lane's
    TERMINAL), as before. Every request carries the deadline this caller stops waiting at, so the node drops a read
    nobody awaits (the typed request the reader nodes send), and the command's own bus bound is the declared one, not
    its 60 s default. The host's own ledger file is not read: on a lab host it is a stale copy.
    """

    def __init__(
        self,
        query_command: tuple[str, ...],
        lookback_hours: float,
        row_limit: int,
        timeout_seconds: float,
        clock: Callable[[], datetime],
        run: Run = subprocess.run,
        new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
        read_budget_seconds: float = 0,
    ) -> None:
        self._budget = read_budget_seconds
        self._command = query_command
        self._lookback = timedelta(hours=lookback_hours)
        self._limit = row_limit
        self._timeout = timeout_seconds
        self._clock = clock
        self._run = run
        self._new_id = new_id

    def _since(self) -> str:
        return (self._clock() - self._lookback).astimezone(UTC).strftime(_STAMP)

    def _ask(self, request: dict[str, object]) -> dict[str, Any]:
        now = self._clock()
        body = {
            "correlation_id": self._new_id(),
            **request,
            "deadline": (now + timedelta(seconds=self._timeout))
            .astimezone(UTC)
            .strftime(_STAMP),
        }
        argv = [*self._command, "--timeout", f"{self._timeout:g}", "--stdin"]
        try:
            done = self._run(
                argv,
                input=json.dumps(body),
                capture_output=True,
                text=True,
                timeout=self._timeout + _SUBPROCESS_GRACE_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LiveLanesUnreadableError(
                f"ledger query: {type(exc).__name__}"
            ) from exc
        payload = next(
            (
                line
                for line in reversed(done.stdout.splitlines())
                if line.startswith("{")
            ),
            None,
        )
        if done.returncode != 0 or payload is None:
            reason = _last_line(done.stderr or done.stdout or "")
            raise LiveLanesUnreadableError(
                f"ledger query exited {done.returncode}: {reason}"
            )
        try:
            answer = json.loads(payload)
        except ValueError as exc:
            raise LiveLanesUnreadableError("ledger query answered no JSON") from exc
        if not isinstance(answer, dict):
            raise LiveLanesUnreadableError("ledger query answered no JSON object")
        if answer.get("error") or answer.get("refusal"):
            raise LiveLanesUnreadableError(
                f"ledger query refused: {answer.get('error') or answer.get('refusal')}"
            )
        return answer

    def _rows(self, kind: str, **flags: str) -> list[dict[str, str]]:
        answer = self._ask(
            {
                "query": "rows",
                "since": self._since(),
                "limit": self._limit,
                "kinds": [kind],
                **flags,
            }
        )
        return [
            {
                "lane": str(row.get("row_lane") or ""),
                "type": str(row.get("row_type") or ""),
                "text": str(row.get("text") or ""),
            }
            for row in answer.get("rows") or []
        ]

    def _open_claims(self) -> list[str]:
        """The open claims' lines (``OPEN-CLAIM lane=<lane> ... | cause=<key>``) of the lookback window, page by page."""
        lines: list[str] = []
        cursor: str | None = None
        while True:
            request: dict[str, object] = {
                "query": "open-claims",
                "claims_since": self._since(),
            }
            if cursor is not None:
                request["cursor"] = cursor
            answer = self._ask(request)
            lines.extend(
                line
                for line in answer.get("lines") or ()
                if isinstance(line, str) and line.startswith("OPEN-CLAIM ")
            )
            following = answer.get("next_cursor")
            if not isinstance(following, str) or not following:
                return lines
            if following == cursor:
                raise LiveLanesUnreadableError(
                    "ledger query: the open claims cursor did not advance"
                )
            cursor = following

    def _lane_end(self, lane: str) -> ModelLaneEnd:
        """Whether ``lane`` wrote a CLAIM, and how its newest TERMINAL row says it ended."""
        terminals = [
            row["text"]
            for row in self._rows("TERMINAL", lane=lane)
            if row["type"] == "TERMINAL" and row["lane"] == lane
        ]
        if terminals:
            # A row's text starts with its stamp, so the greatest text is the newest row.
            text = max(terminals)
            outcome = _OUTCOME_CELL.search(text)
            return ModelLaneEnd(
                lane=lane,
                claimed=True,
                outcome=outcome.group(1) if outcome else "unknown",
                terminal=" ".join(text.split()),
                blocker=_blocker_of(text),
            )
        claimed = any(
            row["type"] == "CLAIM" and row["lane"] == lane
            for row in self._rows("CLAIM", lane=lane)
        )
        return ModelLaneEnd(lane=lane, claimed=claimed)

    def read(
        self,
        cause_keys: tuple[str, ...],
        recorded_lanes: Mapping[str, str] | None = None,
    ) -> ModelLiveLanes:
        causes: list[str] = []
        lanes: list[str] = []
        stopped: dict[str, str] = {}
        began = self._clock()
        try:
            open_claims = self._open_claims()
        except LiveLanesUnreadableError:
            # The point read itself timed out or was refused (the top-of-hour slots of 2026-12-19): no cause is read,
            # so the pass holds every cause back this tick and still ends exit 0, never dispatching blind (OMN-27916).
            return ModelLiveLanes(
                covered_causes=(),
                covered_lanes=(),
                stopped_blockers={},
                unread_causes=tuple(cause_keys),
            )
        for key in cause_keys:
            for line in open_claims:
                lane = _OPEN_CLAIM_LANE.match(line)
                cause = _CAUSE_CELL.search(line)
                if lane and cause and key in cause.group(1):
                    causes.append(key)
                    lanes.append(lane.group(1))
        unread: list[str] = []
        ends: dict[str, ModelLaneEnd] = {}
        for key, lane_name in (recorded_lanes or {}).items():
            if lane_name in lanes:
                continue
            if unread or self._out_of_time(began):
                unread.append(key)
                continue
            try:
                ends[key] = self._lane_end(lane_name)
            except LiveLanesUnreadableError:
                unread.append(key)
        for key in cause_keys:
            if key in causes or key in unread:
                continue
            # A cause read the pass has no time for, or one that already timed out, stays unread: the pass holds the
            # cause back this tick and ends, instead of every later read timing out behind it (exit 3 / 143, OMN-27916).
            if unread or self._out_of_time(began):
                unread.append(key)
                continue
            try:
                claims = self._rows("CLAIM", term=key)
                for row in claims:
                    if (
                        row["type"] != "CLAIM"
                        or key not in row["text"]
                        or not row["lane"]
                    ):
                        continue
                    terminals = self._rows("TERMINAL", lane=row["lane"])
                    if terminals:
                        # A lane that stopped on a blocker leaves its text; the newest stopped lane's text stands.
                        blocker = _blocker_text(terminals)
                        if blocker:
                            stopped[key] = blocker
                        continue
                    causes.append(key)
                    lanes.append(row["lane"])
            except LiveLanesUnreadableError:
                unread.append(key)
        return ModelLiveLanes(
            covered_causes=tuple(dict.fromkeys(causes)),
            covered_lanes=tuple(dict.fromkeys(lanes)),
            stopped_blockers=stopped,
            unread_causes=tuple(unread),
            lane_ends=ends,
        )

    def _out_of_time(self, began: datetime) -> bool:
        """True when the read budget (0 = none) has less than one read's bound left."""
        if self._budget <= 0:
            return False
        spent = (self._clock() - began).total_seconds()
        return spent + self._timeout > self._budget


class CommandParkNotice:
    """Writes the one MSG of a parked cause by running the overlay's ledger append command with the row text last."""

    def __init__(
        self,
        command: tuple[str, ...],
        timeout_seconds: float,
        clock: Callable[[], datetime],
    ) -> None:
        self._command = command
        self._timeout = timeout_seconds
        self._clock = clock

    def send(self, cause_key: str, names: tuple[str, ...], reason: str = "") -> None:
        if not self._command:
            return
        stamp = self._clock().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = (
            f"{stamp} | MSG | lane=host-drift-owner-dispatch | to=orchestrator-31d9-swarm | cause={cause_key} | "
            f"host drift fix parked: {reason.replace('|', ' ') or 'the blocker text names a missing OPERATOR-CONSENT'}; "
            f"names: {', '.join(names)}; "
            + (
                "no lane dispatched until the window passes"
                if reason
                else "no lane dispatched until the consent row exists"
            )
        )
        try:
            subprocess.run(
                [*self._command, row],
                check=True,
                capture_output=True,
                text=True,
                timeout=self._timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise LiveLanesUnreadableError(
                f"park notice for {cause_key} not written: {type(exc).__name__}"
            ) from exc


class SubprocessLanePlacer:
    """Starts one lane detached; a runner still running after the settle window is a lane that started."""

    def __init__(self, settle_seconds: float, log_directory: Path) -> None:
        self._settle = settle_seconds
        self._logs = log_directory

    def place(self, argv: tuple[str, ...]) -> ModelPlaceOutcome:
        try:
            self._logs.mkdir(parents=True, exist_ok=True)
            log = (
                self._logs / f"{Path(argv[argv.index('--lane') + 1]).name}-dispatch.log"
            )
            with log.open("ab") as output:
                runner = subprocess.Popen(
                    list(argv),
                    start_new_session=True,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=output,
                    env=dict(os.environ),
                )
            try:
                code = runner.wait(timeout=self._settle)
            except subprocess.TimeoutExpired:
                return ModelPlaceOutcome(
                    started=True, detail="running past the settle window"
                )
            if code == 0:
                return ModelPlaceOutcome(started=True, detail="runner exited 0")
            return ModelPlaceOutcome(
                started=False, detail=f"runner exited {code}: {_last_log_line(log)}"
            )
        except (OSError, ValueError) as exc:
            return ModelPlaceOutcome(
                started=False,
                detail=f"dispatch failed: {str(exc).splitlines()[0] if str(exc) else type(exc).__name__}",
            )


def _last_line(text: str) -> str:
    """The last non-empty line of a command's output, the command's own reason for a refusal."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:200] if lines else "no output"


def _last_log_line(log: Path) -> str:
    try:
        lines = [
            line
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip()
        ]
    except OSError:
        return "no log"
    return lines[-1][:200] if lines else "no output"


__all__ = [
    "FileDispatchRecord",
    "FileDriftOpenItems",
    "LaneBriefPreparer",
    "LedgerQueryLiveLanes",
    "SubprocessLanePlacer",
]
