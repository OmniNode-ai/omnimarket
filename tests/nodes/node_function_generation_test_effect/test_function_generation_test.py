# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runner says passed only for a check that ran and passed (OMN-28423)."""

from __future__ import annotations

import configparser
import tomllib
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.function_generation import (
    TYPE_CHECK,
    EnumCheckFailure,
    EnumGenerationLevel,
    ModelTestRunCompleted,
    ModelTestRunRequest,
    ModelTypeIdentity,
    sources_digest,
)
from omnimarket.models.overlay_documents.model_function_generation_test_overlay import (
    ModelFunctionGenerationTestOverlay,
)
from omnimarket.nodes import node_function_generation_test_effect as node_package
from omnimarket.nodes.node_function_generation_test_effect.handlers import (
    HandlerFunctionGenerationTest,
)
from omnimarket.nodes.node_function_generation_test_effect.handlers import (
    handler_function_generation_test as overlay,
)
from omnimarket.nodes.node_function_generation_test_effect.handlers import (
    handler_function_generation_test as type_check,
)

_CONTRACT = yaml.safe_load(
    (Path(node_package.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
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


# AC16: the strict type check runs on the sources of the request, with the repository's settings.
def _types(*sources: str, limit: int | None = 90) -> ModelTestRunCompleted:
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
            module_source="",
            test_source="",
            check_ids=(TYPE_CHECK,),
            type_sources=sources,
        )
    )


_GOOD = "def double(x: int) -> int:\n    return x * 2\n"
_BAD = "def double(x: int) -> int:\n    bad: str = x\n    return x * 2\n"


@pytest.mark.parametrize(
    ("sources", "passed"),
    [((_GOOD,), True), ((_BAD,), False), ((_GOOD, _BAD), False)],
)
def test_types_are_stated_and_checked_strictly(
    sources: tuple[str, ...], passed: bool
) -> None:
    out = _types(*sources)
    (result,) = out.results
    assert (out.unrun, result.check_id, result.passed) == ("", TYPE_CHECK, passed)
    identity = ModelTypeIdentity.model_validate_json(result.detail)
    assert identity.sources == sources_digest(sources)
    assert identity.tool.startswith("mypy ")
    assert passed or "Incompatible types" in result.error


def test_types_are_stated_and_checked_or_not_judged_without_mypy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = type_check.importlib.util.find_spec
    monkeypatch.setattr(
        type_check.importlib.util,
        "find_spec",
        lambda name: None if name == "mypy" else found(name),
    )
    out = _types(_BAD)
    assert out.results == ()
    assert "mypy is not installed" in out.unrun


def test_types_are_stated_and_checked_or_not_judged_when_mypy_gives_no_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(type_check, "SETTINGS", "[mypy]\nplugins = no_such_plugin\n")
    out = _types(_GOOD)
    assert out.results == ()
    assert "without a verdict" in out.unrun


def test_types_are_stated_and_checked_by_a_package_that_brings_its_checker() -> None:
    root = Path(__file__).parents[3]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    declared = [d for d in project["project"]["dependencies"] if d.startswith("mypy")]
    developed = [
        d
        for d in project["dependency-groups"]["dev"]
        if isinstance(d, str) and d.startswith("mypy")
    ]
    assert declared == developed
    assert len(declared) == 1


def test_types_are_stated_and_checked_with_the_repository_settings() -> None:
    root = Path(__file__).parents[3]
    tool = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["tool"]
    used = configparser.ConfigParser()
    used.read_string(type_check.SETTINGS)
    assert used.getboolean("mypy", "strict") is tool["mypy"]["strict"]
    assert used.get("mypy", "python_version") == tool["mypy"]["python_version"]
    assert used.get("mypy", "plugins").split(",") == tool["mypy"]["plugins"]
    assert {k: used.getboolean("pydantic-mypy", k) for k in used["pydantic-mypy"]} == (
        tool["pydantic-mypy"]
    )


def test_type_identity_covers_defining_files_before_an_import_is_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = tmp_path / "status_source.py"
    module.write_text("class Status: ...\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    modules = ("status_source",)
    before = type_check._revisions(_GOOD, modules)
    repaired = "from status_source import Status\n" + _GOOD
    assert type_check._revisions(repaired, modules) == before
    module.write_text("class Status: value: int\n", encoding="utf-8")
    assert type_check._revisions(repaired, modules) != before
