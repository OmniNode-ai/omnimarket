# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ways past the architecture rule that a reader planted, and the forms that must stay allowed (OMN-28642).

Each case is one commit on a small repository, read by the facts node and judged by the check node.
"""

from __future__ import annotations

import os
import subprocess
import textwrap
from collections.abc import Callable
from importlib import resources
from pathlib import Path

import pytest
import yaml
from omnibase_core.models.contracts.subcontracts.model_validator_rule import (
    ModelValidatorRule,
)
from omnibase_core.models.validation.model_handler_di_module_fact import (
    ModelHandlerDiModuleFact,
)
from omnibase_core.validation.checker_handler_di import check_module
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelCanonicalArchitectureCheckRequest,
    ModelCanonicalArchitectureCheckResult,
)
from omnimarket.nodes.node_canonical_architecture_check_compute.handlers.handler_canonical_architecture_check_compute import (
    HandlerCanonicalArchitectureCheckCompute,
)
from omnimarket.nodes.node_canonical_architecture_facts_effect.handlers.handler_canonical_architecture_facts_effect import (
    HandlerCanonicalArchitectureFactsEffect,
)
from omnimarket.nodes.node_canonical_architecture_facts_effect.models.model_canonical_architecture_facts import (
    ModelCanonicalArchitectureFactsRequest,
)

pytestmark = pytest.mark.unit

AFTER_GO_LIVE = "2099-01-01T00:00:00Z"
NODE = "src/pkg/nodes/node_a_compute"
FACTS_CONTRACT = "src/omnimarket/nodes/node_canonical_architecture_facts_effect/contract.yaml"  # fmt: skip
HANDLER = """
from pkg.nodes.node_a_compute.models.model_a import ModelA


class HandlerA:
    def handle(self, request: ModelA) -> ModelA:
        return ModelA(rows=request.rows[:3])
"""
CONTRACT = """
name: node_a_compute
description: takes rows
tags: [compute, sample]
handler:
  module: pkg.nodes.node_a_compute.handlers.handler_a
  class: HandlerA
  input_model: pkg.nodes.node_a_compute.models.model_a.ModelA
"""
LOGIC = """
def pick(rows):
    out = []
    for row in rows:
        if row.get("ok"):
            out.append(row["name"].strip().lower())
    return sorted(out)
"""
OLD = '''
# a first comment
def one(rows):
    """Docs."""
    # comment
    return rows[:1]


def two(rows):
    total = 0
    for row in rows:
        total += row
    return total


def three(rows):
    return [row for row in rows if row]
'''
MODEL = """
from pydantic import BaseModel


class ModelA(BaseModel):
    rows: list[str]
"""
EMPTY_HANDLE = "\n\nclass HandlerUtil:\n    def handle(self, request):\n        pass\n"
SECOND = "class: HandlerA\n  second: {class: HandlerB}\n"


class Checkout:
    """A small repository with one node, old helpers, and a branch for one change."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir()
        self.git("init", "-q", "-b", "dev")
        self.write(f"{NODE}/contract.yaml", CONTRACT)
        self.write(f"{NODE}/handlers/handler_a.py", HANDLER)
        self.write(f"{NODE}/handlers/old_helper.py", OLD)
        self.write(f"{NODE}/models/model_a.py", MODEL)
        self.write("src/pkg/services/old_service.py", OLD)
        self.commit()
        self.git("checkout", "-q", "-b", "work")

    def git(self, *args: str) -> None:
        identity = ("-c", "user.email=ci@example.invalid", "-c", "user.name=ci")
        subprocess.run(
            ["git", "-C", str(self.root), *identity, *args],
            check=True,
            capture_output=True,
            env=scrub_git_location_env(os.environ),
        )

    def commit(self) -> None:
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "-m", "a change")

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")

    def replace(self, path: str, old: str, new: str) -> None:
        text = (self.root / path).read_text(encoding="utf-8")
        assert old in text
        (self.root / path).write_text(text.replace(old, new), encoding="utf-8")

    def move(self, old: str, new: str) -> None:
        (self.root / new).parent.mkdir(parents=True, exist_ok=True)
        (self.root / old).rename(self.root / new)

    def judge(self) -> ModelCanonicalArchitectureCheckResult:
        self.commit()
        facts = HandlerCanonicalArchitectureFactsEffect().handle(
            ModelCanonicalArchitectureFactsRequest(
                root=str(self.root),
                base="dev",
                head="HEAD",
                opened_at=AFTER_GO_LIVE,
                output="out/facts.json",
            )
        )
        assert facts.status == "completed", facts.error_message
        text = (self.root / "out/facts.json").read_text(encoding="utf-8")
        return HandlerCanonicalArchitectureCheckCompute().handle(
            ModelCanonicalArchitectureCheckRequest.model_validate_json(text)
        )


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path / "repo")


