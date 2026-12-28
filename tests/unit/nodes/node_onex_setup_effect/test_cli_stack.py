"""`onex stack status` and `onex stack stop` over the shipped compose file (OMN-26689)."""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect import cli_stack

pytestmark = pytest.mark.unit

_PS = "\n".join(
    json.dumps(row)
    for row in (
        {"Service": "postgres", "State": "running", "Health": "healthy"},
        {"Service": "redpanda", "State": "running", "Health": "starting"},
        {"Service": "worker", "State": "exited", "Health": ""},
    )
)


def test_status_reads_compose_ps_and_names_each_service_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    async def fake(cmd: list[str]) -> tuple[int, str, str]:
        seen.append(cmd)
        return 0, "", _PS

    monkeypatch.setattr(cli_stack, "run_compose", fake)
    result = CliRunner().invoke(cli_stack.stack_group, ["status", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["stack"] == [
        {"name": "postgres", "state": "running"},
        {"name": "redpanda", "state": "starting"},
        {"name": "worker", "state": "exited"},
    ]
    assert seen[0][-4:] == ["ps", "--all", "--format", "json"]
    assert str(cli_stack.COMPOSE_FILE) in seen[0]


def test_stop_runs_compose_down_and_keeps_volumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    async def fake(cmd: list[str]) -> tuple[int, str, str]:
        seen.append(cmd)
        return 0, "", ""

    asked: list[str] = []

    def engine(operation: str, timeout: int = 30) -> tuple[int, str, str]:
        asked.append(operation)
        return 0, "", ""

    # Without this the test passes only where a real Docker runs.
    monkeypatch.setattr(cli_stack, "_engine", engine)
    monkeypatch.setattr(cli_stack, "run_compose", fake)
    result = CliRunner().invoke(cli_stack.stack_group, ["stop"])
    assert result.exit_code == 0, result.output
    assert asked == ["state", "compose_version"]
    assert seen[0][-1] == "down"
    assert "-v" not in seen[0]
    assert "--volumes" not in seen[0]


def test_status_with_docker_unavailable_lists_no_services(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake(cmd: list[str]) -> tuple[int, str, str]:
        return 127, "docker not found", ""

    monkeypatch.setattr(cli_stack, "run_compose", fake)
    result = CliRunner().invoke(cli_stack.stack_group, ["status", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.output)["stack"] == []


# Amended 2026-12-06 (OMN-26620 Amendment 23, effect-bypass fix): the start time now comes from the compose ps rows
# already read (no second docker call, which raised the docker_admin ratchet); compose gives the container's creation time.
def test_status_reads_start_times_from_compose_ps_rows(monkeypatch):
    """AC78 uses the first running container's start, even after reopening the app."""
    calls: list[list[str]] = []

    async def fake(cmd):
        calls.append(cmd)
        assert cmd[-4:] == ["ps", "--all", "--format", "json"]
        return (
            0,
            "",
            json.dumps(
                [
                    {
                        "ID": "abc",
                        "Service": "postgres",
                        "State": "running",
                        "Created": 1796378580,
                    },
                    {
                        "ID": "def",
                        "Service": "redpanda",
                        "State": "running",
                        "Health": "unhealthy",
                        "CreatedAt": "2026-12-04 10:04:00 +0000 UTC",
                    },
                    {"ID": "ghi", "Service": "old", "State": "exited", "Created": 1},
                ]
            ),
        )

    monkeypatch.setattr(cli_stack, "run_compose", fake)
    result = CliRunner().invoke(cli_stack.stack_group, ["status", "--json"])
    assert result.exit_code == 0, result.exception
    report = json.loads(result.output)
    assert len(calls) == 1
    assert report["started_at"] == "2026-12-04T10:03:00+00:00"
    assert report["stack"][1] == {"name": "redpanda", "state": "unhealthy"}


def test_status_without_creation_time_has_no_started_at(monkeypatch):
    async def fake(cmd):
        return 0, "", json.dumps([{"ID": "a", "Service": "x", "State": "running"}])

    monkeypatch.setattr(cli_stack, "run_compose", fake)
    result = CliRunner().invoke(cli_stack.stack_group, ["status", "--json"])
    assert "started_at" not in json.loads(result.output)


def test_status_reads_created_at_text_when_compose_gives_no_number(monkeypatch):
    async def fake(cmd):
        row = {"ID": "a", "Service": "x", "State": "running"}
        row["CreatedAt"] = "2026-12-04 10:04:00 +0000 UTC"
        return 0, "", json.dumps([row])

    monkeypatch.setattr(cli_stack, "run_compose", fake)
    result = CliRunner().invoke(cli_stack.stack_group, ["status", "--json"])
    assert json.loads(result.output)["started_at"] == "2026-12-04T10:04:00+00:00"
