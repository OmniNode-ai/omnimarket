# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab worker unit has a declared size limit on what it may write (OMN-28167 AC135).

The end-to-end tests start a worker through the launcher's own start and the real guard program: the limit comes
from the host's kept copy of the settings record, the worker really writes, and the guard's end record is read
back from disk. Modules the change adds are imported inside the tests that need them, so on the merge base the
end-to-end test collects and fails for its own reason: the write past the limit goes through.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

import omnimarket
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.lane_closeout.model_lane_guard_end_record import (
    ModelLaneGuardEndRecord,
)
from omnimarket.models.overlay_store import ModelOverlayStoreRecord
from omnimarket.models.overlay_store.model_overlay_store import document_digest
from omnimarket.nodes.node_lane_guard_unit_effect import (
    runtime_lane_guard_host as host,
)
from omnimarket.nodes.node_lane_guard_unit_effect.handlers import (
    handler_lane_guard_unit as launcher,
)

LANE = "limit-lane"
HOST = "limithost"
MIB = 1024**2
LIMIT = 4 * MIB
CHUNKS = 40

#: Writes CHUNKS files of 1 MiB into the folder it starts in, a quarter second apart, then says it finished.
WRITER = f"""
import os, pathlib, time
for index in range({CHUNKS}):
    pathlib.Path(f"chunk{{index}}").write_bytes(os.urandom({MIB}))
    time.sleep(0.25)
pathlib.Path("finished").write_text("yes")
"""


