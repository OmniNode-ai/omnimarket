# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab worker unit cannot write outside its declared paths (OMN-28167 AC122).

Each test starts the real guard program with the word list a host's lane environment holds, so the command runs under a
real kernel fence: what is refused is refused by Linux, and the guard's end record is read back from disk.
"""

from __future__ import annotations

import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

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
from tests.helpers.lab_test_harness_fakes import REPO, make_origin
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

LANE = "fence-lane"
HOST = "fencehost"
# a file system no test folder lies on: a test machine may have one drive for everything
NO_DRIVE = "/proc"
PREFIX = [
    sys.executable,
    "-m",
    "omnimarket.nodes.node_lane_guard_unit_effect.runtime_lane_write_fence",
    "--",
]


@dataclass
class Lab:
    """One host folder: a lane's run folder, a shared folder, and a folder the lane was never given."""

    root: Path
    first_in_path: Path | None = None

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

    def fenced_host(
        self,
        *also: str,
        system_drive: str = NO_DRIVE,
        closed_sockets: tuple[str, ...] = (),
        socket_profile: str | None = None,
    ) -> None:
        named = list(closed_sockets) or ["/run/onex-test-absent.sock"]
        profile = {"socket_profile": socket_profile} if socket_profile else {}
        self.settings(
            {
                HOST: {
                    "writable": [str(self.shared), *also],
                    "temp_root": str(self.root / "temp"),
                    "system_drive": system_drive,
                    "closed_sockets": named,
                    **profile,
                }
            }
        )

    def expanding_systemd_run(self) -> None:
        """Put first in PATH a systemd-run that expands ``$`` words unless told not to, as a newer one does."""
        real = shutil.which("systemd-run")
        if real is None:
            return
        shown = subprocess.run(
            [real, "--help"], capture_output=True, text=True, check=False, timeout=10
        )
        if "--expand-environment" not in shown.stdout:
            return
        shim = self.root / "shim" / "systemd-run"
        shim.parent.mkdir()
        shim.write_text(f'#!/bin/sh\nexec {real} --expand-environment=yes "$@"\n')
        shim.chmod(0o755)
        self.first_in_path = shim.parent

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
            PYTEST_DEBUG_TEMPROOT=str(self.root / "pytest-temp"),
        )
        if self.first_in_path is not None:
            env["PATH"] = f"{self.first_in_path}{os.pathsep}{env['PATH']}"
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

    # The hosted verifier keeps only the first line of a failed assertion: everything read goes on one line.
    cause = record.cause if record is not None else None
    seen = f"returncode={done.returncode} cause={cause} stderr={done.stderr!r}"
    assert done.returncode == 137, seen
    assert record is not None, seen
    assert record.cause is EnumLaneGuardEndCause.SIGNAL, seen
    assert record.refused_writes == (str(lab.outside / "new"),), seen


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


