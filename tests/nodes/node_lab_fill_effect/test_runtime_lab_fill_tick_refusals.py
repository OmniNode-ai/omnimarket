# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Mac lab-fill unit's entry: the error chain (OMN-24419).

An input the pass cannot read ends it with a typed REFUSED line and a non-zero exit before the tick runs: a pool
snapshot past its bound or with no record, a ledger read that is not ok, an unreadable approved-work list, an overlay
that does not load. Each case asserts that no lane was launched and the heartbeat records the exit. The failing
control is the stale snapshot: an entry that read the pool without its bound would launch lanes into a stale count.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_tick_overlay import (
    ModelLabFillTickOverlay,
)

from .test_lab_fill_select import FakeLedgerRows
from .test_runtime_lab_fill_tick import (
    MAX_AGE_S,
    run,
    tick_overlay,
    write_snapshot,
    write_unit,
)

pytestmark = pytest.mark.unit


def test_a_snapshot_past_its_bound_launches_nothing(tmp_path: Path) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    code, out, err, runner = run(env, tmp_path, age_s=MAX_AGE_S + 1)
    assert code == 69
    assert out == ""
    assert "REFUSED reason=pool-snapshot" in err
    assert "stale" in err
    assert runner.calls == []
    heartbeat = json.loads((tmp_path / "state" / "last-run.json").read_text("utf-8"))
    assert heartbeat["exit_code"] == 69


def test_a_snapshot_at_its_bound_is_still_read(tmp_path: Path) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    code, _, _, runner = run(env, tmp_path, age_s=MAX_AGE_S)
    assert code == 0
    assert len(runner.calls) == 2


def test_a_missing_snapshot_launches_nothing(tmp_path: Path) -> None:
    env = write_unit(tmp_path)
    code, out, err, runner = run(env, tmp_path)
    assert code == 69
    assert out == ""
    assert "REFUSED reason=pool-snapshot" in err
    assert runner.calls == []


@pytest.mark.parametrize("status", ["stale", "unreadable", "not-moved"])
def test_a_ledger_read_that_is_not_ok_launches_nothing(
    tmp_path: Path, status: str
) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    code, out, err, runner = run(
        env, tmp_path, ledger=FakeLedgerRows(status=status, reason="why")
    )
    assert code == 69
    assert out == ""
    assert f"REFUSED reason=ledger-{status} detail=why" in err
    assert runner.calls == []


def test_an_unreadable_work_source_launches_nothing(tmp_path: Path) -> None:
    """A declared source that cannot be read refuses the pass and is named; it is never an empty green pass."""
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    (tmp_path / "watcher-state.json").write_text("{not json", encoding="utf-8")
    code, out, err, runner = run(env, tmp_path)
    assert code == 69
    assert out == ""
    assert "REFUSED reason=work-source:pr-watcher" in err
    assert runner.calls == []


def test_an_absent_work_source_launches_nothing(tmp_path: Path) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    (tmp_path / "watcher-state.json").unlink()
    code, out, err, runner = run(env, tmp_path)
    assert code == 69
    assert out == ""
    assert "REFUSED reason=work-source:pr-watcher" in err
    assert "approved-work" not in err
    assert runner.calls == []


def test_a_stale_work_source_launches_nothing(tmp_path: Path) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    path = tmp_path / "watcher-state.json"
    state = json.loads(path.read_text("utf-8"))
    state["last_tick"] = "2000-01-01T00:00:00Z"
    path.write_text(json.dumps(state), encoding="utf-8")
    code, out, err, runner = run(env, tmp_path)
    assert code == 69
    assert out == ""
    assert "REFUSED reason=work-source:pr-watcher" in err
    assert runner.calls == []


def test_an_overlay_written_before_work_sources_loads_and_refuses_naming_them(
    tmp_path: Path,
) -> None:
    """The overlay on the overlays repository's main branch still names the retired list and no work_sources: it must load through
    this model (the overlay main load check reads it), and the pass must refuse naming the missing key, never read a list."""
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    document = tick_overlay(tmp_path)
    document.pop("work_sources")
    document["approved_work_path"] = str(tmp_path / "retired-approved-work.json")
    ModelLabFillTickOverlay.model_validate(document)
    overlay_file = (
        Path(env["ONEX_SKILL_OVERLAY_ROOTS"]) / "node_lab_fill_effect" / "overlay.yaml"
    )
    overlay_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    code, out, err, runner = run(env, tmp_path)
    assert code == 69
    assert out == ""
    assert (
        "REFUSED reason=work-source detail=the overlay declares no work_sources" in err
    )
    assert runner.calls == []


def test_a_missing_selection_overlay_names_its_id_and_the_roots_searched(
    tmp_path: Path,
) -> None:
    """The select step's overlay is a second overlay: the refusal line must tell it from the unit's own."""
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    (
        tmp_path / "overlays" / "node_lab_fill_selection_compute" / "overlay.yaml"
    ).unlink()
    code, out, err, runner = run(env, tmp_path)
    assert code == 78
    assert out == ""
    assert "REFUSED reason=overlay detail=NodeOverlayNotFoundError" in err
    assert "node_lab_fill_selection_compute" in err
    assert str(tmp_path / "overlays") in err
    assert runner.calls == []


