# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The real code edit ports over a temporary git worktree (OMN-20290)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.delegated_code_edit.loop_ports import (
    IN_PROCESS_DELEGATE_FLAGS,
    DelegatedCodeEditPorts,
    check_fingerprint,
    deployed_lane_delegate_flags,
    score_transcript,
)
from omnimarket.handlers.delegate_retry_cause import QUEUED_NOT_STARTED_CAUSE
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    RESPONSE_CONTRACT,
    DelegateCallLostError,
    DelegatePinViolationError,
    EnumCodeEditStatus,
    HandlerDelegatedCodeEditOrchestrator,
    LoopReceiptExistsError,
    ModelDeclaredCheck,
    ModelDelegatedCodeEditRequest,
    ModelDelegatePin,
    ResumeRefusedError,
    WorkspacePathError,
)

pytestmark = pytest.mark.unit


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "wt"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "m.py").write_text("def add(a, b):\n    return 0\n")
    (root / "tests" / "test_m.py").write_text(
        "import sys\nsys.path.insert(0, 'src')\nfrom m import add\n\n"
        "def test_add():\n    assert add(2, 3) == 5\n"
    )
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    return root


def _request(root: Path, **kw: object) -> ModelDelegatedCodeEditRequest:
    fields: dict[str, object] = {
        "correlation_id": str(uuid.uuid4()),
        "task": "make add return the sum",
        "workspace_root": str(root),
        "writable_globs": ("src/*.py",),
        "checks": (
            ModelDeclaredCheck(
                name="tests",
                argv=(
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "tests/test_m.py",
                ),
                targets=("tests/test_m.py",),
            ),
        ),
        "max_turns": 3,
        "caller_lane": "lane-x",
        "ticket": "OMN-20290",
    }
    fields.update(kw)
    return ModelDelegatedCodeEditRequest.model_validate(fields)


def _grade(run_dir: Path) -> None:
    """Record ``result.txt`` as the graded response, as the CLI writes both from one text."""
    try:
        receipt = json.loads((run_dir / "receipt.json").read_text())
        answer = (run_dir / "result.txt").read_text()
    except OSError:
        return
    except ValueError:
        return
    if not isinstance(receipt, dict) or not answer:
        return
    envelope = receipt.setdefault("receipt", {})
    if not isinstance(envelope, dict):
        return
    result = envelope.setdefault("result", {})
    if not isinstance(result, dict):
        return
    holder: object = result.get("terminal_payload")
    if isinstance(holder, dict) and isinstance(holder.get("payload"), dict):
        holder = holder["payload"]
    if not isinstance(holder, dict):
        holder = result
    holder.setdefault("response", answer)
    (run_dir / "receipt.json").write_text(json.dumps(receipt))


def _ports(
    tmp_path: Path,
    runner: object = None,
    *,
    delegate_flags: tuple[str, ...] = deployed_lane_delegate_flags("dev"),
) -> DelegatedCodeEditPorts:
    return DelegatedCodeEditPorts(
        onex=Path("/bin/onex"),
        state_root=tmp_path / "state",
        delegate_flags=delegate_flags,
        run_delegate=_graded(tmp_path, runner) if callable(runner) else None,
    )


def _graded(
    tmp_path: Path, runner: Callable[[list[str]], subprocess.CompletedProcess[str]]
) -> Callable[[list[str]], subprocess.CompletedProcess[str]]:
    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        done = runner(argv)
        for run_dir in (tmp_path / "state" / "runs").glob("*"):
            _grade(run_dir)
        return done

    return run


#: The correlation id every old-shape fake below gives its runs.
_CORRELATION = "7c0d5b52-1f3e-4a6b-9a52-0d3c9f1e8a11"


def _envelope_line(run_id: str) -> str:
    """The one line ``onex delegate --json`` prints on stdout: the receipt envelope."""
    return json.dumps(
        {
            "skill_name": "node_delegate_skill_orchestrator",
            "node_name": "node_delegate_skill_orchestrator",
            "status": "success",
            "correlation_id": _CORRELATION,
            "run_id": run_id,
            "exit_code": 0,
            "duration_ms": 1250,
        }
    )


def _write_receipt(run_dir: Path, receipt: dict[str, object]) -> None:
    """``receipt.json`` as the CLI writes it: the run's own identity at the top."""
    (run_dir / "receipt.json").write_text(
        json.dumps({"run_id": run_dir.name, "correlation_id": _CORRELATION, **receipt})
    )


def test_reads_and_writes_stay_inside_the_worktree(tree: Path, tmp_path: Path) -> None:
    ports = _ports(tmp_path)
    request = _request(tree)
    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n")
    (tree / "src" / "link.py").symlink_to(outside)
    with pytest.raises(WorkspacePathError):
        ports.read_file(request, "src/link.py")
    with pytest.raises(WorkspacePathError):
        ports.write_file(request, "src/link.py", "x")
    with pytest.raises(WorkspacePathError):
        ports.read_file(request, "../secret.txt")
    with pytest.raises(WorkspacePathError):
        ports.read_file(request, ".git/config")
    assert outside.read_text() == "secret\n"
    ports.write_file(request, "src/new/n.py", "n = 1\n")
    assert (tree / "src" / "new" / "n.py").read_text() == "n = 1\n"


def test_workspace_files_lists_tracked_and_untracked_with_line_counts(
    tree: Path, tmp_path: Path
) -> None:
    (tree / "src" / "u.py").write_text("a\nb\n")
    files = dict(_ports(tmp_path).workspace_files(_request(tree)))
    assert files["src/m.py"] == 2
    assert files["src/u.py"] == 2
    assert files["tests/test_m.py"] == 6


def test_grep_and_ls(tree: Path, tmp_path: Path) -> None:
    ports = _ports(tmp_path)
    request = _request(tree)
    assert "src/m.py:1:def add(a, b):" in ports.grep(request, "def add", ".")
    assert ports.grep(request, "nothing_here_zz", ".") == "no matches"
    assert ports.list_dir(request, ".").splitlines() == ["src/", "tests/"]


def test_grep_of_a_path_that_does_not_exist_says_so(tree: Path, tmp_path: Path) -> None:
    """OMN-20291 replay ab8d7ef6 (loops 1c966a4a and f7c345be on omnimarket
    dev 32b6f90ce): the model grepped 'omnimarket/nodes/...' in a src-layout
    repo and was told 'no matches' eight times, so it never learned the path
    was wrong and never read the contract its tests assert on. view and ls
    already say a missing path is missing; grep now does too."""
    ports = _ports(tmp_path)
    request = _request(tree)
    with pytest.raises(WorkspacePathError, match="m/nodes does not exist"):
        ports.grep(request, "def add", "m/nodes")
    assert "src/m.py:1:def add(a, b):" in ports.grep(request, "def add", "src")
    assert ports.grep(request, "def add", "src/m.py").startswith("src/m.py:1:")


def test_a_missing_path_names_the_worktree_paths_that_end_with_it(
    tree: Path, tmp_path: Path
) -> None:
    """OMN-20291 replay ab8d7ef6 (loop 33cecc23): told 'omnimarket/nodes is
    not a directory', the model guessed the same src-less path for 20 more
    turns. A missing view, ls or grep path now names the worktree paths that
    end with it, so 'src/' is one read away."""
    ports = _ports(tmp_path)
    request = _request(tree)
    (tree / "pkg" / "src").mkdir(parents=True)
    (tree / "pkg" / "src" / "m.py").write_text("x = 1\n")
    (tree / "src" / "nodes" / "n1").mkdir(parents=True)
    (tree / "src" / "nodes" / "n1" / "c.yaml").write_text("a: 1\n")
    with pytest.raises(WorkspacePathError) as viewed:
        ports.read_file(request, "m.py")
    assert str(viewed.value) == (
        "m.py is not a file; did you mean: src/m.py, pkg/src/m.py?"
    )
    with pytest.raises(WorkspacePathError) as listed:
        ports.list_dir(request, "nodes/n1")
    assert str(listed.value) == (
        "nodes/n1 is not a directory; did you mean: src/nodes/n1?"
    )
    with pytest.raises(WorkspacePathError) as grepped:
        ports.grep(request, "a", "./nodes/n1/c.yaml")
    assert str(grepped.value) == (
        "./nodes/n1/c.yaml does not exist; did you mean: src/nodes/n1/c.yaml?"
    )
    # No hint when nothing ends with the path, or when the path exists.
    with pytest.raises(WorkspacePathError) as unknown:
        ports.read_file(request, "zz/none.py")
    assert str(unknown.value) == "zz/none.py is not a file"
    with pytest.raises(WorkspacePathError) as wrong_kind:
        ports.list_dir(request, "src/m.py")
    assert str(wrong_kind.value) == "src/m.py is not a directory"


def test_diff_includes_untracked_files_and_leaves_the_index_alone(
    tree: Path, tmp_path: Path
) -> None:
    ports = _ports(tmp_path)
    request = _request(tree)
    ports.write_file(request, "src/m.py", "def add(a, b):\n    return a + b\n")
    ports.write_file(request, "src/extra.py", "x = 1\n")
    diff = ports.diff(request)
    assert "+++ b/src/m.py" in diff
    assert "+++ b/src/extra.py" in diff
    staged = subprocess.run(
        ["git", "-C", str(tree), "diff", "--cached", "--name-only"],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    ).stdout
    assert staged == ""


@pytest.mark.parametrize("said", ["pass", "sys.stdout.buffer.write(bytes([255]))"])
def test_a_check_that_runs_out_of_time_is_still_a_check_with_an_answer(
    tree: Path, tmp_path: Path, said: str
) -> None:
    code = f"import sys, time; {said}; sys.stdout.flush(); time.sleep(30)"
    check = ModelDeclaredCheck(
        name="slow", argv=(sys.executable, "-c", code), timeout_seconds=1
    )
    result = _ports(tmp_path).run_check(_request(tree), check)
    assert (result.name, result.status, result.exit_code) == ("slow", "timeout", None)


