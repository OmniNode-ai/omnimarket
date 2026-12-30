# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The drainer repair leaves a drainer installed at a recorded revision in place (OMN-23976).

The installer's ``--revision`` records the commit in the systemd unit, so a drainer change is read
before it merges. The alarm's reinstall runs the clone, which would replace that revision. It holds
while the revision drainer runs or while a revision install is in progress; a dead one is still
reinstalled with its backlog preserved.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.silent_failure_alarm import ModelDrainerRequest
from omnimarket.nodes.node_silent_failure_alarm_compute.handlers.handler_drainer_alarm import (
    HandlerDrainerAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.drainer_watch import (
    DrainerWatchProbe,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelDrainerWatchOptions,
)

pytestmark = pytest.mark.unit

SHA = "28f9e02b2cb9a9662951521a756ca7b1faf952cd"


class Host:
    """A systemd host: a unit file, a job state and whether a revision install is running."""

    def __init__(
        self, root: Path, *, revision: str | None, state: str, installing: bool = False
    ) -> None:
        self.state = state
        self.installing = installing
        self.installs: list[dict[str, str]] = []
        self.root = root
        interpreter = root / "python"
        interpreter.write_text("#!/bin/sh\n")
        interpreter.chmod(0o755)
        unit_dir = root / ".config/systemd/user"
        unit_dir.mkdir(parents=True)
        lines = ["[Service]", f"ExecStart={interpreter} drainer.py"]
        if revision is not None:
            lines.append(f"Environment=ONEX_HOOK_EMIT_DRAINER_REVISION={revision}")
        (unit_dir / "ai.omninode.hook-emit-drainer.service").write_text(
            "\n".join(lines) + "\n"
        )
        state_dir = root / "state"
        state_dir.mkdir()
        old = (datetime.now(UTC) - timedelta(hours=2)).timestamp()
        (state_dir / "hook_emit_drainer_status.json").write_text(
            json.dumps({"last_cycle_at": old, "last_publish_at": old})
        )
        installer = root / "install.sh"
        installer.write_text("#!/bin/bash\n")
        self.options = ModelDrainerWatchOptions(
            host="x053",
            state_dir=state_dir,
            installer=installer,
            home=root,
            registry_root=root,
            supervisor="systemd",
            settle_seconds=0,
        )
        self.probe = DrainerWatchProbe(self.options, run=self.run)

    def run(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[0] == "pgrep":
            found = "4242\n" if self.installing else ""
            return subprocess.CompletedProcess(argv, 0 if found else 1, found, "")
        if argv[0] == "systemctl":
            return subprocess.CompletedProcess(argv, 0, f"{self.state}\n", "")
        if argv[-1] == "--dry-run":
            preview = (
                "ExecStart=/python /drainer --preserve-backlog\n"
                f"Environment=ONEX_STATE_DIR={self.options.state_dir}\n"
            )
            return subprocess.CompletedProcess(argv, 0, preview, "")
        self.installs.append(dict(kwargs["env"]))
        self.state = "active"
        return subprocess.CompletedProcess(argv, 0, "", "")


def _decide(host: Host) -> Any:
    return HandlerDrainerAlarm().handle(
        ModelDrainerRequest(
            now=datetime.now(UTC), host="x053", before=host.probe.observe()
        )
    )


@pytest.mark.parametrize(
    ("state", "installing"),
    [("active", False), ("inactive", True), ("activating", True)],
    ids=["running", "installing-stopped", "installing-restarting"],
)
def test_revision_drainer_is_not_reinstalled(
    tmp_path: Path, state: str, installing: bool
) -> None:
    host = Host(tmp_path, revision=SHA, state=state, installing=installing)
    verdict = _decide(host)
    assert verdict.alarm
    assert not verdict.repair_safe
    assert verdict.repair_outcome == "skipped"
    repair = host.probe.repair()
    assert repair.held
    assert host.installs == []


def test_install_in_progress_holds_before_the_revision_is_recorded(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path, revision=None, state="inactive", installing=True)
    assert not _decide(host).repair_safe
    assert host.probe.repair().held
    assert host.installs == []


@pytest.mark.parametrize("state", ["inactive", "failed", "activating"])
def test_dead_revision_drainer_is_repaired_with_its_backlog(
    tmp_path: Path, state: str
) -> None:
    host = Host(tmp_path, revision=SHA, state=state)
    assert _decide(host).repair_safe
    repair = host.probe.repair()
    assert repair.succeeded
    assert not repair.held
    assert [env["ONEX_HOOK_EMIT_PRESERVE_BACKLOG"] for env in host.installs] == ["1"]


def test_stale_clone_drainer_is_still_repaired(tmp_path: Path) -> None:
    """Control: without a recorded revision a running, stalled drainer is reinstalled."""
    host = Host(tmp_path, revision=None, state="active")
    assert _decide(host).repair_safe
    assert host.probe.repair().succeeded
    assert len(host.installs) == 1


def test_the_skip_note_names_the_hold(tmp_path: Path) -> None:
    host = Host(tmp_path, revision=SHA, state="active")
    verdict = _decide(host)
    assert SHA in verdict.alert_text
    assert "cannot publish" not in verdict.alert_text
