# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a queue line's live ticket refuses at load: a doubled criterion label (OMN-28357), and another person's ticket
under a line that writes code (OMN-27663), whose writes the ticket write node would refuse. A line's ``allows:``
line that may not be an exception is refused here too (OMN-22990). So is a line that would open a second pull request
while an open draft of its ticket already changes the file it names as its fix site (OMN-28003): the open drafts come
from the source-control gateway and their files from git, never from a watcher file one host holds."""

from __future__ import annotations

import functools
import json
import logging
import re
import shlex
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.scm.scm_gateway_open_prs import DEFAULT_TIMEOUT_S
from omnimarket.handlers.ticket_write_admission import admitted_assignees
from omnimarket.models.model_github_gateway_io import ModelOpenPrFactsResult
from omnimarket.models.model_pr_duplicate_guard import (
    ModelFileTouch,
    ModelOpenPr,
    ModelPrTouch,
)
from omnimarket.models.overlay_documents.model_lab_fill_work_sources_settings_overlay import (
    ModelLabFillSettingsOverlay,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_criteria_lines import (
    TicketFacts,
    TicketReader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    _SITE_LINE,
    delivers_of,
    doubled_label_refusals,
    is_read_only,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_allows_line import (
    ModelQueueAllowedAct,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_ticket_refusals import (
    ModelQueueTicketRefusal,
    ModelQueueTicketRefusals,
    ModelQueueTicketRefusalsRequest,
)
from omnimarket.nodes.node_pr_duplicate_snapshot_effect.ports.protocol_open_pr_facts_source import (
    OpenPrFactsUnreadableError,
    ProtocolOpenPrFactsSource,
)

logger = logging.getLogger(__name__)

#: ``(repository, ticket)`` to the ticket's open drafts there, or None when the open changes could not be read.
OpenDraftsReader = Callable[[str, str], tuple[ModelOpenPr, ...] | None]

#: The settings store record that holds ``operator_id``, the operator the fill declares.
FILL_SETTINGS_RECORD = "node_lab_fill_effect"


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

    def open_drafts_reader(
        self, env: Mapping[str, str], config: Mapping[str, Any]
    ) -> OpenDraftsReader:
        """A ticket's open drafts from the gateway's ``open_pr_facts``, each with its files from ``git diff`` of the
        clone at the draft's head. The clone root keys and gateway lane are ``open_drafts`` of the queue's ``config``,
        the git time limit its ``pr_state`` one. A config that declares no ``open_drafts`` reads nothing."""
        declared = config.get("open_drafts")
        if declared is None:
            return lambda _repo, _ticket: None
        git_timeout = int(config["pr_state"]["git_timeout_seconds"])
        root = next(
            (env[key] for key in declared["clone_root_env"] if env.get(key)), ""
        )

        @functools.cache
        def open_prs(name: str) -> ModelOpenPrFactsResult | None:
            from omnimarket.handlers.scm.scm_cli import gateway_open_prs_source

            facts: ProtocolOpenPrFactsSource = gateway_open_prs_source(
                {
                    "bus": "kafka",
                    "bus_lane": str(declared["bus_lane"]),
                    "kafka_bootstrap": None,
                    # The bus lane is declared under the workspace root.
                    "omnibase_path": Path(env.get("OMNIBASE_PATH") or root),
                },
                DEFAULT_TIMEOUT_S,
            )
            try:
                result = facts.read(f"{declared['repo_owner']}/{name}")
            except (OpenPrFactsUnreadableError, OSError, RuntimeError, ValueError) as e:
                logger.warning("open pull requests of %s were not read: %s", name, e)
                return None
            if result.truncated:
                # A draft the cut list holds is still proof; one it dropped cannot be judged.
                logger.warning(
                    "open drafts of %s were not all read: the list is cut at %d",
                    name,
                    len(result.prs),
                )
            return result

        def git(clone: Path, *args: str) -> str | None:
            try:
                done = subprocess.run(
                    ["git", "-C", str(clone), *args],
                    capture_output=True,
                    text=True,
                    timeout=git_timeout,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                return None
            return done.stdout if done.returncode == 0 else None

        def touch(
            clone: Path, number: int, base: str, head_sha: str
        ) -> ModelPrTouch | None:
            diff = ("diff", "--name-only", "--no-renames")
            span = f"origin/{base}...{head_sha}"
            names = git(clone, *diff, span)
            if names is None:
                git(clone, "fetch", "--no-tags", "origin", f"refs/pull/{number}/head")
                names = git(clone, *diff, span)
            if names is None:
                return None
            return ModelPrTouch(
                files=tuple(ModelFileTouch(path=p) for p in names.splitlines() if p)
            )

        def read(repo: str, ticket: str) -> tuple[ModelOpenPr, ...] | None:
            name = repo.split("/")[-1]
            clone = Path(root) / name
            if not root or not (clone / ".git").exists():
                return None
            listed = open_prs(name)
            if listed is None:
                return None
            mark = re.compile(rf"(?<![\w-]){re.escape(ticket)}(?!\d)", re.IGNORECASE)
            return tuple(
                ModelOpenPr(
                    number=pr.number,
                    head_ref=pr.head_ref,
                    base=pr.base_ref,
                    title=pr.title,
                    draft=True,
                    touch=touch(clone, pr.number, pr.base_ref, pr.head_sha),
                )
                for pr in listed.prs
                if pr.draft and mark.search(f"{pr.title} {pr.head_ref}")
            )

        return read

    def handle(
        self, request: ModelQueueTicketRefusalsRequest
    ) -> ModelQueueTicketRefusals:
        kept = dict(request.lines)
        refused: list[ModelQueueTicketRefusal] = []
        labels_unread: list[str] = []
        assignees_unread: list[str] = []
        drafts_unread: list[str] = []
        read_drafts = request.read_open_drafts or self.open_drafts_reader(
            request.env, request.config
        )
        admission = self._admission(request.env)
        for lane, raw in request.lines.items():
            cells = raw.split("\t")
            ticket, brief = cells[1], cells[5].replace("\\n", "\n")
            try:
                ModelQueueAllowedAct.model_validate(brief)
            except ValidationError as exc:
                del kept[lane]
                barred = str(exc.errors()[0]["ctx"]["error"])
                refused.append(
                    ModelQueueTicketRefusal(lane=lane, ticket=ticket, reason=barred)
                )
                continue
            if is_read_only(brief):
                continue
            # A pr cell that names a pull request continues it; only ``-`` opens a new one.
            second, unread = (
                self._second_draft_refusals(ticket, brief, read_drafts)
                if cells[4] == "-" and re.fullmatch(r"OMN-\d+", ticket)
                else ([], False)
            )
            if unread:
                drafts_unread.append(lane)
            labels = bool(delivers_of(brief))
            # Nobody declared means nobody to judge by; only a ticket id names a ticket to read.
            owned = bool(re.fullmatch(r"OMN-\d+", ticket)) and (
                admission is None or any(admission)
            )
            if not labels and not owned and not second:
                continue
            facts: TicketFacts | None = (
                request.read_ticket(ticket) if labels or owned else None
            )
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
            reasons = second + reasons
            if reasons:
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
            drafts_unread=tuple(drafts_unread),
        )

    def _second_draft_refusals(
        self, ticket: str, brief: str, read_drafts: OpenDraftsReader
    ) -> tuple[list[str], bool]:
        """The refusal naming each open draft of ``ticket`` that already changes a ``fix-site`` file of the line, and
        whether a site could not be judged. A ``cites-pr=`` or ``own-pr=new`` line does not lift it."""
        refusals: list[str] = []
        unread = False
        for site in _SITE_LINE.finditer(brief):
            if site["kind"] != "fix-site":
                continue
            name = site["repo"].split("/")[-1]
            drafts = read_drafts(name, ticket)
            if drafts is None:
                unread = True
                continue
            for draft in drafts:
                if draft.touch is None:
                    unread = True
                elif any(each.path == site["path"] for each in draft.touch.files):
                    ref = f"{name}#{draft.number}"
                    refusals.append(
                        f"SECOND-DRAFT {ref}: this open draft of {ticket} already changes {site['path']}, the line's "
                        "fix site, and the pr cell is -, so the line would open a second pull request; citing it or "
                        f"own-pr=new does not lift this; fix: put {ref} in the pr cell and add continues-pr={ref}"
                    )
        if unread:
            logger.warning("open drafts of %s were not all read", ticket)
        return list(dict.fromkeys(refusals)), unread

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
