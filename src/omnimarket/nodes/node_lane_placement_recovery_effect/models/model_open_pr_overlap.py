# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed inputs and results of the lane open-pull-request check (OMN-27766)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class ModelOpenPrRecord:
    """One open or draft pull request the watcher state holds; key like "other-repo#1636"."""

    key: str
    state: str
    draft: bool
    title: str
    head_ref: str
    body: str = ""
    files: tuple[str, ...] | None = None
    queued: bool = False  # the watcher record's top-level ``queued``: the pull request sits in the merge queue
    queue_position: int | None = (
        None  # the watcher record's ``queue.position`` (None when it holds none)
    )
    updated_at: str = ""  # the watcher record's ``facts.updated_at`` (UTC ``%Y-%m-%dT%H:%M:%SZ``; "" when it holds none)


@dataclass(frozen=True)
class ModelBriefSubject:
    """What the brief's prose names: the ticket, its branch, the files it touches and the PRs it supersedes."""

    ticket: str | None
    branch: str | None
    files: tuple[str, ...]
    supersedes: tuple[str, ...]
    continues: tuple[str, ...] = ()
    cites: tuple[
        str, ...
    ] = ()  # ``cites-pr=<repo>#<n>``: the Task names the pull request to read it, never to work on it
    named: tuple[
        str, ...
    ] = ()  # the repo#n keys the Task section names (``repo#n``, ``owner/repo#n`` or a bare ``#n`` of the brief's repo)
    queued_ack: tuple[
        str, ...
    ] = ()  # ``queued-pr-ack=<repo>#<n>``: the brief accepts that the continued PR is in the merge queue
    fix_sites: tuple[
        str, ...
    ] = ()  # the paths of the brief's ``fix-site:`` and ``creates:`` lines in its own repository (OMN-27734)
    analysis: bool = (
        False  # the brief says ``kind: analysis``: a fix-site overlap only warns
    )


@dataclass(frozen=True)
class ModelOpenPrOverlay:
    """The overlay's values: which kinds refuse, which warn, how many are listed and the watcher-state age bound."""

    refuse_on: tuple[str, ...]
    warn_on: tuple[str, ...]
    max_listed: int
    state_max_age_s: int
    idle_hours: int | None = (
        None  # an unheld draft or one idle this long no longer refuses on fix-site or ticket; None turns the exemption off (OMN-27734)
    )


@dataclass(frozen=True)
class ModelOpenPrOverlapRequest:
    """The brief's subject, the open-PR records and the overlay the check judges against."""

    repo: str
    subject: ModelBriefSubject
    ticket_is_umbrella: bool
    prs: tuple[ModelOpenPrRecord, ...]
    state_age_s: int | None
    overlay: ModelOpenPrOverlay
    holders: Mapping[str, tuple[str, ...]] = field(
        default_factory=dict
    )  # continued PR key -> its live holders, as text
    claim_prs: tuple[
        str, ...
    ] = ()  # the repo#n keys of the brief's CLAIM template pr= cell (the lane's own CLAIM names its PR)
    as_of: datetime | None = (
        None  # the request time idle hours are counted at (None: now)
    )


@dataclass(frozen=True)
class ModelOpenPrOverlapResult:
    """The refusals and warnings the check names, and how many pull requests it examined."""

    refusals: tuple[str, ...]
    warnings: tuple[str, ...]
    checked: int
    own: tuple[
        str, ...
    ] = ()  # the pull requests the brief continues as the lane's own (``continues-pr=``)
    derived: tuple[
        str, ...
    ] = ()  # the pull requests no live lane holds whose ``cites-pr=`` cell the caller writes into the brief (OMN-20788)
