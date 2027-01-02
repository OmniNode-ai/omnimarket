# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28279 AC7: an ended code job says whether its own whole suite passed, failed or gave no result.

Every case runs the real orchestrator with fake ports, except the diff-port
cases, which read a real worktree through the concrete port.
"""

from __future__ import annotations

import itertools
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.delegated_code_edit import loop_ports
from omnimarket.delegated_code_edit.loop_ports import DelegatedCodeEditPorts
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    DiffReadError,
    HandlerDelegatedCodeEditOrchestrator,
    ModelCheckResult,
    ModelDeclaredCheck,
    ModelDelegatedCodeEditRequest,
    ModelTurnReply,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.protocols.protocol_delegated_code_edit_ports import (
    WorkspacePathError,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_job_events import (
    Publisher,
    cut,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_split_before_first_call import (
    BASE,
    hold_limit,
    interface,
    part,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    FIX,
    FakePorts,
    _a,
    _reply,
    _request,
)

pytestmark = pytest.mark.unit

SUITE = (
    ModelDeclaredCheck(name="tests", argv=("pytest", "tests/test_m.py")),
    ModelDeclaredCheck(name="lint", argv=("lint",)),
)

#: One scripted answer of a check: (status, exit code) or a callable.
Outcome = tuple[str, int | None] | Callable[["Ports"], tuple[str, int | None]]
PASS: tuple[str, int] = ("passed", 0)
FAIL: tuple[str, int] = ("failed", 1)
TIMEOUT: tuple[str, None] = ("timeout", None)
KILLED: tuple[str, int] = ("failed", -9)
INFRA: tuple[str, None] = ("infra_error", None)


class Ports(FakePorts):
    """Fake ports whose checks answer in the order scripted."""

    def __init__(
        self,
        turns: list[ModelTurnReply],
        outcomes: list[Outcome],
        **kwargs: Any,
    ) -> None:
        super().__init__(turns, **kwargs)
        self.outcomes = list(outcomes)

    def run_check(
        self, request: ModelDelegatedCodeEditRequest, check: ModelDeclaredCheck
    ) -> ModelCheckResult:
        if check.name == "format":
            return ModelCheckResult(name="format", status="passed", exit_code=0)
        self.checks_run.append(check.name)
        outcome = self.outcomes.pop(0)
        status, code = outcome(self) if callable(outcome) else outcome
        return ModelCheckResult(
            name=check.name,
            status=status,
            exit_code=code,
            fingerprint=f"{status}{code}",
        )


def write(n: int, content: str = FIX) -> ModelTurnReply:
    return _reply(
        n,
        _a("write", file_path="src/m.py", content=content),
        _a("finish", summary="done"),
    )


def act(n: int, *actions: Any) -> ModelTurnReply:
    return _reply(n, *actions)


def drive(
    ports: FakePorts,
    *,
    checks: tuple[ModelDeclaredCheck, ...] = SUITE,
    split: bool = False,
    clock: Callable[[], float] | None = None,
    **fields: Any,
) -> tuple[Any, dict[str, Any]]:
    publisher = Publisher([])
    fields["checks"] = checks
    if split:
        fields["code_interface"] = interface("one", "two")
    request = _request(**fields)
    extra: dict[str, Any] = {"clock": clock} if clock else {}
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher, **extra)
    with pytest.MonkeyPatch.context() as patch:
        hold_limit(patch, 1 if split else None)
        result = handler.run(request)
    return result, publisher.sent[-1][1]


ONE = SUITE[:1]

#: A red suite on turn 1, so a suite stands before what the later turns do.
RED_TURN = write(1)


def test_code_job_final_tests_green_suite_is_passed() -> None:
    result, ended = drive(Ports([write(1)], [PASS, PASS]))
    assert result.status == "accepted"
    assert (ended["end"], ended["final_tests"]) == ("passed", "passed")


def test_code_job_final_tests_join_refused_has_no_suite() -> None:
    wrong = [part(n, "other") for n in (1, 2, 3, 4)]
    result, ended = drive(
        Ports(wrong, [], files={"src/m.py": BASE}), split=True, checks=ONE
    )
    assert result.status == "checks_failed"
    assert ended["final_tests"] == "no_result"


def test_code_job_final_tests_red_at_the_last_turn_is_failed() -> None:
    result, ended = drive(Ports([write(1)], [FAIL, FAIL]), checks=ONE, max_turns=1)
    assert result.status == "budget_exhausted"
    assert ended["final_tests"] == "failed"


def test_code_job_final_tests_no_progress_after_a_red_suite_is_failed() -> None:
    result, ended = drive(Ports([write(1), write(2)], [FAIL, FAIL]), checks=ONE)
    assert result.status == "no_progress"
    assert ended["final_tests"] == "failed"


def test_code_job_final_tests_split_out_of_budget_before_any_suite() -> None:
    ticks = itertools.count(step=100)
    result, ended = drive(
        Ports([part(1, "one"), part(2, "two")], [], files={"src/m.py": BASE}),
        split=True,
        checks=ONE,
        clock=lambda: float(next(ticks)),
        wall_budget_seconds=150,
    )
    assert result.status == "budget_exhausted"
    assert ended["final_tests"] == "no_result"


def test_code_job_final_tests_a_red_suite_then_an_edit_then_cut_off() -> None:
    edit = act(2, _a("write", file_path="src/m.py", content=FIX + "\nX = 1\n"))
    result, ended = drive(Ports([RED_TURN, edit, cut(3), cut(4)], [FAIL]), checks=ONE)
    assert result.status == "cut_off"
    assert (ended["end"], ended["final_tests"]) == ("cut_off", "no_result")


def test_code_job_final_tests_a_red_suite_then_cut_off_is_failed() -> None:
    result, ended = drive(Ports([RED_TURN, cut(2), cut(3)], [FAIL]), checks=ONE)
    assert result.status == "cut_off"
    assert ended["final_tests"] == "failed"


def test_code_job_final_tests_a_green_suite_is_forgotten_at_an_edit() -> None:
    """The early return on a green suite stands, so this is the state alone."""
    from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers import (
        handler_delegated_code_edit_orchestrator as module,
    )

    ports = Ports([], [PASS], files={"src/m.py": BASE})
    handler = HandlerDelegatedCodeEditOrchestrator(ports)
    request = _request(checks=ONE)
    state = module._State(paths=("src/m.py",))
    handler._run_checks(request, state)
    assert state.kept_suite is not None
    handler._apply_recorded(
        request, _a("write", file_path="src/m.py", content=FIX), state, 100
    )
    assert state.kept_suite is None


@pytest.mark.parametrize(
    ("outcomes", "status", "word"),
    [
        ((PASS, TIMEOUT), "budget_exhausted", "no_result"),
        ((FAIL, TIMEOUT), "budget_exhausted", "failed"),
        ((KILLED, PASS), "budget_exhausted", "no_result"),
        ((KILLED, FAIL), "budget_exhausted", "failed"),
        ((PASS, INFRA), "infra_error", "no_result"),
        ((FAIL, INFRA), "infra_error", "failed"),
    ],
)
def test_code_job_final_tests_one_real_failure_beats_everything(
    outcomes: tuple[Outcome, Outcome], status: str, word: str
) -> None:
    ports = Ports([write(1)], [*outcomes, *outcomes])
    result, ended = drive(ports, max_turns=1)
    assert result.status == status
    assert ended["final_tests"] == word


def test_code_job_final_tests_a_single_check_never_counts() -> None:
    alone = act(1, _a("run_check", name="tests"))
    result, ended = drive(Ports([alone, cut(2), cut(3)], [FAIL]), checks=ONE)
    assert result.status == "cut_off"
    assert ended["final_tests"] == "no_result"


def _changes_a_file(ports: Ports) -> tuple[str, int]:
    ports.writes.append("src/other.py")
    ports.files["src/other.py"] = "X = 1\n"
    return PASS


def _changes_and_raises(ports: Ports) -> tuple[str, int]:
    _changes_a_file(ports)
    raise OSError("the check blew up")


def _raises(ports: Ports) -> tuple[str, int]:
    raise OSError("the check blew up")


@pytest.mark.parametrize(
    ("single", "word"),
    [(_changes_a_file, "no_result"), (PASS, "failed"), (TIMEOUT, "failed")],
)
def test_code_job_final_tests_a_single_check_after_a_red_suite(
    single: Outcome, word: str
) -> None:
    alone = act(2, _a("run_check", name="tests"))
    result, ended = drive(
        Ports([RED_TURN, alone, cut(3), cut(4)], [FAIL, single]), checks=ONE
    )
    assert result.status == "cut_off"
    assert ended["final_tests"] == word


@pytest.mark.parametrize(
    ("single", "word"), [(_changes_and_raises, "no_result"), (_raises, "failed")]
)
def test_code_job_final_tests_a_single_check_that_raises(
    single: Outcome, word: str
) -> None:
    alone = act(2, _a("run_check", name="tests"))
    result, ended = drive(Ports([RED_TURN, alone], [FAIL, single]), checks=ONE)
    assert result.status == "infra_error"
    assert ended["final_tests"] == word


def test_code_job_final_tests_a_whole_suite_that_changes_and_raises() -> None:
    again = act(2, _a("finish", summary="again"))
    result, ended = drive(
        Ports([RED_TURN, again], [FAIL, _changes_and_raises]), checks=ONE
    )
    assert result.status == "infra_error"
    assert ended["final_tests"] == "no_result"


@pytest.mark.parametrize(
    ("error", "status"),
    [(WorkspacePathError("refused"), "cut_off"), (OSError("full"), "infra_error")],
    ids=["answers-failed", "raises"],
)
def test_code_job_final_tests_a_partial_bulk_write_forgets_the_suite(
    error: Exception, status: str
) -> None:
    class Refusing(Ports):
        def write_file(
            self, request: ModelDelegatedCodeEditRequest, path: str, content: str
        ) -> None:
            if path == "src/z.py":
                raise error
            super().write_file(request, path, content)

    bulk = act(
        2,
        _a("replace_in_files", glob="src/*.py", old_string="ZZ", new_string="YY"),
    )
    ports = Refusing(
        [RED_TURN, bulk, cut(3), cut(4)],
        [FAIL],
        files={"src/a.py": "ZZ\n", "src/m.py": BASE, "src/z.py": "ZZ\n"},
    )
    result, ended = drive(ports, checks=ONE)
    assert ports.files["src/a.py"] == "YY\n"
    assert result.status == status
    assert ended["final_tests"] == "no_result"


@pytest.mark.parametrize(
    "action",
    [
        _a("edit", file_path="src/m.py", old_string="absent", new_string="x"),
        _a("write", file_path="src/m.py", content=FIX),
        _a("write", file_path="docs/x.md", content="refused"),
    ],
    ids=["failed-edit", "same-content", "refused"],
)
def test_code_job_final_tests_a_write_that_touches_nothing_keeps_the_suite(
    action: Any,
) -> None:
    result, ended = drive(
        Ports([RED_TURN, act(2, action), cut(3), cut(4)], [FAIL]), checks=ONE
    )
    assert result.status == "cut_off"
    assert ended["final_tests"] == "failed"


def test_code_job_final_tests_a_formatter_run_forgets_the_suite() -> None:
    fmt = act(2, _a("format", path="src/m.py"))
    result, ended = drive(
        Ports([RED_TURN, fmt, cut(3), cut(4)], [FAIL]),
        checks=ONE,
        formatter=(("fmt",),),
    )
    assert result.status == "cut_off"
    assert ended["final_tests"] == "no_result"


# --- the concrete diff port ------------------------------------------------


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    (root / "src").mkdir(parents=True)
    _git(root, "init", "-q")
    (root / "src" / "m.py").write_text(BASE, encoding="utf-8")
    _git(root, "add", "-A")
    _git(
        root,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-qm",
        "base",
    )
    (root / "src" / "new.py").write_text("N = 1\n", encoding="utf-8")
    return root


def _concrete(tmp_path: Path) -> DelegatedCodeEditPorts:
    return DelegatedCodeEditPorts(onex=tmp_path / "onex", state_root=tmp_path)


def _fail_git(
    monkeypatch: pytest.MonkeyPatch,
    fails: Callable[[list[str]], bool],
    code: int = 128,
) -> None:
    real = subprocess.run

    def run(argv: list[str], *args: Any, **kwargs: Any) -> Any:
        done = real(argv, *args, **kwargs)
        if argv[0] == "git" and fails(argv):
            done.returncode = code
        return done

    monkeypatch.setattr(loop_ports.subprocess, "run", run)


@pytest.mark.parametrize(
    "which",
    [
        lambda argv: "HEAD" in argv,
        lambda argv: "ls-files" in argv,
        lambda argv: "--no-index" in argv,
    ],
    ids=["diff-head", "ls-files", "no-index"],
)
def test_code_job_final_tests_diff_port_surfaces_a_failed_read(
    which: Callable[[list[str]], bool],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = _request(workspace_root=str(_repo(tmp_path)))
    ports = _concrete(tmp_path)
    whole = ports.diff(request)
    assert "src/new.py" in whole  # --no-index exits 1 and that is no failure
    _fail_git(monkeypatch, which)
    with pytest.raises(DiffReadError) as caught:
        ports.diff(request)
    assert isinstance(caught.value.partial, str)


class OnDisk(Ports):
    """Scripted checks and turns over a real worktree read by the concrete port."""

    def __init__(self, tmp_path: Path, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.concrete = _concrete(tmp_path)

    def diff(self, request: ModelDelegatedCodeEditRequest) -> str:
        return self.concrete.diff(request)


@pytest.mark.parametrize("when", ["before", "after", "both", "never"])
def test_code_job_final_tests_an_unreadable_diff_never_counts_as_unchanged(
    when: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path)
    broken: set[str] = set()
    _fail_git(monkeypatch, lambda argv: bool(broken) and "HEAD" in argv)

    def single(ports: Ports) -> tuple[str, int]:
        broken.clear()
        if when in ("after", "both"):
            broken.add("after")
        return PASS

    def suite(ports: Ports) -> tuple[str, int]:
        if when in ("before", "both"):
            broken.add("before")
        return FAIL

    class Reading(OnDisk):
        def delegate(self, *args: Any, **kwargs: Any) -> ModelTurnReply:
            reply = super().delegate(*args, **kwargs)
            if not reply.ok:
                broken.clear()
            return reply

    alone = act(2, _a("run_check", name="tests"))
    ports = Reading(tmp_path, [RED_TURN, alone, cut(3), cut(4)], [suite, single])
    result, ended = drive(ports, checks=ONE, workspace_root=str(root))
    assert result.status == "cut_off"
    assert ended["final_tests"] == ("failed" if when == "never" else "no_result")


def test_code_job_final_tests_other_readers_of_the_diff_keep_their_behaviour() -> None:
    """A failed read at finish gives what the reads did give, as before."""

    class Failing(Ports):
        def diff(self, request: ModelDelegatedCodeEditRequest) -> str:
            raise DiffReadError("git diff HEAD exited 128", super().diff(request))

    result, ended = drive(Failing([write(1)], [PASS]), checks=ONE)
    assert result.status == "accepted"
    assert result.changed_paths == ("src/m.py",)
    assert ended["final_tests"] == "passed"


def test_omn26666_text_only() -> None:
    """An added line containing ++ b/phantom.py looks exactly like a path header."""
    text = "--- a/src/m.py\n+++ b/src/m.py\n@@ -0,0 +1 @@\n+++ b/phantom.py\n"

    class TextOnly(Ports):
        def diff(self, request: ModelDelegatedCodeEditRequest) -> str:
            return text

    ports = TextOnly([write(1)], [PASS])
    result, _ = drive(ports, checks=ONE)
    receipt = next(iter(ports.receipts.values()))
    assert receipt["diff"] == text
    assert result.changed_paths == ()
    assert receipt["diff_truncated"] is True


def test_omn26666_partial_typed_read_overrides_complete_flag() -> None:
    class Partial(Ports):
        def diff(self, request: ModelDelegatedCodeEditRequest) -> str:
            raise DiffReadError("git diff HEAD exited 128", super().diff(request))

    ports = Partial([write(1)], [PASS])
    result, _ = drive(ports, checks=ONE)
    receipt = next(iter(ports.receipts.values()))
    assert receipt["diff"]
    assert result.changed_paths == ("src/m.py",)
    assert receipt["diff_truncated"] is True


def test_omn26666_rename(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _git(root, "mv", "src/m.py", "src/renamed.py")
    ports = OnDisk(tmp_path, [write(1)], [PASS])
    result, _ = drive(ports, checks=ONE, workspace_root=str(root))
    receipt = next(iter(ports.receipts.values()))
    assert result.changed_paths == ("src/m.py", "src/new.py", "src/renamed.py")
    assert receipt.get("diff_truncated") is False


def test_omn26666_delete(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _git(root, "rm", "--quiet", "src/m.py")
    ports = OnDisk(tmp_path, [write(1)], [PASS])
    result, _ = drive(ports, checks=ONE, workspace_root=str(root))
    receipt = next(iter(ports.receipts.values()))
    assert result.changed_paths == ("src/m.py", "src/new.py")
    assert receipt.get("diff_truncated") is False


def test_omn26666_quoted(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _git(root, "mv", "src/m.py", "src/é tab\t.py")
    ports = OnDisk(tmp_path, [write(1)], [PASS])
    result, _ = drive(ports, checks=ONE, workspace_root=str(root))
    receipt = next(iter(ports.receipts.values()))
    assert result.changed_paths == ("src/m.py", "src/new.py", "src/é tab\t.py")
    assert receipt.get("diff_truncated") is False


def test_omn26666_marker(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "new.py").write_text("++ b/phantom.py\n", encoding="utf-8")
    ports = OnDisk(tmp_path, [write(1)], [PASS])
    result, _ = drive(ports, checks=ONE, workspace_root=str(root))
    receipt = next(iter(ports.receipts.values()))
    assert result.changed_paths == ("src/new.py",)
    assert receipt.get("diff_truncated") is False


def test_omn26666_complete(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    ports = OnDisk(tmp_path, [write(1)], [PASS])
    result, _ = drive(ports, checks=ONE, workspace_root=str(root))
    receipt = next(iter(ports.receipts.values()))
    assert result.changed_paths == ("src/new.py",)
    assert receipt.get("diff_truncated") is False


def test_omn26666_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    _fail_git(monkeypatch, lambda argv: "ls-files" in argv)
    ports = OnDisk(tmp_path, [write(1)], [PASS])
    drive(ports, checks=ONE, workspace_root=str(root))
    receipt = next(iter(ports.receipts.values()))
    assert receipt["diff"]
    assert receipt.get("diff_truncated") is True


@pytest.mark.parametrize(
    ("reads_complete", "bytes_omitted"),
    [(True, True), (False, False)],
    ids=["bytes-left-out", "facts-already-incomplete"],
)
def test_omn26666_what_the_facts_say_is_missing_is_kept(
    reads_complete: bool, bytes_omitted: bool
) -> None:
    """The read is not interrupted, so only the facts can say it is not whole."""
    from omnimarket.models.model_code_job_diff_facts import DiffFacts
    from omnimarket.nodes.node_delegated_code_edit_orchestrator.protocols.protocol_delegated_code_edit_ports import (
        DiffReading,
    )

    class NotWhole(Ports):
        def diff(self, request: ModelDelegatedCodeEditRequest) -> str:
            reading = DiffReading(super().diff(request))
            reading.facts = DiffFacts(
                tracked_paths=("src/m.py",),
                added_paths=(),
                reads_complete=reads_complete,
                bytes_omitted=bytes_omitted,
            )
            return reading

    ports = NotWhole([write(1)], [PASS])
    result, _ = drive(ports, checks=ONE)
    receipt = next(iter(ports.receipts.values()))
    assert result.changed_paths == ("src/m.py",)
    assert receipt["diff_truncated"] is True
