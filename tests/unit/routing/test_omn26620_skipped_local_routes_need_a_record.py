# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run reads the routing overlay for failed local models only when a test was recorded (OMN-26620).

skipped_local_model_routes (AC97) re-read and re-parsed the bifrost overlay on
every unpinned dispatch, though a local model can only have failed its last
test when a test record exists. On omnimarket#7450 that extra read pushed
test_two_concurrent_shutdowns_keep_their_own_step_counters past its 1 s run
budget under CI coverage (Tests Split 7/20, twice; 2 of 3 local runs with
coverage), so its runs ended as a timeout instead of a shutdown.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from omnimarket.handlers.routing import local_byok_route

pytestmark = pytest.mark.unit


def test_no_test_record_reads_no_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "local_model_tests.json"
    monkeypatch.setattr(local_byok_route, "local_model_tests_path", lambda: missing)

    def overlay_read() -> object:
        raise AssertionError("the overlay was read with no local model test recorded")

    monkeypatch.setattr(local_byok_route, "load_bifrost_backends", overlay_read)
    assert local_byok_route.skipped_local_model_routes("research") == ()


def test_a_recorded_failure_still_leaves_its_route_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "local_model_tests.json"
    record.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(local_byok_route, "local_model_tests_path", lambda: record)
    failed = SimpleNamespace(endpoint_ref="http://127.0.0.1:1/v1", model_id="failed")
    passed = SimpleNamespace(endpoint_ref="http://127.0.0.1:1/v1", model_id="passed")
    monkeypatch.setattr(
        local_byok_route, "_declared_local_model_routes", lambda _: (failed, passed)
    )
    monkeypatch.setattr(
        local_byok_route,
        "local_model_test_failed",
        lambda _endpoint, model_id: model_id == "failed",
    )
    assert local_byok_route.skipped_local_model_routes("research") == (failed,)
