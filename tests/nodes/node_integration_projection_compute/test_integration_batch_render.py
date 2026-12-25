# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The mechanical batch render is lossless for the fields it names (OMN-27670 AC1)."""

from __future__ import annotations

import random
from collections import Counter
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from omnimarket.models.integration_reading import (
    EnumIntegrationGapClass,
    EnumIntegrationState,
    ModelIntegrationReading,
    ModelIntegrationReadingBatch,
)
from omnimarket.nodes.node_integration_projection_compute.handlers import (
    HandlerIntegrationBatchRender,
    HandlerIntegrationProjection,
)

pytestmark = pytest.mark.unit

_START = datetime(2026, 11, 1, tzinfo=UTC)
_OPEN_CLASSES = tuple(
    c
    for c in EnumIntegrationGapClass
    if c not in (EnumIntegrationGapClass.NONE, EnumIntegrationGapClass.NEEDS_READING)
)


def _reading(
    rng: random.Random, repository: str, number: int
) -> ModelIntegrationReading:
    state = rng.choice(list(EnumIntegrationState))
    fields: dict[str, Any] = {"gap_class": EnumIntegrationGapClass.NONE}
    if state is EnumIntegrationState.RUNNING:
        fields.update(running_path="node_x_effect", running_line="tick read 3 rows")
    elif state is EnumIntegrationState.UNPROVEN:
        fields.update(gap_class=EnumIntegrationGapClass.NEEDS_READING, step="read it")
    elif state not in (EnumIntegrationState.CI_ONLY, EnumIntegrationState.LIBRARY):
        fields.update(gap_class=rng.choice(_OPEN_CLASSES), gap="a gap", step="a step")
    zone = timezone(timedelta(hours=rng.choice((-5, 0, 2))))
    read_at = (
        _START
        + timedelta(seconds=rng.randrange(10**6), microseconds=rng.randrange(10**6))
    ).astimezone(zone)
    return ModelIntegrationReading(
        repository=repository,
        number=number,
        title="a change",
        merged_at=_START,
        target="the dev runtime",
        state=state,
        read_at=read_at,
        origin="integration-pass:test",
        **fields,
    )


def _batch(rng: random.Random) -> ModelIntegrationReadingBatch:
    readings = [
        _reading(rng, rng.choice(("omnimarket", "omnibase_core")), rng.randrange(1, 6))
        for _ in range(rng.randrange(1, 9))
    ]
    # One number in two repositories, and one reading repeated whole.
    readings += [_reading(rng, "omnimarket", 7), _reading(rng, "omnibase_core", 7)]
    readings.append(rng.choice(readings))
    rng.shuffle(readings)
    return ModelIntegrationReadingBatch(
        as_of=_START, origin="integration-pass:test", readings=tuple(readings)
    )


def _fields(reading: ModelIntegrationReading) -> tuple[str, int, str, str, datetime]:
    return (
        reading.repository,
        reading.number,
        reading.state.value,
        reading.gap_class.value,
        reading.read_at,
    )


def _recover(line: str) -> tuple[str, int, str, str, datetime]:
    cells = dict(cell.split("=", 1) for cell in line.split(" "))
    assert set(cells) == {"repository", "number", "state", "gap_class", "read_at"}
    return (
        cells["repository"],
        int(cells["number"]),
        cells["state"],
        cells["gap_class"],
        datetime.fromisoformat(cells["read_at"]),
    )


def test_a_batch_of_eight_renders_eight_lines() -> None:
    rng = random.Random(8)
    readings = tuple(_reading(rng, "omnimarket", n) for n in range(1, 9))
    batch = ModelIntegrationReadingBatch(
        as_of=_START, origin="integration-pass:test", readings=readings
    )
    render = HandlerIntegrationBatchRender().handle(batch)
    assert len(render.lines) == 8
    assert render.text.count("\n") == 7
    assert [_recover(line) for line in render.lines] == [_fields(r) for r in readings]


def test_a_thousand_generated_batches_lose_nothing() -> None:
    rng = random.Random(27670)
    for _ in range(1000):
        batch = _batch(rng)
        render = HandlerIntegrationBatchRender().handle(batch)
        wanted = Counter(_fields(r) for r in batch.readings)
        assert max(wanted.values()) > 1
        assert {("omnimarket", 7), ("omnibase_core", 7)} <= {k[:2] for k in wanted}

        # This assertion covers the raw render: every reading keeps its line.
        assert Counter(_recover(line) for line in render.lines) == wanted

        # This one covers the newest-reading projection: one row per repository#number.
        rows = HandlerIntegrationProjection().handle(batch).rows
        assert set(rows) == {r.key for r in batch.readings}
        for key, row in rows.items():
            assert row.read_at == max(r.read_at for r in batch.readings if r.key == key)
