# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An install retires the drop-in a unit declares retired, and a rollback puts it back (OMN-28506).

The temporal worker's hand-written start guard ran ``uv sync`` into the live environment before each start. On a
read-only environment with a moved lock that sync fails and the unit does not start at all, so the install that brings
the worker's own build step removes the guard in the same change.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    make_checkout,
    request,
)
from tests.nodes.node_host_installer_registry_units.test_retire_unit import (
    UNIT,
    Systemd,
    linux_host,
)

__all__ = ["linux_host", "pytestmark"]

pytestmark = pytest.mark.unit

GUARD = "one-sync-before-start.conf"


def test_the_temporal_worker_declares_its_start_guard_retired() -> None:
    assert load_units()["temporal-worker-systemd"]["retired_drop_ins"] == [GUARD]


def test_an_install_removes_the_retired_drop_in_and_a_rollback_restores_it(
    tmp_path: Path,
) -> None:
    declared = load_units()[UNIT] | {"retired_drop_ins": [GUARD]}
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=declared["entry_file"])
    folder = tmp_path / "home/.config/systemd/user" / f"{declared['label']}.service.d"
    folder.mkdir(parents=True)
    (folder / GUARD).write_text("[Service]\nExecStartPre=/bin/true\n", encoding="utf-8")
    (folder / "kept.conf").write_text("[Service]\n", encoding="utf-8")
    handler = HandlerRegistryUnits(Systemd(), units={UNIT: declared})
    fields = {
        "unit": UNIT,
        "project_path": str(branch),
        "expected_revision": revision,
        "ledger_host_name": "host-a",
    }

    installed = handler.handle(request(tmp_path, mode="install", **fields))

    assert installed.status == "success", installed.stderr
    assert not (folder / GUARD).exists()
    assert (folder / "kept.conf").is_file()

    rolled = handler.handle(request(tmp_path, mode="rollback", **fields))

    assert rolled.status == "success", rolled.stderr
    assert (folder / GUARD).read_text(encoding="utf-8").endswith("/bin/true\n")


@pytest.mark.parametrize(
    ("name", "command", "line"),
    [
        (GUARD, "/bin/true", "RETIRED DROP-IN PRESENT"),
        ("mine.conf", "/x/uv sync --frozen --project /p", "DROP-IN SYNCS"),
        ("mine.conf", '"/x/uv" "run" "--frozen" "python"', "DROP-IN SYNCS"),
        ("mine.conf", '"/x/uv" "run" "--no-sync" "python"', ""),
    ],
)
def test_the_status_fails_for_a_drop_in_that_would_stop_the_unit(
    tmp_path: Path, name: str, command: str, line: str
) -> None:
    declared = load_units()[UNIT] | {"retired_drop_ins": [GUARD]}
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=declared["entry_file"])
    home = tmp_path / "home"
    heartbeat = home / declared["evidence_file"]
    heartbeat.parent.mkdir(parents=True)
    heartbeat.write_text("{}\n", encoding="utf-8")
    handler = HandlerRegistryUnits(Systemd(), units={UNIT: declared})
    fields = {
        "unit": UNIT,
        "project_path": str(branch),
        "expected_revision": revision,
        "ledger_host_name": "host-a",
    }
    installed = handler.handle(request(tmp_path, mode="install", **fields))
    assert installed.status == "success", installed.stderr
    clean = handler.handle(request(tmp_path, mode="status", **fields))
    assert clean.status == "success", clean.stdout

    drop_in = home / ".config/systemd/user" / f"{declared['label']}.service.d" / name
    drop_in.parent.mkdir(parents=True, exist_ok=True)
    drop_in.write_text(
        f"# uv sync in a comment\n[Service]\nExecStartPre={command}\n",
        encoding="utf-8",
    )
    read = handler.handle(request(tmp_path, mode="status", **fields))

    assert (read.status == "failure") is bool(line), read.stdout
    assert (f"{line} " in read.stdout and str(drop_in) in read.stdout) is bool(line)


def test_the_status_reads_every_conf_drop_in_and_no_other_file(tmp_path: Path) -> None:
    """A drop-in that sorts after a harmless one is still named; a file systemd does not load is not."""
    label = load_units()[UNIT]["label"]
    folder = tmp_path / "home" / ".config/systemd/user" / f"{label}.service.d"
    folder.mkdir(parents=True)
    sync = "[Service]\nExecStartPre=/x/uv sync --frozen --project /p\n"
    (folder / "aa.conf").write_text("[Service]\n", encoding="utf-8")
    (folder / "mine.conf").write_text(sync, encoding="utf-8")
    (folder / "old.conf.off").write_text(sync, encoding="utf-8")

    lines = HandlerRegistryUnits.drop_in_lines(
        request(tmp_path, unit=UNIT, mode="status"), load_units()[UNIT]
    )

    assert f"DROP-IN SYNCS AN ENVIRONMENT {folder / 'mine.conf'}" in lines
    assert "old.conf.off" not in lines
