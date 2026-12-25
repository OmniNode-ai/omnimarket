# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of the code graph (rebuild piece 1, OMN-22651).

The graph is the Python import graph of the declared repositories at their default-branch heads:
one entity per module file, an edge per import, and reachability from the declared roots. A run
judges itself against a frozen sample with known-used controls and appends one reading row.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict


class EnumGraphFault(StrEnum):
    """A fault injected on purpose. A run with one is a drill and its row says so."""

    NONE = "none"
    #: The first declared repository cannot be read.
    UNREADABLE_REPO = "unreadable-repo"
    #: Contracts stop linking their node packages to the modules they name. On the live sample this cannot fail the
    #: reading: 2 of its 30 entries and none of its 4 controls reach a module only through a contract link (measured on
    #: h053 2026-11-06: 28 of 30 against a bar of 27, controls 4 of 4). It fails the small fixtures the chain tests use.
    DROP_CONTRACT_LINKS = "drop-contract-links"
    #: The pyproject entry points stop being roots. On the live sample 7 of its 30 entries lose their reach (23 of 30
    #: against a bar of 27, measured on h053 2026-11-06), so this is the break that fails the real reading.
    DROP_ENTRY_POINTS = "drop-entry-points"


class ModelRepoSnapshot(BaseModel):
    """The files of one repository at one commit, as the graph reads them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(min_length=1)
    ref: str = Field(min_length=1)
    head: str = Field(min_length=1)
    #: Repository-relative path to text, only the files the graph reads.
    files: dict[str, str]


class EnumWrittenImportKind(StrEnum):
    """The spelling of one written import."""

    #: ``import a.b`` or ``import a.b as m``.
    IMPORT = "import"
    #: ``from a.b import name`` (a relative one is stored qualified by the importing file's package).
    FROM = "from"
    #: ``from a.b import *``.
    STAR = "star"
    #: A literal ``importlib.import_module("a.b")`` or ``__import__("a.b")`` call.
    IMPORT_MODULE = "import-module"


class ModelWrittenImport(BaseModel):
    """One import as the file wrote it, kept whether or not it resolves to a file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The dotted module, qualified by the importing file's package for a relative import.
    module: str = Field(min_length=1)
    #: The imported name of a ``from`` import (``*`` for a star import); absent for the other kinds.
    name: str | None = None
    alias: str | None = None
    line: int = Field(ge=1)
    kind: EnumWrittenImportKind
    #: Written under ``if TYPE_CHECKING``.
    typing_only: bool = False


class ModelAttributeUse(BaseModel):
    """An attribute chain read through a name an import bound, resolved to the dotted name it reaches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The full dotted name, ``a.mod.f`` for ``m.f`` after ``import a.mod as m``.
    dotted: str = Field(min_length=1)
    line: int = Field(ge=1)
    #: ``module`` (an ``import`` binding), ``from-name`` (a name a ``from`` import bound, which may be
    #: a submodule) or ``import-module`` (a name a literal ``import_module`` call was assigned to).
    via: Literal["module", "from-name", "import-module"]
    #: The dotted name the binding stands for; the use is of what lies below it.
    anchor: str = Field(min_length=1)


class ModelNameUse(BaseModel):
    """A bare name the file reads and binds nowhere itself: what a star import may have supplied."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    line: int = Field(ge=1)


class ModelFileReferences(BaseModel):
    """What one file writes about other modules: imports as written, attribute uses, free names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)
    imports: tuple[ModelWrittenImport, ...] = ()
    attribute_uses: tuple[ModelAttributeUse, ...] = ()
    #: Kept only for a file with a star import.
    free_uses: tuple[ModelNameUse, ...] = ()
    #: The names of the file's module-level literal ``__all__``.
    all_names: tuple[str, ...] = ()


class ModelRepoGraph(BaseModel):
    """What the graph found in one repository."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    head: str
    modules: int = Field(ge=0)
    test_modules: int = Field(ge=0)
    roots: int = Field(ge=0)
    reachable: int = Field(ge=0)
    #: Non-test module paths no root reaches, sorted.
    unreachable: tuple[str, ...] = ()
    #: Of those, the ones a test imports (referenced only by tests), sorted.
    test_only: tuple[str, ...] = ()


class ModelSampleOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    agree: int = Field(ge=0)
    total: int = Field(ge=0)
    controls_reached: int = Field(ge=0)
    controls_total: int = Field(ge=0)
    #: Token-safe reasons for each disagreement and each control not reached.
    misses: tuple[str, ...] = ()


