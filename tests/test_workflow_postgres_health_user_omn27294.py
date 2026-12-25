# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every workflow postgres service health check names the postgres user (OMN-27294).

A bare ``pg_isready`` connects as the container's OS user (root), so postgres
logs ``FATAL: role "root" does not exist`` every health interval and buries the
pytest output in a red job-log tail.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"


def _postgres_health_options() -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        data = yaml.safe_load(path.read_text())
        for job_id, job in (data.get("jobs") or {}).items():
            for name, svc in ((job or {}).get("services") or {}).items():
                if "postgres" in str(svc.get("image", "")) or name == "postgres":
                    found.append(
                        (path.name, f"{job_id}.{name}", str(svc.get("options", "")))
                    )
    return found


def test_postgres_services_exist() -> None:
    assert _postgres_health_options(), "positive control: no postgres service found"


@pytest.mark.parametrize(("workflow", "service", "options"), _postgres_health_options())
def test_pg_isready_names_postgres_user(
    workflow: str, service: str, options: str
) -> None:
    assert "--health-cmd" in options, f"{workflow} {service}: no health check"
    assert "pg_isready -U postgres" in " ".join(options.split()), (
        f"{workflow} {service}: pg_isready must run with -U postgres"
    )
