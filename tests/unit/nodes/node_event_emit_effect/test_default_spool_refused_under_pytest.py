# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A test run with no spool folder declared stores and publishes no event (OMN-28158).

The guard is in the emit handler, so it must hold with no ``conftest.py`` at all. Each
case runs a child in an environment that holds only what the case names: a child pytest
with ``--noconftest``, or, for the real run, the same file under plain Python.
``XDG_RUNTIME_DIR`` puts the child's default folder inside ``tmp_path``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SOURCE_ROOT = Path(__file__).resolve().parents[4] / "src"

_CHILD = """
from omnimarket.events.emit_effect_topic_publisher import EmitEffectTopicPublisher
from omnimarket.nodes.node_event_emit_effect import (
    HandlerEventEmitEffect,
    ModelEmitRequest,
)

SENT = []


class Recorder:
    def publish(self, topic, payload, **_):
        SENT.append(topic)


def emit(label, **arguments):
    request = ModelEmitRequest(event_type="session.started", payload={"session_id": "s"})
    try:
        HandlerEventEmitEffect(**arguments).handle(request)
    except Exception as exc:
        print(label, "refused", str(exc).split(":")[0])
    else:
        print(label, "accepted")


# While the file is collected, before any test has a name.
emit("collection")


def test_emit():
    emit("test")
    emit("own-adapter", publish_adapter=Recorder())
    accepted = EmitEffectTopicPublisher().publish(
        topic="onex.evt.omniclaude.session-started.v1",
        event_type="session.started",
        payload={"session_id": "s"},
        event_id="e",
    )
    print("publisher accepted", accepted)
    print("sent", len(SENT))
"""


def _run_child(tmp_path: Path, env: dict[str, str]) -> str:
    project = tmp_path / "child"
    project.mkdir()
    (project / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (project / "test_child.py").write_text(_CHILD, encoding="utf-8")
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--noconftest",
            "-q",
            "-s",
            "-p",
            "no:cacheprovider",
            "-o",
            f"pythonpath={_SOURCE_ROOT}",
            "test_child.py",
        ],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def _files(folder: Path) -> list[Path]:
    return [path for path in folder.rglob("*") if path.is_file()]


def test_nothing_reaches_the_default_folder_and_nothing_is_published(
    tmp_path: Path,
) -> None:
    run_folder = tmp_path / "run"
    run_folder.mkdir()

    said = _run_child(tmp_path, {"XDG_RUNTIME_DIR": str(run_folder)})

    assert _files(run_folder) == []
    for label in ("collection", "test", "own-adapter"):
        assert f"{label} refused emit-test-spool-refused" in said
    assert "publisher accepted False" in said
    assert "sent 0" in said


def test_a_declared_folder_keeps_the_events(tmp_path: Path) -> None:
    """The positive control: the same child, with a folder of its own declared."""
    run_folder = tmp_path / "run"
    run_folder.mkdir()
    declared = tmp_path / "declared"

    said = _run_child(
        tmp_path,
        {
            "XDG_RUNTIME_DIR": str(run_folder),
            "ONEX_EMIT_EFFECT_SPOOL_DIR": str(declared),
            "ONEX_EMIT_EFFECT_SPOOL_ONLY": "true",
        },
    )

    assert "test accepted" in said
    assert "publisher accepted True" in said
    assert _files(declared)
    assert _files(run_folder) == []


def test_a_real_run_with_no_declared_folder_keeps_the_events(tmp_path: Path) -> None:
    """A process pytest did not start keeps its events in the default folder."""
    run_folder = tmp_path / "run"
    run_folder.mkdir()
    script = tmp_path / "real_run.py"
    script.write_text(_CHILD + "\ntest_emit()\n", encoding="utf-8")

    done = subprocess.run(
        [sys.executable, str(script)],
        cwd=tmp_path,
        env={
            "PYTHONPATH": str(_SOURCE_ROOT),
            "XDG_RUNTIME_DIR": str(run_folder),
            "ONEX_EMIT_EFFECT_SPOOL_ONLY": "true",
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "refused" not in done.stdout
    for label in ("collection", "test", "own-adapter"):
        assert f"{label} accepted" in done.stdout
    assert "publisher accepted True" in done.stdout
    assert _files(run_folder)
