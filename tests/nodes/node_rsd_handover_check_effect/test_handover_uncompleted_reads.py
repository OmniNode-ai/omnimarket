# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read or a run that did not complete is never READY, and a declared folder is run (OMN-28559).

Each case is one planted fault over a real git repository with a pushed branch.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    load_policy,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    FAILS,
    PASSES,
    REPO_ROOT,
    _check,
    _checks,
    _contract,
    _git,
    _policy,
    _repo,
    _Ticket,
    _write,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_delivers_differs import (
    JOB_LOGIN,
    PARENT_LOGIN,
    _approval,
    _claim,
    _run,
    _Stored,
)

pytestmark = pytest.mark.unit

CONTRACT = "contracts/OMN-1.yaml"
READY = EnumHandoverVerdict.READY
NOT_READY = EnumHandoverVerdict.NOT_READY
CANNOT = EnumHandoverVerdict.CANNOT_CHECK
SKIPS = "import pytest\n\n\n@pytest.mark.skip\ndef test_it():\n    assert True\n"


def _said(result: ModelRsdHandoverCheckResult) -> str:
    return " | ".join((result.line, result.why, *result.notes))


def _fake_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: str, body: str
) -> None:
    """A ``git`` first in PATH that runs ``body`` for one subcommand ("*" for every one)."""
    real = shutil.which("git")
    folder = tmp_path / "fake-bin"
    folder.mkdir()
    script = folder / "git"
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        f"wanted = {command!r}\n"
        "if wanted == '*' or wanted in args:\n"
        f"{''.join('    ' + line + chr(10) for line in body.splitlines())}"
        # The real git may itself be a wrapper that looks for the next git in PATH.
        f"os.environ['PATH'] = {os.environ['PATH']!r}\n"
        f"os.execv({real!r}, ['git', *args])\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


# --- the contract at the merge base -----------------------------------------------------


@pytest.mark.parametrize(
    "base_text", ["dod_evidence: [\n", "\udcff\udcfe"], ids=["yaml", "bytes"]
)
def test_handover_uncompleted_read_of_the_base_contract_is_not_a_new_contract(
    tmp_path: Path, base_text: str
) -> None:
    root = _repo(tmp_path, contract=_contract())
    _git(root, "switch", "-q", "dev")
    path = root / CONTRACT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base_text.encode("utf-8", "surrogateescape"))
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "broken base contract")
    _git(root, "push", "-q", "origin", "dev")
    _git(root, "switch", "-q", "change")
    _git(root, "merge", "-q", "-X", "ours", "-m", "bring dev", "dev")
    _write(root, CONTRACT, _contract())
    _git(root, "commit", "-qam", "keep ours", "--allow-empty")
    _git(root, "push", "-q", "origin", "change")

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert CONTRACT in result.why, result


def test_handover_uncompleted_read_of_a_contract_that_is_a_symlink(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, change_files={"contract.txt": _contract()})
    (root / "contracts").mkdir(exist_ok=True)
    (root / CONTRACT).symlink_to("../contract.txt")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "link")
    _git(root, "push", "-q", "origin", "change")

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert CONTRACT in result.why, result


def test_handover_uncompleted_read_no_second_read_by_the_evidence_binds_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []
    run = BoundedCommands.run

    def record(
        self: BoundedCommands, argv: list[str], label: str, **kwargs: Any
    ) -> tuple[int, str]:
        ran.append(" ".join(argv))
        return run(self, argv, label, **kwargs)

    monkeypatch.setattr(BoundedCommands, "run", record)
    result = _check(_repo(tmp_path, contract=_contract()))

    assert result.verdict is READY, result
    assert not [argv for argv in ran if "binds_check" in argv and "--root" in argv]
    assert not [argv for argv in ran if "show" in argv.split() and CONTRACT in argv]


def test_handover_uncompleted_read_a_git_diagnostic_is_never_read_as_a_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, contract=_contract())
    _fake_git(
        monkeypatch,
        tmp_path,
        "*",
        "sys.stderr.write('warning: a fixture notice\\n'); sys.stderr.flush()",
    )

    result = _check(root)

    assert result.verdict is READY, result


# --- the selection ------------------------------------------------------------------------


