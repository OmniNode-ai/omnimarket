# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25070 AC35: one recorded run of the customer install, step by step.

In an empty HOME the test runs the install line, ``onex``, ``onex update``,
the onex TUI's ``/update`` command, ``onex uninstall --dry-run``,
``onex uninstall`` and the install line again,
and writes each step's argv, exit code, output and time to the JSON file named
by ``ONEX_TEST_AC35_RESULT``. The "under 90 s" clause moved to 0.0.5, so the times
are recorded and never asserted on.

Since amendment 8 every command but ``--version`` needs a sign-in, so a test
sign-in is stored with the installed onex's own store after the first install,
the way ``tests/ci/test_omninode_onex_install_sh_omn25070.py`` does it.

The ``/update`` step starts the installed onex TUI headless (Textual's test
driver, in the installed Python), types ``/update`` and presses Enter, answers
"n" if it asks to update, and records every line the TUI wrote in answer.

Failure modes each assertion catches: an install line that exits non-zero, an
installed onex that cannot print its version, a test sign-in that could not be
stored (every later step would then only show the refusal), a TUI whose
``/update`` cannot start or writes something other than one of its own
answers, a ``--dry-run``
that removed onex, and a second install that fails after an uninstall. The
result file is written before any assertion, so a red run still leaves its
record.

Run it with ``ONEX_TEST_AC35_RESULT=<file> pytest tests/e2e/test_onex_install_recording_omn25070.py``.
``ONEX_TEST_AC35_INSTALL_LINE_URL`` replaces the default install line's URL.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import time
from pathlib import Path

import pytest

DEFAULT_INSTALL_URL = "https://dev.omninode.ai/install.sh"

# /update's own answers for an onex the installer put in place (tui_design.yaml:
# update_current, update_ahead, update_installed); anything else, such as an
# error or "not installed by the onex installer", fails the step.
_UPDATE_ANSWER = re.compile(
    r"^(Version \S+ already installed"
    r"|onex \S+ is newer than \S+; nothing was changed\."
    r"|Installed version: onex \S+\.)$"
)

# Saves a test sign-in, valid for an hour, with the installed onex's own store,
# the way onex login saves one. It runs in the installed Python because the
# sign-in code needs packages this test's own environment does not carry.
_STORE_TEST_SIGN_IN = """
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys

from pydantic import SecretStr

from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)

default, environments = load_sign_in_environments()
env = environments[default]
StoreSignInSession(onex_home=Path(sys.argv[1])).save(
    ModelSignInSession(
        environment=env.name,
        issuer=env.issuer,
        client_id=env.client_id,
        email="fixture@example.test",
        subject="fixture-subject",
        token_endpoint=env.issuer + "/protocol/openid-connect/token",
        revocation_endpoint=env.issuer + "/protocol/openid-connect/revoke",
        access_token=SecretStr("fixture-access"),
        refresh_token=SecretStr("fixture-refresh"),
        access_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
)
"""


# Types /update into the installed onex TUI, headless, and prints as JSON whether
# it asked to update (answered "n", so nothing changes) and every line it wrote.
_TUI_UPDATE = """
import asyncio
import json
import sys

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)


async def main():
    app = cli_tui.OnexTui(runner=HandlerOnexCommand())
    writes = []
    original = app._write

    def spy(renderable, *args, **kwargs):
        writes.append(str(getattr(renderable, "plain", renderable)))
        return original(renderable, *args, **kwargs)

    app._write = spy
    asked = False
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause(8.0)
        before = len(writes)
        for key in "/update":
            await pilot.press({"/": "slash"}.get(key, key))
        await pilot.press("enter")
        for _ in range(240):
            await pilot.pause(0.5)
            if isinstance(app.screen, cli_tui.UpdateScreen):
                asked = True
                await pilot.press("n")
                continue
            running = [w for w in app.workers if w.group == "update" and not w.is_finished]
            if len(writes) > before and not running:
                break
        answer = writes[before:]
    print(json.dumps({"asked": asked, "wrote": answer}))
    return 0 if len(answer) > 1 else 1


sys.exit(asyncio.run(main()))
"""


def _text(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    return raw if isinstance(raw, str) else raw.decode("utf-8", errors="replace")


def _step(
    name: str,
    argv: list[str],
    env: dict[str, str],
    *,
    cwd: Path,
    script: str | None = None,
    timeout: int = 1800,
) -> dict[str, object]:
    """Run one command and record it; a timeout is recorded, never raised."""
    started = time.monotonic()
    timed_out = False
    try:
        done = subprocess.run(
            argv,
            input=script,
            stdin=None if script is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
            cwd=cwd,
            timeout=timeout,
            check=False,
        )
        returncode, out, err = done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode, out, err = -1, _text(exc.stdout), _text(exc.stderr)
    return {
        "name": name,
        "argv": argv,
        "returncode": returncode,
        "seconds": time.monotonic() - started,
        "stdout": out,
        "stderr": err,
        "timed_out": timed_out,
    }


def _path_without_uv_and_onex() -> str:
    """The caller's PATH without a uv or onex of its own, so the installer
    must fetch and verify its own uv and install beside nothing."""
    return os.pathsep.join(
        entry
        for entry in os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep)
        if entry
        and not any(
            (Path(entry) / name).exists() for name in ("uv", "onex", "omni-agent")
        )
    )


