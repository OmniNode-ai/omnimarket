# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab-fill unit's integration rows are a settable setting the tick takes from the store (OMN-27693).

Exemplars followed: tests/nodes/node_stability_lane_refresh_effect/test_stability_lane_refresh_overlay_store.py (a fake
ProtocolOverlayStore holding a record, the set contract's rows) and test_integration_rows_projection_source.py (the tick over
an in-memory snapshot source). The recorded refusal is tests/fixtures/lab_fill_refusal/pass_516_launchd_stderr.txt.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.floor_projection import InMemorySnapshotSource
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_select import (
    HandlerLabFillSelect,
)
from omnimarket.nodes.node_lab_fill_effect.runtime_lab_fill_tick import (
    load_lab_fill_overlay,
    main,
)

from .test_golden_chain_lab_fill_tick import _row, _tick
from .test_integration_rows_projection_source import TOPIC, _publication
from .test_lab_fill_select import FakeLedgerRows
from .test_runtime_lab_fill_tick import clock_at, write_snapshot, write_unit

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
SET_CONTRACT = (
    ROOT / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)
FIXTURE = ROOT / "tests/fixtures/lab_fill_refusal"
ROWS_SETTING: dict[str, Any] = {
    "topic": TOPIC,
    "max_age_seconds": 7200,
    "read_window_s": 1.0,
    "bus_lane": "dev",
}


def recorded_sources(root: Path) -> dict[str, Any]:
    """The overlay's work sources as the recorded pass 516 read them: the ledger file declared, no integration_rows."""
    return {
        "integration_ledger": {
            "path": "/x/integration-ledger.md",
            "max_age_seconds": 7200,
        },
        "pr_watcher": {
            "path": str(root / "watcher-state.json"),
            "max_tick_age_seconds": 480,
            "max_resync_age_seconds": 7200,
        },
        "goal_tickets": None,
    }


