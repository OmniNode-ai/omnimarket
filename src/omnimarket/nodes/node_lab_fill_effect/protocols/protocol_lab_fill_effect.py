# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ports the lab-fill effect handlers act through (OMN-20668).

Every handler takes its ports in its constructor, so the golden and error chains
run against fakes and the deployment wires the local adapters
(``local_lab_fill_adapters``) or its own. A port that cannot answer raises
``LabFillPortError``; the handler turns it into a typed result, never a silence.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from omnimarket.models.lab_fill.model_lab_fill_closer import (
    ModelLabFillBuiltReport,
    ModelLabFillTerminalRow,
)
from omnimarket.models.ticket_query.model_ticket_facts import ModelTicketFactsOutput
from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)


class LabFillPortError(RuntimeError):
    """A port could not read or act; the message names what failed."""


@dataclass(frozen=True)
class LabFillCommandOutcome:
    """The exit status and output of one command a port ran."""

    returncode: int
    stdout: str
    stderr: str


class ProtocolLabFillClock(Protocol):
    def now_epoch_s(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class ProtocolLabFillPlacementReader(Protocol):
    """The remote-lane runner's own pool read and its limited-host markers."""

    def read_pool(self) -> Sequence[Mapping[str, object]]: ...

    def limited_hosts(self) -> frozenset[str]: ...


class ProtocolLabFillLedgerReader(Protocol):
    """Reads the rolling ledger for this fire's STATUS row."""

    def status_row_time(self, run_key: str) -> str | None: ...


class ProtocolLabFillCloudFacts(Protocol):
    """The ledger's newest host=cloud CLAIM (OMN-21881); LabFillPortError when the ledger is unread."""

    def newest_cloud_claim(self) -> str | None: ...


class ProtocolLabFillApprovedWork(Protocol):
    """The declared approved-work list: its depth, every row, and one row by id."""

    def depth(self, path: str) -> int | None: ...

    def list_rows(self, path: str) -> Sequence[Mapping[str, object]]: ...

    def row(self, path: str, row_id: str) -> Mapping[str, object]: ...


@dataclass(frozen=True)
class LabFillClaimFacts:
    """The ledger's claim store as read: index records by ticket and the open CLAIM replay.

    Either is the text of why it could not be read; the two fail separately.
    """

    index: Mapping[str, Mapping[str, str]] | str
    open_claims: Sequence[Mapping[str, str]] | str
    staleness_hours: float


class ProtocolLabFillOwnerReader(Protocol):
    """The ownership sources: the claim store, the PR claim registry, the PR watcher and the work-state projection."""

    def claims(self, ledger_path: str, tickets: Sequence[str]) -> LabFillClaimFacts: ...

    def pr_claims(self, cli_path: str) -> Mapping[str, str]: ...

    def watcher_merged(self, state_path: str) -> Mapping[str, Sequence[str]]: ...

    def work_state_owners(
        self, state_path: str, max_age_s: float
    ) -> Mapping[str, Sequence[str]] | None:
        """Ticket -> the live lanes the work-state projection attributes to it, or None when none is published."""
        ...

    def ended_lanes(self, ticket: str) -> Sequence[str]:
        """The lanes that wrote a TERMINAL for the ticket (OMN-27768); unread raises LabFillPortError."""
        ...

    def ticket_state(self, ticket: str) -> str:
        """The ticket's Linear workflow state type (OMN-27768); unread raises LabFillPortError."""
        ...


class ProtocolLabFillTicketFacts(Protocol):
    """A ticket's workflow state type and assignee id, read through node_ticket_query."""

    def read(self, ticket: str) -> ModelTicketFactsOutput: ...


class ProtocolLabFillLiveChecks(Protocol):
    """The checks made for one lane right before its launch; an empty answer clears it."""

    def skip_reason(
        self,
        *,
        ticket: str,
        kind: str,
        pr: str,
        operator_id: str,
        ledger_path: str,
    ) -> tuple[str, str]: ...


class ProtocolLabFillMergedWork(Protocol):
    """The merged pull requests that name a ticket (``repo#number``), read from the PR watcher's state and the canonical clones (OMN-23277, OMN-23376)."""

    def merged_prs(self, ticket: str, state_path: str) -> Sequence[str]: ...

    def built_reports(self, ticket: str) -> Sequence[ModelLabFillBuiltReport]:
        """The ticket's already-built TERMINALs in the ledger (OMN-23376)."""
        ...

    def terminal_rows(self, ticket: str) -> Sequence[ModelLabFillTerminalRow]:
        """Every TERMINAL row the ledger holds for the ticket (OMN-27371)."""
        ...

    def repo_hook_ids(self, repo: str) -> Sequence[str]:
        """The hook ids the repo's .pre-commit-config.yaml declares at its default branch tip (OMN-27371); unread raises LabFillPortError."""
        ...

    def merged_at(self, prs: Sequence[str], state_path: str) -> Mapping[str, str]:
        """The merge time (ISO, UTC) of each named pull request (repo#number) the watcher state holds; one it does not hold is absent (OMN-27371)."""
        ...


class ProtocolLabFillBriefBlocks(Protocol):
    """The committed standing rules and the delegation and lab blocks of a brief."""

    def blocks(self, *, ticket: str, brief_path: str) -> str: ...


class ProtocolLabFillLaneLauncher(Protocol):
    """Runs the remote-lane runner script with the given arguments (``run ... --detach``)."""

    def run(
        self,
        args: Sequence[str],
        *,
        env: Mapping[str, str],
        timeout_s: float,
    ) -> LabFillCommandOutcome: ...


class ProtocolLabFillReceiptReader(Protocol):
    """Reads one runner receipt file; None when it is absent or unreadable."""

    def read(self, path: str) -> Mapping[str, object] | None: ...


class ProtocolLabFillStatusAppender(Protocol):
    """Appends exact ledger rows through the ledger host's bus append."""

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None: ...


class ProtocolLabFillResultWriter(Protocol):
    """Writes the fire's result file for the launchd driver and SessionStart."""

    def write(self, path: str, value: Mapping[str, object]) -> None: ...
