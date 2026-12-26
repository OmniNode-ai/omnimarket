# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The write node's allowed label set is a settable setting (OMN-27100).

The ready limit marks a draft with the label of its ``landing_priority`` record, and the write
node refuses a label outside ``pr_label.allowed_labels``, so that set must be settable.

Exemplar followed: test_comment_author_logins_setting_omn27927.py (the contract row, then the
handler over the loopback store).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY = "node_github_repo_write_effect"
KEY = "pr_label.allowed_labels"
PATH = "pr_label/allowed_labels"
MODEL = "omnimarket.nodes.node_github_repo_write_effect.overlay:ModelRepoWriteSettableOverlay"


def _record() -> dict[str, Any]:
    document = {
        "pr_label": {"allowed_labels": ["synthetic-label"]},
        "comment_author_logins": ["synthetic-person"],
    }
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def _request(value: list[str]) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": KEY, "value": value, "actor": ACTOR}
    )


def test_pr_label_allowed_labels_row_is_declared() -> None:
    rows = [
        (r["key"], r["path"], r["document_model"])
        for r in contract()["settable_settings"]
        if r["overlay_id"] == OVERLAY
    ]
    assert (KEY, PATH, MODEL) in rows


async def test_pr_label_set_adds_the_waiting_label_and_keeps_the_rest() -> None:
    handler, bus, _ = build({OVERLAY: _record()})
    await handler.handle(_request(["synthetic-label", "synthetic-waiting"]))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY)
    assert record["document"] == {
        "pr_label": {"allowed_labels": ["synthetic-label", "synthetic-waiting"]},
        "comment_author_logins": ["synthetic-person"],
    }


async def test_pr_label_set_refuses_a_label_named_twice() -> None:
    handler, bus, _ = build({OVERLAY: _record()})
    with pytest.raises(Exception, match="nothing was written"):
        await handler.handle(_request(["synthetic-label", "synthetic-label"]))
    assert bus.published == []
