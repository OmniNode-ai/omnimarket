# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merged-tree gate's pure reading: does the PR still hold on the base head it will land on (OMN-21877).

``read_merged_tree_gate`` is what the landing decision asks before it merges a head. The PR's changed files and the
files merged into the base since the PR's merge-base are compared by affected area (same node or module, the contracts,
the topic registry, the entry-point registry, handler routing, or a test both selections map into). No shared area
holds nothing: the PR merges as before. A shared area needs a check of the merged tree (the PR applied on the current
base head) that passed on this exact head and base head, and ran the union of both selections plus the declared
whole-repo invariant tests. A PR with no fact reads ``unread`` only when the policy expects the fact
(``merged_tree_read_expected``). No clock and no I/O.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingLandSkipReason,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingPolicy,
    ModelLandingPrFacts,
)

_NODES = "src/omnimarket/nodes/"
_SRC = "src/omnimarket/"


class EnumMergedTreeVerdict(StrEnum):
    PASS = "pass"
    NEEDS_CHECK = "needs_check"
    SUPERSEDED = "superseded"
    FAILED = "failed"
    INCOMPLETE = "incomplete"
    UNREAD = "unread"


class ModelMergedTreeReading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumMergedTreeVerdict
    detail: str
    shared: tuple[str, ...] = ()
    tests_required: tuple[str, ...] = ()
    ledger_row: str = ""


#: The named reason a held head carries, one per non-pass verdict.
SKIP_FOR_MERGED_TREE: dict[EnumMergedTreeVerdict, EnumLandingLandSkipReason] = {
    EnumMergedTreeVerdict.NEEDS_CHECK: EnumLandingLandSkipReason.MERGED_TREE_NEEDED,
    EnumMergedTreeVerdict.SUPERSEDED: EnumLandingLandSkipReason.MERGED_TREE_SUPERSEDED,
    EnumMergedTreeVerdict.FAILED: EnumLandingLandSkipReason.MERGED_TREE_FAILED,
    EnumMergedTreeVerdict.INCOMPLETE: EnumLandingLandSkipReason.MERGED_TREE_INCOMPLETE,
    EnumMergedTreeVerdict.UNREAD: EnumLandingLandSkipReason.MERGED_TREE_UNREAD,
}


def _areas(path: str) -> set[str]:
    """The affected areas one changed path belongs to."""
    out: set[str] = set()
    if path in ("pyproject.toml", "uv.lock"):
        out.add("registry")
    if path.endswith("/contract.yaml"):
        out.add("contracts")
    if path == f"{_SRC}events/topics.py":
        out.add("topics")
    if "handler_routing" in path or path.startswith(f"{_SRC}handlers/routing"):
        out.add("handler_routing")
    if path.startswith(_NODES):
        out.add("node:" + path[len(_NODES) :].split("/", 1)[0])
    elif path.startswith(_SRC):
        rest = path[len(_SRC) :]
        if "/" in rest:
            out.add("module:" + rest.split("/", 1)[0])
    return out


def _area_set(files: tuple[str, ...]) -> set[str]:
    return {a for f in files for a in _areas(f)}


def shared_areas(
    pr_files: tuple[str, ...],
    base_files: tuple[str, ...],
    pr_tests: tuple[str, ...],
    base_tests: tuple[str, ...],
) -> tuple[str, ...]:
    """The areas both sides touch, sorted; a test both selections map into is the area ``test:<path>``."""
    shared = _area_set(pr_files) & _area_set(base_files)
    shared |= {f"test:{t}" for t in set(pr_tests) & set(base_tests)}
    return tuple(sorted(shared))


def _row(
    p: ModelLandingPrFacts,
    base_head: str,
    tests: tuple[str, ...],
    verdict: EnumMergedTreeVerdict,
) -> str:
    return (
        f"merged-tree check: pr={p.pr} head={p.head_sha} base_head={base_head} "
        f"verdict={verdict.value} tests={','.join(tests) if tests else 'none'}"
    )


def read_merged_tree_gate(
    p: ModelLandingPrFacts, policy: ModelLandingPolicy
) -> ModelMergedTreeReading | None:
    """The reading of the PR against its base's newer merges, or None when the gate holds nothing."""
    fact = p.merged_tree
    if fact is None:
        if policy.merged_tree_read_expected:
            return ModelMergedTreeReading(
                verdict=EnumMergedTreeVerdict.UNREAD,
                detail="no merged-tree fact was read for the PR",
            )
        return None
    shared = shared_areas(
        fact.pr_files, fact.base_files, fact.pr_tests, fact.base_tests
    )
    if not shared:
        return None
    required = tuple(
        sorted({*fact.pr_tests, *fact.base_tests, *policy.whole_repo_invariant_tests})
    )

    def reading(v: EnumMergedTreeVerdict, detail: str) -> ModelMergedTreeReading:
        run = fact.check.tests_run if fact.check is not None else required
        return ModelMergedTreeReading(
            verdict=v,
            detail=detail,
            shared=shared,
            tests_required=required,
            ledger_row=_row(p, fact.base_head, run, v),
        )

    check = fact.check
    if check is None:
        return reading(
            EnumMergedTreeVerdict.NEEDS_CHECK,
            f"shared area {', '.join(shared)} with what merged since the merge-base",
        )
    if check.head_sha != p.head_sha or check.base_head != fact.base_head:
        return reading(
            EnumMergedTreeVerdict.SUPERSEDED,
            f"the check ran on head {check.head_sha} over base {check.base_head}, "
            f"not head {p.head_sha} over base {fact.base_head}",
        )
    if check.verdict != "pass":
        return reading(EnumMergedTreeVerdict.FAILED, "the merged tree failed its tests")
    missing = sorted(set(required) - set(check.tests_run))
    if missing:
        return reading(
            EnumMergedTreeVerdict.INCOMPLETE,
            f"the check did not run: {', '.join(missing)}",
        )
    return reading(EnumMergedTreeVerdict.PASS, "the merged tree passed")


__all__ = [
    "SKIP_FOR_MERGED_TREE",
    "EnumMergedTreeVerdict",
    "ModelMergedTreeReading",
    "read_merged_tree_gate",
    "shared_areas",
]
