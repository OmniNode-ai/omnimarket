# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A landing decision pin that lacks merged changes of its nodes posts one message naming them (OMN-28075 AC9)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_silent_failure_alarm_effect.models.model_silent_failure_alarm_options import (
    ModelDecisionPinDeclaration,
    ModelSilentFailureAlarmOptions,
)
from tests.nodes.node_silent_failure_alarm_effect.host_condition_world import AlarmHost

pytestmark = pytest.mark.unit

DECISION = "src/omnimarket/nodes/node_pr_landing_decision_compute"
TRIAGE = "src/omnimarket/nodes/node_pr_lifecycle_triage_compute"


def _git(clone: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    done = subprocess.run(
        ["git", "-C", str(clone), *identity, *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def _merge(clone: Path, path: str, subject: str) -> str:
    """One merged change of ``path`` on dev; the remote-tracking ref follows it."""
    target = clone / path / "handler.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(subject)
    _git(clone, "add", "-A")
    _git(clone, "commit", "-q", "--no-verify", "-m", subject)
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
    return _git(clone, "rev-parse", "HEAD")


def _pin(path: Path, commit: str) -> None:
    path.write_text(
        json.dumps({"commit": commit, "node": DECISION, "repo": "Org/omnimarket"})
    )


def _host(tmp_path: Path) -> tuple[AlarmHost, Path, Path]:
    pin = tmp_path / "landing_decision.pin.json"
    host = AlarmHost(tmp_path, decision_pin_file=pin)
    clone = host.options.registry_root / "omnimarket"
    clone.mkdir(parents=True, exist_ok=True)
    _git(clone, "init", "-q")
    return host, pin, clone


def test_a_pin_behind_its_nodes_is_one_message_until_the_pin_moves(
    tmp_path: Path,
) -> None:
    host, pin, clone = _host(tmp_path)
    _pin(pin, _merge(clone, DECISION, "the pinned decision (#1)"))
    _merge(clone, DECISION, "conflict briefs merge the base (#2)")
    _merge(clone, "src/omnimarket/nodes/node_other", "another node (#3)")
    newest = _merge(clone, TRIAGE, "a new red class (#4)")

    first = host.tick()

    assert "decision_pin=BEHIND" in first.summary
    [post] = host.posts("DECISION PIN")
    assert "lacks 2 merged change(s) of the nodes it runs: #4, #2;" in post

    host.tick()
    assert len(host.posts("DECISION PIN")) == 1, "still the same episode"

    _pin(pin, newest)
    for _ in range(6):
        last = host.tick()

    assert "decision_pin=CURRENT" in last.summary
    assert len(host.posts("RECOVERED decision-pin")) == 1
    assert len(host.posts("DECISION PIN")) == 1


@pytest.mark.parametrize("commit", ["not-a-commit", "f" * 40])
def test_a_pin_that_cannot_be_read_is_unknown_and_never_current(
    tmp_path: Path, commit: str
) -> None:
    host, pin, clone = _host(tmp_path)
    _merge(clone, DECISION, "the decision (#1)")
    _pin(pin, commit)

    result = host.tick()

    assert "decision_pin=UNKNOWN" in result.summary
    assert any("landing decision pin could not be read" in w for w in result.warnings)
    assert host.posts("DECISION PIN") == []


def test_only_the_host_that_holds_the_installed_pin_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"registry_root": str(tmp_path)}))
    monkeypatch.setenv("ONEX_SILENT_FAILURE_ALARM_CONFIG", str(config))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert ModelSilentFailureAlarmOptions.from_environment().decision_pin_file is None

    installed = Path(ModelDecisionPinDeclaration.packaged().installed_file).expanduser()
    assert installed.is_relative_to(tmp_path)
    installed.parent.mkdir(parents=True)
    _pin(installed, "a" * 40)

    options = ModelSilentFailureAlarmOptions.from_environment()
    assert options.decision_pin_file == installed
