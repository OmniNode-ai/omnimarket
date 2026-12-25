# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rotation tick's ssh reach of the marks source survives one slow or dropped connection (OMN-19998).

On h101 the marks source dials over the tailnet: a connect took 7 to 9 s against a ConnectTimeout of 8 s, and a
refused attempt ended the marks read (``unreadable``) and the login-board write (``OSError``), so the tick exited 3
although the next attempt a second later answered. A transport failure (ssh exit 255, or the runner's own timeout)
is retried; a failure of the remote command itself is not.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from omnimarket.nodes.node_claude_token_pool_effect.handlers import (
    adapter_rotation_ports as ports,
)

SSH = ["ssh", "-o", "BatchMode=yes", "host.invalid", "true"]


class _Script:
    """Answers each call from a fixed list of (returncode, stdout) or an exception, and counts the calls."""

    def __init__(self, *answers: tuple[int, str] | BaseException) -> None:
        self.answers = list(answers)
        self.calls = 0

    def __call__(
        self, command: Sequence[str], **_: object
    ) -> subprocess.CompletedProcess[str]:
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(list(command), answer[0], answer[1], "")


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ports.time, "sleep", lambda _s: None)


def test_a_dropped_connection_is_retried_and_the_next_answer_is_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Script((255, ""), (0, "answer\n"))
    monkeypatch.setattr(ports.subprocess, "run", script)
    done = ports._run(SSH)
    assert (done.returncode, done.stdout, script.calls) == (0, "answer\n", 2)


def test_a_runner_timeout_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    script = _Script(subprocess.TimeoutExpired(SSH, 20), (0, "ok\n"))
    monkeypatch.setattr(ports.subprocess, "run", script)
    done = ports._run(SSH)
    assert (done.returncode, script.calls) == (0, 2)


def test_a_failure_of_the_remote_command_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Script((1, ""), (0, "never\n"))
    monkeypatch.setattr(ports.subprocess, "run", script)
    done = ports._run(SSH)
    assert (done.returncode, script.calls) == (1, 1)


def test_a_host_that_never_answers_is_given_up_after_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Script(*[(255, "")] * ports.SSH_ATTEMPTS)
    monkeypatch.setattr(ports.subprocess, "run", script)
    done = ports._run(SSH)
    assert (done.returncode, script.calls) == (255, ports.SSH_ATTEMPTS)


def test_a_missing_ssh_binary_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    script = _Script(FileNotFoundError("ssh"))
    monkeypatch.setattr(ports.subprocess, "run", script)
    done = ports._run(SSH)
    assert (done.returncode, script.calls) == (127, 1)


def test_the_marks_mirror_read_survives_one_dropped_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mirror = (
        '{"at": "2026-11-29T02:30:00Z", "tokens": '
        '[{"label": "a", "until": null, "revoked": false}]}'
    )
    script = _Script((255, ""), (0, mirror))
    monkeypatch.setattr(ports.subprocess, "run", script)
    read = ports.MirrorMarksSource(
        home=tmp_path, mirror_path=".cache/m.json", ssh_target="host.invalid"
    ).read()
    assert read.state == "read"
    assert [m.label for m in read.marks] == ["a"]
