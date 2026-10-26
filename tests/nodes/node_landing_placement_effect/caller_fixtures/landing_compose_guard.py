# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import os

DECLARED_LANE_PROJECTS: tuple[str, ...] = (
    "omnibase-infra",
    "fixture-test",
    "fixture-judge",
    "omnibase-infra-lakshman",
    "fixture-dogfood",
    "fixture-bus",
)

LANE_NAME_PREFIXES: tuple[str, ...] = (
    *DECLARED_LANE_PROJECTS,
    "omninode-judge-",
    "fixture-bus",
    "omnimarket-lakshman-",
    "onex-api-lakshman",
    "omnimarket-judge-",
)


def project_name(lease_id: int | str, run_id: str | None = None) -> str:
    """A compose project unique to one worker run: lowercase, starts with a letter."""
    suffix = (run_id or "").rsplit("-", 1)[-1] if run_id else os.urandom(3).hex()
    name = f"landing-l{lease_id}-{suffix}".lower()
    assert not is_lane_name(name)
    return name


def is_lane_name(name: str | None) -> bool:
    """True for a container, volume or network name that a declared lane owns."""
    if not name:
        return False
    n = str(name).strip().lstrip("/").lower()
    if n.startswith("landing-l"):
        return False
    return any(
        n == p or n.startswith(p.rstrip("-") + "-") or n.startswith(p.rstrip("-") + "_")
        for p in LANE_NAME_PREFIXES
    )


def run_env_lines(project: str) -> list[str]:
    """Shell lines for a remote worker's run step. ``$C`` is the run's context dir, which holds this
    file as ``landing_compose_guard.py``; the lines install it as the first ``docker`` on PATH."""
    return [
        f"export COMPOSE_PROJECT_NAME={project}",
        'export LANDING_COMPOSE_STATE="$C/compose-projects.txt"',
        'LANDING_REAL_DOCKER="$(command -v docker 2>/dev/null || true)"',
        'mkdir -p "$C/bin" && cp "$C/landing_compose_guard.py" "$C/bin/docker" && chmod +x "$C/bin/docker" '
        '&& cp "$C/bin/docker" "$C/bin/docker-compose" || exit 96',
        'export LANDING_REAL_DOCKER PATH="$C/bin:$PATH"',
    ]
