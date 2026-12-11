# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Floor facts for the dispatch venv (OMN-19998).

The dispatch venv takes its dists from the infra lock and installs omnimarket
into it with no dependencies, so the lock can hold a dist below a floor that
omnimarket itself declares and the build-lock check still passes. This reads
the lower bounds omnimarket declares and names each installed dist under one.
"""

import tomllib
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.version import InvalidVersion, Version

from omnimarket.models.model_host_reconcile import (
    ModelSurfaceFact,
    ModelSurfaceUnhealthyFact,
)

from .venv_build_lock_facts import _normalise, _scan_site_packages


def _declared(pyproject: Path) -> list[Requirement]:
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    requirements: list[Requirement] = []
    for line in data.get("project", {}).get("dependencies", []):
        try:
            requirements.append(Requirement(str(line)))
        except InvalidRequirement:
            continue
    return requirements


def venv_floor_fact(site_packages: Path, pyproject: Path) -> ModelSurfaceFact | None:
    """Return an unhealthy fact when an installed dist is under a declared floor."""
    installed, _ = _scan_site_packages(site_packages)
    below: list[str] = []
    for requirement in _declared(pyproject):
        if requirement.marker is not None:
            continue
        have = installed.get(_normalise(requirement.name))
        if have is None:
            continue
        try:
            version = Version(have)
        except InvalidVersion:
            continue
        for spec in requirement.specifier:
            if spec.operator != ">=":
                continue
            try:
                floor = Version(spec.version)
            except InvalidVersion:
                continue
            if version < floor:
                below.append(f"{requirement.name} {have} is below the floor {floor}")
    if not below:
        return None
    return ModelSurfaceUnhealthyFact(
        surface="venv:omnimarket-floor",
        reason="; ".join(sorted(below)),
    )