def test_run_check_reports_pass_fail_and_a_stable_fingerprint(
    tree: Path, tmp_path: Path
) -> None:
    ports = _ports(tmp_path)
    request = _request(tree)
    failed = ports.run_check(request, request.checks[0])
    assert failed.status == "failed"
    again = ports.run_check(request, request.checks[0])
    assert failed.fingerprint == again.fingerprint
    ports.write_file(request, "src/m.py", "def add(a, b):\n    return a + b\n")
    assert ports.run_check(request, request.checks[0]).status == "passed"
    missing = ModelDeclaredCheck(name="nope", argv=("/no/such/binary",))
    assert ports.run_check(request, missing).status == "infra_error"


@pytest.mark.parametrize(("code", "status"), [(0, "passed"), (3, "failed")])
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_a_check_that_prints_bytes_that_are_no_text_keeps_its_result(
    tree: Path, tmp_path: Path, stream: str, code: int, status: str
) -> None:
    program = f"import os, sys; os.write(sys.{stream}.fileno(), bytes([255])); sys.exit({code})"
    check = ModelDeclaredCheck(name="bytes", argv=(sys.executable, "-c", program))
    result = _ports(tmp_path).run_check(_request(tree), check)
    assert (result.name, result.status, result.exit_code) == ("bytes", status, code)


def test_fingerprint_ignores_timings() -> None:
    assert check_fingerprint(1, "1 failed in 0.52s") == check_fingerprint(
        1, "1 failed in 3.10s"
    )
    assert check_fingerprint(1, "1 failed") != check_fingerprint(2, "1 failed")


def _format_once(
    tree: Path, tmp_path: Path, formatter: tuple[tuple[str, ...], ...]
) -> dict[str, object]:
    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_id = str(uuid.uuid4())
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "result.txt").write_text(
            json.dumps({"actions": [{"tool": "format", "file_path": "src/m.py"}]})
        )
        _write_receipt(run_dir, {"status": "success"})
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    ports = _ports(tmp_path, runner)
    request = _request(tree, formatter=formatter, max_turns=1)
    HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    receipt = json.loads(
        (
            tmp_path / "state" / "runs" / request.correlation_id / "loop_receipt.json"
        ).read_text()
    )
    return receipt["turns"][0]["actions"][0]


def test_formatter_chain_sorts_imports_then_formats(tree: Path, tmp_path: Path) -> None:
    (tree / "src" / "m.py").write_text(
        "import sys\nimport os\n\ndef add(a,b):\n return a+b\n"
    )
    observation = _format_once(
        tree,
        tmp_path,
        (
            (sys.executable, "-m", "ruff", "check", "--select", "I", "--fix"),
            (sys.executable, "-m", "ruff", "format"),
        ),
    )
    assert observation["ok"] is True
    assert (tree / "src" / "m.py").read_text() == (
        "import os\nimport sys\n\n\ndef add(a, b):\n    return a + b\n"
    )
    output = str(observation["output"])
    assert output.index("check --select I --fix src/m.py") < output.index(
        "format src/m.py"
    )


def test_formatter_chain_stops_at_first_failure(tree: Path, tmp_path: Path) -> None:
    original = (tree / "src" / "m.py").read_text()
    observation = _format_once(
        tree,
        tmp_path,
        (
            (
                sys.executable,
                "-c",
                "import sys; print('formatter failed'); sys.exit(7)",
            ),
            (
                sys.executable,
                "-c",
                "from pathlib import Path; import sys; "
                "Path(sys.argv[1]).write_text('unexpected')",
            ),
        ),
    )
    assert observation["ok"] is False
    assert "failed (exit 7)\nformatter failed" in str(observation["output"])
    assert "unexpected" not in str(observation["output"])
    assert (tree / "src" / "m.py").read_text() == original


def test_empty_formatter_refusal_text_is_unchanged(tree: Path, tmp_path: Path) -> None:
    observation = _format_once(tree, tmp_path, ())
    assert observation["ok"] is False
    assert observation["refused"] is True
    assert observation["output"] == "refused: no formatter is declared for this task"


def test_delegate_passes_the_prompt_by_file_and_carries_the_contract_lane_ticket_and_flags(
    tree: Path, tmp_path: Path
) -> None:
    seen: list[list[str]] = []
    prompts: list[str] = []
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        prompts.append(Path(argv[argv.index("--prompt-file") + 1]).read_text())
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "result.txt").write_text(
            'prose first\n```json\n{"actions": [{"tool": "view", "path": "src/m.py"}]}\n```'
        )
        _write_receipt(
            run_dir,
            {
                "model": "Qwen3.8-27B",
                "receipt": {
                    "result": {
                        "terminal_payload": {
                            "payload": {
                                "metrics": {"input_tokens": 10, "output_tokens": 4}
                            }
                        }
                    }
                },
            },
        )
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id) + "\n", "")

    ports = _ports(tmp_path, runner)
    reply = ports.delegate(_request(tree), "PROMPT", RESPONSE_CONTRACT, 1)
    argv = seen[0]
    assert argv[:3] == ["/bin/onex", "delegate", "--prompt-file"]
    assert "PROMPT" not in argv
    assert prompts == ["PROMPT"]
    assert not Path(argv[3]).exists()
    assert argv[argv.index("--task-type") + 1] == "code_generation"
    assert json.loads(argv[argv.index("--response-contract") + 1]) == RESPONSE_CONTRACT
    assert argv[argv.index("--caller-lane") + 1] == "lane-x"
    assert argv[argv.index("--ticket") + 1] == "OMN-20290"
    assert argv[argv.index("--locus") + 1] == "deployed-lane"
    assert reply.ok
    assert reply.run_id == run_id
    assert reply.model == "Qwen3.8-27B"
    assert reply.tokens_in == 10
    assert reply.tokens_out == 4
    assert reply.actions[0].path == "src/m.py"


@pytest.mark.parametrize("pinned", [False, True])
def test_a_deployed_lane_timeout_is_retried_once_in_process(
    tree: Path, tmp_path: Path, pinned: bool
) -> None:
    seen: list[list[str]] = []
    run_id = str(uuid.uuid4())
    flags = deployed_lane_delegate_flags("dev")
    pin = (
        ModelDelegatePin(
            backend_id="pinned",
            host="model.example",
            endpoint_url="https://model.example",
        )
        if pinned
        else None
    )

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        assert Path(argv[argv.index("--prompt-file") + 1]).read_text() == "PROMPT"
        if len(seen) == 1:
            raise subprocess.TimeoutExpired(argv, 900)
        assert "--bus inmemory --locus in-process" in " ".join(argv)
        assert "deployed-lane" not in argv
        start = seen[0].index("--bus")
        assert argv == [
            *seen[0][:start],
            *IN_PROCESS_DELEGATE_FLAGS,
            *seen[0][start + len(flags) :],
        ]
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(run_dir, {"status": "success", "backend_id": "pinned"})
        (run_dir / "result.txt").write_text('{"actions": [{"tool": "ls"}]}')
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    ports = DelegatedCodeEditPorts(
        onex=Path("/bin/onex"),
        state_root=tmp_path / "state",
        delegate_flags=flags,
        run_delegate=_graded(tmp_path, runner),
        max_tokens=1234,
        pin=pin,
    )
    reply = ports.delegate(_request(tree), "PROMPT", RESPONSE_CONTRACT, 1)
    assert reply.ok
    assert reply.run_id == run_id
    assert len(seen) == 2
    assert seen[1][seen[1].index("--max-tokens") + 1] == "1234"
    if pinned:
        assert seen[1][seen[1].index("--backend-id") + 1] == "pinned"


@pytest.mark.parametrize("returncode", [0, 1])
@pytest.mark.parametrize(
    "failure",
    [
        {"terminal_failure_cause": "no_terminal"},
        {"terminal_failure_cause": "timeout"},
        {"status": "timeout"},
        {"receipt": {"result": {"terminal_payload": None}}},
    ],
)
def test_a_deployed_lane_no_terminal_receipt_is_retried_once_in_process(
    tree: Path, tmp_path: Path, returncode: int, failure: dict[str, object]
) -> None:
    seen: list[list[str]] = []
    ids = [str(uuid.uuid4()), str(uuid.uuid4())]

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        run_id = ids[len(seen) - 1]
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        if len(seen) == 1:
            _write_receipt(run_dir, failure)
            return subprocess.CompletedProcess(
                argv, returncode, _envelope_line(run_id), "no result"
            )
        assert "--bus inmemory --locus in-process" in " ".join(argv)
        assert "deployed-lane" not in argv
        _write_receipt(run_dir, {"status": "success"})
        (run_dir / "result.txt").write_text('{"actions": [{"tool": "ls"}]}')
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert reply.ok
    assert reply.run_id == ids[1]
    assert len(seen) == 2


def test_a_deployed_lane_refusal_is_not_retried(tree: Path, tmp_path: Path) -> None:
    seen: list[list[str]] = []
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(run_dir, {"status": "refused"})
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "")

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert len(seen) == 1
    assert not reply.ok
    assert reply.invalid_reason == "onex delegate exited 1:  | receipt: refused"


