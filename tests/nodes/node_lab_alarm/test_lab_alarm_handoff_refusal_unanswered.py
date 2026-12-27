# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The handoff-refusal-unanswered condition of node_lab_alarm (OMN-23242 AC9).

The MSG rows are the landing controller's recorded refusal notices of 2026-12-23T18:07-18:08Z, with the repository
renamed and the principal cell dropped; the ACK and CLAIM rows carry the recorded shape of those row types.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.adapters.handoff_adapters import (
    InMemoryHandoffRows,
    InMemoryOpenPrs,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_handoff_refusal_unanswered import (
    CONDITION,
    HandlerHandoffRefusalUnanswered,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_handoff_refusal_unanswered import (
    EnumHandoffRefusalOutcome,
    ModelHandoffRefusalCommand,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelHandoffRefusalUnansweredSettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_SLUG = "OmniNode-ai/omnimarket"


def _notice(number: int, stamp: str, head: str) -> str:
    return (
        f"{stamp} | MSG | from=landing-controller | id={stamp}-landing-controller | to=orchestrator-31d9-swarm "
        f"| ticket=OMN-19998 | pr=omnimarket#{number} | head={head} | gate=KEPT_OUT | handoff-lane=q-example-0430c "
        f"| kind=gate | via=bus:lab-host | omnimarket#{number} at head {head} is held at gate KEPT_OUT: kept out of "
        "landing by the goal admission: via unlisted, exclusion held"
    )


_A = _notice(2609, "2026-12-23T18:07:08Z", "aaa5f5e16ba691ff4db55f9a209412f06c838f1e")
_B = _notice(2726, "2026-12-23T18:07:31Z", "c88a0b31302233abaadd2a0a3f7ef6cb52a27f7f")
_NOTICE_AT = datetime(2026, 12, 23, 18, 7, 31, tzinfo=UTC)
_ACK_A = (
    "2026-12-23T19:00:00Z | ACK | from=orchestrator-31d9-swarm | id=2026-12-23T19:00:00Z-orchestrator-31d9-swarm "
    "| to=landing-controller | re=2026-12-23T18:07:08Z-landing-controller | ticket=OMN-19998 | read"
)
_CLAIM_A = (
    "2026-12-23T19:00:00Z | CLAIM | lane=q-fix-1900 | ticket=OMN-19998 | actor=claude:sonnet:subagent "
    "| pr=OmniNode-ai/omnimarket#2609 | fix worker"
)


def _settings(after: float = 3600) -> ModelHandoffRefusalUnansweredSettings:
    return ModelHandoffRefusalUnansweredSettings(
        controller_lane="landing-controller",
        organization="OmniNode-ai",
        unanswered_after_seconds=after,
        lookback_seconds=604800,
        page_size=200,
        max_pages=40,
        open_prs_limit=300,
        timeout_seconds=60,
    )


class _Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.rows = InMemoryHandoffRows(rows=(_A, _B))
        self.prs = InMemoryOpenPrs(open={_SLUG: {2609, 2726}})
        self.channel = InMemoryAlarmChannel()
        self.now = _NOTICE_AT + timedelta(hours=2)
        overlay = ModelDeliveryOverlay.model_validate(
            yaml.safe_load(
                (
                    _ROOT / "node_lab_alarm_deliver_effect/overlay.example.yaml"
                ).read_text(encoding="utf-8")
            )
        )
        self.delivery = HandlerLabAlarmDeliver(
            overlay=overlay,
            channel=self.channel,
            ledger=InMemoryAlarmLedger(),
            state=InMemoryDeliveryState(),
            clock=lambda: self.now,
        )

    def run(self, *, write: bool = True, after: float = 3600):
        return HandlerHandoffRefusalUnanswered(
            settings=_settings(after),
            rows=self.rows,
            prs=self.prs,
            clock=lambda: self.now,
            delivery=self.delivery,
        ).handle(ModelHandoffRefusalCommand(correlation_id="t", write=write))


def _subjects(result) -> list[str]:
    return [line.partition(": ")[0] for line in result.alarms]


def test_an_unanswered_notice_past_the_bound_alarms_naming_the_pull_request(
    tmp_path: Path,
) -> None:
    result = _Rig(tmp_path).run()
    assert result.outcome is EnumHandoffRefusalOutcome.ALARM
    assert _subjects(result) == ["omnimarket#2609", "omnimarket#2726"]
    assert "KEPT_OUT" in result.alarms[0]
    assert len(result.delivery) == 2


def test_a_notice_inside_the_bound_is_ok(tmp_path: Path) -> None:
    result = _Rig(tmp_path).run(after=86400)
    assert result.outcome is EnumHandoffRefusalOutcome.OK
    assert result.alarms == ()


@pytest.mark.parametrize("answer", [_ACK_A, _CLAIM_A], ids=["ack", "claim"])
def test_an_answer_clears_that_pull_request_while_another_still_alarms(
    tmp_path: Path, answer: str
) -> None:
    rig = _Rig(tmp_path)
    rig.run()
    rig.rows = InMemoryHandoffRows(rows=(_A, _B, answer))
    result = rig.run()
    assert _subjects(result) == ["omnimarket#2726"]
    assert any(
        d.startswith(f"cleared {CONDITION}:omnimarket#2609") for d in result.delivery
    )


def test_a_claim_older_than_the_notice_does_not_answer_it(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.rows = InMemoryHandoffRows(rows=(_A, _CLAIM_A.replace("19:00:00", "18:00:00")))
    assert _subjects(rig.run()) == ["omnimarket#2609"]


def test_a_closed_pull_request_clears_and_a_later_notice_alarms_again(
    tmp_path: Path,
) -> None:
    rig = _Rig(tmp_path)
    rig.run()
    posted = len(rig.channel.posts)
    rig.prs = InMemoryOpenPrs(open={_SLUG: {2726}})
    result = rig.run()
    assert _subjects(result) == ["omnimarket#2726"]
    assert any("omnimarket#2609" in d for d in result.delivery)
    assert len(rig.channel.posts) == posted
    rig.prs = InMemoryOpenPrs(open={_SLUG: {2609, 2726}})
    rig.run()
    assert len(rig.channel.posts) == posted + 1


def test_unreadable_rows_are_indeterminate_and_clear_nothing(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.run()
    rig.rows = InMemoryHandoffRows(unreadable="the query node gave no answer")
    result = rig.run()
    assert result.outcome is EnumHandoffRefusalOutcome.INDETERMINATE
    assert not any(d.startswith("cleared") for d in result.delivery)


def test_unreadable_open_pull_requests_are_indeterminate(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.prs = InMemoryOpenPrs(unreadable="the gateway did not answer")
    result = rig.run()
    assert result.outcome is EnumHandoffRefusalOutcome.INDETERMINATE
    assert result.alarms == ()


def test_a_probe_delivers_nothing(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    assert rig.run(write=False).delivery == ()
    assert rig.channel.posts == []


def test_the_chain_ends_on_the_failed_topic_when_it_alarms(tmp_path: Path) -> None:
    topics = load_topics()
    chain = events_for(_Rig(tmp_path).run(), topics)
    assert [t for t, _ in chain] == [
        topics["handoff_refusal_unanswered_run_started"],
        topics["handoff_refusal_unanswered_run_failed"],
    ]


def test_the_verb_is_schedulable_routed_and_declared_in_the_example_overlay() -> None:
    assert "handoff-refusal-unanswered" in SCHEDULABLE_VERBS
    overlay = ModelLabAlarmOverlay.model_validate(
        yaml.safe_load(
            (_ROOT / "node_lab_alarm/overlay.example.yaml").read_text(encoding="utf-8")
        )
    )
    assert overlay.handoff_refusal_unanswered is not None
    assert "handoff-refusal-unanswered" in (overlay.condition_schedules or {})