@pytest.mark.parametrize("code", [0, 1], ids=["a match beside it", "no match"])
def test_handover_uncompleted_read_in_git_grep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    root = _repo(tmp_path, contract=_contract())
    body = (
        "sys.stdout.write('tests/test_value.py\\n') if "
        f"{code} == 0 else None\n"
        "sys.stderr.write('error: tests/x.py: could not be read\\n')\n"
        f"sys.exit({code})"
    )
    _fake_git(monkeypatch, tmp_path, "grep", body)

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert "git grep" in result.why, result


def test_handover_uncompleted_read_of_a_folder_inside_a_readable_one(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract())
    hidden = root / "tests/gates/.pytest_cache"
    hidden.mkdir()
    hidden.chmod(0)
    try:
        result = _check(root)
    finally:
        hidden.chmod(0o755)

    assert result.verdict is CANNOT, result
    assert ".pytest_cache" in result.why, result


def test_handover_uncompleted_read_of_the_selector_map_keeps_a_red(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        selected_test=FAILS,
        change_files={"scripts/ci/test_selection_adjacency.yaml": "a: [\n"},
    )

    result = _check(root)

    assert result.verdict is NOT_READY, result
    assert "test_selection_adjacency.yaml" in _said(result), result


# --- the repository -----------------------------------------------------------------------


@pytest.mark.parametrize("url", ["/srv/unknown-thing.git", ""], ids=["unknown", "none"])
def test_handover_uncompleted_read_of_a_repository_with_no_entry(
    tmp_path: Path, url: str
) -> None:
    root = _repo(tmp_path, contract=_contract())
    if url:
        _git(root, "remote", "set-url", "origin", url)
    else:
        _git(root, "remote", "rename", "origin", "elsewhere")

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert ("unknown-thing" if url else "origin") in result.why, result


def test_handover_uncompleted_read_leaves_a_red_of_an_unknown_repository(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract(), selected_test=FAILS)
    _git(root, "remote", "set-url", "origin", "/srv/unknown-thing.git")

    result = _check(root)

    assert result.verdict is NOT_READY, result
    assert "unknown-thing" in _said(result), result


# --- the pass record ------------------------------------------------------------------------


def _record(root: Path) -> Path:
    return root / ".git/rsd-handover-passed.json"


def test_handover_uncompleted_read_a_record_not_written_keeps_the_red(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract(), selected_test=FAILS)
    _record(root).mkdir()

    result = _check(root)

    assert result.verdict is NOT_READY, result
    assert "pass record not written" in _said(result), result


def test_handover_uncompleted_read_a_broken_record_takes_nothing_over(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract())
    _record(root).write_text("{", encoding="utf-8")

    result = _check(root)

    assert result.verdict is READY, result
    assert "pass record not read" in _said(result), result


def test_handover_uncompleted_read_a_pass_is_only_for_the_same_selectors(
    tmp_path: Path,
) -> None:
    base = {
        "tests/deep/test_two.py": PASSES + "\n\ndef test_other():\n    assert True\n"
    }
    root = _repo(tmp_path, contract=_contract(), base_files=base)
    one = "tests/deep/test_two.py::test_it"
    other = "tests/deep/test_two.py::test_other"

    def declared_ran(*tests: str) -> bool:
        result = _check(root, policy=_policy(_checks(tests=list(tests))))
        assert result.verdict is READY, result
        return any(
            n.startswith("declared tests (") and "red in" in n for n in result.notes
        )

    assert declared_ran(one)
    assert not declared_ran(one), "the same selectors are taken over"
    assert declared_ran(other), "as many selectors, other ones"
    assert declared_ran(one, other)
    assert declared_ran(other, one), "another order"


def test_handover_uncompleted_read_other_pytest_arguments_are_another_run(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract())
    for args, ran in ((["--no-cov"], True), (["--no-cov"], False), (["-q"], True)):
        result = _check(root, policy=_policy(_checks(pytest_args=args)))
        assert result.verdict is READY, result
        assert any("changed tests (" in n for n in result.notes) is ran, result


# --- hooks and commands -----------------------------------------------------------------------


def test_handover_uncompleted_read_a_required_hook_gone_is_not_a_pass(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={".pre-commit-config.yaml": "repos: []\n"},
    )
    policy = _policy(_checks(hooks=["gone-hook"]))

    for _ in range(2):
        result = _check(root, policy=policy)
        assert result.verdict is CANNOT, result
        assert "gone-hook" in result.why, result


