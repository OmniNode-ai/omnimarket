# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed readings for the removal of an ended run folder.

Standard library only: the host program is one text made of handler and model
files and runs where this package is not installed.
"""

from typing import NamedTuple


class LedgerRow(NamedTuple):
    """One CLAIM or TERMINAL row of the work record."""

    stamp: str
    kind: str
    lane: str
    run: str
    closes: str


class RunFindings(NamedTuple):
    """One field per question, in the order the decision asks them.

    A string field is "" when the question passes and a keep reason when it does
    not; None means the reading failed.
    """

    removal_begun: str | None
    names: str | None
    engine: str | None
    claim: str | None
    start: str | None
    owner: str | None
    history: str | None
    private_git: str | None
    nested: str | None
    index_flags: str | None
    work: str | None
    kept_word: str | None
    leaned_on: str | None
    stop: str | None
    process: str | None
    mount: str | None
    inventory: str | None
    commits: str | None
    archive: str | None
    recheck: str | None


class RunVerdict(NamedTuple):
    goes: bool
    reason: str


class ReadingState(NamedTuple):
    """What one reading saw of the folder, to hold beside another reading."""

    identity: tuple[int, int]
    entries: tuple[tuple[str, str], ...]
    commits: tuple[str, ...]
    sources: tuple[tuple[str, str], ...]


class EndedRun(NamedTuple):
    """One ended run whose folder is asked to go."""

    root: str
    given_root: str
    lane: str
    run: str
    receipt: dict[str, object]
    ledger: str
    references: tuple[str, ...]
    declared: dict[str, object]
    owner: str | None
    kept_words: tuple[str, ...]
    delete: bool


class RetentionAnswer(NamedTuple):
    """What the removal of an ended run folder did and why."""

    archive: str
    removed: list[str]
    pruned: list[str]
    kept: dict[str, str]
    removed_bytes: int
    file_counts: dict[str, int]
    notes: list[str]
    unreadable_foreign: int
    let_through: dict[str, int]
    unreadable_keeper: str
