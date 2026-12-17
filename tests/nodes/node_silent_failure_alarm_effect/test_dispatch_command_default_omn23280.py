# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An installed alarm config with no dispatch_command still sends a fix lane (OMN-23280).

A host unit rendered before the runner became the installer's default has no ``dispatch_command`` and no
OMNI_PLUGIN_ROOT in its environment; nothing re-renders it, but the alarm runs the clone's code, so the options
loader derives both from the marketplace install under HOME when the files are there.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.job_exit_brief import (
    skill_root,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
)
from tests.helpers.fake_alarm_ledger import LEDGER_FIXTURE_NAME, FileBackedAlarmLedger
from tests.nodes.node_host_installer_registry_units.test_alarm_dispatch_command import (
    _calls,
    _recorder,
)
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    world,
)
from tests.nodes.node_silent_failure_alarm_effect.test_job_exit_brief_checked_omn18603 import (
    _plugin,
)
from tests.nodes.node_silent_failure_alarm_effect.test_job_exit_row_matches_dispatch_omn22881 import (
    _launchctl,
)

pytestmark = pytest.mark.unit

_PLUGIN = Path(".claude/plugins/marketplaces/omninode-internal/plugins/omni")
_RUNNER = _PLUGIN / "skills/remote-lane/scripts/onex_remote_lane.py"


def _install(home: Path, *, runner: bool = True, brief: bool = True) -> Path:
    """The marketplace install under ``home``: the lane-brief scripts and, optionally, the runner."""
    root = home / _PLUGIN
    if brief:
        _plugin(root)
    if runner:
        (home / _RUNNER).parent.mkdir(parents=True)
        (home / _RUNNER).write_text("# runner\n", encoding="utf-8")
    return root


def _from_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home: Path, **config: Any
) -> ModelSilentFailureAlarmOptions:
    """Load options from a config file written without dispatch_command, as an old install left it."""
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("OMNI_PLUGIN_ROOT", raising=False)
    document = {"registry_root": str(tmp_path / "omni"), **config}
    path = tmp_path / "alarm-config.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setenv("ONEX_SILENT_FAILURE_ALARM_CONFIG", str(path))
    return ModelSilentFailureAlarmOptions.from_environment()


def test_dispatch_command_is_derived_when_the_config_lacks_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    _install(home)
    options = _from_config(monkeypatch, tmp_path, home)
    assert options.dispatch_command == (options.python, str(home / _RUNNER), "run")


def test_dispatch_command_in_the_config_wins_over_the_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    _install(home)
    explicit = [sys.executable, "/explicit/runner.py", "run"]
    options = _from_config(monkeypatch, tmp_path, home, dispatch_command=explicit)
    assert options.dispatch_command == tuple(explicit)


def test_dispatch_command_stays_unset_when_the_runner_is_absent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    _install(home, runner=False)
    options = _from_config(monkeypatch, tmp_path, home)
    assert options.dispatch_command is None


def test_the_lane_brief_skill_is_found_under_home_when_nothing_names_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    root = _install(home)
    _from_config(monkeypatch, tmp_path, home)
    assert skill_root(None, {}) == root
    explicit = _plugin(tmp_path / "elsewhere")
    assert skill_root(None, {"OMNI_PLUGIN_ROOT": str(explicit)}) == explicit
    assert skill_root(tmp_path / "declared", {}) == root


def test_dispatch_command_derived_default_sends_one_fix_lane_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One tick with a stand-in launchctl exiting 1 starts the runner once, from a config with no command."""
    home = tmp_path / "home"
    _install(home)
    recorder, calls = _recorder(tmp_path)
    (home / _RUNNER).write_text(recorder.read_text(encoding="utf-8"), encoding="utf-8")
    base = world(tmp_path).model_dump(mode="json")
    for key in ("dispatch_command", "lane_brief_root"):
        base.pop(key)
    base.update(
        launchctl=str(_launchctl(tmp_path)),
        # A job with no map entry names no ticket and sends no lane (OMN-27751).
        job_tickets={"ai.omninode.work-ledger-copy": "OMN-26609"},
        brief_dir=str(tmp_path / "briefs"),
        dispatch_unconfigured_state_file=str(tmp_path / "unconfigured.json"),
    )
    options = _from_config(monkeypatch, tmp_path, home, **base)
    assert options.dispatch_command is not None
    result = HandlerSilentFailureAlarm(
        options, ledger=FileBackedAlarmLedger(tmp_path / LEDGER_FIXTURE_NAME)
    ).handle(ModelSilentFailureAlarmRequest(now=HOST_NOW, apply=True))
    assert any("dispatched for episode" in row for row in result.rows), result.rows
    sent = _calls(calls)
    assert len(sent) == 1, sent
    assert sent[0].startswith("run --brief ")