SCAN = """
repos:
  - repo: local
    hooks:
      - id: no-bad-word
        name: no bad word
        entry: {python} -c "import pathlib,sys; bad=[str(p) for p in sorted(pathlib.Path('notes').glob('*.txt')) if 'forbidden' in p.read_text()]; print(*bad, sep=chr(10)); sys.exit(bool(bad))"
        language: system
        pass_filenames: false
        always_run: true
        stages: [manual]
""".replace("{python}", sys.executable)


@pytest.mark.parametrize(("adds", "verdict"), [(True, NOT_READY), (False, READY)])
def test_handover_uncompleted_read_a_required_commit_stage_hook_is_run(
    tmp_path: Path, adds: bool, verdict: EnumHandoverVerdict
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            ".pre-commit-config.yaml": SCAN.replace("[manual]", "[pre-commit]"),
            "notes/old.txt": "fine\n",
        },
        change_files={"notes/new.txt": "forbidden\n" if adds else "fine\n"},
    )

    result = _check(root, policy=_policy(_checks(hooks=["no-bad-word"])))

    assert result.verdict is verdict, result


@pytest.mark.parametrize(("adds", "verdict"), [(True, NOT_READY), (False, READY)])
def test_handover_uncompleted_read_the_base_hook_excuses_only_its_own_findings(
    tmp_path: Path, adds: bool, verdict: EnumHandoverVerdict
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={".pre-commit-config.yaml": SCAN, "notes/old.txt": "forbidden\n"},
        change_files={"notes/new.txt": "forbidden\n" if adds else "fine\n"},
    )

    result = _check(root, policy=_policy(_checks(hooks=["no-bad-word"])))

    assert result.verdict is verdict, result


def _finding_command(body: str) -> dict[str, list[str]]:
    return {"scan": ["{python}", "-c", body]}


LINES = (
    "import pathlib,sys\n"
    "bad=[str(p)+':'+str(i)+': forbidden' for p in sorted(pathlib.Path('notes').glob('*.txt'))"
    " for i,l in enumerate(p.read_text().splitlines(),1) if 'forbidden' in l]\n"
    "print(*bad, sep=chr(10)); print('files', len(bad)); sys.exit(bool(bad))\n"
)


@pytest.mark.parametrize(
    ("change", "verdict"),
    [
        ({"notes/new.txt": "forbidden\n"}, NOT_READY),
        ({"notes/old.txt": "a first line\nforbidden\n"}, READY),
    ],
    ids=["other findings", "the same finding on another line"],
)
def test_handover_uncompleted_read_the_base_command_excuses_only_its_own_findings(
    tmp_path: Path, change: dict[str, str], verdict: EnumHandoverVerdict
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={"notes/old.txt": "forbidden\n"},
        change_files=change,
    )

    result = _check(root, policy=_policy(_checks(commands=_finding_command(LINES))))

    assert result.verdict is verdict, result


@pytest.mark.parametrize(
    "at_base", ["sys.exit(2)", "raise RuntimeError('boom')"], ids=["usage", "crash"]
)
def test_handover_uncompleted_read_a_base_command_that_did_not_complete(
    tmp_path: Path, at_base: str
) -> None:
    body = (
        "import pathlib,sys\n"
        "if pathlib.Path('head.txt').exists(): sys.exit('a finding')\n"
        f"{at_base}\n"
    )
    root = _repo(tmp_path, contract=_contract(), change_files={"head.txt": "x\n"})

    result = _check(root, policy=_policy(_checks(commands=_finding_command(body))))

    assert result.verdict is CANNOT, result
    assert "scan" in result.why, result


# --- tests ------------------------------------------------------------------------------------


def test_handover_uncompleted_read_every_test_skipped_is_not_a_pass(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract(), selected_test=SKIPS)

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert "changed tests" in result.why, result


def test_handover_uncompleted_read_another_assertion_of_a_red_test_is_new(
    tmp_path: Path,
) -> None:
    two = "def test_it():\n    assert open('value.txt').read() != '2\\n', 'new fault'\n    assert False, 'old'\n"
    old = "def test_it():\n    assert False, 'old'\n"
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={"tests/gates/test_gate.py": old},
        change_files={"tests/gates/test_gate.py": two},
    )

    result = _check(root)

    assert result.verdict is NOT_READY, result
    assert result.item == "tests/gates/test_gate.py::test_it", result


def test_handover_uncompleted_read_a_passing_test_that_now_asserts_false(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        change_files={"tests/test_value.py": FAILS},
    )

    result = _check(root)

    assert result.verdict is NOT_READY, result


