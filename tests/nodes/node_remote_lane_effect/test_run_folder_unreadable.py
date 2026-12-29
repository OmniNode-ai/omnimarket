# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Own processes that cannot be read: a closed, declared list is let through.

A real process stands in; the hook gives it the program name and cgroup of the
case and refuses the parts the case names.  A stand-in answers for the
container service.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from .run_folder_world import (
    _PREAMBLE,
    RUN,
    UNIT,
    World,
    good_world,
    install_copy,
    tree_state,
)

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/mountinfo").exists(),
    reason="the step reads /proc; lab hosts and CI are Linux",
)

_SRC = Path(__file__).resolve().parents[3] / "src"
_NODE = "omnimarket/nodes/node_remote_lane_effect"
_ID = "ab12" * 16
_IMAGE = "quay.io/keycloak/keycloak"
_UID = os.getuid()
_OWN = f"/user.slice/user-{_UID}.slice"
_SESSION = f"{_OWN}/session-7.scope"
_MANAGER = f"{_OWN}/user@{_UID}.service"
_INIT = f"{_MANAGER}/init.scope"
_GPG = f"{_MANAGER}/app.slice/gpg-agent.service"
_CLUSTER = (
    f"/kubepods.slice/kubepods-besteffort.slice/pod1.slice/cri-containerd-{_ID}.scope"
)
_DOCKER = f"/system.slice/docker-{_ID}.scope"
_ALL = ("cwd", "exe", "maps", "fd", "environ")

ADMITTED = [
    ("sshd", _SESSION),
    ("sshd", "/system.slice/ssh.service"),
    ("sshd-session", _SESSION),
    ("systemd", _INIT),
    ("(sd-pam)", _INIT),
    ("gpg-agent", _GPG),
    ("pause", _CLUSTER),
    ("metrics-server", _CLUSTER),
    ("java", _DOCKER),
]


class Fake(NamedTuple):
    program: str = "sshd"
    cgroup: str = _SESSION
    refused: tuple[str, ...] = _ALL
    io_error: tuple[str, ...] = ()
    environ: bytes = b""
    command_line: bytes = b""
    reused: bool = False
    later: str = ""


def _install(world: World, fake: Fake, pid: int) -> None:
    world.hook.write_text(
        "import builtins, io, os\n"
        f"PID, FAKE = {str(pid)!r}, {fake._asdict()!r}\n"
        "BASE = '/proc/' + PID + '/'\n"
        "_open, _readlink, _listdir = io.open, os.readlink, os.listdir\n"
        "seen = {}\n"
        "def part_of(path):\n"
        "    path = os.fsdecode(path) if isinstance(path, (str, bytes, os.PathLike)) else ''\n"
        "    return path[len(BASE):] if path.startswith(BASE) else ''\n"
        "def fail(part, path):\n"
        "    if part in FAKE['io_error']:\n"
        "        raise OSError(5, 'io', str(path))\n"
        "    if part in FAKE['refused']:\n"
        "        raise PermissionError(13, 'no', str(path))\n"
        "def give(data, mode):\n"
        "    return io.BytesIO(data) if 'b' in mode else io.StringIO(data.decode())\n"
        "def opened(file, mode='r', *a, **k):\n"
        "    part = part_of(file)\n"
        "    if not part:\n"
        "        return _open(file, mode, *a, **k)\n"
        "    fail(part, file)\n"
        "    seen[part] = seen.get(part, 0) + 1\n"
        "    if part == 'comm':\n"
        "        name = FAKE['later'] if FAKE['later'] and seen[part] > 1 else FAKE['program']\n"
        "        return give(name.encode() + b'\\n', mode)\n"
        "    if part == 'cgroup':\n"
        "        return give(('0::' + FAKE['cgroup'] + '\\n').encode(), mode)\n"
        "    if part == 'environ' and FAKE['environ']:\n"
        "        return give(FAKE['environ'], mode)\n"
        "    if part == 'cmdline' and FAKE['command_line']:\n"
        "        return give(FAKE['command_line'], mode)\n"
        "    if part == 'stat' and FAKE['reused'] and seen[part] % 2 == 0:\n"
        "        with _open(file, 'rb') as real:\n"
        "            head, _, tail = real.read().rpartition(b')')\n"
        "        fields = tail.split()\n"
        "        fields[19] = str(int(fields[19]) + seen[part]).encode()\n"
        "        return give(head + b') ' + b' '.join(fields), mode)\n"
        "    return _open(file, mode, *a, **k)\n"
        "def readlink(path, *a, **k):\n"
        "    if part_of(path):\n"
        "        fail(part_of(path).split('/')[0], path)\n"
        "    return _readlink(path, *a, **k)\n"
        "def listdir(path='.'):\n"
        "    if part_of(path):\n"
        "        fail(part_of(path), path)\n"
        "    return _listdir(path)\n"
        "builtins.open = io.open = opened\n"
        "os.readlink, os.listdir = readlink, listdir\n"
    )