def test_a_missing_unit_overlay_names_its_id_and_the_roots_searched(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    (tmp_path / "overlays" / "node_lab_fill_effect" / "overlay.yaml").unlink()
    code, _, err, runner = run(env, tmp_path)
    assert code == 78
    assert "REFUSED reason=overlay detail=NodeOverlayNotFoundError" in err
    assert "node_lab_fill_effect" in err
    assert str(tmp_path / "overlays") in err
    assert runner.calls == []


def test_an_invalid_overlay_names_only_its_error_type(tmp_path: Path) -> None:
    """The control: an overlay that loads wrong may hold private values, so only the type is written."""
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    overlay_file = (
        Path(env["ONEX_SKILL_OVERLAY_ROOTS"]) / "node_lab_fill_effect" / "overlay.yaml"
    )
    overlay_file.write_text("parent: SECRET-VALUE-9\n", encoding="utf-8")
    code, _, err, _ = run(env, tmp_path)
    assert code == 78
    assert "SECRET-VALUE-9" not in err
    assert "REFUSED reason=overlay detail=NodeOverlayError\n" in err


def test_an_overlay_that_does_not_load_is_exit_78(tmp_path: Path) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    overlay_file = (
        Path(env["ONEX_SKILL_OVERLAY_ROOTS"]) / "node_lab_fill_effect" / "overlay.yaml"
    )
    overlay_file.write_text("parent: orchestrator-bb1a\n", encoding="utf-8")
    code, out, err, runner = run(env, tmp_path)
    assert code == 78
    assert out == ""
    assert "REFUSED reason=overlay" in err
    assert runner.calls == []


def test_no_overlay_root_is_exit_78(tmp_path: Path) -> None:
    write_snapshot(tmp_path)
    code, _, err, runner = run({}, tmp_path)
    assert code == 78
    assert "REFUSED reason=overlay" in err
    assert runner.calls == []


def _heartbeat(tmp_path: Path) -> dict[str, object]:
    return json.loads((tmp_path / "state" / "last-run.json").read_text("utf-8"))


def test_a_refusal_writes_its_source_and_reason_into_the_heartbeat(
    tmp_path: Path,
) -> None:
    """Two weeks of refusals read as 'refused-or-failed' with nothing to say which input was gone."""
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    code, _, _, _ = run(env, tmp_path, age_s=MAX_AGE_S + 1)
    assert code == 69
    heartbeat = _heartbeat(tmp_path)
    assert heartbeat["source"] == "pool-snapshot"
    assert "stale" in str(heartbeat["reason"])
    assert heartbeat["consecutive_refused"] == 1


def test_a_missing_integration_ledger_names_itself_in_the_heartbeat(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    overlay_file = (
        Path(env["ONEX_SKILL_OVERLAY_ROOTS"]) / "node_lab_fill_effect" / "overlay.yaml"
    )
    document = yaml.safe_load(overlay_file.read_text("utf-8"))
    document["work_sources"]["integration_ledger"] = {
        "path": str(tmp_path / "no-such-integration-ledger"),
        "max_age_seconds": 3600,
    }
    overlay_file.write_text(yaml.safe_dump(document), encoding="utf-8")
    code, out, _, runner = run(env, tmp_path)
    assert code == 69
    assert out == ""
    assert runner.calls == []
    heartbeat = _heartbeat(tmp_path)
    assert heartbeat["source"] == "integration-ledger"
    assert heartbeat["status"] == "refused"
    assert heartbeat["exit_code"] == 69
    assert heartbeat["reason"]


def test_the_third_consecutive_refusal_opens_the_host_alarm(tmp_path: Path) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    alarm = tmp_path / "state" / "alarm-open.json"
    for tick in (1, 2):
        run(env, tmp_path, age_s=MAX_AGE_S + 1)
        assert _heartbeat(tmp_path)["consecutive_refused"] == tick
        assert not alarm.exists()
    code, _, err, _ = run(env, tmp_path, age_s=MAX_AGE_S + 1)
    assert code == 69
    assert _heartbeat(tmp_path)["consecutive_refused"] == 3
    opened = json.loads(alarm.read_text("utf-8"))
    assert opened["source"] == "pool-snapshot"
    assert opened["consecutive_refused"] == 3
    assert "ALARM" in err


def test_a_pass_that_runs_resets_the_streak_and_closes_the_alarm(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    for _ in range(3):
        run(env, tmp_path, age_s=MAX_AGE_S + 1)
    assert (tmp_path / "state" / "alarm-open.json").exists()
    code, _, _, _ = run(env, tmp_path)
    assert code == 0
    assert _heartbeat(tmp_path)["consecutive_refused"] == 0
    assert not (tmp_path / "state" / "alarm-open.json").exists()