def test_an_in_process_timeout_is_not_retried(tree: Path, tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        raise subprocess.TimeoutExpired(argv, 900)

    ports = _ports(tmp_path, runner, delegate_flags=IN_PROCESS_DELEGATE_FLAGS)
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert len(seen) == 1
    assert not reply.ok
    assert reply.invalid_reason == "onex delegate ran past 900 s"


@pytest.mark.parametrize("fault", [OSError("no such program"), ValueError("bad text")])
def test_a_retry_that_never_answers_keeps_the_call_before_it(
    tree: Path, tmp_path: Path, fault: Exception
) -> None:
    seen: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        if len(seen) == 1:
            raise subprocess.TimeoutExpired(argv, 900)
        raise fault

    with pytest.raises(DelegateCallLostError, match=str(fault)) as caught:
        _ports(tmp_path, runner).delegate(_request(tree), "PROMPT", {}, 1)
    assert caught.value.__cause__ is fault
    lost = caught.value.reply
    assert lost is not None
    assert (lost.run_id, lost.ok, lost.cut_off) == ("", False, False)
    assert type(fault).__name__ in lost.invalid_reason
    assert lost.retried is not None
    assert lost.retried.cut_off
    assert len(seen) == 2


def test_a_first_call_that_never_answers_is_a_lost_call(
    tree: Path, tmp_path: Path
) -> None:
    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise OSError("no such program")

    with pytest.raises(DelegateCallLostError, match="no such program") as caught:
        _ports(tmp_path, runner).delegate(_request(tree), "PROMPT", {}, 1)
    lost = caught.value.reply
    assert lost is not None
    assert lost.retried is None
    assert "OSError" in lost.invalid_reason


def test_a_prompt_file_that_cannot_be_written_is_no_call(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> int:
        raise PermissionError("no room")

    seen: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        raise AssertionError("no call was due")

    ports = _ports(tmp_path, runner)
    request = _request(tree)
    monkeypatch.setattr(Path, "write_text", refuse)
    with pytest.raises(PermissionError, match="no room"):
        ports.delegate(request, "PROMPT", {}, 1)
    assert seen == []


def test_a_prompt_file_that_stays_does_not_replace_the_answer(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 900)

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("the file stays")

    ports = _ports(tmp_path, runner, delegate_flags=IN_PROCESS_DELEGATE_FLAGS)
    request = _request(tree)
    monkeypatch.setattr(Path, "unlink", refuse)
    reply = ports.delegate(request, "PROMPT", {}, 1)
    assert reply.cut_off


@pytest.mark.parametrize("first_failure", [None, "timeout", "no_terminal"])
@pytest.mark.parametrize("retry_timeout", [False, True])
def test_a_failed_in_process_retry_names_both_causes(
    tree: Path, tmp_path: Path, retry_timeout: bool, first_failure: str | None
) -> None:
    seen: list[list[str]] = []
    run_id = str(uuid.uuid4())
    first_run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        if len(seen) == 1:
            if first_failure is None:
                raise subprocess.TimeoutExpired(argv, 900)
            run_dir = tmp_path / "state" / "runs" / first_run_id
            run_dir.mkdir(parents=True)
            _write_receipt(run_dir, {"terminal_failure_cause": first_failure})
            return subprocess.CompletedProcess(
                argv, 1, _envelope_line(first_run_id), ""
            )
        if retry_timeout:
            raise subprocess.TimeoutExpired(argv, 900)
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(run_dir, {})
        return subprocess.CompletedProcess(
            argv,
            1,
            _envelope_line(run_id),
            "HEADMARK" + "x" * 5000 + "TAILMARK",
        )

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert len(seen) == 2
    assert not reply.ok
    cause = "had no terminal" if first_failure == "no_terminal" else "timed out"
    assert reply.invalid_reason.startswith(
        f"deployed-lane {cause} (run {first_run_id if first_failure else '?'}); "
        "in-process retry: "
    )
    assert len(reply.invalid_reason) <= 4096
    if retry_timeout:
        assert reply.invalid_reason.endswith("onex delegate ran past 900 s")
    else:
        assert reply.run_id == run_id
        assert "HEADMARK" in reply.invalid_reason
        assert reply.invalid_reason.endswith("TAILMARK")


def _queued_receipt() -> dict[str, object]:
    """A deployed-lane receipt of a turn the consumer never started, as one written
    on 2026-11-12: status failed, terminal_class queued_not_started, and a null
    terminal payload inside receipt.result."""
    return {
        "status": "failed",
        "terminal_class": "queued_not_started",
        "terminal_failure_cause": None,
        "terminal_payload": None,
        "receipt": {"result": {"terminal_payload": None}},
    }


@pytest.mark.parametrize("returncode", [0, 1])
def test_a_deployed_lane_turn_that_never_started_is_retried_once_in_process(
    tree: Path, tmp_path: Path, returncode: int
) -> None:
    seen: list[list[str]] = []
    ids = [str(uuid.uuid4()), str(uuid.uuid4())]

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        run_id = ids[len(seen) - 1]
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        if len(seen) == 1:
            _write_receipt(run_dir, _queued_receipt())
            return subprocess.CompletedProcess(
                argv, returncode, _envelope_line(run_id), ""
            )
        assert "--bus inmemory --locus in-process" in " ".join(argv)
        assert "deployed-lane" not in argv
        _write_receipt(run_dir, {"status": "success"})
        (run_dir / "result.txt").write_text('{"actions": [{"tool": "ls"}]}')
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert reply.ok
    assert reply.run_id == ids[1]
    assert len(seen) == 2


def test_after_a_never_started_turn_later_turns_go_straight_in_process(
    tree: Path, tmp_path: Path
) -> None:
    seen: list[list[str]] = []
    ids = [str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())]

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        run_id = ids[len(seen) - 1]
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        if len(seen) == 1:
            _write_receipt(run_dir, _queued_receipt())
            return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "")
        assert "--bus inmemory --locus in-process" in " ".join(argv)
        assert "deployed-lane" not in argv
        _write_receipt(run_dir, {"status": "success"})
        (run_dir / "result.txt").write_text('{"actions": [{"tool": "ls"}]}')
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    ports = _ports(tmp_path, runner)
    for _ in range(2):
        ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert len(seen) == 3
    assert "--bus inmemory --locus in-process" in " ".join(seen[2])
    assert "deployed-lane" not in seen[2]


def test_a_failed_in_process_retry_after_a_never_started_turn_names_both_causes(
    tree: Path, tmp_path: Path
) -> None:
    seen: list[list[str]] = []
    run_id = str(uuid.uuid4())
    first_run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        if len(seen) == 1:
            run_dir = tmp_path / "state" / "runs" / first_run_id
            run_dir.mkdir(parents=True)
            _write_receipt(run_dir, _queued_receipt())
            return subprocess.CompletedProcess(
                argv, 1, _envelope_line(first_run_id), ""
            )
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "boom")

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.invalid_reason.startswith(
        f"deployed-lane {QUEUED_NOT_STARTED_CAUSE} (run {first_run_id}); "
        "in-process retry: "
    )


def test_a_never_started_receipt_on_an_in_process_turn_is_not_retried(
    tree: Path, tmp_path: Path
) -> None:
    seen: list[list[str]] = []
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(run_dir, _queued_receipt())
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "")

    ports = _ports(tmp_path, runner, delegate_flags=IN_PROCESS_DELEGATE_FLAGS)
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert len(seen) == 1
    assert not reply.ok


def test_a_loop_whose_first_turn_never_started_is_accepted_after_the_in_process_retry(
    tree: Path, tmp_path: Path
) -> None:
    replies = [
        {"actions": [{"tool": "view", "path": "src/m.py"}]},
        {
            "actions": [
                {
                    "tool": "edit",
                    "file_path": "src/m.py",
                    "old_string": "return 0",
                    "new_string": "return a + b",
                },
                {"tool": "run_check", "name": "tests"},
            ]
        },
        {
            "actions": [
                {
                    "tool": "finish",
                    "summary": "add returns a + b; tests/test_m.py passes",
                }
            ]
        },
    ]
    seen: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        run_id = str(uuid.uuid4())
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        if len(seen) == 1:
            _write_receipt(run_dir, _queued_receipt())
            return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "")
        (run_dir / "result.txt").write_text(json.dumps(replies[len(seen) - 2]))
        _write_receipt(run_dir, {"status": "success"})
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    ports = _ports(tmp_path, runner)
    request = _request(tree)
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert result.changed_paths == ("src/m.py",)
    for argv in seen[1:]:
        assert "--bus inmemory --locus in-process" in " ".join(argv)
        assert "deployed-lane" not in argv


def test_a_loop_whose_turns_never_start_and_whose_retries_fail_ends_delegate_failed_with_a_receipt(
    tree: Path, tmp_path: Path
) -> None:
    ids: list[str] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_id = str(uuid.uuid4())
        ids.append(run_id)
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        receipt = (
            _queued_receipt() if "deployed-lane" in argv else _failed_receipt(run_id)
        )
        _write_receipt(run_dir, receipt)
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "")

    ports = _ports(tmp_path, runner)
    request = _request(tree)
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    assert result.status == EnumCodeEditStatus.DELEGATE_FAILED
    loop_dir = tmp_path / "state" / "runs" / request.correlation_id
    assert (loop_dir / "loop_receipt.json").is_file()
    assert not (loop_dir / "loop_claim").exists()


def test_an_in_process_retry_checks_the_backend_pin(tree: Path, tmp_path: Path) -> None:
    seen: list[list[str]] = []
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        if len(seen) == 1:
            raise subprocess.TimeoutExpired(argv, 900)
        assert argv[argv.index("--backend-id") + 1] == "pinned"
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(run_dir, {"backend_id": "wrong"})
        (run_dir / "result.txt").write_text('{"actions": [{"tool": "ls"}]}')
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    ports = DelegatedCodeEditPorts(
        onex=Path("/bin/onex"),
        state_root=tmp_path / "state",
        delegate_flags=deployed_lane_delegate_flags("dev"),
        run_delegate=runner,
        pin=ModelDelegatePin(
            backend_id="pinned",
            host="model.example",
            endpoint_url="https://model.example",
        ),
    )
    with pytest.raises(DelegatePinViolationError, match="backend 'wrong'") as left:
        ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert len(seen) == 2
    # Both calls stay with the error, so the job's trace can name them (OMN-28875).
    lost = left.value.reply
    assert lost is not None
    assert (lost.run_id, lost.ok, lost.cut_off) == (run_id, False, False)
    assert "was not served there" in lost.invalid_reason
    assert lost.retried is not None
    assert lost.retried.cut_off


@pytest.mark.parametrize("text", ['{"actions": [{"tool": "ls"}]}', "invalid reply"])
def test_a_deployed_lane_result_text_is_not_retried_even_with_a_timeout_receipt(
    tree: Path, tmp_path: Path, text: str
) -> None:
    seen: list[list[str]] = []
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(run_dir, {"status": "timeout"})
        (run_dir / "result.txt").write_text(text)
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "")

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert len(seen) == 1
    assert reply.run_id == run_id
    # The text of a run that passed its time limit is not an answer (OMN-28279).
    assert reply.cut_off is True
    assert reply.ok is False
    assert reply.raw_text == ""


