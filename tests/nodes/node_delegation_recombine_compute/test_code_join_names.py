# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Joined code parts are checked by name before any module is written (OMN-28244 AC3)."""

from __future__ import annotations

import ast

import pytest

from omnimarket.models.model_code_job import ModelCodeSource
from omnimarket.models.model_delegation_split_recombine import (
    ModelDelegationRecombineRequest,
    ModelDelegationRecombineResult,
    ModelDelegationUnitAnswer,
)
from omnimarket.nodes.node_delegation_recombine_compute import (
    HandlerDelegationRecombine,
)

pytestmark = pytest.mark.unit

BASE = '''"""Module."""

from __future__ import annotations

LIMITS = (1, 2)


def keep() -> int:
    return 1


class Worker:
    """Doc."""

    def handle(self) -> int:
        return 0


__all__ = ["Worker"]
'''


def join(
    *parts: tuple[tuple[str, ...], str],
    declared: tuple[str, ...] | None = None,
    base: str = BASE,
) -> ModelDelegationRecombineResult:
    owned = tuple(name for names, _ in parts for name in names)
    return HandlerDelegationRecombine().handle(
        ModelDelegationRecombineRequest(
            task_id="job",
            task_class="code_generation",
            declared_names=declared or owned,
            base_sources=(ModelCodeSource(path="src/m.py", source=base),),
            answers=tuple(
                ModelDelegationUnitAnswer(
                    unit_id=f"job:{position}",
                    position=position,
                    answer=answer,
                    owned_names=names,
                    path="src/m.py",
                )
                for position, (names, answer) in enumerate(parts)
            ),
        )
    )


HELPER = "import os\n\n\ndef helper() -> str:\n    return os.sep\n"
METHOD = "class Worker:\n    def handle(self) -> str:\n        return helper()\n"


def test_code_join_names_writes_the_module_whole() -> None:
    result = join((("helper",), HELPER), (("Worker.handle",), METHOD))
    assert result.status == "joined"
    assert result.refusals == ()
    (module,) = result.modules
    tree = ast.parse(module.source)
    assert module.path == "src/m.py"
    assert "import os" in module.source
    assert [n.name for n in tree.body if isinstance(n, ast.FunctionDef)] == [
        "keep",
        "helper",
    ]
    (worker,) = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    assert [n.name for n in worker.body if isinstance(n, ast.FunctionDef)] == ["handle"]
    assert "return helper()" in module.source
    assert '"""Doc."""' in module.source
    assert module.source.rstrip().endswith('__all__ = ["Worker"]')


def test_code_join_names_takes_a_method_returned_outside_its_class() -> None:
    result = join((("Worker.handle",), "def handle(self) -> int:\n    return 5\n"))
    assert result.status == "joined"
    (module,) = result.modules
    assert "    def handle(self) -> int:\n        return 5\n" in module.source


def test_code_join_names_refuses_a_missing_name_with_part_and_name() -> None:
    result = join(
        (("helper",), HELPER),
        (("other",), "x = 1\n"),
    )
    assert result.status == "refused"
    assert result.modules == ()
    assert [(r.unit_id, r.name, r.reason) for r in result.refusals] == [
        ("job:1", "other", "missing_name")
    ]


def test_code_join_names_refuses_a_declared_name_no_part_owns() -> None:
    result = join((("helper",), HELPER), declared=("helper", "orphan"))
    assert result.status == "refused"
    assert [(r.name, r.reason) for r in result.refusals] == [("orphan", "missing_name")]


def test_code_join_names_refuses_a_name_owned_by_another_part() -> None:
    result = join(
        (("helper",), HELPER),
        (("other",), "def other() -> None:\n    return None\n\n\n" + HELPER),
    )
    assert result.status == "refused"
    assert result.modules == ()
    assert [
        (r.unit_id, r.name, r.reason, r.owner_unit_id) for r in result.refusals
    ] == [("job:1", "helper", "foreign_name", "job:0")]


def test_code_join_names_ignores_an_unchanged_restatement() -> None:
    restated = "def keep() -> int:\n    return 1\n"
    result = join(
        (("keep",), "def keep() -> int:\n    return 2\n"),
        (("helper",), restated + "\n\n" + HELPER),
    )
    assert result.status == "joined"
    (module,) = result.modules
    assert module.source.count("def keep()") == 1
    assert "def keep() -> int:\n    return 2\n" in module.source


def test_code_join_names_refuses_two_different_unowned_definitions() -> None:
    result = join(
        (("helper",), HELPER + "\n\nEXTRA = 1\n"),
        (("other",), "EXTRA = 2\n\n\ndef other() -> None:\n    return None\n"),
    )
    assert result.status == "refused"
    assert [(r.unit_id, r.name, r.reason) for r in result.refusals] == [
        ("job:1", "EXTRA", "conflicting_name")
    ]


def test_code_join_names_refuses_an_answer_that_does_not_parse() -> None:
    result = join((("helper",), "def helper(:\n"))
    assert result.status == "refused"
    assert [r.reason for r in result.refusals] == ["unparsable_answer"]


def test_code_join_names_builds_a_new_module() -> None:
    result = join((("helper",), HELPER), base="")
    assert result.status == "joined"
    ast.parse(result.modules[0].source)


def test_code_join_names_leaves_a_plain_join_unchanged() -> None:
    result = HandlerDelegationRecombine().handle(
        ModelDelegationRecombineRequest(
            task_id="job",
            task_class="code_generation",
            answers=(
                ModelDelegationUnitAnswer(unit_id="a", position=0, answer="one"),
                ModelDelegationUnitAnswer(unit_id="b", position=1, answer="two"),
            ),
        )
    )
    assert (result.status, result.answer, result.modules) == (
        "joined",
        "one\n\ntwo",
        (),
    )
