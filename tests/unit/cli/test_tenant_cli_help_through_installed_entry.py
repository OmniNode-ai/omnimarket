# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2: the installed ``onex`` CLI lists the tenant commands, resolved through the ``onex.cli`` entry point.

Runs the real CLI module in a child process (the way the installed ``onex`` script does), with the operator switch
that exposes internal-surface groups, so the group is found by the entry point and not imported by this test.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

_CLI_MODULE = "omnibase_core.cli.cli_commands"


def _help(*args: str) -> str:
    env = {**os.environ, "ONEX_CLI_SHOW_ALL_COMMANDS": "1"}
    done = subprocess.run(
        [sys.executable, "-m", _CLI_MODULE, "tenant", *args, "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return done.stdout


def test_installed_cli_tenant_help_lists_create_show_and_key() -> None:
    out = _help()
    for word in ("create", "show", "key"):
        assert word in out


def test_installed_cli_tenant_key_help_lists_mint_and_revoke() -> None:
    out = _help("key")
    for word in ("mint", "revoke"):
        assert word in out


def test_installed_cli_without_the_operator_switch_hides_an_internal_group() -> None:
    """Negative control: the switch is what exposes an internal group, so the listing assertions above are not vacuous.

    ``tenant`` is a customer group from omnibase_core 0.47.85 on (OMN-26782), so the control uses
    ``pr-state``, an internal group this package registers through the same ``onex.cli`` entry point.
    """
    env = {k: v for k, v in os.environ.items() if k != "ONEX_CLI_SHOW_ALL_COMMANDS"}
    hidden = subprocess.run(
        [sys.executable, "-m", _CLI_MODULE, "pr-state", "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert hidden.returncode != 0
    shown = subprocess.run(
        [sys.executable, "-m", _CLI_MODULE, "pr-state", "--help"],
        capture_output=True,
        text=True,
        env={**env, "ONEX_CLI_SHOW_ALL_COMMANDS": "1"},
        timeout=120,
        check=False,
    )
    assert shown.returncode == 0, shown.stderr[-800:]
