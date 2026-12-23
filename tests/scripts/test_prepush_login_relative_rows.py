# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The guard's decision command over a home-relative per-login row (OMN-23551).

Runs ``--read-table decision`` against the host's real account database: the invoking account's
relative row resolves under its home, an absolute row keeps working, and an account the database
does not know or a path with ``..`` is refused. The host table is invented.
"""

from __future__ import annotations

import os
import pwd
import sys
from pathlib import Path

import pytest

from scripts.hooks import pytest_full_suite_host_guard as guard
from tests.scripts._prepush_private_table import HOST_E, write_private_root

REPO_ROOT = Path(__file__).resolve().parents[2]
UNKNOWN = "no-such-login-23551"
ACCOUNT = pwd.getpwuid(os.getuid())


def decide(
    base: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    login: str,
    uv: str,
    work: str,
) -> tuple[int, str, str]:
    overlay = base / "roots" / guard.LOGIN_OVERLAY_NAME / "overlay.yaml"
    overlay.parent.mkdir(parents=True)
    overlay.write_text(f"table: |\n  h051 {login} {uv} {work}\n", encoding="utf-8")
    for name in [n for n in os.environ if n.startswith("PREPUSH_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("ONEX_WORKSPACE_CONFIG_ROOT", str(write_private_root(base)))
    monkeypatch.setenv(guard.OVERLAY_ROOTS_ENV, str(base / "roots"))
    argv = ["guard", "--read-table", "decision", "--host", HOST_E, "--login", login]
    monkeypatch.setattr(sys, "argv", [*argv, "--repo-root", str(REPO_ROOT)])
    code = guard.main()
    out, err = capsys.readouterr()
    return code, out, err


def test_relative_row_resolves_under_the_home_in_the_account_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", "/nonexistent-home-23551")
    code, out, _ = decide(
        tmp_path,
        monkeypatch,
        capsys,
        login=ACCOUNT.pw_name,
        uv=".local/bin/uv",
        work="onex-prepush",
    )
    home = ACCOUNT.pw_dir.rstrip("/")
    assert code == 0
    assert out.endswith(
        f"row=h051 verdict=authorized uv={home}/.local/bin/uv "
        f"workroot={home}/onex-prepush"
    )


def test_absolute_row_keeps_working(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, _ = decide(
        tmp_path,
        monkeypatch,
        capsys,
        login=UNKNOWN,
        uv="/opt/second/bin/uv",
        work="/srv/second/onex-prepush",
    )
    assert code == 0
    assert out.endswith(
        "verdict=authorized uv=/opt/second/bin/uv workroot=/srv/second/onex-prepush"
    )


@pytest.mark.parametrize(
    ("login", "uv", "work", "reason"),
    [
        (UNKNOWN, ".local/bin/uv", "onex-prepush", "has no home directory"),
        (ACCOUNT.pw_name, "../uv", "onex-prepush", "never `~` or `..`"),
        (ACCOUNT.pw_name, ".local/bin/uv", "a/../../b", "never `~` or `..`"),
        (ACCOUNT.pw_name, "/opt/x/../uv", "onex-prepush", "never `~` or `..`"),
    ],
    ids=["unknown-account", "parent-uv", "parent-workroot", "parent-absolute"],
)
def test_unknown_account_or_parent_segment_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    login: str,
    uv: str,
    work: str,
    reason: str,
) -> None:
    code, out, err = decide(
        tmp_path, monkeypatch, capsys, login=login, uv=uv, work=work
    )
    assert code == 1
    assert out == ""
    assert reason in err
