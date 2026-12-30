# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A closing check that calls ``onex setup`` by name runs where no ``onex`` is installed (OMN-26451).

The check goes through the evidence collector, as the closing gate runs it, with
no ``onex`` on the search path. Inside it the command runs under ``env -i``: no
``ONEX_*`` variables, an empty home and a fresh empty workspace, against the
stub model server of the clean-machine test.
"""

from __future__ import annotations

import sys
import threading
from http.server import HTTPServer
from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from tests.e2e.node_onex_setup_effect.test_onex_setup_clean_machine import (
    MODEL,
    _StubModelServer,
)

pytestmark = pytest.mark.e2e


def test_the_closing_command_sets_up_a_clean_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    venv_bin = Path(sys.executable).parent
    assert not (venv_bin / "onex").exists(), "this environment installs onex itself"
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    server = HTTPServer(("127.0.0.1", 0), _StubModelServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        command = (
            f'env -i HOME="{home}" PATH="{venv_bin}:/usr/bin:/bin" '
            "ONEX_CLI_SHOW_ALL_COMMANDS=1 "
            f'onex setup --workspace "{workspace}" --path local --provider local '
            f"--url http://127.0.0.1:{server.server_address[1]} --model {MODEL} "
            "--component delegation --no-interactive --yes"
        )
        ok, message = EvidenceCollector()._run_command_check(
            {"check_type": "command", "check_value": command},
            "OMN-26451",
        )
    finally:
        server.shutdown()
        server.server_close()
    assert ok, message
    assert (home / ".onex" / "setup.json").is_file()
    assert any(workspace.iterdir()), "setup wrote nothing into the workspace"
