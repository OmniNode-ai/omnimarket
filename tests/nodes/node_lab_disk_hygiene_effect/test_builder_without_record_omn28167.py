# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dedicated builder whose record is gone is removed when nothing uses it, and the pass says what it freed (OMN-28167).

A CI job keeps the record of its builder in its own home, so the host's prune answers `no builder found` while the
builder's container runs. That answer alone does not show the job ended: an open client session or a young container
keeps the builder.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.docker_engine import (
    ModelDockerEngineRequest,
    ModelDockerEngineResult,
)
from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    HandlerDockerEngine,
    command_for,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect import runtime_lab_disk_hygiene_tick
from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers import (
    handler_lab_disk_hygiene as handler_module,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers.handler_lab_disk_hygiene import (
    HandlerLabDiskHygiene,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_deployment import (
    ModelLabDiskHygieneDeployment,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_request import (
    ModelLabDiskHygieneRequest,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.runtime_lab_disk_hygiene_tick import (
    run_once,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
OLD = "2026-12-28T15:55:56.088833199Z"
YOUNG = "2026-12-30T11:00:00.000000000Z"
NODE = "buildx_buildkit_builder-0a1b2c3d0"
BUILDER = "builder-0a1b2c3d"
ORDINARY = "buildx_buildkit_onex-shared0"
NO_RECORD = 'ERROR: no builder "{}" found\n'


class _EngineNode:
    """The Docker engine node's commands over the modelled engine's runner, stripping output as the node does."""

    def __init__(self, run: Any) -> None:
        self._run = run

    def handle(self, request: ModelDockerEngineRequest) -> ModelDockerEngineResult:
        argv = command_for(request)
        proc = self._run(list(argv), timeout=request.timeout_s)
        return ModelDockerEngineResult(
            operation=request.operation,
            argv=argv,
            code=proc.returncode,
            detail=proc.stderr.strip(),
            output=proc.stdout.strip(),
        )


def _rendered(template: str, node: str) -> str:
    """The engine renders the handler's own template, so a wrong separator in it shows."""
    out = template.replace("{{.Created}}", OLD).replace("{{json .ExecIDs}}", "null")
    mount = '{{range .Mounts}}{{if eq .Destination "/var/lib/buildkit"}}{{.Name}}{{end}}{{end}}'
    return out.replace(mount, f"{node}_state") + "\n"


class Engine:
    """The docker calls of one host. A builder listed in ``records`` prunes; any other is not found."""

    def __init__(
        self,
        nodes: Sequence[str] = (NODE, ORDINARY),
        records: Sequence[str] = ("onex-shared",),
        inspect: dict[str, str] | None = None,
        du: tuple[int, str] = (
            0,
            "ID\tRECLAIMABLE\tSIZE\nReclaimable:\t12.3GB\nTotal:\t\t12.3GB\n",
        ),
        fail: dict[str, str] | None = None,
    ) -> None:
        self.nodes, self.records, self.du = list(nodes), set(records), du
        self.inspect = inspect or {}
        self.fail = fail or {}
        self.calls: list[list[str]] = []
        self.size_timeouts: list[int] = []

    def run(self, argv: Sequence[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.calls.append(argv)
        verb = " ".join(argv[1:3])
        if verb in self.fail:
            return subprocess.CompletedProcess(argv, 1, "", self.fail[verb])
        out = ""
        if argv[1] == "version":
            out = "29.8.1\n"
        elif verb == "ps --filter":
            out = "".join(f"{n}\n" for n in self.nodes)
        elif verb == "buildx prune":
            builder = argv[argv.index("--builder") + 1]
            if builder not in self.records:
                return subprocess.CompletedProcess(
                    argv, 1, "", NO_RECORD.format(builder)
                )
            out = "Total:\t2.5GB\n"
        elif verb == "image prune":
            out = "Deleted Images:\nx\nTotal reclaimed space: 1.2GB\n"
        elif verb == "builder prune":
            out = "Total:\t0B\n"
        elif argv[1] == "inspect" and argv[-1].startswith("buildx_buildkit_"):
            out = self.inspect.get(argv[-1], _rendered(argv[3], argv[-1]))
        elif argv[1] == "exec":
            self.size_timeouts.append(kw.get("timeout", 0))
            return subprocess.CompletedProcess(argv, self.du[0], self.du[1], "")
        return subprocess.CompletedProcess(argv, 0, out, "")

    def removals(self) -> list[list[str]]:
        return [c[1:] for c in self.calls if c[1] == "rm" or c[1:3] == ["volume", "rm"]]


def _handle(tmp: Path, engine: Engine, **kw: Any) -> Any:
    (tmp / "census.yaml").write_text("lanes: {}\n")
    return HandlerLabDiskHygiene(
        overlay=ModelLabDiskHygieneDeployment("census.yaml"),
        run=engine.run,
        engine=_EngineNode(engine.run),
        disk_free=lambda _: 1,
        which=lambda name: "d" if name == "docker" else None,
        now=lambda: NOW,
    ).handle(ModelLabDiskHygieneRequest(tmp, **kw))


def test_an_old_builder_without_a_record_and_no_client_is_removed(
    tmp_path: Path,
) -> None:
    engine = Engine()

    result = _handle(tmp_path, engine)

    assert engine.removals() == [["rm", "-f", NODE]]
    assert not any(call[1] == "volume" and "rm" in call for call in engine.calls)
    assert result.errors == ()
    assert result.removed_builders == (BUILDER,)
    assert result.kept_builders == ()


def test_the_line_says_what_each_step_gave_back(tmp_path: Path) -> None:
    line = _handle(tmp_path, Engine()).line

    assert "builders_removed=1" in line
    assert f"volumes_kept={NODE}_state:12.3GB" in line
    assert f"builder_leftover:{BUILDER}:" not in line
    assert "images:1.2GB" in line
    assert "build_cache:0B" in line
    assert "builder_cache:onex-shared:2.5GB" in line


def test_a_size_that_cannot_be_read_is_said_and_the_builder_still_goes(
    tmp_path: Path,
) -> None:
    engine = Engine(du=(1, "Total:\t9.9GB\n"))

    result = _handle(tmp_path, engine)

    assert result.removed_builders == (BUILDER,)
    assert f"volumes_kept={NODE}_state:size-unread" in result.line


@pytest.mark.parametrize(
    "facts",
    [
        f'{OLD}\t["a1b2"]\t{NODE}_state\n',
        f"{YOUNG}\tnull\t{NODE}_state\n",
        f"0001-01-01T00:00:00Z\tnull\t{NODE}_state\n",
    ],
    ids=["a-client-is-connected", "created-an-hour-ago", "no-creation-time"],
)
def test_a_builder_something_may_use_is_kept_and_is_no_error(
    tmp_path: Path, facts: str
) -> None:
    engine = Engine(inspect={NODE: facts})

    result = _handle(tmp_path, engine)

    assert engine.removals() == []
    assert result.kept_builders == (BUILDER,)
    assert result.removed_builders == ()
    assert result.errors == ()
    assert "builders_kept=1" in result.line


def test_the_age_bar_is_the_contracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        handler_module,
        "_leftover_limits",
        lambda: {
            "idle_age_hours": 1,
            "size_read_timeout_seconds": 7,
            "state_dir": "/var/lib/buildkit",
        },
    )
    engine = Engine(inspect={NODE: f"{YOUNG}\tnull\t{NODE}_state\n"})

    _handle(tmp_path, engine)

    assert engine.removals()[0] == ["rm", "-f", NODE]
    assert engine.size_timeouts == [7]


def test_one_node_in_use_keeps_every_node_of_the_builder(tmp_path: Path) -> None:
    second = "buildx_buildkit_builder-0a1b2c3d1"
    engine = Engine(
        nodes=(NODE, second),
        inspect={second: f'{OLD}\t["a1b2"]\t{second}_state\n'},
    )

    result = _handle(tmp_path, engine)

    assert engine.removals() == []
    assert result.kept_builders == (BUILDER,)


@pytest.mark.parametrize(
    "facts",
    ["", "garbage\n", f"{OLD}\tnot-json\tv\n", f"{OLD}\t5\tv\n"],
    ids=["empty", "one-field", "not-json", "not-a-list"],
)
def test_facts_that_cannot_be_read_keep_the_builder_and_are_an_error(
    tmp_path: Path, facts: str
) -> None:
    engine = Engine(inspect={NODE: facts})

    result = _handle(tmp_path, engine)

    assert engine.removals() == []
    assert result.kept_builders == (BUILDER,)
    assert any(f"builder_leftover:{BUILDER}" in error for error in result.errors)


def test_a_failed_inspect_keeps_the_builder_and_is_an_error(tmp_path: Path) -> None:
    engine = Engine(fail={"inspect --format": "daemon gone"})

    result = _handle(tmp_path, engine)

    assert engine.removals() == []
    assert any("daemon gone" in error for error in result.errors)


def test_a_failed_removal_is_an_error_and_keeps_the_volume(tmp_path: Path) -> None:
    engine = Engine(fail={"rm -f": "cannot remove"})

    result = _handle(tmp_path, engine)

    assert [c[0] for c in engine.removals()] == ["rm"]
    assert result.removed_builders == ()
    assert any("cannot remove" in error for error in result.errors)
    assert "volumes_kept=" not in result.line


def test_every_node_of_a_removed_builder_keeps_and_lists_its_volume(
    tmp_path: Path,
) -> None:
    second = "buildx_buildkit_builder-0a1b2c3d1"
    engine = Engine(nodes=(NODE, second))

    result = _handle(tmp_path, engine)

    assert engine.removals() == [["rm", "-f", NODE], ["rm", "-f", second]]
    assert [(v.volume, v.size) for v in result.kept_volumes] == [
        (f"{NODE}_state", "12.3GB"),
        (f"{second}_state", "12.3GB"),
    ]
    assert f"volumes_kept={NODE}_state:12.3GB,{second}_state:12.3GB" in result.line


def test_any_other_prune_failure_stays_an_error_and_removes_nothing(
    tmp_path: Path,
) -> None:
    engine = Engine(fail={"buildx prune": "context deadline exceeded"})

    result = _handle(tmp_path, engine)

    assert engine.removals() == []
    assert len([e for e in result.errors if "context deadline" in e]) == 2


def test_dry_run_and_a_second_pass_remove_nothing(tmp_path: Path) -> None:
    dry = Engine()
    _handle(tmp_path, dry, dry_run=True)
    second = Engine(nodes=(ORDINARY,))
    result = _handle(tmp_path, second)

    assert (dry.removals(), second.removals()) == ([], [])
    assert result.errors == ()


def test_an_unreadable_census_keeps_every_builder(tmp_path: Path) -> None:
    engine = Engine()

    result = HandlerLabDiskHygiene(
        overlay=ModelLabDiskHygieneDeployment("missing.yaml"),
        run=engine.run,
        engine=_EngineNode(engine.run),
        disk_free=lambda _: 1,
        which=lambda name: "d" if name == "docker" else None,
        now=lambda: NOW,
    ).handle(ModelLabDiskHygieneRequest(tmp_path))

    assert engine.removals() == []
    assert result.kept_builders == (BUILDER,)


def test_a_builder_a_declared_lane_names_is_kept(tmp_path: Path) -> None:
    engine = Engine()
    census = tmp_path / "declared.yaml"
    census.write_text(
        f"lanes:\n  lane-a:\n    services:\n      - name: {NODE}\n",
        encoding="utf-8",
    )

    result = _handle(tmp_path, engine, census=census)

    assert engine.removals() == []
    assert result.kept_builders == (BUILDER,)


def test_a_builder_with_no_state_volume_frees_at_its_removal(tmp_path: Path) -> None:
    engine = Engine(inspect={NODE: f"{OLD}\tnull\t\n"})

    result = _handle(tmp_path, engine)

    assert engine.removals() == [["rm", "-f", NODE]]
    assert f"builder_leftover:{BUILDER}:12.3GB" in result.line


def test_a_failed_inspect_is_not_read_from_what_it_printed(tmp_path: Path) -> None:
    engine = Engine()

    def run(argv: Sequence[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        done = engine.run(argv, **kw)
        if list(argv)[1] == "inspect":
            done.returncode = 1
        return done

    (tmp_path / "census.yaml").write_text("lanes: {}\n")
    result = HandlerLabDiskHygiene(
        overlay=ModelLabDiskHygieneDeployment("census.yaml"),
        run=run,
        engine=_EngineNode(run),
        disk_free=lambda _: 1,
        which=lambda name: "d" if name == "docker" else None,
        now=lambda: NOW,
    ).handle(ModelLabDiskHygieneRequest(tmp_path))

    assert engine.removals() == []
    assert result.kept_builders == (BUILDER,)


def test_the_size_read_is_bounded_well_under_the_units_time_limit(
    tmp_path: Path,
) -> None:
    engine = Engine()

    _handle(tmp_path, engine)

    assert engine.size_timeouts == [120]


def test_the_tick_line_says_which_builder_went(tmp_path: Path) -> None:
    engine = Engine()
    (tmp_path / "census.yaml").write_text("lanes: {}\n")
    handler = HandlerLabDiskHygiene(
        overlay=ModelLabDiskHygieneDeployment("census.yaml"),
        run=engine.run,
        engine=_EngineNode(engine.run),
        disk_free=lambda _: 1,
        which=lambda name: "d" if name == "docker" else None,
        now=lambda: NOW,
    )

    code, line = run_once(registry_root=tmp_path, dry_run=False, handler=handler)

    assert code == 0
    assert f"volumes_kept={NODE}_state:12.3GB" in str(line["line"])


def test_the_tick_entry_point_wires_the_docker_engine_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: dict[str, Any] = {}

    def record(**kwargs: Any) -> Any:
        built.update(kwargs)
        raise RuntimeError("built")

    monkeypatch.setattr(runtime_lab_disk_hygiene_tick, "HandlerLabDiskHygiene", record)
    with pytest.raises(RuntimeError, match="built"):
        runtime_lab_disk_hygiene_tick.run_once(registry_root=tmp_path, dry_run=True)
    assert isinstance(built["engine"], HandlerDockerEngine)
