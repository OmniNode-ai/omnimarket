# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab worker unit cannot write outside its declared paths (OMN-28167 AC122).

Each test starts the real guard program with the word list a host's lane environment holds, so the command runs under a
real kernel fence: what is refused is refused by Linux, and the guard's end record is read back from disk.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

import omnimarket
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.lane_closeout.model_lane_guard_end_record import (
    EnumLaneGuardEndCause,
    ModelLaneGuardEndRecord,
)
from omnimarket.models.overlay_store import ModelOverlayStoreRecord
from omnimarket.models.overlay_store.model_overlay_store import document_digest
from omnimarket.nodes.node_lane_guard_unit_effect import (
    runtime_lane_guard_host as host,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

LANE = "fence-lane"
HOST = "fencehost"
PREFIX = [
    sys.executable,
    "-m",
    "omnimarket.nodes.node_lane_guard_unit_effect.handlers.handler_write_fence",
    "--",
]


@dataclass
class Lab:
    """One host folder: a lane's run folder, a shared folder, and a folder the lane was never given."""

    root: Path

    def __post_init__(self) -> None:
        self.run = self.root / "runs" / "rlane-one"
        self.home = self.root / "home"
        self.registry = self.root / "registry"
        self.shared = self.root / "shared"
        self.outside = self.root / "outside"
        for folder in (self.run, self.home, self.registry, self.shared, self.outside):
            folder.mkdir(parents=True)
        (self.outside / "kept").write_text("kept\n")

    def settings(self, hosts: dict[str, object]) -> None:
        """The host's kept copy of the settings record, as the store reader writes it."""
        now, document = datetime.now(UTC), {"hosts": hosts}
        FileOverlaySnapshot(self.home / ".local/state/onex/overlay-store").write(
            ModelOverlayStoreRecord(
                overlay_id="lane_write_fence",
                digest=document_digest(document),
                document=document,
                source_ref="lane_write_fence@test",
                loaded_by="test",
                loaded_at=now,
            ),
            written_at=now,
        )

    def fenced_host(self, *also: str) -> None:
        self.settings(
            {
                HOST: {
                    "writable": [str(self.shared), *also],
                    "temp_root": str(self.root / "temp"),
                }
            }
        )

    def guard(
        self, script: str, *, fence: bool = True
    ) -> tuple[subprocess.CompletedProcess[str], ModelLaneGuardEndRecord | None]:
        unit = f"{host.UNIT_PREFIX}{LANE}-{uuid.uuid4().hex[:8]}"
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("ONEX_LANE_", "XDG_STATE"))
        }
        env.update(
            HOME=str(self.home),
            OMNI_HOME=str(self.registry),
            ONEX_HOST_NAME=HOST,
            XDG_STATE_HOME=str(self.root / "state"),
            PYTHONPATH=str(Path(omnimarket.__file__).parents[1]),
            PYTHONDONTWRITEBYTECODE="1",
            OUT=str(self.outside),
            SHARED=str(self.shared),
        )
        if fence:
            env["ONEX_LANE_WRITE_FENCE"] = json.dumps(PREFIX)
        records = self.root / "records"
        done = subprocess.run(
            [
                *(sys.executable, host.__file__, "run", "--unit", unit),
                *("--lane", LANE, "--runtime-s", "120"),
                *("--stop-notice-s", "1", "--record-dir", str(records)),
                *("--worktrees-dir", str(self.registry / "omni_worktrees")),
                *("--git-timeout-s", "20", "--max-trees", "5", "--"),
                *("/bin/sh", "-c", script),
            ],
            cwd=self.run,
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        path = records / f"{unit}.json"
        record = (
            ModelLaneGuardEndRecord.model_validate_json(path.read_bytes())
            if path.is_file()
            else None
        )
        return done, record


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path.resolve())


# Every way out: a new file, a folder, a removal, a move out, a relative name, and a child in its own session.
ESCAPES = """
echo mine > mine
echo x > "$OUT/new"
mkdir "$OUT/folder"
rm -f "$OUT/kept"
mv mine "$OUT/moved"
cd "$OUT" && echo x > relative
setsid -w sh -c 'echo x > "$OUT/from-child"'
exit 0
"""


def test_a_write_outside_is_refused_and_named_in_the_end_record(lab: Lab) -> None:
    lab.fenced_host()
    done, record = lab.guard(ESCAPES)

    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in lab.outside.iterdir()) == ["kept"], done.stderr
    assert "Permission denied" in done.stderr
    assert record is not None, done.stderr
    assert record.cause is EnumLaneGuardEndCause.WRITE_REFUSED
    for name in ("new", "folder", "kept", "moved", "relative", "from-child"):
        assert str(lab.outside / name) in record.refused_writes, record.refused_writes
    assert str(lab.outside / "new") in done.stderr.split("LANE-GUARD-END")[1]


def test_a_failed_worker_keeps_its_cause_and_names_the_write(lab: Lab) -> None:
    lab.fenced_host()
    done, record = lab.guard('echo x > "$OUT/new"; exit 3')

    assert done.returncode == 3, done.stderr
    assert record is not None, done.stderr
    assert record.cause is EnumLaneGuardEndCause.EXIT_CODE
    assert record.refused_writes == (str(lab.outside / "new"),)


def test_a_worker_ended_by_a_signal_keeps_the_signal(lab: Lab) -> None:
    lab.fenced_host()
    done, record = lab.guard('echo x > "$OUT/new"; kill -KILL $$')

    assert done.returncode == 137, done.stderr
    assert record is not None, done.stderr
    assert record.cause is EnumLaneGuardEndCause.SIGNAL
    assert record.refused_writes == (str(lab.outside / "new"),)


