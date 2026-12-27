# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who authored a ticket's change, read from the records that say so (OMN-28563).

Three sources beside the contracts' proposers, each from a reader that already exists: the commit messages of the
merged changes from the repository clones, the comments of their pull requests from the GitHub gateway node over
the bus, and the reader's closing row from the work ledger reader. Each read carries the ticket, the merged
changes it was made for, when it was made and whether it was complete; ``unread_authorship`` judges those.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.events.enum_ledger_row_type import EnumLedgerRowType
from omnimarket.handlers.install_file_list import git
from omnimarket.handlers.ledger_row_parser import parse_ledger_row
from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelPrTextResult,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    contract_proposers,
    repository_origins,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumAuthorshipSource,
    ModelAuthorshipAsk,
    ModelAuthorshipRead,
    ModelAuthorshipRecord,
    ModelMergedChange,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.rows_read import (
    read_history_rows,
)

logger = logging.getLogger(__name__)

# The name the host's ledger reader overlay lists in ``moved_readers`` for the closer's rows read.
LEDGER_READER = "sprint-closer-authorship"

_TRAILER = re.compile(
    r"^(Onex-Run|Onex-Lane|Onex-Session|Claude-Session): (\S+)$", re.MULTILINE
)
# The trailers a work record row can be compared with; a code session address is on no row.
_NAMING_KEYS = frozenset({"Onex-Run", "Onex-Lane", "Onex-Session"})
_NAME = r"`?([A-Za-z0-9][A-Za-z0-9_:-]*(?:\.[A-Za-z0-9_:-]+)*)"
_COMMENT_NAMES = (
    re.compile(rf"(?m)^actor:[ \t]*{_NAME}"),
    re.compile(rf"(?<![A-Za-z0-9_-])(?:lane|run|session)={_NAME}"),
    re.compile(rf"(?m)^Onex-(?:Run|Lane|Session):[ \t]*{_NAME}"),
)
_PUSHED_CELLS = ("head", "pushed", "pushed_head")

# One gateway read; the closer's start hands in the gateway node's bus client.
PrTextRead = Callable[[ModelGithubGatewayRequest], GithubGatewayResult]


def commit_names(message: str) -> tuple[tuple[str, ...], bool]:
    """Whom a commit message names, and whether each commit it holds names somebody.

    A squash message holds one commit per line that starts with ``* ``; without such a line it is one commit.
    """
    parts = re.split(r"(?m)^(?=\* )", message)
    commits = parts[1:] or parts
    names = {
        value.rsplit("/", 1)[-1] if key == "Claude-Session" else value
        for key, value in _TRAILER.findall(message)
    }
    complete = all(
        any(key in _NAMING_KEYS for key, _ in _TRAILER.findall(commit))
        for commit in commits
    )
    return tuple(sorted(names)), complete