def _inspect(world: World, **changed: Any) -> None:
    """The stand-in container service's answer; ``silent`` removes it."""
    answer: dict[str, Any] = {
        "Id": _ID,
        "Config": {"Image": f"{_IMAGE}:26.0"},
        "Mounts": [],
    }
    answer.update(changed)
    data = world.base / "inspect.json"
    data.write_text(json.dumps([answer]))
    docker = world.bin / "docker"
    docker.write_text(f'#!/bin/sh\ncat "{data}"\n')
    docker.chmod(0o755)


def _stand_in(world: World, fake: Fake, **spawn: Any) -> None:
    proc = world.spawn(["sleep", "60"], **spawn)
    _install(world, fake, proc.pid)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = good_world(tmp_path)
    install_copy(made)
    _inspect(made)
    yield made
    made.close()


def _goes(world: World) -> dict[str, Any]:
    done, answer = world.end()
    assert "Traceback" not in done.stderr, done.stderr[-2000:]
    assert answer is not None, done.stdout
    assert answer["removed"] == [RUN], answer
    assert not world.run.exists()
    return answer


def _kept(world: World) -> dict[str, Any]:
    before = tree_state(world.run)
    done, answer = world.end()
    assert "Traceback" not in done.stderr, done.stderr[-2000:]
    assert world.run.is_dir(), "the run folder was removed"
    assert tree_state(world.run) == before
    assert answer is not None, done.stdout
    assert answer["removed"] == []
    assert len(done.stdout.strip()) < 2000
    return answer


@pytest.mark.parametrize(
    ("program", "cgroup"),
    ADMITTED,
    ids=[f"{p}-{i}" for i, (p, _) in enumerate(ADMITTED)],
)
def test_run_folder_ends_past_a_declared_unreadable_program(
    world: World, program: str, cgroup: str
) -> None:
    _stand_in(world, Fake(program=program, cgroup=cgroup))
    answer = _goes(world)
    assert answer["let_through"] == {program: 1}


KEPT = {
    "in_the_runs_own_unit": Fake(cgroup=f"{_MANAGER}/app.slice/{UNIT}.scope"),
    "below_the_runs_own_unit": Fake(
        cgroup=f"/system.slice/{UNIT}.scope/session-1.scope"
    ),
    "listed_name_other_cgroup": Fake(program="systemd", cgroup=_SESSION),
    "unlisted_name_in_a_session": Fake(program="fusermount3"),
    "gpg_agent_in_a_session": Fake(program="gpg-agent"),
    "other_name_in_a_cluster_scope": Fake(program="nginx", cgroup=_CLUSTER),
    "session_of_another_user": Fake(
        cgroup=f"/user.slice/user-{_UID + 1}.slice/session-7.scope"
    ),
    **{
        f"{name}_in_a_lane_unit": Fake(
            program=name, cgroup=f"{_MANAGER}/app.slice/onexlane-other.scope"
        )
        for name in ("git", "python3", "sh", "sudo")
    },
    "input_output_error": Fake(refused=(), io_error=_ALL),
    "refusal_and_io_error": Fake(refused=("environ",), io_error=("maps",)),
    "name_unreadable": Fake(refused=(*_ALL, "comm")),
    "cgroup_unreadable": Fake(refused=(*_ALL, "cgroup")),
    "command_line_refused": Fake(refused=(*_ALL, "cmdline")),
    "environment_holds_the_tag": Fake(
        refused=("cwd",), environ=f"ONEX_LANE_GUARD={UNIT}\0".encode()
    ),
    "process_id_reused": Fake(reused=True),
    "qualifies_only_the_first_time": Fake(later="python3"),
    "python_in_the_login_image": Fake(program="python3", cgroup=_DOCKER),
}


