# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reducer as built: the visible frozen cases, the planted versions, no caller, the authors.

The frozen cases and the planted versions are the ones of the neighbouring modules, collected
again here under this module's name; nothing is copied. The visible planted versions are the
two of the frozen checks (a body that reads the clock, one that reads the environment) and the
PLANTED list of test_overflow_reducer_planted.
"""

from __future__ import annotations

import ast
import re
from importlib import import_module
from pathlib import Path

import pytest
import yaml

from tests.nodes.node_ci_overflow_reducer import (
    test_overflow_reducer_planted as planted,
)
from tests.nodes.node_ci_overflow_reducer import test_overflow_state_rules as rules
from tests.nodes.node_ci_overflow_reducer import (
    test_overflow_state_rules_interface as interface,
)
from tests.nodes.node_ci_overflow_reducer import (
    test_overflow_state_rules_pure as pure,
)
from tests.nodes.node_ci_overflow_reducer.support import NODE_MODULE

pytestmark = pytest.mark.unit

REUSED = {
    "test_overflow_state_rules": "test_frozen",
    "test_overflow_reducer_planted": "test_planted",
}
for _module in (rules, interface, pure, planted):
    for _name, _case in list(vars(_module).items()):
        for _old, _new in REUSED.items():
            if _name.startswith(_old):
                _renamed = _name.replace(_old, f"{_new}_{_module.__name__[-4:]}")
                assert _renamed not in globals(), _renamed
                globals()[_renamed] = _case

NODE = "node_ci_overflow_reducer"
ROOT = Path(__file__).resolve().parents[3]
CALL_MARKS = re.compile(
    rf"\b({NODE}|HandlerCiOverflowReducer|ci_overflow_reduce)\b",
)
AUTHOR_LINE = re.compile(r"^- (\w+): (program|lab model|person)\b", re.MULTILINE)


def _callers(root: Path) -> list[str]:
    """Every contract, program or workflow outside the node that names the node."""
    found = []
    for folder in ("src", "scripts", "deploy", "docker", ".github"):
        for path in sorted((root / folder).rglob("*")):
            if path.suffix not in {".py", ".yaml", ".yml", ".sh"} or NODE in path.parts:
                continue
            if CALL_MARKS.search(path.read_text(encoding="utf-8")):
                found.append(path.relative_to(root).as_posix())
    return found


def _contract() -> dict[str, object]:
    text = (ROOT / "src/omnimarket/nodes" / NODE / "contract.yaml").read_text(
        encoding="utf-8"
    )
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict)
    return loaded


def test_no_running_workflow_calls_the_node() -> None:
    contract = _contract()
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    dispatch = contract["runtime_dispatch"]
    assert isinstance(dispatch, dict)
    assert dispatch == {
        "external_trigger": "Direct Python invocation by the overflow orchestrator, which is not built yet, with the stored row and one event; nothing on the bus starts it and no running workflow calls it today.",
        "on_demand": dispatch.get("on_demand"),
    }, "something starts the node by itself"
    assert _callers(ROOT) == []


@pytest.mark.parametrize(
    ("where", "text"),
    [
        ("src/a/contract.yaml", f"callers: [{NODE}]\n"),
        ("src/a/handler.py", "handler = HandlerCiOverflowReducer()\n"),
        (".github/workflows/a.yml", "run: onex node ci_overflow_reduce\n"),
    ],
)
def test_the_caller_search_finds_a_planted_caller(
    tmp_path: Path, where: str, text: str
) -> None:
    target = tmp_path / where
    target.parent.mkdir(parents=True)
    target.write_text(text, encoding="utf-8")
    assert _callers(tmp_path) == [where]


def _functions() -> set[str]:
    source = Path(str(import_module(NODE_MODULE).__file__)).read_text(encoding="utf-8")
    body = ast.parse(source).body
    methods = [
        item for node in body if isinstance(node, ast.ClassDef) for item in node.body
    ]
    return {
        node.name for node in [*body, *methods] if isinstance(node, ast.FunctionDef)
    }


def test_the_contract_names_an_author_for_each_function() -> None:
    named = AUTHOR_LINE.findall(str(_contract()["description"]))
    names = [name for name, _ in named]
    assert len(names) == len(set(names)), "a function is named twice"
    assert set(names) == _functions()
