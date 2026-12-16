# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The send gate: skip a merged ticket to the closer, and keep an h200-bound brief off a host that cannot reach h200 (OMN-23277)."""

from __future__ import annotations

import re
from collections.abc import Mapping

from omnimarket.handlers.rules_lab_fill_closer import closer_route, gate_blocked

from ..models.model_lab_fill_send_gate import (
    EnumLabFillSendVerdict,
    ModelLabFillSendGateRequest,
    ModelLabFillSendGateResult,
)


def brief_needs_hosts(
    brief: str, fact_hosts: tuple[str, ...], needs_hosts: tuple[str, ...]
) -> tuple[str, ...]:
    """The fact hosts the brief's own words name, plus the ones the caller declared, in fact-host order."""
    named = {
        h
        for h in fact_hosts
        if re.search(rf"(?<![A-Za-z0-9_.-]){re.escape(h)}(?![A-Za-z0-9_-])", brief)
    }
    return tuple(h for h in fact_hosts if h in named or h in needs_hosts) + tuple(
        h for h in needs_hosts if h not in fact_hosts
    )


MAC_BOUND_SPLIT = (
    "split the work: code half to lab, and hand the Mac step "
    "(launchctl, plist, the installed host, the operator Mac) to the orchestrator workflow lane"
)


def brief_mac_terms(brief: str, patterns: tuple[str, ...]) -> tuple[str, ...]:
    """The Mac-only terms the brief's own words contain, in pattern order, each once, as written."""
    found: list[str] = []
    for pattern in patterns:
        m = re.search(pattern, brief, re.IGNORECASE)
        if m and m.group(0) not in found:
            found.append(m.group(0))
    return tuple(found)


def frozen_destination(
    brief: str, repo: str, frozen_repos: Mapping[str, str]
) -> str | None:
    """The destination of a frozen repo's new work, or None when the repo is not frozen or the brief continues a PR or is patch-only."""
    short = repo.split("/")[-1]
    if not short or short not in frozen_repos:
        return None
    if "continues-pr=" in brief or "patch-only=" in brief:
        return None
    return frozen_repos[short]


def _reaches(
    host: str, needed: tuple[str, ...], reach: dict[str, tuple[str, ...]]
) -> bool:
    return all(n == host or n in reach.get(host, ()) for n in needed)


class HandlerLabFillSendGate:
    """Decide from supplied facts alone; reads nothing and launches nothing."""

    def handle(
        self, request: ModelLabFillSendGateRequest
    ) -> ModelLabFillSendGateResult:
        route = closer_route(
            request.ticket,
            request.kind,
            merged_prs=request.merged_prs,
            built=request.built,
            exempt_kinds=request.exempt_kinds,
            closer=request.closer,
        )
        if route is not None:
            # Whether the ticket is done is the closer's question, not a code lane's.
            what = ",".join(route.prs) or route.lane
            return ModelLabFillSendGateResult(
                verdict=EnumLabFillSendVerdict(route.reason.value),
                detail=(
                    f"implementation merged in {what}"
                    if route.prs
                    else f"already built, falsifiers passed in {route.lane}: {route.evidence}"
                ),
                routed_to=route.closer,
                merged_prs=route.prs,
                lane=route.lane,
                evidence=route.evidence,
            )
        destination = frozen_destination(
            request.brief, request.repo, request.frozen_repos
        )
        if destination is not None:
            return ModelLabFillSendGateResult(
                verdict=EnumLabFillSendVerdict.REPO_FROZEN,
                detail=(
                    f"repo {request.repo} takes no new work; "
                    f"move it to {destination}, or send a brief that is patch-only= or continues-pr="
                ),
            )
        blocked = gate_blocked(
            request.terminal_rows,
            request.repo_hook_ids,
            request.brief,
            request.merged_prs,
            request.merged_at,
        )
        if blocked is not None:
            hook, blocker = blocked
            return ModelLabFillSendGateResult(
                verdict=EnumLabFillSendVerdict.GATE_BLOCKED,
                detail=(
                    f"the ticket's newest TERMINAL ended blocked on hook {hook}: {blocker}; "
                    f"fix the cause or add a line 'Gate cleared: {hook} <repo>#<n>' naming a PR merged after the block"
                ),
            )
        mac_terms = brief_mac_terms(request.brief, request.mac_bound_patterns)
        if mac_terms:
            return ModelLabFillSendGateResult(
                verdict=EnumLabFillSendVerdict.MAC_BOUND,
                detail=f"brief names {','.join(mac_terms)}, which a lab lane cannot run; {MAC_BOUND_SPLIT}",
                mac_terms=mac_terms,
            )
        needed = brief_needs_hosts(
            request.brief, request.fact_hosts, request.needs_hosts
        )
        if not needed:
            return ModelLabFillSendGateResult(verdict=EnumLabFillSendVerdict.SEND)
        reach = {k: tuple(v) for k, v in request.host_reach.items()}
        if request.host:
            if _reaches(request.host, needed, reach):
                return ModelLabFillSendGateResult(
                    verdict=EnumLabFillSendVerdict.SEND, needs_hosts=needed
                )
            return ModelLabFillSendGateResult(
                verdict=EnumLabFillSendVerdict.FACT_HOST_UNREACHABLE,
                detail=f"brief facts need {','.join(needed)}; {request.host} does not reach it",
                needs_hosts=needed,
            )
        # Unpinned: the runner would place it anywhere, so send it only to a host that reaches the facts.
        candidates = sorted({*reach, *needed})
        chosen = next((h for h in candidates if _reaches(h, needed, reach)), None)
        if chosen is None:
            return ModelLabFillSendGateResult(
                verdict=EnumLabFillSendVerdict.FACT_HOST_UNREACHABLE,
                detail=f"brief facts need {','.join(needed)}; no host reaches it",
                needs_hosts=needed,
            )
        return ModelLabFillSendGateResult(
            verdict=EnumLabFillSendVerdict.SEND, host=chosen, needs_hosts=needed
        )
