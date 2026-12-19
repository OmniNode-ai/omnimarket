# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Placement refusals of the classes the fill dropped on 2026-12-18 (OMN-27911): a declared-site overlap, a resend refusal and
a covering pull request whose title holds nested parentheses.

Each text has the shape the placement step answered; repository names are public ones, and no host or person is named.
Every text that says ``add <cell>=`` or ``or <cell>=`` is read by ``every_named_cell_is_supplied``."""

from __future__ import annotations

from typing import Final

DECLARED_SITE_OVERLAPS: Final[tuple[str, ...]] = (
    "REFUSED open pull request omnibase_infra#6700 (fix plain title) already changes this brief's declared site src/omnibase_infra/mod_0.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
    "REFUSED open pull request omnimarket#6711 (feat: widen the reader (cache)) already changes this brief's declared site src/omnimarket/mod_1.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
    "REFUSED open pull request omnibase_core#6722 (fix (a (b)) thing) already changes this brief's declared site src/omnibase_core/mod_2.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
    "REFUSED open pull request omniclaude#6733 (chore: drop stale hook) already changes this brief's declared site src/omniclaude/mod_3.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
    "REFUSED open pull request omnibase_infra#6744 (fix the sweep (OMN-27862)) already changes this brief's declared site src/omnibase_infra/mod_4.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
    "REFUSED open pull request omnimarket#6755 (docs: note on the queue) already changes this brief's declared site src/omnimarket/mod_5.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
    "REFUSED open pull request omnibase_core#6766 (feat: add the rail (one (two) three)) already changes this brief's declared site src/omnibase_core/mod_6.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
    "REFUSED open pull request omniclaude#6777 (fix: ack stale ticket) already changes this brief's declared site src/omniclaude/mod_7.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
    "REFUSED open pull request omnibase_infra#6788 (test: pin the rows) already changes this brief's declared site src/omnibase_infra/mod_8.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
    "REFUSED open pull request omnimarket#6799 (fix: lane resolve (store read)) already changes this brief's declared site src/omnimarket/mod_9.py and the brief names it in no cell: add continues-pr=... or cites-pr=...",
)

RESENDS: Final[tuple[str, ...]] = (
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wgatereads-0130c is blocked (not a repo bar) 40m ago: pr-handoff replays the hosted gate with its own copy and refuses NOT-READY hosted-shape; answer that blocker and add addresses-block=q-5wgatereads-0130c to the brief",
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wlane1-0130c is blocked (not a repo bar) 49m ago: the weekly limit stopped the run; answer that blocker and add addresses-block=q-5wlane1-0130c to the brief",
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wlane2-0130c is blocked (not a repo bar) 58m ago: the settings guard refused the write; answer that blocker and add addresses-block=q-5wlane2-0130c to the brief",
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wlane3-0130c is blocked (not a repo bar) 67m ago: criteria-drift refused the handoff; answer that blocker and add addresses-block=q-5wlane3-0130c to the brief",
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wlane4-0130c is blocked (not a repo bar) 76m ago: no head readable for the pull request; answer that blocker and add addresses-block=q-5wlane4-0130c to the brief",
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wlane5-0130c is blocked (not a repo bar) 85m ago: the check ran out of memory; answer that blocker and add addresses-block=q-5wlane5-0130c to the brief",
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wlane6-0130c is blocked (not a repo bar) 94m ago: a test failed at the merge base; answer that blocker and add addresses-block=q-5wlane6-0130c to the brief",
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wlane7-0130c is blocked (not a repo bar) 103m ago: the ledger write timed out; answer that blocker and add addresses-block=q-5wlane7-0130c to the brief",
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wlane8-0130c is blocked (not a repo bar) 112m ago: the contract file was missing; answer that blocker and add addresses-block=q-5wlane8-0130c to the brief",
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wlane9-0130c is blocked (not a repo bar) 121m ago: the release identity check refused; answer that blocker and add addresses-block=q-5wlane9-0130c to the brief",
)

NESTED_TITLES: Final[tuple[str, ...]] = (
    "REFUSED an open pull request omnibase_infra#6786 (OMN-27896: lane resolve no longer imports the node framework (store read 2.9-4.6 s to 0.5-1.8 s)) already covers this change by ticket OMN-27896: extend that pull request, or name it with supersedes-pr=<that pull request> in the brief when this brief replaces it, or continues-pr=<that pull request> when this brief continues it.",
    "REFUSED an open pull request omnimarket#8190 (OMN-27850: the fill reads two levels (a (b)) of title) already covers this change by ticket OMN-27850: extend that pull request, or name it with supersedes-pr=<that pull request> in the brief when this brief replaces it, or continues-pr=<that pull request> when this brief continues it.",
)
