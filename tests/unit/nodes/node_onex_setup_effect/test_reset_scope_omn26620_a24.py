# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex stack reset removes exactly the stack's two named volumes (OMN-26620 AC163).

Reset runs `docker compose -f compose.yaml down --volumes`. That removes every volume
compose.yaml declares and every anonymous volume its containers mount, in the project
compose.yaml names. So "only the stack's two volumes" holds only while compose.yaml
declares those two and nothing else, and the command names no other project.

Failure modes, listed before the test:
  third_volume          compose.yaml gains a third declared volume, which reset would also remove
  anonymous_volume      a service mounts a path with no volume name, which down --volumes removes
  external_volume       a declared volume is external (another project's), and reset touches it
  other_project         reset names a project (-p) or another compose file, not onex's own
  project_drift         compose.yaml's project name and onex's STACK_PROJECT disagree
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.nodes.node_docker_engine_effect.handlers import (
    handler_docker_engine as docker_engine,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack

pytestmark = pytest.mark.unit

STACK_VOLUMES = {"onex-postgres-data", "onex-redpanda-data"}


def _spec() -> dict:
    return yaml.safe_load(cli_stack.COMPOSE_FILE.read_text(encoding="utf-8"))


def test_compose_declares_exactly_the_two_stack_volumes() -> None:
    declared = _spec().get("volumes") or {}
    assert set(declared) == STACK_VOLUMES
    for name, body in declared.items():
        assert not (body or {}).get("external"), name


def test_every_mount_is_one_of_the_two_named_volumes() -> None:
    for service, body in _spec()["services"].items():
        for mount in body.get("volumes", []):
            source = (
                mount.split(":", 1)[0]
                if isinstance(mount, str)
                else mount.get("source")
            )
            assert source in STACK_VOLUMES, (service, mount)


def test_the_project_is_onex_own() -> None:
    assert _spec()["name"] == cli_stack.STACK_PROJECT == "onex-self-hosted"


def test_reset_runs_down_volumes_on_onex_compose_file_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []

    async def compose(cmd: list[str]) -> tuple[int, str, str]:
        calls.append(list(cmd))
        return 0, "", ""

    monkeypatch.setattr(cli_stack, "run_compose", compose)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(docker_engine, "_run", lambda *_, **__: (0, "", ""))
    result = CliRunner().invoke(cli_stack.stack_group, ["reset", "--yes"])
    assert result.exit_code == 0, result.output
    assert calls == [
        ["docker", "compose", "-f", str(cli_stack.COMPOSE_FILE), "down", "--volumes"]
    ]