def test_a_prompt_over_one_argv_word_reaches_delegate_by_file_intact(
    tree: Path, tmp_path: Path
) -> None:
    long_prompt = "history line — é\n" * 20_000
    assert len(long_prompt.encode("utf-8")) > 200 * 1024
    seen: list[tuple[list[str], str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append((argv, Path(argv[argv.index("--prompt-file") + 1]).read_text()))
        return subprocess.CompletedProcess(argv, 3, "", "TRANSPORT FAILURE")

    reply = _ports(tmp_path, runner).delegate(
        _request(tree), long_prompt, RESPONSE_CONTRACT, 1
    )
    assert len(seen) == 1
    argv, delivered = seen[0]
    assert delivered == long_prompt
    assert all(len(word.encode("utf-8")) < 128 * 1024 for word in argv)
    assert "over" not in reply.invalid_reason
    assert not Path(argv[argv.index("--prompt-file") + 1]).exists()


def test_delegate_failure_is_a_failed_reply_not_an_exception(
    tree: Path, tmp_path: Path
) -> None:
    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 3, "", "TRANSPORT FAILURE")

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert not reply.raw_text
    assert "exited 3" in reply.invalid_reason


@pytest.mark.parametrize("has_receipt", [False, True])
def test_delegate_failure_keeps_the_head_and_tail_of_long_stderr(
    tree: Path, tmp_path: Path, has_receipt: bool
) -> None:
    head, tail = "HEADMARK", 'UndefinedTable: relation "x" does not exist'
    stderr = head + "x" * (5000 - len(head) - len(tail)) + tail
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if has_receipt:
            run_dir = tmp_path / "state" / "runs" / run_id
            run_dir.mkdir(parents=True)
            _write_receipt(run_dir, {"failure_reason": "receipt failure"})
        return subprocess.CompletedProcess(
            argv, 1, _envelope_line(run_id) if has_receipt else "", stderr + " \n"
        )

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert len(reply.invalid_reason) <= 4096
    assert reply.invalid_reason.startswith("onex delegate exited 1: HEADMARK")
    assert tail in reply.invalid_reason
    suffix = " | receipt: receipt failure" if has_receipt else ""
    assert reply.invalid_reason.endswith(tail + suffix)


def _failed_receipt(run_id: str) -> dict[str, object]:
    return {
        "status": "failed",
        "model": "",
        "run_id": run_id,
        "failure_reason": "delegate workflow failed",
        "terminal_failure_cause": "runtime error",
        "terminal_failure_reason": None,
        "receipt": {
            "status": "failed",
            "exit_code": 1,
            "metrics": {},
            "result": {
                "error": "",
                "exit_code": 1,
                "runtime_error_type": "UndefinedTable",
                "runtime_error_is_transport": False,
                "workflow_result": "failed",
                "terminal_payload": None,
                "handler_result": None,
            },
        },
    }


def test_a_null_terminal_payload_is_a_failed_reply_not_an_exception(
    tree: Path, tmp_path: Path
) -> None:
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(run_dir, _failed_receipt(run_id))
        return subprocess.CompletedProcess(
            argv, 1, _envelope_line(run_id) + "\n", "delegate failed"
        )

    reply = _ports(tmp_path, runner, delegate_flags=IN_PROCESS_DELEGATE_FLAGS).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert not reply.ok
    assert reply.raw_text == ""
    assert reply.run_id == run_id
    assert "exited 1" in reply.invalid_reason
    assert "UndefinedTable" in reply.invalid_reason
    assert "terminal_payload is null" in reply.invalid_reason
    assert "delegate workflow failed" in reply.invalid_reason


@pytest.mark.parametrize("returncode", [0, 1])
@pytest.mark.parametrize(
    "receipt_text",
    [
        '{"receipt": null}',
        '{"receipt": "invalid"}',
        '{"receipt": {"result": null}}',
        '{"receipt": {"result": []}}',
        '{"receipt": {"result": {"terminal_payload": null}}}',
        '{"receipt": {"result": {"terminal_payload": "invalid"}}}',
        '{"receipt": {"result": {"terminal_payload": {"payload": null}}}}',
        '{"receipt": {"result": {"terminal_payload": {"payload": "invalid"}}}}',
        '{"receipt": {"result": {"metrics": null}}}',
        '{"receipt": {"result": {"metrics": []}}}',
        '{"receipt": {"result": {"metrics": {"input_tokens": "x", "output_tokens": "x"}}}}',
        '{"receipt": {"result": {"metrics": {"input_tokens": [], "output_tokens": {}}}}}',
    ],
)
def test_malformed_receipts_return_failed_replies(
    tree: Path, tmp_path: Path, receipt_text: str, returncode: int
) -> None:
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(run_dir, json.loads(receipt_text))
        return subprocess.CompletedProcess(
            argv, returncode, _envelope_line(run_id), "stderr\n" + "x" * 310
        )

    reply = _ports(tmp_path, runner, delegate_flags=IN_PROCESS_DELEGATE_FLAGS).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert not reply.ok
    assert reply.raw_text == ""
    assert reply.run_id == run_id
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)
    reason = (
        "onex delegate exited 1: stderr\n" + "x" * 310
        if returncode
        else f"onex delegate run {run_id} returned no result text"
    )
    assert reply.invalid_reason.startswith(reason)


@pytest.mark.parametrize("returncode", [0, 1])
@pytest.mark.parametrize(
    "receipt_text", ["null", "[]", '"receipt"', "not json"], ids=lambda t: repr(t)
)
def test_a_receipt_that_cannot_carry_an_identity_is_an_unverified_failed_reply(
    tree: Path, tmp_path: Path, receipt_text: str, returncode: int
) -> None:
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "receipt.json").write_text(receipt_text)
        (run_dir / "result.txt").write_text('{"actions": [{"tool": "ls"}]}')
        return subprocess.CompletedProcess(
            argv, returncode, _envelope_line(run_id), "stderr\n" + "x" * 310
        )

    reply = _ports(tmp_path, runner, delegate_flags=IN_PROCESS_DELEGATE_FLAGS).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert not reply.ok
    assert reply.actions == ()
    assert reply.raw_text == ""
    assert reply.run_id == ""
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)
    assert "receipt" in reply.invalid_reason
    if returncode:
        assert "onex delegate exited 1: stderr\n" + "x" * 310 in reply.invalid_reason


@pytest.mark.parametrize(
    ("result_block", "expected_tokens"),
    [
        (
            {
                "terminal_payload": {
                    "payload": {"metrics": {"input_tokens": 10, "output_tokens": 4}}
                }
            },
            (10, 4),
        ),
        ({"metrics": {"input_tokens": 7, "output_tokens": 3}}, (7, 3)),
    ],
    ids=["deployed-lane", "in-process"],
)
@pytest.mark.parametrize("has_text", [False, True])
@pytest.mark.parametrize("returncode", [0, 1])
def test_delegate_receipt_metrics_are_preserved(
    tree: Path,
    tmp_path: Path,
    result_block: dict[str, object],
    expected_tokens: tuple[int, int],
    has_text: bool,
    returncode: int,
) -> None:
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(
            run_dir,
            {
                "status": "success",
                "model": "test-model",
                "receipt": {"result": result_block},
            },
        )
        if has_text:
            (run_dir / "result.txt").write_text('{"actions": [{"tool": "ls"}]}')
        return subprocess.CompletedProcess(
            argv, returncode, _envelope_line(run_id), "stderr"
        )

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert reply.ok is (has_text and returncode == 0)
    assert (reply.tokens_in, reply.tokens_out) == expected_tokens
    assert reply.model == "test-model"
    if has_text and returncode:
        assert "exited 1" in reply.invalid_reason
    if not has_text and returncode == 0:
        assert (
            reply.invalid_reason
            == f"onex delegate run {run_id} returned no result text"
        )
    elif not has_text:
        assert reply.invalid_reason == "onex delegate exited 1: stderr"


def test_delegate_failure_details_are_combined_on_one_line(
    tree: Path, tmp_path: Path
) -> None:
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(
            run_dir,
            {
                "status": "failed",
                "terminal_failure_cause": "runtime failure",
                "terminal_failure_reason": "missing\ntable",
                "failure_reason": "delegate\r\nfailed",
                "receipt": {
                    "result": {
                        "error": "query\nfailed",
                        "runtime_error_type": "UndefinedTable",
                        "terminal_payload": None,
                    }
                },
            },
        )
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    reply = _ports(tmp_path, runner, delegate_flags=IN_PROCESS_DELEGATE_FLAGS).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert not reply.ok
    assert reply.invalid_reason == (
        f"onex delegate run {run_id} returned no result text"
        " | receipt: failed; runtime failure; missing table; delegate failed; "
        "query failed; UndefinedTable; terminal_payload is null"
    )


def test_delegate_with_exit_zero_and_no_text_bounds_long_receipt_errors(
    tree: Path, tmp_path: Path
) -> None:
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(
            run_dir, {"failure_reason": "HEADMARK" + "x" * 5000 + "UndefinedTable"}
        )
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert len(reply.invalid_reason) <= 4096
    assert reply.invalid_reason.startswith(
        f"onex delegate run {run_id} returned no result text | receipt: HEADMARK"
    )
    assert reply.invalid_reason.endswith("UndefinedTable")


