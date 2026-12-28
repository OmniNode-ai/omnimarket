# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26905: a local rung ruling tick that exits 2 says on stderr which input it could not read, and why.

The unit failed with exit 2 and wrote nothing to its logs; the settings store read raised and the cause was swallowed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.nodes.node_delegation_health_compute import (
    runtime_local_rung_ruling_tick as tick,
)
from omnimarket.nodes.node_delegation_health_compute.runtime_local_rung_ruling_tick import (
    EXIT_UNREADABLE,
    run_tick,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 15, 10, 30, 0, tzinfo=UTC)


def _overlay(model: str, *, tier: str = "local") -> ModelDelegationRoutingOverlay:
    document: dict[str, Any] = {
        "schema_version": "delegation_routing_overlay.v1",
        "local_endpoints": {
            "backends": [
                {
                    "backend_id": "local-coder",
                    "provider": "local",
                    "tier": tier,
                    "endpoint_url": "http://127.0.0.1:8000/v1/chat/completions",
                    "model_name": model,
                }
            ]
        },
    }
    return ModelDelegationRoutingOverlay.model_validate(document)


def test_local_rung_ruling_unreadable_says_why_blank_ruled_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    overlay = _overlay("served-model")
    rows: list[str] = []
    code = run_tick(
        overlay=overlay,
        ruled_model=" ",
        now=NOW,
        state_dir=tmp_path,
        append=rows.append,
    )
    assert code == EXIT_UNREADABLE
    captured = capsys.readouterr()
    assert "node_delegation_health_compute" in captured.err
    assert "required_local_model" in captured.err


def test_local_rung_ruling_unreadable_says_why_no_local_endpoints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    overlay = ModelDelegationRoutingOverlay.model_validate(
        {"schema_version": "delegation_routing_overlay.v1"}
    )
    rows: list[str] = []
    code = run_tick(
        overlay=overlay,
        ruled_model="ruled-model",
        now=NOW,
        state_dir=tmp_path,
        append=rows.append,
    )
    assert code == EXIT_UNREADABLE
    captured = capsys.readouterr()
    assert "local_endpoints" in captured.err


def test_local_rung_ruling_unreadable_says_why_read_overlay_raises(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(tick, "read_overlay", _boom)
    result = tick.read_ruled_model()
    assert result == ""
    captured = capsys.readouterr()
    assert "node_delegation_health_compute" in captured.err
    assert "RuntimeError" in captured.err
    assert "boom" in captured.err
