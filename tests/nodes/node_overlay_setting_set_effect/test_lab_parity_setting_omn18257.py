# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The write node's lab_parity key is a settable setting (OMN-18257).

The write node adds the manifest statements only when its overlay names the manifest path. That path is operational, so it
is set in the settings store; with no declared row the set is refused and nothing is ever added.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.setting_paths import refresh_document
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_github_repo_write_effect.overlay import (
    ModelRepoWriteOverlay,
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
KEY = "lab_parity"
MODEL = "omnimarket.nodes.node_github_repo_write_effect.overlay:ModelRepoWriteSettableOverlay"
VALUE = {"manifest_path": "example/parity-manifest.yaml"}
DOCUMENT: dict[str, Any] = {
    "pr_label": {"allowed_labels": ["synthetic-label"]},
    "comment_author_logins": ["synthetic-person"],
}


def _record() -> dict[str, Any]:
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY,
        digest=document_digest(DOCUMENT),
        document=DOCUMENT,
        source_ref=f"{OVERLAY}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def test_lab_parity_row_is_declared() -> None:
    rows = [
        (r["key"], r["path"], r["document_model"])
        for r in contract()["settable_settings"]
        if r["overlay_id"] == OVERLAY
    ]
    assert (KEY, KEY, MODEL) in rows


async def test_lab_parity_set_keeps_every_other_key_and_loads() -> None:
    handler, bus, _ = build({OVERLAY: _record()})
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {"overlay_id": OVERLAY, "key": KEY, "value": VALUE, "actor": ACTOR}
        )
    )
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY)
    assert record["document"] == {**DOCUMENT, KEY: VALUE}
    loaded = ModelRepoWriteOverlay.model_validate(record["document"])
    assert loaded.lab_parity is not None
    assert loaded.lab_parity.manifest_path == VALUE["manifest_path"]


def test_lab_parity_survives_a_loader_refresh_from_a_file_without_it() -> None:
    refreshed = refresh_document(DOCUMENT, {**DOCUMENT, KEY: VALUE}, (KEY,))
    assert refreshed.document[KEY] == VALUE