def _editable_python(root: Path) -> None:
    """A job interpreter that, like an editable install, also imports the head's package."""
    python = root / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(
        "#!/bin/sh\n"
        f'exec env PYTHONPATH="${{PYTHONPATH:+$PYTHONPATH:}}{root}/src" '
        f'{sys.executable} "$@"\n',
        encoding="utf-8",
    )
    python.chmod(0o755)


def test_handover_uncompleted_read_base_tests_do_not_import_the_head(
    tmp_path: Path,
) -> None:
    probe = "from fixturepkg import VALUE\n\n\ndef test_it():\n    assert VALUE == 1\n"
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            "src/fixturepkg/__init__.py": "VALUE = 1\n",
            "tests/gates/test_gate.py": probe,
            ".gitignore": "__pycache__/\n.pytest_cache/\n.onex_state/\n.venv\n",
        },
        change_files={"src/fixturepkg/__init__.py": "VALUE = 2\n"},
    )
    _editable_python(root)

    result = _check(root)

    assert result.verdict is NOT_READY, result
    assert result.item == "tests/gates/test_gate.py::test_it", result


def test_handover_uncompleted_read_a_base_run_that_ends_otherwise_excuses_nothing(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={"tests/gates/conftest.py": "raise RuntimeError('broken')\n"},
        change_files={"tests/gates/test_gate.py": FAILS},
    )
    (root / "tests/gates/conftest.py").unlink()
    _git(root, "commit", "-qam", "drop conftest")
    _git(root, "push", "-q", "origin", "change")

    for _ in range(2):
        result = _check(root)
        assert result.verdict is CANNOT, result
        assert "test_gate.py::test_it" in result.why, result


def test_handover_uncompleted_read_a_red_beside_an_unrelated_collection_error(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={"tests/gates/test_broken.py": "import no_such_module_here\n"},
        change_files={"tests/gates/test_gate.py": FAILS},
    )

    result = _check(root)

    assert result.verdict is NOT_READY, result
    assert result.item == "tests/gates/test_gate.py::test_it", result
    assert "test_broken.py" in _said(result), result


def test_handover_uncompleted_read_beside_the_push_instruction(tmp_path: Path) -> None:
    root = _repo(tmp_path, contract=_contract(), push=False)

    result = _check(root, ticket=_Ticket(reason="the bus is away"))

    assert "push it first" in result.why, result
    assert "the bus is away" in result.why, result


# --- declared folders -----------------------------------------------------------------------


def _declared(
    tmp_path: Path, files: dict[str, str], *entries: str, **checks: object
) -> ModelRsdHandoverCheckResult:
    root = _repo(tmp_path, contract=_contract(), base_files=files)
    return _check(root, policy=_policy(_checks(tests=list(entries), **checks)))


def _new_red(tmp_path: Path, path: str, *entries: str) -> ModelRsdHandoverCheckResult:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={path: PASSES},
        change_files={path: FAILS.replace("False", "0, 'x'")},
    )
    return _check(root, policy=_policy(_checks(tests=list(entries))))


def test_handover_declared_folder_runs_its_files(tmp_path: Path) -> None:
    result = _declared(tmp_path, {"tests/deep/test_a.py": PASSES}, "tests/deep")

    assert result.verdict is READY, result
    assert any("tests/deep (1)" in note for note in result.notes), result


def test_handover_declared_folder_with_a_nested_slow_red(tmp_path: Path) -> None:
    path = "tests/deep/more/test_slow.py"
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={"config/test_file_durations.json": json.dumps({path: 500})},
        change_files={path: FAILS},
    )

    result = _check(root, policy=_policy(_checks(tests=["tests/deep"])))

    assert result.verdict is NOT_READY, result
    assert result.item == f"{path}::test_it", result


def test_handover_declared_folder_names_only_the_new_red_of_a_suite(
    tmp_path: Path,
) -> None:
    two = PASSES + "\n\ndef test_old():\n    assert False\n"
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={"tests/deep/test_a.py": two},
        change_files={"tests/deep/test_a.py": two.replace("assert True", "assert 0")},
    )

    result = _check(root, policy=_policy(_checks(tests=["tests/deep"])))

    assert result.verdict is NOT_READY, result
    assert "red: tests/deep/test_a.py::test_it" in result.notes, result
    assert "red: tests/deep/test_a.py::test_old" not in result.notes, result


