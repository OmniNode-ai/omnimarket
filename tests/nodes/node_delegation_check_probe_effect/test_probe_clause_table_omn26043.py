# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The clause table of the delegation run reading: removed and kept assertions (OMN-26043 AC1 and AC6).

The one stale fact the run reading carried was omnibase_compat in the runtime identity (retired, RULING
2026-11-03T18:02:39Z). Every other clause of ``read_run`` is kept; the test pins the kept set so a clause
cannot leave unseen, and the identity clause reads False when any one retained package is not from the registry.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_delegation_check_probe_effect.handlers import (
    clean_delegation_driver,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.clean_delegation_driver import (
    read_run,
)

KEPT_CLAUSES = {
    "three_files_agree",
    "receipt_tier",
    "receipt_model",
    "receipt_endpoint",
    "attempt_tiers",
    "attempt_hops",
    "accepted_last",
    "escalated",
    "cost_usd",
    "no_checkout",
}
RETAINED_PACKAGES = ("omnibase_core", "omnibase_infra", "omnimarket")


def _run(tmp_path: Path, packages: dict[str, dict[str, str]]) -> Path:
    run = tmp_path / "run-1"
    run.mkdir()
    inner = {"correlation_id": "c1", "runtime_identity": {"packages": packages}}
    inner["result"] = {"attempts": []}
    (run / "receipt.json").write_text(
        json.dumps({"run_id": "run-1", "correlation_id": "c1", "receipt": inner})
    )
    return run


def test_every_kept_clause_is_still_read(tmp_path: Path) -> None:
    packages = {name: {"source": "registry"} for name in RETAINED_PACKAGES}
    assert set(read_run(_run(tmp_path, packages))) == KEPT_CLAUSES


def test_default_identity_packages_are_the_retained_three_without_compat() -> None:
    default = inspect.signature(read_run).parameters["packages"].default
    assert tuple(default) == RETAINED_PACKAGES
    assert "omnibase_compat" not in inspect.getsource(clean_delegation_driver)


@pytest.mark.parametrize("package", RETAINED_PACKAGES)
def test_identity_clause_fails_when_one_retained_package_is_a_checkout(
    tmp_path: Path, package: str
) -> None:
    packages = {name: {"source": "registry"} for name in RETAINED_PACKAGES}
    packages[package] = {"source": "checkout"}
    assert read_run(_run(tmp_path, packages))["no_checkout"] is False
