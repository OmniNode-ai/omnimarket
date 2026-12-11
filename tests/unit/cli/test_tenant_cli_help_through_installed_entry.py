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


def _root_listing(*, with_switch: bool) -> str:
    env = {k: v for k, v in os.environ.items() if k != "ONEX_CLI_SHOW_ALL_COMMANDS"}
    if with_switch:
        env["ONEX_CLI_SHOW_ALL_COMMANDS"] = "1"
    done = subprocess.run(
        [sys.executable, "-m", _CLI_MODULE, "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return done.stdout


def test_installed_cli_without_the_operator_switch_still_lists_the_tenant_group() -> (
    None
):
    """omnibase_core declares tenant a CUSTOMER group (OMN-26782), so the switch no longer hides it."""
    assert " tenant " in _root_listing(with_switch=False)


def test_installed_cli_without_the_operator_switch_hides_an_internal_group() -> None:
    """Negative control: the switch is what lists an internal group, so a customer-visible listing is not vacuous."""
    assert " lab-work " not in _root_listing(with_switch=False)
    assert " lab-work " in _root_listing(with_switch=True)
