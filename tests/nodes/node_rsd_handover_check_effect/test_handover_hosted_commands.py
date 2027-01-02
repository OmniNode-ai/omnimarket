# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hand-over check names every hosted test command it did not run at this head (OMN-28795)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckResult,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    FAILS,
    PASSES,
    _check,
    _checks,
    _contract,
    _git,
    _policy,
    _repo,
    _write,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_uncompleted_reads import (
    SKIPS,
    _exits,
)

pytestmark = pytest.mark.unit

VALUE_IS_NEW = 'def test_it():\n    assert open("value.txt").read() == "2\\n"\n'

# The reader is imported inside each test: at the merge base a test then fails, not the collection.
RAN, OWED, NOT_FOR = "ran", "owed", "not-for-change"

HEAD = "a" * 40
WORKFLOW = ".github/workflows/gate.yml"
RECORD = Path(__file__).parent / "examples/recorded_hosted_command_d255c264.json"


def _workflow(
    run: str = "uv run pytest tests/test_a.py -q",
    *,
    on: str = "{pull_request: {branches: [dev]}}",
    job: str = "",
    step: str = "",
) -> str:
    return (
        f"on: {on}\njobs:\n  gate:\n    runs-on: x\n{job}"
        f"    steps:\n      - run: {json.dumps(run)}\n{step}"
    )


def _decide(
    tmp_path: Path,
    workflow: str,
    *,
    ran: tuple[str, ...] = ("tests/test_a.py",),
    ran_head: str = HEAD,
    changed: tuple[str, ...] = ("src/x.py",),
    base: str = "dev",
    branch: str | None = None,
) -> list[str]:
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        hosted_commands,
    )
    from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_hosted_command import (
        ModelRsdRanTests,
    )

    for rel in ("tests/test_a.py", "tests/folder/test_b.py", "tests/folder/test_c.py"):
        _write(tmp_path, rel, PASSES)
    _write(tmp_path, WORKFLOW, workflow)
    runs = [ModelRsdRanTests(head=ran_head, selectors=ran)] if ran else []
    found = hosted_commands(
        tmp_path,
        changed=changed,
        base_branch=base,
        head=HEAD,
        runs=runs,
        head_branch=branch,
    )
    return [command.state.value for command in found]