def _handler_becomes_a_helper(c: Checkout) -> None:
    c.move(f"{NODE}/handlers/handler_a.py", f"{NODE}/handlers/util.py")
    c.replace(f"{NODE}/contract.yaml", "handler_a\n", "handler_z\n")
    c.replace(f"{NODE}/contract.yaml", "HandlerA", "HandlerZ")
    c.write(f"{NODE}/handlers/handler_z.py", HANDLER.replace("HandlerA", "HandlerZ"))


def _declared_with_an_empty_handle(c: Checkout) -> None:
    c.write(f"{NODE}/handlers/handler_util.py", LOGIC + EMPTY_HANDLE)
    c.replace(
        f"{NODE}/contract.yaml", "class: HandlerA\n", "class: HandlerA\n  others: [HandlerUtil]\n  second: {class: HandlerUtil}\n"
    )  # fmt: skip


def _link_to_logic(c: Checkout) -> None:
    c.write("src/pkg/services/logic.txt", LOGIC)
    (c.root / "src/pkg/services/x.py").symlink_to("logic.txt")


def _new(path: str, text: str = LOGIC) -> Callable[[Checkout], None]:
    return lambda c: c.write(path, text)


def _indented(text: str) -> str:
    return textwrap.indent(text.strip(), "    ") + "\n"


SERVICE = "src/pkg/services/x.py"
UTIL = f"{NODE}/handlers/handler_util.py"
WORKING_VALIDATOR = """
import subprocess
from pydantic import BaseModel, field_validator


class ModelB(BaseModel):
    rows: list[str]

    @field_validator("rows")
    @classmethod
    def pick(cls, rows):
        return [subprocess.run(["cat", r], check=False).stdout for r in rows]
"""
# Python written inside a yaml value, in the forms only a yaml reader can see. The ticket names them as code_in_yaml.
QUOTED_PROGRAM = "check_value: \"python3 -c 'def pick(rows):\\n    return rows[:3]\\nprint(pick([1]))'\"\n"
SINGLE_QUOTED_PROGRAM = "command: 'python -c ''for r in range(3): print(r)'''\n"
PYTHON_SHELL_STEP = "jobs:\n  a:\n    steps:\n      - shell: python\n        run: |\n          def pick(rows):\n              return rows[:3]\n          print(pick([1]))\n"
PROGRAM_WRITTEN_THEN_RUN = "jobs:\n  a:\n    steps:\n      - run: |\n          cat > pick.py <<'PY'\n          def pick(rows):\n              return rows[:3]\n          PY\n          python3 pick.py\n"


def _workflow_step(lines: int, keys: str = "", line: str = "echo row{n}") -> str:
    """A workflow whose one run step holds this many lines of script."""
    body = "".join(f"          {line.format(n=n)}\n" for n in range(lines))
    return f"jobs:\n  a:\n    steps:\n      - {keys}run: |\n{body}"


