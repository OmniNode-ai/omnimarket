# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The published snapshot gains an optional summary reference and is otherwise unchanged (OMN-27670 AC2)."""

from __future__ import annotations

import hashlib

import pytest

from omnimarket.models.floor_projection import ModelFloorProjectionEnvelope
from omnimarket.models.integration_reading import (
    ModelIntegrationProjection,
    ModelIntegrationPublishCommand,
    ModelIntegrationReadingBatch,
)
from omnimarket.nodes.node_integration_projection_compute.handlers import (
    HandlerIntegrationBatchRender,
    HandlerIntegrationProjection,
)
from omnimarket.nodes.node_integration_reading_publish_effect.handlers.integration_reading_publish_pass import (
    IntegrationReadingPublishPass,
)
from tests.nodes.node_integration_projection_compute.test_integration_projection import (
    BATCH,
)

pytestmark = pytest.mark.unit

# The envelope of BATCH as published before the summary reference existed, measured at 3cc17cf1766c.
_OLD_LENGTH = 3890
_OLD_SHA256 = "f879088ae98821f6d899dafb9c5412750c781071f9ccee6259acddfcdf14a5b0"


class _Kept:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def publish(self, envelope: ModelFloorProjectionEnvelope) -> None:
        self.sent.append(envelope.model_dump_json())


def _projection() -> ModelIntegrationProjection:
    return HandlerIntegrationProjection().handle(
        ModelIntegrationReadingBatch.model_validate(BATCH)
    )


async def _publish(projection: ModelIntegrationProjection) -> str:
    kept = _Kept()
    await IntegrationReadingPublishPass(publisher=kept, producer="pin").handle(
        ModelIntegrationPublishCommand(
            projection_id="integration", projection=projection
        )
    )
    return kept.sent[0]


@pytest.mark.asyncio
async def test_a_snapshot_with_no_summary_is_byte_identical_to_the_old_one() -> None:
    sent = await _publish(_projection())
    assert len(sent) == _OLD_LENGTH
    assert hashlib.sha256(sent.encode()).hexdigest() == _OLD_SHA256


@pytest.mark.asyncio
async def test_a_summary_reference_travels_in_the_published_snapshot() -> None:
    projection = _projection().model_copy(update={"summary_ref": "summary:abc"})
    payload = ModelFloorProjectionEnvelope.model_validate_json(
        await _publish(projection)
    ).payload
    assert payload["summary_ref"] == "summary:abc"
    assert (
        ModelIntegrationProjection.model_validate(payload).summary_ref == "summary:abc"
    )


def test_the_published_batch_renders_every_reading_it_was_built_from() -> None:
    batch = ModelIntegrationReadingBatch.model_validate(BATCH)
    render = HandlerIntegrationBatchRender().handle(batch)
    assert len(render.lines) == len(batch.readings)