class ModelCodeGraphCommand(BaseModel):
    """Build the graph of every declared repository now."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: A probe run builds and judges and appends nothing.
    write: bool = True
    #: A run with a fault is a drill: its row carries drill=yes and no operational reading reads it.
    fault: EnumGraphFault = EnumGraphFault.NONE


class ModelCodeGraphResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    status: Literal["completed", "failed"]
    verdict: EnumReadingVerdict
    outcome: EnumReadingOutcome
    reasons: tuple[str, ...] = Field(min_length=1)
    fault: EnumGraphFault = EnumGraphFault.NONE
    repos: tuple[ModelRepoGraph, ...] = ()
    #: Listed repositories this host holds no clone of; ``repos`` counts only the ones it read.
    skipped: tuple[str, ...] = ()
    sample: ModelSampleOutcome | None = None
    row_key: str | None = None
    #: ``written``, ``already-written``, ``not-written`` (a probe) or ``append-failed:<why>``.
    ledger: str = "not-written"
    row: str | None = None
    #: Why the run failed: a repository that could not be read, or an append that did not land.
    failure: str | None = None
    #: What the Memgraph version write did: ``not-configured``, ``skipped:<reason>``, ``written:<n>`` or ``failed:<reason>``.
    memgraph: str = "not-configured"


class EnumRefreshOutcome(StrEnum):
    """What the refresh on merge decided: build, skip, defer, or fail."""

    #: Every declared head matches the last build: nothing to rebuild, nothing appended.
    FRESH = "fresh"
    #: A head moved and the build ran and completed.
    REFRESHED = "refreshed"
    #: A head moved but the last build or attempt is younger than the minimum interval, or another
    #: build holds the state directory's lock.
    DEFERRED = "deferred"
    #: A head could not be read, the build failed, or it left no rewritten marker.
    FAILED = "failed"


class ModelCodeGraphRefreshResult(BaseModel):
    """The refresh on merge's decision, and the build's result when it built.

    ``built_at`` and ``built_heads`` are the last build's time and heads as the state directory's
    marker holds them. After a ``refreshed`` build they are read back from the marker that build
    rewrote, never taken from the refresh's own decision time or heads (the build re-snapshots the
    heads, so they can differ); a build that left the marker unrewritten is ``failed``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumRefreshOutcome
    #: When the last build was, from the marker; none when it is absent or unreadable.
    built_at: datetime | None = None
    #: When the refresh last started a build, from its attempt record; none when it never did. A
    #: failed build moves this and not ``built_at``, so the next ticks defer on it.
    attempted_at: datetime | None = None
    #: The heads the last build built, by repository, each truncated to 12 characters.
    built_heads: dict[str, str] = Field(default_factory=dict)
    #: The declared repositories' heads now, each truncated to 12 characters; empty when a head
    #: could not be read.
    current_heads: dict[str, str] = Field(default_factory=dict)
    #: The repositories whose head differs from the last build, in overlay order; every declared
    #: repository when the marker or a head could not be read.
    changed: tuple[str, ...] = ()
    #: Why the outcome is what it is, as one cell-safe token.
    reason: str = Field(min_length=1)
    #: The build's result when the refresh ran it; none when it did not.
    result: ModelCodeGraphResult | None = None


class ModelGraphCheckResult(BaseModel):
    """A pull request's head against its base: modules it adds that no root reaches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    base: str
    head: str
    added: int = Field(ge=0)
    #: Added non-test module paths unreachable at the head and not allowed, sorted.
    flagged: tuple[str, ...] = ()
    #: Added unreachable paths a live allowlist entry excuses, sorted.
    allowed: tuple[str, ...] = ()
    #: Allowlist entries of this repository past their date, each ``<path> expired <date>``.
    expired: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return not self.flagged and not self.expired


class EnumShadowOutcome(StrEnum):
    """What the check would have decided for one pull request."""

    WOULD_PASS = "would-pass"
    WOULD_REFUSE = "would-refuse"
    #: A ref could not be read: no verdict, and the row says so.
    INDETERMINATE = "indeterminate"


class ModelShadowPullRequest(BaseModel):
    """An open pull request the shadow checks: its base branch and the exact head."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(min_length=1)
    number: int = Field(ge=1)
    base_ref: str = Field(min_length=1)
    head_ref: str = Field(min_length=1)
    head_sha: str = Field(min_length=1)


class ModelContractReader(BaseModel):
    """One line outside a contract's node that names the node or one of its topics."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    line: int = Field(ge=1)
    #: The node name or the topic the line names.
    names: str
    #: The pull request whose tree the line was read from.
    pull_request: int = Field(ge=1)


class ModelContractOutsideReaders(BaseModel):
    """The readers outside the node of one contract a pull request changes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contract: str
    in_change: tuple[ModelContractReader, ...] = ()
    in_other_pull_requests: tuple[ModelContractReader, ...] = ()
    #: Other pull requests whose changes could not be read, as ``#<number>:<reason>``.
    unread: tuple[str, ...] = ()


class ModelShadowVerdict(BaseModel):
    """The check's verdict for one pull request, logged and never enforced."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    number: int
    head: str
    outcome: EnumShadowOutcome
    added: int = Field(ge=0, default=0)
    flagged: tuple[str, ...] = ()
    expired: tuple[str, ...] = ()
    #: Why the verdict is indeterminate; empty otherwise.
    reason: str = ""
    #: A report only: it never changes the outcome.
    outside_readers: tuple[ModelContractOutsideReaders, ...] = ()
    #: Why this pull request's changed files could not be read for the report; empty otherwise.
    readers_unread: str = ""


class ModelShadowCommand(BaseModel):
    """Check every open pull request of the declared repositories now, in shadow."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: A probe run checks and appends nothing.
    write: bool = True
    #: A run with a fault is a drill: its row carries drill=yes.
    fault: EnumGraphFault = EnumGraphFault.NONE


class ModelShadowResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    status: Literal["completed", "failed"]
    fault: EnumGraphFault = EnumGraphFault.NONE
    repos: tuple[str, ...] = ()
    verdicts: tuple[ModelShadowVerdict, ...] = ()
    #: The shadow decides nothing: it never holds a merge, whatever it would have refused.
    holds_merge: Literal[False] = False
    row_key: str | None = None
    ledger: str = "not-written"
    row: str | None = None
    failure: str | None = None

    def count(self, outcome: EnumShadowOutcome) -> int:
        return sum(1 for verdict in self.verdicts if verdict.outcome is outcome)
