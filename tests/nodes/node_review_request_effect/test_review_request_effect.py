# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Review request effect: one request per PR head, to the CODEOWNERS or standing reviewer."""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.nodes.node_review_request_effect.handlers.handler_review_request import (
    HandlerReviewRequest,
    sent_row_names,
)
from omnimarket.nodes.node_review_request_effect.handlers.review_request_check import (
    sample_container,
)
from omnimarket.nodes.node_review_request_effect.models.model_review_request import (
    EnumPersonNeed,
    EnumRequestOutcome,
    EnumRequestRefusal,
    EnumReviewerSource,
    ModelPrNeedingPerson,
    ModelReviewRequestBatch,
    ModelStandingReviewer,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
OTHER_HEAD = "b" * 40


class FakeSlack:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, conversation_id: str, text: str) -> str:
        self.sent.append((conversation_id, text))
        return f"https://slack.example/p/{len(self.sent)}"


class FakeLedger:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def append(self, row: str) -> None:
        self.rows.append(row)


def pr(**kw: object) -> ModelPrNeedingPerson:
    base: dict[str, object] = {
        "repo": "OmniNode-ai/omnimarket",
        "number": 12,
        "head": HEAD,
        "url": "https://github.com/OmniNode-ai/omnimarket/pull/12",
        "author_login": "agent",
        "need": EnumPersonNeed.REVIEW_REQUIRED,
        "handoff_msg_seen": True,
    }
    base.update(kw)
    return ModelPrNeedingPerson.model_validate(base)


def person(
    login: str = "pat", *, private: bool = True, standing: bool = True
) -> ModelStandingReviewer:
    return ModelStandingReviewer(
        login=login,
        name=login.title(),
        slack_conversation_id=f"D-{login}",
        private_to_operator=private,
        standing=standing,
    )


def batch(
    prs: list[ModelPrNeedingPerson],
    reviewers: list[ModelStandingReviewer] | None = None,
    *,
    rows: list[str] | None = None,
    dry_run: bool = False,
) -> ModelReviewRequestBatch:
    return ModelReviewRequestBatch(
        correlation_id=uuid4(),
        lane="orchestrator-x",
        operator_first_name="Jonah",
        prs=prs,
        reviewers=reviewers if reviewers is not None else [person()],
        ledger_rows=rows or [],
        dry_run=dry_run,
    )


def run(
    b: ModelReviewRequestBatch,
) -> tuple[HandlerReviewRequest, FakeSlack, FakeLedger, list]:
    slack, ledger = FakeSlack(), FakeLedger()
    result = HandlerReviewRequest(sample_container(slack, ledger)).handle(b)
    return (
        HandlerReviewRequest(sample_container(slack, ledger)),
        slack,
        ledger,
        result.records,
    )


def test_known_good_pr_gets_one_request_with_footer_and_one_row() -> None:
    _, slack, ledger, records = run(batch([pr()]))
    assert [r.outcome for r in records] == [EnumRequestOutcome.SENT]
    assert len(slack.sent) == 1
    conversation, text = slack.sent[0]
    assert conversation == "D-pat"
    assert "OmniNode-ai/omnimarket#12" in text
    assert HEAD[:12] in text
    assert text.rstrip().endswith("(via Jonah's agent)")
    assert len(ledger.rows) == 1
    assert ledger.rows[0].startswith("SENT-ON-BEHALF")
    assert sent_row_names(ledger.rows[0], "OmniNode-ai/omnimarket", 12, HEAD)


def test_codeowner_is_asked_before_the_standing_list() -> None:
    reviewers = [person("pat"), person("kim", standing=False)]
    _, slack, _, records = run(batch([pr(codeowner_logins=["kim"])], reviewers))
    assert slack.sent[0][0] == "D-kim"
    assert records[0].source is EnumReviewerSource.CODEOWNERS


def test_standing_list_is_used_when_codeowners_names_nobody_on_it() -> None:
    _, slack, _, records = run(batch([pr(codeowner_logins=["stranger"])]))
    assert slack.sent[0][0] == "D-pat"
    assert records[0].source is EnumReviewerSource.STANDING_LIST


def test_known_bad_second_send_for_the_same_head_is_refused() -> None:
    b = batch([pr()])
    slack, ledger = FakeSlack(), FakeLedger()
    handler = HandlerReviewRequest(sample_container(slack, ledger))
    handler.handle(b)
    again = b.model_copy(update={"ledger_rows": list(ledger.rows)})
    records = handler.handle(again).records
    assert records[0].refusal is EnumRequestRefusal.ALREADY_REQUESTED
    assert len(slack.sent) == 1
    assert len(ledger.rows) == 1