def _commit_messages(clone: Path, sha: str) -> list[str]:
    """The message of a squashed change, or of each commit a merge commit brought in, itself included."""
    parents = git(clone, "log", "-1", "--format=%P", sha).stdout.decode().split()
    span = (f"{parents[0]}..{sha}",) if len(parents) > 1 else ("-1", sha)
    out = git(clone, "log", "--format=%B%x00", *span).stdout.decode()
    return [message.strip() for message in out.split("\x00") if message.strip()]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SprintCloserAuthorReads:
    """The closer's record of who authored: one call reads every source for one ticket."""

    def __init__(
        self,
        home: Path,
        overlay: ModelCloseoutScopeOverlay,
        pr_text_read: PrTextRead | None,
    ) -> None:
        self._home = home
        self._overlay = overlay
        # None: no read of pull request comments was handed in, so that source stays unread.
        self._pr_text_read = pr_text_read
        self.clock: Callable[[], datetime] = _utc_now
        self._lock = threading.Lock()
        # The last ledger window read: its start, when it was read, and its rows.
        self._window: tuple[datetime, datetime, tuple[str, ...]] | None = None

    def __call__(self, ask: ModelAuthorshipAsk) -> ModelAuthorshipRecord:
        proposers = contract_proposers(
            ask.ticket_id,
            ask.contract_ref,
            ask.check_ids,
            self._home,
            self._overlay,
            self.clock(),
            ask.revision,
        )
        if not ask.reader_runs:
            # With no reading there is nothing to accept, so nothing outside is asked.
            return ModelAuthorshipRecord(reads=(proposers,))
        closing, reading_only = self._closing_rows(ask)
        return ModelAuthorshipRecord(
            reads=(proposers, self._committers(ask), self._commenters(ask), closing),
            reading_only_runs=reading_only,
        )

    def _read(
        self,
        ask: ModelAuthorshipAsk,
        source: EnumAuthorshipSource,
        complete: bool,
        names: set[str],
        read_at: datetime | None = None,
    ) -> ModelAuthorshipRead:
        return ModelAuthorshipRead(
            source=source,
            complete=complete,
            read_at=read_at or self.clock(),
            ticket_id=ask.ticket_id,
            revision=ask.revision,
            names=tuple(sorted(names)),
        )

    def _clone(self, repository: str) -> Path | None:
        for declared in self._overlay.pr_repositories:
            if declared.name == repository:
                return clone_path(self._home, declared)
        return None

    def _committers(self, ask: ModelAuthorshipAsk) -> ModelAuthorshipRead:
        names: set[str] = set()
        complete = bool(ask.changes)
        for change in ask.changes:
            clone = self._clone(change.repository)
            if clone is None or change.commit is None:
                complete = False
                continue
            try:
                messages = _commit_messages(clone, change.commit)
            except Exception as exc:
                logger.warning(
                    "%s: commits of %s unread: %s",
                    ask.ticket_id,
                    change.name,
                    type(exc).__name__,
                )
                complete = False
                continue
            complete = complete and bool(messages)
            for message in messages:
                found, named = commit_names(message)
                names.update(found)
                complete = complete and named
        return self._read(ask, EnumAuthorshipSource.CHANGE_COMMITTERS, complete, names)

    def _pr_number(self, change: ModelMergedChange) -> int | None:
        """The pull request of a merged change: named by the change, or by its squash subject."""
        _, _, number = change.name.partition("#")
        if number.isdigit():
            return int(number)
        clone = self._clone(change.repository)
        if clone is None or change.commit is None:
            return None
        subject = git(clone, "log", "-1", "--format=%s", change.commit).stdout.decode()
        found = re.search(r"\(#(\d+)\)\s*$", subject)
        return int(found.group(1)) if found else None

    def _commenters(self, ask: ModelAuthorshipAsk) -> ModelAuthorshipRead:
        names: set[str] = set()
        complete = bool(ask.changes)
        origins = dict(repository_origins(self._home, self._overlay))
        for change in ask.changes:
            try:
                number = self._pr_number(change)
                repo = origins.get(change.repository)
                if number is None or repo is None or self._pr_text_read is None:
                    complete = False
                    continue
                result = self._pr_text_read(
                    ModelGithubGatewayRequest(
                        operation=EnumGithubGatewayOperation.PR_TEXT,
                        repo=repo,
                        pr_number=number,
                    )
                )
            except Exception as exc:
                logger.warning(
                    "%s: comments of %s unread: %s",
                    ask.ticket_id,
                    change.name,
                    type(exc).__name__,
                )
                complete = False
                continue
            if not isinstance(result, ModelPrTextResult):
                complete = False
                continue
            complete = complete and not result.truncated
            for comment in result.comments:
                complete = complete and not comment.body_truncated
                for pattern in _COMMENT_NAMES:
                    names.update(pattern.findall(comment.body))
        return self._read(ask, EnumAuthorshipSource.VERDICT_COMMENTERS, complete, names)

    def window(
        self, since: datetime, *, not_before: datetime
    ) -> tuple[tuple[str, ...], datetime]:
        """The CLAIM and TERMINAL rows since ``since`` and when they were read.

        The last window read serves every ticket it covers until it is older than ``not_before``, so one run
        does not read the ledger once per ticket. One read at a time.
        """
        with self._lock:
            held = self._window
            if held is not None and held[0] <= since and held[1] >= not_before:
                return held[2], held[1]
            read_at = self.clock()
            start = since if held is None else min(since, held[0])
            rows = tuple(
                read_history_rows(LEDGER_READER, start, kinds=("CLAIM", "TERMINAL"))
            )
            self._window = (start, read_at, rows)
            return rows, read_at

    def _closing_rows(
        self, ask: ModelAuthorshipAsk
    ) -> tuple[ModelAuthorshipRead, tuple[str, ...]]:
        """The closing rows of the reader's runs for this ticket.

        Names every run whose closing row names a pushed head; returns beside it the runs whose closing rows name
        none. A run with no closing row for exactly this ticket is in neither.
        """
        source = EnumAuthorshipSource.READER_CLOSING_ROW
        merged = [c.merged_at for c in ask.changes if c.merged_at is not None]
        if not merged:
            return self._read(ask, source, False, set()), ()
        try:
            rows, read_at = self.window(max(merged), not_before=ask.not_before)
        except Exception as exc:
            logger.warning(
                "%s: closing rows unread: %s", ask.ticket_id, type(exc).__name__
            )
            return self._read(ask, source, False, set()), ()
        complete = True
        claimed: dict[tuple[str, str], set[str]] = {}
        closing: list[tuple[str, dict[str, str]]] = []
        for row in rows:
            if ask.ticket_id not in row:
                continue
            try:
                event = parse_ledger_row(row)
                cells = {cell.key: cell.value for cell in event.cells}
                lane = event.row_lane or ""
                if event.row_type is EnumLedgerRowType.CLAIM:
                    key = (event.row_timestamp, lane)
                    claimed.setdefault(key, set()).add(cells.get("run", ""))
                elif event.row_type is EnumLedgerRowType.TERMINAL and tuple(
                    event.tickets
                ) == (ask.ticket_id,):
                    closing.append((lane, cells))
            except ValueError:
                complete = False
        pushed: set[str] = set()
        shown: set[str] = set()
        for lane, cells in closing:
            run = cells.get("run", "")
            closes = cells.get("closes-CLAIM", "")
            if not run and closes:
                runs = claimed.get((closes, lane), set())
                run = next(iter(runs)) if len(runs) == 1 else ""
            if run not in ask.reader_runs:
                continue
            shown.add(run)
            if any(
                cells.get(key, "").strip() not in ("", "none") for key in _PUSHED_CELLS
            ):
                pushed.add(run)
        read = self._read(ask, source, complete, pushed, read_at)
        return read, tuple(sorted(shown - pushed))


__all__ = ["LEDGER_READER", "SprintCloserAuthorReads", "commit_names"]
