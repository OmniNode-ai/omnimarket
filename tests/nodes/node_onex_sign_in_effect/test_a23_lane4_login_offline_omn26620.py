# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 item 22 (AC134): `onex login` with no connection.

Failure mode this catches: the onex CLI says "cannot reach the sign-in server
... : ConnectError." -- the exception's class name, and no fix.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_sign_in_effect.cli import login_command
from tests.nodes.node_onex_sign_in_effect import test_sign_in_omn25070 as base
from tests.nodes.node_onex_sign_in_effect.fake_sign_in_realm import FakeRealm

home = base.home
realm = base.realm

pytestmark = pytest.mark.unit


def test_no_connection_says_so_without_the_exception_name(
    home: Path,
    realm: FakeRealm,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    realm.reachable = False
    base._browser(monkeypatch, realm)
    result = CliRunner().invoke(login_command, ["--timeout", "5"])
    assert result.exit_code == 1
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 22): "dev" is an
    # internal environment name; a customer sees the plain name OmniNode.
    assert (
        "Could not reach OmniNode. Check your connection, then run onex login again."
        in result.output
    ), result.output
    assert "Could not reach dev" not in result.output
    assert "ConnectError" not in result.output
    assert "Traceback" not in result.output
