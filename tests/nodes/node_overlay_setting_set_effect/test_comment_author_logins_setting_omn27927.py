# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The write node's comment_author_logins list is a settable setting (OMN-27927).

Exemplar followed: test_mcr_schedule_hosts_setting_omn27926.py (the contract row, then the handler over the loopback store).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
)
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
KEY = "comment_author_logins"
MODEL = "omnimarket.nodes.node_github_repo_write_effect.overlay:ModelRepoWriteOverlay"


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


def _request() -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": OVERLAY,
            "key": KEY,
            "value": ["synthetic-person", "synthetic-writer-app"],
            "actor": ACTOR,
        }
    )


def test_comment_author_logins_row_is_declared() -> None:
    rows = [
        (r["key"], r["path"], r["document_model"])
        for r in contract()["settable_settings"]
        if r["overlay_id"] == OVERLAY
    ]
    assert (KEY, KEY, MODEL) in rows


async def test_comment_author_logins_set_is_admitted() -> None:
    handler, bus, _ = build({OVERLAY: _record()})
    try:
        await handler.handle(_request())
    except SettingNotDeclaredError as exc:  # pragma: no cover - red at the base
        pytest.fail(f"comment_author_logins not declared: {exc}")
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY)
    assert record["document"]["comment_author_logins"] == [
        "synthetic-person",
        "synthetic-writer-app",
    ]
