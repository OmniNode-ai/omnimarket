# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deterministic synthetic held-out corpus for the record-summary fact check.

Records are built by construction, so the labels name exactly the facts that were written in. They are not
person-made labels and not copies of any real record.
"""

from __future__ import annotations

from typing import Any

KINDS = (
    "integration_batch",
    "integration_terminal",
    "lane_terminal",
    "workflow_result",
    "five_whys",
)
REPOS = ("omnimarket", "omnibase_core", "omnibase_infra", "omniclaude", "omnidash")
STATES = ("merged", "open", "closed")
OUTCOMES = ("partial", "done", "blocked_out", "handed_off", "rejected")
HEADERS = {
    "integration_batch": "integration batch reading",
    "integration_terminal": "integration pass terminal",
    "lane_terminal": "lane terminal row",
    "workflow_result": "workflow result text",
    "five_whys": "five whys report",
}
LABELLER_ID = "construction-generator-v1"
LABELLER_FAMILY = "programmatic-construction"


def build_record(kind: str, idx: int) -> dict[str, Any]:
    """One record and its labelled facts; idx 0..9 within the kind."""
    k = KINDS.index(kind)
    seed = k * 10 + idx
    r1, r2 = REPOS[seed % 5], REPOS[(seed + 2) % 5]
    r3 = REPOS[(seed + 3) % 5]
    n1 = 100 + seed
    n2 = 200 + seed
    # PR 1 and PR 2 share a number in different repositories on every third record
    if seed % 3 == 0:
        n2 = n1
    s1, s2, s3 = STATES[seed % 3], STATES[(seed + 1) % 3], STATES[(seed + 2) % 3]
    blocked = 3 + seed % 7
    landed = 11 + seed % 5
    hour, minute = 8 + seed % 12, (seed * 7) % 60
    day = 10 + seed % 15
    ts = f"2026-12-{day:02d}T{hour:02d}:{minute:02d}Z"
    t1, t2 = 27000 + seed, 28000 + seed
    outcome = OUTCOMES[seed % 5]
    ref1, ref2, ref3 = f"{r1}#{n1}", f"{r2}#{n2}", f"{r3}#{300 + seed}"
    text = "\n".join(
        [
            f"{HEADERS[kind]} {kind}-{idx}",
            f"outcome: {outcome}",
            f"PR {ref1}: {s1} | PR {ref2}: {s2}",
            f"PR {ref3}: {s3}",
            f"blocked {blocked} | landed {landed}",
            f"finished {ts}",
            f"OMN-{t1} blocked by OMN-{t2}",
        ]
    )
    facts = [
        ("outcome", "record", "outcome", outcome),
        ("pr_state", ref1.lower(), "state", s1),
        ("pr_state", ref2.lower(), "state", s2),
        ("pr_state", ref3.lower(), "state", s3),
        ("count", "record", "blocked", str(blocked)),
        ("count", "record", "landed", str(landed)),
        ("timestamp", "event", "time", ts[:-1].lower()),
        ("blocked_by", f"omn-{t1}", "blocked_by", f"omn-{t2}"),
    ]
    return {
        "id": f"{kind}-{idx}",
        "kind": kind,
        "text": text,
        "labels": [
            {"field": f, "entity": e, "attribute": a, "value": v}
            for f, e, a, v in facts
        ],
        "parts": {
            "outcome": outcome,
            "refs": [ref1, ref2, ref3],
            "states": [s1, s2, s3],
            "blocked": blocked,
            "landed": landed,
            "ts": ts,
            "t1": t1,
            "t2": t2,
        },
    }


def build_corpus() -> dict[str, Any]:
    return {
        "labeller_id": LABELLER_ID,
        "labeller_model_family": LABELLER_FAMILY,
        "records": [build_record(k, i) for k in KINDS for i in range(10)],
    }


def render_summary(
    p: dict[str, Any],
    *,
    drop: str | None = None,
    states: list[str] | None = None,
    refs: list[str] | None = None,
    blocked: int | None = None,
    landed: int | None = None,
    ts: str | None = None,
    outcome: str | None = None,
    t2: int | None = None,
    paragraph: bool = False,
) -> str:
    st = states or p["states"]
    rf = refs or p["refs"]
    parts: dict[str, str] = {
        "outcome": f"The outcome was {outcome or p['outcome']}.",
        "pr1": f"PR {rf[0]} is {st[0]}",
        "pr2": f"PR {rf[1]} is {st[1]}",
        "pr3": f"PR {rf[2]} is {st[2]}.",
        "blocked": f"blocked {blocked if blocked is not None else p['blocked']}",
        "landed": f"landed {landed if landed is not None else p['landed']}.",
        "ts": f"It finished {ts or p['ts']}.",
        "blocked_by": f"OMN-{p['t1']} blocked by OMN-{t2 if t2 is not None else p['t2']}.",
    }
    if drop:
        parts.pop(drop)
    sep = " " if paragraph else "\n"
    out = []
    for key, val in parts.items():
        if key == "pr1" and "pr2" in parts:
            val += ","
        elif key == "pr1" or key == "pr2":
            val += "."
        if key == "blocked":
            val += "," if "landed" in parts else "."
        out.append(val)
    return sep.join(out)
