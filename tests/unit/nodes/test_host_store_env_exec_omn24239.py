# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The C30 probe unit reads its settings from the settings store through the host store reader (OMN-27057).

Operator rulings 2026-12-08T13:10:12Z and 13:15:15Z: every host env file moves into the settings store. The unit names
its settings as store keys, starts its program through the host store reader (runtime_host_store_env.py),
holds no EnvironmentFile line, and starts nothing when the store does not answer for a name.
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
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

UNIT = "c30-claude-code-plugin-probe"
NAME = "CLAUDE_CODE_OAUTH_TOKEN"
READER = load_units()[UNIT]["store_settings"]["reader"]
IDENTITY = load_units()[UNIT]["store_settings"]["identity_file"]

pytestmark = pytest.mark.unit


def _request(tmp_path: Path):
    return base.request(
        tmp_path,
        unit=UNIT,
        path_overrides={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "skill-roots")},
    )


def _render(
    tmp_path: Path, uv: str = "/usr/bin/uv", python: str = base.LINUX_PYTHON
) -> str:
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        _request(tmp_path),
        load_units()[UNIT],
        tmp_path / "omni",
        uv,
        python,
    )
    return service


def _exec_words(service: str) -> list[str]:
    line = next(x for x in service.splitlines() if x.startswith("ExecStart="))
    return shlex.split(line.removeprefix("ExecStart="))


def test_the_unit_names_its_settings_as_store_keys_and_no_env_file() -> None:
    unit = load_units()[UNIT]
    assert "environment_file" not in unit
    store = unit["store_settings"]
    assert store["names"] == [NAME]
    assert store["folder"] == "/shared/env"


def test_the_rendered_service_has_no_environment_file_and_starts_through_the_reader(
    tmp_path: Path,
) -> None:
    service = _render(tmp_path)
    assert "EnvironmentFile" not in service
    words = _exec_words(service)
    assert words[:2] == ["/bin/sh", "-c"]
    script = words[2]
    assert f"{tmp_path}/omni/{READER}" in script
    assert f"{tmp_path}/home/{IDENTITY}" in script
    assert "--folder /shared/env" in script
    assert NAME in script
    assert "--project" in script
    assert "omnimarket.nodes.node_c30_claude_code_plugin_probe_effect" in script
    assert "__" not in service.replace("__init__", "")


def _fake(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run_exec(tmp_path: Path, reader_body: str) -> tuple[int, str]:
    marker = tmp_path / "started"
    uv = tmp_path / "bin" / "uv"
    _fake(
        uv,
        f'#!/bin/sh\nprintf "%s" "${{{NAME}:+set}}" > {marker}\n',
    )
    _fake(tmp_path / "omni" / READER, reader_body)
    words = _exec_words(_render(tmp_path, uv=str(uv), python=sys.executable))
    # systemd reads $$ as a literal dollar; the script is run as the shell will see it.
    script = words[2].replace("$$", "$")
    done = subprocess.run(
        ["/bin/sh", "-c", script], capture_output=True, text=True, check=False
    )
    return done.returncode, marker.read_text() if marker.exists() else "not-started"


def test_the_program_starts_with_the_name_resolved_from_the_store(
    tmp_path: Path,
) -> None:
    # The fake reader stands in for the store: it prints the export line the real reader prints.
    code, started = _run_exec(
        tmp_path,
        f"print(\"export {NAME}='a value with spaces'\")\n",
    )
    assert (code, started) == (0, "set")


def test_nothing_starts_when_the_store_does_not_answer_for_a_name(
    tmp_path: Path,
) -> None:
    asked = tmp_path / "asked"
    code, started = _run_exec(
        tmp_path,
        "import sys\n"
        f"open({str(asked)!r}, 'w').write(' '.join(sys.argv))\n"
        f"sys.stderr.write('HOST_STORE_ENV_FAILED {NAME}\\n')\n"
        "sys.exit(1)\n",
    )
    assert (
        NAME in asked.read_text()
    )  # the reader was asked: the program stopped on its answer
    assert code == 1
    assert started == "not-started"


def test_a_unit_declaring_both_an_env_file_and_store_settings_is_refused(
    tmp_path: Path,
) -> None:
    unit = dict(load_units()[UNIT], environment_file=".config/onex/x.env")
    with pytest.raises(ValueError, match="store_settings"):
        HandlerRegistryUnits(base.Recorder()).render_systemd(
            _request(tmp_path),
            unit,
            tmp_path / "omni",
            "/usr/bin/uv",
            base.LINUX_PYTHON,
        )