LONG_STEP = _workflow_step(21)
# A step python runs, written as plain statements with no def, class or block.
PYTHON_SHELL = "shell: python\n        "
STRAIGHT_LINES = "row{n} = str({n}).strip()"
PROGRAM_UNDER_A_KEY = "expression: |\n  def pick(rows):\n      return rows[:3]\n"
FOLDED_STEP = LONG_STEP.replace("run: |", "run: >")
# A program whose top level is one block and no def, class or loop.
BLOCK_PROGRAMS = {
    "if": "if rows:\n    print(sorted(rows))",
    "with": "with open(path) as handle:\n    print(handle.read())",
    "try": "try:\n    import yaml\n    yaml.safe_load(raw)\nexcept ValueError:\n    raise",
    "try-star": "try:\n    run()\nexcept* ValueError:\n    pass",
    "async-with": "async with client() as session:\n    await session.send()",
    "async-for": "async for row in rows():\n    print(row)",
    "match": "match kind:\n    case 1:\n        print(kind)",
}
BREAKS: dict[str, tuple[str, Callable[[Checkout], None]]] = {
    "code_in_yaml-program-under-a-contract-key": ("embedded-python", lambda c: c.replace(f"{NODE}/contract.yaml", "takes rows\n", "takes rows\n" + PROGRAM_UNDER_A_KEY)),
    **{
        f"code_in_yaml-{block}-block-under-a-contract-key": ("embedded-python", lambda c, source=source: c.replace(f"{NODE}/contract.yaml", "takes rows\n", "takes rows\nexpression: |\n" + _indented(source)))
        for block, source in BLOCK_PROGRAMS.items()
    },
    "code_in_yaml-long-shell-run-step": ("shell-script", _new(".github/workflows/x.yml", LONG_STEP)),
    "code_in_yaml-long-folded-run-step": ("shell-script", _new(".github/workflows/x.yml", FOLDED_STEP)),
    "code_in_yaml-long-straight-line-python-shell-step": ("shell-script", _new(".github/workflows/x.yml", _workflow_step(62, PYTHON_SHELL, STRAIGHT_LINES))),
    "code_in_yaml-python-shell-step-over-the-line-limit": ("shell-script", _new(".github/workflows/x.yml", _workflow_step(21, PYTHON_SHELL, STRAIGHT_LINES))),
    "file-named-test-in-handlers": ("helper-module", _new(f"{NODE}/handlers/test_helper.py")),
    "file-named-conftest-in-services": ("logic-outside-nodes", _new("src/pkg/services/conftest_rows.py")),
    "fixtures-folder-in-a-node": ("helper-module", _new(f"{NODE}/fixtures/calc.py")),
    "examples-folder": ("logic-outside-nodes", _new("src/pkg/examples/calc.py")),
    "docs-folder": ("logic-outside-nodes", _new("src/pkg/docs/calc.py")),
    "helper-in-a-nodes-tests-folder": ("helper-module", _new(f"{NODE}/tests/calc.py")),
    "tests-folder-below-scripts": ("logic-outside-nodes", _new("scripts/tests/calc.py")),
    "python-without-an-ending": ("logic-outside-nodes", _new("scripts/pick-rows", "#!/usr/bin/env python3\n" + LOGIC)),
    "pyw-file": ("logic-outside-nodes", _new("scripts/pick.pyw")),
    "shell-script": ("shell-script", _new("scripts/pick.sh", "#!/bin/bash\nfor r in $(cat rows); do echo $r; done\n")),
    "python-inside-yaml": ("embedded-python", _new(f"{NODE}/steps.yaml", "run: |\n  python - <<EOF\n" + textwrap.indent(LOGIC.strip(), "  ") + "\n  EOF\n")),
    "code_in_yaml-double-quoted-python-c": ("embedded-python", _new(f"{NODE}/commands.yaml", QUOTED_PROGRAM)),
    "code_in_yaml-single-quoted-python-c": ("embedded-python", _new(f"{NODE}/commands.yaml", SINGLE_QUOTED_PROGRAM)),
    "code_in_yaml-python-c-in-a-contract": ("embedded-python", lambda c: c.replace(f"{NODE}/contract.yaml", "takes rows\n", "takes rows\n" + QUOTED_PROGRAM)),
    "code_in_yaml-step-with-a-python-shell": ("embedded-python", _new(".github/workflows/x.yml", PYTHON_SHELL_STEP)),
    "code_in_yaml-program-written-then-run": ("embedded-python", _new(".github/workflows/x.yml", PROGRAM_WRITTEN_THEN_RUN)),
    "declared-class-with-an-empty-handle": ("handler-not-in-contract", _declared_with_an_empty_handle),
    "class-named-like-a-tag": ("helper-module", _new(UTIL, LOGIC + "\n\nclass sample:\n    pass\n")),
    "class-named-like-the-input-model": ("helper-module", _new(UTIL, LOGIC + "\n\nclass ModelA:\n    pass\n")),
    "empty-class-named-like-the-handler": ("helper-module", _new(UTIL, LOGIC + "\n\nclass HandlerA:\n    pass\n")),
    "working-class-named-like-the-handler-in-another-file": ("handler-not-in-contract", _new(UTIL, LOGIC + HANDLER)),
    "handler-name-in-another-folder": ("helper-module", _new(f"{NODE}/services/handler_calc.py", LOGIC + "\n\nclass HandlerA:\n    pass\n")),
    "growth-inside-one-line": ("helper-module", lambda c: c.replace(f"{NODE}/handlers/old_helper.py", "return rows[:1]", "return sorted({str(r).strip() for r in rows})[: max(1, len(rows))]")),
    "handler-renamed-to-a-helper": ("helper-module", _handler_becomes_a_helper),
    "handler-moved-out-of-its-node": ("logic-outside-nodes", lambda c: c.move(f"{NODE}/handlers/handler_a.py", "src/pkg/services/picker.py")),
    "function-in-except-importerror": ("helper-module", _new(f"{NODE}/handlers/util.py", "try:\n    import nothing_here\nexcept ImportError:\n" + _indented(LOGIC))),
    "function-in-else-of-an-import": ("logic-outside-nodes", _new(SERVICE, "try:\n    import json\nexcept ImportError:\n    json = None\nelse:\n" + _indented(LOGIC))),
    "function-in-finally-of-an-import": ("logic-outside-nodes", _new(SERVICE, "try:\n    import json\nfinally:\n" + _indented(LOGIC))),
    "lambda-handed-to-a-call": ("logic-outside-nodes", _new(SERVICE, "import functools\n\npick = functools.partial(lambda rows, n: sorted(rows)[:n], n=3)\n")),
    "module-level-work": ("logic-outside-nodes", _new(SERVICE, 'import pathlib\n\nROWS = sorted({p.read_text() for p in pathlib.Path(".").glob("*.txt")})\n')),
    "exec-of-a-string": ("logic-outside-nodes", _new(SERVICE, 'exec("""' + LOGIC + '""")\n')),
    "validator-that-starts-a-process": ("logic-in-data-shape", _new(f"{NODE}/models/model_b.py", WORKING_VALIDATOR)),
    "validator-name-on-a-module-function": ("logic-outside-nodes", _new(SERVICE, "from typing import no_type_check as field_validator\n\n\n@field_validator\n" + LOGIC.lstrip())),
    "name-guard-that-is-not-the-main-guard": ("logic-outside-nodes", _new(SERVICE, 'if __name__ != "":\n    exec(open("logic.txt").read())\n')),
    "link-to-a-file-with-logic": ("logic-outside-nodes", _link_to_logic),
}  # fmt: skip