def _install(url: str, env: dict[str, str], home: Path, name: str) -> dict[str, object]:
    """The install line, ``curl -fsSL <url> | bash``; the fetch counts in the time."""
    started = time.monotonic()
    fetched = subprocess.run(
        ["curl", "-fsSL", url],
        capture_output=True,
        text=True,
        errors="replace",
        env=env,
        cwd=home,
        timeout=120,
        check=False,
    )
    if fetched.returncode != 0:
        return {
            "name": name,
            "argv": ["curl", "-fsSL", url],
            "returncode": fetched.returncode,
            "seconds": time.monotonic() - started,
            "stdout": fetched.stdout,
            "stderr": fetched.stderr,
            "timed_out": False,
        }
    step = _step(
        name, ["/bin/bash", "-s"], env, cwd=home, script=fetched.stdout, timeout=1800
    )
    step["seconds"] = time.monotonic() - started
    step["install_line"] = f"curl -fsSL {url} | bash"
    return step


@pytest.mark.e2e
@pytest.mark.release_proof
def test_install_recording_ac35(tmp_path: Path) -> None:
    """Install, onex, update, /update, dry-run uninstall, uninstall, install again."""
    target = os.environ.get("ONEX_TEST_AC35_RESULT")
    if not target:
        pytest.skip(
            "AC35 recording requires ONEX_TEST_AC35_RESULT, the result file path"
        )
    url = os.environ.get("ONEX_TEST_AC35_INSTALL_LINE_URL", DEFAULT_INSTALL_URL)

    home = tmp_path / "home"
    home.mkdir()
    env = {
        "HOME": str(home),
        "PATH": _path_without_uv_and_onex(),
        "SHELL": "/bin/bash",
    }
    onex = home / ".local" / "bin" / "onex"
    tool_python = (
        home / ".local" / "share" / "uv" / "tools" / "omninode-onex" / "bin" / "python"
    )

    steps: list[dict[str, object]] = []
    steps.append(_install(url, env, home, "install"))
    version = _step(
        "onex_version", [str(onex), "--version"], env, cwd=home, timeout=120
    )
    steps.append(version)
    # Stored whether or not the install worked, so the record shows what failed.
    steps.append(
        _step(
            "store_test_sign_in",
            [str(tool_python), "-c", _STORE_TEST_SIGN_IN, str(home / ".onex")],
            env,
            cwd=home,
            timeout=120,
        )
    )
    steps.append(_step("onex", [str(onex)], env, cwd=home, timeout=120))
    steps.append(_step("onex_update", [str(onex), "update", "--yes"], env, cwd=home))
    tui_update = _step(
        "onex_tui_update",
        [str(tool_python), "-c", _TUI_UPDATE],
        env,
        cwd=home,
        timeout=300,
    )
    steps.append(tui_update)
    steps.append(
        _step(
            "onex_uninstall_dry_run",
            [str(onex), "uninstall", "--dry-run"],
            env,
            cwd=home,
        )
    )
    kept_by_dry_run = onex.exists()
    steps.append(
        _step("onex_uninstall", [str(onex), "uninstall", "--yes"], env, cwd=home)
    )
    steps.append(_install(url, env, home, "install_again"))

    by_name = {str(s["name"]): s for s in steps}
    result = {
        "platform_system": platform.system(),
        "platform_machine": platform.machine(),
        "install_line": f"curl -fsSL {url} | bash",
        "installed_version": str(version["stdout"]).strip(),
        "dry_run_left_onex_in_place": kept_by_dry_run,
        "total_seconds": sum(float(str(s["seconds"])) for s in steps),
        "steps": steps,
    }
    out = Path(target)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    assert by_name["install"]["returncode"] == 0, by_name["install"]["stderr"]
    assert version["returncode"] == 0, version["stderr"]
    assert by_name["store_test_sign_in"]["returncode"] == 0, by_name[
        "store_test_sign_in"
    ]["stderr"]
    assert tui_update["returncode"] == 0, (tui_update["stdout"], tui_update["stderr"])
    wrote = json.loads(str(tui_update["stdout"]).strip().splitlines()[-1])["wrote"]
    assert any(_UPDATE_ANSWER.match(line) for line in wrote[1:]), wrote
    assert kept_by_dry_run, "onex uninstall --dry-run removed onex"
    assert by_name["install_again"]["returncode"] == 0, by_name["install_again"][
        "stderr"
    ]
