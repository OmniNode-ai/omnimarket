"""AC8 of OMN-27589: database reads take the lab database from declared settings.

The lab Docker database container was removed. Each reader that was hard-wired to it
must now run ``psql`` against the declared host, port and user, with no ``docker``
and no ``ssh`` in the argv.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[1] / "src" / "omnimarket"
_DECLARED = {
    "POSTGRES_HOST": "db.example.test",
    "POSTGRES_PORT": "6543",
    "POSTGRES_USER": "lab_reader",
}
_ENV_VARS = tuple(_DECLARED)


@pytest.fixture
def declared_db(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in _DECLARED.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record every argv any reader hands to subprocess."""
    seen: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "1\n", "")

    def fake_check_output(argv: list[str], **_: Any) -> str:
        seen.append(list(argv))
        return "1|2026-01-01 00:00:00+00\n"

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    return seen


def _assert_declared_psql(seen: list[list[str]], expected: int) -> None:
    assert len(seen) == expected, seen
    for argv in seen:
        assert argv[:7] == [
            "psql",
            "-h",
            "db.example.test",
            "-p",
            "6543",
            "-U",
            "lab_reader",
        ], argv
        assert "docker" not in " ".join(argv)


@pytest.mark.usefixtures("declared_db")
def test_retired_docker_reader_argv_from_declared_settings() -> None:
    from omnimarket.handlers.lab_database_psql import lab_database_psql_argv

    assert lab_database_psql_argv("lab_db", ["-tAc", "SELECT 1"]) == [
        "psql",
        "-h",
        "db.example.test",
        "-p",
        "6543",
        "-U",
        "lab_reader",
        "-d",
        "lab_db",
        "-tAc",
        "SELECT 1",
    ]


def test_retired_docker_reader_refuses_when_nothing_is_declared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.handlers.lab_database_psql import (
        LabDatabaseNotDeclaredError,
        lab_database_psql_argv,
    )

    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(LabDatabaseNotDeclaredError, match="POSTGRES_HOST"):
        lab_database_psql_argv("lab_db", [])


@pytest.mark.usefixtures("declared_db")
def test_retired_docker_reader_database_sweep(calls: list[list[str]]) -> None:
    from omnimarket.nodes.node_database_sweep.handlers import (
        handler_database_sweep as sweep,
    )

    sweep._psql("SELECT 1;", "omnidash_analytics")
    _assert_declared_psql(calls, 1)


@pytest.mark.usefixtures("declared_db")
def test_retired_docker_reader_environment_health_projections(
    calls: list[list[str]],
) -> None:
    from omnimarket.nodes.node_environment_health_scanner.handlers.handler_environment_health_scanner import (
        NodeEnvironmentHealthScanner,
    )

    specs = NodeEnvironmentHealthScanner()._collect_projection_specs()
    _assert_declared_psql(calls, len(specs))
    assert {spec.row_count for spec in specs} == {1}


def test_retired_docker_reader_environment_health_undeclared_is_not_zero(
    monkeypatch: pytest.MonkeyPatch, calls: list[list[str]]
) -> None:
    from omnimarket.nodes.node_environment_health_scanner.handlers.handler_environment_health_scanner import (
        NodeEnvironmentHealthScanner,
    )

    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    specs = NodeEnvironmentHealthScanner()._collect_projection_specs()
    assert calls == []
    assert specs
    assert all(spec.last_updated is None for spec in specs)


def test_retired_docker_reader_environment_health_expected_containers() -> None:
    from omnimarket.nodes.node_environment_health_scanner.handlers import (
        prober_containers,
    )

    expected = prober_containers.REQUIRED_CONTAINERS
    assert "omnibase-infra-valkey" in expected
    assert "omnibase-infra-postgres" not in expected
    assert "omnibase-infra-redpanda" not in expected


@pytest.mark.usefixtures("declared_db")
def test_retired_docker_reader_platform_readiness(calls: list[list[str]]) -> None:
    from omnimarket.nodes.node_platform_readiness.handlers.handler_platform_readiness import (
        NodePlatformReadiness,
    )

    node = NodePlatformReadiness()
    now = datetime.now(UTC)
    node._check_migration_watermark(now)
    node._check_quality_score_coverage(now)
    node._check_baselines_freshness(now)
    _assert_declared_psql(calls, 3)