@pytest.mark.parametrize("name", BREAKS)
def test_planted_break_is_refused(checkout: Checkout, name: str) -> None:
    rule, change = BREAKS[name]
    change(checkout)
    result = checkout.judge()
    assert (result.status, [f.rule for f in result.findings]) == ("failed", [rule])


def _second_handler(c: Checkout, text: str, entry: str = SECOND) -> None:
    c.write(f"{NODE}/handlers/handler_b.py", text)
    c.replace(f"{NODE}/contract.yaml", "class: HandlerA\n", entry)


def _handler_inherits_from_a_shared_runner(c: Checkout) -> None:
    c.git("checkout", "-q", "dev")
    c.write("src/pkg/projection/__init__.py", "from .runner import BaseRunner\n")
    c.write("src/pkg/projection/runner.py", HANDLER.replace("HandlerA", "BaseRunner"))
    c.commit()
    c.git("checkout", "-q", "-b", "runner")
    _second_handler(c, RUNNER)


def _handler_inherits_an_empty_handle(c: Checkout) -> None:
    c.write(
        "src/pkg/protocols/runner.py",
        "class BaseRunner:\n    def handle(self, request): ...\n",
    )
    _second_handler(c, RUNNER.replace("pkg.projection", "pkg.protocols.runner"))


