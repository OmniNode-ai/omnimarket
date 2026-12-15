# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Definition-B handler: explicit facts in, a verdict out (OMN-27052).

Pure: no filesystem, clock, environment, subprocess or network access. The wheel's
file list, the clean-venv import outcomes, the shipped source text and the
dependency facts are all read at the boundary by
``runtime_installed_wheel_import_check``.

Two rules, both about a module that raises ``ModuleNotFoundError`` only once the
wheel is installed (omnibase_infra#6597 added ``import runtime_host_store_env``
inside the package: it resolved from the source tree and from the host script
directory, and failed from the wheel):

* ``wheel-import``: a module the wheel ships did not import from a clean venv that
  holds only the wheel, run outside the checkout. Only the exceptions a packaging defect
  raises block (``ImportError``, ``SyntaxError``, ``NameError``, ``AttributeError``); a
  module that refuses at import for another reason, such as an ASGI launcher that
  needs an environment variable, is reported and does not fail the check.
* ``bare-import``: a module-level import of a bare name that is not standard
  library, not a package the wheel ships and not a declared dependency (or a hard
  dependency of one). Imports under ``TYPE_CHECKING``, inside a function and in a
  ``try`` guarded by ``except ImportError`` are not module-level requirements.

Test-support modules (a ``tests`` or ``testing`` package segment, or a ``test_`` /
``conftest`` file name) may import ``pytest``: they are shipped but only run under
it.
"""

import ast
import re
from typing import Final

from omnimarket.models.installed_wheel_import_check import (
    ModelInstalledWheelImportCheckInput,
    ModelInstalledWheelImportCheckResult,
    ModelWheelImportFinding,
)

RULE_WHEEL_IMPORT: Final[str] = "wheel-import"
RULE_BARE_IMPORT: Final[str] = "bare-import"
RULE_ZERO_SCAN: Final[str] = "zero-scan"

_IMPORT_ALIASES: Final[dict[str, str]] = {
    "PIL": "pillow",
    "bs4": "beautifulsoup4",
    "cv2": "opencv_python",
    "dateutil": "python_dateutil",
    "dotenv": "python_dotenv",
    "git": "gitpython",
    "jose": "python_jose",
    "sklearn": "scikit_learn",
    "yaml": "pyyaml",
}
_GUARD_EXCEPTIONS: Final[frozenset[str]] = frozenset(
    {"ImportError", "ModuleNotFoundError", "Exception"}
)
_TEST_SEGMENTS: Final[frozenset[str]] = frozenset({"tests", "testing"})


def normalise_distribution(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _is_test_support(dotted_or_path: str) -> bool:
    parts = (
        dotted_or_path.replace("\\", "/")
        .replace("/", ".")
        .removesuffix(".py")
        .split(".")
    )
    return (
        any(p in _TEST_SEGMENTS for p in parts[:-1])
        or parts[-1].startswith("test_")
        or parts[-1] == "conftest"
        or parts[-1] in _TEST_SEGMENTS
    )


def _declared(name: str, request: ModelInstalledWheelImportCheckInput) -> bool:
    if name in request.resolved_import_names:
        return True
    dists = set(request.declared_distributions)
    norm = normalise_distribution(name)
    if _IMPORT_ALIASES.get(name) in dists:
        return True
    return any(
        d == norm or d.startswith(norm + "_") or d in {"py" + norm, "python_" + norm}
        for d in dists
    )


class _ModuleLevelImports(ast.NodeVisitor):
    """Module-scope imports only: never inside a function, TYPE_CHECKING or a guarded try."""

    def __init__(self) -> None:
        self.found: list[tuple[int, str]] = []
        self._guarded = 0

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return

    def visit_If(self, node: ast.If) -> None:
        if "TYPE_CHECKING" in ast.unparse(node.test):
            return
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try) -> None:
        guarded = any(
            handler.type is None
            or any(
                isinstance(t, ast.Name) and t.id in _GUARD_EXCEPTIONS
                for t in ast.walk(handler.type)
            )
            for handler in node.handlers
        )
        self._guarded += int(guarded)
        for statement in node.body:
            self.visit(statement)
        self._guarded -= int(guarded)
        for other in (*node.handlers, *node.orelse, *node.finalbody):
            self.visit(other)

    def visit_Import(self, node: ast.Import) -> None:
        if not self._guarded:
            self.found.extend((node.lineno, a.name.split(".")[0]) for a in node.names)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if not self._guarded and node.level == 0 and node.module:
            self.found.append((node.lineno, node.module.split(".")[0]))


class HandlerInstalledWheelImportCheck:
    def handle(
        self, request: ModelInstalledWheelImportCheckInput
    ) -> ModelInstalledWheelImportCheckResult:
        findings: list[ModelWheelImportFinding] = []
        if not request.wheel_modules:
            findings.append(
                ModelWheelImportFinding(
                    rule=RULE_ZERO_SCAN,
                    location="wheel",
                    message="the wheel ships no python module; a scan of nothing is not a PASS",
                )
            )
        findings.extend(self._wheel_findings(request))
        findings.extend(self._lint_findings(request))
        return ModelInstalledWheelImportCheckResult(
            modules_checked=len(request.wheel_modules), findings=tuple(findings)
        )

    @staticmethod
    def _wheel_findings(
        request: ModelInstalledWheelImportCheckInput,
    ) -> list[ModelWheelImportFinding]:
        findings: list[ModelWheelImportFinding] = []
        for failure in request.import_failures:
            if (
                failure.error_type == "ModuleNotFoundError"
                and failure.missing_name.split(".")[0] == "pytest"
                and _is_test_support(failure.module)
            ):
                continue
            if failure.origin:
                detail = f"imported from {failure.origin}, not from the installed wheel"
            else:
                detail = f"{failure.error_type}: {failure.message}"
            findings.append(
                ModelWheelImportFinding(
                    rule=RULE_WHEEL_IMPORT,
                    location=failure.module,
                    message=detail,
                    blocking=failure.packaging_error,
                )
            )
        return findings

    @staticmethod
    def _lint_findings(
        request: ModelInstalledWheelImportCheckInput,
    ) -> list[ModelWheelImportFinding]:
        known = set(request.stdlib_modules) | set(request.shipped_packages)
        findings: list[ModelWheelImportFinding] = []
        for source in request.sources:
            if _is_test_support(source.path):
                continue
            try:
                tree = ast.parse(source.text, filename=source.path)
            except SyntaxError as exc:
                findings.append(
                    ModelWheelImportFinding(
                        rule=RULE_BARE_IMPORT,
                        location=source.path,
                        message=f"cannot parse: {exc}",
                    )
                )
                continue
            collector = _ModuleLevelImports()
            for statement in tree.body:
                collector.visit(statement)
            findings.extend(
                ModelWheelImportFinding(
                    rule=RULE_BARE_IMPORT,
                    location=f"{source.path}:{line}",
                    message=(
                        f"module-level import of bare name '{name}' is not standard library, "
                        "not a package this wheel ships and not a declared dependency, so the "
                        "installed wheel raises ModuleNotFoundError"
                    ),
                )
                for line, name in collector.found
                if name not in known and not _declared(name, request)
            )
        return findings