def test_unreadable_delegate_receipt_returns_a_failed_reply(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = str(uuid.uuid4())
    read_text = Path.read_text

    def unreadable(
        path: Path, encoding: str | None = None, errors: str | None = None
    ) -> str:
        if path.name == "receipt.json":
            raise PermissionError("unreadable")
        return read_text(path, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", unreadable)

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    reply = _ports(tmp_path, runner).delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.raw_text == ""


def test_a_loop_whose_delegate_receipts_are_null_ends_delegate_failed_with_a_receipt_and_no_claim(
    tree: Path, tmp_path: Path
) -> None:
    ids: list[str] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_id = str(uuid.uuid4())
        ids.append(run_id)
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(run_dir, _failed_receipt(run_id))
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "")

    ports = _ports(tmp_path, runner, delegate_flags=IN_PROCESS_DELEGATE_FLAGS)
    request = _request(tree)
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    assert result.status == EnumCodeEditStatus.DELEGATE_FAILED
    assert result.delegate_run_ids == tuple(ids)
    assert len(ids) == 2
    loop_dir = tmp_path / "state" / "runs" / request.correlation_id
    assert (loop_dir / "loop_receipt.json").is_file()
    receipt = json.loads((loop_dir / "loop_receipt.json").read_text())
    assert "UndefinedTable" in receipt["error"]["detail"]
    assert not (loop_dir / "loop_claim").exists()
    with pytest.raises(
        LoopReceiptExistsError, match="already claimed and has a receipt"
    ):
        HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    assert len(ids) == 2


def test_failed_loop_receipt_keeps_the_error_at_the_end_of_long_stderr(
    tree: Path, tmp_path: Path
) -> None:
    head, tail = "HEADMARK", 'UndefinedTable: relation "x" does not exist'
    stderr = head + "x" * (5000 - len(head) - len(tail)) + tail

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_id = str(uuid.uuid4())
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "receipt.json").write_text("null")
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), stderr)

    request = _request(tree)
    result = HandlerDelegatedCodeEditOrchestrator(_ports(tmp_path, runner)).run(request)
    assert result.status == EnumCodeEditStatus.DELEGATE_FAILED
    assert len(result.detail) <= 300
    assert tail in result.detail
    loop_dir = tmp_path / "state" / "runs" / request.correlation_id
    receipt = json.loads((loop_dir / "loop_receipt.json").read_text())
    assert receipt["error"]["status"] == "delegate_failed"
    assert receipt["error"]["turns"] == 2
    assert len(receipt["error"]["detail"]) <= 4096
    assert head in receipt["error"]["detail"]
    assert tail in receipt["error"]["detail"]
    for turn in receipt["turns"]:
        assert len(turn["invalid_reason"]) <= 4096
        assert head in turn["invalid_reason"]
        assert tail in turn["invalid_reason"]
    assert not (loop_dir / "loop_claim").exists()


def test_an_unexpected_port_exception_still_writes_the_receipt_and_releases_the_claim(
    tree: Path, tmp_path: Path
) -> None:
    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise RuntimeError("boom")

    request = _request(tree)
    result = HandlerDelegatedCodeEditOrchestrator(_ports(tmp_path, runner)).run(request)
    assert result.status == EnumCodeEditStatus.INFRA_ERROR
    assert "RuntimeError: boom" in result.detail
    loop_dir = tmp_path / "state" / "runs" / request.correlation_id
    assert (loop_dir / "loop_receipt.json").is_file()
    assert not (loop_dir / "loop_claim").exists()


def test_end_to_end_loop_with_a_scripted_model_is_accepted_and_scored(
    tree: Path, tmp_path: Path
) -> None:
    replies = [
        {"actions": [{"tool": "view", "path": "src/m.py"}]},
        {
            "actions": [
                {
                    "tool": "edit",
                    "file_path": "src/m.py",
                    "old_string": "return 0",
                    "new_string": "return a + b",
                },
                {"tool": "run_check", "name": "tests"},
            ]
        },
        {
            "actions": [
                {
                    "tool": "finish",
                    "summary": "add returns a + b; tests/test_m.py passes",
                }
            ]
        },
    ]
    ids: list[str] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_id = str(uuid.uuid4())
        ids.append(run_id)
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "result.txt").write_text(json.dumps(replies[len(ids) - 1]))
        _write_receipt(run_dir, {"status": "success"})
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    ports = _ports(tmp_path, runner)
    request = _request(tree)
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert result.delegate_run_ids == tuple(ids)
    assert result.changed_paths == ("src/m.py",)
    assert result.rubric_outcome == "PASS", receipt_text(tmp_path, request)
    receipt = json.loads(
        (
            tmp_path / "state" / "runs" / request.correlation_id / "loop_receipt.json"
        ).read_text()
    )
    assert receipt["delegate_run_ids"] == ids
    assert receipt["rubric_verdict"]["schema"] == "tool-use-rubric-verdict.v1"
    assert "+    return a + b" in receipt["diff"]
    with pytest.raises(LoopReceiptExistsError):
        HandlerDelegatedCodeEditOrchestrator(ports).run(request)


def test_score_transcript_passes_a_clean_run() -> None:
    record = score_transcript(
        {
            "request_text": "fix add",
            "answer_text": "fixed; tests/test_m.py passes",
            "tool_schemas": [
                {
                    "type": "function",
                    "function": {
                        "name": "view",
                        "parameters": {
                            "type": "object",
                            "properties": {"path": {"type": "string"}},
                            "required": ["path"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "run_check",
                        "parameters": {
                            "type": "object",
                            "properties": {"name": {"type": "string"}},
                            "required": ["name"],
                        },
                    },
                },
            ],
            "calls": [
                {
                    "call_id": "t1a1",
                    "tool_name": "view",
                    "arguments_json": '{"path": "src/m.py"}',
                    "status": "ok",
                    "output": "def add",
                },
                {
                    "call_id": "t1a2",
                    "tool_name": "run_check",
                    "arguments_json": '{"name": "tests"}',
                    "status": "ok",
                    "output": "$ pytest -q tests/test_m.py\npassed (exit 0)\n1 passed",
                },
            ],
            "turn_count": 1,
            "wall_time_ms": 1000,
            "workspace_files": [["src/m.py", 2], ["tests/test_m.py", 6]],
            "execution_results": [["tests/test_m.py", True]],
        },
        run_ref="r",
    )
    assert record["verdict"]["outcome"] == "PASS"  # type: ignore[index]


def receipt_text(tmp_path: Path, request: ModelDelegatedCodeEditRequest) -> str:
    path = tmp_path / "state" / "runs" / request.correlation_id / "loop_receipt.json"
    return json.dumps(json.loads(path.read_text())["rubric_verdict"]["verdict"])[:2000]


def test_claim_is_exclusive_even_before_a_receipt_exists(tmp_path: Path) -> None:
    ports = _ports(tmp_path)
    loop_id = str(uuid.uuid4())
    ports.claim_loop_receipt(loop_id)
    with pytest.raises(LoopReceiptExistsError, match="already claimed"):
        ports.claim_loop_receipt(loop_id)


def test_claim_is_refused_after_a_receipt_releases_the_claim(tmp_path: Path) -> None:
    ports = _ports(tmp_path)
    loop_id = str(uuid.uuid4())
    ports.claim_loop_receipt(loop_id)
    ports.write_loop_receipt(loop_id, {"status": "done"})
    loop_dir = tmp_path / "state" / "runs" / loop_id
    assert not (loop_dir / "loop_claim").exists()
    with pytest.raises(
        LoopReceiptExistsError, match="already claimed and has a receipt"
    ):
        ports.claim_loop_receipt(loop_id)
    assert not (loop_dir / "loop_claim").exists()


def test_a_receipt_appearing_during_claim_releases_the_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ports = _ports(tmp_path)
    loop_id = str(uuid.uuid4())
    loop_dir = tmp_path / "state" / "runs" / loop_id
    receipt = loop_dir / "loop_receipt.json"
    exists = Path.exists
    checks = 0

    def appears(path: Path) -> bool:
        nonlocal checks
        if path == receipt:
            checks += 1
            if checks == 2:
                assert (loop_dir / "loop_claim").is_file()
                receipt.write_text("{}\n")
        return exists(path)

    monkeypatch.setattr(Path, "exists", appears)
    with pytest.raises(
        LoopReceiptExistsError, match="already claimed and has a receipt"
    ):
        ports.claim_loop_receipt(loop_id)
    assert receipt.is_file()
    assert not (loop_dir / "loop_claim").exists()


def test_loop_receipt_is_published_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ports = _ports(tmp_path)
    loop_id = str(uuid.uuid4())
    ports.claim_loop_receipt(loop_id)
    loop_dir = tmp_path / "state" / "runs" / loop_id
    receipt = loop_dir / "loop_receipt.json"
    replace = os.replace
    replacements: list[Path] = []

    def publish(source: Path, destination: Path) -> None:
        assert source.parent == receipt.parent
        assert destination == receipt
        assert not receipt.exists()
        assert json.loads(source.read_text()) == {"status": "done"}
        replacements.append(source)
        replace(source, destination)

    monkeypatch.setattr(os, "replace", publish)
    ports.write_loop_receipt(loop_id, {"status": "done"})
    assert len(replacements) == 1
    assert json.loads(receipt.read_text()) == {"status": "done"}
    assert not (loop_dir / "loop_claim").exists()
    assert not replacements[0].exists()


def test_failed_receipt_write_still_releases_the_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ports = _ports(tmp_path)
    loop_id = str(uuid.uuid4())
    ports.claim_loop_receipt(loop_id)
    loop_dir = tmp_path / "state" / "runs" / loop_id

    def fail(source: Path, destination: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        ports.write_loop_receipt(loop_id, {"status": "done"})
    assert not (loop_dir / "loop_claim").exists()
    # Only the claim's pre-run record (OMN-20514) remains: no temporary file.
    assert [entry.name for entry in loop_dir.iterdir()] == ["pre_run.json"]


def test_resume_claim_archives_each_prior_receipt(tmp_path: Path) -> None:
    ports = _ports(tmp_path)
    loop_id = str(uuid.uuid4())
    ports.claim_loop_receipt(loop_id)
    ports.write_loop_receipt(loop_id, {"segment": 0})
    loop_dir = tmp_path / "state" / "runs" / loop_id
    for number in (1, 2):
        ports.claim_loop_receipt(loop_id, resume=True)
        assert (loop_dir / "loop_claim").exists()
        assert not (loop_dir / "loop_receipt.json").exists()
        assert json.loads((loop_dir / f"loop_receipt.{number}.json").read_text()) == {
            "segment": number - 1
        }
        ports.write_loop_receipt(loop_id, {"segment": number})
    assert ports.load_loop_receipt(loop_id) == {"segment": 2}


def test_resume_claim_without_receipt_releases_claim(tmp_path: Path) -> None:
    ports = _ports(tmp_path)
    loop_id = str(uuid.uuid4())
    with pytest.raises(ResumeRefusedError, match="no receipt"):
        ports.claim_loop_receipt(loop_id, resume=True)
    assert not (tmp_path / "state" / "runs" / loop_id / "loop_claim").exists()


def test_held_claim_refuses_resume_without_archiving(tmp_path: Path) -> None:
    ports = _ports(tmp_path)
    loop_id = str(uuid.uuid4())
    ports.claim_loop_receipt(loop_id)
    loop_dir = tmp_path / "state" / "runs" / loop_id
    (loop_dir / "loop_receipt.json").write_text("{}")
    with pytest.raises(LoopReceiptExistsError, match="already claimed"):
        ports.claim_loop_receipt(loop_id, resume=True)
    assert (loop_dir / "loop_claim").exists()
    assert (loop_dir / "loop_receipt.json").exists()
    assert list(loop_dir.glob("loop_receipt.*.json")) == []


@pytest.mark.parametrize("text", [None, "garbage", "[]", "null", '"text"'])
def test_load_loop_receipt_absent_or_invalid(tmp_path: Path, text: str | None) -> None:
    ports = _ports(tmp_path)
    loop_id = str(uuid.uuid4())
    if text is not None:
        loop_dir = tmp_path / "state" / "runs" / loop_id
        loop_dir.mkdir(parents=True)
        (loop_dir / "loop_receipt.json").write_text(text)
    assert ports.load_loop_receipt(loop_id) is None


def test_resume_end_to_end_archives_interruption_and_accepts(
    tree: Path, tmp_path: Path
) -> None:
    calls = 0

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        run_id = str(uuid.uuid4())
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        if calls in (2, 3):
            return subprocess.CompletedProcess(
                argv, 1, _envelope_line(run_id), "failed"
            )
        reply = (
            {
                "actions": [
                    {
                        "tool": "edit",
                        "file_path": "src/m.py",
                        "old_string": "return 0",
                        "new_string": "return a + b",
                    }
                ]
            }
            if calls == 1
            else {"actions": [{"tool": "finish", "summary": "tests/test_m.py passes"}]}
        )
        (run_dir / "result.txt").write_text(json.dumps(reply))
        _write_receipt(run_dir, {"status": "success"})
        return subprocess.CompletedProcess(argv, 0, _envelope_line(run_id), "")

    request = _request(tree)
    ports = _ports(tmp_path, runner)
    handler = HandlerDelegatedCodeEditOrchestrator(ports)
    result = handler.run(request)
    assert result.status == EnumCodeEditStatus.DELEGATE_FAILED
    assert result.resumable
    prior = ports.load_loop_receipt(request.correlation_id)
    assert prior is not None
    assert json.loads(json.dumps(prior))["resume"]["last_good_turn"] == 1
    result = handler.run(request, resume=True)
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert result.turns == 2
    loop_dir = tmp_path / "state" / "runs" / request.correlation_id
    receipt = json.loads((loop_dir / "loop_receipt.json").read_text())
    assert receipt["result"]["status"] == "accepted"
    assert receipt["resumes"] == 1
    assert json.loads((loop_dir / "loop_receipt.1.json").read_text()) == prior
    assert not (loop_dir / "loop_claim").exists()
    assert calls == 4


def test_a_pinned_run_whose_answer_a_gate_refused_is_an_unusable_reply_not_a_pin_violation(
    tree: Path, tmp_path: Path
) -> None:
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(
            run_dir,
            {
                "status": "failed",
                "terminal_failure_reason": "quality_veto",
                "failure_reason": "SCHEMA_VIOLATION: root is a list",
                "attempts": [
                    {"backend_id": "pinned", "acceptance_decision": "terminate"}
                ],
            },
        )
        (run_dir / "result.txt").write_text("")
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "")

    ports = DelegatedCodeEditPorts(
        onex=Path("/bin/onex"),
        state_root=tmp_path / "state",
        delegate_flags=deployed_lane_delegate_flags("dev"),
        run_delegate=runner,
        pin=ModelDelegatePin(
            backend_id="pinned",
            host="model.example",
            endpoint_url="https://model.example",
        ),
    )
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.raw_text
    assert "quality_veto" in reply.raw_text
    assert reply.run_id == run_id


def test_a_pinned_run_refused_by_a_gate_on_another_backend_is_still_a_pin_violation(
    tree: Path, tmp_path: Path
) -> None:
    run_id = str(uuid.uuid4())

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_receipt(
            run_dir,
            {
                "status": "failed",
                "terminal_failure_reason": "quality_veto",
                "failure_reason": "SCHEMA_VIOLATION: root is a list",
                "attempts": [
                    {"backend_id": "wrong", "acceptance_decision": "terminate"}
                ],
            },
        )
        (run_dir / "result.txt").write_text("")
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), "")

    ports = DelegatedCodeEditPorts(
        onex=Path("/bin/onex"),
        state_root=tmp_path / "state",
        delegate_flags=deployed_lane_delegate_flags("dev"),
        run_delegate=runner,
        pin=ModelDelegatePin(
            backend_id="pinned",
            host="model.example",
            endpoint_url="https://model.example",
        ),
    )
    with pytest.raises(DelegatePinViolationError):
        ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)


