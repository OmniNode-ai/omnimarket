# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation-check-probe unit starts its program through the host store reader (OMN-27054, OMN-24239).

Operator rulings 2026-12-08T13:10:12Z and 13:15:15Z: every host env file moves into the settings store. This runs the
rendered ExecStart line itself, with a stand-in for the host store reader (omnibase_infra#6592) that keeps the reader's
contract: it takes the names after the identity file, starts the command after ``--`` with every name set, and starts
nothing, exiting 1, when a name is unanswered. The unit holds no EnvironmentFile line. Names and shapes only, never a value.
"""

from __future__ import annotations

import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.conftest import (  # noqa: F401  (the registry-units overlays-root fixture)
    installer_default_overlays_root,
)
from tests.nodes.node_host_installer_registry_units import (
    test_delegation_check_probe_bus_env as probe,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit

STORE = load_units()[probe.UNIT]["store_environment"]
NAMES = sorted(STORE["names"])

# The stand-in reader: all names or nothing, then the command with the names set (the reader's documented contract).
FAKE_READER = """\
import os, subprocess, sys
argv = sys.argv[1:]
own, command = argv[: argv.index("--")], argv[argv.index("--") + 1 :]
names = [a.split("=")[0] for a in own[1:] if "=" in a and not a.startswith("--")]
open(os.environ["ASKED_FILE"], "w").write(" ".join(sorted(names)))
if os.environ.get("UNANSWERED"):
    sys.stderr.write("HOST_STORE_ENV_FAILED " + os.environ["UNANSWERED"] + "\\n")
    sys.exit(1)
sys.exit(subprocess.run(command, env={**os.environ, **{n: "x" for n in names}}).returncode)
"""


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def _render(tmp_path: Path, unit: dict | None = None) -> str:
    path, revision = probe._checkout(tmp_path)
    service, _timer = HandlerRegistryUnits(
        base.Recorder(), units={probe.UNIT: unit} if unit else None
    ).render_systemd(
        base.request(
            tmp_path,
            unit=probe.UNIT,
            host_name="probehost",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={},
            workspace_config_root=str(tmp_path / "config-root"),
            marketplace_root=str(tmp_path / "market"),
        ),
        unit or load_units()[probe.UNIT],
        path,
        "/usr/bin/uv",
        base.LINUX_PYTHON,
    )
    return service


def _run_exec(tmp_path: Path, unanswered: str = "") -> tuple[int, str, str]:
    """Run the rendered ExecStart with the stand-in reader and a program that records the names it was handed."""
    service = _render(tmp_path)
    line = next(x for x in service.splitlines() if x.startswith("ExecStart="))
    words = shlex.split(line.removeprefix("ExecStart="))
    marker = tmp_path / "started"
    asked = tmp_path / "asked"
    program = tmp_path / "uv"
    program.write_text(
        "#!/bin/sh\nfor n in " + " ".join(NAMES) + '; do eval "v=\\${$n:+set}"; '
        f'printf "%s=%s " "$n" "$v" >> {marker}; done\n',
        encoding="utf-8",
    )
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    reader = tmp_path / "reader.py"
    reader.write_text(FAKE_READER, encoding="utf-8")
    cut = words.index("--")
    command = [sys.executable, str(reader), *words[2:cut], "--", str(program)]
    done = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": "/usr/bin:/bin",
            "ASKED_FILE": str(asked),
            "UNANSWERED": unanswered,
        },
    )
    return (
        done.returncode,
        marker.read_text() if marker.exists() else "not-started",
        asked.read_text() if asked.exists() else "not-asked",
    )


def test_the_program_starts_with_every_name_resolved_from_the_store(
    tmp_path: Path,
) -> None:
    code, started, asked = _run_exec(tmp_path)
    assert code == 0
    assert asked.split() == NAMES
    assert started.split() == [f"{n}=set" for n in NAMES]


def test_nothing_starts_when_the_store_does_not_answer_for_a_name(
    tmp_path: Path,
) -> None:
    code, started, asked = _run_exec(tmp_path, unanswered="INFISICAL_CLIENT_ID")
    assert asked.split() == NAMES  # the reader was asked for every name
    assert code == 1
    assert started == "not-started"


def test_the_rendered_unit_holds_no_environment_file_line(tmp_path: Path) -> None:
    assert "EnvironmentFile" not in _render(tmp_path)


def test_the_unit_fails_when_an_environment_file_line_is_added(tmp_path: Path) -> None:
    unit = dict(load_units()[probe.UNIT], environment_file=".omnibase/.env")
    with pytest.raises(ValueError, match="environment_file"):
        _render(tmp_path, unit)
