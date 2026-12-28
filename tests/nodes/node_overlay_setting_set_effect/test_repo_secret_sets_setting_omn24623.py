# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The write node's repository secret list is a settable setting (OMN-24623).

An entry names a repository, a secret name and a store reference. No value of any secret is
set or read here; every name is synthetic.

Exemplar followed: test_pr_label_allowed_setting_omn27100.py (the contract row, then the
handler over the loopback store).
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_github_repo_write_effect.overlay import ModelRepoWriteOverlay
from omnimarket.nodes.node_github_repo_write_effect.services.org_secret import (
    repo_secret_plan,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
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
from tests.unit.nodes.node_projection_overlay_store.support import Loopback

pytestmark = pytest.mark.unit

OVERLAY = "node_github_repo_write_effect"
KEY = "repo_secret_sets"
MODEL = "omnimarket.nodes.node_github_repo_write_effect.overlay:ModelRepoWriteSettableOverlay"
REPOSITORY = "example-org/example-repo"
NAME = "EXAMPLE_REPO_SECRET"
ENTRY: dict[str, JsonValue] = {
    "repository": REPOSITORY,
    "name": NAME,
    "secret_ref": "example/repo-secret",
}
OTHER_KEYS: dict[str, JsonValue] = {
    "pr_label": {"allowed_labels": ["synthetic-label"]},
}


def _record() -> dict[str, Any]:
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY,
        digest=document_digest(OTHER_KEYS),
        document=OTHER_KEYS,
        source_ref=f"{OVERLAY}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def _request(**fields: Any) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": KEY, "actor": ACTOR, **fields}
    )


async def _read_back(loop: Loopback) -> ModelRepoWriteOverlay:
    """The stored document, loaded as the write node loads it."""
    record = await loop.read_current(OVERLAY)
    assert record is not None
    return ModelRepoWriteOverlay.model_validate(record["document"])


def test_repo_secret_sets_row_is_declared() -> None:
    rows = [
        (r["key"], r["path"], r["document_model"])
        for r in contract()["settable_settings"]
        if r["overlay_id"] == OVERLAY
    ]
    assert (KEY, KEY, MODEL) in rows


async def test_one_entry_is_set_read_back_and_removed() -> None:
    handler, _bus, loop = build({OVERLAY: _record()})

    await handler.handle(_request(value={"entries": [ENTRY]}))
    stored = await _read_back(loop)
    plan = repo_secret_plan(stored, REPOSITORY, NAME)
    assert plan is not None
    assert plan.entry.model_dump() == ENTRY
    assert stored.pr_label.allowed_labels == ("synthetic-label",)

    await handler.handle(_request(remove=True))
    removed = await _read_back(loop)
    assert removed.repo_secret_sets is None
    assert repo_secret_plan(removed, REPOSITORY, NAME) is None
    assert removed.pr_label.allowed_labels == ("synthetic-label",)


@pytest.mark.parametrize(
    ("repository", "name"),
    [("example-org/unlisted-repo", NAME), (REPOSITORY, "UNLISTED_SECRET")],
)
async def test_an_unlisted_repository_or_name_is_still_refused(
    repository: str, name: str
) -> None:
    handler, _bus, loop = build({OVERLAY: _record()})
    await handler.handle(_request(value={"entries": [ENTRY]}))
    assert repo_secret_plan(await _read_back(loop), repository, name) is None


@pytest.mark.parametrize(
    "value",
    [
        {"entries": []},
        {"entries": [ENTRY, ENTRY]},
        {"entries": [{**ENTRY, "repository": "no-owner"}]},
        {"entries": [{**ENTRY, "name": "not a name"}]},
        {"entries": [{**ENTRY, "value": "synthetic"}]},
    ],
)
async def test_an_entry_the_typed_document_refuses_writes_nothing(
    value: dict[str, JsonValue],
) -> None:
    handler, bus, _loop = build({OVERLAY: _record()})
    with pytest.raises(SettingValueInvalidError, match="nothing was written"):
        await handler.handle(_request(value=value))
    assert bus.published == []