def test_a_new_head_gets_a_new_request() -> None:
    b = batch(
        [pr(head=OTHER_HEAD)],
        rows=[
            f"SENT-ON-BEHALF to Pat: review request pr=OmniNode-ai/omnimarket#12 head={HEAD}"
        ],
    )
    _, slack, _, records = run(b)
    assert records[0].outcome is EnumRequestOutcome.SENT
    assert len(slack.sent) == 1


def test_same_pr_twice_in_one_batch_sends_once() -> None:
    _, slack, _, records = run(batch([pr(), pr()]))
    assert len(slack.sent) == 1
    assert records[1].refusal is EnumRequestRefusal.ALREADY_REQUESTED


@pytest.mark.parametrize(
    ("kw", "refusal"),
    [
        ({"draft": True}, EnumRequestRefusal.DRAFT_PR),
        ({"handoff_msg_seen": False}, EnumRequestRefusal.NO_HANDOFF),
        ({"held": True}, EnumRequestRefusal.HELD),
        ({"head": "abc"}, EnumRequestRefusal.BAD_HEAD),
    ],
)
def test_known_bad_pr_is_refused_and_nothing_is_sent(
    kw: dict[str, object], refusal: EnumRequestRefusal
) -> None:
    _, slack, ledger, records = run(batch([pr(**kw)]))
    assert records[0].refusal is refusal
    assert slack.sent == []
    assert ledger.rows == []


def test_no_reviewer_and_shared_conversation_are_refused() -> None:
    _, slack, _, records = run(batch([pr()], []))
    assert records[0].refusal is EnumRequestRefusal.NO_REVIEWER
    _, slack, _, records = run(batch([pr()], [person(private=False)]))
    assert records[0].refusal is EnumRequestRefusal.SHARED_CONVERSATION
    assert slack.sent == []


def test_the_author_is_never_asked_to_review_their_own_pr() -> None:
    _, slack, _, records = run(batch([pr(author_login="pat")]))
    assert records[0].refusal is EnumRequestRefusal.NO_REVIEWER
    assert slack.sent == []


def test_dry_run_sends_and_logs_nothing_and_unwired_ports_refuse() -> None:
    _, slack, ledger, records = run(batch([pr()], dry_run=True))
    assert records[0].outcome is EnumRequestOutcome.DRY_RUN
    assert slack.sent == []
    assert ledger.rows == []
    result = HandlerReviewRequest(sample_container(None, None)).handle(batch([pr()]))
    assert result.records[0].refusal is EnumRequestRefusal.SLACK_SENDER_UNAVAILABLE
    result = HandlerReviewRequest(sample_container(FakeSlack(), None)).handle(
        batch([pr()])
    )
    assert result.records[0].refusal is EnumRequestRefusal.LEDGER_UNAVAILABLE


def test_check_module_samples_all_hold() -> None:
    from omnimarket.nodes.node_review_request_effect import NodeReviewRequestEffect
    from omnimarket.nodes.node_review_request_effect.handlers.review_request_check import (
        main,
        run_samples,
    )

    assert run_samples(NodeReviewRequestEffect) == []
    assert main([]) == 0


def test_check_module_catches_a_handler_that_admits_a_known_bad_pr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_review_request_effect import NodeReviewRequestEffect
    from omnimarket.nodes.node_review_request_effect.handlers import (
        handler_review_request as handler_module,
    )
    from omnimarket.nodes.node_review_request_effect.handlers.review_request_check import (
        run_samples,
    )

    monkeypatch.setattr(handler_module, "sent_row_names", lambda *_args, **_kw: False)
    assert any("second send" in p for p in run_samples(NodeReviewRequestEffect))


def test_result_carries_every_declared_output_field() -> None:
    b = batch([pr(), pr()], dry_run=True)
    slack, ledger = FakeSlack(), FakeLedger()
    result = HandlerReviewRequest(sample_container(slack, ledger)).handle(b)
    dumped = result.model_dump()
    assert set(dumped) == {
        "correlation_id",
        "dry_run",
        "records",
        "sent_count",
        "unlogged_count",
        "refused_count",
    }
    assert dumped["correlation_id"] == b.correlation_id
    assert dumped["dry_run"] is True
    assert dumped["sent_count"] == 0
    assert dumped["unlogged_count"] == 0
    assert dumped["refused_count"] == 0
