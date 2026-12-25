# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merged-change reading's schedule hosts are a settable whole-document setting (OMN-27926).

Exemplar followed: test_host_reading_hosts_setting_omn27791.py (the contract row, then the handler over the loopback store).
The host name below is synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.nodes.node_merged_change_reading_effect.overlay import (
    NODE_NAME,
    ModelMcrScheduleOverlay,
    load_overlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

KEY = "schedule_hosts"
MODEL = f"omnimarket.nodes.node_merged_change_reading_effect.overlay:{ModelMcrScheduleOverlay.__name__}"


def _document() -> dict[str, JsonValue]:
    return {
        "schedule_hosts": [
            {
                "name": "synthetic-schedule-host",
                "venv": "synthetic-clone/.venv",
                "environment": {"SYNTHETIC_SSH_TARGET": "user@synthetic-host.invalid"},
            }
        ]
    }


def _request(key: str = KEY) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE_NAME, "key": key, "value": _document(), "actor": ACTOR}
    )


def test_schedule_hosts_row_is_declared_as_a_whole_document() -> None:
    rows = [
        row for row in contract()["settable_settings"] if row["overlay_id"] == NODE_NAME
    ]
    assert [(r["key"], r["document_model"]) for r in rows] == [(KEY, MODEL)]
    assert rows[0]["whole_document"] is True
    assert rows[0]["first_document"] == {}
    assert rows[0]["loader_asserted"] is False


async def test_schedule_hosts_set_is_admitted_and_the_stored_document_loads(
    tmp_path: Path,
) -> None:
    handler, bus, _ = build({})
    await handler.handle(_request())
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == NODE_NAME)
    root = tmp_path / "roots"
    (root / NODE_NAME).mkdir(parents=True)
    (root / NODE_NAME / "overlay.yaml").write_text(
        yaml.safe_dump(record["document"]), encoding="utf-8"
    )
    loaded = load_overlay({"ONEX_SKILL_OVERLAY_ROOTS": str(root)})
    host = loaded.host("synthetic-schedule-host")
    assert host is not None
    assert host.venv == "synthetic-clone/.venv"


async def test_an_undeclared_key_of_the_overlay_stays_refused() -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(_request(key="publish"))
    assert bus.published == []
