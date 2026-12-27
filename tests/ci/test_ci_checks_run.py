# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CI workflows must run checkers that actually check when invoked.

Two workflows run a checker with ``python -m <module>``:

* ``.github/workflows/canonical-inference-gate.yml`` (a module whose name
  contains ``canonical_inference``), and
* ``.github/workflows/receipt-honesty.yml`` (a module whose name contains
  ``receipt_honesty``).

A module invoked with ``-m`` but without a top-level
``if __name__ == "__main__":`` block is only imported: it checks nothing
and exits 0, so the gate passes vacuously. ``test_market_steps_run``
collects every ``run`` text in each of those workflows, removes shell line
continuations, finds every ``-m omnibase_core.<dotted module>`` argument,
and requires each such module to carry a top-level main guard.

Falsifier: drop the main guard from a checker module, or remove the
``-m`` invocation from a workflow, and a named test here fails.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

# (workflow file name, substring the checker module name must contain)
_WORKFLOWS: tuple[tuple[str, str], ...] = (
    ("canonical-inference-gate.yml", "canonical_inference"),
    ("receipt-honesty.yml", "receipt_honesty"),
)

_MODULE_RE = re.compile(r"-m\s+(omnibase_core(?:\.[A-Za-z_][A-Za-z0-9_]*)+)")


def _is_main_guard(test: ast.expr) -> bool:
    """Return True only for ``__name__ == "__main__"``."""
    if not isinstance(test, ast.Compare):
        return False
    if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return False
    if len(test.comparators) != 1:
        return False
    left = test.left
    right = test.comparators[0]
    return (
        isinstance(left, ast.Name)
        and left.id == "__name__"
        and isinstance(right, ast.Constant)
        and right.value == "__main__"
    )


def _has_main_block(module_name: str) -> bool:
    """Return True if *module_name* has a top-level main guard.

    The module is resolved with ``importlib.util.find_spec`` and its
    source is parsed with ``ast``; no module code is executed. A module
    that cannot be found, has no source file, or has no top-level
    ``if __name__ == "__main__":`` statement is judged False.
    """
    try:
        spec = importlib.util.find_spec(module_name)
    except (ImportError, ValueError, AttributeError):
        return False
    if spec is None or spec.origin is None:
        return False
    try:
        source = Path(spec.origin).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=spec.origin)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False
    return any(
        isinstance(node, ast.If) and _is_main_guard(node.test) for node in tree.body
    )


def _collect_run_texts(document: Mapping[str, Any]) -> list[str]:
    """Collect the ``run`` text of every step of every job."""
    texts: list[str] = []
    jobs = document.get("jobs")
    if not isinstance(jobs, Mapping):
        return texts
    for job in jobs.values():
        if not isinstance(job, Mapping):
            continue
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, Mapping):
                continue
            run = step.get("run")
            if isinstance(run, str):
                texts.append(run)
    return texts


def _module_names_from_run_text(run_text: str) -> list[str]:
    """Find every ``-m omnibase_core.<dotted module>`` argument in *run_text*.

    Shell line continuations (backslash-newline) are removed first, so an
    invocation split across lines is still found. Only ``-m`` invocations
    count; ``import`` lines do not.
    """
    joined = re.sub(r"\\\r?\n", "", run_text)
    return _MODULE_RE.findall(joined)


def test_market_steps_run() -> None:
    judged = 0
    for workflow_name, marker in _WORKFLOWS:
        workflow_path = WORKFLOWS / workflow_name
        document = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        assert isinstance(document, Mapping), (
            f"{workflow_name} did not load as a mapping"
        )
        module_names: list[str] = []
        for run_text in _collect_run_texts(document):
            module_names.extend(_module_names_from_run_text(run_text))
        assert module_names, (
            f"{workflow_name} runs no '-m omnibase_core.<module>' checker"
        )
        assert any(marker in name for name in module_names), (
            f"{workflow_name} runs no '-m' module containing {marker!r}: {module_names}"
        )
        for module_name in module_names:
            assert _has_main_block(module_name), (
                f"{module_name} run by {workflow_name} has no top-level "
                'if __name__ == "__main__": block, so it is imported, '
                "checks nothing and exits 0"
            )
        judged += 1
    assert judged == 2, f"expected to judge exactly 2 workflows, judged {judged}"


def test_market_steps_run_refuses_a_module_without_main_block() -> None:
    assert not _has_main_block("omnibase_core.validation.validator_canonical_inference")
    assert _has_main_block(
        "omnibase_core.nodes.node_canonical_inference_check_compute.runtime_canonical_inference_check"
    )
