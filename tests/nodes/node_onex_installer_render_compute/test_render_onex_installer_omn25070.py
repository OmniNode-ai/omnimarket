# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_onex_installer_render_compute (OMN-25070).

Failure modes each test catches: a placeholder left in the released script or a
pinned value not substituted; a checksum table missing a platform or carrying a
malformed digest; an onex version pinned in the script, which reads the latest
from the package index since amendment 6 (2026-12-08); a Python or launcher
value that would produce a broken install line; an unknown field slipping through; the published sha256
not matching the script; and the runtime command writing a script for an
invalid request.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pty
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_onex_installer_render_compute.handlers.handler_onex_installer_render import (
    HandlerOnexInstallerRender,
)
from omnimarket.nodes.node_onex_installer_render_compute.models.model_onex_installer import (
    UV_TARGETS,
    ModelOnexInstallerRequest,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
REQUEST_FILE = REPO_ROOT / "packages" / "omninode-onex" / "installer.json"
RUNTIME = (
    "omnimarket.nodes.node_onex_installer_render_compute.runtime_onex_installer_render"
)


def _request_data() -> dict[str, Any]:
    data = json.loads(REQUEST_FILE.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


@pytest.mark.unit
def test_render_substitutes_every_pinned_value() -> None:
    data = _request_data()
    result = HandlerOnexInstallerRender().handle(
        ModelOnexInstallerRequest.model_validate(data)
    )
    script = result.script
    assert script.startswith("#!/usr/bin/env bash\n")
    assert "version" not in data
    assert all(f"@{name}@" not in script for name in ("PACKAGE", "PYTHON", "LAUNCHERS"))
    assert 'ONEX_VERSION=""' in script
    assert f'ONEX_PACKAGE="{data["package"]}"' in script
    assert f'ONEX_LAUNCHERS="{" ".join(data["launchers"])}"' in script
    assert f'UV_VERSION="{data["uv_version"]}"' in script
    # The URLs come from the request, never from a literal in the handler.
    assert f'UV_DEFAULT_BASE_URL="{data["uv_download_base_url"]}"' in script
    assert f'SUPPORT_URL="{data["support_url"]}"' in script
    assert f'INDEX_DEFAULT_URL="{data["index_url"]}"' in script
    assert f'DOCS_URL="{data["docs_url"]}"' in script
    assert f'INSTALL_URL="{data["install_url"]}"' in script
    names = ("UV_DOWNLOAD_BASE_URL", "SUPPORT_URL", "INDEX_URL", "DOCS_URL")
    assert all(f"@{name}@" not in script for name in (*names, "INSTALL_URL"))
    for target in UV_TARGETS:
        assert f'{target}) echo "{data["uv_sha256"][target]}" ;;' in script
    assert result.sha256 == hashlib.sha256(script.encode("utf-8")).hexdigest()
    assert 'main "$@"' in script.rstrip().splitlines()[-1]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("python", "python3"),
        ("package", "Bad Name"),
        ("launchers", []),
        ("launchers", ["onex", "onex"]),
        ("launchers", ["onex", "$(id)"]),
        ("uv_version", "latest"),
        ("uv_download_base_url", "http://github.com/astral-sh/uv/releases/download"),
        ("uv_download_base_url", 'https://github.com/x"; rm -rf ~; echo "'),
        ("uv_download_base_url", "https://github.com/astral-sh/uv/releases/download/"),
        ("support_url", "https://omninode.ai/$(id)"),
        ("support_url", "omninode.ai"),
        ("index_url", "http://pypi.org/pypi"),
        ("docs_url", "https://dev.omninode.ai/docs/"),
        ("install_url", "https://dev.omninode.ai/$(id)"),
    ],
)
def test_a_malformed_value_is_refused(field: str, value: object) -> None:
    data = _request_data()
    data[field] = value
    with pytest.raises(ValidationError):
        ModelOnexInstallerRequest.model_validate(data)


@pytest.mark.unit
def test_a_missing_platform_checksum_is_refused() -> None:
    data = _request_data()
    del data["uv_sha256"]["x86_64-apple-darwin"]
    with pytest.raises(ValidationError, match="must name exactly"):
        ModelOnexInstallerRequest.model_validate(data)


@pytest.mark.unit
def test_a_malformed_checksum_is_refused() -> None:
    data = _request_data()
    data["uv_sha256"]["aarch64-unknown-linux-gnu"] = "ABC"
    with pytest.raises(ValidationError, match="64 lowercase hex"):
        ModelOnexInstallerRequest.model_validate(data)


@pytest.mark.unit
def test_an_unknown_field_is_refused() -> None:
    data = _request_data()
    data["pinned"] = "0.0.3"
    with pytest.raises(ValidationError):
        ModelOnexInstallerRequest.model_validate(data)


@pytest.mark.unit
@pytest.mark.parametrize(
    "version", ['0.0.3"; rm -rf ~; "', "0.0.3 0.0.4", "$(id)", "v0.0.3", ""]
)
def test_a_pinned_version_that_is_not_a_release_is_refused(version: str) -> None:
    """The APR pin is written into the script, so it must be a plain release version."""
    data = _request_data()
    data["version"] = version
    with pytest.raises(ValidationError):
        ModelOnexInstallerRequest.model_validate(data)