# The family of names that go through a descriptor, one case each. ``allowed`` lands in the lane's own folder: the file
# it names must hold the word and nothing may be named. ``refused`` lands outside: the record names the real file.
# Descriptor 9 is opened on the folder by the script itself.
ALLOWED = {
    "file-descriptor": "exec 4> got; echo word > /dev/fd/4",
    "file-descriptor-proc-self": "exec 4> got; echo word > /proc/self/fd/4",
    "directory-descriptor": "exec 9< .; echo word > /dev/fd/9/got",
    "directory-descriptor-proc-self": "exec 9< .; echo word > /proc/self/fd/9/got",
    "directory-descriptor-thread-self": "exec 9< .; echo word > /proc/thread-self/fd/9/got",
    "directory-descriptor-own-pid": "exec 9< .; echo word > /proc/$$/fd/9/got",
    "directory-descriptor-below": "exec 9< .; mkdir /dev/fd/9/sub; echo word > /dev/fd/9/sub/../got",
    "directory-descriptor-moved": "exec 9< .; echo word > old; mv /dev/fd/9/old /dev/fd/9/got",
    "directory-descriptor-removed": "exec 9< .; echo x > gone; rm /dev/fd/9/gone; echo word > got",
    "directory-descriptor-relative-call": (
        'exec 9< .; "$PYTHON" -c \'import os; '
        'os.write(os.open("got", os.O_WRONLY | os.O_CREAT, dir_fd=9), b"word\\n")\''
    ),
    "process-substitution": "echo word > >(cat > got); wait $!",
    "tee": "echo word | tee /dev/fd/1 > got",
    "tee-process-substitution": "tee >(cat > got) <<< word > /dev/null; wait $!",
    "symlink-to-the-descriptor-folder": "exec 9< .; ln -s /dev/fd folder; echo word > folder/9/got",
    "symlink-to-a-directory-descriptor": "exec 9< .; ln -s /dev/fd/9 link; echo word > link/got",
    "symlink-relative-to-a-symlink": "ln -s . here; ln -s here/got link; echo word > link",
    "symlink-removed": 'ln -s "$OUT/kept" link; rm link; echo word > got',
}
REFUSED = {
    "file-descriptor": 'exec 3< "$OUT/kept"; echo x > /dev/fd/3',
    "directory-descriptor": 'exec 9< "$OUT"; echo x > /dev/fd/9/kept',
    "directory-descriptor-new-file": 'exec 9< "$OUT"; echo x > /proc/self/fd/9/kept',
    "directory-descriptor-removed": 'exec 9< "$OUT"; rm -f /dev/fd/9/kept',
    "directory-descriptor-relative-call": (
        'exec 9< "$OUT"; "$PYTHON" -c \'import os; os.open("kept", os.O_WRONLY, dir_fd=9)\''
    ),
    "process-substitution": 'echo x > >(cat > "$OUT/kept"); wait $!',
    "tee": 'echo x | tee "$OUT/kept" > /dev/null',
    "tee-directory-descriptor": 'exec 9< "$OUT"; echo x | tee /dev/fd/9/kept > /dev/null',
    "symlink": 'ln -s "$OUT/kept" link; echo x > link',
    "symlink-to-a-directory-descriptor": 'exec 9< "$OUT"; ln -s /dev/fd/9 link; echo x > link/kept',
    "symlink-then-parent": 'ln -s "$SHARED" link; echo x > link/../outside/kept',
    "dot-and-doubled-slash": 'echo x > "$OUT/.//kept"',
    "directory-descriptor-thread-self": 'exec 9< "$OUT"; echo x > /proc/thread-self/fd/9/kept',
}
# Calls that fail by themselves, fence or not: none of them is a refused write.
FAILS_BY_ITSELF = {
    "descriptor-not-open": "echo x > /dev/fd/9",
    "directory-descriptor-not-open": "echo x > /dev/fd/9/got",
    "relative-to-a-descriptor-not-open": (
        '"$PYTHON" -c \'import os; os.open("got", os.O_WRONLY | os.O_CREAT, dir_fd=9)\''
    ),
    "below-a-pipe": "echo x | { echo y > /dev/fd/0/got; }",
    "links-in-a-circle": "ln -s b a; ln -s a b; echo x > a",
    "a-negative-descriptor": (
        '"$PYTHON" -c \'import os; os.open("got", os.O_WRONLY | os.O_CREAT, dir_fd=-5)\''
    ),
}


def _bash(lab: Lab, script: str) -> str:
    """The script in a file, run by bash: the cases need its process substitution."""
    (lab.run / "case.sh").write_text(f"PYTHON={sys.executable}\n{script}\n")
    return "exec bash -eu case.sh"


@pytest.mark.parametrize("case", ALLOWED)
def test_an_allowed_write_through_any_descriptor_name_is_not_named(
    lab: Lab, case: str
) -> None:
    lab.fenced_host()
    done, record = lab.guard(_bash(lab, ALLOWED[case]))

    assert done.returncode == 0, done.stderr
    assert (lab.run / "got").read_text() == "word\n", done.stderr
    assert record is None, record


