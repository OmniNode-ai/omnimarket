# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The send gate of one lab-fill lane: what is read about the ticket and the host right before the lane is sent (OMN-23277).

Two defects of the old lab-fill.js send step are closed here. It sent a lane for a ticket whose implementation
pull request had merged (about 45 fill lanes on 2026-11-09 found the work merged and ended done or skipped-owned),
and it sent a brief whose facts live on a fact host to a host that cannot reach it.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from importlib import resources

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.rules_lab_fill_closer import CLOSER_EXEMPT_KINDS, CLOSER_NODE
from omnimarket.models.lab_fill.model_lab_fill_closer import (
    ModelLabFillBuiltReport,
    ModelLabFillTerminalRow,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")


def _send_gate_block() -> dict[str, object]:
    text = (
        resources.files("omnimarket.nodes.node_lab_fill_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    block = (yaml.safe_load(text) or {}).get("send_gate") or {}
    return dict(block)


def _send_gate_strings(key: str) -> tuple[str, ...]:
    values = _send_gate_block().get(key) or ()
    if not isinstance(values, list | tuple):
        return ()
    return tuple(str(v) for v in values)


def _load_fact_hosts() -> tuple[str, ...]:
    """The hosts whose facts a brief may cite and that only some lab hosts reach, read from ``send_gate`` in contract.yaml."""
    return _send_gate_strings("fact_hosts")


def _load_mac_bound_patterns() -> tuple[str, ...]:
    """Regexes for a brief whose step only the operator Mac can do, read from ``send_gate`` in contract.yaml."""
    return _send_gate_strings("mac_bound_patterns")


def _load_frozen_repos() -> Mapping[str, str]:
    """Repo -> destination for repositories ruled no-new-work; the contract default is empty, real values come from the settings store."""
    values = _send_gate_block().get("frozen_repos") or {}
    if not isinstance(values, dict):
        return {}
    return {str(k): str(v) for k, v in values.items()}


DEFAULT_FROZEN_REPOS: Mapping[str, str] = _load_frozen_repos()
DEFAULT_FACT_HOSTS: tuple[str, ...] = _load_fact_hosts()
DEFAULT_MAC_BOUND_PATTERNS: tuple[str, ...] = _load_mac_bound_patterns()


class EnumLabFillSendVerdict(StrEnum):
    """The gate's one answer for a lane."""

    SEND = "send"
    IMPLEMENTATION_MERGED = "implementation-merged"
    # OMN-23376: a lane reported the ticket already built and its falsifiers passed; the closer has the evidence.
    ALREADY_BUILT = "already-built"
    FACT_HOST_UNREACHABLE = "fact-host-unreachable"
    # The brief names a step only the operator Mac can run (launchctl, a plist, installed=h200): split it, never send it.
    MAC_BOUND = "mac-bound"
    # OMN-27371: the brief's repo is ruled no-new-work and the brief neither continues a PR nor is patch-only; the work goes to the destination.
    REPO_FROZEN = "repo-frozen"
    # OMN-27371: the ticket's newest TERMINAL ended blocked on a hook of the brief's repo and nothing records the gate cleared.
    GATE_BLOCKED = "gate-blocked"


class ModelLabFillSendGateRequest(BaseModel):
    """The facts the gate judges from; the caller reads them, the gate reads nothing."""

    model_config = _FROZEN

    ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    kind: str
    brief: str
    # The host the lane is pinned to, or None when the runner places it.
    host: str | None = None
    # Merged pull requests that name the ticket (repo#number), companion repositories already left out.
    merged_prs: tuple[str, ...] = ()
    # The already-built reports the ledger holds (OMN-23376); a ticket with a passing one is the closer's.
    built: tuple[ModelLabFillBuiltReport, ...] = ()
    exempt_kinds: tuple[str, ...] = CLOSER_EXEMPT_KINDS
    # Hosts whose facts the brief may cite; a brief naming one needs a host that reaches it.
    fact_hosts: tuple[str, ...] = DEFAULT_FACT_HOSTS
    # Hosts the caller already knows the facts need, beside the ones read from the brief's own words.
    needs_hosts: tuple[str, ...] = ()
    # Host name -> hosts it reaches. A host always reaches itself; a host absent here reaches no other (fail closed).
    host_reach: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)
    closer: str = CLOSER_NODE
    mac_bound_patterns: tuple[str, ...] = DEFAULT_MAC_BOUND_PATTERNS
    # OMN-27371: the repository the lane opens its PR in, and repo -> destination for every repository ruled no-new-work.
    repo: str = ""
    frozen_repos: Mapping[str, str] = Field(
        default_factory=lambda: dict(DEFAULT_FROZEN_REPOS)
    )
    # OMN-27371: the ticket's TERMINAL rows, the hook ids the repo's .pre-commit-config.yaml declares at its default branch tip,
    # and the merge time (ISO, UTC) of each pull request named in a "Gate cleared:" line; the caller reads all three.
    terminal_rows: tuple[ModelLabFillTerminalRow, ...] = ()
    repo_hook_ids: tuple[str, ...] = ()
    merged_at: Mapping[str, str] = Field(default_factory=dict)


class ModelLabFillSendGateResult(BaseModel):
    """Send, or why the lane is not sent and who owns the ticket instead."""

    model_config = _FROZEN

    verdict: EnumLabFillSendVerdict
    detail: str = ""
    # The host the lane must be sent to when the gate chose one for an unpinned fact-host-bound brief.
    host: str | None = None
    # The node that owns a merged ticket's close-out; set only for implementation-merged.
    routed_to: str = ""
    merged_prs: tuple[str, ...] = ()
    # The lane that reported an already-built ticket and what it ran (OMN-23376).
    lane: str = ""
    evidence: str = ""
    needs_hosts: tuple[str, ...] = ()
    # The Mac-only terms the brief named (mac-bound).
    mac_terms: tuple[str, ...] = ()
