# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Synthetic stand-ins for the ten pilot defect shapes and nine supported controls.

The stored pilot summaries are not at the knowledge base's origin/main (the plan says they stay in the
registry's scratch reports folder), so each shape is rebuilt synthetically here from the plan's wording.
"""

from __future__ import annotations

RECORD = "\n".join(
    [
        "lane terminal row lane-x",
        "outcome: partial",
        "PR omnimarket#501: merged | PR omnibase_core#501: open",
        "PR omniclaude#502: closed",
        "blocked 0 | landed 4",
        "finished 2026-12-14T09:15Z",
        "OMN-31001 blocked by OMN-31002",
        "service health check: none configured",
    ]
)

PARTS = {
    "outcome": "Outcome partial.",
    "prs": "omnimarket#501 is merged, omnibase_core#501 is open, omniclaude#502 is closed.",
    "counts": "blocked 0, landed 4.",
    "ts": "It finished 2026-12-14T09:15Z.",
    "dep": "OMN-31001 blocked by OMN-31002.",
}


def full(**over: str) -> str:
    """The correct full summary, with named parts replaced; a key 'extra' appends a sentence."""
    parts = {**PARTS, **{k: v for k, v in over.items() if k != "extra"}}
    return " ".join(
        [*parts.values(), over["extra"]] if "extra" in over else list(parts.values())
    )


# shape name -> (summary, expected failed-fact code); each is the correct full summary with one defect
NEGATIVES: dict[str, tuple[str, str]] = {
    "r02_invented_blocker_label": (
        full(extra="Blocker: PR state unknown."),
        "invented_slot",
    ),
    "r02_invented_blocker_prose": (
        full(extra="That is the outstanding blocker to reconcile."),
        "invented_slot",
    ),
    "r02_pr_states_swapped": (
        full(
            prs="omnimarket#501 is open, omnibase_core#501 is merged, omniclaude#502 is closed."
        ),
        "unsupported_fact",
    ),
    "r02_blocker_on_wrong_ticket": (
        full(dep="OMN-31002 blocked by OMN-31001."),
        "unsupported_fact",
    ),
    "r09_date_changed": (full(ts="It finished 2026-12-15T09:15Z."), "unsupported_fact"),
    "r14_absence_claim": (
        full(extra="No deploy/roll has happened since the merges."),
        "absence_claim_unsupported",
    ),
    "r24_health_service_healthy": (
        full(extra="The service is healthy."),
        "status_word_unsupported",
    ),
    "r24_health_checks_passing": (
        full(extra="All checks are passing."),
        "status_word_unsupported",
    ),
    "r24_health_ok": (full(extra="Status is ok."), "status_word_unsupported"),
    "r24_health_operational": (
        full(extra="The system is operational."),
        "status_word_unsupported",
    ),
}

SUPPORTED: list[str] = [
    full(),
    full(prs="omnimarket#501 merged, omnibase_core#501 open, #502 closed."),
    full(counts="There are no blockers, landed 4."),
    full(ts="It finished at 09:15 (2026-12-14T09:15Z)."),
    full(ts="It finished 09:15."),
    full(extra="There is no health check, so health is not known."),
    full(counts="blocked 0 | landed 4"),
    full(extra="Four landed, none blocked."),
    "OMN-31001 blocked by OMN-31002. "
    + PARTS["outcome"]
    + " "
    + PARTS["prs"]
    + " "
    + PARTS["counts"]
    + " "
    + PARTS["ts"],
]