@pytest.mark.usefixtures("declared_db")
def test_retired_docker_reader_session_orchestrator(calls: list[list[str]]) -> None:
    from omnimarket.nodes.node_session_orchestrator.handlers import (
        handler_session_orchestrator as session,
    )

    session._fetch_golden_chain_rows()
    assert calls
    _assert_declared_psql(calls, len(calls))


@pytest.mark.usefixtures("declared_db")
@pytest.mark.parametrize("lane", ["dev", "local"])
def test_retired_docker_reader_data_flow_sweep(
    lane: str, calls: list[list[str]]
) -> None:
    from omnimarket.nodes.node_data_flow_sweep.collector import probe_table_row_count
    from omnimarket.nodes.node_data_flow_sweep.lane_target import resolve_lane_target

    target = resolve_lane_target(lane, runtime_host="runtime.example.test")
    probe_table_row_count(target, "some_table")
    _assert_declared_psql(calls, 2)


@pytest.mark.usefixtures("declared_db")
def test_retired_docker_reader_data_flow_other_lane_keeps_its_container(
    calls: list[list[str]],
) -> None:
    from omnimarket.nodes.node_data_flow_sweep.collector import probe_table_row_count
    from omnimarket.nodes.node_data_flow_sweep.lane_target import resolve_lane_target

    target = resolve_lane_target("stability", runtime_host="runtime.example.test")
    probe_table_row_count(target, "some_table")
    assert calls
    assert target.postgres_container.endswith("-postgres")
    assert f"docker exec {target.postgres_container}" in calls[0][-1]


@pytest.mark.usefixtures("declared_db")
def test_retired_docker_reader_integration_sweep(calls: list[list[str]]) -> None:
    from omnimarket.nodes.node_integration_sweep_orchestrator.handlers.surface_probes import (
        probe_db_tables,
    )
    from omnimarket.nodes.node_integration_sweep_orchestrator.models.model_integration_sweep_orchestrator_request import (
        ModelIntegrationSweepOrchestratorRequest,
    )

    default = ModelIntegrationSweepOrchestratorRequest.model_fields[
        "postgres_container"
    ].default
    probe_db_tables("runtime.example.test", default, "postgres", "db", ["t"])
    _assert_declared_psql(calls, 2)


def test_retired_docker_reader_no_source_names_the_removed_database() -> None:
    files = sorted(_SRC.rglob("*.py"))
    assert len(files) > 100
    offenders = [
        str(path.relative_to(_SRC))
        for path in files
        if "omnibase-infra-postgres" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


@pytest.mark.usefixtures("declared_db")
@pytest.mark.parametrize(
    "node_name",
    ["node_data_flow_sweep", "node_environment_health_scanner"],
)
def test_retired_docker_reader_timeout_comes_from_contract(
    node_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.handlers import node_timeouts_reader
    from omnimarket.models.model_node_timeouts import ModelNodeTimeouts
    from omnimarket.nodes.node_data_flow_sweep import collector
    from omnimarket.nodes.node_data_flow_sweep.lane_target import resolve_lane_target
    from omnimarket.nodes.node_environment_health_scanner.handlers import (
        handler_environment_health_scanner as scanner,
    )

    declared = node_timeouts_reader.load_node_timeouts(node_name)
    assert declared.get("database_query_timeout_seconds") > 0

    seen: list[float] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0, "1\n", "")

    def fake_check_output(argv: list[str], **kwargs: Any) -> str:
        seen.append(kwargs["timeout"])
        return "1|2026-01-01 00:00:00+00\n"

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    module = collector if node_name == "node_data_flow_sweep" else scanner
    monkeypatch.setattr(
        module,
        "load_node_timeouts",
        lambda _name: ModelNodeTimeouts(
            seconds={"database_query_timeout_seconds": 7.0}
        ),
    )

    if node_name == "node_data_flow_sweep":
        for lane in ("dev", "stability"):
            target = resolve_lane_target(lane, runtime_host="runtime.example.test")
            collector.probe_table_row_count(target, "some_table")
    else:
        scanner.NodeEnvironmentHealthScanner()._collect_projection_specs()

    assert seen
    assert set(seen) == {7.0}