def test_the_declared_paths_stay_writable_and_leave_no_record(lab: Lab) -> None:
    lab.fenced_host()
    done, record = lab.guard(
        "set -e\n"
        "echo a > in-run\n"
        'echo b > "$SHARED/in-shared"\n'
        f'echo c > "$OMNI_HOME/omni_worktrees/{LANE}/in-worktrees"\n'
        'echo d > "../rlane-one.ctx/in-ctx"\n'
        'ln "$SHARED/in-shared" linked\n'
        'echo "$TMPDIR" > temp-name\n'
        'echo e > "$TMPDIR/in-temp"\n'
        "echo f > /dev/null\n"
    )

    assert done.returncode == 0, done.stderr
    assert record is None, done.stderr
    assert (lab.shared / "in-shared").read_text() == "b\n"
    assert (lab.registry / "omni_worktrees" / LANE / "in-worktrees").is_file()
    temp = Path((lab.run / "temp-name").read_text().strip())
    assert temp.parent == lab.root / "temp"
    assert not temp.exists(), "the lane's temp folder is removed with the lane"


# Writes that name a descriptor and land in a pipe or in a file of the lane: the system allows every one of them.
# ``wait $!`` lets each process substitution finish before its file is read.
DESCRIPTORS = """
exec bash -euc '
  echo one > >(tee -a one-log > /dev/null); wait $!
  tee >(cat > two-copy) <<< two > /dev/null; wait $!
  exec 3> >(tee -a three-log > /dev/null); echo three >&3; exec 3>&-; wait $!
  echo four | tee /dev/fd/1 /dev/stderr /proc/self/fd/1 > /dev/null
  exec 4> five-log; echo five > /dev/fd/4; exec 4>&-
  ln -s /dev/stdout out-link; echo six > out-link
  ln -s /dev/fd fd-folder; echo seven > fd-folder/1
  (cd /dev && echo eight > fd/1)
  echo nine > /dev/fd/9 || true
'
"""


def test_a_write_through_a_descriptor_that_the_system_allows_is_not_named(
    lab: Lab,
) -> None:
    lab.fenced_host()
    done, record = lab.guard(DESCRIPTORS)

    assert done.returncode == 0, done.stderr
    assert "refused a write" not in done.stderr
    assert record is None, record
    for name, text in (("one-log", "one"), ("two-copy", "two"), ("three-log", "three")):
        assert (lab.run / name).read_text() == f"{text}\n", done.stderr
    assert (lab.run / "five-log").read_text() == "five\n"
    for word in ("six", "seven", "eight"):
        assert word in done.stdout, done.stderr


def test_a_refused_write_through_a_descriptor_names_the_file_it_holds(
    lab: Lab,
) -> None:
    lab.fenced_host()
    done, record = lab.guard("exec bash -c 'exec 3< \"$OUT/kept\"; echo x > /dev/fd/3'")

    assert done.returncode == 1, done.stderr
    assert (lab.outside / "kept").read_text() == "kept\n"
    assert record is not None, done.stderr
    assert record.refused_writes == (str(lab.outside / "kept"),)


async def test_the_settings_command_stores_the_row_the_guard_fences_with(
    lab: Lab,
) -> None:
    handler, bus, _ = build({})
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": "lane_write_fence",
                "key": "hosts",
                "value": {},
                "actor": ACTOR,
            }
        )
    )
    result = await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": "lane_write_fence",
                "key": f"hosts.{HOST}",
                "value": {
                    "writable": [str(lab.shared)],
                    "temp_root": str(lab.root / "temp"),
                },
                "actor": ACTOR,
            }
        )
    )
    document = json.loads(bus.on(result.loaded_topic)[-1][1])["document"]
    lab.settings(document["hosts"])
    _done, record = lab.guard('echo x > "$OUT/new"')

    assert not (lab.outside / "new").exists()
    assert record is not None
    assert record.refused_writes == (str(lab.outside / "new"),)


def test_a_host_with_no_row_runs_unfenced_and_says_so(lab: Lab) -> None:
    lab.settings({})
    done, record = lab.guard('echo x > "$OUT/new"')

    assert done.returncode == 0, done.stderr
    assert (lab.outside / "new").is_file()
    assert '"fenced": false' in done.stderr
    assert record is None


def test_without_the_switch_the_guard_runs_the_command_as_before(lab: Lab) -> None:
    lab.fenced_host()
    done, record = lab.guard('echo x > "$OUT/new"', fence=False)

    assert done.returncode == 0, done.stderr
    assert (lab.outside / "new").is_file()
    assert "LANE-GUARD-FENCE" not in done.stderr
    assert record is None


@pytest.mark.parametrize("too_wide", ["/", "$HOME", "$HOME/.."])
def test_a_grant_of_the_whole_disk_or_home_starts_nothing(
    lab: Lab, too_wide: str
) -> None:
    lab.fenced_host(too_wide)
    done, _record = lab.guard("echo x > started")

    assert done.returncode == os.EX_CONFIG, done.stderr
    assert "LANE-GUARD-FENCE-REFUSED" in done.stderr
    assert not (lab.run / "started").exists()


def test_the_lane_name_is_read_from_the_unit() -> None:
    # imported here, so that at the merge base the other tests run and fail on what the lane could write
    from omnimarket.nodes.node_lane_guard_unit_effect.handlers.handler_write_fence import (
        lane_of,
    )

    assert lane_of("onexlane-q-one-1630-e67b2e") == "q-one-1630"
