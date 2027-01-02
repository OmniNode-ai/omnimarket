# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The container-restarts condition of node_lab_alarm and its seam to the alarm delivery (OMN-23934).

Golden: every declared container inside its own bound reads OK and raises nothing. Error: a container past its bound
reads ALARM with one typed alarm per container, delivered once through the alarm delivery node and ended by the next OK.
INDETERMINATE: a container docker cannot answer for, a lane manifest that cannot be read, a lane that declares no bound,
never read as healthy, and dominating an alarm found on the containers that could be read. Seam: the alarm line splits
into the subject the delivery keys on; the real adapters read a lane manifest file and run a stand-in docker executable.
"""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.adapters.restart_adapters import (
    InMemoryPodRestartReader,
    InMemoryRestartBounds,
    InMemoryRestartReader,
    KubectlPodRestartReader,
    SshDockerRestartReader,
    YamlLaneManifestBounds,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_container_restarts import (
    CONDITION,
    HandlerContainerRestarts,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_container_restarts import (
    EnumContainerRestartsFault,
    EnumContainerRestartsOutcome,
    ModelContainerRestartsCommand,
    ModelPodContainerRead,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelContainerRestartsSettings,
    ModelLabAlarmOverlay,
    ModelPodRestartNamespace,
    ModelPodRestartSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    ContainerUnreadableError,
    PodsUnreadableError,
    RestartBoundsUnreadableError,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    build_container_restarts_handler,
    run_container_restarts,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_NODE = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes/node_lab_alarm"
_DELIVER = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_CLOCK = datetime(2026, 11, 12, 11, 0, tzinfo=UTC)
_BOUNDS = {"runtime": 5, "broker": 5, "writer": 0}


def _settings() -> ModelContainerRestartsSettings:
    return ModelContainerRestartsSettings(
        lane_manifest="manifest.yaml",
        census_lane="dev",
        docker_command=("docker",),
        timeout_seconds=30,
    )


def _command(
    *,
    write: bool = True,
    fault: EnumContainerRestartsFault = EnumContainerRestartsFault.NONE,
) -> ModelContainerRestartsCommand:
    return ModelContainerRestartsCommand(
        correlation_id="restarts-1", write=write, fault=fault
    )


class _Rig:
    def __init__(
        self,
        bounds: dict[str, int] | None = None,
        *,
        deliver: bool = True,
        settings: ModelContainerRestartsSettings | None = None,
        pods: InMemoryPodRestartReader | None = None,
    ) -> None:
        self.bounds = InMemoryRestartBounds(_BOUNDS if bounds is None else bounds)
        self.reader = InMemoryRestartReader()
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=self.ledger,
            state=InMemoryDeliveryState(),
            clock=lambda: _CLOCK,
        )
        self.handler = HandlerContainerRestarts(
            settings=settings or _settings(),
            bounds=self.bounds,
            reader=self.reader,
            pods=pods,
            delivery=delivery if deliver else None,
        )

    def healthy(self) -> None:
        self.reader.readings = {
            "runtime": (5, "running"),
            "broker": (0, "running"),
            "writer": (0, "running"),
        }


def test_container_restarts_every_container_inside_its_bound_is_ok_and_raises_nothing() -> (
    None
):
    rig = _Rig()
    rig.healthy()
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.OK
    assert result.alarms == ()
    assert result.failure == ""
    assert rig.reader.calls == ["broker", "runtime", "writer"], "read in name order"
    assert result.readings == (
        "broker=0/5 running",
        "runtime=5/5 running",
        "writer=0/0 running",
    )
    assert result.evidence.endswith("every container is inside its declared bound")
    assert rig.channel.posts == []
    assert rig.ledger.rows == []


def test_container_restarts_a_count_equal_to_the_bound_is_not_an_alarm() -> None:
    rig = _Rig({"runtime": 5})
    rig.reader.readings = {"runtime": (5, "running")}
    assert rig.handler.handle(_command()).outcome is EnumContainerRestartsOutcome.OK


def test_container_restarts_a_container_past_its_bound_is_one_alarm_naming_it() -> None:
    rig = _Rig()
    rig.healthy()
    rig.reader.readings["writer"] = (3, "restarting")
    result = rig.handler.handle(_command(write=False))
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert result.alarms == (
        "writer: container writer has restarted 3 times, past its declared bound of 0; "
        "status restarting; crash: none found",
    )
    assert result.failure == "alarm:container_restarts"
    assert result.census_lane == "dev"
    assert rig.ledger.rows == [], "a probe delivers nothing"


def test_container_restarts_each_container_past_its_bound_is_its_own_alarm() -> None:
    rig = _Rig()
    rig.healthy()
    rig.reader.readings["runtime"] = (6, "running")
    rig.reader.readings["broker"] = (9, "exited")
    result = rig.handler.handle(_command(write=False))
    assert [line.partition(": ")[0] for line in result.alarms] == ["broker", "runtime"]


def test_container_restarts_alarm_is_delivered_once_and_ok_ends_the_episode() -> None:
    rig = _Rig()
    rig.healthy()
    rig.reader.readings["writer"] = (3, "running")
    first = rig.handler.handle(_command())
    assert first.delivery == (f"{CONDITION}:writer channel=delivered ledger=delivered",)
    [(_, text)] = rig.channel.posts
    assert "writer" in text
    [(_, row)] = rig.ledger.rows
    assert "subject=writer" in row.split(" | ")
    again = rig.handler.handle(_command())
    assert again.delivery == (f"{CONDITION}:writer channel=suppressed ledger=not-due",)
    assert len(rig.channel.posts) == 1
    rig.healthy()
    assert rig.handler.handle(_command()).outcome is EnumContainerRestartsOutcome.OK
    rig.reader.readings["writer"] = (3, "running")
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 2


def test_container_restarts_a_failed_delivery_is_named_and_ends_as_a_failed_run() -> (
    None
):
    rig = _Rig()
    rig.healthy()
    rig.reader.readings["writer"] = (3, "running")
    rig.ledger.refuse = "ledger host unreachable"
    failed = rig.handler.handle(_command())
    assert "delivery-failed" in failed.failure
    assert "ledger host unreachable" in failed.failure
    topics = load_topics()
    assert events_for(failed, topics)[-1][0] == topics["container_restarts_run_failed"]


def test_container_restarts_a_drill_alarms_without_reading_or_delivering() -> None:
    rig = _Rig()
    result = rig.handler.handle(
        _command(fault=EnumContainerRestartsFault.RESTARTS_OVER_BOUND)
    )
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert result.fault is EnumContainerRestartsFault.RESTARTS_OVER_BOUND
    [alarm] = result.alarms
    assert alarm.startswith("broker: container broker has restarted 6 times")
    assert rig.reader.calls == []
    assert result.delivery == ()
    assert rig.channel.posts == []
    assert rig.ledger.rows == []


def test_container_restarts_without_a_delivery_still_reads() -> None:
    rig = _Rig(deliver=False)
    rig.healthy()
    rig.reader.readings["writer"] = (3, "running")
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert result.delivery == ()


def test_container_restarts_golden_and_error_chain_events() -> None:
    topics = load_topics()
    rig = _Rig()
    rig.healthy()
    golden = events_for(rig.handler.handle(_command()), topics)
    assert [t for t, _ in golden] == [
        topics["container_restarts_run_started"],
        topics["container_restarts_run_completed"],
    ]
    rig.reader.readings["writer"] = (3, "running")
    error = events_for(rig.handler.handle(_command()), topics)
    assert [t for t, _ in error] == [
        topics["container_restarts_run_started"],
        topics["container_restarts_run_failed"],
    ]
    assert error[-1][1]["outcome"] == "ALARM"
    assert error[-1][1]["failure"] == "alarm:container_restarts"
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    for role in (
        "container_restarts_run_started",
        "container_restarts_run_completed",
        "container_restarts_run_failed",
    ):
        assert topics[role] in contract["externally_consumed_topics"]


def test_indeterminate_when_a_container_cannot_be_read_even_if_another_is_past_its_bound() -> (
    None
):
    rig = _Rig()
    rig.healthy()
    rig.reader.readings["runtime"] = (9, "running")
    del rig.reader.readings["broker"]
    rig.reader.unreadable["writer"] = "docker inspect writer exited 1: No such object"
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.INDETERMINATE
    assert result.alarms == (), "unreadable dominates a partial read"
    assert result.reasons == ("unreadable:broker", "unreadable:writer")
    assert "UNREADABLE: broker (broker is not a fixture container)" in result.evidence
    assert "writer (docker inspect writer exited 1: No such object)" in result.evidence
    assert result.failure == "indeterminate:unreadable:broker;unreadable:writer"
    assert rig.channel.posts == []
    assert rig.ledger.rows == []


def test_indeterminate_when_the_restart_bounds_cannot_be_read() -> None:
    rig = _Rig()
    rig.bounds.unreadable = "unknown census lane 'dev'"
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.INDETERMINATE
    assert result.reasons == ("bounds-unreadable",)
    assert "unknown census lane 'dev'" in result.evidence
    assert rig.reader.calls == [], "no container is read without its bound"


def test_indeterminate_when_no_container_carries_a_bound() -> None:
    rig = _Rig({})
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.INDETERMINATE
    assert result.reasons == ("no-bounds",)
    assert "an empty subject list is not a healthy lane" in result.evidence


def test_indeterminate_is_never_the_healthy_outcome() -> None:
    topics = load_topics()
    rig = _Rig({})
    result = rig.handler.handle(_command())
    assert events_for(result, topics)[-1][0] == topics["container_restarts_run_failed"]


def test_container_restarts_overlay_loads_without_the_block() -> None:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    assert ModelLabAlarmOverlay.model_validate(raw).container_restarts is not None
    del raw["container_restarts"]
    assert ModelLabAlarmOverlay.model_validate(raw).container_restarts is None


def test_container_restarts_verb_refuses_an_overlay_without_the_block(
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    del raw["container_restarts"]
    code = run_container_restarts(
        "container-restarts",
        EnumContainerRestartsFault.NONE,
        overlay=ModelLabAlarmOverlay.model_validate(raw),
    )
    assert code == 1
    assert "no container_restarts block" in capsys.readouterr().err


def _example_overlay() -> ModelLabAlarmOverlay:
    """The example overlay reading docker alone; the Kubernetes block has its own tests below."""
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    del raw["container_restarts"]["kubernetes"]
    return ModelLabAlarmOverlay.model_validate(raw)


def test_container_restarts_cli_exit_codes_follow_the_outcome() -> None:
    overlay = _example_overlay()
    settings = overlay.container_restarts
    assert settings is not None
    bounds = InMemoryRestartBounds({"runtime": 5})
    reader = InMemoryRestartReader()
    handler = HandlerContainerRestarts(
        settings=settings, bounds=bounds, reader=reader, pods=None
    )
    lines: list[str] = []
    reader.readings["runtime"] = (6, "running")
    assert (
        run_container_restarts(
            "container-restarts-probe",
            EnumContainerRestartsFault.NONE,
            overlay=overlay,
            handler=handler,
            out=lines.append,
        )
        == 2
    )
    assert any(line.startswith("CONTAINER-RESTARTS outcome=ALARM") for line in lines)
    assert any(line.startswith("ALARM runtime: ") for line in lines)
    reader.readings["runtime"] = (5, "running")
    assert (
        run_container_restarts(
            "container-restarts",
            EnumContainerRestartsFault.NONE,
            overlay=overlay,
            handler=handler,
            out=lines.append,
        )
        == 0
    )
    reader.unreadable["runtime"] = "gone"
    assert (
        run_container_restarts(
            "container-restarts",
            EnumContainerRestartsFault.NONE,
            overlay=overlay,
            handler=handler,
            out=lines.append,
        )
        == 3
    )


def test_container_restarts_cli_exits_alarm_when_the_delivery_fails() -> None:
    rig = _Rig()
    rig.healthy()
    rig.reader.readings["writer"] = (3, "running")
    rig.ledger.refuse = "ledger host unreachable"
    code = run_container_restarts(
        "container-restarts",
        EnumContainerRestartsFault.NONE,
        overlay=_example_overlay(),
        handler=rig.handler,
        out=lambda _: None,
    )
    assert code == 2


def test_container_restarts_inmemory_backend_builds_the_fixture_sources() -> None:
    overlay = _example_overlay()
    assert overlay.container_restarts is not None
    handler = build_container_restarts_handler(overlay, overlay.container_restarts)
    assert handler.handle(_command()).reasons == ("no-bounds",)


def test_container_restarts_runtime_backend_builds_the_manifest_and_ssh_sources() -> (
    None
):
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    raw["bus"]["backend"] = "runtime"
    overlay = ModelLabAlarmOverlay.model_validate(raw)
    assert overlay.container_restarts is not None
    handler = build_container_restarts_handler(overlay, overlay.container_restarts)
    assert isinstance(handler._bounds, YamlLaneManifestBounds)
    assert isinstance(handler._reader, SshDockerRestartReader)


# --- the runtime adapters against a manifest file and a stand-in docker: the real adapters, no mocks ----------------


def _manifest(tmp_path: Path, lanes: object) -> Path:
    path = tmp_path / "lane-manifest.yaml"
    path.write_text(yaml.safe_dump({"lanes": lanes}), encoding="utf-8")
    return path


_LANES = {
    "dev": {
        "services": [
            {"name": "runtime", "restart_bound": 5},
            {"name": "writer", "restart_bound": 0},
            {"name": "no-bound", "kind": "service"},
        ]
    },
    "other": {"services": [{"name": "elsewhere", "restart_bound": 9}]},
}


def test_manifest_bounds_read_the_restart_bound_entries_of_the_census_lane(
    tmp_path: Path,
) -> None:
    path = _manifest(tmp_path, _LANES)
    bounds = YamlLaneManifestBounds(str(path), "dev", {}).bounds()
    assert bounds == {"runtime": 5, "writer": 0}


def test_manifest_bounds_resolve_the_workspace_root_variable(tmp_path: Path) -> None:
    _manifest(tmp_path, _LANES)
    source = YamlLaneManifestBounds(
        "${CONFIG_ROOT}/lane-manifest.yaml", "dev", {"CONFIG_ROOT": str(tmp_path)}
    )
    assert source.bounds() == {"runtime": 5, "writer": 0}


def test_indeterminate_manifest_bounds_refuse_an_unset_variable() -> None:
    with pytest.raises(
        RestartBoundsUnreadableError, match="unset variable CONFIG_ROOT"
    ):
        YamlLaneManifestBounds("${CONFIG_ROOT}/m.yaml", "dev", {}).bounds()


@pytest.mark.parametrize(
    ("lanes", "lane", "message"),
    [
        (_LANES, "absent", "unknown census lane 'absent'"),
        ({"dev": {"services": [{"name": "a"}]}}, "dev", "declares no restart_bound"),
        (
            {"dev": {"services": [{"name": "a", "restart_bound": -1}]}},
            "dev",
            "restart_bound must be a non-negative integer",
        ),
        (
            {"dev": {"services": [{"name": "a", "restart_bound": True}]}},
            "dev",
            "restart_bound must be a non-negative integer",
        ),
        (
            {
                "dev": {"services": [{"name": "a", "restart_bound": 1}]},
                "bad": {"services": [{"name": "b", "restart_bound": "x"}]},
            },
            "dev",
            "bad/b: restart_bound must be a non-negative integer",
        ),
    ],
)
def test_indeterminate_manifest_bounds_refuse_what_cannot_be_read_as_a_bound(
    tmp_path: Path, lanes: object, lane: str, message: str
) -> None:
    path = _manifest(tmp_path, lanes)
    with pytest.raises(RestartBoundsUnreadableError, match=message):
        YamlLaneManifestBounds(str(path), lane, {}).bounds()


def test_indeterminate_manifest_bounds_refuse_a_missing_or_unshaped_manifest(
    tmp_path: Path,
) -> None:
    with pytest.raises(RestartBoundsUnreadableError, match="unreadable"):
        YamlLaneManifestBounds(str(tmp_path / "absent.yaml"), "dev", {}).bounds()
    path = tmp_path / "flat.yaml"
    path.write_text("- not a mapping\n", encoding="utf-8")
    with pytest.raises(RestartBoundsUnreadableError, match="missing 'lanes'"):
        YamlLaneManifestBounds(str(path), "dev", {}).bounds()


def _docker(tmp_path: Path, body: str) -> tuple[str, ...]:
    script = tmp_path / "fake-docker"
    script.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return (str(script),)


def test_ssh_docker_reader_reads_the_count_and_status_the_inspect_prints(
    tmp_path: Path,
) -> None:
    command = _docker(tmp_path, 'echo "7 running"')
    assert SshDockerRestartReader(command).read("runtime", 5.0) == (7, "running")


def test_ssh_docker_reader_quotes_the_arguments_behind_a_remote_prefix(
    tmp_path: Path,
) -> None:
    log = tmp_path / "argv.txt"
    command = _docker(tmp_path, f'printf "%s\\n" "$@" > {log}; echo "0 running"')
    SshDockerRestartReader(command).read("run time", 5.0)
    assert log.read_text(encoding="utf-8").splitlines() == [
        "inspect",
        "-f",
        "'{{.RestartCount}} {{.State.Status}}'",
        "'run time'",
    ]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('echo "no such object" >&2; exit 1', "exited 1: no such object"),
        ("echo ''", "printed"),
        ('echo "7"', "printed"),
        ('echo "many running"', "is not an integer"),
    ],
)
def test_indeterminate_ssh_docker_reader_never_returns_a_count_it_did_not_read(
    tmp_path: Path, body: str, message: str
) -> None:
    command = _docker(tmp_path, body)
    with pytest.raises(ContainerUnreadableError, match=message):
        SshDockerRestartReader(command).read("runtime", 5.0)


def test_indeterminate_ssh_docker_reader_names_a_docker_that_cannot_start(
    tmp_path: Path,
) -> None:
    with pytest.raises(ContainerUnreadableError, match="FileNotFoundError"):
        SshDockerRestartReader((str(tmp_path / "no-such-docker"),)).read("c", 5.0)


def test_indeterminate_ssh_docker_reader_names_a_docker_that_times_out(
    tmp_path: Path,
) -> None:
    command = _docker(tmp_path, "sleep 5")
    with pytest.raises(ContainerUnreadableError, match="TimeoutExpired"):
        SshDockerRestartReader(command).read("c", 0.2)


def test_container_restarts_real_adapters_read_a_manifest_and_a_docker_end_to_end(
    tmp_path: Path,
) -> None:
    path = _manifest(tmp_path, _LANES)
    command = _docker(
        tmp_path,
        'for last; do :; done; case "$last" in *runtime*) echo "9 running";; *) echo "0 running";; esac',
    )
    handler = HandlerContainerRestarts(
        settings=_settings(),
        bounds=YamlLaneManifestBounds(str(path), "dev", {}),
        reader=SshDockerRestartReader(command),
        pods=None,
    )
    result = handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert [line.partition(": ")[0] for line in result.alarms] == ["runtime"]


def test_alarm_fix_cause_container_restarts_is_a_declared_fix_cause_source() -> None:
    from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
        load_alarm_severity_table,
    )
    from omnimarket.nodes.node_lab_alarm.models.model_alarm_severity import (
        EnumAlarmSeverity,
    )

    table = load_alarm_severity_table()
    source = next(s for s in table.sources if s.condition == CONDITION)
    assert source.severity is EnumAlarmSeverity.FIX_CAUSE
    assert source.cause.strip()


def test_alarm_fix_cause_restart_alarm_carries_the_crash_line() -> None:
    rig = _Rig()
    rig.healthy()
    rig.reader.readings["broker"] = (6, "running")
    rig.reader.crash_lines["broker"] = "Segmentation fault on shard 3 (abort_old_txes)"
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert result.alarms == (
        "broker: container broker has restarted 6 times, past its declared bound of 5; "
        "status running; crash: Segmentation fault on shard 3 (abort_old_txes)",
    )
    assert len(rig.channel.posts) == 1, "one FIX-CAUSE post per new condition"
    assert "Segmentation fault on shard 3" in str(rig.channel.posts[0])


def test_alarm_fix_cause_restart_alarm_without_a_crash_line_still_raises() -> None:
    rig = _Rig()
    rig.healthy()
    rig.reader.readings["writer"] = (3, "restarting")
    result = rig.handler.handle(_command(write=False))
    assert result.alarms[0].endswith("status restarting; crash: none found")


def test_alarm_fix_cause_ssh_reader_reads_the_crash_line_from_the_logs(
    tmp_path: Path,
) -> None:
    command = _docker(
        tmp_path,
        'if [ "$1" = logs ]; then printf "ok\\nSegmentation fault at 0x0\\nrestarting\\n"; '
        'else echo "7 running"; fi',
    )
    reader = SshDockerRestartReader(command)
    assert reader.crash_line("broker", 5.0) == "Segmentation fault at 0x0"


# --- the Kubernetes half (AC4): the declared namespaces' containers -------------------------------------------------


def _kube_settings(*namespaces: str) -> ModelContainerRestartsSettings:
    return _settings().model_copy(
        update={
            "kubernetes": ModelPodRestartSettings(
                namespaces=tuple(
                    ModelPodRestartNamespace(
                        namespace=name,
                        restart_bound=3,
                        container_bounds={"writer": 0},
                    )
                    for name in namespaces or ("ns-a",)
                ),
                kubectl_command=("kubectl",),
                timeout_seconds=30,
            )
        }
    )


def _pod(
    container: str = "query", restarts: int = 0, reason: str = "", pod: str = "api-0"
) -> ModelPodContainerRead:
    return ModelPodContainerRead(
        pod=pod, container=container, restarts=restarts, termination_reason=reason
    )


class _KubeRig(_Rig):
    def __init__(self, *namespaces: str) -> None:
        self.pods = InMemoryPodRestartReader()
        self.pods.pods = {"ns-a": (_pod(),)}
        super().__init__(settings=_kube_settings(*namespaces), pods=self.pods)
        self.healthy()


def test_kubernetes_a_healthy_namespace_is_ok_and_raises_nothing() -> None:
    rig = _KubeRig()
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.OK
    assert result.alarms == ()
    assert "ns-a: 1 containers read" in result.evidence
    assert rig.channel.posts == []


def test_kubernetes_a_container_killed_for_memory_is_named_at_once() -> None:
    rig = _KubeRig()
    rig.pods.pods = {"ns-a": (_pod(restarts=1, reason="OOMKilled"),)}
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert result.alarms == (
        "ns-a/api-0/query: container query of pod api-0 in namespace ns-a was killed "
        "for its memory limit (OOMKilled); restarted 1 times, declared bound 3",
    )
    assert result.delivery == (
        f"{CONDITION}:ns-a/api-0/query channel=delivered ledger=delivered",
    )


def test_kubernetes_a_memory_kill_that_never_restarted_is_named() -> None:
    rig = _KubeRig()
    rig.pods.pods = {"ns-a": (_pod(reason="OOMKilled"),)}
    assert rig.handler.handle(_command()).outcome is EnumContainerRestartsOutcome.ALARM


def test_kubernetes_restarts_past_the_declared_bound_are_named_and_equal_is_not() -> (
    None
):
    rig = _KubeRig()
    rig.pods.pods = {
        "ns-a": (
            _pod("query", 3, "Error"),
            _pod("relay", 4, "Error"),
            _pod("writer", 1),
        )
    }
    result = rig.handler.handle(_command(write=False))
    assert [line.partition(": ")[0] for line in result.alarms] == [
        "ns-a/api-0/relay",
        "ns-a/api-0/writer",
    ]
    assert "restarted 4 times, past its declared bound of 3" in result.alarms[0]
    assert "past its declared bound of 0" in result.alarms[1]


def test_kubernetes_a_bound_of_zero_names_the_first_restart_after_a_clean_exit() -> (
    None
):
    """A runtime stopped by its liveness probe can end Completed: a bound of 0 names it at restart one."""
    settings = _kube_settings()
    assert settings.kubernetes is not None
    cluster = settings.kubernetes.model_copy(
        update={
            "namespaces": (ModelPodRestartNamespace(namespace="ns-a", restart_bound=0),)
        }
    )
    pods = InMemoryPodRestartReader()
    pods.pods = {"ns-a": (_pod(restarts=1, reason="Completed"),)}
    rig = _Rig(settings=settings.model_copy(update={"kubernetes": cluster}), pods=pods)
    rig.healthy()

    result = rig.handler.handle(_command())

    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert "has restarted 1 times, past its declared bound of 0" in result.alarms[0]
    assert len(rig.channel.posts) == 1


def test_kubernetes_an_unreadable_namespace_is_indeterminate_never_healthy() -> None:
    rig = _KubeRig()
    rig.pods.unreadable["ns-a"] = "kubectl get pods -n ns-a exited 1: forbidden"
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.INDETERMINATE
    assert result.reasons == ("unreadable:ns-a",)
    assert "forbidden" in result.evidence
    assert rig.channel.posts == []


def test_kubernetes_a_memory_kill_is_named_when_another_source_is_unreadable() -> None:
    rig = _KubeRig("ns-a", "ns-b")
    rig.pods.pods = {"ns-a": (_pod(restarts=1, reason="OOMKilled"),)}
    rig.pods.unreadable["ns-b"] = "gone"
    rig.reader.unreadable["broker"] = "no such container"
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert [line.partition(": ")[0] for line in result.alarms] == ["ns-a/api-0/query"]
    assert result.reasons == ("unreadable:broker", "unreadable:ns-b")
    assert len(rig.channel.posts) == 1


def test_kubernetes_is_still_read_when_the_docker_bounds_cannot_be_read() -> None:
    rig = _KubeRig()
    rig.bounds.unreadable = "manifest gone"
    result = rig.handler.handle(_command(write=False))
    assert result.outcome is EnumContainerRestartsOutcome.INDETERMINATE
    assert result.reasons == ("bounds-unreadable",)
    rig.pods.pods = {"ns-a": (_pod(reason="OOMKilled"),)}
    assert (
        rig.handler.handle(_command(write=False)).outcome
        is EnumContainerRestartsOutcome.ALARM
    )


def test_kubernetes_declared_with_no_pod_reader_is_indeterminate() -> None:
    rig = _Rig()
    rig.healthy()
    handler = HandlerContainerRestarts(
        settings=_kube_settings(), bounds=rig.bounds, reader=rig.reader, pods=None
    )
    result = handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.INDETERMINATE
    assert result.reasons == ("unreadable:ns-a",)


def _pod_list(*statuses: dict[str, object], key: str = "containerStatuses") -> str:
    return json.dumps(
        {"items": [{"metadata": {"name": "api-0"}, "status": {key: list(statuses)}}]}
    )


def _kubectl(tmp_path: Path, document: str) -> tuple[str, ...]:
    (tmp_path / "pods.json").write_text(document, encoding="utf-8")
    return _docker(
        tmp_path,
        f'printf "%s " "$@" > {tmp_path / "argv.txt"}; cat {tmp_path / "pods.json"}',
    )


def test_kubernetes_kubectl_reader_reads_restarts_and_the_last_termination_reason(
    tmp_path: Path,
) -> None:
    command = _kubectl(
        tmp_path,
        _pod_list(
            {
                "name": "query",
                "restartCount": 2,
                "state": {"running": {}},
                "lastState": {"terminated": {"reason": "OOMKilled"}},
            },
            {
                "name": "job",
                "restartCount": 0,
                "state": {"terminated": {"reason": "OOMKilled"}},
                "lastState": {},
            },
        ),
    )
    assert KubectlPodRestartReader(command).read("ns-a", 5.0) == (
        _pod("query", 2, "OOMKilled"),
        _pod("job", 0, "OOMKilled"),
    )
    assert (tmp_path / "argv.txt").read_text(encoding="utf-8").split() == [
        "get",
        "pods",
        "-n",
        "ns-a",
        "-o",
        "json",
    ]


def test_kubernetes_an_error_end_after_a_memory_kill_is_named_memory_killed(
    tmp_path: Path,
) -> None:
    command = _kubectl(
        tmp_path,
        _pod_list(
            {
                "name": "query",
                "restartCount": 2,
                "state": {"terminated": {"reason": "Error"}},
                "lastState": {"terminated": {"reason": "OOMKilled"}},
            }
        ),
    )
    rig = _KubeRig()
    rig.pods.pods = {"ns-a": KubectlPodRestartReader(command).read("ns-a", 5.0)}
    result = rig.handler.handle(_command())
    assert result.outcome is EnumContainerRestartsOutcome.ALARM
    assert result.alarms == (
        "ns-a/api-0/query: container query of pod api-0 in namespace ns-a was killed "
        "for its memory limit (OOMKilled); restarted 2 times, declared bound 3",
    )


def test_kubernetes_kubectl_reader_reads_init_containers(tmp_path: Path) -> None:
    command = _kubectl(
        tmp_path,
        _pod_list({"name": "init", "restartCount": 7}, key="initContainerStatuses"),
    )
    assert KubectlPodRestartReader(command).read("ns-a", 5.0) == (_pod("init", 7),)


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ("", "not a pod list"),
        ("SECRET-VALUE {", "not a pod list"),
        ("[]", "not a pod list"),
        ('{"items": []}', "no container"),
        (_pod_list({"name": "query"}), "not a pod list"),
    ],
)
def test_kubernetes_kubectl_reader_refuses_what_it_cannot_read(
    tmp_path: Path, document: str, message: str
) -> None:
    command = _kubectl(tmp_path, document)
    with pytest.raises(PodsUnreadableError, match=message) as caught:
        KubectlPodRestartReader(command).read("ns-a", 5.0)
    assert "SECRET-VALUE" not in str(caught.value), "the answer is never echoed"


def test_kubernetes_kubectl_reader_names_a_refused_a_missing_and_a_slow_kubectl(
    tmp_path: Path,
) -> None:
    refused = _docker(tmp_path, 'echo "pods is forbidden" >&2; exit 1')
    with pytest.raises(PodsUnreadableError, match="exited 1: pods is forbidden"):
        KubectlPodRestartReader(refused).read("ns-a", 5.0)
    with pytest.raises(PodsUnreadableError, match="FileNotFoundError"):
        KubectlPodRestartReader((str(tmp_path / "absent"),)).read("ns-a", 5.0)
    with pytest.raises(PodsUnreadableError, match="TimeoutExpired"):
        KubectlPodRestartReader(_docker(tmp_path, "sleep 5")).read("ns-a", 0.2)


def test_kubernetes_inmemory_reader_refuses_a_namespace_it_has_no_fixture_for() -> None:
    with pytest.raises(PodsUnreadableError):
        InMemoryPodRestartReader().read("ns-a", 1.0)


def test_kubernetes_block_is_optional_and_wires_the_backend_reader() -> None:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    raw["bus"]["backend"] = "runtime"
    overlay = ModelLabAlarmOverlay.model_validate(raw)
    settings = overlay.container_restarts
    assert settings is not None
    assert settings.kubernetes is not None
    handler = build_container_restarts_handler(overlay, settings)
    assert isinstance(handler._pods, KubectlPodRestartReader)
    del raw["container_restarts"]["kubernetes"]
    overlay = ModelLabAlarmOverlay.model_validate(raw)
    assert overlay.container_restarts is not None
    handler = build_container_restarts_handler(overlay, overlay.container_restarts)
    assert handler._pods is None
