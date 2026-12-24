# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Registries must not be copied from head in the ci-summary job (OMN-27658).

The ``ci-summary`` job restores scripts from a head checkout via
``.ci-summary-head/scripts/ci/``. The three registry files must remain
sourced from the base checkout and must not appear in any head-copy step
or sparse-checkout list.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"

REGISTRIES: list[str] = [
    "ci_summary_sweep_exclusions.json",
    "ci_summary_external_check_modes.contract.json",
    "ci_summary_external_check_modes.json",
]


def _load_ci_summary_steps() -> list[dict[str, Any]]:
    """Parse ci.yml and return the steps of the ``ci-summary`` job."""
    wf: dict[str, Any] = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    job: dict[str, Any] = wf["jobs"]["ci-summary"]
    steps: list[dict[str, Any]] = job.get("steps", [])
    return steps


def _find_step_by_name(steps: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """Return the single step whose ``name`` matches *name*."""
    matches = [s for s in steps if s.get("name") == name]
    assert len(matches) == 1, (
        f"Expected exactly one step named {name!r}, found {len(matches)}"
    )
    return matches[0]


def test_registries_not_copied_from_head() -> None:
    """The three registry files must not be cp'd from .ci-summary-head."""
    steps = _load_ci_summary_steps()
    restore_step = _find_step_by_name(steps, "Restore head gate script")
    run_script: str = str(restore_step.get("run", ""))

    for registry in REGISTRIES:
        assert registry not in run_script, (
            f"Registry {registry!r} must NOT be copied from .ci-summary-head "
            f"in the 'Restore head gate script' step"
        )


def test_registries_not_in_sparse_checkout() -> None:
    """The three registry files must not appear in any step's sparse-checkout."""
    steps = _load_ci_summary_steps()

    for step in steps:
        with_block: dict[str, Any] | None = step.get("with")
        if with_block is None:
            continue
        sparse: str | None = with_block.get("sparse-checkout")
        if sparse is None:
            continue
        for registry in REGISTRIES:
            assert registry not in sparse, (
                f"Registry {registry!r} must NOT appear in sparse-checkout "
                f"of step {step.get('name', '<unnamed>')!r}"
            )


def test_resolve_registries_step_reads_from_base_checkout() -> None:
    """The 'Resolve the registries …' step must still read
    ``scripts/ci/ci_summary_sweep_exclusions.json`` from the base checkout."""
    steps = _load_ci_summary_steps()
    resolve_steps = [
        s for s in steps if str(s.get("name", "")).startswith("Resolve the registries")
    ]
    assert len(resolve_steps) >= 1, (
        "Expected at least one step whose name starts with 'Resolve the registries'"
    )

    combined_run = "\n".join(str(s.get("run", "")) for s in resolve_steps)
    assert "scripts/ci/ci_summary_sweep_exclusions.json" in combined_run, (
        "The 'Resolve the registries' step must still reference "
        "scripts/ci/ci_summary_sweep_exclusions.json from the base checkout"
    )


def test_registry_resolver_is_the_base_node_when_the_base_has_one() -> None:
    """OMN-27674: the files and the node that reads them come from the same sha.

    The head's node refuses a top-level key it does not know, so a head older
    than the base's overlay format would read red.
    """
    steps = _load_ci_summary_steps()
    (resolve,) = [
        s
        for s in steps
        if str(s.get("name", "")).startswith("Resolve the registries through")
    ]
    lines = [line.strip() for line in str(resolve["run"]).splitlines()]
    assert (
        "if [ ! -d src/omnimarket/nodes/node_ci_summary_registry_compute ]; "
        "then src=.ci-summary-head/src; fi"
    ) in lines