@dataclass
class Lab:
    """One host: a home that holds the kept settings, a worker's run folder, its registry and its records."""

    root: Path

    def __post_init__(self) -> None:
        self.run = self.root / "runs" / "rlane-limit"
        self.home = self.root / "home"
        self.registry = self.root / "registry"
        self.records = self.root / "records"
        for folder in (self.run, self.home, self.registry):
            folder.mkdir(parents=True)

    def settings(self, hosts: dict[str, object]) -> None:
        """The host's kept copy of the settings record, as the store reader writes it."""
        now, document = datetime.now(UTC), {"hosts": hosts}
        FileOverlaySnapshot(self.home / ".local/state/onex/overlay-store").write(
            ModelOverlayStoreRecord(
                overlay_id="lane_write_limit",
                digest=document_digest(document),
                document=document,
                source_ref="lane_write_limit@test",
                loaded_by="test",
                loaded_at=now,
            ),
            written_at=now,
        )

    def enter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The process is the worker's launcher on this host, measuring every fifth of a second."""
        for name in [n for n in os.environ if n.startswith("ONEX_LANE_")]:
            monkeypatch.delenv(name)
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("OMNI_HOME", str(self.registry))
        monkeypatch.setenv("XDG_STATE_HOME", str(self.root / "state"))
        monkeypatch.setenv("PYTHONPATH", str(Path(omnimarket.__file__).parents[1]))
        monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
        monkeypatch.chdir(self.run)
        source = Path(launcher.__file__).parents[1] / "contract.yaml"
        contract = yaml.safe_load(source.read_text(encoding="utf-8"))
        contract.get("write_limit", {})["interval_s"] = 0.2
        short = self.root / "contract.yaml"
        short.write_text(yaml.safe_dump(contract), encoding="utf-8")
        monkeypatch.setattr(launcher, "CONTRACT", short, raising=False)

    def start(self) -> tuple[int, ModelLaneGuardEndRecord | None]:
        unit = f"{host.UNIT_PREFIX}{LANE}-{uuid.uuid4().hex[:8]}"
        handler = launcher.HandlerLaneGuardUnit(
            cap_reader=lambda _name: 10_000, lock_path=self.root / "admission.lock"
        )
        code = launcher.main(
            [
                *("--host-name", HOST, "run", "--unit", unit, "--lane", LANE),
                *("--runtime-s", "120", "--stop-notice-s", "1"),
                *("--record-dir", str(self.records)),
                *("--worktrees-dir", str(self.registry / "omni_worktrees")),
                *("--git-timeout-s", "20", "--max-trees", "5"),
                *("--", sys.executable, "-c", WRITER),
            ],
            handler,
        )
        path = self.records / f"{unit}.json"
        if not path.is_file():
            return code, None
        return code, ModelLaneGuardEndRecord.model_validate(
            json.loads(path.read_text(encoding="utf-8"))
        )


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def test_a_worker_that_writes_past_its_limit_is_stopped_and_named(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab.settings({HOST: {"max_bytes": LIMIT}})
    lab.enter(monkeypatch)

    _code, record = lab.start()

    assert not (lab.run / "finished").exists(), "the write past the limit went through"
    assert len(list(lab.run.glob("chunk*"))) < CHUNKS
    assert record is not None
    assert record.cause == "write_limit"
    assert record.write_limit_bytes == LIMIT
    assert record.written_bytes is not None
    assert record.written_bytes > LIMIT


def test_a_host_with_no_limit_runs_the_worker_as_before(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab.settings({"anotherhost": {"max_bytes": LIMIT}})
    lab.enter(monkeypatch)

    code, record = lab.start()

    assert code == 0
    assert record is None
    assert (lab.run / "finished").exists()


def test_the_launcher_names_the_workers_own_folders_and_no_wider_one(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab.settings({HOST: {"max_bytes": LIMIT}})
    lab.enter(monkeypatch)
    unit = f"{host.UNIT_PREFIX}{LANE}-abc"

    env = launcher.read_write_limit_env(unit, HOST, LANE)

    declared = json.loads(env[host.WRITE_LIMIT_ENV])
    assert declared["limit_bytes"] == LIMIT
    assert declared["paths"] == [
        str(lab.run),
        f"{lab.run}.ctx",
        f"{lab.registry}/omni_worktrees/{LANE}",
    ]
    # A worker started in the home folder is not measured on everything the home holds, and one with no lane name
    # is not measured on every lane's worktrees.
    monkeypatch.chdir(lab.home)
    env = launcher.read_write_limit_env(unit, HOST, "")
    assert json.loads(env[host.WRITE_LIMIT_ENV])["paths"] == [f"{lab.home}.ctx"]


def test_settings_that_cannot_be_read_apply_no_limit_and_say_so(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.settings({HOST: {"max_bytes": "not a number"}})
    lab.enter(monkeypatch)

    assert launcher.read_write_limit_env("onexlane-x-1", HOST, LANE) == {}

    assert "not_applied" in capsys.readouterr().err


def test_the_measurement_counts_each_file_once_and_stops_past_the_limit(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_lane_guard_unit_effect.handlers.handler_write_limit import (
        HandlerWriteLimit,
    )
    from omnimarket.nodes.node_lane_guard_unit_effect.models.model_write_limit import (
        ModelWriteLimitRequest,
    )

    own = tmp_path / "own"
    inner = own / "inner"
    elsewhere = tmp_path / "elsewhere"
    inner.mkdir(parents=True)
    elsewhere.mkdir()
    (inner / "file").write_bytes(os.urandom(MIB))
    os.link(inner / "file", own / "second-name")
    (elsewhere / "large").write_bytes(os.urandom(8 * MIB))
    (own / "link").symlink_to(elsewhere)

    def measure(limit: int, *paths: Path) -> tuple[int, bool]:
        found = HandlerWriteLimit().handle(
            ModelWriteLimitRequest(
                limit_bytes=limit, paths=tuple(map(str, paths)), interval_s=1
            )
        )
        return found.used_bytes, found.over

    used, over = measure(4 * MIB, own, inner, tmp_path / "absent")
    assert MIB <= used < 2 * MIB
    assert not over
    assert measure(MIB // 2, own)[1]


async def test_the_first_set_stores_a_limit_the_launcher_reads() -> None:
    from omnimarket.models.overlay_documents.model_lane_write_limit_overlay import (
        ModelLaneWriteLimitOverlay,
    )
    from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
        ModelOverlaySettingSetRequest,
    )
    from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

    handler, bus, _ = build({})
    result = await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": "lane_write_limit",
                "key": f"hosts.{HOST}",
                "value": {"max_bytes": LIMIT},
                "actor": ACTOR,
            }
        )
    )

    _key, raw = bus.on(result.loaded_topic)[-1]
    document = ModelLaneWriteLimitOverlay.model_validate(json.loads(raw)["document"])
    assert document.hosts[HOST].max_bytes == LIMIT