class FakeOverlayStore:
    def __init__(self, record: dict[str, Any] | None) -> None:
        self.record = record
        self.fail: Exception | None = None

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("the tick never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        assert overlay_id == "node_lab_fill_effect"
        if self.fail is not None:
            raise self.fail
        return self.record


def _held(work_sources: dict[str, Any]) -> FakeOverlayStore:
    return FakeOverlayStore(
        {"document": {"schema_version": 1, "work_sources": work_sources}}
    )


def _rows() -> list[dict[str, Any]]:
    return [
        r
        for r in yaml.safe_load(SET_CONTRACT.read_text())["settable_settings"]
        if r["overlay_id"] == "node_lab_fill_effect"
    ]


def _run(
    env: dict[str, str],
    tmp_path: Path,
    store: FakeOverlayStore | None,
    publications: dict[str, list[bytes]] | None = None,
) -> tuple[int, str]:
    ticker, _runner, _ = _tick([_row(1)])
    err = io.StringIO()
    code = main(
        ["--state-dir", str(tmp_path / "state"), "--plan"],
        environ=env,
        clock=clock_at(0),
        selector=HandlerLabFillSelect(FakeLedgerRows()),
        ticker=ticker,
        snapshot_source=InMemorySnapshotSource(publications or {}),
        overlay_store=store,
        stdout=io.StringIO(),
        stderr=err,
    )
    return code, err.getvalue()


def test_lab_fill_settable_integration_rows_declares_both_keys() -> None:
    rows = {r["key"]: r for r in _rows()}
    assert set(rows) == {
        "work_sources.integration_rows",
        "work_sources.integration_ledger",
        "operator_id",
    }
    for row in rows.values():
        assert row["loader_asserted"] is False
        module, _, name = row["document_model"].partition(":")
        model = getattr(__import__(module, fromlist=[name]), name)
        model.model_validate(row["first_document"])
    assert rows["work_sources.integration_rows"]["path"] == (
        "work_sources/integration_rows"
    )


def test_lab_fill_settable_integration_rows_model_refuses_what_is_not_declared() -> (
    None
):
    from omnimarket.models.overlay_documents.model_lab_fill_work_sources_settings_overlay import (
        ModelLabFillSettingsOverlay,
    )

    ModelLabFillSettingsOverlay.model_validate(
        {"work_sources": {"integration_rows": ROWS_SETTING, "integration_ledger": None}}
    )
    for bad in (
        {"work_sources": {"pr_watcher": None}},
        {"work_sources": {"integration_ledger": {"path": "/x", "max_age_seconds": 5}}},
        {"work_sources": {"integration_rows": {**ROWS_SETTING, "read_window_s": 0}}},
    ):
        with pytest.raises(ValidationError):
            ModelLabFillSettingsOverlay.model_validate(bad)


def test_lab_fill_settable_integration_rows_topic_is_the_rows_topic() -> None:
    """The store accepts only the rows topic: the floor-integration topic carries {as_of, origin, readings}, not rows."""
    from omnimarket.models.overlay_documents.model_lab_fill_work_sources_settings_overlay import (
        ModelLabFillSettingsOverlay,
    )

    wrong = "onex.snapshot.projection.floor-integration.v1"  # onex-topic-allow: the refused wrong topic
    with pytest.raises(ValidationError, match="floor-integration-rows"):
        ModelLabFillSettingsOverlay.model_validate(
            {
                "work_sources": {
                    "integration_rows": {**ROWS_SETTING, "topic": wrong},
                    "integration_ledger": None,
                }
            }
        )
    parsed = ModelLabFillSettingsOverlay.model_validate(
        {
            "work_sources": {
                "integration_rows": {**ROWS_SETTING, "topic": TOPIC},
                "integration_ledger": None,
            }
        }
    )
    assert parsed.work_sources.integration_rows is not None
    assert parsed.work_sources.integration_rows.topic == TOPIC


def test_lab_fill_settable_integration_rows_set_outside_the_list_is_refused() -> None:
    declared = {r["key"] for r in _rows()}
    assert "work_sources.pr_watcher" not in declared
    assert "work_sources.goal_tickets" not in declared
    assert "apply" not in declared


def test_lab_fill_integration_rows_source_store_replaces_the_ledger(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path, work_sources=recorded_sources(tmp_path))
    from_file = load_lab_fill_overlay(env, store=None, declared_store=False)
    assert from_file.work_sources is not None
    assert from_file.work_sources.integration_ledger is not None
    held = load_lab_fill_overlay(
        env,
        store=_held({"integration_rows": ROWS_SETTING, "integration_ledger": None}),
    )
    assert held.work_sources is not None
    assert held.work_sources.integration_ledger is None
    assert held.work_sources.integration_rows is not None
    assert held.work_sources.integration_rows.topic == TOPIC
    assert held.work_sources.pr_watcher == from_file.work_sources.pr_watcher
    assert held.landing_lane == from_file.landing_lane  # the rest stays the file's


def test_lab_fill_integration_rows_source_no_record_leaves_the_file(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path, work_sources=recorded_sources(tmp_path))
    held = load_lab_fill_overlay(env, store=FakeOverlayStore(None))
    assert held.work_sources is not None
    assert held.work_sources.integration_ledger is not None


def test_lab_fill_integration_rows_source_store_that_does_not_answer_refuses(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path, work_sources=recorded_sources(tmp_path))
    store = FakeOverlayStore(None)
    store.fail = ConnectionError("down")
    with pytest.raises(NodeOverlayError, match="did not answer"):
        load_lab_fill_overlay(env, store=store)


def test_lab_fill_integration_rows_source_invalid_record_refuses(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path, work_sources=recorded_sources(tmp_path))
    with pytest.raises(NodeOverlayError, match="invalid"):
        load_lab_fill_overlay(env, store=_held({"pr_watcher": None}))


def test_lab_fill_integration_rows_source_tick_reads_the_bus_snapshot(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path, work_sources=recorded_sources(tmp_path))
    write_snapshot(tmp_path)
    store = _held({"integration_rows": ROWS_SETTING, "integration_ledger": None})
    code, err = _run(env, tmp_path, store, {TOPIC: [_publication(11)]})
    assert code == 0, err
    assert "work-source:integration-rows" not in err
    assert "integration-rows=1" in err


def test_lab_fill_recorded_refusal_integration_rows_pass_516(tmp_path: Path) -> None:
    """The recorded pass 516 refusal: the same overlay, no store setting, refuses with exit 69 and the recorded line;
    the store's two settings clear it."""
    recorded = (FIXTURE / "pass_516_launchd_stderr.txt").read_text().splitlines()
    assert (FIXTURE / "pass_516_launchd_exit.txt").read_text().strip() == "exit=69"
    env = write_unit(tmp_path, work_sources=recorded_sources(tmp_path))
    write_snapshot(tmp_path)
    code, err = _run(env, tmp_path, FakeOverlayStore(None))
    assert code == 69
    assert err.splitlines()[: len(recorded)] == recorded
    store = _held({"integration_rows": ROWS_SETTING, "integration_ledger": None})
    code, err = _run(env, tmp_path, store, {TOPIC: [_publication(11)]})
    assert code == 0, err
    assert "reason=work-source:integration-rows" not in err