@pytest.mark.parametrize("case", REFUSED)
def test_a_refused_write_through_any_descriptor_name_names_the_real_file(
    lab: Lab, case: str
) -> None:
    lab.fenced_host()
    _done, record = lab.guard(_bash(lab, REFUSED[case]))

    assert (lab.outside / "kept").read_text() == "kept\n"
    assert record is not None
    assert record.refused_writes == (str(lab.outside / "kept"),)


@pytest.mark.parametrize("case", FAILS_BY_ITSELF)
def test_a_call_that_fails_by_itself_is_not_named(lab: Lab, case: str) -> None:
    lab.fenced_host()
    done, record = lab.guard(_bash(lab, FAILS_BY_ITSELF[case]))

    assert done.returncode != 0, done.stderr
    assert "a call was not named" not in done.stderr
    assert record is not None, (
        done.stderr
    )  # the command failed, so the guard wrote its record
    assert record.cause is EnumLaneGuardEndCause.EXIT_CODE, record
    assert record.refused_writes == ()


def test_a_write_to_an_unnamed_memory_file_is_not_named(lab: Lab) -> None:
    lab.fenced_host()
    script = (
        '"$PYTHON" -c \'import os; fd = os.memfd_create("m"); '
        'os.write(os.open(f"/proc/self/fd/{fd}", os.O_WRONLY | os.O_CREAT), b"x")\''
    )
    done, record = lab.guard(_bash(lab, script))

    assert done.returncode == 0, done.stderr
    assert record is None, record


def test_a_trailing_slash_is_not_part_of_the_name(lab: Lab) -> None:
    lab.fenced_host()
    script = '"$PYTHON" -c \'import os; os.mkdir(os.environ["OUT"] + "/new/")\''
    _done, record = lab.guard(_bash(lab, script))

    assert record is not None
    assert record.refused_writes == (str(lab.outside / "new"),)


def test_links_that_go_in_a_circle_outside_are_not_named(lab: Lab) -> None:
    (lab.outside / "a").symlink_to("b")
    (lab.outside / "b").symlink_to("a")
    lab.fenced_host()
    done, record = lab.guard(_bash(lab, 'echo x > "$OUT/a"'))

    assert done.returncode != 0, done.stderr
    assert record is not None, done.stderr
    assert record.refused_writes == ()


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
                    "system_drive": NO_DRIVE,
                    "closed_sockets": ["/run/onex-test-absent.sock"],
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


def test_the_lanes_own_pytest_folder_is_writable(lab: Lab) -> None:
    lab.fenced_host()
    done, record = lab.guard('echo x > "$PYTEST_DEBUG_TEMPROOT/new"')

    assert done.returncode == 0, done.stderr
    assert (lab.root / "pytest-temp" / "new").is_file()
    assert record is None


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


SYSTEM_DRIVE = "/dev/shm"  # a second file system, in the place of a host's system drive


@pytest.fixture
def on_system_drive(lab: Lab) -> Iterator[str]:
    folder = tempfile.mkdtemp(prefix="omn28167-", dir=SYSTEM_DRIVE)
    assert os.stat(folder).st_dev != os.stat(lab.root).st_dev
    yield folder
    shutil.rmtree(folder)


def test_a_listed_path_on_the_system_drive_starts_nothing_and_is_named(
    lab: Lab, on_system_drive: str
) -> None:
    not_made_yet = f"{on_system_drive}/deep/folder"
    link = lab.root / "looks-like-data"
    link.symlink_to(on_system_drive)
    lab.fenced_host(not_made_yet, str(link), system_drive=SYSTEM_DRIVE)
    done, _record = lab.guard("echo x > started")

    assert done.returncode == os.EX_CONFIG, done.stderr
    assert f"on the system drive: {not_made_yet}, {link};" in done.stderr
    assert not (lab.run / "started").exists()
    assert not Path(not_made_yet).exists()


