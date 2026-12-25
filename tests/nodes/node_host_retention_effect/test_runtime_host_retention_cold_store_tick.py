# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cold store tick runs the cold_store class alone and prints per source the count and bytes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_retention_effect import (
    runtime_host_retention_cold_store_tick as tick,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    NOW,
    make_ports,
    overlay_file,
)
from tests.nodes.node_host_retention_effect.test_host_retention_cold_store import (
    cold_fields,
    write,
)

pytestmark = pytest.mark.unit


def test_an_unset_target_prints_the_would_move_count_and_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "state"
    old = write(source / "a", b"x" * 64, days=40)
    monkeypatch.setenv(
        "ONEX_HOST_RETENTION_OVERLAY",
        overlay_file(tmp_path, **cold_fields(source, None)),
    )
    handler = HandlerHostRetention(now=lambda: NOW, ports=make_ports())
    code = tick.main(
        ["--host", "pool-a", "--state-dir", str(tmp_path / "state-dir")], handler
    )
    assert code == 0
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["classes"] == ["cold_store"]
    assert line["per_class"][0]["sources"]["cold-store:hooks"] == {
        "would_move_count": 1,
        "would_move_bytes": 64,
        "moved_count": 0,
        "kept_count": 0,
    }
    assert old.exists()
