# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A derived line of a node that is not dormant reads run evidence, never an unread cause (OMN-25484)."""

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.model_merged_change_reading import ModelMcrPublished
from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.handler_derived_line import (
    derive_line,
    derived_outcome,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.models.model_runner_read import (
    ModelChangedPaths,
    ModelDerivedRunEvidence,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.runtime_runner_read import (
    contract_config,
)

pytestmark = pytest.mark.unit

MERGED = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
READ_AT = MERGED + timedelta(days=5)
TOPIC = "onex.evt.omnimarket.node-a-done.v1"
NODE_FILE = "src/omnimarket/nodes/node_a/handlers/handler_a.py"
DERIVED = contract_config()["derived_lines"]


def _line(dormant: bool = False, smoke: bool = False):
    contract: dict = {
        "event_bus": {"subscribe_topics": ["onex.cmd.omnimarket.node-a-start.v1"]}
    }
    if smoke:
        contract["smoke_request"] = {"topic": "onex.cmd.omnimarket.node-a-start.v1"}
    change = ModelChangedPaths(
        repo="omnimarket",
        number=5,
        merge_sha="abc123",
        paths=(NODE_FILE,),
        merged_at=MERGED,
    )
    return derive_line(
        change,
        frozenset(),
        {"node_a": contract},
        frozenset({"node_a"}) if dormant else frozenset(),
        nodes_dir=DERIVED["nodes_dir"],
        tick_mark=DERIVED["tick_topic_mark"],
    )


def _evidence(
    *,
    ran_at: datetime | None,
    in_build: bool | None = True,
    topics: tuple[str, ...] = (TOPIC,),
    unread: bool = False,
) -> ModelDerivedRunEvidence:
    published = (
        (ModelMcrPublished(topic=TOPIC, last_at=ran_at, count=3),) if ran_at else ()
    )
    return ModelDerivedRunEvidence(
        build_holds_merge=in_build,
        result_topics=topics,
        published=published,
        published_unread=unread,
    )


def test_node_that_ran_after_the_merge_in_a_build_holding_it_is_seen_running():
    ran = MERGED + timedelta(hours=3)
    outcome = derived_outcome(_line(), read_at=READ_AT, evidence=_evidence(ran_at=ran))
    assert outcome.unread_cause == ""
    reading = outcome.reading
    assert reading is not None
    assert reading.verdict == "SEEN_RUNNING"
    assert reading.last_run_at == ran
    assert reading.last_result == TOPIC
    assert reading.kind == "topic"


def test_node_that_last_ran_before_the_merge_is_not_running_with_its_last_run():
    ran = MERGED - timedelta(hours=3)
    outcome = derived_outcome(_line(), read_at=READ_AT, evidence=_evidence(ran_at=ran))
    assert outcome.unread_cause == ""
    reading = outcome.reading
    assert reading is not None
    assert (reading.verdict, reading.missing_step) == (
        "NOT_RUNNING",
        "no_run_since_build",
    )
    assert reading.last_run_at == ran


def test_build_without_the_merge_is_not_running_before_any_run_is_read():
    ran = MERGED + timedelta(hours=3)
    evidence = _evidence(ran_at=ran, in_build=False)
    reading = derived_outcome(_line(), read_at=READ_AT, evidence=evidence).reading
    assert reading is not None
    assert (reading.verdict, reading.missing_step) == ("NOT_RUNNING", "not_in_build")


def test_node_with_no_result_topic_names_the_missing_step():
    evidence = _evidence(ran_at=None, topics=())
    reading = derived_outcome(_line(), read_at=READ_AT, evidence=evidence).reading
    assert reading is not None
    assert (reading.verdict, reading.missing_step) == (
        "NOT_RUNNING",
        "no_result_declared",
    )


def test_no_evidence_or_unreadable_log_is_an_unread_reading_never_an_unread_cause():
    for evidence in (None, _evidence(ran_at=None, unread=True)):
        outcome = derived_outcome(_line(), read_at=READ_AT, evidence=evidence)
        assert outcome.unread_cause == ""
        assert outcome.reading is not None
        assert outcome.reading.verdict == "UNREAD"


def test_dormant_node_with_a_smoke_request_reads_through_the_same_path():
    ran = MERGED + timedelta(hours=3)
    line = _line(dormant=True, smoke=True)
    reading = derived_outcome(
        line, read_at=READ_AT, evidence=_evidence(ran_at=ran)
    ).reading
    assert reading is not None
    assert reading.verdict == "SEEN_RUNNING"


def test_dormant_node_without_a_smoke_request_still_needs_a_trigger():
    ran = MERGED + timedelta(hours=3)
    line = _line(dormant=True)
    outcome = derived_outcome(line, read_at=READ_AT, evidence=_evidence(ran_at=ran))
    assert outcome.reading is not None
    assert (outcome.reading.verdict, outcome.reading.missing_step) == (
        "NOT_RUNNING",
        "needs_trigger",
    )


def test_derived_evidence_joins_the_run_record_to_the_contract_topics():
    from omnimarket.models.model_merged_change_reading import (
        ModelMcrBuildFact,
        ModelMcrRunRecord,
    )
    from omnimarket.nodes.node_merged_change_runner_read_workflow.runtime_runner_read import (
        derived_evidence,
    )

    line = _line()
    contracts = {"node_a": {"event_bus": {"publish_topics": [TOPIC]}}}
    ran = MERGED + timedelta(hours=1)
    record = ModelMcrRunRecord(
        build_facts=(
            ModelMcrBuildFact(repo="omnimarket", number=5, in_build=True, source="t"),
        ),
        published=(ModelMcrPublished(topic=TOPIC, last_at=ran, count=1),),
    )
    evidence = derived_evidence(record, [line], contracts)[line.key]
    assert evidence.build_holds_merge is True
    assert evidence.result_topics == (TOPIC,)
    reading = derived_outcome(line, read_at=READ_AT, evidence=evidence).reading
    assert reading is not None
    assert (reading.verdict, reading.last_run_at) == ("SEEN_RUNNING", ran)
    assert derived_evidence(None, [line], contracts) == {}
    unread = ModelMcrRunRecord(build_unread=("omnimarket",))
    assert (
        derived_evidence(unread, [line], contracts)[line.key].build_holds_merge is None
    )


def test_integration_pass_states_not_running_count_by_layer_with_the_window():
    from omnimarket.models.integration_reading import (
        EnumIntegrationGapClass,
        EnumIntegrationState,
        ModelIntegrationReading,
    )
    from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.handler_runner_reading_integration import (
        not_running_by_layer_line,
    )

    def reading(number: int, state: EnumIntegrationState, target: str):
        return ModelIntegrationReading(
            repository="omnimarket",
            number=number,
            title="t",
            merged_at=MERGED,
            target=target,
            read_at=READ_AT,
            origin="test",
            state=state,
            gap_class=EnumIntegrationGapClass.NEEDS_READER
            if state == EnumIntegrationState.NOT_RUNNING
            else EnumIntegrationGapClass.NONE,
            gap="needs_trigger: t" if state == EnumIntegrationState.NOT_RUNNING else "",
            step="send a request" if state == EnumIntegrationState.NOT_RUNNING else "",
            running_path="p" if state == EnumIntegrationState.RUNNING else "",
            running_line="l" if state == EnumIntegrationState.RUNNING else "",
        )

    readings = (
        reading(1, EnumIntegrationState.NOT_RUNNING, "the dev runtime"),
        reading(2, EnumIntegrationState.NOT_RUNNING, "the dev runtime"),
        reading(3, EnumIntegrationState.NOT_RUNNING, "u.service on host-a"),
        reading(4, EnumIntegrationState.RUNNING, "the dev runtime"),
    )
    line = not_running_by_layer_line(readings, window_from=MERGED, as_of=READ_AT)
    assert line == (
        "NOT RUNNING 3 by layer: the dev runtime=2, u.service on host-a=1"
        f" (window {MERGED.isoformat()} to {READ_AT.isoformat()})"
    )
    full = not_running_by_layer_line(readings[3:], window_from=None, as_of=READ_AT)
    assert full == f"NOT RUNNING 0 by layer: none (full read at {READ_AT.isoformat()})"
