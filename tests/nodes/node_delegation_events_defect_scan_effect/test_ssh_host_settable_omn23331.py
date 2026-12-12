# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The defect scan's events source host is a declared, settable store setting (OMN-23331).

Exemplar followed: tests/nodes/node_stability_lane_refresh_effect/test_stability_lane_refresh_overlay_store.py (the set
contract's row, validated through its own document model).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_delegation_events_defect_scan_effect.overlay import (
    NODE_NAME,
)
from tests.nodes.node_delegation_events_defect_scan_effect.defect_scan_run_support import (
    OVERLAY_FILE,
)

pytestmark = pytest.mark.unit

SET_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)


def _rows() -> list[dict[str, Any]]:
    return [
        r
        for r in yaml.safe_load(SET_CONTRACT.read_text())["settable_settings"]
        if r["overlay_id"] == NODE_NAME
    ]


def test_settable_settings_declares_defect_scan_events_source_ssh_host() -> None:
    whole, row = _rows()
    # The store holds no record of the scan's overlay until the whole document is set once (the overlay has required keys).
    assert whole["key"] == "scan"
    assert whole["whole_document"] is True
    assert whole["first_document"] == {}
    assert whole["document_model"] == row["document_model"]
    assert row["key"] == "events_source.ssh_host"
    assert row["path"] == "events_source/ssh_host"
    assert row["loader_asserted"] is False
    module, _, name = row["document_model"].partition(":")
    model = getattr(__import__(module, fromlist=[name]), name)
    document = yaml.safe_load(OVERLAY_FILE.read_text(encoding="utf-8"))
    document["events_source"]["ssh_host"] = "ops@example.invalid"
    model.model_validate(document)
    document["events_source"]["undeclared_key"] = "x"
    with pytest.raises(ValidationError):
        model.model_validate(document)