@pytest.mark.parametrize(
    ("files", "entries", "args"),
    [
        ({"tests/deep/test_a.py": PASSES}, ("tests/deep", "tests/absent"), []),
        ({"tests/deep/readme.txt": "x\n"}, ("tests/deep",), []),
        ({}, ("tests/deep/test_absent.py",), []),
        ({"tests/deep/test_a.py": SKIPS}, ("tests/deep",), []),
        (
            {
                "tests/deep/test_a.py": "import pytest\n\n\n@pytest.mark.kafka\n"
                "def test_it():\n    assert True\n",
                "tests/other/test_b.py": PASSES,
            },
            ("tests/deep", "tests/other"),
            ["-m", "not kafka"],
        ),
    ],
    ids=[
        "a missing one",
        "an empty one",
        "a missing file",
        "all skipped",
        "deselected",
    ],
)
def test_handover_declared_folder_that_ran_nothing_is_not_a_pass(
    tmp_path: Path,
    files: dict[str, str],
    entries: tuple[str, ...],
    args: list[str],
) -> None:
    result = _declared(tmp_path, files, *entries, pytest_args=args)

    assert result.verdict is CANNOT, result
    assert entries[-1 if "tests/absent" in entries else 0] in result.why, result


def test_handover_declared_folder_keeps_an_explicit_case(tmp_path: Path) -> None:
    result = _new_red(tmp_path, "tests/deep/test_a.py", "tests/deep/test_a.py::test_it")

    assert result.verdict is NOT_READY, result


def test_handover_declared_folder_says_what_is_left_out_as_not_run(
    tmp_path: Path,
) -> None:
    result = _declared(
        tmp_path,
        {"tests/deep/test_a.py": PASSES},
        "tests/deep",
        not_run=["tests/wide: measured over the limit"],
    )

    assert result.verdict is READY, result
    assert "not run: tests/wide: measured over the limit" in result.notes, result


@pytest.mark.parametrize(
    ("head", "base", "new"),
    [
        ("a.py:3: bad\n", "a.py:9: bad\n", ()),
        ("a.py:3: bad\na.py:4: bad\n", "a.py:3: bad\n", ("a.py:4: bad",)),
        ("handler_v2.py: bad\n", "handler_v3.py: bad\n", ("handler_v2.py: bad",)),
        ("/t/head/a.py: bad in 0.51s\n", "/t/base/a.py: bad in 1.2s\n", ()),
    ],
    ids=[
        "a moved line",
        "a second of a kind",
        "a digit inside a name",
        "tree and time",
    ],
)
def test_handover_uncompleted_read_which_findings_are_new(
    head: str, base: str, new: tuple[str, ...]
) -> None:
    # Imported here so that the other cases still run, and fail, on the earlier code.
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        new_findings,
    )

    assert new_findings(head, base, ("/t/head", "/t/base")) == new


def test_handover_uncompleted_read_an_older_pass_record_is_not_used(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract())
    assert _check(root).verdict is READY
    record = json.loads(_record(root).read_text(encoding="utf-8"))
    key = record["key"].partition(" ")[2]
    names = [json.loads(entry)[0] for entry in record["passed"]]
    _record(root).write_text(
        json.dumps({"key": key, "passed": names}), encoding="utf-8"
    )

    result = _check(root)

    assert result.verdict is READY, result
    assert not any("passed before" in note for note in result.notes), result


def test_handover_declared_folder_entry_of_the_contract() -> None:
    entry = load_policy().repositories["omnimarket"]

    assert all((REPO_ROOT / test.split("::")[0]).is_file() for test in entry.tests)
    assert len(entry.tests) > 1, "the timed tests of the folder run for every change"
    assert entry.not_run, "what is left of the folder is said as not run"


SETTINGS_RECORD_TEST = (
    "tests/nodes/node_overlay_setting_set_effect/test_unsettable_record_omn28283.py"
)


def test_handover_declared_folder_entry_runs_the_settings_record_test(
    tmp_path: Path,
) -> None:
    """A red of the repository's settings records is found before the hand-over."""
    entry = load_policy().repositories["omnimarket"]
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={SETTINGS_RECORD_TEST: PASSES},
        change_files={SETTINGS_RECORD_TEST: FAILS},
    )
    listed = [test for test in entry.tests if test == SETTINGS_RECORD_TEST]

    result = _check(root, policy=_policy(_checks(tests=listed)))

    assert result.verdict is NOT_READY, result
    assert result.item == f"{SETTINGS_RECORD_TEST}::test_it", result


