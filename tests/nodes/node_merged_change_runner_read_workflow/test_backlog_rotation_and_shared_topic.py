# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The backlog slice rotates by least recent reading, and a shared schedule topic is not a node's own run (OMN-25484)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.model_merged_change_reading import (
    ModelMcrBuildFact,
    ModelMcrPublished,
    ModelMcrRunRecord,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.handler_backlog_slice import (
    backlog_lines,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.handler_derived_line import (
    derive_line,
    derived_outcome,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.models.model_runner_read import (
    ModelChangedPaths,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.runtime_runner_read import (
    contract_config,
    derived_evidence,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 1, tzinfo=UTC)
BOUNDARY = T0 + timedelta(days=30)
CAP = 50
TARGETS = ("omnimarket#7874", "omnimarket#8028", "omnimarket#7919")


def test_fifty_earlier_merges_without_readers_do_not_starve_the_later_ones():
    cfg = contract_config()
    cfg["backlog_slice"] = CAP
    rows = {
        f"omnibase_infra#{n}": ("not_running", T0 + timedelta(hours=n), f"Old {n}", T0)
        for n in range(1, CAP + 1)
    }
    for offset, key in enumerate(TARGETS):
        rows[key] = ("not_running", T0 + timedelta(days=10 + offset), key, T0)
    first_visit: dict[str, int] = {}
    for window in range(1, 7):
        as_of = T0 + timedelta(days=1, hours=window)
        lines = backlog_lines(
            cfg,
            Path("."),
            BOUNDARY,
            as_of,
            rows=rows,
            declared={},
            listing=lambda *_a, **_k: (),
            derive=lambda *_a, **_k: (),
        )
        assert len(lines) == CAP
        for line in lines:
            first_visit.setdefault(line.key, window)
            state, merged_at, title, _ = rows[line.key]
            rows[line.key] = (state, merged_at, title, as_of)
    assert {key: first_visit.get(key) for key in TARGETS} == dict.fromkeys(TARGETS, 2)


NODE_FILE = (
    "src/omnimarket/nodes/node_lab_rollout_scheduled_effect/handlers/handler_a.py"
)
SHARED = "onex.evt.omnimarket.schedule-run.v1"
MERGED = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
READ_AT = MERGED + timedelta(days=5)
DERIVED = contract_config()["derived_lines"]


def _rollout_reading(published: tuple[ModelMcrPublished, ...]):
    contracts = {
        "node_lab_rollout_scheduled_effect": {
            "event_bus": {
                "subscribe_topics": ["onex.intent.platform.runtime-tick.v1"],
                "publish_topics": [SHARED],
            }
        }
    }
    change = ModelChangedPaths(
        repo="omnimarket",
        number=8028,
        merge_sha="abc123",
        paths=(NODE_FILE,),
        merged_at=MERGED,
    )
    line = derive_line(
        change,
        frozenset(),
        contracts,
        frozenset(),
        nodes_dir=DERIVED["nodes_dir"],
        tick_mark=DERIVED["tick_topic_mark"],
    )
    record = ModelMcrRunRecord(
        build_facts=(
            ModelMcrBuildFact(
                repo="omnimarket", number=8028, in_build=True, source="t"
            ),
        ),
        published=published,
    )
    evidence = derived_evidence(
        record,
        [line],
        contracts,
        shared_topics=frozenset(DERIVED["shared_result_topics"]),
    )[line.key]
    reading = derived_outcome(line, read_at=READ_AT, evidence=evidence).reading
    assert reading is not None
    return reading


def test_floor_fill_schedule_event_on_the_shared_topic_does_not_read_a_rollout_as_running():
    ran = MERGED + timedelta(hours=3)
    reading = _rollout_reading(
        (
            ModelMcrPublished(
                topic=SHARED,
                last_at=ran,
                count=1,
                source="node_floor_fill_scheduled_effect",
            ),
        )
    )
    assert reading.verdict == "NOT_RUNNING"


def test_shared_topic_event_without_source_identity_is_not_a_run():
    ran = MERGED + timedelta(hours=3)
    reading = _rollout_reading((ModelMcrPublished(topic=SHARED, last_at=ran, count=1),))
    assert reading.verdict == "NOT_RUNNING"


def test_rollout_event_on_the_shared_topic_with_its_own_source_is_seen_running():
    ran = MERGED + timedelta(hours=3)
    reading = _rollout_reading(
        (
            ModelMcrPublished(
                topic=SHARED,
                last_at=ran,
                count=1,
                source="node_lab_rollout_scheduled_effect",
            ),
        )
    )
    assert (reading.verdict, reading.last_run_at) == ("SEEN_RUNNING", ran)