@pytest.mark.parametrize("name", sorted(KEPT))
def test_run_folder_kept_by_an_unreadable_process(world: World, name: str) -> None:
    _stand_in(world, KEPT[name])
    answer = _kept(world)
    assert not answer["let_through"].get(KEPT[name].program) or KEPT[name].later


def test_run_folder_kept_answer_names_program_and_cgroup(world: World) -> None:
    _stand_in(world, Fake(program="fusermount3"))
    said = json.dumps(_kept(world))
    assert "fusermount3" in said
    assert "login-session" in said


def test_run_folder_kept_answer_stays_under_the_launchers_limit(world: World) -> None:
    deep = "/" + "/".join("x" * 200 for _ in range(15))
    _stand_in(world, Fake(program="n" * 15, cgroup=f"{deep}/{'y' * 250}.scope"))
    world.receipt["closeout"] = []
    answer = _kept(world)
    assert "n" * 15 in answer["unreadable_keeper"]


def test_run_folder_kept_with_the_run_on_a_listed_command_line(world: World) -> None:
    line = f"sshd\0{world.run}/src\0".encode()
    _stand_in(world, Fake(command_line=line))
    _kept(world)


def test_run_folder_kept_with_an_open_file_of_a_listed_program(world: World) -> None:
    with (world.run / "src" / "code.py").open("rb") as handle:
        _stand_in(world, Fake(refused=("cwd", "maps", "environ", "exe")), stdin=handle)
    _kept(world)


def _login(world: World) -> None:
    _stand_in(world, Fake(program="java", cgroup=_DOCKER))


def test_run_folder_ends_past_the_login_server_with_unrelated_mounts(
    world: World,
) -> None:
    other = world.base / "realm"
    other.mkdir()
    _inspect(world, Mounts=[{"Source": str(other), "RW": False}])
    _login(world)
    assert _goes(world)["let_through"] == {"java": 1}


@pytest.mark.parametrize("writable", [True, False], ids=["rw", "ro"])
@pytest.mark.parametrize(
    "where", ["the_run", "a_folder_above", "a_file_inside", "by_a_link"]
)
def test_run_folder_kept_when_the_login_server_mounts_it(
    world: World, where: str, writable: bool
) -> None:
    (world.base / "alias").symlink_to(world.run)
    source = {
        "the_run": world.run,
        "a_folder_above": world.lab,
        "a_file_inside": world.run / "notes.txt",
        "by_a_link": world.base / "alias",
    }[where]
    _inspect(world, Mounts=[{"Source": str(source), "RW": writable}])
    _login(world)
    _kept(world)


@pytest.mark.parametrize(
    "changed",
    [
        {"Config": {"Image": "quay.io/other/keycloak:26.0"}},
        {"Config": {"Image": f"{_IMAGE}-proxy:1"}},
        {"Id": "cd34" * 16},
        {"Mounts": None},
        {"Mounts": [{"Source": "/no/such/source"}]},
        {"Mounts": [{"RW": True}]},
    ],
    ids=[
        "other-image",
        "longer-image",
        "other-id",
        "no-mount-list",
        "unreadable-source",
        "no-source",
    ],
)
def test_run_folder_kept_unless_the_container_is_the_clean_login_server(
    world: World, changed: dict[str, Any]
) -> None:
    _inspect(world, **changed)
    _login(world)
    _kept(world)


@pytest.mark.parametrize("after", [0, 1], ids=["silent", "silent-the-second-time"])
def test_run_folder_kept_when_the_container_service_is_silent(
    world: World, after: int
) -> None:
    docker = world.bin / "docker"
    count = world.base / "asked"
    docker.write_text(
        f'#!/bin/sh\necho x >> "{count}"\n'
        f'[ "$(wc -l < "{count}")" -le {after} ] || exit 1\n'
        f'cat "{world.base}/inspect.json"\n'
    )
    _login(world)
    _kept(world)


def _package_copy(world: World) -> Path:
    """The node alone, under its own name, so that its contract can be edited."""
    target = world.base / "copy" / "node_copy"
    shutil.copytree(_SRC / _NODE, target, ignore=shutil.ignore_patterns("__pycache__"))
    return target