@pytest.mark.parametrize(
    ("workflow", "options", "state"),
    [
        (_workflow(), {}, RAN),
        (_workflow("uv run pytest tests/test_a.py::test_it -q"), {}, RAN),
        (_workflow('timeout 60 uv run pytest tests/test_a.py -k "it" 2>&1'), {}, RAN),
        # Only selected: no finished run of this check held it.
        (_workflow(), {"ran": ()}, OWED),
        (_workflow(), {"ran_head": "b" * 40}, OWED),
        (
            _workflow("pytest tests/folder -q"),
            {"ran": ("tests/folder/test_b.py",)},
            OWED,
        ),
        (
            _workflow("pytest tests/folder -q"),
            {"ran": ("tests/folder/test_b.py", "tests/folder/test_c.py")},
            RAN,
        ),
        # One test of a file does not stand for the file.
        (_workflow(), {"ran": ("tests/test_a.py::test_it",)}, OWED),
        (_workflow('pytest "${files[@]}"'), {}, OWED),
        (_workflow("pytest -m integration"), {}, OWED),
        (_workflow("cd sub && pytest tests/test_a.py"), {}, OWED),
        (_workflow(step="        working-directory: sub\n"), {}, OWED),
        (_workflow(job="    defaults: {run: {working-directory: sub}}\n"), {}, OWED),
        (
            _workflow().replace(
                "jobs:", "defaults: {run: {working-directory: sub}}\njobs:"
            ),
            {},
            OWED,
        ),
        (_workflow(job="    if: needs.zone.outputs.code == 'true'\n"), {}, OWED),
        (
            _workflow(step="        if: steps.scope.outputs.relevant == 'true'\n"),
            {},
            OWED,
        ),
        (_workflow(job="    if: ${{ !github.event.pull_request.draft }}\n"), {}, RAN),
        (_workflow(job="    if: github.event.pull_request.draft\n"), {}, NOT_FOR),
        (_workflow(job="    if: github.event_name == 'push'\n"), {}, NOT_FOR),
        (_workflow(step="        if: github.base_ref == 'main'\n"), {}, NOT_FOR),
        (_workflow(on="{push: {branches: [dev]}}"), {}, NOT_FOR),
        (_workflow(on="push"), {"ran": ()}, OWED),
        (
            _workflow(on="{push: {branches: ['feature/**']}}"),
            {"branch": "feature/x"},
            RAN,
        ),
        (
            _workflow(on="{push: {branches: ['feature/**']}}"),
            {"branch": "another"},
            NOT_FOR,
        ),
        (_workflow(on="{push: {tags: ['v*']}}"), {}, NOT_FOR),
        (_workflow(on="{pull_request: {types: 42}}"), {}, OWED),
        (
            _workflow(on="{pull_request: {branches-ignore: [dev]}}"),
            {"base": "d255c264"},
            OWED,
        ),
        (
            _workflow(on="{pull_request: {branches: [dev]}}"),
            {"base": "refs/remotes/origin/dev"},
            RAN,
        ),
        (
            _workflow(
                on="[push, workflow_dispatch]",
                job="    if: github.event_name == 'push'\n",
            ),
            {},
            RAN,
        ),
        (_workflow(on="pull_request_target"), {"ran": ()}, OWED),
        (
            _workflow(
                on="{pull_request_target: {branches: [dev]}}",
                job="    if: github.event_name == 'pull_request_target'\n",
            ),
            {},
            RAN,
        ),
        (
            _workflow(
                on="pull_request_target",
                job="    if: github.event.pull_request.draft\n",
            ),
            {},
            NOT_FOR,
        ),
        (_workflow(on="{pull_request_target: {paths: ['docs/**']}}"), {}, NOT_FOR),
        (
            _workflow(
                on="{pull_request: {paths: ['docs/**']}, push: {}}",
                job="    if: github.event_name == 'pull_request'\n",
            ),
            {},
            NOT_FOR,
        ),
        (_workflow(), {"base": "b" * 40}, OWED),
        (
            _workflow(on="pull_request", job="    if: github.base_ref == 'dev'\n"),
            {"base": "b" * 40},
            OWED,
        ),
        (_workflow(on="pull_request"), {"base": "b" * 40}, RAN),
        (_workflow(on="{pull_request: {branches: [main]}}"), {}, NOT_FOR),
        (_workflow(on="{pull_request: {types: [converted_to_draft]}}"), {}, NOT_FOR),
        (_workflow(on="{pull_request: {paths: ['docs/**']}}"), {}, NOT_FOR),
        (_workflow(on="{pull_request: {paths: ['src/**']}}"), {}, RAN),
        (_workflow(on="{pull_request: {paths-ignore: ['src/**']}}"), {}, NOT_FOR),
        (_workflow(on="{pull_request: {paths: ['src/[ab].py']}}"), {}, OWED),
    ],
)
def test_hosted_command_ran_or_owed(
    tmp_path: Path,
    workflow: str,
    options: dict[str, Any],
    state: str,
) -> None:
    states = _decide(tmp_path, workflow, **options)
    assert states == [state]


@pytest.mark.parametrize(
    "command",
    [
        "coverage run -m pytest tests/test_a.py",
        "uv run --all-groups pytest tests/test_a.py",
        "uv run --only-group test pytest tests/test_a.py",
        "uv run --no-project pytest tests/test_a.py",
        "uvx pytest tests/test_a.py",
        "timeout --kill-after=10 60 pytest tests/test_a.py",
        "bash -c 'pytest tests/test_a.py'",
        "python3 scripts/ci/run_shadow_slice.py --timeout 1200 -- \\\n  uv run pytest tests/ -m 'unit and not kafka' -q --no-header",
    ],
)
def test_hosted_command_ran_or_owed_behind_a_launcher(
    tmp_path: Path, command: str
) -> None:
    states = _decide(tmp_path, _workflow(command), ran=())
    assert states == [OWED]


def test_hosted_command_ran_or_owed_opaque_launcher_has_no_credit(
    tmp_path: Path,
) -> None:
    states = _decide(tmp_path, _workflow("unknown-runner -- pytest tests/test_a.py"))
    assert states == [OWED]


