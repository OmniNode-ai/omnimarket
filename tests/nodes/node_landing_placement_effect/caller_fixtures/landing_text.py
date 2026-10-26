# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from pathlib import Path


def fix_guard_rule(
    repo: str,
    checks: Sequence[str] = (),
    *,
    cause: str | None = None,
    exclude_pr: str | None = None,
    helper: Path | str = "landing_text.py",
    dispatch_verdict: dict | None = None,
) -> str:
    """The same create precondition in cause, escalation and ordinary worker briefs."""
    # OMN-19998: lab hosts use the controller's dispatch read.
    if dispatch_verdict is not None and dispatch_verdict.get("state") in {
        "clear",
        "join",
        "owned",
    }:
        state, join = dispatch_verdict["state"], dispatch_verdict.get("join")
        read = f"The controller host ran the same guard at dispatch ({dispatch_verdict.get('at')}) and read state={state}"
        if join:
            read += f" join={join}"
        if dispatch_verdict.get("owners"):
            read += " owners=" + ", ".join(
                " ".join(
                    str(v)
                    for v in (o.get("lane") or o.get("lease_id"), o.get("pr"))
                    if v is not None
                )
                for o in dispatch_verdict["owners"]
            )
        if state == "clear":
            markers = [
                "Fix-Check: " + re.sub(r"\s*\(OMN-\d+\)", "", c).strip() for c in checks
            ]
            if cause:
                markers.append(f"Fix-Cause: {cause}")
            rule = (
                "Start the source fix; record repo= and check= (or cause=) on your lane CLAIM before source-fix work. "
                "Put one `Fix-Check: <check>` line per check and `Fix-Cause: <cause>` when given into the PR body: "
                + "; ".join(f"`{m}`" for m in markers)
                + ". Open it with the onex scm pr-create command given above; "
                "those markers are what the next guard read matches, so no second fix opens for this cause."
            )
        elif state == "join":
            rule = (
                f"Open no fix: {join} is the existing fix for this cause (this host cannot read its PR state), so write "
                f"an external_blocker result with blocker_kind=upstream_open and blocker_ref={join}."
            )
        else:
            rule = (
                "Leave it untouched, report its lane/lease, and never open another fix."
            )
        return (
            "One cause gets one fix PR (OMN-19998). This host has no PR watcher state, so fix-guard and guard-create "
            "read unreadable here: do not run them. " + read + ". " + rule
        )
    flags = ["--fix-repo", repo]
    for check in checks or ("<failing check name>",):
        flags += ["--fix-check", check]
    if cause:
        flags += ["--fix-cause", cause]
    if exclude_pr:
        flags += ["--fix-exclude", exclude_pr]
    command = f'python3 "{helper}"'
    args = shlex.join(flags)
    return (
        "One cause gets one fix PR (OMN-19998). Before source-fix work, run "
        f"`{command} fix-guard {args}`; repeat immediately before opening with "
        f"`{command} guard-create {args} -- <onex scm pr-create command>`. "
        "Use the actual failing check name, and record repo= and check= (or cause=) on your lane CLAIM "
        "before starting source-fix work so another lane sees your ownership before a PR exists. "
        "The shared guard reads the PR watcher's local state and live ledger CLAIMs; never use gh search. "
        "If join, reuse the existing fix: read it with pr_state_local.py, then push to its branch only after "
        "the ownership recheck allows it, or write an external_blocker result with blocker_kind=upstream_open and "
        "blocker_ref=<existing repo#n>. If owned, leave it untouched and report its lane/lease; never open "
        "another fix. If unreadable, report unreadable-from-snapshot and stop. "
        "A merged or closed fix is listed and ignored. Before any push, recheck ownership and controller leases. "
        "For a remote host, put one `Fix-Check: <check>` line per check and `Fix-Cause: <cause key>` when known "
        "in the PR body (omit a check name's ticket suffix) before handing the draft to the launching host; guard-create rechecks those markers."
    )
