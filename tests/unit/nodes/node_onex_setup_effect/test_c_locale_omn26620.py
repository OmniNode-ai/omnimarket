# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex starts and draws its pages under the C locale (OMN-26620 AC38).

Failure modes:
  L1  a file onex reads (the design file first) is decoded with the locale's
      encoding, so LC_ALL=C with PYTHONUTF8=0 ends the TUI with
      UnicodeDecodeError before anything is drawn (audit of c9008873).
  L2  a file onex writes is encoded with the locale's encoding, so restoring a
      Claude Code settings backup that holds non-ASCII text (a name, a path)
      ends with UnicodeEncodeError and leaves no settings file (review of
      walkfix, 2026-12-05).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

_SCRIPT = """
import asyncio
from omnimarket.handlers.model_catalog import ModelsDevIndex
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import dplus_support as s

cli_tui._default_index = lambda: ModelsDevIndex(
    models={}, fetched_at="2026-12-04T00:00:00+00:00", stale=False, error=None
)
cli_tui._default_read_server = lambda _base, _models: {}


async def main() -> None:
    made = s.app()
    async with made.run_test(size=(80, 24)) as pilot:
        await s.start(pilot)
        for page in ("providers", "models", "delegation", "dashboard", "docker",
                     "settings", "theme", "resume"):
            await s.command(pilot, page)
            await pilot.press("escape")
            await s.settle(pilot)
    print("DREW EVERY PAGE")


asyncio.run(main())
"""


def test_starts_under_c_locale(tmp_path: Path) -> None:
    """L1. A subprocess with LC_ALL=C and PYTHONUTF8=0 opens the TUI, draws each
    page and quits: exit 0 and no traceback."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("LC_", "LANG", "PYTHONUTF8", "PYTHONIOENCODING"))
    }
    env.update(LC_ALL="C", LANG="C", PYTHONUTF8="0", HOME=str(tmp_path))
    # The child must run the code under test, not whichever checkout a shared
    # editable install happens to point at.
    import omnimarket

    env["PYTHONPATH"] = str(Path(omnimarket.__file__).resolve().parents[1])
    env.pop("NO_COLOR", None)
    done = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", _SCRIPT],
        cwd=Path(__file__).resolve().parents[4],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=170,
        check=False,
    )
    assert "Traceback" not in done.stderr, done.stderr[-3000:]
    assert done.returncode == 0, done.stderr[-3000:]
    assert "DREW EVERY PAGE" in done.stdout, done.stdout[-2000:]


_RESTORE = """
import json, sys
from pathlib import Path
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
    HandlerSetupClaude,
)

root = Path(sys.argv[1])
said = HandlerSetupClaude.rollback_hook_registration(root / "manifest.json")
print(said.startswith("restored missing"))
"""


def test_restoring_a_backup_under_c_locale(tmp_path: Path) -> None:
    """L2. The settings file is missing and its backup holds "é" and "→": the
    restore under LC_ALL=C writes it back byte for byte."""
    backup = tmp_path / "settings.backup.json"
    backup.write_text('{"note": "Zoë → résumé"}\n', encoding="utf-8")
    settings = tmp_path / "claude" / "settings.json"
    (tmp_path / "manifest.json").write_text(
        json.dumps({"settings_backup": str(backup), "claude_settings": str(settings)}),
        encoding="utf-8",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("LC_", "LANG", "PYTHONUTF8", "PYTHONIOENCODING"))
    }
    env.update(LC_ALL="C", LANG="C", PYTHONUTF8="0", HOME=str(tmp_path))
    import omnimarket

    env["PYTHONPATH"] = str(Path(omnimarket.__file__).resolve().parents[1])
    done = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", _RESTORE, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip() == "True", done.stdout
    assert settings.read_bytes() == backup.read_bytes()