def test_hosted_command_ran_or_owed_local_steps(tmp_path: Path) -> None:
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        hosted_commands,
    )

    _write(tmp_path, "ci/test.sh", "#!/bin/sh\nuv run pytest tests/test_a.py\n")
    _write(
        tmp_path,
        ".github/actions/test/action.yaml",
        """
runs:
  using: composite
  steps:
    - shell: bash
      run: python -m pytest tests/test_b.py
""",
    )
    _write(
        tmp_path,
        WORKFLOW,
        _workflow("bash ci/test.sh")
        + (
            "      - uses: ./.github/actions/test\n"
            "      - uses: ./.github/actions/unread\n"
            "      - run: ./ci/unread.sh\n"
        ),
    )
    found = hosted_commands(tmp_path, changed=(), base_branch="dev", head=HEAD, runs=[])
    assert [(c.command, c.state.value) for c in found] == [
        ("uv run pytest tests/test_a.py", OWED),
        ("python -m pytest tests/test_b.py", OWED),
        ("./.github/actions/unread", OWED),
        ("./ci/unread.sh", OWED),
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (PASSES, RAN),
        (FAILS, RAN),
        ("raise ImportError('collection failed')\n", OWED),
        (SKIPS, OWED),
        (PASSES + "\n\n" + _exits(", returncode=0"), OWED),
    ],
    ids=["passed", "failed", "collection-error", "skipped", "cut-short"],
)
def test_hosted_command_ran_or_owed_needs_execution(
    tmp_path: Path, source: str, expected: str
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        selected_test=source,
        base_files={WORKFLOW: _workflow("pytest tests/test_selected.py")},
    )
    result = _check(root)
    assert result.hosted, result
    assert [c.state.value for c in result.hosted] == [expected], result
    if expected == OWED:
        assert "[pytest tests/test_selected.py (gate)]" in result.line


def test_hosted_command_ran_or_owed_credits_files_individually(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        change_files={"tests/test_skipped.py": SKIPS},
        base_files={
            WORKFLOW: _workflow(
                "pytest tests/test_selected.py\npytest tests/test_skipped.py"
            )
        },
    )
    for _ in range(2):
        result = _check(root)
        assert result.hosted, result
        assert [c.state.value for c in result.hosted] == [RAN, OWED], result


def test_hosted_command_ran_or_owed_same_tree_at_another_head(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={WORKFLOW: _workflow("pytest tests/test_selected.py")},
    )
    first = _check(root)
    assert first.hosted, first
    assert first.hosted[0].state.value == RAN, first
    _git(root, "commit", "--allow-empty", "-qm", "same files, new head")
    _git(root, "push", "-q", "origin", "change")
    second = _check(root)
    assert second.hosted
    assert any("passed before on this tree" in note for note in second.notes)
    assert second.hosted[0].state.value == OWED


def test_hosted_command_ran_or_owed_reads_the_commands_of_a_script() -> None:
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        condition,
        pytest_calls,
    )

    script = (
        "# pytest in a comment\n"
        "file=ci/test.sh\n"
        '"$BIN/ruff" check tests/\n'
        'echo "$VAR" | "$BIN/cat"\n'
        "python -m pip install pytest\n"
        "uv run --with pytest python build.py\n"
        "grep pytest tests.log\n"
        'echo "pytest tests/not_one.py"\n'
        "uv run pytest --collect-only tests/\n"
        "uv run python -m pytest tests/a.py \\\n  -q | tee out\n"
    )
    assert [command for command, _ in pytest_calls(script)] == [
        "uv run python -m pytest tests/a.py -q"
    ]
    assert condition("always() && !github.event.pull_request.draft", "dev") is True
    assert condition("x.y == 'z' && github.event_name == 'push'", "dev") is False


def test_hosted_command_ran_or_owed_unreadable_commands(tmp_path: Path) -> None:
    for command in (
        "pytest 'bad quote",
        "${{ matrix.test_command }}",
        '"$TEST_COMMAND"',
        "bash ci/missing.sh",
    ):
        states = _decide(tmp_path, _workflow(command))
        assert states == [OWED], command


