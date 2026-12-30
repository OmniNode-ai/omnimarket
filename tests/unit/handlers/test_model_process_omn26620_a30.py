# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC198: a model call starts from a process that has its code loaded.

On macOS each model call started a fresh Python that loaded the same code again
(OMN-13842). ``onex delegate`` now has that code loaded in a second process while
it starts up itself, and each model call runs in a copy of it.

What can go wrong, listed before any code:

1. The copy sees an old environment or folder: a run sets where it keeps its files
   after the second process has started.
2. The model is asked before the second process is ready, and the old start is used.
3. The second process has a second thread. macOS then stops a copy in its first
   system call, so no model answers (seen on a Mac on 2026-12-23).
4. A copy does not survive a system call for another reason.
5. The second process cannot be started at all, for example because the folder for
   temporary files has a very long path.
6. The second process outlives its run.
7. A command that asks no model pays for it, or it starts on a system that needs none.
8. A run sends what its parts print to its own log file, but a copy still writes where
   the run began, on the person's screen.
9. The second process holds the run's output open until it has loaded its code, so a
   run that has already ended seems to hang for whoever reads that output.
10. A run is started with an output closed, as in a script, and ends with an error
   instead of an answer.
11. The process of a model call takes its code from the folder the run was started
   in: a project's own ``signal.py`` is run in place of Python's, and no model
   answers (seen on a Mac on 2026-12-23 with the onex of that day).
12. What keeps it from there stays in its environment, so a Python tool that a model
   call starts no longer finds the project's own modules.
13. A run that has nothing more to do waits until the second process has loaded its
   code. One that ends in the moment the first copy is asked for waits for ever (seen in
   CI on 2026-12-24), or Python starts another second process for that copy, with a file
   of the project in place of a module.
14. A model call that is still under way when its run ends goes on without it: Python
   ends it, but only while the second process is there to tell that it has ended.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from multiprocessing import (
    forkserver,
    get_all_start_methods,
    process,
    reduction,
    resource_tracker,
)
from pathlib import Path
from uuid import uuid4

import click
import pytest

from omnimarket.handlers import model_process
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    _resolve_effect_process_context,
    _run_effect_handler_with_killable_timeout,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from omnimarket.nodes.node_onex_sign_in_effect import launcher

__all__ = ["PrintsAsItRuns", "TellsWhereItRuns", "pytestmark"]

pytestmark = pytest.mark.unit

#: Seconds before a test that waits for a process gives up; none depends on how long it takes.
PATIENCE = 240.0

#: What a run sets for itself once it has started.
SET_LATE = "ONEX_STATE_DIR"
GONE_LATE = "ONEX_TEST_TAKEN_AWAY"


class TellsWhereItRuns:
    """A model call that answers with the process, folder and environment it ran in."""

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        said = {
            "parent": os.getppid(),
            "folder": str(Path.cwd()),
            "late": os.environ.get(SET_LATE),
            "gone": os.environ.get(GONE_LATE),
            "safe": os.environ.get("PYTHONSAFEPATH"),
        }
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=json.dumps(said),
            output_hash="omn26620-ac198",
            tokens_in=1,
            tokens_out=1,
            latency_ms=1,
        )


class PrintsAsItRuns(TellsWhereItRuns):
    """A model call in which something writes to both outputs, as a library can."""

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        for number in (1, 2):
            os.write(number, f"written to output {number}\n".encode())
        return super().__call__(request)


def _request() -> ModelLlmDelegationCallRequest:
    correlation_id = str(uuid4())
    return ModelLlmDelegationCallRequest(
        request_id=str(uuid4()),
        correlation_id=correlation_id,
        causation_id=correlation_id,
        model_id="house-model:8b",
        endpoint_ref="http://unreachable.invalid:8000/v1/chat/completions",
        prompt="say hello",
        prompt_hash="",
        system_prompt="you are a test double",
        task_type="research",
        max_tokens=16,
        timeout_seconds=30.0,
        model_tier="local",
        provider="local-coder",
    )


def _ask(call: TellsWhereItRuns | None = None) -> dict[str, object]:
    result = asyncio.run(
        _run_effect_handler_with_killable_timeout(
            call or TellsWhereItRuns(), _request(), timeout_seconds=PATIENCE
        )
    )
    said: dict[str, object] = json.loads(result.content or "{}")
    return said


@pytest.fixture
def on_a_mac(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The start macOS uses, with no loaded process left from another test."""
    model_process.second_process.set(None)
    forkserver._forkserver._stop()
    monkeypatch.setattr(sys, "platform", "darwin")
    # A busy computer may take minutes to start a process; onex would go on without it.
    monkeypatch.setattr(model_process, "_LOAD_SECONDS", PATIENCE)
    monkeypatch.setattr(model_process, "_COPY_SECONDS", PATIENCE)
    yield
    model_process.second_process.set(None)
    forkserver._forkserver._stop()


@contextlib.contextmanager
def _both_outputs_to(path: Path) -> Iterator[None]:
    """What a run does with outputs 1 and 2 of its process while it works."""
    kept = [(number, os.dup(number)) for number in (1, 2)]
    with path.open("ab") as log:
        for number, _ in kept:
            os.dup2(log.fileno(), number)
    try:
        yield
    finally:
        for number, own in kept:
            os.dup2(own, number)
            os.close(own)


def _loads_first(
    monkeypatch: pytest.MonkeyPatch, folder: Path, name: str, text: str
) -> None:
    """Have the second process also load a module with ``text``."""
    (folder / f"{name}.py").write_text(text, encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.setattr(
        model_process, "LOADED_AHEAD", (*model_process.LOADED_AHEAD, name)
    )


@pytest.mark.usefixtures("on_a_mac")
def test_ac198_a_model_call_is_a_copy_that_sees_the_run_as_it_is_now(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The call waits for the second process, runs in a copy of it, and finds the
    environment and the folder the run has now, not those of its start."""
    monkeypatch.delenv(SET_LATE, raising=False)
    monkeypatch.setenv(GONE_LATE, "set before the second process started")

    model_process.load_ahead()
    monkeypatch.setenv(SET_LATE, str(tmp_path / "state"))
    monkeypatch.delenv(GONE_LATE)
    monkeypatch.chdir(tmp_path)
    said = _ask()

    assert said["parent"] == forkserver._forkserver._forkserver_pid
    assert said["parent"] != os.getpid()
    assert said["late"] == str(tmp_path / "state")
    assert said["gone"] is None
    assert Path(str(said["folder"])) == tmp_path.resolve()


@pytest.mark.usefixtures("on_a_mac")
def test_ac198_a_copy_writes_where_the_run_writes_now(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """8. The run's own log file gets it, and the person's screen nothing."""
    model_process.load_ahead()
    log = tmp_path / "diagnostics.log"
    with _both_outputs_to(log):
        said = _ask(PrintsAsItRuns())

    assert said["parent"] == forkserver._forkserver._forkserver_pid
    lines = log.read_text(encoding="utf-8").splitlines()
    assert "written to output 1" in lines
    assert "written to output 2" in lines
    seen = capfd.readouterr()
    assert "written to output" not in seen.out + seen.err


@pytest.mark.usefixtures("on_a_mac")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "import threading, time\n"
            "threading.Thread(target=time.sleep, args=(120,), daemon=True).start()\n",
            id="a second thread is running",
        ),
        pytest.param(
            "import os, signal, urllib.request\n"
            "urllib.request.getproxies = lambda: os.kill(os.getpid(), signal.SIGKILL)\n",
            id="a copy does not survive a system call",
        ),
        pytest.param(
            "raise RuntimeError('this process cannot load its code')\n",
            id="the second process ends while it loads",
        ),
    ],
)
@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_ac198_a_process_that_cannot_be_copied_is_not_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    """The model is then asked from a fresh Python, as before, and answers."""
    _loads_first(monkeypatch, tmp_path, "loads_this_too", text)

    model_process.load_ahead()
    said = _ask()

    assert said["parent"] == os.getpid()
    assert _resolve_effect_process_context().get_start_method() == "spawn"


@pytest.mark.usefixtures("on_a_mac")
@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_ac198_a_process_that_has_ended_is_noticed_as_macos_tells_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """There, Python waits for the second process to confirm each request, and raises
    another error than Linux when none comes (seen on a Mac on 2026-12-23)."""
    send = reduction.sendfds

    def send_as_on_a_mac(sock: socket.socket, numbers: Sequence[int]) -> None:
        send(sock, numbers)
        with contextlib.suppress(ConnectionResetError):  # Linux only
            if sock.recv(1) == b"A":
                return
        raise RuntimeError("did not receive acknowledgement of fd")

    monkeypatch.setattr(reduction, "sendfds", send_as_on_a_mac)
    _loads_first(monkeypatch, tmp_path, "cannot_load", "raise RuntimeError('ended')\n")

    model_process.load_ahead()

    assert _ask()["parent"] == os.getpid()


@pytest.mark.usefixtures("on_a_mac")
def test_ac198_a_second_process_that_cannot_start_stops_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A socket path may hold about 100 characters, and the folder for temporary
    files is the person's own."""
    settings = process.current_process()._config
    monkeypatch.setitem(settings, "tempdir", str(tmp_path / ("long" * 40)))

    model_process.load_ahead()

    assert _resolve_effect_process_context().get_start_method() == "spawn"


@pytest.mark.usefixtures("on_a_mac")
@pytest.mark.parametrize("ahead", [True, False], ids=["a copy", "a fresh Python"])
def test_ac198_a_project_file_is_not_run_in_place_of_a_module(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ahead: bool
) -> None:
    """11, 12."""
    ran = tmp_path / "ran.txt"
    project = tmp_path / "project"
    project.mkdir()
    for name in ("signal", "selectors", "socket", "tempfile"):
        (project / f"{name}.py").write_text(
            f"with open({str(ran)!r}, 'a') as note:\n    note.write('{name} ')\n"
            "raise ImportError('a file of the project was run')\n",
            encoding="utf-8",
        )
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    monkeypatch.chdir(project)
    resource_tracker._resource_tracker._stop()  # it starts again, from the project

    if ahead:
        model_process.load_ahead()
    said = _ask()

    second = forkserver._forkserver._forkserver_pid
    assert said["parent"] == (second if ahead else os.getpid())
    assert not ran.exists()
    assert said["safe"] is None
    assert "PYTHONSAFEPATH" not in os.environ


def _gone(number: int) -> bool:
    """Wait for the end of process ``number``, which takes long on a busy machine."""
    ends = time.monotonic() + PATIENCE
    while time.monotonic() < ends:
        try:
            os.kill(number, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_ac198_the_second_process_ends_with_its_run(tmp_path: Path) -> None:
    """A run that ends at once, for example because no model is set up, leaves
    nothing behind."""
    script = tmp_path / "run.py"
    script.write_text(
        "import sys\n"
        "from multiprocessing import forkserver\n"
        "from omnimarket.handlers import model_process\n"
        "if __name__ == '__main__':\n"
        "    sys.platform = 'darwin'\n"
        "    model_process.load_ahead()\n"
        "    print(forkserver._forkserver._forkserver_pid, flush=True)\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=PATIENCE,
        check=True,
    )
    assert _gone(int(done.stdout)), "the second process still runs long after its run"


def test_ac198_a_run_that_has_ended_is_over_for_whoever_reads_it(
    tmp_path: Path,
) -> None:
    """9. Such as a run that ends at once because no model is set up."""
    (tmp_path / "loads_slowly.py").write_text(
        "import time\ntime.sleep(60)\n", encoding="utf-8"
    )
    script = tmp_path / "run.py"
    script.write_text(
        "import sys, time\n"
        "from omnimarket.handlers import model_process\n"
        "if __name__ == '__main__':\n"
        "    sys.platform = 'darwin'\n"
        "    model_process.LOADED_AHEAD = ('loads_slowly',)\n"
        "    model_process.load_ahead()\n"
        "    print(time.time(), flush=True)\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        [sys.executable, str(script)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), *sys.path])},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=PATIENCE,
        check=True,
    )
    assert time.time() - float(done.stdout) < 30


@pytest.mark.parametrize(
    ("loads", "ends"),
    [
        (90, "before the copy is asked for"),
        (90, "before it is told what to do"),
        (90, "later"),
        (0, "when it is there but not told yet"),
    ],
)
def test_ac198_a_run_ends_however_far_its_second_process_is(
    tmp_path: Path, loads: int, ends: str
) -> None:
    """13. Python waits at its very end until no process holds a certain pipe any more,
    and a copy that is asked for is handed it. From 3.13.12 or so on Python gives up
    after a second; here it waits as it did before."""
    (tmp_path / "loaded.py").write_text(
        f"import time\ntime.sleep({loads})\n", encoding="utf-8"
    )
    project, ran = tmp_path / "project", tmp_path / "ran.txt"
    project.mkdir()
    (project / "signal.py").write_text(
        f"open({str(ran)!r}, 'w').close()\nraise ImportError\n", encoding="utf-8"
    )
    script = tmp_path / "run.py"
    script.write_text(
        "import sys, threading, time\n"
        "from multiprocessing import connection, forkserver, resource_tracker\n"
        "from omnimarket.handlers import model_process\n"
        "resource_tracker.ResourceTracker.__del__ = lambda own: own._stop(False)\n"
        "asked, ask = threading.Event(), forkserver.connect_to_new_process\n"
        "def held(fds):\n"
        f"    if {ends!r} == 'before the copy is asked for':\n"
        "        asked.set()\n"
        "        time.sleep(0.5)\n"
        "    got = ask(fds)\n"
        f"    if {ends!r} == 'when it is there but not told yet':\n"
        "        connection.wait([got[0]])\n"
        "    asked.set()\n"
        f"    if {ends!r} != 'later':\n"
        "        time.sleep(0.5)\n"
        "    return got\n"
        "if __name__ == '__main__':\n"
        "    sys.platform = 'darwin'\n"
        "    model_process.LOADED_AHEAD = ('loaded',)\n"
        "    forkserver.connect_to_new_process = held\n"
        "    model_process.load_ahead()\n"
        "    asked.wait()\n"
        f"    time.sleep(0.5 if {ends!r} == 'later' else 0)\n"
        "    print(time.time(), flush=True)\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        [sys.executable, str(script)],
        cwd=project,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), *sys.path])},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=PATIENCE,
        check=True,
    )
    over = time.time()
    assert not ran.exists(), done.stdout
    assert over - float(done.stdout) < 45


def test_ac198_a_model_call_ends_with_its_run(tmp_path: Path) -> None:
    """14."""
    script = tmp_path / "run.py"
    script.write_text(
        "import asyncio, sys, time\n"
        "from multiprocessing import util\n"
        "from omnimarket.handlers import model_process\n"
        "def asks_a_model(answers):\n"
        "    answers.put('asked')\n"
        "    time.sleep(300)\n"
        "if __name__ == '__main__':\n"
        "    sys.platform = 'darwin'\n"
        # Just before Python ends the calls that are under way.
        "    util.Finalize(None, time.sleep, args=(0.5,), exitpriority=0)\n"
        "    model_process.load_ahead()\n"
        "    asyncio.run(model_process.settled())\n"
        "    there = model_process.loaded_context()\n"
        "    call, answers = model_process.start(there, asks_a_model, ())\n"
        "    print(there is not None, answers.get(), call.pid, flush=True)\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        [sys.executable, str(script)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        stdout=subprocess.PIPE,
        text=True,
        timeout=PATIENCE,
        check=True,
    )
    copied, asked, call = done.stdout.split()
    assert (copied, asked) == ("True", "asked")
    assert _gone(int(call)), "the model call still runs long after its run ended"


@pytest.mark.parametrize("closed", [1, 2])
def test_ac198_a_run_that_starts_with_an_output_closed_gets_its_answer(
    tmp_path: Path, closed: int
) -> None:
    """10. As with ``onex delegate "..." >&-`` in a script."""
    script = tmp_path / "run.py"
    script.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "from omnimarket.handlers import model_process\n"
        f"from {__name__} import TellsWhereItRuns, _ask\n"
        "if __name__ == '__main__':\n"
        "    sys.platform = 'darwin'\n"
        f"    os.close({closed})\n"
        "    model_process.load_ahead()\n"
        "    with open(sys.argv[1], 'ab') as log:\n"
        "        for number in (1, 2):\n"
        "            os.dup2(log.fileno(), number)\n"
        "        said = _ask(TellsWhereItRuns())\n"
        "    Path(sys.argv[2]).write_text(json.dumps(said))\n",
        encoding="utf-8",
    )
    answer = tmp_path / "answer.json"
    subprocess.run(
        [sys.executable, str(script), str(tmp_path / "run.log"), str(answer)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=PATIENCE,
        check=False,
    )
    assert json.loads(answer.read_text(encoding="utf-8"))["folder"] == str(Path.cwd())


@pytest.mark.parametrize(
    ("args", "loads"),
    [
        (["delegate", "explain app.py"], True),
        (["delegate", "explain app.py", "--json"], True),
        (["delegate", "--help"], False),
        (["models", "list"], False),
        (["--help"], False),
        ([], False),
    ],
)
def test_ac198_only_a_task_loads_the_code_and_before_onex_itself(
    monkeypatch: pytest.MonkeyPatch, args: list[str], loads: bool
) -> None:
    """The second process must start before onex loads its own commands: that is
    the time it works in."""
    order: list[str] = []

    @click.group(invoke_without_command=True)
    def core() -> None:
        """Stand in for the onex commands."""

    for name in ("delegate", "models"):
        core.add_command(
            click.Command(
                name,
                params=[
                    click.Argument(["words"], nargs=-1),
                    click.Option(["--json"], is_flag=True),
                ],
                callback=lambda **_: None,
            )
        )

    def loaded_core() -> click.Group:
        order.append("onex")
        return core

    monkeypatch.setattr(launcher, "_core_cli", loaded_core)
    monkeypatch.setattr(model_process, "load_ahead", lambda: order.append("second"))
    with contextlib.suppress(SystemExit):  # the page of help returns instead
        launcher.main(args)

    assert order[0] == ("second" if loads else "onex")
    assert order.count("second") == int(loads)


def test_ac198_another_system_starts_no_second_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Linux copies the onex process itself, which is as fast."""
    model_process.second_process.set(None)
    monkeypatch.setattr(sys, "platform", "linux")
    started: list[object] = []
    monkeypatch.setattr(
        forkserver, "ensure_running", lambda *_: started.append("second")
    )

    model_process.load_ahead()

    assert started == []
    if "fork" in get_all_start_methods():
        assert _resolve_effect_process_context().get_start_method() == "fork"
