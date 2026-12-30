# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28167 AC147: a container run_container starts is bounded by the limits the node contract declares.

Failure modes this catches:
1. A container starts with no memory or process limit, so one command can take the whole host.
2. The limits are written into the handler instead of read from the contract.
3. A declaration with a missing, unreadable or unlimited value still starts a container.
4. An image reference that is really a docker option lifts a limit again (the last --memory wins).
5. The time limit or an exception ends the docker client and the container keeps running.
"""

from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
)
from omnimarket.nodes.node_docker_engine_effect.handlers import handler_docker_engine
from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    HandlerDockerEngine,
)
from omnimarket.nodes.node_entry_point_registration_compute import reviewed_list

_DECLARED: dict[str, object] = {"memory": "8g", "memory_swap": "8g", "pids_limit": 512}


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every argv the handler hands to the operating system."""
    seen: list[list[str]] = []

    def fake(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(handler_docker_engine.subprocess, "run", fake)
    return seen


def _declare(monkeypatch: pytest.MonkeyPatch, declaration: object) -> None:
    """Stand in for the node's contract.yaml, holding only this declaration."""
    document = yaml.safe_dump({"run_container_limits": declaration})
    monkeypatch.setattr(
        handler_docker_engine.resources, "files", lambda _: _Package(document)
    )


class _Package:
    def __init__(self, text: str) -> None:
        self._text = text

    def joinpath(self, name: str) -> _Package:
        assert name == "contract.yaml"
        return self

    def read_text(self, encoding: str) -> str:
        return self._text


def _name_of(argv: list[str]) -> str:
    return argv[argv.index("--name") + 1]


def _engine(
    monkeypatch: pytest.MonkeyPatch,
    run_ends: int | tuple[int, str] | BaseException,
    removal_ends: tuple[int, str] | BaseException = (0, ""),
) -> list[list[str]]:
    """A docker whose run and rm end as told; every argv it was handed."""
    seen: list[list[str]] = []

    def fake(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        end: tuple[int, str] | BaseException
        if cmd[1] == "rm":
            end = removal_ends
        elif isinstance(run_ends, (tuple, BaseException)):
            end = run_ends
        else:
            end = (run_ends, "from the run")
        if isinstance(end, BaseException):
            raise end
        return subprocess.CompletedProcess(cmd, end[0], stdout="", stderr=end[1])

    monkeypatch.setattr(handler_docker_engine.subprocess, "run", fake)
    return seen


def _removal_of(argv: list[str]) -> list[str]:
    return ["docker", "rm", "--force", _name_of(argv)]


def _run_request(**changes: Any) -> ModelDockerEngineRequest:
    fields: dict[str, Any] = {
        "operation": EnumDockerEngineOperation.RUN_CONTAINER,
        "reference": "img:1",
        "volumes": ("/clone:/src:ro",),
        "env": ("A=1",),
        "command": ("bash", "/src/replay.sh"),
    }
    return ModelDockerEngineRequest(**{**fields, **changes})


def test_the_contract_declares_the_three_limits_on_the_started_container(
    started: list[list[str]],
) -> None:
    HandlerDockerEngine().handle(_run_request())
    assert started == [
        [
            "docker",
            "run",
            "--rm",
            "--name",
            _name_of(started[0]),
            "--memory",
            "8g",
            "--memory-swap",
            "8g",
            "--pids-limit",
            "512",
            "--volume",
            "/clone:/src:ro",
            "--env",
            "A=1",
            "img:1",
            "bash",
            "/src/replay.sh",
        ]
    ]


def test_the_limits_follow_the_declaration(
    started: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _declare(monkeypatch, {"memory": "1g", "memory_swap": "2g", "pids_limit": 64})
    HandlerDockerEngine().handle(_run_request())
    assert started[0][5:11] == [
        "--memory",
        "1g",
        "--memory-swap",
        "2g",
        "--pids-limit",
        "64",
    ]


@pytest.mark.parametrize(
    "declaration",
    [
        None,
        {},
        {k: v for k, v in _DECLARED.items() if k != "memory"},
        {k: v for k, v in _DECLARED.items() if k != "memory_swap"},
        {k: v for k, v in _DECLARED.items() if k != "pids_limit"},
        {**_DECLARED, "memory": ""},
        {**_DECLARED, "memory": "0"},
        {**_DECLARED, "memory": "0g"},
        {**_DECLARED, "memory_swap": "-1"},
        {**_DECLARED, "memory_swap": "0"},
        {**_DECLARED, "pids_limit": 0},
        {**_DECLARED, "pids_limit": -1},
        {**_DECLARED, "pid_limit": 512},
    ],
)
def test_a_missing_or_unlimited_declaration_starts_no_container(
    declaration: object,
    started: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(monkeypatch, declaration)
    with pytest.raises(ValueError, match="ModelContainerLimits"):
        HandlerDockerEngine().handle(_run_request())
    assert started == []


def test_a_contract_without_the_section_starts_no_container(
    started: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        handler_docker_engine.resources, "files", lambda _: _Package("name: x\n")
    )
    with pytest.raises(ValueError, match="ModelContainerLimits"):
        HandlerDockerEngine().handle(_run_request())
    assert started == []


@pytest.mark.parametrize("reference", ["--memory=64g", "--pids-limit=-1", "-m=64g"])
def test_an_option_in_place_of_the_image_starts_no_container(
    reference: str, started: list[list[str]]
) -> None:
    with pytest.raises(ValueError, match="not a docker option"):
        HandlerDockerEngine().handle(
            _run_request(reference=reference, command=("img:1", "true"))
        )
    assert started == []


def test_the_other_operations_read_no_limit_declaration(
    started: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken declaration stops containers, not the stack page's reads."""
    _declare(monkeypatch, None)
    HandlerDockerEngine().handle(
        ModelDockerEngineRequest(operation=EnumDockerEngineOperation.STATE)
    )
    HandlerDockerEngine().handle(
        ModelDockerEngineRequest(
            operation=EnumDockerEngineOperation.PUSH_IMAGE, reference="img:1"
        )
    )
    assert [cmd[1] for cmd in started] == ["info", "push"]


def test_the_node_has_an_entry_point_so_a_replay_can_be_run_through_it() -> None:
    project = tomllib.loads(
        (Path(__file__).parents[3] / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert project["project"]["entry-points"]["onex.nodes"][
        "node_docker_engine_effect"
    ] == ("omnimarket.nodes.node_docker_engine_effect")
    reviewed = reviewed_list.load_registration_config().reviewed_unregistered_nodes
    assert "node_docker_engine_effect" not in {entry.node for entry in reviewed}


def test_each_run_names_its_own_container(started: list[list[str]]) -> None:
    HandlerDockerEngine().handle(_run_request())
    HandlerDockerEngine().handle(_run_request())
    first, second = (_name_of(argv) for argv in started)
    assert first.startswith("onex-run-")
    assert first != second


def test_a_container_whose_command_ended_0_is_not_removed_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _engine(monkeypatch, 0)
    result = HandlerDockerEngine().handle(_run_request())
    assert [argv[1] for argv in seen] == ["run"]
    assert (result.code, result.detail) == (0, "from the run")


def test_the_time_limit_removes_the_named_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _engine(monkeypatch, subprocess.TimeoutExpired("docker", 6))
    result = HandlerDockerEngine().handle(_run_request(timeout_s=6))
    assert seen[1:] == [_removal_of(seen[0])]
    assert result.code == 124
    assert result.detail == "docker did not answer in 6 s"


@pytest.mark.parametrize("code", [3, 125, -9])
def test_a_run_that_did_not_end_0_removes_the_named_container(
    code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client that was killed or lost the daemon leaves the container behind."""
    gone = (1, "Error response from daemon: No such container: x")
    seen = _engine(monkeypatch, code, removal_ends=gone)
    result = HandlerDockerEngine().handle(_run_request())
    assert seen[1:] == [_removal_of(seen[0])]
    assert (result.code, result.detail) == (code, "from the run")


@pytest.mark.parametrize(
    "raised",
    [
        KeyboardInterrupt(),
        OSError("pipe broke"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    ],
)
def test_an_exception_removes_the_named_container_and_is_raised(
    raised: BaseException, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _engine(monkeypatch, raised)
    with pytest.raises(type(raised)) as caught:
        HandlerDockerEngine().handle(_run_request())
    assert caught.value is raised
    assert seen[1:] == [_removal_of(seen[0])]
    assert getattr(raised, "__notes__", []) == []


@pytest.mark.parametrize(
    "removal",
    [
        (1, "Cannot connect to the Docker daemon"),
        subprocess.TimeoutExpired("docker", 30),
    ],
)
def test_a_failed_removal_names_the_container_in_the_result(
    removal: tuple[int, str] | BaseException, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _engine(monkeypatch, subprocess.TimeoutExpired("docker", 6), removal)
    result = HandlerDockerEngine().handle(_run_request(timeout_s=6))
    assert result.code == 124
    assert result.detail.startswith("docker did not answer in 6 s")
    assert f"container {_name_of(seen[0])} was not removed: " in result.detail


def test_a_run_that_said_nothing_carries_only_the_failed_removal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _engine(monkeypatch, (3, ""), (1, "daemon gone"))
    result = HandlerDockerEngine().handle(_run_request())
    assert result.detail == (
        f"container {_name_of(seen[0])} was not removed: daemon gone"
    )


def test_a_failed_removal_after_an_exception_names_the_container_on_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raised = KeyboardInterrupt()
    seen = _engine(monkeypatch, raised, (1, "Cannot connect to the Docker daemon"))
    with pytest.raises(KeyboardInterrupt):
        HandlerDockerEngine().handle(_run_request())
    assert raised.__notes__ == [
        f"container {_name_of(seen[0])} was not removed: "
        "Cannot connect to the Docker daemon"
    ]


def test_another_operation_that_hangs_removes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _engine(monkeypatch, subprocess.TimeoutExpired("docker", 30))
    result = HandlerDockerEngine().handle(
        ModelDockerEngineRequest(operation=EnumDockerEngineOperation.STATE)
    )
    assert result.code == 124
    assert [argv[1] for argv in seen] == ["info"]