RUNNER = "from pkg.projection import BaseRunner\n\n\nclass HandlerB(BaseRunner):\n    def topics(self):\n        return [1]\n"  # fmt: skip


def _helper_becomes_a_handler(c: Checkout) -> None:
    c.move(f"{NODE}/handlers/old_helper.py", f"{NODE}/handlers/handler_b.py")
    _second_handler(c, OLD + LOGIC + HANDLER.replace("HandlerA", "HandlerB"))


def _handler_renamed_with_its_contract(c: Checkout) -> None:
    c.move(f"{NODE}/handlers/handler_a.py", f"{NODE}/handlers/handler_pick.py")
    c.replace(f"{NODE}/contract.yaml", "handlers.handler_a", "handlers.handler_pick")


def _logic_moves_into_the_handler(c: Checkout) -> None:
    three = "def three(rows):\n    return [row for row in rows if row]\n"
    c.replace(f"{NODE}/handlers/old_helper.py", three, "")
    c.write(f"{NODE}/handlers/handler_a.py", HANDLER + "\n\n" + three)


HANDLER_B = HANDLER.replace("HandlerA", "HandlerB")
NAMED_B = "class: HandlerA\n  second: pkg.nodes.node_a_compute.handlers.handler_b:HandlerB\n"  # fmt: skip
INHERITS = "from pkg.nodes.node_a_compute.handlers.handler_a import HandlerA\n\n\nclass HandlerB(HandlerA):\n    def pick(self, rows):\n        return rows[:2]\n"  # fmt: skip
FIELD_CHECK = """
from dataclasses import dataclass


@dataclass(frozen=True)
class RowB:
    size: int

    def __post_init__(self) -> None:
        if self.size < 1:
            raise ValueError("size")
"""
FIELD_RULE = """
from pydantic import BaseModel, Field, field_validator


class ModelB(BaseModel):
    rows: list[str] = Field(default_factory=lambda: [])
    note: str | None = Field(default=None, exclude_if=lambda value: value is None)
    requests: int = 1

    @field_validator("rows")
    @classmethod
    def some(cls, value):
        if not value:
            raise ValueError("empty")
        return value
"""
ALLOWED: dict[str, Callable[[Checkout], None]] = {
    "code_in_yaml-prose-and-data-blocks": _new(f"{NODE}/commands.yaml", "notes: |\n  Takes rows for each run.\n  It returns them.\ndata: |\n  name: a\n  size: 3\n"),
    "code_in_yaml-prose-that-reads-as-a-block": _new(f"{NODE}/commands.yaml", "a: 'if unsure: skip'\nb: 'with care: slowly'\nc: 'while_away: yes'\nd: |\n  if possible:\n      retry\n"),
    "code_in_yaml-run-step-at-the-line-limit": _new(".github/workflows/x.yml", _workflow_step(20)),
    "code_in_yaml-python-shell-step-at-the-line-limit": _new(".github/workflows/x.yml", _workflow_step(20, PYTHON_SHELL, STRAIGHT_LINES)),
    "code_in_yaml-step-with-no-run-script": _new(".github/workflows/x.yml", "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@v4\n"),
    "code_in_yaml-long-list-under-a-run-key-outside-steps": _new(f"{NODE}/commands.yaml", "run: |\n" + "  echo row\n" * 30),
    "new-handler-named-by-class": lambda c: _second_handler(c, HANDLER_B + LOGIC),
    "new-handler-named-by-module-and-class": lambda c: _second_handler(c, HANDLER_B, NAMED_B),
    "handler-that-inherits-its-handle": lambda c: _second_handler(c, INHERITS),
    "handler-that-inherits-from-a-shared-runner": _handler_inherits_from_a_shared_runner,
    "handler-grown": _new(f"{NODE}/handlers/handler_a.py", HANDLER + LOGIC),
    "handler-renamed-with-its-contract": _handler_renamed_with_its_contract,
    "helper-becomes-a-declared-handler": _helper_becomes_a_handler,
    "logic-moves-into-the-handler": _logic_moves_into_the_handler,
    "contract-only": lambda c: c.replace(f"{NODE}/contract.yaml", "takes rows", "takes and gives rows"),
    "model-with-a-field-rule": _new(f"{NODE}/models/model_b.py", FIELD_RULE),
    "dataclass-that-checks-its-own-fields": _new(f"{NODE}/models/model_b.py", FIELD_CHECK),
    "top-tests-folder": _new("tests/helpers.py"),
    "a-nodes-own-test": _new(f"{NODE}/tests/test_a.py"),
    "helper-shrinks": lambda c: c.replace(f"{NODE}/handlers/old_helper.py", "    total = 0\n    for row in rows:\n        total += row\n    return total", "    return sum(rows)"),
    "helper-repaired-at-its-size": lambda c: c.replace(f"{NODE}/handlers/old_helper.py", "rows[:1]", "rows[:2]"),
    "helper-gains-types-and-comments": lambda c: c.replace(f"{NODE}/handlers/old_helper.py", "def one(rows):", "# why\ndef one(rows: list[str]) -> list[str]:"),
    "helper-moved-unchanged": lambda c: c.move(f"{NODE}/handlers/old_helper.py", f"{NODE}/handlers/util.py"),
    "helper-deleted": lambda c: (c.root / f"{NODE}/handlers/old_helper.py").unlink(),
    "guarded-import": _new(SERVICE, "try:\n    import json\nexcept ImportError:\n    json = None\n"),
    "workflow-without-python": _new(".github/workflows/x.yml", "name: x\nrun: python -m pkg\n"),
    "code_in_yaml-quoted-python-c-of-plain-statements": _new(f"{NODE}/commands.yaml", 'check_value: "python -c \'import pkg\\nprint(pkg)\'"\n'),
    "code_in_yaml-shell-step-that-is-not-python": _new(".github/workflows/x.yml", "jobs:\n  a:\n    steps:\n      - shell: bash\n        run: echo done\n"),
}  # fmt: skip