def test_handover_declared_folder_entry_of_the_deployment_repository() -> None:
    entry = load_policy().repositories["omnibase_infra"]

    assert entry.tests, "what was measured to end inside the time limit is named"
    assert entry.not_run, "what is left of the folder is said as not run"


# --- the same red on both trees --------------------------------------------------------------


GATE = "tests/gates/test_gate.py"
RED_BY_RUN = {
    "a uuid": "import uuid\n\n\ndef test_it():\n    assert False, f'run {uuid.uuid4()}'\n",
    "a mock id": "from unittest.mock import MagicMock\n\n\ndef test_it():\n"
    "    assert MagicMock() == 1\n",
    "a clock": "import time\n\n\ndef test_it():\n    assert time.monotonic() < 0\n",
    "a temporary path": "import tempfile\n\n\ndef test_it():\n"
    "    assert False, tempfile.mkdtemp()\n",
    "a length": "import uuid\n\n\ndef test_it():\n"
    "    assert False, 'x ' * (uuid.uuid4().int % 5000)\n",
}


def _both_red(tmp_path: Path, base: str, head: str) -> ModelRsdHandoverCheckResult:
    """A test that is red on the merge base and on the head."""
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={GATE: base},
        change_files={GATE: head},
    )
    return _check(root)


@pytest.mark.parametrize("body", list(RED_BY_RUN.values()), ids=list(RED_BY_RUN))
def test_handover_uncompleted_read_a_red_that_differs_by_run_is_the_same_red(
    tmp_path: Path, body: str
) -> None:
    result = _both_red(tmp_path, body, body + "\n# touched\n")

    assert result.verdict is READY, result
    assert f"{GATE}::test_it: red on the base too" in _said(result), result


RUN_ID = "import uuid\n\n\ndef test_it():\n"


@pytest.mark.parametrize(
    ("base", "head"),
    [
        (
            RUN_ID + "    raise ValueError(uuid.uuid4())\n",
            RUN_ID + "    raise KeyError(uuid.uuid4())\n",
        ),
        (
            RUN_ID + "    assert False, f'{uuid.uuid4()}'\n",
            RUN_ID + "    assert 0 > 1, f'{uuid.uuid4()}'\n",
        ),
        (
            RUN_ID + "    got = 1\n    assert got == 0, f'{uuid.uuid4()}'\n",
            RUN_ID + "    got = 2\n    assert got == 0, f'{uuid.uuid4()}'\n",
        ),
        (
            RUN_ID + "    raise ValueError('x ' * (uuid.uuid4().int % 5000))\n",
            RUN_ID + "    raise TypeError('x ' * (uuid.uuid4().int % 5000))\n",
        ),
    ],
    ids=[
        "another type on one line",
        "another assertion",
        "another value",
        "another type of a text whose length changes",
    ],
)
def test_handover_uncompleted_read_another_red_of_a_test_that_differs_by_run(
    tmp_path: Path, base: str, head: str
) -> None:
    result = _both_red(tmp_path, base, head)

    assert result.verdict is NOT_READY, result
    assert result.item == f"{GATE}::test_it", result


# --- an interrupted run ------------------------------------------------------------------------


def _exits(code: str, before: str = "") -> str:
    return (
        f"import pytest\n\n\n{before}def test_stops():\n"
        f"    pytest.exit('stop here'{code})\n\n\n"
        "def test_never_runs():\n    assert False\n"
    )


@pytest.mark.parametrize(
    "code",
    ["", ", returncode=0", ", returncode=1"],
    ids=["interrupted", "a clean exit", "a failing exit"],
)
def test_handover_uncompleted_read_of_a_run_that_stopped_early(
    tmp_path: Path, code: str
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        change_files={GATE: "def test_it():\n    assert True\n\n\n" + _exits(code)},
    )

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert "tests of every change" in result.why, result


@pytest.mark.parametrize(
    "code",
    ["", ", returncode=1"],
    ids=["interrupted", "a failing exit"],
)
def test_handover_uncompleted_read_a_red_of_the_base_hides_no_unrun_test(
    tmp_path: Path, code: str
) -> None:
    old = "def test_old():\n    assert False\n\n\n"
    broken = "def test_broken():\n    assert open('value.txt').read() == '1\\n'\n"
    stops = f"def test_stops():\n    pytest.exit('stop here'{code})\n\n\n"
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={GATE: old + "def test_stops():\n    pass\n\n\n" + broken},
        change_files={GATE: "import pytest\n\n\n" + old + stops + broken},
    )

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert "tests of every change" in result.why, result


