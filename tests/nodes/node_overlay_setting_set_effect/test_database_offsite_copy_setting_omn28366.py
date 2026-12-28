# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The off-site database copy's record is a settable setting (OMN-28366).

Exemplar followed: test_run_receipts_setting_omn27747.py (the contract row, then the handler over the loopback store).
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_database_offsite_copy import (
    ModelOffsiteOverlay,
)
from omnimarket.nodes.node_work_ledger_copy_effect.overlay import OFFSITE_RECORD
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

DOCUMENT: dict[str, JsonValue] = {
    "bucket": "example-copy-bucket",
    "region": "us-east-1",
    "prefix": "daily",
    "storage_class": "STANDARD_IA",
    "part_bytes": 67_108_864,
}


def _request(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": OFFSITE_RECORD,
            "key": "document",
            "value": value,
            "actor": ACTOR,
        }
    )


async def test_the_first_set_creates_the_record_the_job_reads() -> None:
    handler, bus, _ = build({})
    await handler.handle(_request(DOCUMENT))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OFFSITE_RECORD)
    assert ModelOffsiteOverlay.model_validate(record["document"]).prefix == "daily"


@pytest.mark.parametrize(
    "value",
    [
        {k: v for k, v in DOCUMENT.items() if k != "bucket"},
        {**DOCUMENT, "part_bytes": 1024},
        {**DOCUMENT, "secret_access_key": "x"},
        "daily",
    ],
    ids=["no-bucket", "part-too-small", "a-login-field", "not-an-object"],
)
async def test_a_record_the_job_could_not_use_is_refused(value: JsonValue) -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []
