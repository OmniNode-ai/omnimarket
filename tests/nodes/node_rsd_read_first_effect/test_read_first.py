# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_read_first_effect on real git worktrees running real pytest (OMN-28203)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_rsd_read_first_effect.handlers import (
    handler_rsd_read_first,
)
from omnimarket.nodes.node_rsd_read_first_effect.handlers.handler_rsd_read_first import (
    HandlerRsdReadFirst,
    load_read_first_settings,
)
from omnimarket.nodes.node_rsd_read_first_effect.models import (
    EnumReadFirstVerdict,
    ModelReadFirstReading,
    ModelReadFirstRequest,
    ModelReadFirstResult,
)
from omnimarket.nodes.node_rsd_read_first_effect.runtime_rsd_read_first import (
    main,
    render,
)

pytestmark = pytest.mark.unit

RUNNERS = (("python", "-m", "pytest"),)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


# The merged contract most cases start from: it binds AC1 and AC2, live, with the words ``_line`` quotes.
_BOUND = """\
requirements:
  - id: r
    acceptance:
      - {id: AC1, statement: the thing works}
      - {id: AC2, statement: the thing works}
dod_evidence:
  - {id: a, binds_ac: [AC1, AC2]}
"""


def _worktree(tmp_path: Path, *, bound: bool = True) -> Path:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "pytest.ini").write_text("[pytest]\n")
    (repo / "tests" / "test_done.py").write_text(
        "import pytest\n\n\n"
        "def test_built():\n    print('built-marker')\n\n\n"
        "def test_broken():\n    assert False\n\n\n"
        "@pytest.mark.skip(reason='x')\ndef test_skipped():\n    pass\n\n\n"
        "def test_slow():\n    import time\n\n    time.sleep(30)\n"
    )
    if bound:
        (repo / "contracts").mkdir()
        (repo / "contracts" / "OMN-1.yaml").write_text(_BOUND)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return repo


def _line(label: str, falsifier: str) -> str:
    return f"> - [ ] {label}: the thing works -- falsifier: {falsifier}\n"


def _command(selector: str, target: str = "tests/test_done.py") -> str:
    return f"`python -m pytest {target} -q -s -k {selector}` fails at the merge base"


def _store(document: dict[str, object] | None = None) -> InMemoryOverlayStore:
    """A settings store, holding this node's record when a document is given."""
    store = InMemoryOverlayStore()
    if document is not None:
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": "node_rsd_read_first_effect",
                    "document": document,
                    "loaded_at": datetime.now(tz=UTC).isoformat(),
                }
            )
        )
    return store


def _declare(patch: pytest.MonkeyPatch, store: InMemoryOverlayStore) -> None:
    """Make ``store`` the store the process declares, whatever this host declares."""
    patch.setattr(
        handler_rsd_read_first, "resolve_declared_overlay_store", lambda _: store
    )


def _run(
    tmp_path: Path,
    lines: str,
    labels: tuple[str, ...] = ("AC1",),
    *,
    repo: Path | None = None,
    time_limit: float = 120,
    runners: tuple[tuple[str, ...], ...] = RUNNERS,
) -> ModelReadFirstResult:
    repo = repo or _worktree(tmp_path)
    criteria = tmp_path / "criteria.txt"
    criteria.write_text(f"ticket-criteria: OMN-1\n{lines}")
    request = ModelReadFirstRequest(
        ticket="OMN-1",
        labels=labels,
        criteria_file=str(criteria),
        worktree=str(repo),
    )
    store = _store(
        {
            "time_limit_seconds": time_limit,
            "allowed_runners": [list(runner) for runner in runners],
        }
    )
    with pytest.MonkeyPatch.context() as patch:
        _declare(patch, store)
        return HandlerRsdReadFirst().handle(request)


def _assert_proceed(result: ModelReadFirstResult, *needles: str) -> None:
    assert result.verdict is EnumReadFirstVerdict.PROCEED
    assert render(result).startswith("RSD-READ-FIRST PROCEED reason=")
    assert "NOTHING-CHANGED" not in render(result)
    for needle in needles:
        assert needle in result.reason


def test_already_met_answers_nothing_changed_with_readings(tmp_path: Path) -> None:
    lines = _line("AC1", _command("built")) + _line("AC2", _command("built"))
    result = _run(tmp_path, lines, ("AC1", "AC2"))

    assert result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED, result.reason
    assert [r.label for r in result.readings] == ["AC1", "AC2"]
    assert all(r.exit_code == 0 for r in result.readings)
    assert "built-marker" in result.readings[0].output_tail
    text = render(result)
    assert text.startswith("RSD-READ-FIRST NOTHING-CHANGED")
    assert "command=python -m pytest tests/test_done.py -q -s -k built" in text
    assert "exit=0" in text


def test_proceed_no_runnable_falsifier(tmp_path: Path) -> None:
    _assert_proceed(
        _run(tmp_path, _line("AC1", "read the TERMINAL row")),
        "AC1",
        "no runnable command",
    )


def test_proceed_command_outside_the_runner_list(tmp_path: Path) -> None:
    repo = _worktree(tmp_path)
    marker = tmp_path / "ran"
    result = _run(tmp_path, _line("AC1", f"`touch {marker}` passes"), repo=repo)

    _assert_proceed(result, "AC1", "not an allowed test runner")
    assert not marker.exists()


@pytest.mark.parametrize(
    "arguments",
    [
        "tests/test_done.py && touch x",
        "tests/test_done.py --basetemp=tests",
        "tests/test_done.py -p evil",
        "tests/test_done.py --co",
        "../outside.py",
        "-q",
    ],
)
def test_proceed_refused_arguments(tmp_path: Path, arguments: str) -> None:
    result = _run(tmp_path, _line("AC1", f"`python -m pytest {arguments}` passes"))

    _assert_proceed(result, "AC1")
    assert result.readings == ()


def test_proceed_selects_no_test(tmp_path: Path) -> None:
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("absent_name"))), "AC1", "selects no test"
    )


def test_proceed_every_selected_test_skipped(tmp_path: Path) -> None:
    _assert_proceed(_run(tmp_path, _line("AC1", _command("skipped"))), "AC1", "skipped")


def test_proceed_missing_test_file(tmp_path: Path) -> None:
    lines = _line("AC1", _command("built", "tests/test_absent.py"))
    _assert_proceed(_run(tmp_path, lines), "AC1", "missing file tests/test_absent.py")


def test_proceed_non_zero_exit_names_the_failing_criterion(tmp_path: Path) -> None:
    lines = _line("AC1", _command("built")) + _line("AC2", _command("broken"))
    result = _run(tmp_path, lines, ("AC1", "AC2"))

    _assert_proceed(result, "AC2", "exit 1")
    assert [r.exit_code for r in result.readings] == [0, 1]


def test_proceed_label_not_quoted(tmp_path: Path) -> None:
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("built")), ("AC1", "AC9")), "AC9"
    )


def test_proceed_dirty_worktree(tmp_path: Path) -> None:
    repo = _worktree(tmp_path)
    (repo / "new.txt").write_text("x")
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("built")), repo=repo), "not clean"
    )


def test_proceed_head_is_not_the_default_branch_head(tmp_path: Path) -> None:
    repo = _worktree(tmp_path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "ahead")
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("built")), repo=repo),
        "default branch head",
    )


def test_time_limit_stops_the_run_and_names_the_limit(tmp_path: Path) -> None:
    started = datetime.now(tz=UTC)
    result = _run(tmp_path, _line("AC1", _command("slow")), time_limit=3)

    assert (datetime.now(tz=UTC) - started).total_seconds() < 20
    _assert_proceed(result, "AC1", "time limit of 3s")


def test_time_limit_has_a_contract_default_with_no_store_record() -> None:
    settings = load_read_first_settings(environ={}, store=_store())

    assert settings.time_limit_seconds == 540
    assert ("uv", "run", "pytest") in (settings.allowed_runners or ())


def test_time_limit_has_a_contract_default_with_no_store() -> None:
    assert load_read_first_settings(environ={}).time_limit_seconds == 540


def test_time_limit_settings_store_override_replaces_the_default() -> None:
    settings = load_read_first_settings(
        environ={}, store=_store({"time_limit_seconds": 7})
    )

    assert settings.time_limit_seconds == 7
    assert ("uv", "run", "pytest") in (settings.allowed_runners or ())


def test_proceed_settings_record_is_invalid(tmp_path: Path) -> None:
    _assert_proceed(
        _run(tmp_path, _line("AC1", _command("built")), time_limit=-1),
        "settings could not be read",
    )


def test_already_met_command_line_reads_the_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _declare(monkeypatch, _store({"allowed_runners": [list(RUNNERS[0])]}))
    repo = _worktree(tmp_path)
    criteria = tmp_path / "criteria.txt"
    criteria.write_text(_line("AC1", _command("built")))

    code = main(
        [
            "--ticket",
            "OMN-1",
            "--labels",
            "AC1",
            "--criteria-file",
            str(criteria),
            "--worktree",
            str(repo),
        ]
    )

    assert code == 0
    assert capsys.readouterr().out.startswith("RSD-READ-FIRST NOTHING-CHANGED")


_RECORDED = {
    "uv run pytest tests/nodes/x/test_y.py -q, failing at the merge base": (
        "uv run pytest tests/nodes/x/test_y.py -q"
    ),
    "uv run pytest tests/k8s -q -k render_landing fails at the merge base, and on the change passes": (
        "uv run pytest tests/k8s -q -k render_landing"
    ),
}


@pytest.mark.parametrize(
    ("falsifier", "command"),
    [
        *_RECORDED.items(),
        ("uv run pytest tests/k8s passes on the change", "uv run pytest tests/k8s"),
        ("uv run pytest tests/k8s -q which is red today", "uv run pytest tests/k8s -q"),
        (
            "uv run pytest tests/k8s -q where the node is new",
            "uv run pytest tests/k8s -q",
        ),
        (
            "uv run pytest tests/k8s -q with the new renderer",
            "uv run pytest tests/k8s -q",
        ),
        ("uv run pytest tests/k8s -q on the change", "uv run pytest tests/k8s -q"),
        ("uv run pytest tests/k8s -q at the merge base", "uv run pytest tests/k8s -q"),
        ("uv run pytest tests/k8s -q (red today)", "uv run pytest tests/k8s -q"),
        ("uv run pytest tests/k8s -q -- red today", "uv run pytest tests/k8s -q"),
        (
            'uv run pytest tests/k8s -k "render and (a or b)" fails today',
            'uv run pytest tests/k8s -k "render and (a or b)"',
        ),
    ],
)
def test_already_met_plain_falsifier_command_is_cut_before_the_prose(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    falsifier: str,
    command: str,
) -> None:
    """The runner is replaced: what is asserted is the argv taken from the line."""
    repo = _worktree(tmp_path)
    for name in ("tests/nodes/x/test_y.py", "tests/k8s/test_render.py"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("def test_render_landing():\n    pass\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "targets (OMN-1)")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    ran: list[list[str]] = []

    def passing(
        label: str,
        text: str,
        argv: list[str],
        worktree: Path,
        report: Path,
        deadline: float,
        limit: float,
    ) -> ModelReadFirstReading:
        ran.append(argv)
        report.write_text('<testsuites><testsuite tests="1"/></testsuites>')
        report.with_suffix(".standins").write_text("armed\n")
        return ModelReadFirstReading(
            label=label, command=text, exit_code=0, output_tail=""
        )

    monkeypatch.setattr(handler_rsd_read_first, "_run", passing)
    result = _run(
        tmp_path,
        _line("AC1", falsifier),
        repo=repo,
        runners=(("uv", "run", "pytest"), ("uv", "run", "python", "-m", "pytest")),
    )

    assert result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED, result.reason
    assert [r.command for r in result.readings] == [command]
    assert ran == [shlex.split(command)]


def test_already_met_plain_falsifier_runs_real_pytest(tmp_path: Path) -> None:
    lines = _line(
        "AC1",
        "python -m pytest tests/test_done.py -q -s -k built, failing at the merge base",
    )
    result = _run(tmp_path, lines)

    assert result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED, result.reason
    assert "built-marker" in result.readings[0].output_tail


@pytest.mark.parametrize(
    ("falsifier", "needle"),
    [
        # A second file or option after the cut would be left out of the run.
        ("python -m pytest tests/test_done.py -k built, tests/test_other.py", "cut"),
        ("python -m pytest tests/test_done.py -k built with -m slow", "cut"),
        # A second command after the cut would not be run.
        (
            "python -m pytest tests/test_done.py -k built, and python -m pytest tests/b",
            "cut",
        ),
        # A stop word where an option's value belongs.
        ("python -m pytest tests/test_done.py -k passes", "cut"),
        # A comma or parenthesis inside a word.
        ("python -m pytest tests/test_done.py::test_built[a,b]", "cut"),
        ("python -m pytest tests/test_done.py -k built(x)", "cut"),
        # An unclosed quote.
        ("python -m pytest tests/test_done.py -k 'built fails", "cut"),
        ("python -m pytest tests/test_done.py && touch x", "cut"),
        ("python -m pytest tests/test_absent.py fails today", "missing file"),
        ("python -m pytest tests/test_done.py -q -k absent_name, red", "no test"),
        ("python -m pytest fails at the merge base", "names no test file"),
        ("run python -m pytest tests/test_done.py", "no runnable command"),
    ],
)
def test_proceed_plain_falsifier_in_doubt(
    tmp_path: Path, falsifier: str, needle: str
) -> None:
    _assert_proceed(_run(tmp_path, _line("AC1", falsifier)), "AC1", needle)


# OMN-28221: the recorded case. The component calls a handler it holds; the test hands it its own handler, which
# raises an error the real handler never raises (it returns a failed outcome instead), so the defect stays live.
_REAL_HANDLER = """
class Handler:
    def handle(self, request):
        return {"published": False}
"""
_COMPONENT = """
def drain(handler, record):
    try:
        result = handler.handle(record)
    except TimeoutError:
        return "kept"
    return "sent" if result["published"] else "dropped"
"""
_STAND_IN_TEST = """
from product.component import drain


class _ScriptedHandler:
    def handle(self, request):
        raise TimeoutError


def test_timeout_keeps_the_record():
    assert drain(_ScriptedHandler(), 1) == "kept"
"""
# Fakes that must stay NOTHING-CHANGED: an outside service's client, a test calling its own fake, a socket server's
# argument-less handle, and the real handler over a faked broker.
_OUTSIDE_FAKE_TEST = """
from product.component import drain
from product.real import Handler


class _Broker:
    def publish(self, request):
        return {"published": True}


class _Client:
    def handle(self, request):
        return {"published": True}


class _Server:
    def handle(self):
        return None


def test_real_handler_over_a_faked_broker():
    assert drain(Handler(), 1) == "dropped"
    assert _Broker().publish(1)["published"]


def test_the_test_calls_its_own_fake():
    assert _Client().handle(1)["published"]
    _Server().handle()
"""


def _component_repo(tmp_path: Path, test_source: str) -> Path:
    repo = _worktree(tmp_path)
    (repo / "pytest.ini").write_text("[pytest]\npythonpath = .\n")
    (repo / "product").mkdir()
    (repo / "product" / "__init__.py").write_text("")
    (repo / "product" / "real.py").write_text(_REAL_HANDLER)
    (repo / "product" / "component.py").write_text(_COMPONENT)
    (repo / "tests" / "test_component.py").write_text(test_source)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "component (OMN-1)")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return repo


_COMPONENT_COMMAND = "`python -m pytest tests/test_component.py -q` passes"


def test_stand_in_handler_in_a_passing_falsifier_answers_proceed(
    tmp_path: Path,
) -> None:
    repo = _component_repo(tmp_path, _STAND_IN_TEST)
    result = _run(tmp_path, _line("AC1", _COMPONENT_COMMAND), repo=repo)

    _assert_proceed(
        result,
        "AC1",
        "tests/test_component.py:_ScriptedHandler.handle",
        "add that failing test",
    )
    assert [r.exit_code for r in result.readings] == [0]


def test_outside_fake_answers_nothing_changed(tmp_path: Path) -> None:
    repo = _component_repo(tmp_path, _OUTSIDE_FAKE_TEST)
    result = _run(tmp_path, _line("AC1", _COMPONENT_COMMAND), repo=repo)

    assert result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED, result.reason

    # The same repository with the stand-in: the pass above was read with the watch on, not left unread.
    (repo / "tests" / "test_component.py").write_text(_STAND_IN_TEST)
    _git(repo, "commit", "-q", "-am", "stand-in")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _assert_proceed(
        _run(tmp_path, _line("AC1", _COMPONENT_COMMAND), repo=repo),
        "_ScriptedHandler.handle",
    )


def test_watch_not_loaded_answers_proceed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that writes no watch file is one whose stand-ins are unread."""
    monkeypatch.setattr(handler_rsd_read_first, "_WATCH_SUFFIX", ".unwritten")
    real = handler_rsd_read_first._run

    def without_watch_file(
        label: str,
        command: str,
        argv: list[str],
        worktree: Path,
        report: Path,
        deadline: float,
        limit: float,
    ) -> ModelReadFirstReading:
        reading = real(label, command, argv, worktree, report, deadline, limit)
        report.with_suffix(".unwritten").unlink()
        return reading

    monkeypatch.setattr(handler_rsd_read_first, "_run", without_watch_file)
    result = _run(tmp_path, _line("AC1", _command("built")))

    _assert_proceed(result, "AC1", "watch did not load")


def test_node_loads_without_test_tools() -> None:
    """The watch is a file the node copies into a falsifier's own run; no module the node loads imports pytest."""
    code = (
        "import sys; sys.modules['pytest'] = None; "
        "import omnimarket.nodes.node_rsd_read_first_effect.runtime_rsd_read_first"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], check=False, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr


_ALLOWED = (("uv", "run", "pytest"), ("uv", "run", "python", "-m", "pytest"))
_LINES: list[dict[str, object]] = json.loads(
    Path(__file__)
    .with_name("recorded_falsifier_lines.json")
    .read_text(encoding="utf-8")
)


def _read(tmp_path: Path, falsifier: str) -> list[str] | None:
    """The commands the reader takes from one falsifier line, as written, or ``None`` when it goes on to the work."""
    criteria = tmp_path / "criteria.txt"
    criteria.write_text(_line("AC1", falsifier), encoding="utf-8")
    request = ModelReadFirstRequest(
        ticket="OMN-1",
        labels=("AC1",),
        criteria_file=str(criteria),
        worktree=str(tmp_path),
    )
    try:
        found = handler_rsd_read_first._quoted_criteria(request, _ALLOWED)
    except handler_rsd_read_first._ProceedError:
        return None
    return [command for criterion in found for command in criterion.commands]


@pytest.mark.parametrize(
    "recorded", _LINES, ids=[f"line{i}" for i in range(len(_LINES))]
)
def test_spelling_recorded_line_gives_its_stored_answer(
    tmp_path: Path, recorded: dict[str, object]
) -> None:
    assert _read(tmp_path, str(recorded["line"])) == recorded["commands"]


_TAIL = "tests/k8s/test_render.py -q -k render_landing"
_SPELLINGS = [
    f"{env}{runner} {_TAIL}"
    for env in ("", "env -u PYTHONPATH ")
    for runner in (
        "pytest",
        "python -m pytest",
        "python3 -m pytest",
        "uv run pytest",
        "uv run python -m pytest",
        "uv run --frozen pytest",
        "uv run --frozen python -m pytest",
    )
]


@pytest.mark.parametrize("ticks", ["", "`"])
@pytest.mark.parametrize("written", _SPELLINGS)
def test_spelling_of_the_runner_gives_the_same_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: str, ticks: str
) -> None:
    repo = _worktree(tmp_path)
    (repo / "tests" / "k8s").mkdir()
    (repo / "tests" / "k8s" / "test_render.py").write_text("")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "targets")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    ran: list[list[str]] = []

    def passing(
        label: str, text: str, argv: list[str], *_: object
    ) -> ModelReadFirstReading:
        ran.append(argv)
        report = Path(str(_[1]))
        report.write_text('<testsuites><testsuite tests="1"/></testsuites>')
        report.with_suffix(".standins").write_text("armed\n")
        return ModelReadFirstReading(
            label=label, command=text, exit_code=0, output_tail=""
        )

    monkeypatch.setattr(handler_rsd_read_first, "_run", passing)
    falsifier = f"{ticks}{written}{ticks} fails at the merge base"
    result = _run(tmp_path, _line("AC1", falsifier), repo=repo, runners=_ALLOWED)

    assert result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED, result.reason
    assert ran == [["uv", "run", "pytest", *_TAIL.split()]]
    assert [r.command for r in result.readings] == [f"uv run pytest {_TAIL}"]


@pytest.mark.parametrize(
    "falsifier",
    [
        "uv run pytest on the new test",
        "uv run pytest -k only_a_filter",
        "`uv run pytest -q -k only_a_filter` in omnimarket",
        "uv run pytest tests/a.py and pytest tests/b.py",
        "uv run pytest tests/a.py, then `gh run view 1`",
        "uv run pytest tests/a.py plus one dry run",
        "`uv run pytest tests/a.py` with `git log -1`",
        "uv run pytest tests/a.py | tee out",
        "uv run pytest tests/a.py > out",
        "uv run pytest tests/a.py 2>&1",
        "uv run pytest tests/a.py; echo done",
        "uv run pytest tests/a.py fails today; passes after",
        "uv run pytest tests/a.py && touch x",
        "uv run pytest tests/a.py $EXTRA",
        "uv run pytest $TARGET -q",
        "uv run pytest tests/a.py on the change with -k slow",
        "uv run pytest tests/a.py on the change, -k slow",
        "`uv run pytest tests/a.py` run with -m slow",
        "uv run pytest tests/a.py -q for the case -k slow",
        "uv run pytest tests/a.py --junit-xml=out.xml",
        "uv run pytest tests/a.py -k built or slow",
        "uv run pytest tests/a.py -k not slow",
        "uv run pytest tests/a.py -k passes",
        "uv run pytest tests/a.py -m not e2e",
        "uv run pytest tests/a.py over tests/b.py",
    ],
)
def test_spelling_in_doubt_is_not_read(tmp_path: Path, falsifier: str) -> None:
    assert _read(tmp_path, falsifier) is None


@pytest.mark.parametrize(
    ("falsifier", "command"),
    [
        (
            "uv run pytest tests/a.py -q asserting one row",
            "uv run pytest tests/a.py -q",
        ),
        (
            "pytest tests/a.py::test_b -k built exits 0",
            "pytest tests/a.py::test_b -k built",
        ),
    ],
)
def test_spelling_command_ends_at_the_first_word_pytest_cannot_hold(
    tmp_path: Path, falsifier: str, command: str
) -> None:
    assert _read(tmp_path, falsifier) == [command]


def test_spelling_bare_directory_after_the_command_is_not_dropped(
    tmp_path: Path,
) -> None:
    (tmp_path / "e2e").mkdir()

    assert _read(tmp_path, "uv run pytest tests/a.py e2e") is None
    assert _read(tmp_path, "uv run pytest tests/a.py and e2e") is None
    assert _read(tmp_path, "uv run pytest tests/a.py today") == [
        "uv run pytest tests/a.py"
    ]


@pytest.mark.parametrize(
    "prose",
    [
        "fails at origin/dev and passes on the change",
        "fails at origin/main.",
        "is red at 'origin/dev' today",
    ],
)
def test_spelling_a_branch_of_origin_in_prose_is_not_a_path(
    tmp_path: Path, prose: str
) -> None:
    command = "uv run pytest tests/a.py -q"
    assert _read(tmp_path, f"{command} {prose}") == [command]
    assert _read(tmp_path, f"`{command}` {prose}") == [command]


@pytest.mark.parametrize("flag", ["-k", "-m"])
def test_spelling_underscore_word_after_a_filter_value_is_a_doubt(
    tmp_path: Path, flag: str
) -> None:
    line = f"uv run pytest tests {flag} idle_converge already_attempted"
    assert _read(tmp_path, f"{line} in omnisprocket") is None
    assert _read(tmp_path, f"{line}.") is None


def test_spelling_repository_name_after_a_filter_value_is_not_a_doubt(
    tmp_path: Path,
) -> None:
    command = "uv run pytest tests -k idle"
    assert _read(tmp_path, f"{command} omni_sprocket fails") == [command]


_OWN_URL = "https://github.com/acme/omniwidget.git"
_FILTERED = "`python -m pytest tests/test_done.py -q -k built`"
_WHOLE = "`python -m pytest tests/unit/test_ok.py -q`"
_FOLDER = "`python -m pytest tests/unit -q`"
_PASSING = "def test_ok():\n    pass\n"


def _repo_with_origin(
    tmp_path: Path, url: str | None = _OWN_URL, *, bound: bool = True
) -> Path:
    repo = _worktree(tmp_path, bound=bound)
    _land(repo, "tests of no ticket", {"tests/unit/test_ok.py": _PASSING})
    if url:
        _git(repo, "remote", "add", "origin", url)
    return repo


def _land(repo: Path, message: str, files: dict[str, str]) -> None:
    """Commit ``files`` and make that commit the default branch head."""
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


@pytest.mark.parametrize(
    "prose",
    [
        "in omnisprocket",
        "of omnisprocket's suite fails",
        "from onex_gadget passes",
        "against knowledge_shelf",
        "fails at **omnisprocket**",
        "in [omnisprocket](x)",
        "in the repository",
        "in that repo",
        "run in each checkout",
        "in the owning repository",
        "in the sprocket repository",
        "on a clean worktree",
        "in a sprocket clone",
    ],
)
def test_can_prove_refuses_a_line_that_places_its_test_elsewhere(
    tmp_path: Path, prose: str
) -> None:
    repo = _repo_with_origin(tmp_path)
    result = _run(tmp_path, _line("AC1", f"{_FILTERED} {prose}"), repo=repo)

    _assert_proceed(result, "AC1", "would not prove the criterion")
    assert result.readings == ()


@pytest.mark.parametrize(
    "prose",
    [
        "passes",
        "in omniwidget",
        "of Omni-Widget passes",
        "in this repository",
        "writes a row at onex.evt.sprocket",
    ],
)
def test_can_prove_reads_a_line_that_stays_in_its_own_repository(
    tmp_path: Path, prose: str
) -> None:
    repo = _repo_with_origin(
        tmp_path,
        "git@github.com:acme/omni_widget.git" if "Widget" in prose else _OWN_URL,
    )
    result = _run(tmp_path, _line("AC1", f"{_FILTERED} {prose}"), repo=repo)

    assert result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED, result.reason


@pytest.mark.parametrize("url", [None, "/srv/mirror/omniwidget.git"])
def test_can_prove_refuses_a_named_repository_when_the_own_name_is_unread(
    tmp_path: Path, url: str | None
) -> None:
    repo = _repo_with_origin(tmp_path, url)
    result = _run(tmp_path, _line("AC1", f"{_FILTERED} in omniwidget"), repo=repo)

    _assert_proceed(result, "AC1", "would not prove the criterion")


@pytest.mark.parametrize(
    "command",
    [
        _WHOLE,
        _FOLDER,
        '`python -m pytest tests/unit/test_ok.py -q -m "not slow"`',
        "`python -m pytest tests/unit/test_ok.py tests/test_done.py::test_built -q`",
    ],
)
def test_can_prove_refuses_a_whole_file_or_folder_with_nothing_behind_it(
    tmp_path: Path, command: str
) -> None:
    repo = _repo_with_origin(tmp_path, bound=False)
    result = _run(tmp_path, _line("AC1", command), repo=repo)

    _assert_proceed(result, "AC1", "would not prove the criterion")
    assert result.readings == ()


def test_can_prove_a_path_or_dotted_name_is_not_a_repository() -> None:
    line = "in omnisprocket/src, at onex.evt.sprocket and of omni.py"
    assert handler_rsd_read_first._named_repositories(line, ()) == []


def _contract(statement: str, *, binds: str = "AC1", retired: bool = False) -> str:
    items = [f"  - id: a\n    binds_ac: [{binds}]\n"]
    if retired:
        items.append(
            "  - id: b\n    supersedes_ac_binding:\n      - item: a\n"
            f"        label: {binds}\n        reason_kind: no_longer_applicable\n"
            "        reason: the criterion was deleted from the ticket\n"
            "        retired_by: t\n        retired_at: '2026-01-01T00:00:00Z'\n"
        )
    return (
        "requirements:\n  - id: r\n    acceptance:\n"
        f"      - id: AC1\n        statement: {json.dumps(statement)}\n"
        "dod_evidence:\n" + "".join(items)
    )


_SAME_WORDS = "AC1: the  **thing** `works` -- falsifier: `pytest tests` passes"


@pytest.mark.parametrize(
    ("contract", "met"),
    [
        (_contract(_SAME_WORDS), True),
        (_contract("the [thing](https://example.invalid) works"), True),
        (_contract("AC1: another thing works -- falsifier: x"), False),
        (_contract("AC1: the thing works twice"), False),
        (_contract(_SAME_WORDS, binds="AC2"), False),
        (_contract(_SAME_WORDS, retired=True), False),
        ("requirements: [\n", False),
        ("- a list\n", False),
    ],
)
def test_can_prove_a_whole_file_by_a_contract_that_binds_these_words(
    tmp_path: Path, contract: str, met: bool
) -> None:
    repo = _repo_with_origin(tmp_path)
    _land(repo, "contract", {"contracts/OMN-1.yaml": contract})
    result = _run(tmp_path, _line("AC1", _WHOLE), repo=repo)

    if met:
        assert result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED, result.reason
    else:
        _assert_proceed(result, "AC1", "would not prove the criterion")


@pytest.mark.parametrize(
    ("message", "changed", "command"),
    [
        ("feat(OMN-1): the thing", "tests/unit/test_ok.py", _WHOLE),
        ("the thing\n\nRefs OMN-1.", "tests/unit/test_ok.py", _WHOLE),
        ("feat(OMN-1): x", "tests/unit/test_new.py", _FOLDER),
    ],
)
def test_can_prove_a_commit_of_the_ticket_alone_is_not_enough(
    tmp_path: Path, message: str, changed: str, command: str
) -> None:
    repo = _repo_with_origin(tmp_path, bound=False)
    _land(repo, message, {changed: _PASSING + "\n\ndef test_more():\n    pass\n"})
    result = _run(tmp_path, _line("AC1", command), repo=repo)

    _assert_proceed(result, "AC1", "no contract binds the requirement")
    assert result.readings == ()


_GUARD_LINES: list[dict[str, object]] = json.loads(
    Path(__file__).with_name("recorded_guard_lines.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize(
    "recorded", _GUARD_LINES, ids=[f"line{i}" for i in range(len(_GUARD_LINES))]
)
def test_can_prove_rules_give_the_stored_answers(
    tmp_path: Path, recorded: dict[str, object]
) -> None:
    line = str(recorded["line"])
    commands = _read(tmp_path, line)
    if recorded.get("words_in_front"):
        # Not read since AC8; the repository it names is still judged.
        assert commands is None
        commands = re.findall(r"`([^`]+)`", line)
    assert commands is not None
    named = handler_rsd_read_first._named_repositories(line, tuple(commands))
    assert named == ([recorded["repository"]] if recorded["repository"] else [])


_TEST_ID = "`python -m pytest tests/test_done.py::test_built -q`"


@pytest.mark.parametrize("command", [_FILTERED, _WHOLE, _FOLDER, _TEST_ID])
def test_only_bound_counts_every_shape_of_command_without_a_contract(
    tmp_path: Path, command: str
) -> None:
    """``-k built`` matches a test that was there before the ticket."""
    repo = _repo_with_origin(tmp_path, bound=False)
    result = _run(tmp_path, _line("AC1", command), repo=repo)

    _assert_proceed(result, "AC1", "no contract binds the requirement")
    assert result.readings == ()


@pytest.mark.parametrize(
    ("contract", "cause"),
    [
        (
            _contract(_SAME_WORDS, binds="AC2"),
            "the contract binds only other requirements (AC2)",
        ),
        (
            _contract("AC1: another thing works"),
            "the contract holds other words for it",
        ),
        (_contract(_SAME_WORDS, retired=True), "no contract binds the requirement"),
        ("requirements: []\ndod_evidence: []\n", "no contract binds the requirement"),
        ("requirements: [\n", "the contract could not be read"),
        ("- a list\n", "the contract could not be read"),
        ("", "the contract could not be read"),
        (b"\xff\xfe", "the contract could not be read"),
    ],
)
def test_only_bound_counts_and_the_reason_names_what_was_found(
    tmp_path: Path, contract: str | bytes, cause: str
) -> None:
    repo = _repo_with_origin(tmp_path, bound=False)
    (repo / "contracts").mkdir()
    raw = contract if isinstance(contract, bytes) else contract.encode()
    (repo / "contracts" / "OMN-1.yaml").write_bytes(raw)
    _land(repo, "feat(OMN-1): x", {"tests/unit/test_ok.py": _PASSING + "\n"})
    result = _run(tmp_path, _line("AC1", _WHOLE), repo=repo)

    _assert_proceed(result, f"AC1: {cause}")
    assert result.readings == ()


def test_only_bound_counts_is_judged_for_every_label_before_any_command_runs(
    tmp_path: Path,
) -> None:
    repo = _repo_with_origin(tmp_path, bound=False)
    _land(repo, "contract", {"contracts/OMN-1.yaml": _contract(_SAME_WORDS)})
    lines = _line("AC1", _FILTERED) + _line("AC2", _FILTERED)
    result = _run(tmp_path, lines, ("AC1", "AC2"), repo=repo)

    _assert_proceed(result, "AC2", "binds only other requirements (AC1)")
    assert result.readings == ()


@pytest.mark.parametrize("command", [_FILTERED, _WHOLE])
def test_only_bound_counts_a_live_binding_with_the_quoted_words(
    tmp_path: Path, command: str
) -> None:
    repo = _repo_with_origin(tmp_path, bound=False)
    _land(repo, "contract", {"contracts/OMN-1.yaml": _contract(_SAME_WORDS)})
    result = _run(tmp_path, _line("AC1", command), repo=repo)

    assert result.verdict is EnumReadFirstVerdict.NOTHING_CHANGED, result.reason


_FIRST = "`uv run pytest tests/a.py -q`"
_SECOND = "`uv run pytest tests/b.py -q`"
_SECOND_COMMAND = "a second quoted test command"
_WORDS_IN_FRONT = "words in front of the quoted command"


@pytest.mark.parametrize(
    ("falsifier", "found"),
    [
        (f"{_FIRST} exits non-zero, and {_SECOND} exits non-zero", _SECOND_COMMAND),
        (f"{_FIRST} exits non-zero, or {_SECOND} exits non-zero", _SECOND_COMMAND),
        (f"{_FIRST} and {_SECOND} both pass", _SECOND_COMMAND),
        (f"{_FIRST} and {_SECOND} then read the log", _SECOND_COMMAND),
        (f"uv run pytest tests/a.py -q and {_SECOND} both pass", _SECOND_COMMAND),
        (
            "the lab run receipt for `uv run pytest tests -q` names a different sha than the PR head",
            _WORDS_IN_FRONT,
        ),
        (
            "the new Lab check exits 0 against a comment that carries a 12-character sha, "
            "run with `uv run pytest tests/ci/test_x.py -q`",
            _WORDS_IN_FRONT,
        ),
        (f"the new tests for those two cases fail under {_FIRST}", _WORDS_IN_FRONT),
        (
            f"a contract check that goes red when the line is removed, run with {_FIRST}",
            _WORDS_IN_FRONT,
        ),
        (f"a new test in omnimarket, {_FIRST}", _WORDS_IN_FRONT),
    ],
)
def test_asks_for_more_line_is_not_read_and_says_which(
    tmp_path: Path, falsifier: str, found: str
) -> None:
    assert _read(tmp_path, falsifier) is None
    with pytest.raises(handler_rsd_read_first._ProceedError, match=found):
        handler_rsd_read_first._commands("AC1", falsifier, _ALLOWED, tmp_path)


@pytest.mark.parametrize(
    "lead",
    [
        "",
        "in omnimarket, ",
        "In omnimarket: ",
        "in the omnimarket repository, ",
        "in [omnimarket](x), ",
        "in the sprocket repository, ",
    ],
)
def test_asks_for_more_keeps_the_place_and_the_bare_command(
    tmp_path: Path, lead: str
) -> None:
    falsifier = f"{lead}{_FIRST} fails at the merge base"
    assert _read(tmp_path, falsifier) == ["uv run pytest tests/a.py -q"]


@pytest.mark.parametrize(
    "prose",
    [
        "in omniwidget and in omnisprocket",
        "in omnisprocket and in omniwidget",
    ],
)
def test_can_prove_judges_every_repository_a_line_names(
    tmp_path: Path, prose: str
) -> None:
    repo = _repo_with_origin(tmp_path)
    result = _run(tmp_path, _line("AC1", f"{_FILTERED} {prose}"), repo=repo)

    _assert_proceed(result, "AC1", "in 'omnisprocket'", "would not prove the criterion")
    assert result.readings == ()