def _program_from(world: World, node: Path) -> str:
    code = (
        "import json,sys\n"
        "from node_copy.run_retention import retention_script\n"
        "r = json.load(sys.stdin)\n"
        "sys.stdout.write(retention_script(r['root'], r['receipt'], r['ledger'], delete=True))\n"
    )
    request = {"root": str(world.lab), "receipt": world.receipt, "ledger": world.ledger}
    return subprocess.run(
        [sys.executable, "-c", code],
        input=json.dumps(request),
        env={**os.environ, "PYTHONPATH": f"{node.parent}{os.pathsep}{_SRC}"},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout


@pytest.mark.parametrize("empty", [False, True], ids=["as-declared", "list-empty"])
def test_run_folder_kept_by_every_refusal_when_the_list_is_empty(
    world: World, empty: bool
) -> None:
    import yaml

    node = _package_copy(world)
    path = node / "contract.yaml"
    contract = yaml.safe_load(path.read_text())
    if empty:
        contract["retention_declared"]["unreadable_own_programs"] = []
        path.write_text(yaml.safe_dump(contract))
    _stand_in(world, Fake())
    done, answer = world.end(_program_from(world, node))
    assert answer is not None, done.stdout + done.stderr[-1000:]
    assert world.run.is_dir() is empty
    assert answer["removed"] == ([] if empty else [RUN])


def test_run_folder_ends_alike_through_the_typed_handler(world: World) -> None:
    from omnimarket.nodes.node_remote_lane_effect.models.model_remote_lane_retention import (
        ModelRemoteLaneRetentionResult,
    )

    _stand_in(world, Fake())
    request = {
        "root": str(world.lab),
        "receipt": world.receipt,
        "ledger": world.ledger,
        "delete": True,
    }
    code = _PREAMBLE + (
        "\nimport json, sys\n"
        "from omnimarket.nodes.node_remote_lane_effect.handlers.handler_remote_lane_retention import HandlerRemoteLaneRetention\n"
        "from omnimarket.nodes.node_remote_lane_effect.models.model_remote_lane_retention import ModelRemoteLaneRetentionRequest\n"
        "r = ModelRemoteLaneRetentionRequest(**json.load(sys.stdin))\n"
        "print(HandlerRemoteLaneRetention().handle(r).model_dump_json())\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        input=json.dumps(request),
        env={**world.env, "PYTHONPATH": str(_SRC)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    result = ModelRemoteLaneRetentionResult.model_validate_json(done.stdout)
    assert result.removed == [RUN]
    assert result.let_through == {"sshd": 1}


def _logged_docker(world: World) -> Path:
    asked = world.base / "docker.argv"
    (world.bin / "docker").write_text(
        f'#!/bin/sh\necho "$*" >> "{asked}"\ncat "{world.base}/inspect.json"\n'
    )
    return asked


def test_run_folder_ends_asking_the_installed_copy_in_both_readings(
    world: World,
) -> None:
    python = world.registry / "omnimarket" / ".venv" / "bin" / "python"
    python.rename(python.with_name("python.real"))
    started = world.base / "copy.argv"
    python.write_text(
        f'#!/bin/sh\necho "$*" >> "{started}"\nexec "$(dirname "$0")/python.real" "$@"\n'
    )
    python.chmod(0o755)
    asked = _logged_docker(world)
    _login(world)
    assert _goes(world)["let_through"] == {"java": 1}
    entry = (
        f"-I -B -m omnimarket.nodes.node_docker_engine_effect inspect-container {_ID}"
    )
    assert started.read_text().splitlines() == [entry, entry]
    assert asked.read_text().splitlines() == [f"inspect --type container {_ID}"] * 2


@pytest.mark.parametrize(
    ("length", "asked_for"),
    [(11, False), (12, True), (64, True), (65, False)],
    ids=["eleven", "twelve", "sixty-four", "sixty-five"],
)
def test_run_folder_kept_without_a_start_for_an_id_of_no_container_length(
    world: World, length: int, asked_for: bool
) -> None:
    short = ("ab12" * 20)[:length]
    _inspect(world, Id=short)
    asked = _logged_docker(world)
    _stand_in(world, Fake(program="java", cgroup=f"/system.slice/docker-{short}.scope"))
    if asked_for:
        _goes(world)
        assert (
            asked.read_text().splitlines() == [f"inspect --type container {short}"] * 2
        )
    else:
        _kept(world)
        assert not asked.exists()


_CLEAN = {"Id": _ID, "Config": {"Image": f"{_IMAGE}:26.0"}, "Mounts": []}


def _line(**changed: Any) -> str:
    said = {
        "operation": "inspect_container",
        "code": 0,
        "detail": "",
        "output": json.dumps([_CLEAN]),
    }
    said.update(changed)
    return json.dumps(said) + "\n"


def _copy_says(world: World, said: str, status: int = 0) -> None:
    python = world.registry / "omnimarket" / ".venv" / "bin" / "python"
    python.unlink()
    data = world.base / "said"
    data.write_text(said)
    python.write_text(f'#!/bin/sh\ncat "{data}"\nexit {status}\n')
    python.chmod(0o755)


def test_run_folder_ends_on_a_good_answer_of_a_stand_in_copy(world: World) -> None:
    """The control of the cases below: each differs from this answer in one thing."""
    _copy_says(world, _line())
    _login(world)
    assert _goes(world)["let_through"] == {"java": 1}


@pytest.mark.parametrize(
    ("said", "status"),
    [
        (_line(output="[]"), 0),
        (_line(output=json.dumps([{**_CLEAN, "Id": "cd34" * 16}])), 0),
        (_line(output=json.dumps([_CLEAN, _CLEAN])), 0),
        (_line(output="[{not json"), 0),
        (_line(output=None), 0),
        (_line() + _line(), 0),
        (_line() + "\n", 0),
        ("warming up\n" + _line(), 0),
        ("warming up " + _line(), 0),
        (_line(code=1), 0),
        (_line(code=False), 0),
        (_line(operation="state"), 0),
        (_line(), 1),
        ("invalid choice\n", 2),
        ("", 0),
    ],
    ids=[
        "empty-list",
        "other-id",
        "two-objects",
        "malformed-inside",
        "no-output",
        "two-lines",
        "a-second-empty-line",
        "text-on-a-line-before",
        "text-before",
        "code-one",
        "code-false",
        "other-operation",
        "exit-one",
        "older-copy",
        "silent",
    ],
)
def test_run_folder_kept_on_every_answer_that_is_none(
    world: World, said: str, status: int
) -> None:
    _copy_says(world, said, status)
    _login(world)
    _kept(world)


def test_run_folder_kept_when_no_copy_is_installed(world: World) -> None:
    (world.registry / "omnimarket" / ".venv" / "bin" / "python").unlink()
    _login(world)
    _kept(world)


def test_run_folder_kept_when_the_installed_copy_never_answers(world: World) -> None:
    import yaml

    node = _package_copy(world)
    path = node / "contract.yaml"
    contract = yaml.safe_load(path.read_text())
    contract["retention_declared"]["command_timeout_seconds"] = 3
    path.write_text(yaml.safe_dump(contract))
    python = world.registry / "omnimarket" / ".venv" / "bin" / "python"
    # A good answer, too late: only the time limit keeps the folder.
    _copy_says(world, _line())
    said = python.read_text().replace("#!/bin/sh\n", "#!/bin/sh\nsleep 8\n")
    python.write_text(said)
    _login(world)
    before = tree_state(world.run)
    done, answer = world.end(_program_from(world, node))
    assert answer is not None, done.stdout + done.stderr[-1000:]
    assert answer["removed"] == []
    assert tree_state(world.run) == before


def test_run_folder_only_the_declared_programs_are_listed() -> None:
    import yaml

    declared = yaml.safe_load((_SRC / _NODE / "contract.yaml").read_text())[
        "retention_declared"
    ]
    pairs = {
        (e["program"], e["cgroup_form"]) for e in declared["unreadable_own_programs"]
    }
    assert pairs == {
        ("sshd", "login-session"),
        ("sshd-session", "login-session"),
        ("systemd", "user-manager"),
        ("(sd-pam)", "user-manager"),
        ("gpg-agent", "gpg-agent-service"),
        ("pause", "cluster-container"),
        ("metrics-server", "cluster-container"),
        ("java", "login-server-container"),
    }
    assert declared["login_server_image"] == _IMAGE
