# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation check transition handlers keep their state under the declared state root (OMN-24939).

The overlay's registry root is a read-only mount in the runtime container (``/app``); the dev-build history and the
seen record are relative ``.onex_state/...`` values that must land under ``ONEX_STATE_ROOT``, not under that mount.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_delegation_check_transition_effect.adapters.ports import (
    open_ports,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers.handler_dev_build_record import (
    HandlerDevBuildRecord,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRebuildCompletedObserved,
    ModelRegressionSettings,
)
from omnimarket.nodes.node_delegation_check_transition_effect.overlay import (
    OVERLAY_FILE_ENV,
)

pytestmark = pytest.mark.unit

NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_delegation_check_transition_effect"
)
NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


@pytest.fixture
def read_only_root(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path / "app"
    root.mkdir()
    root.chmod(0o555)
    yield root
    root.chmod(0o755)


def test_dev_build_record_writes_under_state_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, read_only_root: Path
) -> None:
    state_root = tmp_path / "state"
    state_root.mkdir()
    document = yaml.safe_load((NODE / "overlay.example.yaml").read_text("utf-8"))
    document["registry_root"] = str(read_only_root)
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(overlay))
    monkeypatch.setenv("ONEX_STATE_ROOT", str(state_root))
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    request = ModelRebuildCompletedObserved(
        git_sha="b" * 40, completed_at=NOW, runtime_lane="dev"
    )
    assert HandlerDevBuildRecord().handle(request).recorded is True
    kept = state_root / "delegation-check-regression" / "dev-builds.jsonl"
    assert "b" * 40 in kept.read_text("utf-8")
    assert not (read_only_root / ".onex_state").exists()


def test_scan_seen_record_lives_under_state_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, read_only_root: Path
) -> None:
    ledger = tmp_path / "ledger.md"
    ledger.write_text("", encoding="utf-8")
    monkeypatch.setenv("EXAMPLE_LEDGER_FILE", str(ledger))
    settings = ModelRegressionSettings.model_validate(
        yaml.safe_load((NODE / "overlay.example.yaml").read_text("utf-8"))
    )
    state_root = tmp_path / "state"
    state_root.mkdir()
    with open_ports(
        settings,
        now=NOW,
        registry_root=read_only_root,
        state_root=state_root,
        bus="inmemory",
        replay=False,
    ) as ports:
        seen_file = state_root / "delegation-check-regression" / "seen.json"
        # the store resolves its file under the state root, never under the registry root
        assert getattr(ports.seen, "_path", None) == seen_file