# -- the machine-readable receipt (OMN-27596) --------------------------------
#
# The real output contract of ``onex delegate`` as a caller sees it:
#
# * without ``--json`` stdout is the model's answer and stderr one summary line.
#   The run id and the artifacts line go to the run's diagnostics log, so a
#   caller that did not ask for ``--json`` is told nothing it can verify.
# * with ``--json`` stdout is ONE line, the typed receipt envelope (it carries
#   ``run_id`` and ``correlation_id``); a run that succeeded says its artifacts
#   line on stderr, a run that failed says one plain line.
# * a refusal raised after argument parsing writes the run files and says no
#   envelope and no artifacts line; a refusal raised by argument parsing says
#   the artifacts line on stderr.

_PIN = ModelDelegatePin(
    backend_id="pinned", host="model.example", endpoint_url="https://model.example"
)
_VIEW = json.dumps({"actions": [{"tool": "view", "path": "src/m.py"}]})


def _answer(path: str) -> str:
    return json.dumps({"actions": [{"tool": "view", "path": path}]})


@dataclass
class _Turn:
    """One scripted delegate run: its identity, answer, tokens and route."""

    answer: str = _VIEW
    tokens: tuple[int, int] = (10, 4)
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    backend_id: str = "pinned"
    host: str = "model.example"
    status: str = "success"
    exit_code: int = 0


def _envelope(turn: _Turn) -> dict[str, object]:
    """The typed receipt ``--json`` prints on stdout (a ``ModelSkillResult``)."""
    return {
        "skill_name": "node_delegate_skill_orchestrator",
        "node_name": "node_delegate_skill_orchestrator",
        "status": turn.status,
        "correlation_id": turn.correlation_id,
        "run_id": turn.run_id,
        "exit_code": turn.exit_code,
        "duration_ms": 1250,
        "result_model": "omnimarket.models.ModelDelegateSkillResponse",
        "result": {
            "terminal_payload": {
                "payload": {
                    "response": turn.answer,
                    "metrics": {
                        "input_tokens": turn.tokens[0],
                        "output_tokens": turn.tokens[1],
                    },
                    "attempts": [
                        {"backend_id": turn.backend_id, "host": turn.host},
                    ],
                }
            }
        },
    }


def _receipt_file(turn: _Turn) -> dict[str, object]:
    """``receipt.json`` as the CLI writes it: identity at the top level."""
    return {
        "receipt_id": turn.correlation_id,
        "correlation_id": turn.correlation_id,
        "run_id": turn.run_id,
        "backend_id": turn.backend_id,
        "model": "Qwen3.8-27B",
        "endpoint": "https://model.example",
        "routing_tier": "local",
        "status": turn.status,
        "receipt": _envelope(turn),
    }


def _write_run(
    state_root: Path,
    turn: _Turn,
    edit: Callable[[dict[str, object]], None] | None = None,
) -> Path:
    run_dir = state_root / "runs" / turn.run_id
    run_dir.mkdir(parents=True)
    receipt = _receipt_file(turn)
    if edit is not None:
        edit(receipt)
    (run_dir / "receipt.json").write_text(json.dumps(receipt, indent=2))
    (run_dir / "result.txt").write_text(turn.answer)
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "run_id": turn.run_id,
                "correlation_id": turn.correlation_id,
                "prompt": "P",
            }
        )
    )
    return run_dir


def _artifacts_line(run_dir: Path) -> str:
    return (
        "delegate artifacts: "
        + " ".join(str(run_dir / n) for n in ("result.txt", "receipt.json", "run.json"))
        + f" state_root={run_dir.parent.parent}"
    )


class _FakeDelegate:
    """``onex delegate`` whose output depends on whether ``--json`` was asked for.

    Every call writes the run's files, as the real command does, and then says
    what the real command says: the answer and one summary line by default; one
    envelope line (and the artifacts line on success, one plain line on failure)
    with ``--json``.
    """

    def __init__(
        self,
        state_root: Path,
        turns: list[_Turn],
        *,
        always_envelope: bool = False,
        stdout: str | Callable[[_Turn, dict[str, object]], str] | None = None,
        stderr: str | Callable[[_Turn, Path], str] | None = None,
        receipt_edit: Callable[[dict[str, object]], None] | None = None,
        edits: dict[int, Callable[[dict[str, object]], None]] | None = None,
        timeouts: frozenset[int] = frozenset(),
        write_run: bool = True,
    ) -> None:
        self.state_root = state_root
        self.turns = turns
        self.argvs: list[list[str]] = []
        self._always_envelope = always_envelope
        self._stdout = stdout
        self._stderr = stderr
        self._receipt_edit = receipt_edit
        self._edits = edits or {}
        self._timeouts = timeouts
        self._write_run = write_run

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        call = len(self.argvs)
        self.argvs.append(argv)
        if call in self._timeouts:
            raise subprocess.TimeoutExpired(argv, 900)
        turn = self.turns[call]
        run_dir = self.state_root / "runs" / turn.run_id
        if self._write_run:
            run_dir = _write_run(
                self.state_root, turn, self._edits.get(call, self._receipt_edit)
            )
        envelope = _envelope(turn)
        if isinstance(self._stdout, str):
            out = self._stdout
        elif self._stdout is not None:
            out = self._stdout(turn, envelope)
        elif "--json" in argv or self._always_envelope:
            out = json.dumps(envelope) + "\n"
        else:
            out = turn.answer + "\n"
        if isinstance(self._stderr, str):
            err = self._stderr
        elif self._stderr is not None:
            err = self._stderr(turn, run_dir)
        elif "--json" not in argv:
            err = "onex delegate: model Qwen3.8-27B, 1.2 s, cost $0.0000\n"
        elif turn.exit_code == 0:
            err = _artifacts_line(run_dir) + "\n"
        else:
            err = "onex delegate failed: the run did not complete\n"
        return subprocess.CompletedProcess(argv, turn.exit_code, out, err)


