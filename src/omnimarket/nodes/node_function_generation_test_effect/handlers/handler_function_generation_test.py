# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerFunctionGenerationTest: run one level's test file against one module (OMN-28423).

EFFECT, Definition-B: ``handle(ModelTestRunRequest) -> ModelTestRunCompleted``. Exemplar:
``node_codegen_handler_test_effect`` (scratch folder, separate process, no inherited environment).

The code a model wrote is untrusted: the process gets an empty environment and runs in its own process group, which
is killed at the stored time limit. The node's pod is expected to hold no credential and no token.

Every check id gets exactly one result, and only a test case that ran and did not fail is passed:

* failed (the module's fault): a case that failed, errored, was skipped or is absent from the report; a module that
  cannot be imported; a process that crashed, ended with another exit code or passed the time limit.
* unrun (the runner's fault, so no verdict on the code): the time limit is unread, pytest is not installed, or the
  folder or the process could not be made.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import importlib.util
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from functools import cache
from importlib.machinery import PathFinder
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.function_generation import (
    TYPE_CHECK,
    EnumCheckFailure,
    ModelCaseObservation,
    ModelCheckResult,
    ModelTestRunCompleted,
    ModelTestRunRequest,
    ModelTypeIdentity,
    failure_of,
    sources_digest,
)
from omnimarket.models.overlay_documents.model_function_generation_test_overlay import (
    ModelFunctionGenerationTestOverlay,
)

# --- moved from type_check.py ---

SETTINGS = """[mypy]
strict = True
plugins = pydantic.mypy
python_version = 3.12
namespace_packages = True
explicit_package_bases = True

[pydantic-mypy]
init_forbid_extra = True
init_typed = False
warn_required_dynamic_aliases = True
warn_untyped_fields = True
"""
_TARGET = "artifact.py"


class TypeCheckNotRunError(RuntimeError):
    """The check did not judge the sources."""


@cache
def _dependency_cache() -> tempfile.TemporaryDirectory[str]:
    """What mypy read of installed packages, kept for the life of the process."""
    return tempfile.TemporaryDirectory(prefix="function_generation_mypy_")


def _tool() -> str:
    if importlib.util.find_spec("mypy") is None:
        raise TypeCheckNotRunError("mypy is not installed where the runner runs")
    from mypy.version import __version__

    return f"mypy {__version__}"


def _errors_of(source: str, limit_seconds: int) -> str:
    """The error lines of one source, empty when it passes."""
    with tempfile.TemporaryDirectory(prefix="function_generation_types_") as tmp:
        root = Path(tmp)
        (root / "mypy.ini").write_text(SETTINGS, encoding="utf-8")
        (root / _TARGET).write_text(source, encoding="utf-8", errors="replace")
        try:
            done = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-m",
                    "mypy",
                    "--config-file=mypy.ini",
                    f"--cache-dir={_dependency_cache().name}",
                    "--no-error-summary",
                    "--no-color-output",
                    _TARGET,
                ],
                cwd=root,
                env={},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
                timeout=limit_seconds,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TypeCheckNotRunError(f"mypy did not run: {exc}") from exc
    found = [
        line
        for line in done.stdout.splitlines()
        if line.startswith(f"{_TARGET}:") and ": error:" in line
    ]
    if done.returncode == 0:
        return ""
    if not found:
        raise TypeCheckNotRunError(
            f"mypy exit {done.returncode} without a verdict: "
            f"{(done.stdout + done.stderr).strip()[-300:]}"
        )
    return "\n".join(found)


def _module_files(name: str) -> list[Path]:
    """The source files of one module, found without importing it or a parent."""
    parts = name.split(".")
    spec = importlib.util.find_spec(parts[0])
    for end in range(2, len(parts) + 1):
        if spec is None:
            break
        spec = PathFinder.find_spec(
            ".".join(parts[:end]), spec.submodule_search_locations
        )
    if spec is None or spec.origin is None:
        return []
    origin = Path(spec.origin)
    if spec.submodule_search_locations is not None:
        # A package may hand on a type defined in a module under it.
        return sorted(origin.parent.rglob("*.py"))
    return [origin] if origin.is_file() else []


def _revisions(source: str, defining: tuple[str, ...] = ()) -> str:
    """Pin the same files before and after a reachable type is imported."""
    names = set(defining)
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    importlib.invalidate_caches()
    digest = hashlib.sha256()
    for name in sorted(names):
        digest.update(name.encode("utf-8"))
        for path in _module_files(name):
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def check_types(
    sources: tuple[str, ...], limit_seconds: int, defining: tuple[str, ...] = ()
) -> ModelCheckResult:
    """One result for all sources, bound to them, the settings and the tool version."""
    tool = _tool()
    errors = "\n".join(e for s in sources if (e := _errors_of(s, limit_seconds)))
    identity = ModelTypeIdentity(
        sources=sources_digest(sources),
        settings=hashlib.sha256(SETTINGS.encode("utf-8")).hexdigest(),
        tool=tool,
        # The last source is the assembled one, with the run's own import lines.
        modules=_revisions(sources[-1], defining),
    )
    return ModelCheckResult(
        check_id=TYPE_CHECK,
        passed=not errors,
        error=errors,
        detail=identity.model_dump_json(),
    )


# --- moved from overlay.py ---

NODE_NAME = "node_function_generation_test_effect"


def load_time_limit(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelFunctionGenerationTestOverlay | None:
    try:
        return load_store_setting(
            NODE_NAME, ModelFunctionGenerationTestOverlay, environ, store=store
        )
    except NodeOverlayError:
        return None


# --- the handler ---

_TEST_FILE = "test_checks.py"
_REPORT = "junit.xml"
_RAN_TO_THE_END = (0, 1)


def _all_failed(
    request: ModelTestRunRequest,
    error: str,
    failure: EnumCheckFailure = EnumCheckFailure.ERROR,
) -> tuple[ModelCheckResult, ...]:
    return tuple(
        ModelCheckResult(
            check_id=c,
            passed=False,
            error=error,
            failure=failure,
            observation_missing="the tests did not run to a verdict of one case",
        )
        for c in request.check_ids
    )


def _run_pytest(root: Path, limit_seconds: int) -> int | None:
    """The exit code of one run, or None when it passed the time limit."""
    process = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "pytest",
            _TEST_FILE,
            "-q",
            "-c",
            "pytest.ini",
            "--rootdir=.",
            "-p",
            "no:cacheprovider",
            f"--junitxml={_REPORT}",
        ],
        cwd=root,
        env={},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        return process.wait(timeout=limit_seconds)
    except subprocess.TimeoutExpired:
        return None
    finally:
        # Also ends what the tested code started and left behind.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def _case_error(case: ElementTree.Element) -> str | None:
    """Why this case is not passed, or None when it ran and passed."""
    for child in case:
        if child.tag in ("failure", "error"):
            message = child.get("message", "")
            detail = (child.text or "").strip().splitlines()
            return "\n".join([message, *detail[-3:]]).strip() or child.tag
        if child.tag == "skipped":
            return f"did not run: skipped {child.get('message', '')}".strip()
    return None


def _said(case: ElementTree.Element) -> str:
    """What the case itself raised; the traceback under it quotes the test's own source."""
    return " ".join(
        child.get("message", "") for child in case if child.tag in ("failure", "error")
    )


def _asserted_by_the_test(case: ElementTree.Element) -> bool:
    """Whether an assertion of the test file itself failed: where it arose, not what it says."""
    where = rf"{re.escape(_TEST_FILE)}:\d+: AssertionError"
    for child in case:
        if child.tag == "failure":
            lines = (child.text or "").strip().splitlines()
            return bool(lines) and re.fullmatch(where, lines[-1]) is not None
    return False


def _grade(
    request: ModelTestRunRequest, report: Path, exit_code: int
) -> tuple[ModelCheckResult, ...]:
    try:
        cases = list(ElementTree.parse(report).getroot().iter("testcase"))
    except (OSError, ElementTree.ParseError):
        return _all_failed(request, f"crashed without a report (exit {exit_code})")
    errors: dict[str, list[str | None]] = {}
    said_by: dict[str, str] = {}
    details = {
        case.get("name", ""): prop.get("value", "")
        for case in cases
        for prop in case.iter("property")
        if prop.get("name", "") != "observation"
    }
    observations = {
        case.get("name", ""): prop.get("value", "")
        for case in cases
        for prop in case.iter("property")
        if prop.get("name", "") == "observation"
    }
    for case in cases:
        name = case.get("name", "")
        errors.setdefault(name, []).append(_case_error(case))
        if _asserted_by_the_test(case):
            said_by[name] = said_by.get(name, "") + _said(case)
    if exit_code not in _RAN_TO_THE_END:
        # Only what no check raised, such as a failed import: a check's own text would be read as another's.
        own = {f"test_{c}" for c in request.check_ids}
        said = next(
            (e for name, es in errors.items() if name not in own for e in es if e), ""
        )
        return _all_failed(
            request, f"did not run to the end (exit {exit_code}) {said}".strip()
        )
    results: list[ModelCheckResult] = []
    for check_id in request.check_ids:
        seen = errors.get(f"test_{check_id}", [])
        failed = [e for e in seen if e is not None]
        error = (
            failed[0] if failed else "" if seen else "did not run: not in the report"
        )
        if not error:
            failure = EnumCheckFailure.NONE
        elif not seen or error.startswith("did not run"):
            failure = EnumCheckFailure.NOT_RUN
        else:
            failure = failure_of(said_by.get(f"test_{check_id}", ""), check_id)
        recorded = observations.get(f"test_{check_id}", "")
        observed: ModelCaseObservation | None = None
        if recorded:
            try:
                observed = ModelCaseObservation.model_validate_json(recorded)
            except ValueError:
                observed = None
        results.append(
            ModelCheckResult(
                check_id=check_id,
                passed=not error,
                error=error,
                failure=failure,
                detail=details.get(f"test_{check_id}", ""),
                observation=observed,
                observation_missing=(
                    ""
                    if not error or observed is not None
                    else "the case recorded no typed observation"
                ),
            )
        )
    return tuple(results)


class HandlerFunctionGenerationTest:
    """EFFECT: run the tests of one request in a scratch folder and say what each check did."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def __init__(
        self,
        *,
        time_limit: Callable[
            [], ModelFunctionGenerationTestOverlay | None
        ] = load_time_limit,
    ) -> None:
        self._time_limit = time_limit

    def handle(self, request: ModelTestRunRequest) -> ModelTestRunCompleted:
        def answer(
            results: tuple[ModelCheckResult, ...] = (), unrun: str = ""
        ) -> ModelTestRunCompleted:
            return ModelTestRunCompleted(
                correlation_id=request.correlation_id,
                run_id=request.run_id,
                contract_hash=request.contract_hash,
                results=results,
                unrun=unrun,
                request_digest=request.digest(),
            )

        limit = self._time_limit()
        if limit is None:
            return answer(unrun="the stored test time limit is unread")
        tested = tuple(c for c in request.check_ids if c != TYPE_CHECK)
        types: tuple[ModelCheckResult, ...] = ()
        if request.type_sources:
            try:
                types = (
                    check_types(
                        request.type_sources,
                        limit.test_timeout_seconds,
                        request.type_modules,
                    ),
                )
            except TypeCheckNotRunError as exc:
                return answer(unrun=f"not judged: {exc}")
        if not tested:
            return answer(types)
        request_tests = request.model_copy(update={"check_ids": tested})
        if importlib.util.find_spec("pytest") is None:
            return answer(unrun="pytest is not installed where the runner runs")
        try:
            with tempfile.TemporaryDirectory(prefix="function_generation_") as tmp:
                root = Path(tmp)
                files = {
                    "pytest.ini": "[pytest]\n",
                    "module.py": request.module_source,
                    "joined.py": request.joined_source,
                    _TEST_FILE: request.test_source,
                }
                for name, source in files.items():
                    (root / name).write_text(source, encoding="utf-8", errors="replace")
                exit_code = _run_pytest(root, limit.test_timeout_seconds)
                if exit_code is None:
                    return answer(
                        _all_failed(
                            request_tests,
                            f"timed out after {limit.test_timeout_seconds} seconds",
                            EnumCheckFailure.TIMEOUT,
                        )
                        + types
                    )
                return answer(_grade(request_tests, root / _REPORT, exit_code) + types)
        except OSError as exc:
            return answer(unrun=f"the runner could not run the tests: {exc}")


__all__ = [
    "NODE_NAME",
    "SETTINGS",
    "HandlerFunctionGenerationTest",
    "TypeCheckNotRunError",
    "check_types",
    "load_time_limit",
]
