# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runner says passed only for a check that ran and passed (OMN-28423)."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.function_generation import (
    EnumCheckFailure,
    EnumGenerationLevel,
    ModelTestRunCompleted,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_test_overlay import (
    ModelFunctionGenerationTestOverlay,
)
from omnimarket.nodes.node_function_generation_test_effect import overlay
from omnimarket.nodes.node_function_generation_test_effect.handlers import (
    HandlerFunctionGenerationTest,
)

_CONTRACT = yaml.safe_load(
    (Path(overlay.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
)

_TESTS = """import pytest

import module


def test_one() -> None:
    assert module.double(2) == 4


def test_two() -> None:
    assert module.double(3) == 6
"""


def _run(
    module: str,
    *,
    test: str = _TESTS,
    limit: int | None = 60,
    joined: str = "",
    check_ids: tuple[str, ...] = ("one", "two"),
) -> ModelTestRunCompleted:
    stored = (
        None
        if limit is None
        else ModelFunctionGenerationTestOverlay(test_timeout_seconds=limit)
    )
    return HandlerFunctionGenerationTest(time_limit=lambda: stored).handle(
        ModelTestRunRequest(
            correlation_id=uuid4(),
            run_id=uuid4(),
            contract_hash="h",
            level=EnumGenerationLevel.FUNCTION,
            item="double",
            module_source=module,
            test_source=test,
            check_ids=check_ids,
            joined_source=joined,
        )
    )


def _passed(out: ModelTestRunCompleted) -> dict[str, bool]:
    assert out.unrun == ""
    return {r.check_id: r.passed for r in out.results}


def test_right_and_half_right_modules_are_told_apart() -> None:
    assert _passed(_run("def double(x):\n    return x * 2\n")) == {
        "one": True,
        "two": True,
    }
    half = _run("def double(x):\n    return 4\n")
    assert _passed(half) == {"one": True, "two": False}
    assert "assert 4 == 6" in half.results[1].error


def test_a_skipped_check_is_not_passed() -> None:
    out = _run("import pytest\n\ndef double(x):\n    pytest.skip('no')\n")
    assert _passed(out) == {"one": False, "two": False}
    assert "did not run" in out.results[0].error


def test_a_check_absent_from_the_report_is_not_passed() -> None:
    out = _run("def double(x):\n    return x * 2\n", check_ids=("one", "three"))
    assert _passed(out) == {"one": True, "three": False}


def test_a_timeout_fails_every_check() -> None:
    out = _run("def double(x):\n    while True:\n        pass\n", limit=5)
    assert _passed(out) == {"one": False, "two": False}
    assert "timed out" in out.results[0].error


def test_a_module_that_does_not_import_fails_every_check() -> None:
    out = _run("import no_such_module_here\n")
    assert _passed(out) == {"one": False, "two": False}
    assert "no_such_module_here" in out.results[0].error


def test_a_crash_fails_every_check() -> None:
    out = _run("import os\n\ndef double(x):\n    os._exit(0)\n")
    assert _passed(out) == {"one": False, "two": False}


def test_the_process_gets_an_empty_environment() -> None:
    test = (
        "import os\n\ndef test_one() -> None:\n"
        "    assert set(os.environ) <= {'LC_CTYPE', 'PYTEST_CURRENT_TEST', 'PYTEST_VERSION'}, sorted(os.environ)\n"
    )
    assert _passed(_run("", test=test, check_ids=("one",))) == {"one": True}


def test_joined_tests_run_against_the_joined_module() -> None:
    test = "import joined\n\ndef test_one() -> None:\n    assert joined.f() == 1\n"
    out = _run("", test=test, joined="def f():\n    return 1\n", check_ids=("one",))
    assert _passed(out) == {"one": True}


def test_an_unread_time_limit_leaves_the_tests_unrun() -> None:
    out = _run("", limit=None)
    assert out.results == ()
    assert "unread" in out.unrun
    assert overlay.load_time_limit(environ={}) is None


_MARKED = """import module


def test_one() -> None:
    try:
        module.double(2)
    except ValueError:
        pass
    else:
        raise AssertionError('[check one] double did not raise ValueError')


def test_two() -> None:
    result = module.double(3)
    assert result == 6, f'[check two] double returned {result}'
"""


@pytest.mark.parametrize(
    ("module", "limit", "kind"),
    [
        ("def double(x):\n    return 0\n", 60, EnumCheckFailure.ASSERTION),
        ("def double(x):\n    return missing\n", 60, EnumCheckFailure.ERROR),
        ("def double(x):\n    raise KeyError(x)\n", 60, EnumCheckFailure.ERROR),
        ("import no_such_module_here\n", 60, EnumCheckFailure.ERROR),
        (
            "def double(x):\n    while True:\n        pass\n",
            5,
            EnumCheckFailure.TIMEOUT,
        ),
    ],
    ids=["assertion", "missing_name", "crash", "no_import", "timeout"],
)
def test_the_kind_of_a_failure_is_typed(
    module: str, limit: int, kind: EnumCheckFailure
) -> None:
    out = _run(module, test=_MARKED, limit=limit)
    assert [r.failure for r in out.results] == [kind, kind]


def test_the_answer_topic_is_the_declared_one() -> None:
    declared = {e["event_type"]: e["topic"] for e in _CONTRACT["published_events"]}
    out = _run("", limit=None)
    assert declared[type(out).__name__.removeprefix("Model")] == (
        "onex.evt.omnimarket.function-generation-test-run-completed.v1"
    )
    assert _CONTRACT["event_bus"]["publish_topics"] == list(declared.values())


def test_an_abnormal_end_gives_no_check_the_error_of_another() -> None:
    test = (
        "def test_one() -> None:\n    raise AssertionError('MARKER-A')\n\n\n"
        "def test_two() -> None:\n    raise KeyboardInterrupt\n"
    )
    out = _run("", test=test)
    by_id = {r.check_id: r for r in out.results}
    assert not by_id["two"].passed
    assert "did not run to the end" in by_id["two"].error
    assert "MARKER-A" not in by_id["two"].error
