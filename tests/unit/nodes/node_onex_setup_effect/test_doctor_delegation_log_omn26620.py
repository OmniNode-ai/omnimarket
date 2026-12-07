# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 integration (f35): `onex doctor` says why delegation last failed.

A failed `onex delegation on|off` tells the person "Run onex doctor to see
why, then try again." and keeps the real cause in ~/.onex/logs/delegation.log
(owner-only, scrubbed, cut to 400 characters). The doctor check reads that log
and says the last failure as one plain line, with its fix when onex knows one.

Failure modes this catches:
  D1  no log, or an empty one: the check raises, or says something failed.
  D2  a log onex cannot read (a folder, a link, a file it may not open): the
      check raises, or follows a link to a file it was not given.
  D3  a cause that holds a home path, a key-like string or an internal word
      (the cause is never shown; only a plain sentence is).
  D4  one very long line: the check reads it all, or says more than one line.
  D5  a later change that worked: the old failure still needs attention.
  D6  a cause onex knows (a shell setting, a folder it cannot write, Claude
      Code not installed, Claude Code too slow) loses its fix.
  D7  the check is not registered with `onex doctor`, or the TUI Doctor page
      drops its fix.
  D8  a successful change creates a log where there was none, or writes one
      others can read.
  D9  the failure message still says "check your setup".
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_delegation
from omnimarket.nodes.node_onex_setup_effect.doctor_check_delegation import (
    CheckDelegationLog,
)
from omnimarket.nodes.node_onex_setup_effect.doctor_page import render_doctor_page
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
    SWITCH_OVERRIDE_FIX,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_plugin_omn26620 import (
    CUSTOMER,
    machine,
)

__all__ = ["machine"]  # the stand-in Claude Code the switch test uses

pytestmark = pytest.mark.unit

_SECRET = "sk-" + "f35a1b2c3d4e5f6g7h8i9j0k1l2m3"
#: Words no customer reads (operator 2026-12-06), nor a raw error's name.
_RAW = re.compile(
    r"(?i)\bhooks?\b|\bmask\b|ENFORCER|Error\b|Traceback|\bfailed:|api_key|sk-"
)
_SEE_WHY = "Run onex doctor to see why, then try again."


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    (tmp_path / ".onex").mkdir()
    return tmp_path


def _log(text: str) -> Path:
    path = cli_delegation.diagnostics_log()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def _fail(
    cause: str, state: str = "on", when: str = "2026-12-06T10:11:12+00:00"
) -> str:
    return f"{when} delegation {state} failed: {cause}\n"


def _one_plain_line(message: str, home: Path) -> None:
    assert "\n" not in message, message
    assert len(message) <= 240, message
    assert str(home) not in message, message
    assert _SECRET not in message, message
    assert not _RAW.search(message), message


@pytest.mark.parametrize("text", [None, "", "\n\n", "not a log line\n"])
def test_d1_no_failure_on_record_is_healthy(home: Path, text: str | None) -> None:
    if text is not None:
        _log(text)
    found = CheckDelegationLog().run()
    assert found.status.value == "healthy", found
    _one_plain_line(found.message, home)


def test_d2_a_folder_where_the_log_should_be_is_said_not_raised(home: Path) -> None:
    cli_delegation.diagnostics_log().mkdir(parents=True)
    found = CheckDelegationLog().run()
    assert found.status.value == "unknown", found
    _one_plain_line(found.message, home)


def test_d2_a_link_is_not_followed(home: Path) -> None:
    elsewhere = home / "elsewhere.log"
    elsewhere.write_text(_fail("RuntimeError: secret elsewhere"), encoding="utf-8")
    log = cli_delegation.diagnostics_log()
    log.parent.mkdir(parents=True)
    log.symlink_to(elsewhere)
    found = CheckDelegationLog().run()
    assert found.status.value == "unknown", found
    assert "elsewhere" not in found.message


