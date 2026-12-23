# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The prove-running reader assembles a parted pass only when every part arrived (OMN-26167 AC3)."""

from __future__ import annotations

import asyncio

import pytest

from omnimarket.handlers.floor_projection import InMemorySnapshotSource
from omnimarket.models.integration_reading import ModelIntegrationReadingBatch
from omnimarket.nodes.node_prove_running_workflow.handlers.integration_projection_reader import (
    IntegrationBatchRefusedError,
    read_integration_batch,
)
from tests.nodes.node_integration_reading_publish_effect.large_batch import (
    AS_OF,
    LARGE_COUNT,
    TOPIC,
    batch,
    moment,
    publish,
    records,
)

pytestmark = pytest.mark.unit


def _read(held: list[bytes]) -> ModelIntegrationReadingBatch:
    return asyncio.run(
        read_integration_batch(
            InMemorySnapshotSource({TOPIC: held}),
            topic=TOPIC,
            projection_id="integration",
            max_age_s=3600,
            now=moment(AS_OF),
        )
    )


def test_all_parts_in_any_order_read_every_reading() -> None:
    parts = records(publish(batch(LARGE_COUNT)))

    assert len(parts) > 1
    assert len(_read(list(reversed(parts))).readings) == LARGE_COUNT


@pytest.mark.parametrize("missing", [0, -1])
def test_a_missing_part_is_reported_incomplete(missing: int) -> None:
    parts = records(publish(batch(LARGE_COUNT)))
    assert len(parts) > 1
    del parts[missing]

    with pytest.raises(IntegrationBatchRefusedError, match="incomplete"):
        _read(parts)


def test_an_incomplete_newer_pass_does_not_fall_back_to_the_older_one() -> None:
    older = records(publish(batch(3, as_of="2026-11-20T10:47:56Z")))
    newer = records(publish(batch(LARGE_COUNT)))

    with pytest.raises(IntegrationBatchRefusedError, match="incomplete"):
        _read(older + newer[:-1])
