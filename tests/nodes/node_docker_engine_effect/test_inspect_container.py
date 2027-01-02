# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one read of one container, through the handler and through the node's entry."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
    ModelDockerEngineResult,
)
from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    HandlerDockerEngine,
    command_for,
)

_SRC = Path(__file__).resolve().parents[3] / "src"
_GOOD = ["ab12" * 3, "AB12" * 3, "ab12" * 16]
_BAD = [
    "ab1" * 3 + "ab",
    "ab12" * 16 + "a",
    "-ab12ab12ab12",
    "--format=x1234",
    "ab12ab 12ab12",
    " ab12ab12ab12",
    "ab12ab12ab12\n",
    "xy12ab12ab12",
    "",
    None,
]


def _request(reference: str | None) -> ModelDockerEngineRequest:
    return ModelDockerEngineRequest(
        operation=EnumDockerEngineOperation("inspect_container"), reference=reference
    )


@pytest.mark.parametrize("reference", _GOOD, ids=["twelve", "upper", "sixty-four"])
def test_inspect_asks_for_exactly_this_container(reference: str) -> None:
    assert command_for(_request(reference)) == (
        "docker",
        "inspect",
        "--type",
        "container",
        reference,
    )


@pytest.mark.parametrize("reference", _BAD, ids=[repr(b) for b in _BAD])
def test_inspect_refuses_every_other_word_before_a_process_starts(
    reference: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a process was started")

    monkeypatch.setattr(subprocess, "run", never)
    with pytest.raises(ValueError, match="inspect_container"):
        HandlerDockerEngine().handle(_request(reference))


def _entry(tmp_path: Path, *words: str) -> tuple[subprocess.CompletedProcess[str], str]:
    asked = tmp_path / "asked"
    docker = tmp_path / "docker"
    docker.write_text(
        f'#!/bin/sh\necho "$*" >> "{asked}"\nprintf "[{{}},\\n {{}}]\\n"\n'
    )
    docker.chmod(0o755)
    done = subprocess.run(
        [sys.executable, "-m", "omnimarket.nodes.node_docker_engine_effect", *words],
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(_SRC),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done, asked.read_text() if asked.exists() else ""


def test_entry_prints_the_result_as_one_line(tmp_path: Path) -> None:
    done, asked = _entry(tmp_path, "inspect-container", "ab12" * 16)
    assert done.returncode == 0, done.stderr[-2000:]
    assert len(done.stdout.splitlines()) == 1, done.stdout
    result = ModelDockerEngineResult.model_validate(json.loads(done.stdout))
    assert result.operation.value == "inspect_container"
    assert result.code == 0
    assert result.output == "[{},\n {}]"
    assert asked == f"inspect --type container {'ab12' * 16}\n"


@pytest.mark.parametrize(
    "words",
    [
        ("inspect-container", "-ab12ab12ab12"),
        ("inspect-container", "ab12 ab12ab12"),
        ("inspect-container",),
        ("inspect-container", "ab12" * 16, "extra"),
        ("stop-desktop", "ab12" * 16),
    ],
    ids=["dash", "space", "no-id", "extra-word", "other-verb"],
)
def test_entry_does_not_answer_and_starts_nothing(
    tmp_path: Path, words: tuple[str, ...]
) -> None:
    done, asked = _entry(tmp_path, *words)
    assert done.returncode != 0
    assert done.stdout == ""
    assert asked == ""
