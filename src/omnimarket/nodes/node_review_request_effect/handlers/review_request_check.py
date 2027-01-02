# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The review request check: its own known-bad and known-good samples.

``run_samples`` drives the real handler: a known-good PR is admitted and asked once, and every
known-bad PR (draft, no hand-off, held, short head, the same head a second time, no reviewer,
a shared conversation) is refused with nothing sent. Wired as a required CI step and a
pre-commit hook; ``python -m omnimarket.nodes.node_review_request_effect.handlers.review_request_check``
exits 1 on any problem.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from unittest.mock import MagicMock
from uuid import UUID

from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_review_request_effect import NodeReviewRequestEffect
from omnimarket.nodes.node_review_request_effect.models.model_review_request import (
    EnumPersonNeed,
    EnumRequestOutcome,
    EnumRequestRefusal,
    ModelPrNeedingPerson,
    ModelReviewRequestBatch,
    ModelStandingReviewer,
)
from omnimarket.nodes.node_review_request_effect.protocols.protocol_review_request_ports import (
    ProtocolLedgerAppender,
    ProtocolSlackSender,
)

_HEAD = "c" * 40
_SAMPLE_CORRELATION = UUID(int=1)


class _Slack:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, conversation_id: str, text: str) -> str:
        self.sent.append(conversation_id)
        return "sample-permalink"


class _Ledger:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def append(self, row: str) -> None:
        self.rows.append(row)


def sample_container(slack: object | None, ledger: object | None) -> ModelONEXContainer:
    """A container double that yields the given Slack sender and ledger appender by protocol."""
    provided: dict[type, object | None] = {
        ProtocolSlackSender: slack,
        ProtocolLedgerAppender: ledger,
    }
    container = MagicMock(spec=ModelONEXContainer)

    def get_service(protocol: type) -> object:
        service = provided.get(protocol)
        if service is None:
            raise LookupError(protocol.__name__)
        return service

    container.get_service.side_effect = get_service
    return container


def _pr(**kw: object) -> ModelPrNeedingPerson:
    base: dict[str, object] = {
        "repo": "sample/repo",
        "number": 1,
        "head": _HEAD,
        "url": "/".join(("sample", "repo", "pull", "1")),
        "need": EnumPersonNeed.REVIEW_REQUIRED,
        "handoff_msg_seen": True,
    }
    base.update(kw)
    return ModelPrNeedingPerson.model_validate(base)


def _reviewer(*, private: bool = True) -> ModelStandingReviewer:
    return ModelStandingReviewer(
        login="sample-reviewer",
        name="Sample Reviewer",
        slack_conversation_id="SAMPLE-DM",
        private_to_operator=private,
    )


def _run(
    build: Callable[[ModelONEXContainer], NodeReviewRequestEffect],
    pr: ModelPrNeedingPerson,
    reviewers: list[ModelStandingReviewer],
    rows: list[str] | None = None,
) -> tuple[ModelReviewRequestBatch, _Slack, _Ledger, list[EnumRequestOutcome]]:
    slack, ledger = _Slack(), _Ledger()
    batch = ModelReviewRequestBatch(
        correlation_id=_SAMPLE_CORRELATION,
        lane="sample-lane",
        operator_first_name="Sample",
        prs=[pr],
        reviewers=reviewers,
        ledger_rows=rows or [],
        dry_run=False,
    )
    handler = build(sample_container(slack, ledger))
    result = handler.handle(batch)
    return batch, slack, ledger, [r.outcome for r in result.records]


def run_samples(
    build: Callable[[ModelONEXContainer], NodeReviewRequestEffect],
) -> list[str]:
    """Return one problem per sample the handler gets wrong; empty when all hold."""
    problems: list[str] = []
    _, slack, ledger, outcomes = _run(build, _pr(), [_reviewer()])
    if (
        outcomes != [EnumRequestOutcome.SENT]
        or len(slack.sent) != 1
        or len(ledger.rows) != 1
    ):
        problems.append("known-good PR was not asked exactly once with one row")
    else:
        again = _run(build, _pr(), [_reviewer()], ledger.rows)
        if again[3] != [EnumRequestOutcome.REFUSED] or again[1].sent:
            problems.append("known-bad second send for the same head was not refused")
    bad: dict[str, tuple[ModelPrNeedingPerson, list[ModelStandingReviewer]]] = {
        EnumRequestRefusal.DRAFT_PR: (_pr(draft=True), [_reviewer()]),
        EnumRequestRefusal.NO_HANDOFF: (_pr(handoff_msg_seen=False), [_reviewer()]),
        EnumRequestRefusal.HELD: (_pr(held=True), [_reviewer()]),
        EnumRequestRefusal.BAD_HEAD: (_pr(head="abc"), [_reviewer()]),
        EnumRequestRefusal.NO_REVIEWER: (_pr(), []),
        EnumRequestRefusal.SHARED_CONVERSATION: (_pr(), [_reviewer(private=False)]),
    }
    for name, (pr, reviewers) in bad.items():
        _, slack, ledger, outcomes = _run(build, pr, reviewers)
        if outcomes != [EnumRequestOutcome.REFUSED] or slack.sent or ledger.rows:
            problems.append(
                f"known-bad sample {name} was not refused with nothing sent"
            )
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    del argv
    problems = run_samples(NodeReviewRequestEffect)
    for problem in problems:
        sys.stderr.write(f"review-request-check: {problem}\n")
    if not problems:
        sys.stdout.write(
            "review-request-check: known-good admitted, known-bad refused\n"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