VERDICT = "class HandlerVerdict:\n    def handle(self, rows):\n        return [r for r in rows if r]\n"
PROTOCOL = "from typing import Protocol\n\n\nclass ProtocolVerdict(Protocol):\n    def handle(self, rows): ...\n"
TAKES_IT = """\
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from pkg.nodes.node_a_compute.protocols.protocol_verdict import ProtocolVerdict


class HandlerB:
    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, rows):
        verdict: ProtocolVerdict = self._container.get_service(ProtocolVerdict)
        return verdict.handle(rows)
"""
IMPORTS_IT = TAKES_IT.replace(
    "protocols.protocol_verdict", "handlers.handler_verdict"
).replace("ProtocolVerdict", "HandlerVerdict")


def _dependency_gate(path: str, source: str) -> list[str | None]:
    """The findings of omnibase_core's handler-di-gate, under its own rules, on one module."""
    rows = yaml.safe_load(
        (
            resources.files("omnibase_core.validation")
            / "contracts"
            / "handler_di.validation.yaml"
        ).read_text("utf-8")
    )["validation"]["rules"]
    rules = {row["rule_id"]: ModelValidatorRule.model_validate(row) for row in rows}
    fact = ModelHandlerDiModuleFact(posix_path=path, source=source)
    return [issue.rule_name for issue in check_module(fact, rules)]


