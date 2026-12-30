# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation-check-probe unit starts its program through the host store reader (OMN-27054, umbrella OMN-24239).

The c30 probe unit cases (OMN-27057) follow the delegation-check-probe cases below.

Operator rulings 2026-12-08T13:10:12Z and 13:15:15Z: every host env file moves into the settings store. The reader
(omnibase_infra#6592, ``runtime_host_store_env.py``) signs in with the host's bootstrap identity, reads each named store
key and starts the program only when every name answers. These tests render the tracked unit, run its ExecStart words
with a stand-in for the reader that keeps its command contract, and assert names only, never a value.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from omnibase_infra.nodes.node_setup_local_provision_effect import (
    runtime_host_store_env as host_store,
)

from omnimarket.models.model_omnidash_host import ModelOmnidashHostRow
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_omnidash_host_effect.handlers.adapter_omnidash_host_install import (
    load_schedule,
    render_units,
)
from omnimarket.nodes.node_omnidash_host_effect.handlers.adapter_omnidash_host_system import (
    serve_candidate,
)
from tests import test_omnidash_host_effect as dash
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


# --- c30-claude-code-plugin-probe (OMN-27057) ---

C30_UNIT = "c30-claude-code-plugin-probe"
C30_LABEL = "onex-c30-claude-code-plugin-probe"
C30_ENTRY = "src/omnimarket/nodes/node_c30_claude_code_plugin_probe_effect/runtime_c30_probe_tick.py"
C30_OVERRIDES = {"ONEX_SKILL_OVERLAY_ROOTS": "/tmp/unit-roots"}
C30_NAMES = ("CLAUDE_CODE_OAUTH_TOKEN", "ONEX_LEDGER_HOST_NAME")

# A reader that keeps the real one's contract: it answers each NAME=KEY from the keys the test hands it, exits 1 naming the
# names (never a value) when one is unanswered, and otherwise runs the command after "--" with the names set.
C30_FAKE_READER = """\
import os, subprocess, sys
args = sys.argv[3:]
command = args[args.index("--") + 1:]
asked = [a for a in args[: args.index("--")] if "=" in a and not a.startswith("-")]
answered = set(filter(None, os.environ.get("FAKE_STORE_KEYS", "").split(",")))
missing = [a.split("=")[0] for a in asked if a.split("=")[1] not in answered]
if missing:
    sys.stderr.write("unanswered: " + ",".join(missing) + "\\n")
    sys.exit(1)
env = dict(os.environ)
for a in asked:
    env[a.split("=")[0]] = "set"
sys.exit(subprocess.run(command, env=env).returncode)
"""


def _c30_checkout(tmp_path: Path) -> tuple[Path, str]:
    from tests.nodes.node_host_installer_registry_units import (
        test_delegation_check_probe_bus_env as probe,
    )

    return probe._checkout(tmp_path, C30_ENTRY)


def _c30_install(tmp_path: Path, **extra: str) -> tuple[str, str, str]:
    path, revision = _c30_checkout(tmp_path)
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=C30_UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            path_overrides=C30_OVERRIDES,
            workspace_config_root=str(tmp_path / "config-root"),
            marketplace_root=str(tmp_path / "market"),
            **extra,
        )
    )
    service = tmp_path / "home/.config/systemd/user" / f"{C30_LABEL}.service"
    text = service.read_text(encoding="utf-8") if service.exists() else ""
    return result.status, result.stderr, text


def _c30_exec_words(service: str) -> list[str]:
    line = next(x for x in service.splitlines() if x.startswith("ExecStart="))
    return shlex.split(line.removeprefix("ExecStart="))


def test_the_unit_declares_store_keys_and_no_environment_file() -> None:
    unit = load_units()[C30_UNIT]
    assert "environment_file" not in unit
    store = unit["store_environment"]
    assert store["folder"] == "/shared/env"
    assert sorted(store["names"]) == sorted(C30_NAMES)
    assert all(key.startswith("{host_prefix}_") for key in store["names"].values())


def test_the_rendered_service_starts_through_the_reader_with_no_env_file(
    tmp_path: Path,
) -> None:
    status, error, service = _c30_install(tmp_path, host_name="testhost")
    assert status == "success", error
    assert "EnvironmentFile" not in service
    words = _c30_exec_words(service)
    assert words[0] == "/usr/bin/python3"
    assert words[1].endswith("/runtime_host_store_env.py")
    separator = words.index("--")
    asked = {w.split("=")[0]: w.split("=")[1] for w in words[:separator] if "=" in w}
    assert sorted(asked) == sorted(C30_NAMES)
    assert all(key.startswith("TESTHOST_") for key in asked.values())
    assert words[separator + 1].endswith("/uv")