def test_a_temp_root_on_the_system_drive_starts_nothing(
    lab: Lab, on_system_drive: str
) -> None:
    lab.settings(
        {
            HOST: {
                "writable": [str(lab.shared)],
                "temp_root": f"{on_system_drive}/temp",
                "system_drive": SYSTEM_DRIVE,
            }
        }
    )
    done, _record = lab.guard("echo x > started")

    assert done.returncode == os.EX_CONFIG, done.stderr
    assert not (lab.run / "started").exists()
    assert not Path(on_system_drive, "temp").exists()


def test_a_row_without_its_system_drive_starts_nothing(lab: Lab) -> None:
    row = {"writable": [str(lab.shared)], "temp_root": str(lab.root / "temp")}
    lab.settings({HOST: row})
    done, _record = lab.guard("echo x > started")

    assert done.returncode == os.EX_CONFIG, done.stderr
    assert not (lab.run / "started").exists()


def _unit(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, *assignments: str, fence: bool = True
) -> tuple[str, int | None]:
    """Run one real lab work unit whose command writes outside and in its own places; return its log and exit code."""
    from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
        ModelLabWorkUnitRequest,
    )
    from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
        LocalShellLabWorkExecutor,
    )

    url, sha = make_origin(lab.root)
    account = SimpleNamespace(pw_dir=str(lab.home))
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: account)
    monkeypatch.setenv("PYTHONPATH", str(Path(omnimarket.__file__).parents[1]))
    monkeypatch.delenv("ONEX_LANE_GUARD", raising=False)
    monkeypatch.delenv("ONEX_LANE_WRITE_FENCE", raising=False)
    if fence:
        monkeypatch.setenv("ONEX_LANE_WRITE_FENCE", json.dumps(PREFIX))
    script = (
        f'echo x > "{lab.outside}/new"; echo x > in-tree && echo x > "$TMPDIR/in-temp"'
        ' && echo x > "$PYTEST_DEBUG_TEMPROOT/in-pytest" && echo own-places-written'
    )
    receipt = LocalShellLabWorkExecutor(lab.root / "work", url_base=url).run(
        ModelLabWorkUnitRequest(
            work_unit_id="unit-fence",
            target_host=HOST,
            repo=REPO,
            commit_sha=sha,
            argv=["env", *assignments, "/bin/sh", "-c", script],
            kind="other",
            lane="unit-test",
        ),
        HOST,
    )
    return f"{receipt.detail}\n{receipt.output_tail}", receipt.exit_code


@pytest.mark.parametrize(
    "assignments",
    [
        ("A=1",),
        ("HOME=/nowhere", "ONEX_HOST_NAME=another"),
        ("ONEX_LANE_WRITE_FENCED=1", "ONEX_LANE_WRITE_FENCE=[]"),
    ],
    ids=["plain", "another-home-and-host", "says-it-is-fenced"],
)
def test_a_lab_work_unit_is_fenced_whatever_its_own_environment_says(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, assignments: tuple[str, ...]
) -> None:
    lab.fenced_host()
    log, code = _unit(lab, monkeypatch, *assignments)

    assert not (lab.outside / "new").exists(), log
    assert f"refused a write outside the lane's paths: {lab.outside}/new" in log
    assert "own-places-written" in log
    assert code == 0, log