@pytest.mark.parametrize(
    ("caller", "refused_by_the_dependency_gate"),
    [(TAKES_IT, []), (IMPORTS_IT, ["sibling_handler_import"])],
    ids=["takes-it-by-protocol", "imports-it"],
)
def test_logic_two_handlers_share_has_a_form_both_gates_accept(
    checkout: Checkout, caller: str, refused_by_the_dependency_gate: list[str]
) -> None:
    _second_handler(checkout, caller, SECOND + "  third: {class: HandlerVerdict}\n")
    files = {
        f"{NODE}/handlers/handler_verdict.py": VERDICT,
        f"{NODE}/protocols/protocol_verdict.py": PROTOCOL,
    }
    for path, text in files.items():
        checkout.write(path, text)
        assert _dependency_gate(path, text) == []
    assert checkout.judge().findings == []
    assert (
        _dependency_gate(f"{NODE}/handlers/handler_b.py", caller)
        == refused_by_the_dependency_gate
    )


def test_a_handler_that_inherits_an_empty_handle_is_refused(checkout: Checkout) -> None:
    _handler_inherits_an_empty_handle(checkout)
    assert [f.rule for f in checkout.judge().findings] == ["helper-module"]


@pytest.mark.parametrize("name", ALLOWED)
def test_planted_form_is_accepted(checkout: Checkout, name: str) -> None:
    ALLOWED[name](checkout)
    assert [f.message for f in checkout.judge().findings] == []


def test_code_in_yaml_that_the_base_already_holds_may_stay(checkout: Checkout) -> None:
    checkout.git("checkout", "-q", "dev")
    checkout.write(f"{NODE}/commands.yaml", QUOTED_PROGRAM + "other: 1\n")
    checkout.commit()
    checkout.git("checkout", "-q", "-b", "edits")
    checkout.replace(f"{NODE}/commands.yaml", "other: 1", "other: 2")
    assert [f.message for f in checkout.judge().findings] == []


@pytest.mark.parametrize(
    ("lines", "refused"), [(30, []), (25, []), (31, ["shell-script"])]
)
@pytest.mark.parametrize(
    ("keys", "line"),
    [("", "echo row{n}"), (PYTHON_SHELL, STRAIGHT_LINES)],
    ids=["shell", "python-shell"],
)
def test_code_in_yaml_long_run_step_of_the_base_may_only_shrink(
    checkout: Checkout, keys: str, line: str, lines: int, refused: list[str]
) -> None:
    path = ".github/workflows/x.yml"
    checkout.git("checkout", "-q", "dev")
    checkout.write(path, "name: a\n" + _workflow_step(30, keys, line))
    checkout.commit()
    checkout.git("checkout", "-q", "-b", "edits")
    checkout.write(path, "name: b\n" + _workflow_step(lines, keys, line))
    assert [f.rule for f in checkout.judge().findings] == refused


def test_a_change_cannot_loosen_the_policy_that_judges_it(checkout: Checkout) -> None:
    own = (Path(__file__).resolve().parents[3] / FACTS_CONTRACT).read_text("utf-8")
    checkout.git("checkout", "-q", "dev")
    checkout.write(FACTS_CONTRACT, own)
    checkout.commit()
    checkout.git("checkout", "-q", "-b", "loosens")
    checkout.replace(
        FACTS_CONTRACT, "ignored_dirs: [tests]", "ignored_dirs: [tests, src]"
    )
    checkout.write(SERVICE, LOGIC)
    assert [f.rule for f in checkout.judge().findings] == ["logic-outside-nodes"]
