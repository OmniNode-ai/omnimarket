# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gate: the merge checks run every node's scenario tests (OMN-28227).

Node scenario tests sit beside their node, outside ``testpaths``. The "Event Chain
Gate" job and the ``node-chain-scenarios`` pre-commit hook name them by one glob. A
file they leave out is listed in ``node_scenario_tests_not_run.yaml`` with its ticket
and reason, and that list can only get shorter.
"""

from __future__ import annotations

import copy
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.chain_scenarios import support
from omnimarket.handlers.chain_scenarios.errors import ChainScenarioAssertionError

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[3]
_GLOB = "src/omnimarket/nodes/*/tests/test_chain_scenarios.py"
_NOT_RUN = Path(__file__).with_name("node_scenario_tests_not_run.yaml")
# The most the list may hold. Remove a name when its tests are run; never add one.
_MAY_BE_NOT_RUN = frozenset({"node_work_ledger_emit_effect"})
_NARROWING = ("-k", "-m", "--deselect", "--ignore", "--ignore-glob", "--collect-only")


def _module_of(node: str) -> str:
    return _GLOB.replace("*", node)


def _listed() -> list[dict[str, str]]:
    loaded: dict[str, list[dict[str, str]]] = yaml.safe_load(
        _NOT_RUN.read_text(encoding="utf-8")
    )
    return loaded["not_run"]


def _declaring(root: Path) -> list[Path]:
    """Every contract under ``src`` that declares chain scenarios, at any depth."""
    found = []
    for contract in sorted((root / "src").rglob("contract.yaml")):
        text = contract.read_text(encoding="utf-8")
        if "chain_scenarios" in text and "chain_scenarios" in yaml.safe_load(text):
            found.append(contract)
    return found


def _problems(root: Path, command: str, listed: list[dict[str, str]]) -> list[str]:
    """Why ``command`` does not run every scenario test the list does not excuse."""
    problems: list[str] = []
    for entry in listed:
        node = entry.get("node", "")
        if node not in _MAY_BE_NOT_RUN:
            problems.append(f"{node}: the not-run list can only shrink")
        if not entry.get("ticket", "").startswith("OMN-") or not entry.get("reason"):
            problems.append(f"{node}: a not-run entry names a ticket and a reason")
        if not (root / _module_of(node)).is_file():
            problems.append(f"{node}: listed, and it has no scenario test to leave out")

    words = shlex.split(command)
    if _GLOB not in words:
        problems.append(f"the command does not name {_GLOB}")
    left_out = {w.removeprefix("--deselect=") for w in words if "--deselect=" in w}
    excused = {_module_of(entry.get("node", "")) for entry in listed}
    if left_out != excused:
        problems.append(f"left out {sorted(left_out)}, listed {sorted(excused)}")
    problems += [
        f"{word}: the command narrows what it runs"
        for word in words
        if word in _NARROWING or word.startswith(("--ignore=", "--ignore-glob="))
    ]

    run = set(root.glob(_GLOB))
    for contract in _declaring(root):
        if contract.parent / "tests" / "test_chain_scenarios.py" not in run:
            problems.append(
                f"{contract.relative_to(root)} declares scenarios that no test runs"
            )
    return problems


def _ci_command() -> str:
    workflow = yaml.safe_load(
        (_REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    (step,) = [
        s
        for s in workflow["jobs"]["event-chain-gate"]["steps"]
        if s.get("name") == "Run event chain gate"
    ]
    (command,) = [
        line for line in step["run"].splitlines() if line.startswith("uv run pytest ")
    ]
    return str(command)


def _hook_command() -> str:
    config = yaml.safe_load(
        (_REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    (hook,) = [
        h
        for repo in config["repos"]
        for h in repo["hooks"]
        if h.get("alias", h["id"]) == "node-chain-scenarios"
    ]
    return shlex.split(hook["entry"])[-1]


@pytest.mark.parametrize("command", [_ci_command, _hook_command], ids=["ci", "hook"])
def test_every_node_scenario_test_is_run(command: Any) -> None:
    assert _problems(_REPO, command(), _listed()) == []


# --- planted cases: each must be reported ----------------------------------------------


def _tree(root: Path, node_dir: str, *, with_test: bool) -> Path:
    node = root / "src/omnimarket/nodes" / node_dir
    (node / "tests").mkdir(parents=True)
    (node / "contract.yaml").write_text("chain_scenarios: {}\n", encoding="utf-8")
    if with_test:
        (node / "tests/test_chain_scenarios.py").write_text("", encoding="utf-8")
    return root


_PLAIN = f"uv run pytest tests/chains/ {_GLOB}"


def test_a_declaring_contract_with_no_test_is_reported(tmp_path: Path) -> None:
    root = _tree(tmp_path, "node_planted", with_test=False)
    assert any("no test runs" in p for p in _problems(root, _PLAIN, []))


def test_a_declaring_contract_the_glob_misses_is_reported(tmp_path: Path) -> None:
    root = _tree(tmp_path, "node_planted/inner", with_test=True)
    assert any("no test runs" in p for p in _problems(root, _PLAIN, []))


def test_a_declaring_contract_with_its_test_is_accepted(tmp_path: Path) -> None:
    root = _tree(tmp_path, "node_planted", with_test=True)
    assert _problems(root, _PLAIN, []) == []


def test_an_added_entry_is_refused_even_with_its_deselect(tmp_path: Path) -> None:
    root = _tree(tmp_path, "node_planted", with_test=True)
    entry = {"node": "node_planted", "ticket": "OMN-28227", "reason": "planted"}
    command = f"{_PLAIN} --deselect={_module_of('node_planted')}"
    assert _problems(root, command, [entry]) == [
        "node_planted: the not-run list can only shrink"
    ]


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest tests/chains/",
        f"{_PLAIN} --deselect={_module_of('node_planted')}",
        f"{_PLAIN} --ignore={_module_of('node_planted')}",
        f"{_PLAIN} -k golden",
    ],
    ids=["no-glob", "unlisted-deselect", "ignore", "keyword"],
)
def test_a_command_that_runs_less_is_reported(tmp_path: Path, command: str) -> None:
    root = _tree(tmp_path, "node_planted", with_test=True)
    assert _problems(root, command, []) != []


async def test_a_wrong_expected_value_fails_the_scenario(tmp_path: Path) -> None:
    source = _REPO / "src/omnimarket/nodes/node_golden_chain_sweep/contract.yaml"
    document = copy.deepcopy(yaml.safe_load(source.read_text(encoding="utf-8")))
    golden = document["chain_scenarios"]["cases"][0]
    golden["expected_events"][0]["fields"]["chains_passed"] = 2
    planted = tmp_path / "contract.yaml"
    planted.write_text(yaml.safe_dump(document), encoding="utf-8")
    node = support.load_node(planted)

    with pytest.raises(ChainScenarioAssertionError):
        await support.assert_case(node, node.scenario.cases[0])
