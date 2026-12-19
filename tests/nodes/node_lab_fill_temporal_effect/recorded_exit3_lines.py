# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Queue lines the Temporal fill sent between 18:04Z and 21:10Z on 2026-12-15, as the runner read them (OMN-27594).

Private repository names, the registry folder name and the user folder are replaced by public ones, and the brief of q-owprove1-2150c is cut to its first sentences; each ``recorded``
cell is what the runner answered. ``{MAC_USER_HOME}`` stands for a path under a Mac user folder."""

from __future__ import annotations

from typing import Final

RECORDED: Final[dict[str, dict[str, str]]] = {
    "q-5wqsreaders-1830c": {
        "lane": "q-5wqsreaders-1830c",
        "ticket": "OMN-17427",
        "repo": "omniclaude",
        "host": "lab",
        "pr": "-",
        "model": "sonnet",
        "recorded": "refused exit 3 by the runner, 2026-12-15T21:00Z window: lane-kind rule 3 on the umbrella ticket (5 of 5 criteria carry no falsifier)",
        "brief": "Measured 2026-12-15: omnimarket#7899 is merged and installed, yet three queue-status readers here still fail. (1) merge-drain drain_map.py _reader_entries reads the work ledger reader node over stdout, no --out, timeout 120 s, failure memoised 30 min; the fixed node answers 32 h as 15,453 rows, 8.5 MB (over its 4 MiB stdout bound, so exit 69 without --out); one read takes 29 to 80 s at load 16-22, 32 h took 388 s. (2) queue_status.py delegation_share_line loads omnibase_core delegation_accounting.py by path under python3.13, which lacks omnibase_core (it imports omnibase_core.handlers): ModuleNotFoundError in 92 of 116 ticks, never a share. (3) guards.py liveness_read_projection needs result.terminal_payload; node_projection_read_effect emits result.ok and result.rows, so liveness reads UNKNOWN (its test builds the envelope by hand). TASK, one PR, a failing test first at the merge base for each: (a) drain map reads via --out into a cache refreshed detached, never inline; (b) delegation share loads with omnibase_core src on the path; (c) parse the real envelope from a recorded live sample. Net added lines must not grow this frozen repo; if ci refuses growth stop blocked, never widen a check. Lab line at the exact head, pr-handoff, never merge or arm, never prod, no host names in public repositories (omnimarket, omnibase_infra, omnibase_core, omniclaude, omnidash). Delegation step: draft the tests through onex delegate first, record the run id or refusal.",
    },
    "q-5wctldispatch-1205c-frz": {
        "lane": "q-5wctldispatch-1205c-frz",
        "ticket": "OMN-19998",
        "repo": "omnimarket",
        "host": "lab",
        "pr": "-",
        "model": "sonnet",
        "recorded": "refused exit 3: LAB-INPUT-MISSING, the brief names a report path on the Mac",
        "brief": "Make worker_eligible (landing_controller.py:521), pr_reasons (landing_facts.py:1183) and the queue-status dispatchable count read each PR red after the decision node scope_to_required, with a non_required_red cell, so dispatchable-with-no-lane equals node candidates; replay evidence and the quota-governor follow-up are in {MAC_USER_HOME}/Code/registry/.claude_scratch/reports/five-whys-controller-holds-few-workers-2026-12-15.md Per RULING 2026-12-15T12:09:12Z this work lands in omnimarket as a node, not in omnibase_core or omniclaude; if it can only be done by changing code that still lives there, port that code into omnimarket in the same change and say so.",
    },
    "q-owalarm-2240r": {
        "lane": "q-owalarm-2240r",
        "ticket": "OMN-26026",
        "repo": "omnimarket",
        "host": "lab",
        "pr": "-",
        "model": "sonnet",
        "recorded": "refused exit 3: the brief continues omnimarket#7893 but the line's pr cell is '-', so the CLAIM template has no pr= cell",
        "brief": "PREMISE UPDATE 2026-12-15T18:1xZ: omnimarket#7893 has MERGED to dev as f3858b7fca, so do not continue it; its figures below (open, red, head 3d86888c3b) are stale. The remaining work is the unit loaded on a lab host, one alarm run read and the expiry confirmed; open a new change under OMN-26026 only if code is still needed, after reading dev. Orchestrator-owned open-work rows W3 and W128 (the Tailscale key-expiry alarm: unit loaded on a lab host, one alarm run read, expiry confirmed) are open. addresses-block=q-owalarm-1515c (ended partial with two blocks: the install was refused because the overlay for node_tailscale_key_expiry_alarm_effect is not configured under the skill overlay roots, and pr-handoff refused NOT-READY because the Control line carried text after 'result=failed at the merge base'). continues-pr=omnimarket#7893 (the open change that already covers this ticket; extend it, one change per ticket), open and ready at head 3d86888c3b, red on CI Summary, Coverage Sweep Gate, Repo Evidence Dependency and repo-evidence dod-verify; it adds the six-hour systemd timer, four tests and the dod_evidence item dod-omn26026-lab-unit. This brief removes the first block by declaring that node's overlay where the install reads it (a settings change goes in the settings store and not by pull request; if a settings change is unavoidable cite #7893 and open it in the settings repository only) and rerunning the install, and removes the second by rewriting the Control line so it ends exactly at 'result=failed at the merge base' and pushing the corrected body before the hand-off. The rows still need the unit loaded, one alarm run read with its tick age and the key expiry read for each lab host. First read the ledger for a CLAIM on OMN-26026 with no later TERMINAL and stop with a TERMINAL if one wrote a row in the last 60 minutes. Otherwise write a failing test first and run it at the merge base, fix the smallest cause, and push detached so the tool limit cannot kill the hooks (git push under timeout 1800 in the background with its output in a log file; never skip hooks). The PR body must carry a Lab line with head= and, for every changed dod_evidence item, a Control line (command=, tree=, result=failed at the merge base), from the first push. Hand off with pr-handoff. Delegation step: before the test is written, draft it through onex delegate and record the run id or the refusal in the TERMINAL delegated= cells. Per RULING 2026-12-15T12:09:12Z the change stays in omnimarket and touches neither omnibase_core nor omniclaude. Never merge or arm. Name no lab host in any file or PR body. continues-pr=omnimarket#7893.",
    },
    "q-owprove1-2150c": {
        "lane": "q-owprove1-2150c",
        "ticket": "OMN-27652",
        "repo": "settings",
        "host": "lab",
        "pr": "-",
        "model": "sonnet",
        "recorded": "placed, exit 0: names a report path relative to the registry, which the lab host that took the line holds",
        "brief": "Redo the change that q-owprove1-1850c staged (report $OMNI_HOME/.claude_scratch/reports/q-owprove1-1850c-2026-12-15T1705Z.md; its patch file is gone, so rebuild it from the report) in the settings repository: add three nodes to the dev boot set, with their test and its failing control written first and run red at the merge base. Hand off with pr-handoff NEEDS=land. Ticket OMN-27652.",
    },
    "q-5wsecoptional-0520c": {
        "lane": "q-5wsecoptional-0520c",
        "ticket": "OMN-23497",
        "repo": "omnimarket",
        "host": "lab",
        "pr": "-",
        "model": "sonnet",
        "recorded": "released, not refused by the line: names a path under the lab host's own home directory",
        "brief": "The hourly secret reading reads NOT_WORKING on one named surface. Report five-whys-secret-reading-reads-not-working-on-one-named-surface-because-the-lane-run-ledger-glob-is-declared-required-and-matches-nothing-while-no-lane-run-holds-a-ledger-copy-2026-12-13.md holds the evidence. Root cause: the secret-reading overlay in the settings store declares ~/lab-run/runs/*.ctx/ledger/the-ledger.md in exposure.surfaces (required) although that file exists only while a lane that carries a ledger copy runs on the host; the live run contexts there hold no ledger directory; _scan in handler_secret_reading.py counts a required glob that matches nothing as unreadable, so the rows at 15:52Z, 16:52Z and 17:52Z read verdict=NOT_WORKING reason=surface-unreadable-1 unreadable=that glob, with consumers passed 2, exposures 0 and the planted dummy found. Smallest fix: move that pattern from exposure.surfaces to exposure.optional_surfaces in the overlay in the settings store through the declared setter, never by pull request; if the setter refuses the key as not a declared settable setting, declare exposure.optional_surfaces settable in the node contract (one small change with a test that an unmatched optional glob does not flip the verdict) and then set it; add a test over the shipped example overlay that no surfaces entry contains a *.ctx or /runs/* segment. Deploy: deploy the branch head to lab dev through the branch deploy path (onex.cmd.omnimarket.branch-deploy-requested.v1, node_branch_deploy_orchestrator) if code changed, then read the symptom gone: the next hourly secret-reading row (minute 52) reads WORKING or names a different surface; quote that row. If the lane has no producer or grant for the request, send one MSG to the orchestrator naming the pushed head and say so. Hand off with /omni:pr-handoff needs=land when a change was made. End with a DELEGATION line: delegated=<n> runs=<ids> or delegated=0 delegation_reason=<why>. cites-pr=omnimarket#995 (an open change on the same ticket in another repository; read only, do not touch).",
    },
}
