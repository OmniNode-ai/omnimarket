# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Private judge for a finite set of reviewed, pure-compute edit shapes."""

from __future__ import annotations

import ast
import io
import os
import shutil
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from omnimarket.handlers.scm.handler_scm_local_git import _git


@dataclass(frozen=True)
class TrialVerdict:
    passed: bool
    reason: str
    tests: int
    failed: int


def _state_term(node: ast.expr) -> bool:
    match node:
        case ast.Constant(value=str()):
            return True
        case ast.Attribute(value=ast.Name(id="item"), attr="state"):
            return True
        case ast.Tuple(elts=items) | ast.List(elts=items) | ast.Set(elts=items):
            return all(map(_state_term, items))
        case ast.Compare(left=left, comparators=[right]):
            return _state_term(left) and _state_term(right)
        case ast.BoolOp(values=parts):
            return all(map(_state_term, parts))
    return False


def _state_guard(stmt: ast.stmt) -> bool:
    match stmt:
        case ast.If(
            test=condition, body=[ast.Return(value=ast.expr() as value)], orelse=[]
        ):
            return _state_term(condition) and _state_term(value)
    return False


def _skeleton(src: str) -> str:
    """Erase only literals and pure predicates on the three audited input types.

    Unrecognized statements, calls, attribute chains, imports and encodings
    cannot disappear from this comparison. This is not a general Python sandbox.
    """
    tree = ast.parse(src)
    ages = {
        "g_age",
        "e_age",
        "definition.reading_max_age_s",
        "request.freshness_max_age_s",
        "request.error_max_age_s",
    }
    for node in ast.walk(tree):
        match node:
            case ast.FunctionDef(name="_occupied_cause"):
                node.body = [s for s in node.body if not _state_guard(s)]
            case ast.Assign(
                targets=[ast.Name(id="FIX")], value=ast.Constant(value=str())
            ):
                node.value = ast.Constant("")
            case ast.Compare(left=left, comparators=[right]):
                if ast.unparse(left) in ages and ast.unparse(right) in ages:
                    node.left = ast.Constant(0)
                    node.ops = [ast.Eq()]
                    node.comparators = [ast.Constant(0)]
    return ast.dump(tree)


def reviewed_edit(base: str, candidate: str) -> bool:
    """Accept alternate comparisons and wording, never arbitrary generated code."""
    if base.split("\n", 2)[:2] != candidate.split("\n", 2)[:2]:
        return False
    candidate.encode("utf-8")
    return _skeleton(base) == _skeleton(candidate)


def judge(
    repo: Path,
    base: str,
    merge: str,
    path: str,
    source: str,
    *,
    check: str,
    target: str,
    expected: int,
) -> TrialVerdict:
    """Only the current installed dependencies and a private source export are used."""
    launcher = shutil.which("uv")
    if not launcher:
        raise RuntimeError("uv unavailable for isolated historical check")
    files = [
        "pyproject.toml",
        "conftest.py",
        "src",
        "scripts",
        "config",
        "tests/__init__.py",
        "tests/bus_lane_guard.py",
        "tests/refuse_skips.py",
        "tests/conftest.py",
        "tests/nodes/__init__.py",
    ]
    if target.startswith("tests/"):
        files.append(target)
    flags = ("--no-replace-objects", "--no-lazy-fetch")
    archive = _git(repo, *flags, "archive", base, "--", *files, timeout=120)
    held = _git(repo, *flags, "show", f"{merge}:{check}")
    if not archive or not held:
        raise RuntimeError("historical material unavailable")
    with TemporaryDirectory(prefix="trial-case-") as tmp:
        root = Path(tmp)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(root, filter="data")
        (root / path).write_text(source, encoding="utf-8")
        (root / check).write_bytes(held)
        report = root / "result.xml"
        result = subprocess.run(
            [
                "uv",
                "run",
                "--offline",
                "--no-sync",
                "python",
                "-B",
                "-m",
                "pytest",
                target,
                "--no-cov",
                "-q",
                "--tb=short",
                "-p",
                "no:randomly",
                f"--junitxml={report}",
            ],
            cwd=root,
            env={
                "PATH": os.pathsep.join(
                    [str(Path(launcher).absolute().parent), os.defpath]
                ),
                "HOME": tmp,
                "PYTHONPATH": os.pathsep.join([str(root / "src"), tmp]),
                "UV_PROJECT_ENVIRONMENT": sys.prefix,
                "UV_CACHE_DIR": str(root / ".uv-cache"),
            },
            capture_output=True,
            timeout=90,
            check=False,
        )
        if result.returncode not in (0, 1) or not report.is_file():
            raise RuntimeError(
                f"historical pytest unavailable (exit {result.returncode})"
            )
        [suite] = ElementTree.parse(report).findall("testsuite")
        tests, failed, errors, skipped = (
            int(suite.attrib[k]) for k in ("tests", "failures", "errors", "skipped")
        )
        if (
            errors
            or skipped
            or tests != expected
            or bool(failed) != bool(result.returncode)
        ):
            raise RuntimeError("historical check incomplete")
        return TrialVerdict(
            not failed, "check_failed" if failed else "passed", tests, failed
        )
