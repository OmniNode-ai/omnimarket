"""Three options that were accepted and then ignored (OMN-28750)."""

from __future__ import annotations

import asyncio
import importlib
import os
import signal
import tempfile
import threading
import time
from pathlib import Path

import pytest

from omnimarket.nodes.node_environment_health_scanner.handlers.prober_emit_daemon import (
    probe_emit_daemon,
)
from omnimarket.nodes.node_integration_test_runner.discovery import NodeTestMapping
from omnimarket.nodes.node_integration_test_runner.models.model_test_runner_request import (
    EnumDIProfile,
)
from omnimarket.nodes.node_integration_test_runner.pytest_runner import run_node_tests

pytestmark = pytest.mark.unit


def test_emit_daemon_ssh_target_is_never_answered_from_this_machine(
    tmp_path: Path,
) -> None:
    result = probe_emit_daemon(str(tmp_path / "none.sock"), ssh_target="ops@far-away")
    assert (result.status.value, result.check_count) == ("WARN", 0)
    assert result.evidence_source == "ops@far-away"
    assert [(f.subject, f.severity.value) for f in result.findings] == [
        ("not_checked", "WARN")
    ]
    assert "ops@far-away" in result.findings[0].message


def test_emit_daemon_ssh_target_absent_checks_this_machine(tmp_path: Path) -> None:
    result = probe_emit_daemon(str(tmp_path / "none.sock"))
    assert result.check_count == 1
    assert result.findings
    assert result.findings[0].subject != "not_checked"


class _StartedError(Exception):
    """Ends the run as soon as the start command is known."""


class _Orchestrator:
    async def handle(self, command: object) -> None:
        raise _StartedError(command)


def test_run_build_loop_max_tickets_reaches_the_start_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    live = importlib.import_module(
        "omnimarket.nodes.node_build_loop_orchestrator.assemble_live"
    )
    monkeypatch.setattr(live, "_build_event_bus", lambda: None)
    monkeypatch.setattr(
        live, "build_build_loop_orchestrator", lambda **_: _Orchestrator()
    )
    with pytest.raises(_StartedError) as seen:
        asyncio.run(live.run_build_loop(dry_run=True, max_tickets=2))
    assert seen.value.args[0].max_tickets == 2


def _mapping(folder: Path, body: str) -> NodeTestMapping:
    (folder / "sample_case.py").write_text(body)
    return NodeTestMapping(
        node_name="node_sample",
        handler_class_path="sample.Handler",
        test_module_path="sample_case",
    )


def test_node_test_timeout_stops_the_tests_and_all_they_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    late = tmp_path / "late.txt"
    writes_at = time.time() + 14
    helper = (
        f"import time; time.sleep(max(0, {writes_at} - time.time())); "
        f"open({str(late)!r}, 'w').close()"
    )
    mapping = _mapping(
        tmp_path,
        "import subprocess, sys, time\n\n\ndef test_slow():\n"
        f"    subprocess.Popen([sys.executable, '-c', {helper!r}])\n"
        "    time.sleep(40)\n",
    )
    began = time.monotonic()
    result = run_node_tests(mapping, EnumDIProfile.LOCAL, timeout_s=10)
    assert time.monotonic() - began < 25
    assert (result.status.value, result.errored, result.total) == ("error", 1, 0)
    assert result.test_module == "sample_case"
    assert "10" in result.error_message
    time.sleep(max(0, writes_at + 2 - time.time()))
    assert not late.exists()


def test_node_test_timeout_not_reached_returns_the_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    mapping = _mapping(
        tmp_path,
        "def test_good():\n    pass\n\n\ndef test_bad():\n    assert False\n",
    )
    result = run_node_tests(mapping, EnumDIProfile.LOCAL, timeout_s=60)
    assert (result.total, result.passed, result.failed) == (2, 1, 1)
    assert result.node_name == "node_sample"


def test_node_test_timeout_child_without_a_result_is_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    mapping = _mapping(tmp_path, "import os\n\n\ndef test_gone():\n    os._exit(3)\n")
    result = run_node_tests(mapping, EnumDIProfile.LOCAL, timeout_s=60)
    assert (result.status.value, result.errored) == ("error", 1)
    assert result.error_message


def test_node_test_timeout_wait_interrupted_stops_all_and_tells_the_caller(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    started = tmp_path / "child.pid"
    late = tmp_path / "late.txt"
    writes_at = time.time() + 14
    helper = (
        f"import time; time.sleep(max(0, {writes_at} - time.time())); "
        f"open({str(late)!r}, 'w').close()"
    )
    mapping = _mapping(
        tmp_path,
        "import os, subprocess, sys, time\nfrom pathlib import Path\n\n\n"
        "def test_slow():\n"
        f"    subprocess.Popen([sys.executable, '-c', {helper!r}])\n"
        f"    Path({str(started)!r} + '.part').write_text(str(os.getpid()))\n"
        f"    os.replace({str(started)!r} + '.part', {str(started)!r})\n"
        "    time.sleep(40)\n",
    )
    over = threading.Event()

    def interrupt_once_started() -> None:
        while not over.wait(0.05):
            if started.exists():
                signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGINT)
                return

    sender = threading.Thread(target=interrupt_once_started)
    sender.start()
    try:
        with pytest.raises(KeyboardInterrupt):
            run_node_tests(mapping, EnumDIProfile.LOCAL, timeout_s=30)
    finally:
        over.set()
        sender.join()
    with pytest.raises(ProcessLookupError):
        os.kill(int(started.read_text()), 0)
    time.sleep(max(0, writes_at + 2 - time.time()))
    assert not late.exists()


def test_node_test_timeout_finished_tests_leave_nothing_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    late = tmp_path / "late.txt"
    writes_at = time.time() + 14
    helper = (
        f"import time; time.sleep(max(0, {writes_at} - time.time())); "
        f"open({str(late)!r}, 'w').close()"
    )
    mapping = _mapping(
        tmp_path,
        "import subprocess, sys\n\n\ndef test_quick():\n"
        f"    subprocess.Popen([sys.executable, '-c', {helper!r}])\n",
    )
    result = run_node_tests(mapping, EnumDIProfile.LOCAL, timeout_s=60)
    assert (result.total, result.passed) == (1, 1)
    time.sleep(max(0, writes_at + 2 - time.time()))
    assert not late.exists()


def test_node_test_timeout_ignores_a_result_written_by_a_run_out_of_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    # the exit handler holds the child after it has written its result file
    mapping = _mapping(
        tmp_path,
        "import atexit, time\n\natexit.register(time.sleep, 40)\n\n\n"
        "def test_good():\n    pass\n",
    )
    result = run_node_tests(mapping, EnumDIProfile.LOCAL, timeout_s=10)
    assert (result.status.value, result.errored, result.total) == ("error", 1, 0)


def test_node_test_timeout_leaves_no_temporary_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    holder = tmp_path / "temporary"
    holder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(holder))
    mapping = _mapping(tmp_path, "def test_good():\n    pass\n")
    run_node_tests(mapping, EnumDIProfile.LOCAL, timeout_s=60)
    assert list(holder.iterdir()) == []
