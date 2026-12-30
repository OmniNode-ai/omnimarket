# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a queue load refuses by reading beyond the line: a new name for work the queue already holds (OMN-22678), a
doubled criterion label (OMN-28357), another person's ticket under a line that writes code (OMN-27663), whose writes the
ticket write node would refuse, and a saved patch that delivers other labels than the line proves."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.ticket_write_admission import admitted_assignees
from omnimarket.models.overlay_documents.model_lab_fill_work_sources_settings_overlay import (
    ModelLabFillSettingsOverlay,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    MERGED_REASON_PREFIX,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ALREADY_MET_REASON_PREFIX,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_criteria_lines import (
    TicketFacts,
    TicketReader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    READ_AT_RE,
    REPO_CHECKS_SENTENCE,
    WATCHER_STATE_ENV,
    delivers_of,
    doubled_label_refusals,
    is_read_only,
    park_key,
    saved_patch_refusals,
    without_head_delivers,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_ticket_refusals import (
    ModelQueueTicketRefusal,
    ModelQueueTicketRefusals,
    ModelQueueTicketRefusalsRequest,
)

#: The settings store record that holds ``operator_id``, the operator the fill declares.
FILL_SETTINGS_RECORD = "node_lab_fill_effect"

#: The queue's stored row states and the mark it puts before a lane's ending in a brief. The queue handler declares
#: them and a handler may not import another handler module; a test holds these to that declaration.
END_MARK = "Previous end of this lane"
STATE_DONE, STATE_LEASED, STATE_REFUSED = "done", "leased", "refused"
#: The one letter that follows a lane name's four digits: q-x-0100, q-x-0100a and q-x-0100b are one order's names.
_NAME_LETTER = re.compile(r"(?<=-\d{4})[a-z](?=-|$)")
#: The commit checks a load appends to a stored brief, which a line not yet loaded does not carry.
_REPO_CHECKS = re.compile(
    rf"{re.escape(REPO_CHECKS_SENTENCE)}:\n```text\n.*?\n```", re.DOTALL
)


class HandlerQueueTicketRefusals:
    """Reads each line's ticket once, through the reader given, and refuses the lines its ticket cannot carry."""

    def ticket_reader(self, command: str, *, timeout_seconds: int) -> TicketReader:
        """The ticket through the ticket read command (``onex ticket read``), which answers its terminal event as the
        last line of standard output. Any other answer is unread."""
        argv = shlex.split(command)

        def read(ticket: str) -> TicketFacts | None:
            if not argv:
                return None
            try:
                done = subprocess.run(
                    [*argv, ticket],
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                )
                result = json.loads(done.stdout.strip().splitlines()[-1])["payload"][
                    "result"
                ]
                state = result["ticket_status"]
                description = result.get("description_body") or ""
                assignee = result.get("assignee") or ""
                assignee_id = result.get("assignee_id") or ""
            except (
                OSError,
                subprocess.TimeoutExpired,
                ValueError,
                LookupError,
                TypeError,
                AttributeError,
            ):
                return None
            if done.returncode != 0 or not isinstance(state, str) or not state:
                return None
            return TicketFacts(state, str(description), str(assignee), str(assignee_id))

        return read

    def handle(
        self, request: ModelQueueTicketRefusalsRequest
    ) -> ModelQueueTicketRefusals:
        kept = dict(request.lines)
        refused: list[ModelQueueTicketRefusal] = []
        labels_unread: list[str] = []
        assignees_unread: list[str] = []
        admission = self._admission(request.env)
        rows = request.queue.rows() if request.queue is not None else {}
        stored = request.queue.documents() if request.queue is not None else {}
        held = {
            lane: (raw, rows.get(lane) or {})
            for lane, raw in stored.items()
            if (rows.get(lane) or {}).get("state") != STATE_REFUSED
        }
        for lane, raw in request.lines.items():
            cells = raw.split("\t")
            ticket, brief = cells[1], cells[5].replace("\\n", "\n")
            if request.queue is not None and lane not in stored:
                if said := self._held_work(request, lane, raw, held):
                    del kept[lane]
                    refused.append(
                        ModelQueueTicketRefusal(lane=lane, ticket=ticket, reason=said)
                    )
                    continue
                held[lane] = (raw, {})
            if is_read_only(brief):
                continue
            labels = bool(delivers_of(brief))
            # Nobody declared means nobody to judge by; only a ticket id names a ticket to read.
            owned = bool(re.fullmatch(r"OMN-\d+", ticket)) and (
                admission is None or any(admission)
            )
            if not labels and not owned:
                continue
            facts: TicketFacts | None = request.read_ticket(ticket)
            reasons: list[str] = []
            if facts is None:
                if labels:
                    labels_unread.append(lane)
            elif labels:
                reasons = doubled_label_refusals(ticket, brief, facts.description)
            if owned:
                if facts is None or admission is None:
                    assignees_unread.append(lane)
                else:
                    reasons += self._assignee_refusals(ticket, facts, *admission)
            if reasons:
                del kept[lane]
                refused.append(
                    ModelQueueTicketRefusal(
                        lane=lane, ticket=ticket, reason="; ".join(reasons)
                    )
                )
        for lane, raw in list(kept.items()) if request.config else ():
            cells = raw.split("\t")
            ticket, brief = cells[1], cells[5].replace("\\n", "\n")
            clone_root = Path(str(request.config["pr_state"]["clone_root"]))
            if reasons := saved_patch_refusals(ticket, brief, clone_root):
                del kept[lane]
                refused.append(
                    ModelQueueTicketRefusal(
                        lane=lane, ticket=ticket, reason="; ".join(reasons)
                    )
                )
        return ModelQueueTicketRefusals(
            lines=kept,
            refused=tuple(refused),
            labels_unread=tuple(labels_unread),
            assignees_unread=tuple(assignees_unread),
        )

    def _held_work(
        self,
        request: ModelQueueTicketRefusalsRequest,
        lane: str,
        raw: str,
        held: Mapping[str, tuple[str, Mapping[str, Any]]],
    ) -> str:
        """Why ``lane`` is a new name for held work, empty when it is not. Work is the ticket, the pull request and the
        brief without either line's name and without what a send or a load adds to a brief."""
        cells = raw.split("\t")
        ticket, pr = cells[1], cells[4]
        for other, (stored, row) in held.items():
            was = stored.split("\t")
            if len(was) < 6 or was[1] != ticket:
                continue
            brief = was[5].replace("\\n", "\n")
            # A lane that ended and was reopened may have had its pull request written into its stored line.
            if was[4] != pr and not (pr == "-" and END_MARK in brief):
                continue
            names = (lane, other)
            if park_key(ticket, pr, self._work(brief, names)) != park_key(
                ticket, pr, self._work(cells[5].replace("\\n", "\n"), names)
            ):
                continue
            if said := self._still_held(request, other, pr, row, new=lane):
                return (
                    f"HELD-WORK {lane}: this ticket and brief are held by line {other} {said}; fix: do not send it "
                    "under another name"
                )
        return ""

    def _work(self, brief: str, names: tuple[str, ...]) -> str:
        text = brief.partition("\n\n" + END_MARK)[0]
        text = READ_AT_RE.sub("", without_head_delivers(_REPO_CHECKS.sub("", text)))
        for name in sorted(names, key=len, reverse=True):
            text = re.sub(rf"(?<![\w-]){re.escape(name)}(?!\w)", "", text)
        return "\n".join(line for line in text.splitlines() if line.strip())

    def _still_held(
        self,
        request: ModelQueueTicketRefusalsRequest,
        lane: str,
        pr: str,
        row: Mapping[str, Any],
        *,
        new: str,
    ) -> str:
        """How line ``lane`` holds its work: waiting, leased, running, or ended done on the change's present head.
        A running line lets ``new`` through when the two names are one letter apart and the head moved since it was
        sent: a repeat of one order is the same change, head and task."""
        if row.get("state") != STATE_DONE:
            return "(leased)" if row.get("state") == STATE_LEASED else "(waiting)"
        placed = str(row.get("placed_at") or "")
        closed = (MERGED_REASON_PREFIX, ALREADY_MET_REASON_PREFIX)
        if not placed or str(row.get("reason", "")).startswith(closed):
            return ""
        rows = self._end_rows(request, lane, datetime.fromisoformat(placed))
        if not rows:
            life = int(request.config["lane_rows"]["running_life_seconds"])
            now = request.now() if request.now else datetime.now(UTC)
            age = now - datetime.fromisoformat(placed)
            if age > timedelta(seconds=life):
                return ""
            if _NAME_LETTER.sub("", new) == _NAME_LETTER.sub(
                "", lane
            ) and self._moved_since(request, pr, placed):
                return ""
            return f"(running): sent at {placed} and no end row of it was read"
        cells = [
            dict(c.split("=", 1) for c in row_text.split(" | ") if "=" in c)
            for row_text in rows
        ]
        if cells[-1].get("outcome") != "done":
            return ""
        if pr != "-":
            now_head = self._head(request, pr)
            if not any(
                cell.get("head") and now_head.startswith(cell["head"]) for cell in cells
            ):
                return ""
        return f"which ended done, end row: {' | '.join(rows[-1].split(' | ')[:3])}"

    def _end_rows(
        self,
        request: ModelQueueTicketRefusalsRequest,
        lane: str,
        since: datetime,
    ) -> list[str]:
        """All TERMINAL rows of ``lane`` written since it was sent, oldest first, empty when none was read."""
        config = request.config["lane_rows"]
        command_env = str(config["command_env"])
        declared = str(
            (request.config.get("step_environment") or {}).get(command_env, "")
        )
        command = shlex.split(request.env.get(command_env) or declared)
        if not command:
            return []
        query = {
            "query": "rows",
            "kinds": ["TERMINAL"],
            "since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "term": f"lane={lane} |",
            "lines_only": True,
        }
        try:
            done = subprocess.run(
                [*command, *map(str, config["command_args"])],
                input=json.dumps(query),
                capture_output=True,
                text=True,
                timeout=int(config["timeout_seconds"]),
                check=False,
            )
            answer = json.loads(done.stdout)
            if done.returncode != 0 or answer["status"] != "ok":
                return []
            return sorted(str(line) for line in answer["lines"])
        except (
            OSError,
            subprocess.TimeoutExpired,
            ValueError,
            LookupError,
            TypeError,
        ):
            return []

    def _moved_since(
        self, request: ModelQueueTicketRefusalsRequest, pr: str, placed: str
    ) -> bool:
        """Whether the change's present head was committed after ``placed``, so it was not the head then; False when
        the clone cannot say."""
        head = self._head(request, pr)
        try:
            done = subprocess.run(
                [
                    "git",
                    "-C",
                    str(
                        Path(str(request.config["pr_state"]["clone_root"]))
                        / pr.partition("#")[0]
                    ),
                    "show",
                    "-s",
                    "--format=%ct",
                    "--end-of-options",
                    f"{head}^{{commit}}",
                ],
                capture_output=True,
                text=True,
                timeout=int(request.config["pr_state"]["git_timeout_seconds"]),
                check=False,
            )
            return int(done.stdout) > datetime.fromisoformat(placed).timestamp()
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return False

    def _head(self, request: ModelQueueTicketRefusalsRequest, pr: str) -> str:
        """The change's head as the PR watcher's state holds it, empty when it holds none."""
        path = request.env.get(WATCHER_STATE_ENV, "").strip() or str(
            request.config["pr_state"]["watcher_state"]
        )
        try:
            state = json.loads(Path(path).read_text(encoding="utf-8"))
            return str(state["prs"][pr]["facts"]["head_sha"])
        except (OSError, ValueError, LookupError, TypeError):
            return ""

    def _admission(self, env: Mapping[str, str]) -> tuple[str, frozenset[str]] | None:
        """The operator the fill declares and the ticket write node's admitted set, casefolded; None when unreadable."""
        try:
            fill = load_store_setting(
                FILL_SETTINGS_RECORD,
                ModelLabFillSettingsOverlay,
                env,
                default=ModelLabFillSettingsOverlay(),
            )
            return (fill.operator_id or "").strip().casefold(), admitted_assignees(env)
        except (OSError, RuntimeError, ValueError):
            return None

    def _assignee_refusals(
        self,
        ticket: str,
        facts: TicketFacts,
        operator: str,
        admitted: frozenset[str],
    ) -> list[str]:
        """The refusal of a ticket assigned to a person who is neither the operator nor admitted. The person's name is
        never repeated: the refusal goes to a ledger row."""
        held_by = {facts.assignee.strip(), facts.assignee_id.strip()} - {""}
        names = {name.casefold() for name in held_by}
        if not names or names & {operator, *admitted}:
            return []
        return [
            f"FOREIGN-ASSIGNEE {ticket}: the ticket is assigned to another person, and the ticket write node refuses "
            "this lane's writes to it; fix: use a ticket of ours for the line, one assigned to the operator or an "
            "admitted assignee"
        ]
