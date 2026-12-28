# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live P0 read passes the settings store's inputs to the milestone node (OMN-28077).

A process that names its store by ``ONEX_SETTINGS_STORE_*`` inputs alone (a cluster job) must read ``p0_items`` and
``p0_checks`` from that store, not from the overlay file it carries to bootstrap the milestone.
"""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store import store_wiring
from omnimarket.handlers.overlay_store.store_backend_registry import (
    ModelStoreBackendSpec,
)
from omnimarket.nodes.node_owner_summary_effect.handlers.handler_owner_summary import (
    read_live_p0,
)
from omnimarket.nodes.node_standup_milestone_effect import runtime_standup_milestone

pytestmark = pytest.mark.unit

ADDRESS = "ONEX_SETTINGS_STORE_ADDRESS"
CREDENTIAL = "ONEX_SETTINGS_STORE_PASSWORD"

OVERLAY_FILE = """overlay_version: 1
name: Store inputs
milestone_key: store-inputs
blocking_work_kind: linear_issue_roots
blocking_work_ref: OMN-1
date_source: ledger_ruling
p0_items:
- {"id": "from-file", "name": "Listed in the file", "keywords": ["file"], "not_built": "no check"}
steps:
- {"id": "up", "name": "Up", "checks": [{"id": "board", "kind": "board_probe", "probe": "b", "covers": "a board", "plain_fail": "no board"}]}
"""


class _Store:
    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if overlay_id != "standup_milestone":
            return None
        return {
            "document": {
                "p0_items": [
                    {
                        "id": "from-store",
                        "name": "Listed in the store",
                        "keywords": ["store"],
                        "check_ids": ["probe"],
                    }
                ],
                "p0_checks": [
                    {
                        "id": "probe",
                        "kind": "board_probe",
                        "probe": "a-probe",
                        "covers": "a probe",
                    }
                ],
            }
        }


class _Backend:
    spec = ModelStoreBackendSpec(
        kind="store_recorded", inputs=(ADDRESS,), secrets=(CREDENTIAL,)
    )

    def build(self, inputs: Mapping[str, str], secrets: Mapping[str, str]) -> _Store:
        assert inputs == {ADDRESS: "store.test"}
        assert secrets == {CREDENTIAL: "placeholder"}
        return _Store()


@pytest.fixture
def job_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The environment of a job that names its store by inputs and carries the milestone file."""
    directory = tmp_path / "standup_milestone"
    directory.mkdir()
    (directory / "overlay.yaml").write_text(OVERLAY_FILE, encoding="utf-8")
    monkeypatch.delenv("ONEX_STANDUP_MILESTONE_OVERLAY", raising=False)
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    monkeypatch.setenv("ONEX_SETTINGS_STORE_KIND", "store_recorded")
    monkeypatch.setenv(ADDRESS, "store.test")
    monkeypatch.setenv(CREDENTIAL, "placeholder")
    monkeypatch.setattr(
        store_wiring,
        "load_registered_backends",
        lambda: {"store_recorded": _Backend()},
    )


def _ids(p0: Mapping[str, Any], key: str) -> list[str]:
    return [entry["id"] for entry in p0.get(key) or []]


@pytest.mark.usefixtures("job_environment")
def test_read_live_p0_reads_the_items_and_checks_of_the_store() -> None:
    p0 = read_live_p0()

    assert _ids(p0, "items") == ["from-store"]
    assert _ids(p0, "checks") == ["probe"]


@pytest.mark.usefixtures("job_environment")
def test_the_milestone_command_reads_the_items_of_the_store(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}")))

    assert runtime_standup_milestone.main([]) == 0

    assert _ids(json.loads(capsys.readouterr().out)["p0"], "items") == ["from-store"]