def _pinned_ports(
    tmp_path: Path, runner: _FakeDelegate, *, pinned: bool = True
) -> DelegatedCodeEditPorts:
    return DelegatedCodeEditPorts(
        onex=Path("/bin/onex"),
        state_root=tmp_path / "state",
        delegate_flags=deployed_lane_delegate_flags("dev"),
        run_delegate=runner,
        pin=_PIN if pinned else None,
    )


def test_a_successful_pinned_turn_applies_its_actions_and_counts_its_tokens_json(
    tree: Path, tmp_path: Path
) -> None:
    turn = _Turn(tokens=(3000, 426))
    fake = _FakeDelegate(tmp_path / "state", [turn])
    reply = _pinned_ports(tmp_path, fake).delegate(
        _request(tree), "PROMPT", RESPONSE_CONTRACT, 1
    )
    assert reply.ok, reply.invalid_reason
    assert reply.run_id == turn.run_id
    assert reply.actions[0].path == "src/m.py"
    assert (reply.tokens_in, reply.tokens_out) == (3000, 426)
    assert reply.model == "Qwen3.8-27B"
    assert reply.raw_text == turn.answer


def test_two_pinned_turns_in_a_row_keep_each_turns_run_id_tokens_and_text(
    tree: Path, tmp_path: Path
) -> None:
    first = _Turn(answer=_answer("src/a.py"), tokens=(11, 1))
    second = _Turn(answer=_answer("src/b.py"), tokens=(22, 2))
    fake = _FakeDelegate(tmp_path / "state", [first, second])
    ports = _pinned_ports(tmp_path, fake)
    replies = [
        ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, n) for n in (1, 2)
    ]
    for reply, turn in zip(replies, (first, second), strict=True):
        assert reply.ok, reply.invalid_reason
        assert reply.run_id == turn.run_id
        assert (reply.tokens_in, reply.tokens_out) == turn.tokens
        assert reply.raw_text == turn.answer
        assert reply.actions[0].path == json.loads(turn.answer)["actions"][0]["path"]


def test_a_pinned_loop_over_the_real_delegate_shapes_is_accepted_json(
    tree: Path, tmp_path: Path
) -> None:
    answers = [
        {"actions": [{"tool": "view", "path": "src/m.py"}]},
        {
            "actions": [
                {
                    "tool": "edit",
                    "file_path": "src/m.py",
                    "old_string": "return 0",
                    "new_string": "return a + b",
                },
                {"tool": "run_check", "name": "tests"},
            ]
        },
        {"actions": [{"tool": "finish", "summary": "add returns a + b; tests pass"}]},
    ]
    turns = [
        _Turn(answer=json.dumps(a), tokens=(100 * n, 10 * n))
        for n, a in enumerate(answers, start=1)
    ]
    fake = _FakeDelegate(tmp_path / "state", turns)
    result = HandlerDelegatedCodeEditOrchestrator(_pinned_ports(tmp_path, fake)).run(
        _request(tree)
    )
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert result.delegate_run_ids == tuple(t.run_id for t in turns)
    assert (result.local_tokens_in, result.local_tokens_out) == (600, 60)
    assert result.changed_paths == ("src/m.py",)


def _queued_edit(receipt: dict[str, object]) -> None:
    receipt.update(_queued_receipt())
    inner = receipt["receipt"]
    assert isinstance(inner, dict)
    inner["result"] = {"terminal_payload": None}


def _timeout_edit(receipt: dict[str, object]) -> None:
    receipt["terminal_failure_cause"] = "timeout"


@pytest.mark.parametrize("first", ["queued", "timeout-receipt", "timeout-process"])
@pytest.mark.parametrize("pinned", [False, True])
def test_json_is_requested_on_every_delegate_call_including_the_retry_and_fallback(
    tree: Path, tmp_path: Path, first: str, pinned: bool
) -> None:
    failing = _Turn(status="failed", exit_code=1, answer="")
    retry = _Turn(answer=_answer("src/r.py"), tokens=(7, 3))
    fake = _FakeDelegate(
        tmp_path / "state",
        [failing, retry],
        edits={0: _queued_edit if first == "queued" else _timeout_edit}
        if first != "timeout-process"
        else {},
        timeouts=frozenset({0}) if first == "timeout-process" else frozenset(),
    )
    reply = _pinned_ports(tmp_path, fake, pinned=pinned).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert len(fake.argvs) == 2
    assert all("--json" in argv for argv in fake.argvs)
    assert "deployed-lane" in fake.argvs[0]
    assert "--bus inmemory --locus in-process" in " ".join(fake.argvs[1])
    assert reply.ok, reply.invalid_reason
    assert reply.run_id == retry.run_id
    assert (reply.tokens_in, reply.tokens_out) == (7, 3)


def test_json_is_requested_again_on_every_turn_after_the_lane_was_demoted(
    tree: Path, tmp_path: Path
) -> None:
    turns = [_Turn(status="failed", exit_code=1, answer=""), _Turn(), _Turn()]
    fake = _FakeDelegate(tmp_path / "state", turns, edits={0: _queued_edit})
    ports = _pinned_ports(tmp_path, fake, pinned=False)
    for n in (1, 2):
        assert ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, n).ok
    assert len(fake.argvs) == 3
    assert all("--json" in argv for argv in fake.argvs)
    assert "deployed-lane" not in fake.argvs[2]


_ELSEWHERE = str(uuid.uuid4())


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "not-a-uuid",
        "../escape",
        "{tmp}/absolute-escape",
        "..",
        str(uuid.uuid4())[:-1],
        str(uuid.uuid4()) + "/../escape",
        str(uuid.uuid4()).upper(),
        str(uuid.uuid4()).replace("-", ""),
    ],
    ids=[
        "empty",
        "word",
        "dotdot-path",
        "absolute-path",
        "dotdot",
        "short",
        "uuid-then-path",
        "uppercase",
        "no-hyphens",
    ],
)
def test_a_malformed_run_id_in_the_envelope_is_never_joined_into_a_path(
    tree: Path, tmp_path: Path, pinned: bool, bad_id: str
) -> None:
    bad_id = bad_id.replace("{tmp}", str(tmp_path))
    turn = _Turn()
    # What a path-like id would reach if it were trusted: a run directory whose
    # receipt names that very id and whose answer holds valid actions and
    # tokens, so a removed guard yields a good reply and not just a refusal.
    decoy = replace(turn, answer=_answer("src/escape.py"), tokens=(999, 99))
    escape = tmp_path / "state" / "runs" / bad_id
    escape.mkdir(parents=True, exist_ok=True)
    receipt = _receipt_file(decoy)
    receipt["run_id"] = bad_id
    (escape / "receipt.json").write_text(json.dumps(receipt))
    (escape / "result.txt").write_text(decoy.answer)

    def stdout(t: _Turn, envelope: dict[str, object]) -> str:
        return json.dumps({**envelope, "run_id": bad_id}) + "\n"

    fake = _FakeDelegate(tmp_path / "state", [turn], stdout=stdout)
    ports = _pinned_ports(tmp_path, fake, pinned=pinned)
    if pinned:
        with pytest.raises(DelegatePinViolationError, match="no verifiable run id"):
            ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
        return
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.actions == ()
    assert reply.run_id == ""
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


@pytest.mark.parametrize("pinned", [False, True])
def test_a_delegate_that_prints_no_run_id_is_unverifiable_run_id_absent(
    tree: Path, tmp_path: Path, pinned: bool
) -> None:
    fake = _FakeDelegate(
        tmp_path / "state",
        [_Turn()],
        stdout="",
        stderr="onex delegate: model Qwen3.8-27B, 1.2 s, cost $0.0000\n",
    )
    ports = _pinned_ports(tmp_path, fake, pinned=pinned)
    if pinned:
        with pytest.raises(DelegatePinViolationError, match="no verifiable run id"):
            ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
        return
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.actions == ()
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


def _decoy(tmp_path: Path) -> _Turn:
    """Another run that really is on disk, with its own answer and tokens."""
    decoy = _Turn(answer=_answer("src/decoy.py"), tokens=(999, 99))
    _write_run(tmp_path / "state", decoy)
    return decoy


@pytest.mark.parametrize("pinned", [False, True])
def test_a_run_id_inside_the_models_answer_is_not_a_run_id(
    tree: Path, tmp_path: Path, pinned: bool
) -> None:
    decoy = _decoy(tmp_path)
    turn = _Turn()
    # The human form: stdout is the model's answer, and the model wrote a run id.
    answer = json.dumps({"actions": [{"tool": "ls"}], "run_id": decoy.run_id})
    fake = _FakeDelegate(
        tmp_path / "state",
        [turn],
        stdout=answer + "\n",
        stderr="onex delegate: model Qwen3.8-27B, 1.2 s\n",
    )
    ports = _pinned_ports(tmp_path, fake, pinned=pinned)
    if pinned:
        with pytest.raises(DelegatePinViolationError, match="no verifiable run id"):
            ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
        return
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.actions == ()
    assert reply.run_id != decoy.run_id
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