@pytest.mark.parametrize(
    "code", ["", ", returncode=1"], ids=["interrupted", "a failing exit"]
)
def test_handover_uncompleted_read_a_red_beside_a_run_that_stopped_early(
    tmp_path: Path, code: str
) -> None:
    red = "def test_red():\n    assert False\n\n\n"
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={GATE: PASSES},
        change_files={GATE: _exits(code, red)},
    )

    result = _check(root)

    assert result.verdict is NOT_READY, result
    assert result.item == f"{GATE}::test_red", result
    assert "not completed: tests of every change" in _said(result), result


def test_handover_uncompleted_read_a_base_run_that_stopped_early_excuses_nothing(
    tmp_path: Path,
) -> None:
    red = "def test_red():\n    assert False\n"
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={GATE: _exits(", returncode=1") + "\n\n" + red},
        change_files={GATE: red},
    )

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert "test_red" in result.why, result


# --- a declared file that ran nothing beside one that did ------------------------------------


def test_handover_declared_folder_a_skipped_file_beside_a_passing_one_is_named(
    tmp_path: Path,
) -> None:
    result = _declared(
        tmp_path,
        {"tests/deep/test_a.py": PASSES, "tests/deep/test_b.py": SKIPS},
        "tests/deep/test_a.py",
        "tests/deep/test_b.py",
    )

    assert result.verdict is CANNOT, result
    assert "ran no test of tests/deep/test_b.py" in result.why, result


# --- the list the job was given -------------------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "name"),
    [
        (_Stored([], fail="no answer"), "approvals not read (TimeoutError)"),
        (
            _Stored([_claim("AC2", stored=True, lane="job-beta")], truncated=True),
            "cut off",
        ),
        (
            _Stored(
                [_claim("AC1", stored=True), _approval("AC2", login=PARENT_LOGIN)],
                login="",
            ),
            "broker login",
        ),
    ],
    ids=["timed out", "cut off before the claim", "no login"],
)
def test_handover_uncompleted_read_of_the_given_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: _Stored, name: str
) -> None:
    result = _run(tmp_path, monkeypatch, stored)

    assert result.verdict is CANNOT, result
    assert "authorised list not read" in result.why, result
    assert name in result.why, result
    assert stored.login in ("", JOB_LOGIN)


def test_handover_uncompleted_read_of_the_given_list_keeps_a_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, contract=_contract(), selected_test=FAILS)
    monkeypatch.setenv("ONEX_LANE", "job-alpha")
    monkeypatch.setattr(
        handler_module, "read_job_rows", _Stored([], fail="no answer"), raising=False
    )

    result = _check(root)

    assert result.verdict is NOT_READY, result
    assert result.item == "tests/test_selected.py::test_it", result
    assert "not completed: authorised list not read" in _said(result), result


# --- a second run that did not complete --------------------------------------------------------

# Red on both trees with a text that changes by the run, so each tree is run a second time. The
# file's runs are counted across both trees: the head, the base, the head again, the base again.
TWICE = """import pathlib
import time
import uuid


def test_old():
    runs = pathlib.Path({counter!r})
    number = int(runs.read_text()) + 1 if runs.exists() else 1
    runs.write_text(str(number))
    if number == {nth}:
        {then}
    assert False, f"run {{uuid.uuid4()}}"
"""
NEW_RED = """

def test_new():
    assert open("value.txt").read() == "1\\n"
"""
SECOND_RUNS = {"the head's second run": 3, "the base's second run": 4}


def _second_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    ends: str,
    nth: int,
    new_red: bool,
) -> ModelRsdHandoverCheckResult:
    """One check whose ``nth`` run of the file passes the time limit, or raises."""
    counter = str(tmp_path / "runs")
    sleeps = ends == "limit"
    body = TWICE.format(
        counter=counter,
        nth=nth if sleeps else 0,
        then="time.sleep(600)",
    ) + (NEW_RED if new_red else "")
    root = _repo(tmp_path, contract=_contract(), base_files={GATE: body})
    if not sleeps:
        run = handler_module.ChangeRuns._pytest
        seen: list[str] = []

        def raises(parts: Any, tests: list[str], tree: Path, env: Any) -> Any:
            if GATE in tests:
                seen.append(str(tree))
                if len(seen) == nth:
                    raise RuntimeError("the fixture run raised")
            return run(parts, tests, tree, env)

        monkeypatch.setattr(handler_module.ChangeRuns, "_pytest", staticmethod(raises))
    return _check(root, policy=_policy(time_limit_s=20.0) if sleeps else None)