@pytest.mark.unit
def test_only_a_pinned_request_writes_a_default_version() -> None:
    """AC28: the onex request pins nothing; the APR packaging (OMN-25636) pins its wheel."""
    data = _request_data()
    unpinned = HandlerOnexInstallerRender().handle(
        ModelOnexInstallerRequest.model_validate(data)
    )
    assert 'ONEX_VERSION=""\n' in unpinned.script
    pinned = HandlerOnexInstallerRender().handle(
        ModelOnexInstallerRequest.model_validate({**data, "version": "0.4.327"})
    )
    assert 'ONEX_VERSION="0.4.327"\n' in pinned.script
    assert "@PINNED_VERSION@" not in pinned.script + unpinned.script


@pytest.mark.unit
def test_runtime_writes_the_script_and_refuses_a_bad_request() -> None:
    good = subprocess.run(
        [sys.executable, "-m", RUNTIME],
        input=REQUEST_FILE.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert good.returncode == 0, good.stderr
    expected = HandlerOnexInstallerRender().handle(
        ModelOnexInstallerRequest.model_validate(_request_data())
    )
    assert good.stdout == expected.script

    bad = _request_data()
    bad["python"] = "latest"
    refused = subprocess.run(
        [sys.executable, "-m", RUNTIME],
        input=json.dumps(bad),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert refused.returncode == 2
    assert refused.stdout == ""
    assert "invalid onex installer request" in refused.stderr


@pytest.mark.unit
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("uv_version", "0.13.8\n"),
        ("uv_min_version", "0.8.0\n"),
        ("python", "3.12\n"),
        ("package", "omninode-onex\n"),
        ("launchers", ["onex\n"]),
        ("version", "0.0.4\n"),
    ],
)
def test_a_value_with_a_trailing_newline_is_refused(field: str, value: Any) -> None:
    """Review w3-rev9: `$` in a Python pattern also matches before a final
    newline, so "0.13.8\\n" passed. Each written-in value must match whole."""
    data = _request_data()
    data[field] = value
    with pytest.raises(ValidationError):
        ModelOnexInstallerRequest.model_validate(data)


@pytest.mark.unit
def test_a_checksum_with_a_trailing_newline_is_refused() -> None:
    """The same `$` gap in the sha256 pattern: a digest ending in a newline passed."""
    data = _request_data()
    target = next(iter(data["uv_sha256"]))
    data["uv_sha256"][target] = data["uv_sha256"][target] + "\n"
    with pytest.raises(ValidationError):
        ModelOnexInstallerRequest.model_validate(data)


@pytest.mark.unit
@pytest.mark.parametrize(
    "field",
    ["uv_download_base_url", "index_url", "docs_url", "install_url", "support_url"],
)
def test_a_url_with_a_trailing_newline_is_refused(field: str) -> None:
    """The same `$` gap in the https URL pattern, for each URL written into the script."""
    data = _request_data()
    data[field] = data[field] + "\n"
    with pytest.raises(ValidationError):
        ModelOnexInstallerRequest.model_validate(data)


_AT_A_TERMINAL = """
import fcntl, os, signal, sys, termios
signal.signal(signal.SIGINT, signal.SIG_DFL)
fcntl.ioctl(1, termios.TIOCSCTTY, 0)
os.execv(sys.argv[1], sys.argv[1:])
"""


@pytest.mark.unit
@pytest.mark.parametrize(
    ("held", "call"), [("dd", "set_typed typed 32"), ("stty", "read_key")]
)
def test_ctrl_c_stops_a_menu_at_once(tmp_path: Path, held: str, call: str) -> None:
    """OMN-26620 AC228. bash can lose a ctrl+c while it waits for a program in the
    foreground that ends by itself, and a menu starts such programs five times a
    second. Hold one open and interrupt bash alone: it must stop at once."""
    request = ModelOnexInstallerRequest.model_validate_json(REQUEST_FILE.read_text())
    text, called, _ = (
        HandlerOnexInstallerRender().handle(request).script.rpartition('\nmain "$@"')
    )
    assert called
    started = tmp_path / "started"
    program = tmp_path / held
    program.write_text(f'#!/bin/sh\n: >"{started}"\nexec sleep 20\n')
    program.chmod(0o755)
    script = tmp_path / "menu.sh"
    script.write_text(
        f"{text}\nset_look\nmake_tmp\ntrap cleanup EXIT\ntrap on_interrupt INT TERM HUP\n"
        f'start_log\nPATH="{tmp_path}:$PATH"\n{call}\n'
    )
    screen, inside = pty.openpty()
    run = subprocess.Popen(
        [sys.executable, "-c", _AT_A_TERMINAL, "/bin/bash", str(script)],
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "TERM": "xterm-256color"},
        stdin=inside,
        stdout=inside,
        stderr=inside,
        start_new_session=True,
    )
    os.close(inside)
    try:
        until = time.monotonic() + 15
        while not started.exists() and time.monotonic() < until:
            time.sleep(0.01)
        assert started.exists(), f"{held} was never started"
        os.kill(run.pid, signal.SIGINT)
        assert run.wait(timeout=10) == 130
    finally:
        # The held program is still there; it shares the group of bash.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(run.pid, signal.SIGKILL)
        run.wait(5)
        os.close(screen)