def test_a_lab_work_unit_without_the_hosts_switch_runs_as_before(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab.fenced_host()
    log, code = _unit(lab, monkeypatch, fence=False)

    assert (lab.outside / "new").is_file(), log
    assert "LANE-GUARD-FENCE" not in log
    assert code == 0, log


# Words a systemd-run may rewrite: a double dollar sign, a variable in braces and a percent sign.
AS_WRITTEN = ("a$$b", "${HOME}", "50% %h %%")


def test_the_command_reaches_the_worker_byte_for_byte(lab: Lab) -> None:
    lab.fenced_host()
    lab.expanding_systemd_run()
    done, _ = lab.guard("printf '%s\\n' " + " ".join(f"'{w}'" for w in AS_WRITTEN))

    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == list(AS_WRITTEN), done.stderr


@pytest.mark.parametrize(
    ("help_text", "turned_off"),
    [
        ("  --expand-environment=BOOL  Control expansion\n", True),
        ("  --scope\n", False),
    ],
)
def test_expansion_is_turned_off_where_systemd_run_knows_the_option(
    monkeypatch: pytest.MonkeyPatch, help_text: str, turned_off: bool
) -> None:
    def run(argv: list[str], **_: object) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=help_text)

    monkeypatch.setattr(host.sys, "platform", "linux")
    monkeypatch.setattr(host.shutil, "which", lambda name, **_: f"/usr/bin/{name}")
    facts = host.gather_facts({}, run=run)
    limits = host.Limits(runtime_s=60, mem_bytes=host.GIB, cpu_pct=100)
    argv = host.scope_argv(
        "onexlane-x-1",
        limits,
        ["true"],
        no_expand=facts["no_expand_option"],
    )

    assert ("--expand-environment=no" in argv[: argv.index("--")]) is turned_off


@pytest.fixture
def served() -> Iterator[tuple[str, socket.socket]]:
    """A real listening local socket, at a path short enough for the kernel."""
    folder = tempfile.mkdtemp(prefix="s-", dir="/tmp")
    path = os.path.join(folder, "engine.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen()
    yield path, server
    server.close()
    shutil.rmtree(folder)


def _refused_start(lab: Lab, named: str) -> None:
    done, _record = lab.guard('echo ran > "$SHARED/ran"')

    assert done.returncode == os.EX_CONFIG, done.stderr
    assert "LANE-GUARD-FENCE-REFUSED" in done.stderr
    assert named in done.stderr
    assert not (lab.shared / "ran").exists()


def test_a_socket_the_command_could_reach_starts_nothing(
    lab: Lab, served: tuple[str, socket.socket]
) -> None:
    lab.fenced_host(closed_sockets=(served[0],))

    _refused_start(lab, served[0])


def test_a_socket_with_nobody_answering_is_not_taken_as_closed(
    lab: Lab, served: tuple[str, socket.socket]
) -> None:
    served[1].close()
    lab.fenced_host(closed_sockets=(served[0],))

    _refused_start(lab, served[0])


def test_a_socket_the_kernel_refuses_lets_the_command_start(
    lab: Lab, served: tuple[str, socket.socket]
) -> None:
    os.chmod(served[0], 0)
    lab.fenced_host(closed_sockets=(served[0],))

    done, _record = lab.guard('echo ran > "$SHARED/ran"')

    assert done.returncode == 0, done.stderr
    assert (lab.shared / "ran").exists()


def test_a_profile_the_kernel_does_not_hold_starts_nothing(lab: Lab) -> None:
    lab.fenced_host(socket_profile="onex-no-such-profile")

    _refused_start(lab, "onex-no-such-profile")


def test_a_row_that_names_no_socket_starts_nothing(lab: Lab) -> None:
    lab.settings(
        {
            HOST: {
                "writable": [str(lab.shared)],
                "temp_root": str(lab.root / "temp"),
                "system_drive": NO_DRIVE,
            }
        }
    )

    _refused_start(lab, "lane_write_fence")


def test_a_socket_path_with_a_dollar_sign_starts_nothing(lab: Lab) -> None:
    lab.fenced_host(closed_sockets=("/run/$ONEX_TEST_NOPE.sock",))

    _refused_start(lab, "lane_write_fence")


def test_the_profile_denies_every_local_service_socket() -> None:
    """The AppArmor profile is not loaded in the tests, so only its text is read."""
    profile = Path(host.__file__).parent / "apparmor" / "onex-lane-sockets"
    denies = {
        line.strip()
        for line in profile.read_text().splitlines()
        if line.strip().startswith("deny ")
    }
    assert "deny /run/docker.sock rw," in denies
    assert "deny /run/containerd/containerd.sock rw," in denies
    assert "deny /run/user/*/systemd/private rw," in denies
    assert "deny /run/user/*/bus rw," in denies
