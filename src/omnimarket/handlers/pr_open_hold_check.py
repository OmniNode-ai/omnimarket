# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why a pull request may not be opened on a repository now: a HOLD in force, or holds that were not read.

The job PR-open node and the GitHub write gateway both ask here before they open one (OMN-20548). The rows are
the ledger reader node's ``repo-rows`` answer. A HOLD refuses while no RELEASE has lifted it and its ``until=``
has not passed, and its ``repo=`` or ``repos=`` cell names the repository; a ``pr=`` cell beside it does not
narrow that. An unread ledger is never a clear one.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from importlib.resources import files
from typing import Final

import yaml

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    READER_PYTHON_ENV,
    SubprocessLedgerRowsReader,
)
from omnimarket.handlers.ledger_row_grammar import Row, hold_release_state, parse_row
from omnimarket.handlers.work_ledger_text import split_ledger_rows
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRepoRowsReader,
)

__all__ = [
    "HOLD_READER",
    "default_repo_rows_reader",
    "holds_on",
    "read_holds",
    "refusal_for_holds",
    "refusal_for_unread",
    "subprocess_repo_rows_reader",
]

#: The reader name the reader overlay already lists in ``moved_readers`` for a repo-rows read.
HOLD_READER: Final = "pause-check"

_DEFAULTS: Final[dict[str, int]] = yaml.safe_load(
    (files("omnimarket.models") / "contract.yaml").read_text(encoding="utf-8")
)["pr_open_hold_check"]


def subprocess_repo_rows_reader(
    environ: Mapping[str, str], *, timeout_seconds: float
) -> SubprocessLedgerRowsReader:
    """The reader module under this interpreter, which has omnimarket, unless the environment names one."""
    return SubprocessLedgerRowsReader(
        {READER_PYTHON_ENV: sys.executable, **environ},
        timeout_seconds=timeout_seconds,
    )


def default_repo_rows_reader() -> ProtocolLedgerRepoRowsReader:
    return subprocess_repo_rows_reader(
        os.environ, timeout_seconds=_DEFAULTS["timeout_seconds"]
    )


def _repo_name(value: str) -> str:
    """``owner/Name_x`` and ``name-x`` are one repository."""
    return value.strip().rsplit("/", 1)[-1].casefold().replace("_", "-")


def _names_repo(row: Row, repo: str) -> bool:
    wanted = _repo_name(repo)
    return any(
        _repo_name(part) == wanted
        for key in ("repo", "repos")
        for value in row.fields.get(key, [])
        for part in value.replace(",", " ").split()
    )


def _passed(until: str | None, now: datetime) -> bool:
    """True only for an ``until=`` that reads as an instant before ``now``; prose and ``open`` never pass."""
    try:
        end = datetime.fromisoformat(until or "")
    except ValueError:
        return False
    return (end if end.tzinfo else end.replace(tzinfo=UTC)) < now


def holds_on(rows: tuple[str, ...], repo: str, now: datetime) -> tuple[Row, ...]:
    """The HOLD rows in force on ``repo``, each with its whole text."""
    parsed: list[Row] = []
    for raw in split_ledger_rows("\n".join(rows)):
        row = parse_row(raw.split("\n", 1)[0], types=frozenset({"HOLD", "RELEASE"}))
        if row is not None:
            row.text = raw
            parsed.append(row)
    releases = [r for r in parsed if r.row_type == "RELEASE"]
    return tuple(
        row
        for row in parsed
        if row.row_type == "HOLD"
        and row.token("id")
        and _names_repo(row, repo)
        and not _passed(row.value("until"), now)
        and not hold_release_state(row, releases)[0]
    )


def read_holds(
    repo: str, reader: ProtocolLedgerRepoRowsReader, now: datetime
) -> tuple[Row, ...]:
    """The holds in force on ``repo``; raises LedgerReadError when the ledger did not answer."""
    name = repo.rsplit("/", 1)[-1]
    rows = reader.repo_rows(
        reader=HOLD_READER, repo=name, window_hours=_DEFAULTS["window_hours"]
    )
    return holds_on(rows, name, now)


def refusal_for_holds(repo: str, holds: tuple[Row, ...]) -> str:
    said = " ".join(f"hold id={h.token('id')}: {h.text}" for h in holds)
    return f"no pull request opened: HOLD in force on {repo}: {said}"


def refusal_for_unread(repo: str, error: LedgerReadError) -> str:
    return (
        f"no pull request opened: the holds on {repo} were not read, and unread is "
        f"not clear: {error}"
    )
