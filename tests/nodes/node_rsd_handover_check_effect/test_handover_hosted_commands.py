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
    PASSES,
    _check,
    _checks,
    _contract,
    _policy,
    _repo,
    _write,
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
        tmp_path, changed=changed, base_branch="dev", head=HEAD, runs=runs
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
    assert _decide(tmp_path, workflow, **options) == [state]


def test_hosted_command_ran_or_owed_reads_the_commands_of_a_script() -> None:
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        condition,
        pytest_calls,
    )

    script = (
        "# pytest in a comment\n"
        'echo "pytest tests/not_one.py"\n'
        "uv run pytest --collect-only tests/\n"
        "uv run python -m pytest tests/a.py \\\n  -q | tee out\n"
    )
    assert [command for command, _ in pytest_calls(script)] == [
        "uv run python -m pytest tests/a.py -q"
    ]
    assert condition("always() && !github.event.pull_request.draft", "dev") is True
    assert condition("x.y == 'z' && github.event_name == 'push'", "dev") is False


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
