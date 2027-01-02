# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask one private reviewer for each PR head that still needs a person.

The effect re-checks what the watcher state decided: a request is refused unless the PR is
not a draft, the landing controller hand-off is on the ledger, the PR is not held, the head
is a full lowercase sha, and nobody already asked for this PR and head. A refusal is a
typed record, never a swallowed exception. A transport that is not wired refuses the send.
"""

from __future__ import annotations

import re
from typing import Any

from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_review_request_effect.models.model_review_request import (
    EnumRequestOutcome,
    EnumRequestRefusal,
    EnumReviewerSource,
    ModelPrNeedingPerson,
    ModelReviewRequestBatch,
    ModelReviewRequestRecord,
    ModelReviewRequestResult,
    ModelStandingReviewer,
)
from omnimarket.nodes.node_review_request_effect.protocols.protocol_review_request_ports import (
    ProtocolLedgerAppender,
    ProtocolSlackSender,
)

_RULING_REF = "2026-12-06T00:11:52Z"
_HEAD_SHA = re.compile(r"^[0-9a-f]{40}$")


def _cell(text: str) -> str:
    """One ledger-cell-safe line: no pipe, no newline."""
    return " ".join(text.replace("|", "/").split())


def sent_row_names(row: str, repo: str, number: int, head: str) -> bool:
    """True when *row* is a SENT-ON-BEHALF row naming this PR and head."""
    tokens = row.split()
    if not tokens or tokens[0] != "SENT-ON-BEHALF":
        return False
    return f"pr={repo}#{number}" in tokens and f"head={head}" in tokens


class HandlerReviewRequest:
    def __init__(self, container: ModelONEXContainer) -> None:
        # The Slack sender and the ledger appender resolve from the container when a request runs;
        # a port the container does not hold is a typed refusal, never a send.
        self._container = container

    def _port(self, protocol: Any) -> Any:
        try:
            return self._container.get_service(protocol)
        except Exception:
            return None

    def handle(self, batch: ModelReviewRequestBatch) -> ModelReviewRequestResult:
        sent_keys: set[tuple[str, int, str]] = set()
        slack: ProtocolSlackSender | None = self._port(ProtocolSlackSender)
        ledger: ProtocolLedgerAppender | None = self._port(ProtocolLedgerAppender)
        records = [self._one(batch, pr, sent_keys, slack, ledger) for pr in batch.prs]
        return ModelReviewRequestResult(
            correlation_id=batch.correlation_id,
            dry_run=batch.dry_run,
            records=records,
            sent_count=sum(
                r.outcome in (EnumRequestOutcome.SENT, EnumRequestOutcome.SENT_UNLOGGED)
                for r in records
            ),
            unlogged_count=sum(
                r.outcome is EnumRequestOutcome.SENT_UNLOGGED for r in records
            ),
            refused_count=sum(
                r.outcome in (EnumRequestOutcome.REFUSED, EnumRequestOutcome.FAILED)
                for r in records
            ),
        )

    def _record(
        self,
        pr: ModelPrNeedingPerson,
        outcome: EnumRequestOutcome,
        *,
        refusal: EnumRequestRefusal | None = None,
        detail: str = "",
        text: str = "",
        permalink: str = "",
        row: str = "",
        person: str = "",
        source: EnumReviewerSource | None = None,
    ) -> ModelReviewRequestRecord:
        return ModelReviewRequestRecord(
            pr=f"{pr.repo}#{pr.number}",
            head=pr.head,
            person=person,
            source=source,
            outcome=outcome,
            refusal=refusal,
            detail=detail,
            text=text,
            permalink=permalink,
            ledger_row=row,
        )

    def _refuse(
        self, pr: ModelPrNeedingPerson, why: EnumRequestRefusal, detail: str = ""
    ) -> ModelReviewRequestRecord:
        return self._record(pr, EnumRequestOutcome.REFUSED, refusal=why, detail=detail)

    def _pick_reviewer(
        self,
        pr: ModelPrNeedingPerson,
        batch: ModelReviewRequestBatch,
    ) -> tuple[ModelStandingReviewer, EnumReviewerSource] | None:
        # CODEOWNERS first, in codeowner_logins order, not the author.
        for login in pr.codeowner_logins:
            if login == pr.author_login:
                continue
            for r in batch.reviewers:
                if r.login == login:
                    return r, EnumReviewerSource.CODEOWNERS
        # Then the standing list, first standing reviewer whose login != author.
        for r in batch.reviewers:
            if r.standing and r.login != pr.author_login:
                return r, EnumReviewerSource.STANDING_LIST
        return None

    def _one(
        self,
        batch: ModelReviewRequestBatch,
        pr: ModelPrNeedingPerson,
        sent_keys: set[tuple[str, int, str]],
        slack: ProtocolSlackSender | None,
        ledger: ProtocolLedgerAppender | None,
    ) -> ModelReviewRequestRecord:
        if pr.draft:
            return self._refuse(pr, EnumRequestRefusal.DRAFT_PR)
        if not pr.handoff_msg_seen:
            return self._refuse(pr, EnumRequestRefusal.NO_HANDOFF)
        if pr.held:
            return self._refuse(pr, EnumRequestRefusal.HELD)
        if not _HEAD_SHA.match(pr.head):
            return self._refuse(pr, EnumRequestRefusal.BAD_HEAD)

        # Already requested?
        key = (pr.repo, pr.number, pr.head)
        if key in sent_keys:
            return self._refuse(pr, EnumRequestRefusal.ALREADY_REQUESTED)
        for row in batch.ledger_rows:
            if sent_row_names(row, pr.repo, pr.number, pr.head):
                return self._refuse(pr, EnumRequestRefusal.ALREADY_REQUESTED)

        picked = self._pick_reviewer(pr, batch)
        if picked is None:
            return self._refuse(pr, EnumRequestRefusal.NO_REVIEWER)
        reviewer, source = picked

        if not reviewer.private_to_operator:
            return self._refuse(pr, EnumRequestRefusal.SHARED_CONVERSATION)

        text = (
            f"Review request: {pr.repo}#{pr.number} - {pr.title}\n"
            f"{pr.url}\n"
            f"need={pr.need.value} head={pr.head[:12]}\n"
            f"\n(via {batch.operator_first_name}'s agent)"
        )

        if batch.dry_run:
            return self._record(
                pr,
                EnumRequestOutcome.DRY_RUN,
                text=text,
                person=reviewer.name,
                source=source,
            )

        if slack is None:
            return self._refuse(pr, EnumRequestRefusal.SLACK_SENDER_UNAVAILABLE)
        if ledger is None:
            return self._refuse(pr, EnumRequestRefusal.LEDGER_UNAVAILABLE)

        try:
            permalink = slack.send(reviewer.slack_conversation_id, text)
        except Exception as exc:
            return self._record(
                pr,
                EnumRequestOutcome.FAILED,
                refusal=EnumRequestRefusal.SEND_FAILED,
                detail=type(exc).__name__,
                text=text,
                person=reviewer.name,
                source=source,
            )

        # Send succeeded — record the dedupe key.
        sent_keys.add(key)

        row = _cell(
            f"SENT-ON-BEHALF (RULING {_RULING_REF}) to {reviewer.name} {permalink}: "
            f"review request pr={pr.repo}#{pr.number} head={pr.head} "
            f"need={pr.need.value} source={source.value}"
        )
        try:
            ledger.append(row)
        except Exception as exc:
            return self._record(
                pr,
                EnumRequestOutcome.SENT_UNLOGGED,
                detail=type(exc).__name__,
                text=text,
                permalink=permalink,
                row=row,
                person=reviewer.name,
                source=source,
            )
        return self._record(
            pr,
            EnumRequestOutcome.SENT,
            text=text,
            permalink=permalink,
            row=row,
            person=reviewer.name,
            source=source,
        )
