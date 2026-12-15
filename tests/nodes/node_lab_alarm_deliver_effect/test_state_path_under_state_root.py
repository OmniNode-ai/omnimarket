# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A relative state path in the delivery overlay lands under the declared state root, never the working directory (OMN-24939).

The runtime container's working directory is a read-only root, so ``.onex_state/...`` resolved against it fails with
``PermissionError``. The relative value is an overlay example written for a scheduled run; the runtime declares
``ONEX_STATE_ROOT``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm_deliver_effect import runtime_lab_alarm_deliver
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)


@pytest.fixture
def read_only_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    cwd = tmp_path / "ro-cwd"
    cwd.mkdir()
    cwd.chmod(0o555)
    monkeypatch.chdir(cwd)
    yield cwd
    cwd.chmod(0o755)


def _overlay(**over: object) -> ModelDeliveryOverlay:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    raw["ledger"] = {**raw["ledger"], "dedupe_reader": ""}
    raw.update(over)
    return ModelDeliveryOverlay.model_validate(raw)


def test_relative_state_path_saves_under_state_root(
    read_only_cwd: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "state-root"
    root.mkdir()
    monkeypatch.setenv("ONEX_STATE_ROOT", str(root))
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    overlay = _overlay(backend="runtime")
    assert overlay.state_path.startswith(".onex_state")
    handler = runtime_lab_alarm_deliver._runtime(overlay, lambda: datetime.now(UTC))
    handler._state.save({"k": 1})
    assert (root / "lab-alarm" / "delivery-state.json").is_file()
    assert not (read_only_cwd / ".onex_state").exists()


def test_post_policy_state_path_saves_under_state_root(
    read_only_cwd: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "state-root"
    root.mkdir()
    monkeypatch.setenv("ONEX_STATE_ROOT", str(root))
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    overlay = _overlay(backend="runtime")
    channel = runtime_lab_alarm_deliver._gated(
        runtime_lab_alarm_deliver.InMemoryAlarmChannel(),
        overlay,
        lambda: datetime.now(UTC),
    )
    cast(Any, channel)._state.save({"open": {}})
    assert (root / "lab-alarm" / "post-policy-state.json").is_file()


def test_absolute_state_path_is_unchanged(
    read_only_cwd: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_STATE_ROOT", str(tmp_path / "unused-root"))
    target = tmp_path / "abs" / "delivery-state.json"
    handler = runtime_lab_alarm_deliver._runtime(
        _overlay(backend="runtime", state_path=str(target)),
        lambda: datetime.now(UTC),
    )
    handler._state.save({"k": 1})
    assert target.is_file()
    assert os.environ["ONEX_STATE_ROOT"]