def test_d2_a_log_it_may_not_open_is_said_not_raised(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _log(_fail("RuntimeError: x"))
    real_open = os.open

    def refused(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o600,  # Amended 2026-12-07 (OMN-26620): owner-only default
        *,
        dir_fd: int | None = None,
    ) -> int:
        if str(path).endswith("delegation.log"):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", refused)
    found = CheckDelegationLog().run()
    assert found.status.value == "unknown", found
    _one_plain_line(found.message, home)


def test_d3_the_cause_never_reaches_the_screen(home: Path) -> None:
    cause = (
        f"RuntimeError: claude stopped in {home}/.claude with api_key={_SECRET}; "
        "the prompt hook mask POST_SKILL_DELEGATION_ENFORCER"
    )
    _log(_fail(cause))
    found = CheckDelegationLog().run()
    assert found.status.value == "degraded", found
    _one_plain_line(found.message, home)
    assert "2026-12-06" in found.message, found.message


def test_d4_one_very_long_line_is_read_in_bounds(home: Path) -> None:
    _log("x" * 3_000_000 + "\n" + _fail("RuntimeError: " + "y" * 5000).rstrip("\n"))
    found = CheckDelegationLog().run()
    assert found.status.value == "degraded", found
    _one_plain_line(found.message, home)


def test_d4_a_huge_line_with_no_end_is_not_a_failure(home: Path) -> None:
    _log("z" * 3_000_000)
    found = CheckDelegationLog().run()
    assert found.status.value == "healthy", found
    _one_plain_line(found.message, home)


def test_d5_a_later_change_that_worked_clears_the_failure(home: Path) -> None:
    _log(_fail("RuntimeError: x") + "2026-12-06T10:20:00+00:00 delegation on worked\n")
    found = CheckDelegationLog().run()
    assert found.status.value == "healthy", found
    _one_plain_line(found.message, home)


@pytest.mark.parametrize(
    ("cause", "state", "fix"),
    [
        (SWITCH_OVERRIDE_FIX, "on", "shell profile"),
        ("PermissionError: [Errno 13] Permission denied: '~/.onex/x'", "off", "write"),
        ("OSError: [Errno 30] Read-only file system: '~/.onex/x'", "on", "write"),
        (
            "FileNotFoundError: [Errno 2] No such file or directory: 'claude'",
            "on",
            "Install Claude Code",
        ),
        (
            "TimeoutExpired: Command '['claude']' timed out after 60 seconds",
            "off",
            "again",
        ),
        ("RuntimeError: something onex did not plan for", "on", "again"),
    ],
)
def test_d6_a_known_cause_keeps_its_fix(
    home: Path, cause: str, state: str, fix: str
) -> None:
    _log(_fail(cause, state))
    found = CheckDelegationLog().run()
    assert found.status.value == "degraded", found
    _one_plain_line(found.message, home)
    marker = tui_design().doctor_page.fix_marker
    head, _, said_fix = found.message.partition(f" {marker} ")
    assert f"Turning delegation {state}" in head, found.message
    assert fix in said_fix, found.message


def test_d7_registered_with_onex_doctor() -> None:
    project = Path(__file__).resolve().parents[4] / "pyproject.toml"
    entries = tomllib.loads(project.read_text())["project"]["entry-points"]
    assert entries["onex.doctor"]["delegation"] == (
        f"{CheckDelegationLog.__module__}:{CheckDelegationLog.__name__}"
    )


@pytest.mark.parametrize("width", [74, 114])
def test_d7_the_doctor_page_shows_the_row_and_its_fix(home: Path, width: int) -> None:
    _log(_fail(SWITCH_OVERRIDE_FIX))
    found = CheckDelegationLog().run()
    check = found.model_dump(mode="json")
    report = {"total": 1, "passed": 0, "failed": 1, "checks": [check]}
    lines = render_doctor_page(report, width=width)
    page = " ".join(" ".join(line.split()) for line in lines)
    assert "Last delegation change" in page, lines
    assert "Turning delegation on did not work on 2026-12-06." in page, lines
    assert "Fix: Remove the setting that keeps delegation off" in page, lines
    assert "run onex update" not in page, lines  # its own fix, not the page's guess
    assert all(len(line) <= width for line in lines), lines
    _one_plain_line(page, home)


def test_d8_a_change_that_worked_writes_only_to_a_log_that_exists(home: Path) -> None:
    log = cli_delegation.diagnostics_log()
    cli_delegation.log_worked(True)
    assert not log.exists()
    _log(_fail("RuntimeError: x"))
    cli_delegation.log_worked(False)
    assert (
        log.read_text(encoding="utf-8")
        .splitlines()[-1]
        .endswith("delegation off worked")
    )
    assert oct(log.stat().st_mode & 0o777) == oct(0o600)


def test_d9_the_failure_message_sends_the_person_to_see_why() -> None:
    words = tui_design().words
    assert words["delegation_not_on"].endswith(_SEE_WHY), words["delegation_not_on"]
    assert words["delegation_not_off"].endswith(_SEE_WHY), words["delegation_not_off"]
    for said in (
        cli_delegation._NOT_CHANGED_FIX.format(state="on"),
        cli_delegation._NOT_UPDATED_FIX,
    ):
        assert said.endswith(_SEE_WHY), said
        assert "check your setup" not in said


def test_d5_a_switch_that_worked_clears_the_doctor_row(machine) -> None:
    """Through `onex delegation on`: a failure on record, then a switch that
    works; the doctor row no longer needs attention."""
    machine.configure({CUSTOMER: False})
    _log(_fail("RuntimeError: x"))
    assert CheckDelegationLog().run().status.value == "degraded"
    code, doc = machine.run("on")
    assert code == 0, doc.get("fix")
    found = CheckDelegationLog().run()
    assert found.status.value == "healthy", found
    assert oct(cli_delegation.diagnostics_log().stat().st_mode & 0o777) == oct(0o600)