def test_hosted_command_ran_or_owed_local_recursion(tmp_path: Path) -> None:
    _write(tmp_path, "ci/test.sh", "bash ci/test.sh\npytest tests/test_a.py\n")
    states = _decide(tmp_path, _workflow("./ci/test.sh"))
    assert states == [OWED, RAN]


def test_hosted_command_ran_or_owed_in_one_check(tmp_path: Path) -> None:
    """The changed test ran here, the other did not; a second run keeps the answer."""
    workflow = _workflow("pytest tests/test_selected.py\npytest tests/test_other.py")
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={WORKFLOW: workflow, "tests/test_other.py": PASSES},
    )
    for _ in range(2):
        result = _check(root)
        assert result.line == (
            "RSD-HANDOVER READY hosted-owed=1 [pytest tests/test_other.py (gate)] owed=0"
        ), result


def test_hosted_command_ran_or_owed_when_tests_were_deselected(tmp_path: Path) -> None:
    marked = PASSES + (
        "\n\nimport pytest\n\n\n@pytest.mark.kafka\ndef test_bus():\n    pass\n"
    )
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={WORKFLOW: _workflow("pytest tests/test_selected.py")},
        selected_test=marked,
    )
    checks = _checks(pytest_args=("-m", "not kafka"))
    result = _check(root, policy=_policy(checks))

    assert "[pytest tests/test_selected.py (gate)]" in result.line, result


def _recorded(tmp_path: Path) -> ModelRsdHandoverCheckResult:
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    key_grain = "tests/validators/test_key_grain_declared_omn18908.py"
    changed = {
        path: PASSES if Path(path).name.startswith("test_") else "{}\n"
        for path in record["changed_paths"]
        if path != "contracts/OMN-28279.yaml"
    }
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            ".github/workflows/contract-topic-closure.yml": record["workflow"],
            key_grain: PASSES,
        },
        # The fixture's evidence test must fail at the merge base.
        change_files={"tests/test_value.py": VALUE_IS_NEW, **changed},
    )
    return _check(root)


def test_recorded_ready_names_the_missed_hosted_command(tmp_path: Path) -> None:
    result = _recorded(tmp_path)

    assert result.verdict is EnumHandoverVerdict.READY, result
    assert (
        "uv run pytest tests/validators/test_key_grain_declared_omn18908.py -q "
        "(key-grain-declared)"
    ) in result.line


@pytest.mark.parametrize(
    "text",
    [
        "on: [pull_request\n",
        "- not a mapping\n",
        "on: pull_request\n",
        "on: pull_request\njobs:\n  gate:\n    uses: ./.github/workflows/absent.yml\n",
        "on: pull_request\njobs:\n  gate:\n    uses: o/r/.github/workflows/w.yml@v1\n",
    ],
)
def test_unread_workflow_is_owed(tmp_path: Path, text: str) -> None:
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        hosted_commands,
    )

    _write(tmp_path, ".github/workflows/broken.yml", text)

    found = hosted_commands(tmp_path, changed=(), base_branch="dev", head=HEAD, runs=[])

    assert [(c.workflow, c.state.value) for c in found] == [("broken.yml", OWED)]


def test_unread_workflow_is_owed_and_named_in_the_line(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={".github/workflows/broken.yml": "on: [pull_request\n"},
    )
    result = _check(root)

    assert result.line == (
        "RSD-HANDOVER READY hosted-owed=1 [broken.yml (not read: ParserError)] owed=0"
    ), result


@pytest.mark.parametrize("reader_function", ["_load", "_workflow_commands"])
def test_unread_workflow_is_owed_after_unexpected_reader_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader_function: str
) -> None:
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
        handler_rsd_handover_check as reader,
    )

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("unexpected reader failure")

    _write(tmp_path, WORKFLOW, _workflow())
    monkeypatch.setattr(reader, reader_function, broken)
    found = reader.hosted_commands(
        tmp_path, changed=(), base_branch="dev", head=HEAD, runs=[]
    )
    assert [(c.workflow, c.state.value, c.why) for c in found] == [
        ("gate.yml", OWED, "not read: RuntimeError")
    ]
