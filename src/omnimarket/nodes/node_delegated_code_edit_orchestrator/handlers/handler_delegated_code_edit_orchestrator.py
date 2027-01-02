# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerDelegatedCodeEditOrchestrator: the delegated code edit loop (OMN-20290).

The node path for the agentic code drafting crush does today (operator ruling
2026-10-01, RULING row 2026-10-01T11:28:57Z). Each model turn is one
``onex delegate`` run, so every model call is routed by the routing contract,
gated, receipted and projected like any other delegation. The loop around the
turns is this orchestrator:

    CLAIM -> [TURN -> APPLY(actions) -> (FINISH -> CHECKS)]* -> DIFF -> SCORE -> RECEIPT

* At most ``max_turns`` turns (the tool_use rubric's budget caps it at 40).
* One turn's reads (view, grep, ls) show at most ``MAX_READ_CHARS_PER_TURN``
  characters together: a view is shortened to what is left, and a read with
  less than ``MIN_READ_CHARS`` left is not run and says so. A turn's reads then
  fit the history whole (OMN-20291).
* After ``MAX_READ_ONLY_TURNS`` turns in a row that read and change no file,
  the next turn's prompt says its reads are refused, and they are: it may
  write, edit, format, run checks or finish. A file change ends the streak; a
  refused turn that still changes nothing allows one more reading turn.
* Writes are confined: a write, edit or replace_in_files whose path leaves the
  worktree (an absolute path outside it, or one that climbs out with ``..``),
  touches ``.git``, or matches no writable glob is refused and the refusal is
  fed back. Nothing is written for it. An absolute path inside the worktree is
  used, and recorded, as its worktree-relative form: the loop itself prints
  such paths in check commands (OMN-20291).
* An edit whose old_string is absent is retried once with each line's leading
  and trailing whitespace free, and applied only when that finds exactly one
  place whose lines after the first all moved by the same indentation (the
  first may move on its own); new_string moves back the same way. An edit
  whose result is already in the file is reported applied and writes nothing
  (OMN-20291).
* The request may declare the task's ``file_list``. ``replace_in_files`` then
  reaches only those files: a glob narrows the list and never widens it, and a
  named file outside it is refused. A listed file without old_string is skipped
  and reported, not a failed call, and so is a file the replacement was
  already applied to. The turn prompt states the file list as the
  only edit scope and that helper scripts are not available (OMN-20291).
* A refused action (a write outside the writable scope, a read while reads are
  paused) is recorded with ``refused`` set: the tool_use budget counts it
  apart from the calls that ran, because it changed and showed nothing.
* ``run_check`` runs only a check the request declares, by name; an undeclared
  name is refused. There is no shell tool.
* ``finish`` runs every declared check. All passing ends the loop
  ``accepted``; otherwise the failures are fed back and the loop continues.
* Two failing check rounds in a row with the same check fingerprints over the
  same diff end the loop ``no_progress``.
* Two failed ``onex delegate`` runs in a row (no reply at all) end the loop
  ``delegate_failed``. An unusable reply is fed back like any other failure.
* At the turn cap the checks run once more; passing is ``accepted``, failing
  is ``budget_exhausted``.
* An existing loop receipt refuses a fresh run before any turn.
* A request that declares a code interface is sized before the first turn
  against the limit the settings store holds for its model, and split when over
  it: one turn per part, the answers joined and checked by name, the declared
  checks run on the joined result, and the loop goes on from there if they fail
  (OMN-28244). An unknown limit leaves the loop as above; the receipt's
  ``code_job`` says so.

The receipt holds every turn's run id, actions with their full arguments and
observations, the sha256 of each file an action wrote (so
``handlers.replay`` can rebuild any turn's worktree), the
diff, the check results and the tool_use rubric verdict. The result carries none of the
file content. Its ``resume`` block allows ``--resume`` after delegate_failed,
archiving the prior receipt as ``loop_receipt.<n>.json``; the turn cap spans
all resumed segments.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import posixpath
import re
import shlex
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from pydantic import ValidationError

from omnimarket.handlers.code_edit_ports_from_overlay import (
    build_code_edit_ports_from_overlay,
)
from omnimarket.handlers.code_job_event_publisher import (
    STORE_CODE_JOB_EVENTS,
)
from omnimarket.handlers.execution_budget_overlay import (
    EXECUTION_BUDGET_OVERLAY_ID,
    resolve_execution_budget,
)
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
    NodeOverlayStoreUnansweredError,
)
from omnimarket.handlers.routing.delegation_limits import TIME_BUDGET_OVERLAY_ID
from omnimarket.models.model_code_edit_loop_overlay import (
    CODE_EDIT_LOOP_OVERLAY_ID,
    ModelCodeEditLoopOverlay,
)
from omnimarket.models.model_code_edit_ports_overlay import (
    CODE_EDIT_PORTS_OVERLAY_ID,
)
from omnimarket.models.model_delegated_code_edit import ModelInheritedCodeEditRequest
from omnimarket.models.model_delegation_split_recombine import (
    ModelDelegationSplitUnit,
)
from omnimarket.models.model_generation_budget import (
    ModelGenerationBudget,
    ModelGenerationLimit,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.close_service import (
    CODE_JOB_CLOSE,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.code_job import (
    CodePartFailedError,
    plan_code_job,
    run_code_parts,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.code_job_events import (
    CodeJobAnnouncer,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.turn_protocol import (
    RESPONSE_CONTRACT,
    TOOL_SCHEMAS,
    HistoryAction,
    HistoryTurn,
    build_turn_prompt,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_code_job_record import (
    ModelCodeJobCheck,
    ModelCodeJobRecord,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    MAX_BULK_FILES,
    MAX_OBSERVATION_BYTES,
    MAX_READ_CHARS_PER_TURN,
    MAX_READ_ONLY_TURNS,
    MAX_VIEW_BYTES,
    MAX_VIEW_WINDOW_BYTES,
    MAX_WRITE_BYTES,
    MIN_READ_CHARS,
    VIEW_WINDOW_LINES,
    WRITING_TOOLS,
    EnumCodeEditStatus,
    EnumCodeEditTool,
    ModelCheckResult,
    ModelCodeEditAction,
    ModelCodeEditResult,
    ModelDeclaredCheck,
    ModelDelegatedCodeEditRequest,
    ModelObservation,
    ModelTurnReply,
    bound_error,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.protocols.protocol_delegated_code_edit_ports import (
    DelegateCallLostError,
    DelegatePinViolationError,
    DiffReadError,
    ProtocolCodeJobEventPublisher,
    ProtocolDelegatedCodeEditPorts,
    ResumeRefusedError,
    WorkspacePathError,
)

#: The loop receipt schema written now. v2 adds each action's full arguments and
#: the digests of the files it wrote; v1 receipts still resume.
RECEIPT_SCHEMA = "delegated-code-edit-loop-receipt.v2"
RECEIPT_SCHEMA_V1 = "delegated-code-edit-loop-receipt.v1"
#: The turn prompt's character budget before it is shrunk to fit.
PROMPT_CHARS = 90_000
#: One argv word on Linux is bounded at 128 KiB; the prompt travels as one.
PROMPT_BYTES = 120_000


def decide_generation_limit(
    source: str,
    requested_seconds: int | None,
    declared_seconds: int | None,
    existing_seconds: int | None,
) -> tuple[int | None, str, bool]:
    if source in ("invalid", "unreadable"):
        return (None, source, True)
    if source == "absent":
        if requested_seconds is not None:
            return (requested_seconds, "missing_setting", False)
        return (existing_seconds, "missing_setting", False)
    if declared_seconds is None:
        return (None, "invalid", True)
    if requested_seconds is not None and requested_seconds != declared_seconds:
        return (requested_seconds, "caller_differs", False)
    return (declared_seconds, "stored", False)


def _prior_budget(
    prior: dict[str, object] | None, request: ModelDelegatedCodeEditRequest
) -> tuple[int, bool]:
    """Read cumulative consumption before a resume can archive its own evidence."""
    if prior is None:
        return 0, isinstance(request, ModelInheritedCodeEditRequest)
    result = prior.get("result")
    if isinstance(result, dict):
        recorded = result.get("generation_budget")
        if recorded is not None:
            try:
                previous = ModelGenerationBudget.model_validate(recorded)
            except ValidationError as exc:
                raise ResumeRefusedError(
                    "invalid elapsed time or budget evidence"
                ) from exc
            return previous.elapsed_ms, previous.loop.requested_seconds is None
        # Earlier receipts recorded only the elapsed duration of their last segment.
        elapsed = result.get("wall_ms")
        if type(elapsed) is int and elapsed >= 0:
            return elapsed, False
    raise ResumeRefusedError("missing or invalid elapsed time")


def _generation_limit(
    request: ModelDelegatedCodeEditRequest, *, loop: bool, inherited: bool = False
) -> ModelGenerationLimit:
    """Project the winning store field before admitting an edit or its resume."""
    requested = request.wall_budget_seconds if loop and not inherited else None
    declared = None
    existing = request.wall_budget_seconds if loop else None
    name = CODE_EDIT_LOOP_OVERLAY_ID if loop else EXECUTION_BUDGET_OVERLAY_ID
    field_name = (
        f"{name}.wall_budget_seconds"
        if loop
        else f"{name}.execution_budgets.{request.task_type}.task_class_timeout_ceiling_seconds"
    )
    source = "absent"
    try:
        if loop:
            declared = load_store_setting(
                CODE_EDIT_LOOP_OVERLAY_ID, ModelCodeEditLoopOverlay
            ).wall_budget_seconds
        else:
            resolved = resolve_execution_budget(request.task_type)
            existing = resolved.budget.task_class_timeout_ceiling_seconds
            if (
                resolved.override
                and resolved.override.task_class_timeout_ceiling_seconds is not None
            ):
                declared = existing
            elif resolved.stored_total is not None:
                field_name = f"{TIME_BUDGET_OVERLAY_ID}.time_budget_seconds"
                declared = existing
        if declared is not None:
            source = "explicit"
    except NodeOverlayNotFoundError:
        if not loop:
            raise
    except NodeOverlayError as exc:
        source = (
            "unreadable"
            if isinstance(exc, NodeOverlayStoreUnansweredError)
            else "invalid"
        )
        if exc.overlay_id and exc.overlay_id != name:
            field_name = exc.overlay_id
    effective, reason, refused = decide_generation_limit(
        source, requested, declared, existing
    )
    origin: Literal[
        "settings_store",
        "caller",
        "packaged",
        "absent",
        "invalid",
        "unreadable",
        "overlay",
    ]
    if source == "invalid":
        origin = "invalid"
    elif source == "unreadable":
        origin = "unreadable"
    elif requested is not None and declared != requested:
        origin = "caller"
    elif declared is not None:
        origin = "settings_store"
    elif loop and existing is not None:
        origin = "overlay"
    else:
        origin = "absent" if loop else "packaged"
    return ModelGenerationLimit(
        requested_seconds=requested,
        declared_seconds=declared,
        effective_seconds=effective,
        field=field_name,
        source=origin,
        reason=reason,
        refused=refused,
    )


def normalise_path(path: str, *, root: str = "") -> str | None:
    """The worktree-relative form of ``path``, or None when it leaves the worktree.

    An absolute path is accepted only under ``root``, the worktree's absolute
    path, and comes back relative to it.
    """
    if not path or "\x00" in path:
        return None
    if path.startswith("/"):
        base = posixpath.normpath(root) if root.startswith("/") else ""
        norm = posixpath.normpath(path)
        if not base or base == "/":
            return None
        if norm == base:
            return "."
        if not norm.startswith(base + "/"):
            return None
        path = norm[len(base) + 1 :]
    norm = posixpath.normpath(path)
    if norm == ".." or norm.startswith("../"):
        return None
    return norm


def glob_regex(glob: str) -> re.Pattern[str]:
    """A worktree glob as a regex: ``*`` and ``?`` stay inside one path segment,
    ``**`` crosses segments (``src/**/*.py`` matches ``src/a.py`` and ``src/b/c.py``)."""
    out: list[str] = []
    i = 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def writable(request: ModelDelegatedCodeEditRequest, path: str) -> bool:
    """Whether ``path`` (already normalised) may be written."""
    if path == "." or path == ".git" or path.startswith(".git/"):
        return False
    return any(glob_regex(glob).match(path) for glob in request.writable_globs)


def _anchor_dir(path: str) -> str:
    """The directory a glob or path is rooted in, up to its first wildcard."""
    head = re.split(r"[*?\[]", path, maxsplit=1)[0]
    return posixpath.dirname(head) if head != path else posixpath.dirname(path)


def relevant_first(
    request: ModelDelegatedCodeEditRequest, paths: list[str]
) -> list[str]:
    """The file index with files near the writable and context paths first, so a
    large repository's index shows the model the files the task is about."""
    anchors = {
        _anchor_dir(p) for p in (*request.writable_globs, *request.context_paths)
    }
    anchors.discard("")

    def near(path: str) -> bool:
        return any(path.startswith(anchor + "/") for anchor in anchors)

    return [p for p in paths if near(p)] + [p for p in paths if not near(p)]


def _turn_revision(replies: Sequence[ModelTurnReply]) -> str:
    """The one model revision every delegate turn of the loop reported, else empty (OMN-24173).

    A turn that reported none, or two turns that reported different ones, leave the try with no
    single revision: the trial driver reads an empty revision as not observed.
    """
    seen = {reply.model_revision for reply in replies if reply.run_id}
    return seen.pop() if len(seen) == 1 else ""


def _cap(text: str, limit: int = MAX_OBSERVATION_BYTES) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [{len(text) - limit} more characters cut]"


_LINE_PREFIX = re.compile(r"^ *\d+\| ?", re.M)


def view_window(
    text: str, path: str, offset: int, *, limit: int = MAX_VIEW_WINDOW_BYTES
) -> str:
    """One page of a file with line numbers, at most ``limit`` characters of
    rows, and how to see the rest."""
    lines = text.splitlines()
    total = len(lines)
    start = max(offset, 1)
    if total and start > total:
        return f"{path} has {total} lines; offset {start} is past the end"
    shown: list[str] = []
    size = 0
    end = start - 1
    for number in range(start, min(total, start - 1 + VIEW_WINDOW_LINES) + 1):
        row = f"{number:>5}| {lines[number - 1]}"
        if size + len(row) + 1 > min(limit, MAX_VIEW_WINDOW_BYTES):
            break
        shown.append(row)
        size += len(row) + 1
        end = number
    head = f"[{path} lines {start}-{end} of {total}]"
    tail = f"\n[more: view {path} with offset={end + 1}]" if end < total else ""
    return head + "\n" + "\n".join(shown) + tail


def _edit_hint(current: str, old: str) -> str:
    """Where the first line of a missing old_string does occur, if anywhere."""
    first = next((line.strip() for line in old.splitlines() if line.strip()), "")
    if not first:
        return ""
    hits = [str(n) for n, line in enumerate(current.splitlines(), 1) if first in line]
    if not hits:
        return " Its first line occurs nowhere in the file; view the file again."
    return (
        f" Its first line occurs at line(s) {', '.join(hits[:5])}; view from there "
        "and copy old_string exactly, without the line-number prefix."
    )


_READING_TOOLS = frozenset(
    {EnumCodeEditTool.VIEW, EnumCodeEditTool.GREP, EnumCodeEditTool.LS}
)


def _already_applied(current: str, old: str, new: str) -> bool:
    """Whether every occurrence of ``old`` in ``current`` sits inside an earlier
    result of the same replacement, so applying it again would only repeat it.

    Only a replacement whose new text contains its old text can be repeated
    (an insertion after a line); any other leaves no old text behind."""
    return (
        bool(new)
        and old in new
        and new in current
        and old not in current.replace(new, "")
    )


def _lead(text: str) -> str:
    """The blanks a line starts with."""
    return text[: len(text) - len(text.lstrip(" \t"))]


def _loose_pattern(old: str) -> re.Pattern[str] | None:
    """old_string with each line's leading and trailing blanks free."""
    lines = old.split("\n")
    if not any(line.strip() for line in lines):
        return None
    parts = [r"[ \t]*" + re.escape(line.strip(" \t")) for line in lines]
    if not lines[-1].strip():
        # old ends with a newline: the next line's indentation is not part of it.
        parts[-1] = ""
    return re.compile(r"[ \t]*\n".join(parts))


def _shift(line: str, by: int) -> str | None:
    """``line`` moved left by ``by`` spaces (right when negative), or None when
    it does not start with the blanks to remove."""
    if not line.strip() or by == 0:
        return line
    if by > 0:
        return line[by:] if line.startswith(" " * by) else None
    return " " * -by + line


def _indent_shift_edit(current: str, old: str, new: str) -> str | None:
    """The file with ``old`` replaced by ``new`` when ``old`` matches exactly one
    place up to indentation, and its lines after the first all moved by the same
    number of spaces (the first line may have moved on its own); ``new`` is moved
    back the same way. Otherwise None.

    A local model copies view rows ``   96|   text`` with one blank too many or
    too few, on every line or on the first line only; the content is right,
    only the indentation shifted.
    """
    pattern = _loose_pattern(old)
    if pattern is None:
        return None
    matches = list(pattern.finditer(current))
    if len(matches) != 1:
        return None
    match = matches[0]
    found = current[match.start() : match.end()].split("\n")
    wanted = old.split("\n")
    at_line_start = match.start() == 0 or current[match.start() - 1] == "\n"
    first: int | None = None
    rest: set[int] = set()
    for number, (have, want) in enumerate(zip(found, wanted, strict=True)):
        if not want.strip() or (number == 0 and not at_line_start):
            continue
        have_lead, want_lead = _lead(have), _lead(want)
        if "\t" in have_lead + want_lead:
            if have_lead != want_lead:
                return None
            shift = 0
        else:
            shift = len(want_lead) - len(have_lead)
        if number == 0:
            first = shift
        else:
            rest.add(shift)
    if len(rest) > 1:
        return None
    later = next(iter(rest)) if rest else (first or 0)
    moved: list[str] = []
    for number, line in enumerate(new.split("\n")):
        shifted = _shift(line, first if number == 0 and first is not None else later)
        if shifted is None:
            return None
        moved.append(shifted)
    replacement = "\n".join(moved)
    if not at_line_start or not old[:1].isspace():
        # The match swallowed the file's own leading blanks of a line old did
        # not indent; keep them.
        replacement = _lead(current[match.start() :]) + replacement.lstrip(" \t")
    return current[: match.start()] + replacement + current[match.end() :]


@dataclass
class _Call:
    """One applied action, as the transcript records it."""

    call_id: str
    tool: str
    arguments: dict[str, object]
    ok: bool
    output: str
    refused: bool = False


@dataclass
class _State:
    paths: tuple[str, ...] = ()
    replies: list[ModelTurnReply] = field(default_factory=list)
    calls: list[_Call] = field(default_factory=list)
    history: list[HistoryTurn] = field(default_factory=list)
    turns: list[dict[str, object]] = field(default_factory=list)
    refusals: int = 0
    last_checks: tuple[ModelCheckResult, ...] = ()
    #: Every check this process ran, in order, with the turn it ran after.
    ran_checks: list[tuple[int, ModelCheckResult]] = field(default_factory=list)
    #: Where the last whole suite begins in ``ran_checks``; a suite that broke off moves nothing.
    suite_at: int | None = None
    #: The last whole declared suite that still belongs to the code, else None (OMN-28279).
    kept_suite: tuple[ModelCheckResult, ...] | None = None
    last_failure_key: str = ""
    summary: str = ""
    good_turn: int = 0
    good_history_len: int = 0
    superseded: list[dict[str, object]] = field(default_factory=list)
    resumes: int = 0
    read_only_streak: int = 0
    empty_finishes: int = 0
    loop_started: float = 0.0
    turn_seconds: list[float] = field(default_factory=list)

    def record_good(self, turn: int) -> None:
        """Snapshot the history boundary after a received reply was processed."""
        self.good_turn = turn
        self.good_history_len = len(self.history)


class _TerminalError(Exception):
    def __init__(
        self,
        status: EnumCodeEditStatus,
        detail: str = "",
        *,
        limit_reached: bool = False,
        final: bool = False,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.limit_reached = limit_reached
        #: The status stands even when the last call was cut off.
        self.final = final


def _refused_finish(turn: int, checks: tuple[ModelCheckResult, ...]) -> HistoryTurn:
    """The history entry that feeds failed checks back to the model."""
    return HistoryTurn(
        turn,
        message="FINISH REFUSED: these checks did not pass:\n"
        + "".join(
            f"- {c.name}: {c.status}\n{_cap(c.output_tail, 2_000)}\n"
            for c in checks
            if c.status != "passed"
        ),
    )


#: Endings that are an interruption, not a verdict: such a loop can resume.
_INTERRUPTIONS = (EnumCodeEditStatus.DELEGATE_FAILED, EnumCodeEditStatus.CUT_OFF)


def _job_checks(checks: tuple[ModelCheckResult, ...]) -> list[ModelCodeJobCheck]:
    return [ModelCodeJobCheck(name=c.name, status=c.status) for c in checks]


class HandlerDelegatedCodeEditOrchestrator:
    """ORCHESTRATOR: sequences the loop's turns through injected ports."""

    def __init__(
        self,
        ports: ProtocolDelegatedCodeEditPorts | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        events: ProtocolCodeJobEventPublisher = STORE_CODE_JOB_EVENTS,
    ) -> None:
        # Optional so the handler constructs at boot from defaults alone; a run
        # without bound ports is refused rather than half-wired.
        self._bound = ports
        self._clock = clock
        self._events = events

    @property
    def _ports(self) -> ProtocolDelegatedCodeEditPorts:
        if self._bound is None:
            ports = build_code_edit_ports_from_overlay()
            if ports is None:
                raise RuntimeError(
                    "no loop ports are bound; the node's ports overlay "
                    f"({CODE_EDIT_PORTS_OVERLAY_ID}) is not configured, and "
                    "`onex code-edit run` binds onex delegate, the worktree "
                    "and the declared checks"
                )
            self._bound = ports
            return ports
        return self._bound

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["ORCHESTRATOR"]:
        return "ORCHESTRATOR"

    async def handle(
        self, request: ModelDelegatedCodeEditRequest
    ) -> ModelCodeEditResult:
        return await asyncio.to_thread(self.run, request)

    # -- the sequence ---------------------------------------------------------

    def run(
        self, request: ModelDelegatedCodeEditRequest, *, resume: bool = False
    ) -> ModelCodeEditResult:
        started = time.monotonic()
        loop_run_id = request.correlation_id
        prior = self._resume_receipt(request) if resume else None
        carry_ms, inherited = _prior_budget(prior, request)
        call = _generation_limit(request, loop=False)
        loop = _generation_limit(request, loop=True, inherited=inherited)
        self._ports.claim_loop_receipt(loop_run_id, resume=resume)
        state = self._seed(prior) if prior is not None else _State()
        seeded, seeded_checks = len(state.replies), state.last_checks
        original = request
        state.loop_started = self._clock() - carry_ms / 1000
        status = EnumCodeEditStatus.INFRA_ERROR
        detail = ""
        limit_reached = final = False
        manifest: tuple[tuple[str, int], ...] = ()
        job: ModelCodeJobRecord | None = None
        announcer: CodeJobAnnouncer | None = None
        sent = (prior or {}).get("code_job_events")
        pairs = sent.items() if isinstance(sent, dict) else ()
        events = {name: said for name, said in pairs if isinstance(said, str)}
        if sent is not None and (
            not isinstance(sent, dict) or len(events) != len(sent)
        ):
            events["earlier"] = "failed: unread record"
        try:
            for limit in (call, loop):
                if limit.refused:
                    raise _TerminalError(
                        EnumCodeEditStatus.INFRA_ERROR,
                        f"{limit.field}: {limit.reason}",
                        final=True,
                    )
            if loop.effective_seconds != request.wall_budget_seconds:
                request = request.model_copy(
                    update={"wall_budget_seconds": loop.effective_seconds}
                )
            if (
                resume
                and loop.effective_seconds is not None
                and carry_ms >= loop.effective_seconds * 1000
            ):
                raise _TerminalError(
                    EnumCodeEditStatus.BUDGET_EXHAUSTED,
                    "wall budget exhausted before resume",
                    limit_reached=True,
                    final=True,
                )
            manifest = self._ports.workspace_files(request)
            context = self._context(request)
            finished: EnumCodeEditStatus | None = None
            start_turn = state.good_turn + 1
            if prior is not None and isinstance(prior.get("code_job"), dict):
                # The receipt keeps the prior record; this segment only traces its own calls.
                try:
                    traced = ModelCodeJobRecord.model_validate(prior["code_job"])
                except ValidationError:
                    # A record of an older form costs the trace, never the job.
                    events |= {f"traced-{state.resumes + 1}": "failed: unread record"}
                else:
                    parts = len(traced.split.parts)
                    announcer = CodeJobAnnouncer(request, traced, parts, self._events)
            if prior is None:
                job, units = self._plan_job(request, state)
                # Before the first model call, on both paths (OMN-28279).
                announcer = CodeJobAnnouncer(request, job, len(units), self._events)
                announcer.planned()
                if units:
                    finished = self._run_parts(request, manifest, state, job, units)
                    start_turn = len(state.turns) + 1
            status = finished or self._turns(
                request, manifest, context, state, start_turn
            )
        except _TerminalError as terminal:
            status, detail = terminal.status, terminal.detail
            limit_reached, final = terminal.limit_reached, terminal.final
        except WorkspacePathError as exc:
            status, detail = EnumCodeEditStatus.INFRA_ERROR, f"workspace: {exc}"
        except Exception as exc:
            status = EnumCodeEditStatus.INFRA_ERROR
            detail = f"unexpected {type(exc).__name__}: {exc}"

        try:
            diff = self._diff_text(request)
        except Exception as exc:
            diff = ""
            if not detail:
                detail = f"diff failed: {type(exc).__name__}: {exc}"
        changed = tuple(
            sorted(
                {
                    line[len("+++ b/") :]
                    for line in diff.splitlines()
                    if line.startswith("+++ b/")
                }
            )
        )
        transcript = self._transcript(request, manifest, state, started)
        try:
            verdict = self._ports.score(request, transcript)
        except Exception as exc:
            verdict = {"error": f"{type(exc).__name__}: {exc}"}
        outcome = verdict.get("verdict", {})
        rubric_outcome = (
            str(outcome.get("outcome", "")) if isinstance(outcome, dict) else ""
        )
        status = status if final else CODE_JOB_CLOSE.ended_status(status, state.replies)
        resume_block = self._resume_block(request, status, diff, state)
        result = ModelCodeEditResult(
            loop_run_id=loop_run_id,
            status=status,
            turns=len(state.replies),
            delegate_run_ids=tuple(r.run_id for r in state.replies if r.run_id),
            changed_paths=changed,
            diff_sha256=hashlib.sha256(diff.encode()).hexdigest() if diff else "",
            resumable=bool(resume_block["resumable"]),
            checks=state.last_checks,
            refusals=state.refusals,
            rubric_outcome=rubric_outcome,
            local_tokens_in=sum(r.tokens_in for r in state.replies),
            local_tokens_out=sum(r.tokens_out for r in state.replies),
            wall_ms=int((time.monotonic() - started) * 1000),
            generation_budget=ModelGenerationBudget(
                call=call,
                loop=loop,
                elapsed_ms=max(
                    carry_ms, round((self._clock() - state.loop_started) * 1000)
                ),
            ),
            model_revision=_turn_revision(state.replies),
            summary=state.summary[:1000],
            detail=bound_error(detail, 300),
            terminal_failure_cause=(
                None if status == EnumCodeEditStatus.ACCEPTED else status.value
            ),
            limit_reached=limit_reached,
        )
        if job is not None and not job.parent_checks:
            job.parent_checks = _job_checks(state.last_checks)
        if announcer is not None:
            ran = prior is None or state.last_checks is not seeded_checks
            announcer.ended(
                status,
                state.replies[seeded:],
                state.last_checks if ran else (),
                state.kept_suite,
                segment=state.resumes + 1,
                first_turn=seeded + 1,
                other_checks=self._other_checks(state),
            )
            events |= announcer.record
        self._ports.write_loop_receipt(
            loop_run_id,
            {
                "schema": RECEIPT_SCHEMA,
                "code_job": job.model_dump(mode="json")
                if job is not None
                else (prior or {}).get("code_job"),
                "code_job_events": events or None,
                "loop_run_id": loop_run_id,
                "correlation_id": request.correlation_id,
                "request": original.model_dump(mode="json"),
                "delegate_run_ids": list(result.delegate_run_ids),
                "turns": state.turns,
                "resume": resume_block,
                "superseded_turns": state.superseded,
                "resumes": state.resumes,
                "diff": diff,
                "checks": [c.model_dump(mode="json") for c in state.last_checks],
                "rubric_verdict": verdict,
                "result": result.model_dump(mode="json"),
                "error": {
                    "status": status.value,
                    "detail": bound_error(detail),
                    "turns": len(state.replies),
                }
                if status != EnumCodeEditStatus.ACCEPTED
                else None,
            },
        )
        return result

    def _resume_receipt(
        self, request: ModelDelegatedCodeEditRequest
    ) -> dict[str, object]:
        """Refuse unsafe resumes before acquiring or archiving a claim."""
        receipt = self._ports.load_loop_receipt(request.correlation_id)
        if receipt is None:
            raise ResumeRefusedError("there is no readable receipt to resume")
        block = receipt.get("resume")
        if not isinstance(block, dict):
            raise ResumeRefusedError(
                "the receipt carries no resume block; it predates resume support"
            )
        if not block.get("resumable"):
            raise ResumeRefusedError(
                str(block.get("reason", "the loop is not resumable"))
            )
        if receipt.get("request") != request.model_dump(mode="json"):
            raise ResumeRefusedError("the request differs from the prior loop request")
        diff = self._diff_text(request)
        digest = hashlib.sha256(diff.encode()).hexdigest() if diff else ""
        if digest != block["diff_sha256"]:
            raise ResumeRefusedError("the worktree diff changed since the prior loop")
        return receipt

    @staticmethod
    def _seed(receipt: dict[str, object]) -> _State:
        """Restore the last good turn, retaining interrupted attempts separately."""
        block = cast(dict[str, object], receipt["resume"])
        good_turn = cast(int, block["last_good_turn"])
        turns = cast(list[dict[str, object]], receipt["turns"])
        result = cast(dict[str, object], receipt["result"])
        state = _State(
            turns=[t for t in turns if cast(int, t["turn"]) <= good_turn],
            history=[
                HistoryTurn.from_json(entry)
                for entry in cast(list[object], block["history"])
            ],
            refusals=cast(int, result["refusals"]),
            summary=cast(str, result["summary"]),
            last_checks=tuple(
                ModelCheckResult.model_validate(c)
                for c in cast(list[object], receipt["checks"])
            ),
            last_failure_key=cast(str, block["last_failure_key"]),
            superseded=[
                *cast(list[dict[str, object]], receipt.get("superseded_turns", [])),
                *(t for t in turns if cast(int, t["turn"]) > good_turn),
            ],
            resumes=cast(int, receipt.get("resumes", 0)) + 1,
            good_turn=good_turn,
        )
        state.good_history_len = len(state.history)
        for turn in state.turns:
            state.replies.append(
                ModelTurnReply(
                    run_id=cast(str, turn["run_id"]),
                    ok=cast(bool, turn["ok"]),
                    model=cast(str, turn["model"]),
                    model_revision=cast(str, turn.get("model_revision", "")),
                    invalid_reason=cast(str, turn["invalid_reason"]),
                    tokens_in=cast(int, turn.get("tokens_in", 0)),
                    tokens_out=cast(int, turn.get("tokens_out", 0)),
                )
            )
            # A v1 receipt is lossy: it retains targets/names and bounded
            # observations, but omits content, patterns and other arguments.
            for number, action in enumerate(
                cast(list[dict[str, object]], turn["actions"]), start=1
            ):
                recorded = action.get("arguments")
                arguments = (
                    cast(dict[str, object], recorded)
                    if isinstance(recorded, dict)
                    else {"path": action["target"]}
                    if action.get("target")
                    else ({"name": action["name"]} if action.get("name") else {})
                )
                state.calls.append(
                    _Call(
                        call_id=f"t{turn['turn']}a{number}",
                        tool=cast(str, action["tool"]),
                        arguments=arguments,
                        ok=cast(bool, action["ok"]),
                        output=cast(str, action["output"]),
                        refused=bool(action.get("refused", False)),
                    )
                )
        return state

    def _resume_block(
        self,
        request: ModelDelegatedCodeEditRequest,
        status: EnumCodeEditStatus,
        diff: str,
        state: _State,
    ) -> dict[str, object]:
        """Resume metadata for every verdict or interruption."""
        interrupted = status in _INTERRUPTIONS
        resumable = interrupted and state.good_turn < request.max_turns
        if resumable:
            reason = (
                f"resumable from turn {state.good_turn + 1} "
                f"({request.max_turns - state.good_turn} turns left)"
            )
        elif interrupted:
            reason = (
                f"{status.value} with no turn left to resume into "
                f"(last good turn {state.good_turn} of {request.max_turns})"
            )
        else:
            reason = (
                f"status {status.value} is a verdict, not an interruption; "
                f"{len(state.turns)} turns used of {request.max_turns}; "
                "only a delegate_failed or cut_off loop resumes"
            )
        history: list[dict[str, object]] = []
        size = 0
        if resumable:
            for entry in reversed(state.history[: state.good_history_len]):
                kept = entry.to_json()
                length = len(json.dumps(kept))
                if size + length > 120_000:
                    break
                history.append(kept)
                size += length
            history.reverse()
        return {
            "resumable": resumable,
            "reason": reason,
            "last_good_turn": state.good_turn,
            "turns_used": len(state.turns),
            "max_turns": request.max_turns,
            "diff_sha256": hashlib.sha256(diff.encode()).hexdigest() if diff else "",
            "last_failure_key": state.last_failure_key,
            "history": history,
            "command": (
                f"onex code-edit run --resume {request.correlation_id} "
                f"--state-root {shlex.quote(self._ports.state_root)}, "
                "with the same delegate flags"
            )
            if resumable
            else "",
        }

    def _context(
        self, request: ModelDelegatedCodeEditRequest
    ) -> tuple[tuple[str, str], ...]:
        shown: list[tuple[str, str]] = []
        for raw in request.context_paths:
            path = normalise_path(raw)
            if path is None or path == ".":
                raise _TerminalError(
                    EnumCodeEditStatus.INFRA_ERROR,
                    f"context path {raw!r} leaves the worktree",
                )
            shown.append((path, self._ports.read_file(request, path)[:MAX_VIEW_BYTES]))
        return tuple(shown)

    def _turns(
        self,
        request: ModelDelegatedCodeEditRequest,
        manifest: tuple[tuple[str, int], ...],
        context: tuple[tuple[str, str], ...],
        state: _State,
        start_turn: int = 1,
    ) -> EnumCodeEditStatus:
        state.paths = tuple(path for path, _ in manifest)
        index = relevant_first(request, [path for path, _ in manifest])
        failed_delegates = 0
        wall_stopped = False
        for turn in range(start_turn, request.max_turns + 1):
            if request.wall_budget_seconds is not None and state.turn_seconds:
                elapsed = self._clock() - state.loop_started
                if elapsed + max(state.turn_seconds) > request.wall_budget_seconds:
                    wall_stopped = True
                    break
            prompt = self._prompt(
                request,
                index,
                context,
                state,
                turn,
                reads_paused=state.read_only_streak >= MAX_READ_ONLY_TURNS,
            )
            reply, record = self._ask(request, prompt, turn, state)
            if not reply.ok and not reply.raw_text:
                failed_delegates += 1
                state.history.append(
                    HistoryTurn(
                        turn,
                        message=f"TURN {turn}: the delegate run failed: "
                        f"{reply.invalid_reason[:300]}\n",
                    )
                )
                if failed_delegates >= 2:
                    raise _TerminalError(
                        EnumCodeEditStatus.DELEGATE_FAILED,
                        bound_error(
                            "two delegate runs failed in a row: " + reply.invalid_reason
                        ),
                    )
                continue
            failed_delegates = 0
            if not reply.ok or not reply.actions:
                reason = reply.invalid_reason or "the reply carried no actions"
                state.history.append(
                    HistoryTurn(
                        turn,
                        message=f"TURN {turn}: your reply was unusable: {reason[:300]}. "
                        "Reply with one JSON object with an actions list.\n",
                    )
                )
                state.record_good(turn)
                continue
            try:
                finished = self._apply_turn(request, turn, reply, record, state)
                if finished:
                    diff = self._diff_text(request)
                    if not diff.strip():
                        state.empty_finishes += 1
                        state.history.append(
                            HistoryTurn(
                                turn,
                                message="FINISH REFUSED: no file in the worktree has changed. "
                                "The task needs a change to a writable file; write it, then finish.\n",
                            )
                        )
                        if state.empty_finishes >= request.max_no_change_finishes:
                            raise _TerminalError(
                                EnumCodeEditStatus.NO_CHANGE,
                                f"finish was called {state.empty_finishes} times with no file changed",
                            )
                        continue
                    checks = self._run_checks(request, state)
                    self._record_finish(request, checks, state)
                    if all(c.status == "passed" for c in checks):
                        return EnumCodeEditStatus.ACCEPTED
                    state.history.append(_refused_finish(turn, checks))
                    self._progress_or_stop(request, checks, state)
            finally:
                state.record_good(turn)
        n = len(state.turn_seconds)
        if not self._diff_text(request).strip():
            detail = (
                f"the wall budget ({request.wall_budget_seconds} s) was reached after {n} turns with no file changed"
                if wall_stopped
                else f"the turn cap ({request.max_turns}) was reached with no file changed"
            )
            raise _TerminalError(
                EnumCodeEditStatus.NO_CHANGE, detail, limit_reached=True
            )
        checks = self._run_checks(request, state)
        if all(c.status == "passed" for c in checks):
            return EnumCodeEditStatus.ACCEPTED
        detail = (
            f"the wall budget ({request.wall_budget_seconds} s) was reached after {n} turns with checks failing"
            if wall_stopped
            else f"the turn cap ({request.max_turns}) was reached with checks failing"
        )
        raise _TerminalError(
            EnumCodeEditStatus.BUDGET_EXHAUSTED, detail, limit_reached=True
        )

    def _ask(
        self,
        request: ModelDelegatedCodeEditRequest,
        prompt: str,
        turn: int,
        state: _State,
    ) -> tuple[ModelTurnReply, dict[str, object]]:
        """One model turn: the delegate run and its record, before anything is applied."""
        turn_started = self._clock()
        left_pin: DelegatePinViolationError | None = None
        lost: DelegateCallLostError | None = None
        try:
            reply = self._ports.delegate(request, prompt, RESPONSE_CONTRACT, turn)
        except DelegatePinViolationError as exc:
            left_pin = exc
            reply = exc.reply or ModelTurnReply(
                run_id="", ok=False, invalid_reason=bound_error(str(exc))
            )
        except DelegateCallLostError as exc:
            # Any other error of the port came before a call was started and is no call.
            lost = exc
            reply = exc.reply or ModelTurnReply(
                run_id="", ok=False, invalid_reason=bound_error(str(exc))
            )
        finally:
            state.turn_seconds.append(self._clock() - turn_started)
        if not reply.run_id and (reply.ok or reply.raw_text):
            # Model output the receipt cannot name by its `onex delegate`
            # run is a model call outside the delegation path (AC2 of
            # OMN-20287): it is a failed delegate, never applied.
            reply = reply.model_copy(
                update={
                    "ok": False,
                    "actions": (),
                    "raw_text": "",
                    "invalid_reason": "the model reply carries no onex delegate run id",
                }
            )
        state.replies.append(reply)
        record: dict[str, object] = {
            "turn": turn,
            "run_id": reply.run_id,
            "ok": reply.ok,
            "model": reply.model,
            "model_revision": reply.model_revision,
            "cut_off": reply.cut_off,
            "refused_by": list(reply.refused_by),
            "tokens_in": reply.tokens_in,
            "tokens_out": reply.tokens_out,
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "invalid_reason": bound_error(reply.invalid_reason),
            "actions": [],
        }
        state.turns.append(record)
        if left_pin is not None:
            # No further turn is sent once one left the pinned backend; its calls stay in the trace.
            raise _TerminalError(
                EnumCodeEditStatus.DELEGATE_FAILED,
                bound_error(str(left_pin)),
                final=True,
            ) from left_pin
        if lost is not None:
            raise lost.__cause__ or lost
        return reply, record

    def _plan_job(
        self, request: ModelDelegatedCodeEditRequest, state: _State
    ) -> tuple[ModelCodeJobRecord, tuple[ModelDelegationSplitUnit, ...]]:
        """Size and split the job before the first model turn (OMN-28244)."""
        interface = request.code_interface
        unwritable = sorted(
            {
                item.path
                for item in (interface.names if interface is not None else ())
                if normalise_path(item.path) != item.path
                or not writable(request, item.path)
            }
        )
        if unwritable:
            raise _TerminalError(
                EnumCodeEditStatus.INFRA_ERROR,
                "declared interface paths are not writable: " + ", ".join(unwritable),
            )
        return plan_code_job(
            request,
            at_ms=int((self._clock() - state.loop_started) * 1000),
        )

    def _run_parts(
        self,
        request: ModelDelegatedCodeEditRequest,
        manifest: tuple[tuple[str, int], ...],
        state: _State,
        job: ModelCodeJobRecord,
        units: tuple[ModelDelegationSplitUnit, ...],
    ) -> EnumCodeEditStatus | None:
        """One turn per part, then the joined modules and the declared checks on
        them. ``None`` when the checks fail and the loop goes on."""
        interface = request.code_interface
        if interface is None:
            return None
        state.paths = tuple(path for path, _ in manifest)
        base = {
            unit.path: self._ports.read_file(request, unit.path)
            if unit.path in state.paths
            else ""
            for unit in units
        }
        records: list[dict[str, object]] = []

        def ask(prompt: str) -> tuple[int, int, ModelTurnReply]:
            turn = len(state.turns) + 1
            elapsed = self._clock() - state.loop_started
            if turn > request.max_turns or (
                request.wall_budget_seconds is not None
                and state.turn_seconds
                and elapsed + max(state.turn_seconds) > request.wall_budget_seconds
            ):
                raise _TerminalError(
                    EnumCodeEditStatus.BUDGET_EXHAUSTED,
                    f"the turn cap or wall budget was reached after {turn - 1} "
                    "turns of a split job",
                    limit_reached=True,
                )
            reply, record = self._ask(request, prompt, turn, state)
            records.append(record)
            state.history.append(
                HistoryTurn(
                    turn,
                    message=f"TURN {turn}: one part of the change was asked for.\n",
                )
            )
            state.record_good(turn)
            return turn, int(elapsed * 1000), reply

        try:
            joined = run_code_parts(
                interface,
                request.correlation_id,
                units,
                base,
                job,
                ask,
            )
        except CodePartFailedError as exc:
            raise _TerminalError(
                EnumCodeEditStatus.DELEGATE_FAILED, bound_error(str(exc))
            ) from exc
        if joined.status == "refused":
            raise _TerminalError(
                EnumCodeEditStatus.CHECKS_FAILED,
                "join refused: "
                + "; ".join(
                    f"{r.unit_id} {r.name} {r.reason}" for r in joined.refusals
                ),
            )
        turn = len(state.turns)
        writes = tuple(
            ModelCodeEditAction(
                tool=EnumCodeEditTool.WRITE, file_path=m.path, content=m.source
            )
            for m in joined.modules
            if m.source != base[m.path]
        )
        if writes:
            # The join is applied through the loop's own write step, so it is
            # confined, recorded and replayed like any other write.
            self._apply_turn(
                request,
                turn,
                ModelTurnReply(
                    run_id=state.replies[-1].run_id, ok=True, actions=writes
                ),
                records[-1],
                state,
            )
            failed = [
                str(action["output"])
                for action in cast("list[dict[str, object]]", records[-1]["actions"])
                if not action["ok"]
            ]
            if failed:
                raise _TerminalError(
                    EnumCodeEditStatus.INFRA_ERROR,
                    "a joined module could not be written: " + "; ".join(failed),
                )
        if not self._diff_text(request).strip():
            return None
        checks = self._run_checks(request, state)
        job.parent_checks = _job_checks(checks)
        if all(c.status == "passed" for c in checks):
            return EnumCodeEditStatus.ACCEPTED
        state.history.append(_refused_finish(turn, checks))
        self._progress_or_stop(request, checks, state)
        state.record_good(turn)
        return None

    @staticmethod
    def _prompt(
        request: ModelDelegatedCodeEditRequest,
        index: list[str],
        context: tuple[tuple[str, str], ...],
        state: _State,
        turn: int,
        *,
        reads_paused: bool = False,
    ) -> str:
        """The turn prompt, shrunk until it fits one argv word."""
        limit = PROMPT_CHARS
        while True:
            prompt = build_turn_prompt(
                request,
                index,
                context if turn == 1 else (),
                state.history,
                turn,
                max_chars=limit,
                reads_paused=reads_paused,
            )
            if len(prompt.encode("utf-8")) <= PROMPT_BYTES or limit <= 20_000:
                return prompt
            limit -= 15_000

    def _apply_turn(
        self,
        request: ModelDelegatedCodeEditRequest,
        turn: int,
        reply: ModelTurnReply,
        record: dict[str, object],
        state: _State,
    ) -> bool:
        shown: list[HistoryAction] = []
        finished = False
        actions_log: list[dict[str, object]] = []
        read_left = MAX_READ_CHARS_PER_TURN
        paused = state.read_only_streak >= MAX_READ_ONLY_TURNS
        read_any = changed_any = False
        for number, given in enumerate(reply.actions, start=1):
            action = self._rebased(request, given)
            reads = action.tool in _READING_TOOLS
            written: dict[str, str] = {}
            if action.tool == EnumCodeEditTool.FINISH:
                finished = True
                state.summary = action.summary
                observation = ModelObservation(
                    ok=True, output="finish: checks run next"
                )
            elif reads and paused:
                observation = ModelObservation(
                    ok=False,
                    output=f"not read: {state.read_only_streak} turns in a row read "
                    "and change no file, so this turn's reads are refused; write or "
                    "edit with what HISTORY shows",
                    refused=True,
                )
            elif reads and read_left < MIN_READ_CHARS:
                observation = ModelObservation(
                    ok=False,
                    output=f"not read: this turn's reads already show "
                    f"{MAX_READ_CHARS_PER_TURN - read_left} characters, the most one "
                    "turn may; edit what you have read, then read more next turn",
                    refused=True,
                )
            else:
                observation, written = self._apply_recorded(
                    request, action, state, read_left
                )
            if reads and observation.ok:
                read_left -= len(observation.output)
            read_any = read_any or reads
            changed_any = changed_any or (
                observation.ok
                and action.tool in WRITING_TOOLS
                and not observation.output.startswith("unchanged")
            )
            arguments = {
                key: value
                for key, value in action.model_dump(
                    mode="json", exclude={"tool"}
                ).items()
                if value
            }
            state.calls.append(
                _Call(
                    call_id=f"t{turn}a{number}",
                    tool=action.tool.value,
                    arguments=arguments,
                    ok=observation.ok,
                    output=observation.output,
                    refused=observation.refused,
                )
            )
            actions_log.append(
                {
                    "tool": action.tool.value,
                    "target": action.target,
                    "files": list(action.file_paths),
                    "name": action.name,
                    "ok": observation.ok,
                    "refused": observation.refused,
                    "output": _cap(observation.output, 2_000),
                    # Full and uncapped: the receipt replays the turn from these.
                    "arguments": arguments,
                    "written_sha256": written,
                }
            )
            shown_args = ", ".join(
                f"{k}={str(v)[:80]!r}"
                for k, v in arguments.items()
                if k not in ("content", "old_string", "new_string")
            )
            path = normalise_path(action.target) if action.target else None
            shown.append(
                HistoryAction(
                    header=f"> {action.tool.value}({shown_args}) -> "
                    f"{'ok' if observation.ok else 'REFUSED/ERROR'}",
                    output=observation.output,
                    view_key=(path, max(action.offset, 1))
                    if observation.ok
                    and path is not None
                    and action.tool == EnumCodeEditTool.VIEW
                    else None,
                    changed_path=path
                    if observation.ok
                    and path is not None
                    and action.tool in WRITING_TOOLS
                    and not observation.output.startswith("unchanged")
                    else "",
                )
            )
        record["actions"] = actions_log
        state.history.append(HistoryTurn(turn, actions=tuple(shown)))
        if changed_any:
            state.read_only_streak = 0
        elif paused:
            # One more reading turn, then the pause again.
            state.read_only_streak = MAX_READ_ONLY_TURNS - 1
        elif read_any:
            state.read_only_streak += 1
        return finished

    def apply_action(
        self,
        request: ModelDelegatedCodeEditRequest,
        action: ModelCodeEditAction,
        paths: tuple[str, ...],
    ) -> tuple[ModelObservation, dict[str, str]]:
        """Apply one action the way the loop does, on a worktree whose file list
        at the start of the loop was ``paths``. Returns the observation and the
        sha256 of each file the action wrote, keyed by path. Replay drives this
        same step, so a replayed edit has the live edit's semantics."""
        return self._apply_recorded(
            request, action, _State(paths=paths), MAX_READ_CHARS_PER_TURN
        )

    def _apply_recorded(
        self,
        request: ModelDelegatedCodeEditRequest,
        action: ModelCodeEditAction,
        state: _State,
        read_left: int,
    ) -> tuple[ModelObservation, dict[str, str]]:
        scope = self._write_scope(request, action, state)
        before = {path: self._digest(request, path) for path in scope}
        try:
            observation = self._apply(request, action, state, read_left)
        finally:
            # Any file that changed, a partial bulk write included, ends the kept suite.
            if state.kept_suite is not None and any(
                self._digest(request, path) != before[path] for path in scope
            ):
                state.kept_suite = None
        if observation.refused or not scope:
            return observation, {}
        written: dict[str, str] = {}
        for path in scope:
            after = self._digest(request, path)
            if after is None:
                continue
            if action.tool == EnumCodeEditTool.REPLACE_IN_FILES:
                if after != before[path]:
                    written[path] = after
            elif observation.ok and not observation.output.startswith("unchanged"):
                written[path] = after
        return observation, written

    @staticmethod
    def _write_scope(
        request: ModelDelegatedCodeEditRequest,
        action: ModelCodeEditAction,
        state: _State,
    ) -> list[str]:
        """The files a writing action could change: its path, its listed files,
        or the writable manifest files its glob matches."""
        if action.tool not in WRITING_TOOLS:
            return []
        if action.tool != EnumCodeEditTool.REPLACE_IN_FILES:
            path = normalise_path(action.file_path or action.path)
            return [path] if path else []
        if action.file_paths:
            named = (normalise_path(path) for path in action.file_paths)
            return sorted({path for path in named if path})
        pattern = glob_regex(action.glob)
        return sorted(
            path
            for path in state.paths
            if pattern.match(path) and writable(request, path)
        )

    def _digest(self, request: ModelDelegatedCodeEditRequest, path: str) -> str | None:
        try:
            text = self._ports.read_file(request, path)
        except WorkspacePathError:
            return None
        return hashlib.sha256(text.encode()).hexdigest()

    @staticmethod
    def _rebased(
        request: ModelDelegatedCodeEditRequest, action: ModelCodeEditAction
    ) -> ModelCodeEditAction:
        """The action with an absolute path inside the worktree made relative, so
        it is applied, shown and recorded as the path it names."""
        updates: dict[str, str] = {}
        for name in ("path", "file_path"):
            value = getattr(action, name)
            if value.startswith("/"):
                rel = normalise_path(value, root=request.workspace_root)
                if rel is not None:
                    updates[name] = rel
        return action.model_copy(update=updates) if updates else action

    def _apply(
        self,
        request: ModelDelegatedCodeEditRequest,
        action: ModelCodeEditAction,
        state: _State,
        read_left: int = MAX_READ_CHARS_PER_TURN,
    ) -> ModelObservation:
        tool = action.tool
        if tool == EnumCodeEditTool.REPLACE_IN_FILES:
            return self._replace_in_files(request, action, state)
        if tool == EnumCodeEditTool.RUN_CHECK:
            check = request.check_named(action.name)
            if check is None:
                state.refusals += 1
                names = ", ".join(c.name for c in request.checks)
                return ModelObservation(
                    ok=False,
                    output=f"refused: {action.name!r} is not a declared check ({names})",
                    refused=True,
                )
            result = self._run_single_check(request, check, state)
            return ModelObservation(
                ok=result.status == "passed",
                output=_cap(
                    f"$ {' '.join(check.argv)}\n{result.status} (exit {result.exit_code})\n"
                    f"{result.output_tail}"
                ),
            )
        raw = action.target or ("." if tool == EnumCodeEditTool.LS else "")
        path = normalise_path(raw) if raw else "."
        if path is None:
            state.refusals += 1
            return ModelObservation(
                ok=False, output=f"refused: {raw!r} leaves the worktree", refused=True
            )
        if tool in WRITING_TOOLS and not writable(request, path):
            state.refusals += 1
            return ModelObservation(
                ok=False,
                output=f"refused: {path} is not writable "
                f"(writable: {', '.join(request.writable_globs)})",
                refused=True,
            )
        try:
            if tool == EnumCodeEditTool.VIEW:
                text = self._ports.read_file(request, path)
                return ModelObservation(
                    ok=True,
                    output=view_window(text, path, action.offset, limit=read_left),
                )
            if tool == EnumCodeEditTool.LS:
                return ModelObservation(
                    ok=True,
                    output=_cap(
                        self._ports.list_dir(request, path),
                        min(MAX_OBSERVATION_BYTES, read_left),
                    ),
                )
            if tool == EnumCodeEditTool.GREP:
                return ModelObservation(
                    ok=True,
                    output=_cap(
                        self._ports.grep(request, action.pattern, path),
                        min(MAX_OBSERVATION_BYTES, read_left),
                    ),
                )
            if tool == EnumCodeEditTool.WRITE:
                if len(action.content.encode()) > MAX_WRITE_BYTES:
                    state.refusals += 1
                    return ModelObservation(
                        ok=False,
                        output=f"refused: content over {MAX_WRITE_BYTES} bytes",
                        refused=True,
                    )
                self._ports.write_file(request, path, action.content)
                lines = action.content.count("\n") + (
                    0 if action.content.endswith("\n") or not action.content else 1
                )
                return ModelObservation(ok=True, output=f"wrote {path} ({lines} lines)")
            if tool == EnumCodeEditTool.FORMAT:
                return self._format(request, path, state)
            # EDIT
            current = self._ports.read_file(request, path)
            old_string, new_string = action.old_string, action.new_string
            if current.count(old_string) == 0 and _LINE_PREFIX.search(old_string):
                # A local model often copies the view's "  12| " prefixes; the
                # file never carries them.
                old_string = _LINE_PREFIX.sub("", old_string)
                new_string = _LINE_PREFIX.sub("", new_string)
            occurrences = current.count(old_string)
            if old_string == new_string:
                # Not a re-sent edit. Replay ab8d7ef6 (OMN-20291) sent this no-op
                # three times and each time was told it "was applied before".
                return ModelObservation(
                    ok=True,
                    output=f"unchanged {path}: old_string and new_string are the "
                    "same text, so this edit changes nothing",
                )
            if (
                new_string
                and current.count(new_string) == 1
                and (
                    occurrences == 0
                    or (
                        old_string in new_string
                        and occurrences == new_string.count(old_string)
                    )
                )
            ):
                # The file already holds this edit's result: a model re-sending
                # an edit it applied in an earlier turn. Applying an insertion
                # again would duplicate it; reporting it failed is untrue.
                return ModelObservation(
                    ok=True,
                    output=f"unchanged {path}: new_string is already there once "
                    "(this edit was applied before)",
                )
            updated: str | None = None
            if occurrences == 0:
                updated = _indent_shift_edit(current, old_string, new_string)
            if updated is None and occurrences != 1:
                hint = _edit_hint(current, old_string) if occurrences == 0 else ""
                return ModelObservation(
                    ok=False,
                    output=f"edit failed: old_string occurs {occurrences} times in "
                    f"{path}; it must occur exactly once.{hint}",
                )
            if updated is None:
                updated = current.replace(old_string, new_string, 1)
            self._ports.write_file(request, path, updated)
            return ModelObservation(ok=True, output=f"edited {path}")
        except WorkspacePathError as exc:
            return ModelObservation(ok=False, output=f"error: {exc}")

    def _replace_in_files(
        self,
        request: ModelDelegatedCodeEditRequest,
        action: ModelCodeEditAction,
        state: _State,
    ) -> ModelObservation:
        """Replace every occurrence independently in each writable target file.

        A glob is a scope, not a list: it expands to the manifest files that are
        writable, a matching file outside the writable globs is counted and
        skipped, and a file without old_string is not a failure. A named file
        without old_string is skipped and reported the same way; a named file
        that is refused or cannot be read is a failure. When the request
        declares the task's file list, a glob only narrows it (a matching file
        outside the list is counted and left alone) and a named file outside it
        is refused (OMN-20291: a glob over every node contract changed files the
        task did not name). A file whose old_string occurs only inside an
        earlier result of the same replacement (an insertion sent twice) is
        skipped as already applied, so a repeated call does not insert again.
        The file cap counts the files a glob would edit,
        those holding old_string, not every file it matches (OMN-20291:
        ``nodes/*/contract.yaml`` matches more than the cap).
        """
        by_glob = not action.file_paths
        listed = {normalise_path(path) or path for path in request.file_list}
        outside = 0
        outside_list = 0
        unmatched = 0
        scope = 0
        skipped: list[str] = []
        done: list[str] = []
        applied = 0
        if not by_glob:
            targets = list(
                dict.fromkeys(
                    normalise_path(path) or path for path in action.file_paths
                )
            )
        else:
            pattern = glob_regex(action.glob)
            matched = sorted(path for path in state.paths if pattern.match(path))
            in_list = [path for path in matched if not listed or path in listed]
            targets = [path for path in in_list if writable(request, path)]
            outside_list = len(matched) - len(in_list)
            outside = len(in_list) - len(targets)
            scope = len(targets)
            holding: list[str] = []
            for name in targets:
                try:
                    text = self._ports.read_file(request, name)
                    if action.old_string not in text:
                        unmatched += 1
                        continue
                    if _already_applied(text, action.old_string, action.new_string):
                        applied += 1
                        continue
                except WorkspacePathError:
                    pass  # reported per file below
                holding.append(name)
            if scope:
                targets = holding
        if (not targets and not (by_glob and scope)) or len(targets) > MAX_BULK_FILES:
            state.refusals += 1
            return ModelObservation(
                ok=False,
                output="refused: replace_in_files has no targets"
                if not targets
                else f"refused: replace_in_files targets over {MAX_BULK_FILES} files",
                refused=True,
            )
        failures: list[str] = []
        edited: list[str] = []
        for raw in targets:
            path = normalise_path(raw)
            if path is None:
                failures.append(f"FAILED {raw}: leaves the worktree")
                continue
            if listed and path not in listed:
                state.refusals += 1
                failures.append(f"FAILED {path}: not in the task's file list")
                continue
            if not writable(request, path):
                state.refusals += 1
                failures.append(f"FAILED {path}: not writable")
                continue
            try:
                current = self._ports.read_file(request, path)
                occurrences = current.count(action.old_string)
                if not occurrences:
                    unmatched += 1
                    if not by_glob:
                        skipped.append(path)
                    continue
                if _already_applied(current, action.old_string, action.new_string):
                    applied += 1
                    if not by_glob:
                        done.append(path)
                    continue
                updated = current.replace(action.old_string, action.new_string)
                if len(updated.encode()) > MAX_WRITE_BYTES:
                    state.refusals += 1
                    failures.append(
                        f"FAILED {path}: content over {MAX_WRITE_BYTES} bytes"
                    )
                    continue
                self._ports.write_file(request, path, updated)
            except WorkspacePathError as exc:
                failures.append(f"FAILED {path}: {exc}")
                continue
            edited.append(f"edited {path} ({occurrences}x)")
        if not edited and not failures and not applied:
            failures.append(
                "FAILED glob: no matched file contains old_string"
                if by_glob
                else "FAILED list: no listed file contains old_string"
            )
        header = (
            f"replace_in_files: {len(edited)} edited, {len(failures)} failed "
            f"of {scope if by_glob else len(targets)}"
        )
        if by_glob:
            header += f"; {unmatched} without old_string, {outside} matched outside the writable globs"
            if listed:
                header += f", {outside_list} matched outside the task's file list"
            if applied:
                header += f", {applied} already applied"
        elif skipped:
            header += f"; {len(skipped)} skipped without old_string"
        report = [f"skipped (no old_string): {', '.join(skipped)}"] if skipped else []
        if done:
            report.append(f"skipped (already applied): {', '.join(done)}")
        if not edited and not failures:
            # Nothing was written: every file already holds this edit's result.
            header = "unchanged " + header
        return ModelObservation(
            ok=not failures,
            output=_cap("\n".join([header, *failures, *report, *edited])),
        )

    def _format(
        self, request: ModelDelegatedCodeEditRequest, path: str, state: _State
    ) -> ModelObservation:
        """Run the declared formatter chain over one writable file, in place."""
        if not request.formatter:
            state.refusals += 1
            return ModelObservation(
                ok=False,
                output="refused: no formatter is declared for this task",
                refused=True,
            )
        if path.startswith("-"):
            state.refusals += 1
            return ModelObservation(
                ok=False, output=f"refused: {path!r} reads as a flag", refused=True
            )
        self._ports.read_file(request, path)
        # A formatter may change any file, whatever it answers.
        state.kept_suite = None
        outputs: list[str] = []
        for formatter in request.formatter:
            argv = (*formatter, path)
            result = self._ports.run_check(
                request, ModelDeclaredCheck(name="format", argv=argv)
            )
            output = (
                f"$ {' '.join(argv)}\n{result.status} (exit {result.exit_code})\n"
                f"{result.output_tail}"
            )
            if result.status != "passed":
                return ModelObservation(ok=False, output=_cap(output))
            outputs.append(output)
        return ModelObservation(
            ok=True,
            output=_cap("\n".join(outputs)),
        )

    @staticmethod
    def _record_finish(
        request: ModelDelegatedCodeEditRequest,
        checks: tuple[ModelCheckResult, ...],
        state: _State,
    ) -> None:
        """The finish call's recorded output is the check round it triggered."""
        finish = next(
            (
                c
                for c in reversed(state.calls)
                if c.tool == EnumCodeEditTool.FINISH.value
            ),
            None,
        )
        if finish is None:
            return
        lines = []
        for result in checks:
            declared = request.check_named(result.name)
            argv = " ".join(declared.argv) if declared is not None else result.name
            lines.append(
                f"$ {argv}\n{result.status} (exit {result.exit_code})\n"
                f"{_cap(result.output_tail, 1_500)}"
            )
        finish.ok = all(c.status == "passed" for c in checks)
        finish.output = _cap("\n".join(lines))

    def _run_checks(
        self, request: ModelDelegatedCodeEditRequest, state: _State
    ) -> tuple[ModelCheckResult, ...]:
        # Forgotten before the suite starts, kept only once every check answered.
        state.kept_suite = None
        begins = len(state.ran_checks)
        checks = tuple(self._ran(request, c, state) for c in request.checks)
        state.suite_at = begins
        state.last_checks = checks
        state.kept_suite = checks
        if any(c.status == "infra_error" for c in checks):
            raise _TerminalError(
                EnumCodeEditStatus.INFRA_ERROR,
                "a declared check could not run: "
                + ", ".join(c.name for c in checks if c.status == "infra_error"),
            )
        return checks

    def _run_single_check(
        self,
        request: ModelDelegatedCodeEditRequest,
        check: ModelDeclaredCheck,
        state: _State,
    ) -> ModelCheckResult:
        """One declared check alone. It never counts as the suite, and a suite is
        kept past it only when the diff read the same before and after."""
        if state.kept_suite is None:
            return self._ran(request, check, state)
        before = self._diff_reading(request)
        try:
            return self._ran(request, check, state)
        finally:
            if before is None or self._diff_reading(request) != before:
                state.kept_suite = None

    def _ran(
        self,
        request: ModelDelegatedCodeEditRequest,
        check: ModelDeclaredCheck,
        state: _State,
    ) -> ModelCheckResult:
        """Run one check and keep its result for the trace, whatever asked for it."""
        result = self._ports.run_check(request, check)
        state.ran_checks.append((len(state.replies), result))
        return result

    @staticmethod
    def _other_checks(state: _State) -> tuple[tuple[int, ModelCheckResult], ...]:
        """What ran outside the last whole suite, in order."""
        ran, begins = state.ran_checks, state.suite_at
        if begins is None:
            return tuple(ran)
        return tuple(ran[:begins] + ran[begins + len(state.last_checks) :])

    def _diff_reading(self, request: ModelDelegatedCodeEditRequest) -> str | None:
        """The diff, or None when it could not be read."""
        try:
            return self._ports.diff(request)
        except Exception:
            return None

    def _diff_text(self, request: ModelDelegatedCodeEditRequest) -> str:
        """The diff; after a failed git read, the text the other reads gave."""
        try:
            return self._ports.diff(request)
        except DiffReadError as exc:
            return exc.partial

    def _progress_or_stop(
        self,
        request: ModelDelegatedCodeEditRequest,
        checks: tuple[ModelCheckResult, ...],
        state: _State,
    ) -> None:
        diff = self._diff_text(request)
        key = hashlib.sha256(
            json.dumps(
                [
                    sorted((c.name, c.status, c.fingerprint) for c in checks),
                    hashlib.sha256(diff.encode()).hexdigest(),
                ]
            ).encode()
        ).hexdigest()
        if key == state.last_failure_key:
            raise _TerminalError(
                EnumCodeEditStatus.NO_PROGRESS,
                "the same check failures over the same diff twice in a row",
            )
        state.last_failure_key = key

    def _transcript(
        self,
        request: ModelDelegatedCodeEditRequest,
        manifest: tuple[tuple[str, int], ...],
        state: _State,
        started: float,
    ) -> dict[str, object]:
        """The run as the tool_use rubric reads it (built by the scoring port)."""
        return {
            "request_text": request.task,
            "answer_text": state.summary,
            "tool_schemas": [dict(schema) for schema in TOOL_SCHEMAS],
            "calls": [
                {
                    "call_id": call.call_id,
                    "tool_name": call.tool,
                    "arguments_json": json.dumps(call.arguments, sort_keys=True),
                    "status": "ok" if call.ok else "error",
                    "output": call.output,
                    "refused": call.refused,
                }
                for call in state.calls
            ],
            "turn_count": len(state.replies),
            "engine": next(
                (reply.model for reply in reversed(state.replies) if reply.model), ""
            ),
            "wall_time_ms": int((time.monotonic() - started) * 1000),
            "workspace_files": [[path, lines] for path, lines in manifest],
            "execution_results": [
                [target, result.status == "passed"]
                for result in state.last_checks
                for declared in [request.check_named(result.name)]
                if declared is not None
                for target in declared.targets
            ],
        }


__all__ = [
    "RECEIPT_SCHEMA",
    "RECEIPT_SCHEMA_V1",
    "HandlerDelegatedCodeEditOrchestrator",
    "glob_regex",
    "normalise_path",
    "relevant_first",
    "view_window",
    "writable",
]
