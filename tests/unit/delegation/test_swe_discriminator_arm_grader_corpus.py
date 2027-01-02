# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Offline coverage of SWE arm execution, the hard floor, and corpus loading."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.delegation.swe_discriminator import grader
from omnimarket.delegation.swe_discriminator.corpus import load_corpus
from omnimarket.delegation.swe_discriminator.models import (
    EnumRouting,
    ModelCall,
    ModelSweDiscriminatorRuntimeConfig,
    SweTask,
)

_ADD = "def add(a, b):\n    return a + b + OFFSET"
_DOUBLE = "def double(value):\n    return value * 2"
_PLAN = '[{"slice_id": "sum", "instruction": "Implement add", "produces": ["add"]}]'


@pytest.fixture
def task() -> SweTask:
    return SweTask(
        task_id="arithmetic",
        level=1,
        source_pr="#1",
        source_sha="deadbeef",
        task_text="Fix add and double to implement arithmetic.",
        context_code="def add(a, b): return 0\ndef double(value): return 0",
        grader_preamble="OFFSET = 1",
        held_back_asserts="assert add(2, 3) == 6\nassert double(4) == 8",
        required_defs=["add", "double"],
    )


def _call(
    role: str,
    content: str,
    *,
    cost: float = 0.0,
    latency: int = 0,
    error: str = "",
    status: int = 200,
) -> ModelCall:
    return ModelCall(
        role=role,
        tier="fake",
        model_name="offline",
        endpoint_label="offline",
        prompt_chars=0,
        content=content,
        cost_usd=cost,
        latency_ms=latency,
        error=error,
        http_status=status,
    )


class _FakeChat:
    def __init__(self) -> None:
        self.responses: list[ModelCall] = []
        self.requests: list[
            tuple[EnumRouting, str, str, ModelSweDiscriminatorRuntimeConfig | None]
        ] = []

    def __call__(
        self,
        tier: EnumRouting,
        prompt: str,
        *,
        role: str,
        runtime_config: ModelSweDiscriminatorRuntimeConfig | None = None,
    ) -> ModelCall:
        self.requests.append((tier, prompt, role, runtime_config))
        assert self.responses, "unexpected extra model call"
        response = self.responses.pop(0)
        assert response.role == role
        return response


@pytest.mark.parametrize(
    ("code", "required", "expected"),
    [
        ("", [], []),
        ("", ["add", "Box"], ["add", "Box"]),
        ("async def add(a, b): pass\nclass Box: pass", ["add", "Box"], []),
        ("def addition(): pass\nclass Boxed: pass", ["add", "Box"], ["add", "Box"]),
        ("add = lambda: 1", ["add"], ["add"]),
        ("def add(): pass", ["double", "add", "Box"], ["double", "Box"]),
        ("def aXb(): pass", ["a.b"], ["a.b"]),
    ],
)
def test_missing_defs(code: str, required: list[str], expected: list[str]) -> None:
    assert grader.missing_defs(code, required) == expected


@pytest.mark.parametrize(
    ("artifact", "detail"),
    [
        ("", "no code recovered from artifact (empty/truncated)"),
        ("<think>unfinished", "no code recovered from artifact (empty/truncated)"),
        (_ADD, "artifact missing required defs: ['double']"),
    ],
)
def test_grade_floor_rejects_before_execution(
    task: SweTask, monkeypatch: pytest.MonkeyPatch, artifact: str, detail: str
) -> None:
    def forbidden(*args: object, **kwargs: object) -> tuple[bool, str]:
        pytest.fail("empty or incomplete artifacts must not execute")

    monkeypatch.setattr(grader, "run_code_asserts", forbidden)
    assert grader.grade_floor(task, artifact) == (False, detail)


@pytest.mark.parametrize("fenced", [False, True])
def test_grade_floor_passes_with_preamble_and_held_back_asserts(
    task: SweTask, fenced: bool
) -> None:
    code = f"{_ADD}\n\n{_DOUBLE}"
    artifact = f"```python\n{code}\n```" if fenced else code
    assert grader.grade_floor(task, artifact) == (True, "asserts passed")


@pytest.mark.parametrize(
    ("code", "failure"),
    [
        (f"def add(a, b): return 0\n{_DOUBLE}", "AssertionError"),
        (
            f"def add(a, b):\n    raise ValueError('bad arithmetic')\n{_DOUBLE}",
            "ValueError: bad arithmetic",
        ),
        (f"def add(a, b)\n    return a + b\n{_DOUBLE}", "SyntaxError"),
    ],
)
def test_grade_floor_fails_execution(task: SweTask, code: str, failure: str) -> None:
    passed, detail = grader.grade_floor(task, code)
    assert not passed
    assert detail.startswith("asserts failed:")
    assert failure in detail


def test_grade_floor_passes_executor_arguments(
    task: SweTask, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = f"{_ADD}\n{_DOUBLE}"

    def executor(
        candidate: str, *, entrypoint: str | None, asserts: str, timeout_s: float
    ) -> tuple[bool, str]:
        assert candidate == f"{task.grader_preamble}\n{code}"
        assert entrypoint is None
        assert asserts == task.held_back_asserts
        assert timeout_s == 20.0
        return False, "offline executor detail"

    monkeypatch.setattr(grader, "run_code_asserts", executor)
    assert grader.grade_floor(task, f"```python\n{code}\n```") == (
        False,
        "offline executor detail",
    )


def test_load_default_smoke_corpus() -> None:
    tasks = load_corpus()
    assert [task.task_id for task in tasks] == [
        "OMN-13964-create-ticket-field",
        "OMN-13816-state-coverage-ast",
    ]
    assert [task.level for task in tasks] == [1, 3]
    assert [task.required_defs for task in tasks] == [
        ["ModelCreateTicketRequest", "ModelCreateTicketResult"],
        ["_state_covered"],
    ]
    assert all(isinstance(task, SweTask) for task in tasks)
    assert all(task.context_code and task.held_back_asserts for task in tasks)


def test_load_custom_corpus(task: SweTask, tmp_path: Path) -> None:
    path = tmp_path / "corpus.yaml"
    path.write_text(yaml.safe_dump({"tasks": [task.model_dump()]}))
    assert load_corpus(path) == [task]


def test_load_corpus_rejects_bad_row(task: SweTask, tmp_path: Path) -> None:
    path = tmp_path / "corpus.yaml"
    bad_row = task.model_dump()
    bad_row["level"] = 5
    path.write_text(yaml.safe_dump({"tasks": [task.model_dump(), bad_row]}))
    with pytest.raises(ValidationError) as exc:
        load_corpus(path)
    assert [(error["loc"], error["type"]) for error in exc.value.errors()] == [
        (("level",), "less_than_equal")
    ]
