# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A class left unsent is started again by the queue's read, with no further emit of its class (OMN-27505).

The recorded case: bus-binding-outbox-refused and bus-binding-outage stood ``unsent:no-runner`` with rows that
carry no ticket, and no later emit of either class came to retry them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.models.exception_queue import (
    ModelExceptionEmitRequest,
    ModelExceptionQueueReadRequest,
    ModelExceptionRow,
)
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_emit,
    create_handler_exception_queue_read,
)

pytestmark = pytest.mark.unit

CLASSES = ("bus-binding-outbox-refused", "bus-binding-outage")


def _stand_unsent(queue_dir: Path, cls: str) -> None:
    """Two rows with no ticket and no runner, as the binding emitted them before it named either."""
    for n in (1, 2):
        create_handler_exception_emit().handle(
            ModelExceptionEmitRequest(
                state_dir=queue_dir,
                row=ModelExceptionRow(cls, f"k{n}", "s", "e", "t", "p"),
                now=f"2026-12-19T22:0{n}:00Z",
            )
        )


def _records(queue_dir: Path) -> dict[str, dict[str, object]]:
    path = queue_dir / "exception-queue.mechanize.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _runner(tmp_path: Path, exit_code: int) -> Path:
    """A stand-in runner that logs its arguments and exits with ``exit_code``."""
    runner = tmp_path / "runner.py"
    runner.write_text(
        "import pathlib, sys\n"
        f"with pathlib.Path({str(tmp_path / 'calls.log')!r}).open('a') as log:\n"
        "    log.write(' '.join(sys.argv[1:]) + '\\n')\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    return runner


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "calls.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _read(queue_dir: Path) -> str:
    return (
        create_handler_exception_queue_read()
        .handle(ModelExceptionQueueReadRequest(state_dir=queue_dir))
        .line
    )


def test_the_read_starts_each_unsent_class_once_with_no_new_emit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue_dir = tmp_path / "queue"
    for cls in CLASSES:
        _stand_unsent(queue_dir, cls)
    assert [_records(queue_dir)[cls]["detail"] for cls in CLASSES] == ["no-runner"] * 2
    monkeypatch.setenv("ONEX_EXCEPTION_RUNNER", str(_runner(tmp_path, 0)))

    # One start per read, so a read never waits on more than one runner call.
    assert "unmechanized=1" in _read(queue_dir)
    assert "unmechanized=0" in _read(queue_dir)
    _read(queue_dir)

    calls = _calls(tmp_path)
    assert len(calls) == 2
    for cls, call in zip(CLASSES, calls, strict=True):
        assert f"--lane mechanize-{cls} " in call
        assert "--ticket OMN-27505 " in call
        assert "--repo omnimarket" in call
        assert _records(queue_dir)[cls]["sent"] is True


def test_a_refused_start_does_not_starve_the_other_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue_dir = tmp_path / "queue"
    for cls in CLASSES:
        _stand_unsent(queue_dir, cls)
    monkeypatch.setenv("ONEX_EXCEPTION_RUNNER", str(_runner(tmp_path, 75)))

    _read(queue_dir)
    _read(queue_dir)

    calls = _calls(tmp_path)
    assert [call.split("--lane ")[1].split()[0] for call in calls] == [
        f"mechanize-{cls}" for cls in CLASSES
    ]
    assert not any(_records(queue_dir)[cls]["sent"] for cls in CLASSES)


def test_the_read_starts_nothing_with_no_runner_configured(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    _stand_unsent(queue_dir, CLASSES[0])
    before = _records(queue_dir)

    assert "unmechanized=1" in _read(queue_dir)
    assert _records(queue_dir) == before