@pytest.mark.parametrize("pinned", [False, True])
def test_an_unrelated_json_line_naming_a_run_id_is_not_the_envelope(
    tree: Path, tmp_path: Path, pinned: bool
) -> None:
    decoy = _decoy(tmp_path)
    fake = _FakeDelegate(
        tmp_path / "state",
        [_Turn()],
        stdout=json.dumps({"event": "progress", "run_id": decoy.run_id}) + "\n",
        stderr="",
    )
    ports = _pinned_ports(tmp_path, fake, pinned=pinned)
    if pinned:
        with pytest.raises(DelegatePinViolationError, match="no verifiable run id"):
            ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
        return
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.actions == ()
    assert reply.run_id != decoy.run_id
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize(
    "trailing",
    [json.dumps({"event": "done"}), json.dumps({"skill_name": "other"}), "all done"],
    ids=["json-line", "other-skill-line", "text-line"],
)
def test_an_unrelated_line_after_the_envelope_means_there_is_no_envelope(
    tree: Path, tmp_path: Path, pinned: bool, trailing: str
) -> None:
    # Run A's envelope is on stdout and A's receipt is on disk, but it is not the
    # last non-blank line: only the last line is read, so nothing is verifiable.
    turn = _Turn(tokens=(5, 2))
    fake = _FakeDelegate(
        tmp_path / "state",
        [turn],
        stdout=lambda _t, e: json.dumps(e) + "\n" + trailing + "\n\n",
        stderr="",
    )
    ports = _pinned_ports(tmp_path, fake, pinned=pinned)
    if pinned:
        with pytest.raises(DelegatePinViolationError, match="no verifiable run id"):
            ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
        return
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.actions == ()
    assert reply.run_id == ""
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


def test_an_unrelated_json_line_before_the_envelope_does_not_displace_it(
    tree: Path, tmp_path: Path
) -> None:
    decoy = _decoy(tmp_path)
    turn = _Turn(tokens=(5, 2))
    fake = _FakeDelegate(
        tmp_path / "state",
        [turn],
        stdout=lambda _t, e: (
            json.dumps({"event": "x", "run_id": decoy.run_id})
            + "\n"
            + json.dumps(e)
            + "\n"
        ),
    )
    reply = _pinned_ports(tmp_path, fake).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert reply.ok, reply.invalid_reason
    assert reply.run_id == turn.run_id
    assert (reply.tokens_in, reply.tokens_out) == (5, 2)


def _other_run_id(receipt: dict[str, object]) -> None:
    receipt["run_id"] = _ELSEWHERE


def _other_correlation(receipt: dict[str, object]) -> None:
    receipt["correlation_id"] = _ELSEWHERE


def _no_run_id(receipt: dict[str, object]) -> None:
    del receipt["run_id"]


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize(
    "edit",
    [_other_run_id, _other_correlation, _no_run_id],
    ids=["run_id-differs", "correlation_id-differs", "run_id-missing"],
)
def test_a_receipt_that_does_not_name_the_envelopes_run_is_refused(
    tree: Path,
    tmp_path: Path,
    pinned: bool,
    edit: Callable[[dict[str, object]], None],
) -> None:
    fake = _FakeDelegate(
        tmp_path / "state", [_Turn(tokens=(500, 50))], receipt_edit=edit
    )
    ports = _pinned_ports(tmp_path, fake, pinned=pinned)
    if pinned:
        with pytest.raises(DelegatePinViolationError, match="receipt"):
            ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
        return
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.actions == ()
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)
    assert "receipt" in reply.invalid_reason


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize(
    "receipt_text",
    [None, "{not json", "[]", "null"],
    ids=["missing", "garbled", "list", "null"],
)
def test_a_missing_or_unreadable_receipt_is_never_continued_past(
    tree: Path, tmp_path: Path, pinned: bool, receipt_text: str | None
) -> None:
    turn = _Turn()
    run_dir = tmp_path / "state" / "runs" / turn.run_id
    run_dir.mkdir(parents=True)
    (run_dir / "result.txt").write_text(turn.answer)
    if receipt_text is not None:
        (run_dir / "receipt.json").write_text(receipt_text)
    fake = _FakeDelegate(tmp_path / "state", [turn], write_run=False)
    ports = _pinned_ports(tmp_path, fake, pinned=pinned)
    if pinned:
        with pytest.raises(DelegatePinViolationError, match="receipt"):
            ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
        return
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.actions == ()
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


@pytest.mark.parametrize(
    ("turn", "match"),
    [
        (_Turn(backend_id="other"), "backend 'other'"),
        (_Turn(host="other.example"), "host other.example"),
    ],
    ids=["wrong-backend", "wrong-host"],
)
def test_the_backend_and_host_pin_is_checked_on_the_json_receipt(
    tree: Path, tmp_path: Path, turn: _Turn, match: str
) -> None:
    fake = _FakeDelegate(tmp_path / "state", [turn])
    with pytest.raises(DelegatePinViolationError, match=match):
        _pinned_ports(tmp_path, fake).delegate(
            _request(tree), "P", RESPONSE_CONTRACT, 1
        )


def _refused(receipt: dict[str, object]) -> None:
    receipt.update(
        {
            "route_attributed": False,
            "terminal_class": "refused",
            "terminal_failure_cause": None,
            "terminal_recorded": False,
            "failure_reason": "the task class is not served here",
            "refusal": {"stage": "refused_before_dispatch"},
            "receipt": None,
        }
    )
    del receipt["backend_id"]


def test_a_refusal_with_an_envelope_is_one_failed_reply_and_is_not_retried(
    tree: Path, tmp_path: Path
) -> None:
    turn = _Turn(status="failed", exit_code=1, answer="")
    fake = _FakeDelegate(tmp_path / "state", [turn], edits={0: _refused})
    reply = _pinned_ports(tmp_path, fake, pinned=False).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert len(fake.argvs) == 1
    assert not reply.ok
    assert reply.run_id == turn.run_id
    assert "the task class is not served here" in reply.invalid_reason


@pytest.mark.parametrize("pinned", [False, True])
def test_a_refusal_with_no_envelope_and_no_artifacts_line_is_one_failed_reply(
    tree: Path, tmp_path: Path, pinned: bool
) -> None:
    turn = _Turn(status="failed", exit_code=1, answer="")
    fake = _FakeDelegate(
        tmp_path / "state",
        [turn],
        edits={0: _refused},
        stdout="",
        stderr="Error: the task class is not served here\n",
    )
    reply = _pinned_ports(tmp_path, fake, pinned=pinned).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert len(fake.argvs) == 1
    assert not reply.ok
    assert reply.run_id == ""
    assert reply.invalid_reason.startswith(
        "onex delegate exited 1: Error: the task class is not served here"
    )


def test_an_argument_error_names_its_run_by_the_artifacts_line_of_this_state_root(
    tree: Path, tmp_path: Path
) -> None:
    turn = _Turn(status="failed", exit_code=2, answer="")

    def stderr(t: _Turn, run_dir: Path) -> str:
        return (
            "delegate artifacts (REFUSED -- argument_parsing, nothing dispatched): "
            + " ".join(
                str(run_dir / n) for n in ("result.txt", "receipt.json", "run.json")
            )
            + "\nError: No such option: --bogus\n"
        )

    fake = _FakeDelegate(
        tmp_path / "state",
        [turn],
        edits={0: _refused},
        stdout="",
        stderr=stderr,
    )
    reply = _pinned_ports(tmp_path, fake, pinned=False).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert not reply.ok
    assert reply.run_id == turn.run_id
    assert "the task class is not served here" in reply.invalid_reason


@pytest.mark.parametrize("pinned", [False, True])
def test_an_artifacts_line_naming_another_state_root_is_not_this_run(
    tree: Path, tmp_path: Path, pinned: bool
) -> None:
    other_root = tmp_path / "somewhere-else"
    other = _Turn(answer=_answer("src/other.py"), tokens=(999, 99))
    other_dir = _write_run(other_root, other)
    # The same run, also on disk under this state root: where an id taken from the
    # other root's line would lead if the line's root were not checked.
    _write_run(tmp_path / "state", other)
    fake = _FakeDelegate(
        tmp_path / "state",
        [_Turn()],
        stdout="",
        stderr=_artifacts_line(other_dir) + "\n",
    )
    ports = _pinned_ports(tmp_path, fake, pinned=pinned)
    if pinned:
        with pytest.raises(DelegatePinViolationError, match="no verifiable run id"):
            ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
        return
    reply = ports.delegate(_request(tree), "P", RESPONSE_CONTRACT, 1)
    assert not reply.ok
    assert reply.actions == ()
    assert reply.run_id == ""
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


def test_the_artifacts_line_names_the_run_when_there_is_no_envelope(
    tree: Path, tmp_path: Path
) -> None:
    turn = _Turn(tokens=(8, 2))
    fake = _FakeDelegate(tmp_path / "state", [turn], stdout="")
    reply = _pinned_ports(tmp_path, fake).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )
    assert reply.ok, reply.invalid_reason
    assert reply.run_id == turn.run_id
    assert (reply.tokens_in, reply.tokens_out) == (8, 2)


def test_loop_receipt_turn_record_keeps_a_2000_char_traceback_whole(
    tree: Path, tmp_path: Path
) -> None:
    header = "Traceback (most recent call last):\n"
    error_line = (
        "psycopg2.errors.UndefinedTable: relation "
        '"delegate_skill_command_claims" does not exist\n'
    )
    frame = '  File "x.py", line 1, in f\n'
    traceback = (
        header
        + error_line
        + frame * ((2000 - len(header) - len(error_line)) // len(frame))
    )
    traceback += "x" * (2000 - len(traceback))
    assert len(traceback) == 2000
    assert traceback.startswith(header + error_line)
    assert not traceback[-1].isspace()

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        run_id = str(uuid.uuid4())
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "receipt.json").write_text("null")
        return subprocess.CompletedProcess(argv, 1, _envelope_line(run_id), traceback)

    request = _request(tree)
    result = HandlerDelegatedCodeEditOrchestrator(_ports(tmp_path, runner)).run(request)
    assert result.status == EnumCodeEditStatus.DELEGATE_FAILED
    loop_dir = tmp_path / "state" / "runs" / request.correlation_id
    receipt = json.loads((loop_dir / "loop_receipt.json").read_text())
    assert len(receipt["turns"]) == 2
    for turn in receipt["turns"]:
        assert traceback in turn["invalid_reason"]
        assert "UndefinedTable" in turn["invalid_reason"]
