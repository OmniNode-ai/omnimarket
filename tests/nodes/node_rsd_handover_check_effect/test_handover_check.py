# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The RSD hand-over check over a real git repository with a pushed branch (OMN-28204)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import JsonValue

from omnimarket.handlers.rsd_version import contract_default_settings
from omnimarket.nodes.node_dod_verify.models.model_ticket_criteria_read import (
    ModelTicketCriteriaRead,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_rsd_handover_check_effect import (
    runtime_rsd_handover_check as runtime,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    HandlerRsdHandoverCheck,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckPolicy,
    ModelRsdHandoverCheckRequest,
    ModelRsdHandoverCheckResult,
    ModelRsdRepositoryChecks,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    build_request,
    load_policy,
    resolve_policy,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.change_parts import (
    PytestRun,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE = REPO_ROOT / "tests/fixtures/rsd_handover_check/unbound_delivered_label.yaml"
PYTEST = f"{sys.executable} -m pytest"

# The selector's own map of a repository: one test for every change, one a changed path triggers.
ADJACENCY = """
always_selected_paths:
  - tests/gates/
path_triggered_selected_paths:
  - changed_globs: ["value.txt"]
    selected_paths: ["tests/test_triggered.py"]
  - changed_globs: ["other/*"]
    selected_paths: ["tests/test_not_triggered.py"]
"""
PASSES = "def test_it():\n    assert True\n"
FAILS = "def test_it():\n    assert False\n"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _contract(*, delivers: str = '["AC1"]') -> str:
    text = FIXTURE.read_text(encoding="utf-8").replace("@PYTEST@", PYTEST)
    one_criterion = text.replace(
        '      - id: "AC2"\n        statement: "AC2: the second behaviour"\n', ""
    )
    assert one_criterion != text
    return one_criterion.replace('["AC1", "AC2"]', delivers)


def _repo(
    tmp_path: Path,
    *,
    contract: str | None = None,
    selected_test: str = PASSES,
    base_files: dict[str, str] | None = None,
    change_files: dict[str, str] | None = None,
    push: bool = True,
) -> Path:
    remote = tmp_path / "omnimarket.git"
    subprocess.run(
        ["git", "init", "--bare", "-q", str(remote)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    root = tmp_path / "job"
    subprocess.run(
        ["git", "init", "-q", "-b", "dev", str(root)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    _git(root, "config", "user.email", "fixture@example.invalid")
    _git(root, "config", "user.name", "fixture")
    _git(root, "remote", "add", "origin", str(remote))
    _write(root, ".gitignore", "__pycache__/\n.pytest_cache/\n.onex_state/\n")
    _write(root, "value.txt", "1\n")
    _write(root, "tests/test_value.py", PASSES)
    _write(root, "scripts/ci/test_selection_adjacency.yaml", ADJACENCY)
    _write(root, "tests/gates/test_gate.py", PASSES)
    _write(root, "tests/test_triggered.py", PASSES)
    _write(root, "tests/test_not_triggered.py", FAILS)
    for rel, text in (base_files or {}).items():
        _write(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    _git(root, "push", "-q", "origin", "dev")
    _git(root, "switch", "-qc", "change")
    _write(root, "value.txt", "2\n")
    _write(root, "tests/test_selected.py", selected_test)
    if contract is not None:
        _write(root, "contracts/OMN-1.yaml", contract)
    for rel, text in (change_files or {}).items():
        _write(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    if push:
        _git(root, "push", "-qu", "origin", "change")
    return root


class _Store:
    """The settings store's read side: one record, none, or an unreachable store."""

    def __init__(
        self, document: dict[str, JsonValue] | None = None, *, broken: bool = False
    ) -> None:
        self._document = document
        self._broken = broken

    async def read_current(self, overlay_id: str) -> dict[str, JsonValue] | None:
        if self._broken:
            raise ConnectionError("fixture store unreachable")
        return None if self._document is None else {"document": self._document}


class _Ticket:
    """The live ticket's read side: the given criteria, or the reason it is unreadable."""

    def __init__(self, *criteria: str, reason: str = "") -> None:
        self._criteria = criteria or ("AC1: the file holds the value",)
        self._reason = reason
        self.reads: list[str] = []

    def read(self, ticket_id: str) -> ModelTicketCriteriaRead:
        self.reads.append(ticket_id)
        if self._reason:
            return ModelTicketCriteriaRead(
                ticket_id=ticket_id, unavailable_reason=self._reason
            )
        lines = "".join(f"- [ ] {text}\n" for text in self._criteria)
        return ModelTicketCriteriaRead(
            ticket_id=ticket_id, description=f"## Acceptance criteria\n\n{lines}"
        )


def _checks(**update: object) -> ModelRsdRepositoryChecks:
    """No hook and no command: the fixture repository has neither, unless a test adds one."""
    return ModelRsdRepositoryChecks.model_validate(update)


def _policy(
    checks: ModelRsdRepositoryChecks | None = None, **update: object
) -> ModelRsdHandoverCheckPolicy:
    update["repositories"] = {"omnimarket": checks or _checks()}
    return load_policy().model_copy(update=update)


def _check(
    root: Path,
    *,
    policy: ModelRsdHandoverCheckPolicy | None = None,
    ticket: _Ticket | None = None,
) -> ModelRsdHandoverCheckResult:
    request = build_request(
        "OMN-1", str(root), "origin/dev", policy or _policy(), _Store()
    )
    reader = ticket or _Ticket()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(handler_module, "BusTicketReader", lambda **_: reader)
        return HandlerRsdHandoverCheck().handle(request)


def _ran(result: ModelRsdHandoverCheckResult) -> str:
    return "\n".join(result.notes)


def test_selects_the_always_run_triggered_and_changed_tests(tmp_path: Path) -> None:
    result = _check(_repo(tmp_path, contract=_contract()))

    assert result.line == "RSD-HANDOVER READY owed=0", result
    ran = _ran(result)
    assert "tests of every change, 1 (1): 0 red" in ran
    assert "tests of every change, 2 (1): 0 red" in ran
    assert "changed tests (1): 0 red" in ran
    # tests/test_not_triggered.py is red and belongs to another path, so it did not run.


def test_selects_the_tests_that_name_a_changed_file(tmp_path: Path) -> None:
    named = 'NAMES = "value.txt"\n\n\ndef test_named():\n    assert False\n'
    base = 'NAMES = "value.txt"\n\n\ndef test_named():\n    assert open("value.txt").read() == "1\\n"\n'
    assert named != base
    root = _repo(
        tmp_path, contract=_contract(), base_files={"tests/deep/test_named.py": base}
    )
    result = _check(root)

    assert result.line == (
        "RSD-HANDOVER NOT-READY item=tests/deep/test_named.py::test_named owed=0"
    ), result


def test_selects_and_names_a_failing_changed_test(tmp_path: Path) -> None:
    root = _repo(tmp_path, contract=_contract(), selected_test=FAILS)
    result = _check(root)

    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    assert (
        result.line
        == "RSD-HANDOVER NOT-READY item=tests/test_selected.py::test_it owed=0"
    )
    assert "assert False" in result.tail


@pytest.mark.parametrize("state", ["dirty", "unpushed"])
def test_selects_nothing_in_a_dirty_or_unpushed_worktree(
    tmp_path: Path, state: str
) -> None:
    root = _repo(tmp_path, contract=_contract(), push=state != "unpushed")
    if state == "dirty":
        _write(root, "value.txt", "3\n")
    result = _check(root)

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert result.notes == ()


def test_recorded_contract_fault_names_the_unbound_delivered_label(
    tmp_path: Path,
) -> None:
    contract = FIXTURE.read_text(encoding="utf-8").replace("@PYTEST@", PYTEST)
    root = _repo(tmp_path, contract=contract)
    result = _check(root)

    assert result.line == (
        "RSD-HANDOVER NOT-READY item=contracts/OMN-1.yaml:unbound:AC2 owed=not-selected"
    ), result


def test_recorded_contract_fault_in_an_evidence_command(tmp_path: Path) -> None:
    contract = _contract().replace("tests/test_value.py", "tests/test_absent.py")
    root = _repo(tmp_path, contract=contract)
    result = _check(root)

    assert result.line == "RSD-HANDOVER NOT-READY item=dod-fixture-value owed=0", result
    assert result.tail


def test_cannot_check_a_missing_contract(tmp_path: Path) -> None:
    result = _check(_repo(tmp_path))

    assert result.line == (
        "RSD-HANDOVER CANNOT-CHECK why=missing contract contracts/OMN-1.yaml owed=not-selected"
    )


def test_cannot_check_a_refused_command(tmp_path: Path) -> None:
    contract = _contract().replace(PYTEST, "no-such-tool-rsd-fixture")
    result = _check(_repo(tmp_path, contract=contract))

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result


def test_cannot_check_past_the_time_limit(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        selected_test="import time\n\n\ndef test_selected():\n    time.sleep(60)\n",
    )
    result = _check(root, policy=_policy(time_limit_s=8.0))

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert "time limit" in result.why


def test_cannot_check_time_limit_comes_from_the_settings_store() -> None:
    policy = load_policy()
    stored = {
        "time_limit_s": 5,
        "workers": 2,
        "repositories": {"omnimarket": {"hooks": ["only-this"]}},
    }

    assert resolve_policy(policy, _Store()) == policy
    resolved = resolve_policy(policy, _Store(stored))
    assert (resolved.time_limit_s, resolved.workers) == (5, 2)
    assert resolved.repositories["omnimarket"].hooks == ("only-this",)
    assert (
        resolved.repositories["omnibase_infra"]
        == (policy.repositories["omnibase_infra"])
    )


def test_cannot_check_with_an_unreachable_settings_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    resolve = runtime.resolve_policy
    monkeypatch.setattr(
        runtime,
        "resolve_policy",
        lambda policy, _given: resolve(policy, _Store(broken=True)),
    )

    code = runtime.main(
        ["--ticket", "OMN-1", "--worktree", str(tmp_path), "--base", "origin/dev"]
    )

    assert code == 2
    assert "RSD-HANDOVER CANNOT-CHECK why=" in capsys.readouterr().out


def test_the_command_line_prints_the_verdict(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_rsd_handover_check_effect",
            "--ticket",
            "OMN-1",
            "--worktree",
            str(root),
            "--base",
            "origin/dev",
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env=scrub_git_location_env(os.environ),
        timeout=180,
    )

    assert done.returncode == 2, done.stdout + done.stderr
    assert (
        "RSD-HANDOVER CANNOT-CHECK why=missing contract contracts/OMN-1.yaml owed=not-selected"
        in done.stdout.splitlines()
    )


HOOKS = """
repos:
  - repo: local
    hooks:
      - id: staged-word
        name: staged word
        entry: {python} -c "import subprocess,sys; sys.exit('forbidden' in subprocess.check_output(['git','diff','--cached'],text=True))"
        language: system
        pass_filenames: false
        always_run: true
        stages: [manual]
"""


def test_bounded_minutes_a_hook_reads_the_whole_change_as_staged(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            ".pre-commit-config.yaml": HOOKS.replace("{python}", sys.executable)
        },
        change_files={"note.txt": "forbidden\n"},
    )
    result = _check(root, policy=_policy(_checks(hooks=["staged-word"])))

    assert result.line == "RSD-HANDOVER NOT-READY item=staged-word owed=0", result
    listed = subprocess.run(
        ["git", "-C", str(root), "worktree", "list"],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    assert len(listed.stdout.splitlines()) == 1, "the scratch trees are removed"


@pytest.mark.parametrize(
    ("in_base", "verdict"),
    [(False, EnumHandoverVerdict.NOT_READY), (True, EnumHandoverVerdict.READY)],
)
def test_bounded_minutes_a_red_the_base_shows_too_is_not_counted(
    tmp_path: Path, in_base: bool, verdict: EnumHandoverVerdict
) -> None:
    probe = "import pathlib, sys; sys.exit(pathlib.Path('bad.txt').exists())"
    red = 'import pytest\n\n\n@pytest.mark.parametrize("a", ["two words"])\ndef test_it(a):\n    assert not __import__("pathlib").Path("bad.txt").exists()\n'
    base = {"tests/gates/test_gate.py": red}
    bad = {"bad.txt": "x\n"}
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={**base, **bad} if in_base else base,
        change_files=bad,
    )
    checks = _checks(commands={"no-bad-file": ["{python}", "-c", probe]})
    result = _check(root, policy=_policy(checks))

    assert result.verdict is verdict, result
    if in_base:
        assert "no-bad-file: red on the base too" in _ran(result)
        assert "test_it[two words]: red on the base too" in _ran(result)
    else:
        assert "red: no-bad-file" in result.notes
        assert "red: tests/gates/test_gate.py::test_it[two words]" in result.notes


def test_bounded_minutes_a_declared_test_may_be_one_test_of_a_file(
    tmp_path: Path,
) -> None:
    two = PASSES + "\n\ndef test_other():\n    assert False\n"
    root = _repo(
        tmp_path, contract=_contract(), base_files={"tests/deep/test_two.py": two}
    )
    one, other = (
        _check(root, policy=_policy(_checks(tests=[f"tests/deep/test_two.py::{name}"])))
        for name in ("test_it", "test_other")
    )

    assert one.line == "RSD-HANDOVER READY owed=0", one
    assert "test_two.py::test_other: red on the base too" in _ran(other)


def test_bounded_minutes_a_slow_test_file_is_left_to_ci(tmp_path: Path) -> None:
    seconds = '{"tests/test_selected.py": 61, "tests/gates/test_gate.py": 60}'
    root = _repo(
        tmp_path,
        contract=_contract(),
        selected_test=FAILS,
        base_files={"config/test_file_durations.json": seconds},
    )
    result = _check(root, policy=_policy(heavy_test_seconds=60))

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert "test files left to CI: 1" in result.notes


def test_bounded_minutes_runs_only_the_evidence_the_change_adds(
    tmp_path: Path,
) -> None:
    contract = _contract()
    old = contract.replace("dod-fixture-value", "dod-old").replace(
        "tests/test_value.py", "tests/test_absent.py"
    )
    start = old.index('  - id: "dod-old"')
    root = _repo(
        tmp_path,
        contract=contract + old[start:],
        base_files={"contracts/OMN-1.yaml": old},
    )
    result = _check(root)

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert "evidence dod-fixture-value" in _ran(result)
    assert "evidence dod-old" not in _ran(result)


def test_bounded_minutes_a_second_run_takes_over_what_passed_on_the_same_tree(
    tmp_path: Path,
) -> None:
    counter = tmp_path / "runs.txt"
    count = f"open({str(counter)!r}, 'a').write('x')"
    checks = _checks(commands={"counted": ["{python}", "-c", count]})
    root = _repo(tmp_path, contract=_contract())

    first = _check(root, policy=_policy(checks))
    second = _check(root, policy=_policy(checks))
    assert first.line == second.line == "RSD-HANDOVER READY owed=0", (first, second)
    assert counter.read_text() == "x"
    assert any("passed before on this tree" in note for note in second.notes)

    _write(root, "value.txt", "3\n")
    _git(root, "commit", "-qam", "again")
    _git(root, "push", "-q", "origin", "change")
    assert _check(root, policy=_policy(checks)).line == "RSD-HANDOVER READY owed=0"
    assert counter.read_text() == "xx", "a changed tree takes nothing over"


def test_bounded_minutes_a_red_is_named_although_another_part_ran_out_of_time(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract(), selected_test=FAILS)
    checks = _checks(
        commands={"slow": ["{python}", "-c", "__import__('time').sleep(90)"]}
    )
    result = _check(root, policy=_policy(checks, time_limit_s=25.0))

    assert (
        result.line
        == "RSD-HANDOVER NOT-READY item=tests/test_selected.py::test_it owed=0"
    )
    assert any(note.startswith("slow: did not finish") for note in result.notes)


def test_bounded_minutes_the_version_2_steps_finish_on_cannot_check() -> None:
    steps = contract_default_settings().v2_steps

    assert "On NOT-READY fix every `red:` it names" in steps
    assert "On CANNOT-CHECK it is finished too" in steps
    assert "rsd-handover=<READY|NOT-READY|CANNOT-CHECK>" in steps


def test_bounded_minutes_the_launch_text_may_carry_the_time_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[float] = []

    async def record(request: ModelRsdHandoverCheckRequest, _timeout_s: int) -> int:
        asked.append(request.time_limit_s)
        return 0

    monkeypatch.setattr(runtime, "_run", record)
    command = ["--ticket", "OMN-1", "--worktree", str(tmp_path), "--base", "origin/dev"]

    assert runtime.main(command) == 0
    assert runtime.main([*command, "--time-limit-s", "240"]) == 0
    assert runtime.main([*command, "--time-limit-s", "0"]) == 2
    assert asked == [load_policy().time_limit_s, 240]


@pytest.mark.parametrize(
    ("overlay", "key", "value"),
    [
        ("rsd_version", "split_enabled", True),
        ("rsd_version", "v2_steps", "STEP for <ticket>"),
        ("node_rsd_handover_check_effect", "document", {"time_limit_s": 420}),
    ],
)
async def test_bounded_minutes_the_switch_and_the_checks_settings_are_settable(
    overlay: str, key: str, value: JsonValue
) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {"overlay_id": overlay, "key": key, "value": value, "actor": ACTOR}
        )
    )

    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == (value if key == "document" else {key: value})


def test_bounded_minutes_a_red_command_shows_only_what_the_base_does_not_print(
    tmp_path: Path,
) -> None:
    probe = (
        "import pathlib, sys; bad = pathlib.Path('bad.txt').exists(); "
        "print('old finding'); print('new finding' if bad else 'clean'); "
        "print('done'); sys.exit(bad)"
    )
    root = _repo(tmp_path, contract=_contract(), change_files={"bad.txt": "x\n"})
    result = _check(
        root, policy=_policy(_checks(commands={"scan": ["{python}", "-c", probe]}))
    )

    assert result.line == "RSD-HANDOVER NOT-READY item=scan owed=0", result
    assert result.tail == "new finding"


# The must-fail control (AC6): evidence the change adds has to fail on the merge base.
_SOURCE_AT_BASE = {"behaviour.py": "VALUE = 1\n"}
_SOURCE_AT_HEAD = {"behaviour.py": "VALUE = 2\n"}
_NEEDS_CHANGE = (
    "from behaviour import VALUE\n\n\ndef test_needs_change():\n    assert VALUE == 2\n"
)


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        ("tests/test_value.py -q", "."),
        ("tests/test_value.py -k test_it -q --no-cov", "${OMNI_HOME}/omnimarket"),
    ],
)
def test_evidence_that_passes_at_base_is_not_ready(
    tmp_path: Path, command: str, cwd: str
) -> None:
    contract = (
        _contract()
        .replace("tests/test_value.py -q", command)
        .replace('cwd: "."', f'cwd: "{cwd}"')
    )
    root = _repo(
        tmp_path,
        contract=contract,
        base_files=_SOURCE_AT_BASE,
        change_files=_SOURCE_AT_HEAD,
    )
    result = _check(root)

    assert result.line == "RSD-HANDOVER NOT-READY item=dod-fixture-value owed=0", result
    assert "passes on the merge base" in result.tail
    assert "red: dod-fixture-value" in result.notes


def test_evidence_that_passes_at_base_is_named_for_each_item(tmp_path: Path) -> None:
    contract = _contract()
    start = contract.index('  - id: "dod-fixture-value"')
    second = contract[start:].replace("dod-fixture-value", "dod-second")
    root = _repo(
        tmp_path,
        contract=contract + second,
        base_files=_SOURCE_AT_BASE,
        change_files=_SOURCE_AT_HEAD,
    )
    result = _check(root)

    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    assert "red: dod-fixture-value" in result.notes
    assert "red: dod-second" in result.notes


def test_evidence_that_passes_at_base_is_not_one_that_fails_there(
    tmp_path: Path,
) -> None:
    contract = _contract().replace("tests/test_value.py", "tests/test_needs_change.py")
    root = _repo(
        tmp_path,
        contract=contract,
        base_files=_SOURCE_AT_BASE,
        change_files={
            **_SOURCE_AT_HEAD,
            "tests/test_needs_change.py": _NEEDS_CHANGE,
        },
    )
    result = _check(root)

    assert result.line == "RSD-HANDOVER READY owed=0", result
    listed = subprocess.run(
        ["git", "-C", str(root), "worktree", "list"],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    assert len(listed.stdout.splitlines()) == 1, "the scratch trees are removed"


def test_evidence_that_passes_at_base_is_allowed_where_the_item_declares_it(
    tmp_path: Path,
) -> None:
    contract = _contract().replace(
        '    description: "the value test passes"\n',
        "    description: |\n      the value test passes\n"
        "      must-fail-control: impossible (pure-refactor): the behaviour is unchanged\n",
    )
    root = _repo(
        tmp_path,
        contract=contract,
        base_files=_SOURCE_AT_BASE,
        change_files=_SOURCE_AT_HEAD,
    )
    result = _check(root)

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert any("pure-refactor" in note for note in result.notes)


# A command shape evidence items bind: pytest behind uv's own environment flags.
_WRAPPED = f"uv run --no-project --python {sys.executable} python -B -m pytest"


def _wrapped_contract(command: str, test: str = "tests/test_value.py") -> str:
    contract = _contract()
    wrapped = contract.replace(
        f"{PYTEST} tests/test_value.py -q", f"{command} {test} -q"
    )
    assert wrapped != contract
    return wrapped


def test_merge_base_control_refuses_a_wrapped_pytest_that_passes_there(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        contract=_wrapped_contract(_WRAPPED),
        base_files=_SOURCE_AT_BASE,
        change_files=_SOURCE_AT_HEAD,
    )
    result = _check(root)

    assert result.line == "RSD-HANDOVER NOT-READY item=dod-fixture-value owed=0", result
    assert "passes on the merge base" in result.tail


def test_merge_base_control_accepts_a_wrapped_pytest_that_fails_there(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        contract=_wrapped_contract(_WRAPPED, "tests/test_needs_change.py"),
        base_files=_SOURCE_AT_BASE,
        change_files={
            **_SOURCE_AT_HEAD,
            "tests/test_needs_change.py": _NEEDS_CHANGE,
        },
    )
    result = _check(root)

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert any("base control controlled" in note for note in result.notes), result


def test_merge_base_control_it_cannot_run_is_could_not_check(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_wrapped_contract(f"true && {PYTEST}"),
        base_files=_SOURCE_AT_BASE,
        change_files=_SOURCE_AT_HEAD,
    )
    result = _check(root)

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert "no control on the base for dod-fixture-value" in result.why


# An evidence command that selects by name from a folder: the control collects only the files the
# head run selected tests from (OMN-28559). Every file of the folder records each tree it is read in.
_SUITE = "tests/suite"
_OTHERS = tuple(f"{_SUITE}/test_other_{number}.py" for number in range(6))
_CHOSEN = f"{_SUITE}/test_needs_change.py"


def _recording(log: Path, body: str) -> str:
    return (
        "import pathlib\n\n"
        f"with pathlib.Path({str(log)!r}).open('a') as seen:\n"
        "    seen.write(__file__ + '\\n')\n\n"
    ) + body


def _control_collected(
    tmp_path: Path, selection: str
) -> tuple[ModelRsdHandoverCheckResult, set[str], set[str]]:
    """The result, and the folder's files read in the control tree and in the job's own tree."""
    log = tmp_path / "collected.log"
    contract = _contract().replace("tests/test_value.py -q", selection)
    root = _repo(
        tmp_path,
        contract=contract,
        base_files={
            **_SOURCE_AT_BASE,
            **{path: _recording(log, PASSES) for path in _OTHERS},
        },
        change_files={**_SOURCE_AT_HEAD, _CHOSEN: _recording(log, _NEEDS_CHANGE)},
    )
    result = _check(root)
    read = log.read_text(encoding="utf-8").splitlines()
    control = {Path(line).name for line in read if "/control/" in line}
    job = {Path(line).name for line in read if line.startswith(f"{root.resolve()}/")}
    return result, control, job


def test_handover_declared_folder_of_an_evidence_command_control_collects_selected(
    tmp_path: Path,
) -> None:
    result, control, job = _control_collected(tmp_path, f"{_SUITE}/ -q -k needs_change")

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert any("base control controlled" in note for note in result.notes), result
    assert control == {"test_needs_change.py"}
    assert {Path(path).name for path in _OTHERS} <= job


def test_handover_declared_folder_of_an_evidence_command_unread_option_keeps_folder(
    tmp_path: Path,
) -> None:
    result, control, _ = _control_collected(
        tmp_path, f"{_SUITE} -q --import-mode prepend -k needs_change"
    )

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert control == {Path(path).name for path in (*_OTHERS, _CHOSEN)}


def test_handover_declared_folder_of_an_evidence_command_keeps_a_repeated_option(
    tmp_path: Path,
) -> None:
    result, control, _ = _control_collected(
        tmp_path, f"{_SUITE} -q -p no:randomly -p no:cacheprovider -k needs_change"
    )

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert control == {"test_needs_change.py"}


def test_handover_declared_folder_narrowing_drops_a_repeated_file_path_only(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        narrow_to_selected,
    )

    _write(tmp_path, "tests/suite/test_there.py", PASSES)
    _write(tmp_path, "tests/suite/test_two.py", PASSES)
    xml = (
        '<testsuite><testcase classname="tests.suite.test_there" name="test_it"/>'
        '<testcase classname="tests.suite.test_two" name="test_it"/></testsuite>'
    )
    # Every option word is said twice, and one file is named beside the folder that holds it.
    options = ["-p", "no:randomly", "-p", "no:cacheprovider", "-q", "-q", "-k", "it"]
    run = PytestRun(None, ["tests/suite/test_two.py", "tests/suite", *options])

    narrowed = narrow_to_selected(run, xml, tmp_path, tmp_path)

    assert narrowed.arguments == [
        "tests/suite/test_two.py",
        "tests/suite/test_there.py",
        *options,
    ]


def test_handover_declared_folder_narrowing_needs_every_file_on_the_merge_base(
    tmp_path: Path,
) -> None:
    # Imported here so that the other cases still run, and fail, on the earlier code.
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        narrow_to_selected,
    )

    head, base = tmp_path / "head", tmp_path / "base"
    for tree in (head, base):
        _write(tree, "tests/suite/test_there.py", PASSES)
    _write(head, "tests/suite/test_only_here.py", PASSES)
    case = (
        '<testsuite><testcase classname="tests.suite.{0}" name="test_it"/></testsuite>'
    )
    run = PytestRun(None, ["tests/suite", "-k", "it"])

    there = narrow_to_selected(run, case.format("test_there"), head, base)
    absent = narrow_to_selected(run, case.format("test_only_here"), head, base)
    unknown = narrow_to_selected(run, case.format("test_elsewhere"), head, base)

    assert there.arguments == ["tests/suite/test_there.py", "-k", "it"]
    assert absent == run
    assert unknown == run


# --- the order files are handed to the runner (OMN-28559) -------------------------------------


def test_handover_declared_folder_files_are_handed_over_sorted_with_no_folder_split(
    tmp_path: Path,
) -> None:
    log = tmp_path / "ran.log"
    body = (
        "import os\nimport pathlib\n\n\ndef test_it():\n"
        f"    with pathlib.Path({str(log)!r}).open('a') as seen:\n"
        "        seen.write(f'{os.getpid()} {pathlib.Path(__file__)}\\n')\n"
    )
    # Every test of every change, in two folders, and declared files named out of order.
    always = [f"tests/gates/test_{n}.py" for n in ("a", "b", "c")]
    always += [f"tests/walls/test_{n}.py" for n in ("d", "e", "f")]
    declared = ["tests/two/test_k.py", "tests/one/test_h.py", "tests/two/test_g.py"]
    adjacency = ADJACENCY.replace(
        "  - tests/gates/", "  - tests/gates/\n  - tests/walls/"
    )
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            "scripts/ci/test_selection_adjacency.yaml": adjacency,
            "tests/gates/test_gate.py": body,
            **dict.fromkeys((*always, *declared), body),
        },
    )

    result = _check(root, policy=_policy(_checks(tests=declared)))

    assert result.line == "RSD-HANDOVER READY owed=0", result
    runs: dict[str, list[str]] = {}
    for line in log.read_text(encoding="utf-8").splitlines():
        pid, _, path = line.partition(" ")
        if path.startswith(f"{root.resolve()}/"):
            runs.setdefault(pid, []).append(path.removeprefix(f"{root.resolve()}/"))
    assert all(files == sorted(files) for files in runs.values()), runs
    for folder in ("tests/gates", "tests/walls"):
        holding = [p for p, files in runs.items() if any(folder in f for f in files)]
        assert len(holding) == 1, (folder, runs)
    # Two folders of every-change tests still take two processes.
    assert "tests of every change, 1 (" in _ran(result)
    assert "tests of every change, 2 (" in _ran(result)


def test_handover_declared_folder_shards_keep_folders_whole_and_balance_seconds() -> (
    None
):
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        folder_shards,
    )

    files = ["t/b/two.py", "t/a/one.py", "t/c/one.py", "t/b/one.py", "t/one.py"]
    seconds = {"t/a/one.py": 9.0, "t/b/one.py": 4.0, "t/b/two.py": 4.0}

    first, second = folder_shards(files, seconds)

    assert first == ("t/a/one.py", "t/c/one.py")
    assert second == ("t/b/one.py", "t/b/two.py", "t/one.py")
    assert folder_shards(["t/b.py", "t/a.py"], {}) == (("t/a.py", "t/b.py"), ())
    assert folder_shards([], {}) == ((), ())


def test_handover_declared_folder_shards_are_balanced_by_recorded_seconds(
    tmp_path: Path,
) -> None:
    # By name the folders would pair a with c; by recorded seconds c stands alone.
    always = ["tests/a/test_a.py", "tests/b/test_b.py", "tests/c/test_c.py"]
    adjacency = ADJACENCY.replace(
        "  - tests/gates/", "  - tests/a/\n  - tests/b/\n  - tests/c/"
    )
    seconds = dict(zip(always, (1.0, 2.0, 40.0), strict=True))
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            "scripts/ci/test_selection_adjacency.yaml": adjacency,
            "config/test_file_durations.json": json.dumps(seconds),
            **dict.fromkeys(always, PASSES),
        },
    )

    result = _check(root)

    assert "tests of every change, 1 (1): 0 red" in _ran(result), result
    assert "tests of every change, 2 (3): 0 red" in _ran(result), result