def test_an_install_naming_no_host_is_refused_before_a_unit_is_written(
    tmp_path: Path,
) -> None:
    status, error, service = _c30_install(tmp_path)
    assert status != "success"
    assert "host_name" in error
    assert service == ""


def test_an_environment_file_line_added_to_the_unit_is_refused(tmp_path: Path) -> None:
    unit = load_units()[C30_UNIT] | {"environment_file": ".config/onex/c30.env"}
    handler = HandlerRegistryUnits(base.Recorder(), units={C30_UNIT: unit})
    path, revision = _c30_checkout(tmp_path)
    with pytest.raises(ValueError, match="environment_file"):
        handler.render_systemd(
            base.request(
                tmp_path,
                unit=C30_UNIT,
                host_name="testhost",
                project_path=str(path),
                expected_revision=revision,
                path_overrides=C30_OVERRIDES,
                marketplace_root=str(tmp_path / "market"),
                workspace_config_root=str(tmp_path / "config-root"),
            ),
            unit,
            path,
            "/usr/bin/uv",
            base.LINUX_PYTHON,
        )


@pytest.mark.parametrize(
    ("answered", "starts"),
    [
        (
            [
                "TESTHOST_C30_PROBE_CLAUDE_CODE_OAUTH_TOKEN",
                "TESTHOST_C30_PROBE_ONEX_LEDGER_HOST_NAME",
            ],
            True,
        ),
        (["TESTHOST_C30_PROBE_CLAUDE_CODE_OAUTH_TOKEN"], False),
        ([], False),
    ],
)
def test_the_program_starts_only_when_every_name_is_answered(
    tmp_path: Path, answered: list[str], starts: bool
) -> None:
    status, error, service = _c30_install(tmp_path, host_name="testhost")
    assert status == "success", error
    words = _c30_exec_words(service)
    reader = Path(words[1])
    reader.parent.mkdir(parents=True, exist_ok=True)
    reader.write_text(C30_FAKE_READER, encoding="utf-8")
    reader.chmod(reader.stat().st_mode | stat.S_IXUSR)
    marker = tmp_path / "program-ran"
    separator = words.index("--")
    command = [
        sys.executable,
        str(reader),
        *words[2:separator],
        "--",
        sys.executable,
        "-c",
        "import os,sys;open(sys.argv[1],'w').write(str(sorted(k for k in ('CLAUDE_CODE_OAUTH_TOKEN',) if k in os.environ)))",
        str(marker),
    ]
    done = subprocess.run(
        command,
        env={**os.environ, "FAKE_STORE_KEYS": ",".join(answered)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert marker.exists() is starts
    assert (done.returncode == 0) is starts
    if starts:
        assert "CLAUDE_CODE_OAUTH_TOKEN" in marker.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# OMN-27050: the omnidash serve unit starts through the reader, no env file.
# --------------------------------------------------------------------------

_DASH_NAMES = ("OMNIDASH_DATA_SOURCE", "OMNIDASH_SECRET_STORE_PATH")
_DASH_IDENTITY = (
    "INFISICAL_ADDR=http://store.invalid:8880\n"
    "INFISICAL_PROJECT_ID=00000000-0000-4000-8000-000000000000\n"
    "INFISICAL_ENVIRONMENT_SLUG=dev\n"
    "INFISICAL_CLIENT_ID=synthetic-id\n"
    "INFISICAL_CLIENT_"
    "SECRET=placeholder\n"
)


def _dash_row(tmp_path: Path, **extra: object) -> ModelOmnidashHostRow:
    values: dict[str, object] = {
        "mode": "serve",
        "serve_ref": "a" * 40,
        "store_names": list(_DASH_NAMES),
        "registry_root": str(tmp_path / "registry"),
    }
    values.update(extra)
    return dash.row(tmp_path, **values)


def _dash_service(tmp_path: Path) -> str:
    return render_units(
        load_schedule(),
        _dash_row(tmp_path),
        overlay_path=tmp_path / "o.yaml",
        home=tmp_path / "home",
    )[0]


def _dash_exec_words(service: str) -> list[str]:
    (line,) = [x for x in service.splitlines() if x.startswith("ExecStart=")]
    return shlex.split(line.removeprefix("ExecStart="))


def test_the_omnidash_unit_declares_no_environment_file(tmp_path: Path) -> None:
    service = _dash_service(tmp_path)
    assert "EnvironmentFile" not in service
    assert ".declared.env" not in service


def test_the_omnidash_unit_names_its_settings_as_store_keys(tmp_path: Path) -> None:
    schedule = load_schedule()
    words = _dash_exec_words(_dash_service(tmp_path))
    assert words[0] == schedule.store_interpreter
    assert words[1] == f"{tmp_path}/registry/{schedule.store_reader}"
    assert words[1].endswith("/runtime_host_store_env.py")
    assert words[2] == f"{tmp_path}/home/{schedule.store_identity_file}"
    split = words.index("--")
    assert words[3:split] == [
        "--folder",
        "/shared/env",
        "--timeout-seconds",
        "10",
        *(f"{name}=HOST_A_OMNIDASH_{name}" for name in _DASH_NAMES),
    ]
    assert words[split + 1].endswith(f"/{schedule.serve_runner}")
    assert words[split + 2 :] == [schedule.serve_entry]


def test_the_omnidash_unit_starts_nothing_when_a_name_is_unanswered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The rendered ExecStart words, run through the reader the unit names."""
    words = _dash_exec_words(_dash_service(tmp_path))
    identity = tmp_path / "bootstrap.env"
    identity.write_text(_DASH_IDENTITY, encoding="utf-8")
    argv = [str(identity), *words[3:]]
    held = {f"HOST_A_OMNIDASH_{name}": f"synthetic-{name}" for name in _DASH_NAMES}
    started: list[dict[str, str]] = []

    def call(
        method: str,
        url: str,
        headers: object,
        body: bytes | None,
        timeout: float,
    ) -> dict[str, object]:
        if url.endswith("/api/v1/auth/universal-auth/login"):
            return {"access" + "Token": "t"}
        key = url.split("/api/v3/secrets/raw/", 1)[1].split("?", 1)[0]
        if key not in held:
            raise OSError("store answered HTTP 404")
        return {"secret": {"secretKey": key, "secretValue": held[key]}}

    def execute(command: object, environ: dict[str, str]) -> int:
        started.append(dict(environ))
        return 0

    monkeypatch.setattr(host_store, "_call", call)
    monkeypatch.setattr(host_store, "_exec", execute)
    assert host_store.main(argv, environ={}) == 0
    assert started == [{name: f"synthetic-{name}" for name in _DASH_NAMES}]
    assert "synthetic-OMNIDASH" not in capsys.readouterr().err

    started.clear()
    del held["HOST_A_OMNIDASH_OMNIDASH_DATA_SOURCE"]
    assert host_store.main(argv, environ={}) == 1
    assert started == []
    assert "HOST_A_OMNIDASH_OMNIDASH_DATA_SOURCE" in capsys.readouterr().err


def test_the_omnidash_health_candidate_starts_through_the_reader_on_the_scratch_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A candidate with no settings would fail every health check and freeze the served build."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    schedule = load_schedule()
    argv, env = serve_candidate(_dash_row(tmp_path), schedule, tmp_path / "build")
    unit = _dash_exec_words(_dash_service(tmp_path))
    split = unit.index("--")
    assert argv[: split + 1] == unit[: split + 1]
    assert argv[split + 1 :] == [
        str(tmp_path / "build" / schedule.serve_runner),
        schedule.serve_entry,
    ]
    assert env["PORT"] == "18081"


@pytest.mark.parametrize(
    ("extra", "refusal"),
    [
        ({"env_files": ["/srv/a.env"]}, "store_names replace env_files"),
        ({"env": {"OMNIDASH_DATA_SOURCE": "http"}}, "store_names replace env_files"),
        ({"registry_root": ""}, "registry_root"),
        ({"store_names": ["A", "A"]}, "twice"),
        ({"store_names": ["PORT"]}, "row's port"),
        ({"store_names": ["a=b"]}, "malformed"),
    ],
)
def test_an_omnidash_store_row_that_could_carry_a_file_or_value_is_refused(
    tmp_path: Path, extra: dict[str, object], refusal: str
) -> None:
    with pytest.raises(ValueError, match=refusal):
        _dash_row(tmp_path, **extra)
