# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one end-to-end test of the stack gives Docker only names of its own (OMN-26620, AC253).

Failure mode: that test starts and removes a real stack where Docker runs. It copies the
shipped compose file and gives the copy new names. When one name is missed, when the shipped
file gets a volume that the copy does not rename, or when the shell of the person who runs it
names another project, it starts, stops or empties a stack that is not its own.

So the test runs here against a stand-in for ``docker``, the only program on PATH, which keeps
what a stack would leave and writes down each command with its project and volumes.

Not seen: names of networks and containers, folders of the computer that a service mounts, and
what docker compose reads from an env file or from ``COMPOSE_FILE``.
"""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_OWN = "onex-e2e-"
_E2E = (
    "tests.e2e.node_onex_setup_effect.test_onex_stack_data_kept_and_reset_real_docker"
)

_DOCKER = """#!{python}
import json, os, pathlib, sys
import yaml

here = pathlib.Path({here!r})
state = here / "volumes.json"
kept = json.loads(state.read_text()) if state.exists() else {{}}
given = sys.argv[1:]
call = {{"command": " ".join(given), "projects": [], "volumes": [], "reads": False}}
VALUES = "-f --file -p --project-name --project-directory --profile --env-file --ansi --parallel --progress"


def compose(rest):
    project, files = os.environ.get("COMPOSE_PROJECT_NAME"), []
    while rest[0].startswith("-"):
        option, has_value, value = rest.pop(0).partition("=")
        if option in VALUES.split() and not has_value:
            value = rest.pop(0)
        if option in ("-p", "--project-name"):
            project = value
        elif option in ("-f", "--file"):
            files.append(value)
    verb = rest[0]
    if verb == "version":
        call["reads"] = True
        return
    docs = [yaml.safe_load(pathlib.Path(file).read_text()) for file in files]
    for doc in docs[::-1]:
        project = project or doc.get("name")
    if project is None:
        return
    call["projects"] = [project]
    for doc in docs:
        for key, volume in (doc.get("volumes") or {{}}).items():
            volume = volume or {{}}
            plain = key if volume.get("external") else project + "_" + key
            call["volumes"].append(volume.get("name") or plain)
    if verb == "up":
        kept[project] = call["volumes"]
    elif verb == "down" and "--volumes" in rest:
        kept.pop(project, None)
    elif verb == "exec" and "SELECT note" in given[-1]:
        print("before stop")


try:
    if given[0] == "compose":
        compose(given[1:])
    elif given[0] in ("info", "version", "ps"):
        call["reads"] = True
    elif given[:2] == ["volume", "ls"]:
        call["reads"] = True
        print("\\n".join(kept.get(given[-1].rpartition("=")[2], [])))
finally:  # also a command that it cannot read
    state.write_text(json.dumps(kept))
    with (here / "calls.jsonl").open("a") as calls:
        calls.write(json.dumps(call) + "\\n")
"""

_Run = Callable[[], tuple[list[dict[str, Any]], AssertionError | None]]


@pytest.fixture
def docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The stand-in, alone on PATH, in a shell that names the shipped project."""
    here = tmp_path / "docker"
    here.mkdir()
    program = here / "docker"
    program.write_text(_DOCKER.format(python=sys.executable, here=str(here)))
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(here))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "onex-self-hosted")
    monkeypatch.delenv("ONEX_E2E_COMPOSE_SOURCE", raising=False)
    assert shutil.which("docker") == str(program)
    subprocess.run(["docker", "version"], check=True)
    assert (here / "calls.jsonl").exists(), "another docker answered"
    return here


@pytest.fixture
def e2e(docker: Path) -> ModuleType:
    """The end-to-end test's module. It asks docker as it is imported, so the stand-in is first."""
    return importlib.import_module(_E2E)


@pytest.fixture
def run_the_e2e_test(
    docker: Path, e2e: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> _Run:
    """Run it: each command that docker was given, and how the test failed."""

    def run() -> tuple[list[dict[str, Any]], AssertionError | None]:
        failed: AssertionError | None = None
        folder = tmp_path / "e2e"
        folder.mkdir()
        try:
            e2e.test_stop_keeps_the_data_and_reset_removes_only_the_stacks_volumes(
                folder, monkeypatch
            )
        except AssertionError as error:
            failed = error
        lines = (docker / "calls.jsonl").read_text().splitlines()
        return [json.loads(line) for line in lines], failed

    return run


def _not_its_own(calls: list[dict[str, Any]]) -> set[str]:
    """Names without ``onex-e2e-``, and commands that may change something and name no project."""
    names = {name for call in calls for name in (*call["projects"], *call["volumes"])}
    unnamed = {
        call["command"] for call in calls if not (call["reads"] or call["projects"])
    }
    return {name for name in names if not name.startswith(_OWN)} | unnamed


def test_the_e2e_test_gives_docker_only_names_of_its_own(
    run_the_e2e_test: _Run,
) -> None:
    calls, failed = run_the_e2e_test()

    assert _not_its_own(calls) == set()
    assert failed is None, failed
    # It went all the way: started, stopped and emptied a stack with volumes.
    for verb in (" up ", " down", " down --volumes"):
        assert any(verb in call["command"] and call["volumes"] for call in calls), (
            f"no{verb} reached docker"
        )


@pytest.mark.parametrize(
    "found",
    [
        "onex-self-hosted",
        "onex-postgres-data",
        "volume rm a-volume",
        "compose down --volumes",
        "compose --compatibility down",
    ],
)
def test_a_name_that_is_missed_is_found(
    found: str,
    e2e: ModuleType,
    run_the_e2e_test: _Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check above can fail: a name that the copy keeps, or a command that names no
    project, is planted in what the end-to-end test does."""
    copy = e2e._project_compose

    def with_fault(project: str, directory: Path) -> Path:
        target: Path = copy(project, directory)
        doc = yaml.safe_load(target.read_text())
        if found == "onex-self-hosted":
            doc["name"] = found
        elif found == "onex-postgres-data":
            doc["volumes"][found]["name"] = found
        else:
            monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)
            e2e._docker(*found.split())
        target.write_text(yaml.safe_dump(doc))
        return target

    monkeypatch.setattr(e2e, "_project_compose", with_fault)

    calls, _ = run_the_e2e_test()

    assert found in _not_its_own(calls)