@pytest.mark.parametrize("nth", list(SECOND_RUNS.values()), ids=list(SECOND_RUNS))
@pytest.mark.parametrize(
    ("ends", "said"),
    [("limit", "time limit passed"), ("raises", "the fixture run raised")],
    ids=["limit passed", "an exception"],
)
def test_handover_uncompleted_read_a_second_run_keeps_a_confirmed_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ends: str, said: str, nth: int
) -> None:
    result = _second_run(tmp_path, monkeypatch, ends=ends, nth=nth, new_red=True)

    assert result.verdict is NOT_READY, result
    assert result.item == f"{GATE}::test_new", result
    assert f"red: {GATE}::test_old" not in result.notes, result
    assert any(
        note.startswith("not completed: tests of every change")
        and f"{GATE}::test_old: " in note
        and said in note
        for note in result.notes
    ), result


@pytest.mark.parametrize("nth", list(SECOND_RUNS.values()), ids=list(SECOND_RUNS))
def test_handover_uncompleted_read_a_second_run_with_no_confirmed_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nth: int
) -> None:
    result = _second_run(tmp_path, monkeypatch, ends="raises", nth=nth, new_red=False)

    assert result.verdict is CANNOT, result
    assert f"{GATE}::test_old: " in result.why, result
    assert "the fixture run raised" in result.why, result


# --- what a later run of the same tree, and an unread value, may not become ------------------


def test_handover_uncompleted_read_a_part_with_a_red_is_not_remembered(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract(), selected_test=FAILS)

    first = _check(root)
    second = _check(root)

    assert first.verdict is NOT_READY, first
    assert second.verdict is NOT_READY, second
    assert second.item == first.item, second


# Passes on the given run of the file and is red, with a new text, on every other one.
PASSES_ON = """import pathlib
import uuid


def test_it():
    runs = pathlib.Path({counter!r})
    number = int(runs.read_text()) + 1 if runs.exists() else 1
    runs.write_text(str(number))
    if number != {nth}:
        assert False, f"run {{uuid.uuid4()}}"
"""


@pytest.mark.parametrize("nth", list(SECOND_RUNS.values()), ids=list(SECOND_RUNS))
def test_handover_uncompleted_read_a_failure_not_read_twice_is_not_the_same_red(
    tmp_path: Path, nth: int
) -> None:
    body = PASSES_ON.format(counter=str(tmp_path / "runs"), nth=nth)
    root = _repo(tmp_path, contract=_contract(), base_files={GATE: body})

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert "its failure text was not read a second time" in result.why, result


def test_handover_uncompleted_read_of_the_recorded_durations(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={"config/test_file_durations.json": "{"},
    )

    result = _check(root)

    assert result.verdict is CANNOT, result
    assert "test_file_durations.json was not read" in result.why, result


def test_handover_uncompleted_read_of_a_comparison_that_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def raises(document: object) -> object:
        raise RuntimeError("the fixture comparison raised")

    monkeypatch.setattr(handler_module, "_delivered_by_claims", raises)
    stored = _Stored([_claim("AC1", stored=True)])

    result = _run(tmp_path, monkeypatch, stored)

    assert result.verdict is CANNOT, result
    assert "the comparison raised RuntimeError" in result.why, result


def test_handover_uncompleted_read_a_base_hook_that_did_not_complete(
    tmp_path: Path,
) -> None:
    # On the merge base, which lacks the new note, the hook's process kills pre-commit.
    killed = SCAN.replace(
        "import pathlib,sys; ",
        "import os,pathlib,sys; "
        "pathlib.Path('notes/new.txt').exists() or os.kill(os.getppid(), 9); ",
    )
    assert killed != SCAN
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={".pre-commit-config.yaml": killed, "notes/old.txt": "fine\n"},
        change_files={"notes/new.txt": "forbidden\n"},
    )

    result = _check(root, policy=_policy(_checks(hooks=["no-bad-word"])))

    assert result.verdict is CANNOT, result
    assert "the run on the merge base did not complete" in result.why, result
