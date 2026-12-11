# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation-check-probe unit starts its program through the host store reader (OMN-27054, umbrella OMN-24239).

Operator rulings 2026-12-08T13:10:12Z and 13:15:15Z: every host env file moves into the settings store. The reader
(omnibase_infra#6592, ``runtime_host_store_env.py``) signs in with the host's bootstrap identity, reads each named store
key and starts the program only when every name answers. These tests render the tracked unit, run its ExecStart words
with a stand-in for the reader that keeps its command contract, and assert names only, never a value.
"""

from __future__ import annotations

import json
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.conftest import (
    installer_default_overlays_root as installer_default_overlays_root,
)
from tests.nodes.node_host_installer_registry_units import (
    test_delegation_check_probe_bus_env as probe,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit

LOGIN_NAMES = (
    "INFISICAL_ADDR",
    "INFISICAL_CLIENT_ID",
    "INFISICAL_CLIENT_SECRET",
    "INFISICAL_ENVIRONMENT_SLUG",
    "INFISICAL_PROJECT_ID",
)
HOST_PREFIX = "HOST1_DELEGATION_CHECK_PROBE_"


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


# A stand-in for runtime_host_store_env.py that keeps its command contract: it reads ``NAME=KEY`` words, asks the
# "store" (a JSON file of answered keys, names only) for each key, prints nothing and starts the command after ``--`` only
# when every key answers, else exits 1 before anything starts.
FAKE_READER = """\
import json, os, subprocess, sys
argv = sys.argv[1:]
own, command = argv[: argv.index("--")], argv[argv.index("--") + 1 :]
answered = set(json.load(open(os.environ["FAKE_STORE_ANSWERS"])))
asked = {w.split("=")[0]: w.split("=")[1] for w in own[1:] if "=" in w and not w.startswith("--")}
missing = [k for k in asked.values() if k not in answered]
if missing:
    sys.stderr.write("HOST_STORE_ENV_FAILED " + ",".join(missing) + "\\n")
    sys.exit(1)
sys.exit(subprocess.run(command, env={**os.environ, **{n: "set" for n in asked}}).returncode)
"""


def _install(tmp_path: Path) -> tuple[str, str, list[str]]:
    path, revision = probe._checkout(tmp_path)
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=probe.UNIT,
            mode="install",
            host_name="host1",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={},
            workspace_config_root=str(tmp_path / "config-root"),
            marketplace_root=str(tmp_path / "market"),
        )
    )
    service = tmp_path / "home/.config/systemd/user" / f"{probe.LABEL}.service"
    text = service.read_text(encoding="utf-8") if service.exists() else ""
    line = next((x for x in text.splitlines() if x.startswith("ExecStart=")), "")
    return result.status, text, shlex.split(line.removeprefix("ExecStart="))


def _run_exec(tmp_path: Path, unanswered: frozenset[str]) -> tuple[int, str, str]:
    """Run the unit's ExecStart with a stand-in reader and a fake ``uv``; return (exit, names set, stderr)."""
    status, _text, words = _install(tmp_path)
    assert status == "success"
    reader = Path(words[1])
    assert reader.name == "runtime_host_store_env.py"
    reader.parent.mkdir(parents=True, exist_ok=True)
    reader.write_text(FAKE_READER, encoding="utf-8")
    asked = [w.split("=")[1] for w in words[: words.index("--")] if "=" in w]
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps([k for k in asked if k not in unanswered]))
    marker = tmp_path / "started"
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir(parents=True, exist_ok=True)
    uv.write_text(
        "#!/bin/sh\nfor n in " + " ".join(LOGIN_NAMES) + '; do eval "v=\\${$n:-}"; '
        f'[ -n "$v" ] && printf "%s " "$n" >> {marker}; done\n',
        encoding="utf-8",
    )
    uv.chmod(uv.stat().st_mode | stat.S_IXUSR)
    at = words.index("--")
    command = [*words[: at + 1], str(uv)]
    done = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        env={"FAKE_STORE_ANSWERS": str(answers), "PATH": "/usr/bin:/bin"},
    )
    return (
        done.returncode,
        marker.read_text() if marker.exists() else "not-started",
        done.stderr,
    )


def test_the_tracked_unit_names_store_keys_and_no_env_file() -> None:
    unit = load_units()[probe.UNIT]
    assert "environment_file" not in unit
    assert sorted(unit["store_environment"]["names"]) == sorted(LOGIN_NAMES)


def test_the_rendered_service_has_no_environment_file_line(tmp_path: Path) -> None:
    status, text, words = _install(tmp_path)
    assert status == "success"
    assert "EnvironmentFile" not in text
    assert words[1].endswith("/runtime_host_store_env.py")
    assert "--" in words


def test_adding_an_environment_file_line_is_refused(tmp_path: Path) -> None:
    unit = load_units()[probe.UNIT] | {"environment_file": ".omnibase/.env"}
    handler = HandlerRegistryUnits(base.Recorder(), units={probe.UNIT: unit})
    path, revision = probe._checkout(tmp_path)
    with pytest.raises(ValueError, match="environment_file"):
        handler.render_systemd(
            base.request(
                tmp_path,
                unit=probe.UNIT,
                host_name="host1",
                project_path=str(path),
                expected_revision=revision,
                path_overrides={},
                marketplace_root=str(tmp_path / "market"),
                workspace_config_root=str(tmp_path / "config-root"),
            ),
            unit,
            path,
            "/usr/bin/uv",
            base.LINUX_PYTHON,
        )


def test_the_program_starts_with_every_name_resolved_from_the_store(
    tmp_path: Path,
) -> None:
    code, started, stderr = _run_exec(tmp_path, frozenset())
    assert code == 0, stderr
    assert sorted(started.split()) == sorted(LOGIN_NAMES)


def test_nothing_starts_when_one_name_is_unanswered(tmp_path: Path) -> None:
    missing = frozenset({f"{HOST_PREFIX}INFISICAL_CLIENT_ID"})
    code, started, stderr = _run_exec(tmp_path, missing)
    assert code != 0
    assert started == "not-started"
    assert "HOST_STORE_ENV_FAILED" in stderr
