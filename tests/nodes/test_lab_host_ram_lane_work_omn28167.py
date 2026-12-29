# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28167 AC124 -- the temp folder and package environment of a placed lab run
go under the host's RAM mount, fall back to the drive with a word in the receipt,
and never take the only copy of the run's work with them.

The mount table and the cgroup files are stand-ins under ``tmp_path``; the
runner, the handler and git are real.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_process_effect import (
    HandlerLabWorkProcessEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_settings import (
    ModelLabWorkRam,
    ModelLabWorkSettings,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_shell_work_runner import (
    LocalShellLabWorkExecutor,
)

pytestmark = pytest.mark.unit

MIB = 1024 * 1024
GIB = 1024 * MIB
#: Stands where the lane guard stands in a placed unit's argv. Like the guard, it
#: starts the command in a session of its own, so a signal to the guard's process
#: group does not reach the command; only a SIGTERM to the guard stops it.
GUARD = (
    "import os,signal,subprocess,sys\n"
    "w = sys.argv[1:]\n"
    "at = w.index('--')\n"
    "print('limit', w[w.index('--mem-bytes') + 1], flush=True)\n"
    "p = subprocess.Popen(w[at + 1:], start_new_session=True)\n"
    "signal.signal(signal.SIGTERM, lambda *_: os.killpg(p.pid, signal.SIGKILL))\n"
    "code = p.wait()\n"
    "sys.exit(128 - code if code < 0 else code)\n"
)


def guarded(script: str, limit: int = 8 * GIB, *tail: str) -> list[str]:
    """The argv a launcher places on a host: the guard, its limits, the command."""
    return [
        sys.executable,
        "-c",
        GUARD,
        "run",
        "--unit",
        "onexlane-lane-x-abc",
        "--lane",
        "lane-x",
        "--mem-bytes",
        str(limit),
        "--kind",
        "tests",
        "--",
        sys.executable,
        "-c",
        script,
        *tail,
    ]


def is_running(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


#: Prints where the run's temp folder and environment are, then writes one file.
REPORT = (
    "import os,sys\n"
    "print(os.environ['TMPDIR'])\n"
    "print(os.environ.get('UV_PROJECT_ENVIRONMENT', 'none'))\n"
    "open(os.path.join(os.environ['TMPDIR'], 'f'), 'wb').write(b'x' * 65536)\n"
)


class Host:
    """One lab host: an origin repository, a work root and a RAM root."""

    def __init__(self, tmp_path: Path, sha: str) -> None:
        self.tmp = tmp_path
        self.sha = sha
        self.work = tmp_path / "work"
        self.ram = tmp_path / "ram"
        self.ram.mkdir()
        self.mounts = tmp_path / "mounts"
        self.mounts.write_text(
            f"/dev/sda / ext4 rw 0 0\ntmpfs {self.ram.resolve()} tmpfs rw 0 0\n"
        )
        self.proc_cgroup = tmp_path / "cgroup"
        self.proc_cgroup.write_text("0::/user.slice/unit.service\n")
        self.cgroup_root = tmp_path / "cgroupfs"
        (self.cgroup_root / "user.slice/unit.service").mkdir(parents=True)
        self.limit_file = self.cgroup_root / "user.slice/unit.service/memory.max"
        self.limit_file.write_text("max\n")
        self.limits_set: list[tuple[str, int]] = []
        self.limit_grows = True
        #: A stand-in for the mount's size and free bytes; None reads the real one.
        self.space: tuple[int, int] | None = None

    def statvfs(self, path: Path) -> os.statvfs_result:
        if self.space is None:
            return os.statvfs(path)
        total, free = self.space
        return os.statvfs_result((1, 1, total, free, free, 0, 0, 0, 0, 255))

    def set_memory_max(self, unit: str, limit: int) -> None:
        self.limits_set.append((unit, limit))
        if self.limit_grows:
            self.limit_file.write_text(f"{limit}\n")

    def runner(self, work: Path | None = None) -> LocalShellLabWorkExecutor:
        return LocalShellLabWorkExecutor(
            work or self.work,
            f"file://{self.tmp / 'origin'}",
            process=HandlerLabWorkProcessEffect(
                mounts=self.mounts,
                proc_cgroup=self.proc_cgroup,
                cgroup_root=self.cgroup_root,
                set_memory_max=self.set_memory_max,
                statvfs=self.statvfs,
            ),
        )

    def request(self, script: str, **changes: Any) -> ModelLabWorkUnitRequest:
        fields: dict[str, Any] = {
            "work_unit_id": f"lw-{uuid.uuid4().hex[:16]}",
            "target_host": "h1",
            "repo": "OmniNode-ai/sample",
            "commit_sha": self.sha,
            "argv": [sys.executable, "-c", script],
            "lane": "lane-x",
            "kind": "test",
        }
        return ModelLabWorkUnitRequest.model_validate({**fields, **changes})

    def run(
        self,
        script: str,
        share: int = 16 * MIB,
        work: Path | None = None,
        **changes: Any,
    ) -> ModelLabWorkUnitReceipt:
        return self.runner(work).run(
            self.request(script, **changes),
            "h1",
            ram=ModelLabWorkRam(root=str(self.ram), share_bytes=share),
        )

    def left_in_ram(self) -> list[Path]:
        base = self.ram / "lab-work"
        return list(base.iterdir()) if base.exists() else []


def git(repo: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    return subprocess.run(
        ["git", "-C", str(repo), *identity, *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    for name in (
        "OMNI_HOME",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "UV_PROJECT_ENVIRONMENT",
    ):
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "origin" / "OmniNode-ai" / "sample.git"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "commit", "-q", "--allow-empty", "-m", "one")
    return Host(tmp_path, git(repo, "rev-parse", "HEAD"))


def ram_peak(receipt: ModelLabWorkUnitReceipt) -> int:
    found = re.search(r"ram_peak_bytes=(\d+)", receipt.detail)
    assert found, receipt.detail
    return int(found.group(1))


def paths_of(receipt: ModelLabWorkUnitReceipt) -> list[str]:
    return [line for line in receipt.output_tail.splitlines() if line]


def test_temp_folder_and_environment_go_under_one_ram_folder(host: Host) -> None:
    receipt = host.run(REPORT)

    tmp, env = paths_of(receipt)
    run_folder = Path(tmp).parent
    assert run_folder.parent == host.ram.resolve() / "lab-work"
    assert Path(env) == run_folder / "venv"
    assert receipt.exit_code == 0
    assert host.left_in_ram() == []


@pytest.mark.parametrize(
    ("script", "changes"),
    [
        ("raise SystemExit(3)", {}),
        ("import time; time.sleep(60)", {"timeout_seconds": 1}),
    ],
    ids=["failed", "timed_out"],
)
def test_the_ram_folder_is_removed_however_the_run_ends(
    host: Host, script: str, changes: dict[str, Any]
) -> None:
    locked = (
        "import os; d=os.path.join(os.environ['TMPDIR'],'ro'); os.mkdir(d);"
        "open(d+'/f','w').write('1'); os.chmod(d, 0o500)\n"
    )
    receipt = host.run(locked + script, **changes)

    assert "ram-used" in receipt.detail
    assert host.left_in_ram() == []


def test_a_folder_of_a_killed_serve_process_is_removed_and_others_are_kept(
    host: Host,
) -> None:
    stale = host.ram / "lab-work" / "dead00000000" / "tmp"
    stale.mkdir(parents=True)
    other = host.ram / "tmp"
    other.mkdir()

    host.run(REPORT)

    assert not stale.exists()
    assert other.is_dir()


def test_the_root_and_share_are_stored_settings_with_no_value_in_code() -> None:
    node = Path(__file__).parents[2] / "src/omnimarket/nodes"
    declared = yaml.safe_load(
        (node / "node_lab_work_unit_effect/contract.yaml").read_text()
    )["ram_run"]
    setter = yaml.safe_load(
        (node / "node_overlay_setting_set_effect/contract.yaml").read_text()
    )["settable_settings"]
    settable = {(s["overlay_id"], s["key"]) for s in setter}

    assert (declared["overlay_id"], declared["root_key"]) in settable
    assert (declared["overlay_id"], declared["share_key"]) in settable
    assert ModelLabWorkSettings().ram_root is None
    assert ModelLabWorkSettings().ram_share_bytes is None


class _Seen:
    def __init__(self) -> None:
        self.options: dict[str, Any] = {}

    def run(
        self, request: ModelLabWorkUnitRequest, host_name: str, **options: Any
    ) -> ModelLabWorkUnitReceipt:
        self.options = options
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=host_name,
            repo=request.repo,
            commit_sha=request.commit_sha,
            status=EnumLabWorkUnitStatus.COMPLETED,
        )


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (
            {"ram_root": "/r", "ram_share_bytes": 5},
            ModelLabWorkRam(root="/r", share_bytes=5),
        ),
        ({"ram_root": "/r"}, None),
        ({}, None),
    ],
    ids=["both", "no-share", "none"],
)
def test_the_handler_passes_ram_only_when_both_settings_are_stored(
    host: Host, stored: dict[str, Any], expected: ModelLabWorkRam | None
) -> None:
    seen = _Seen()
    handler = HandlerLabWorkUnitEffect(
        "h1",
        seen,
        settings_reader=lambda _: ModelLabWorkSettings(**stored),
    )

    asyncio.run(handler.handle(host.request("pass")))

    assert seen.options.get("ram") == expected


def test_a_run_over_its_share_runs_again_on_the_drive_and_says_so(
    host: Host,
) -> None:
    script = (
        "import os,time\n"
        "t=os.environ['TMPDIR']\n"
        "open(os.path.join(t,'big'),'wb').write(b'x'*(4*1024*1024))\n"
        "print(t, flush=True)\n"
        f"time.sleep(30 if t.startswith({str(host.ram.resolve())!r}) else 0)\n"
    )
    receipt = host.run(script, share=MIB)

    assert receipt.exit_code == 0, receipt.detail
    assert "ram-fallback: over-share" in receipt.detail
    assert ram_peak(receipt) > MIB
    log = Path(receipt.log_path).read_text()
    assert str(host.work / "tmp") in log.split("run again on the drive")[1]
    assert host.left_in_ram() == []


def test_a_host_without_the_mount_runs_on_the_drive_and_says_so(host: Host) -> None:
    host.mounts.write_text("/dev/sda / ext4 rw 0 0\n")

    receipt = host.run(REPORT)

    tmp, env = paths_of(receipt)
    assert Path(tmp).parent == host.work / "tmp"
    assert env == "none"
    assert "ram-fallback: no-mount" in receipt.detail
    assert host.limits_set == []


def test_a_mount_too_small_for_the_share_runs_on_the_drive(host: Host) -> None:
    receipt = host.run(REPORT, share=1 << 60)

    assert "ram-fallback: no-room" in receipt.detail
    assert Path(paths_of(receipt)[0]).parent == host.work / "tmp"


def test_the_memory_limit_grows_by_the_share_and_is_given_back(host: Host) -> None:
    host.limit_file.write_text(f"{100 * MIB}\n")

    receipt = host.run(REPORT, share=16 * MIB)

    assert receipt.exit_code == 0
    assert host.limits_set == [
        ("unit.service", 116 * MIB),
        ("unit.service", 100 * MIB),
    ]


def test_a_limit_that_cannot_grow_refuses_the_start_with_the_reason(
    host: Host,
) -> None:
    host.limit_file.write_text(f"{100 * MIB}\n")
    host.limit_grows = False

    receipt = host.run(REPORT, share=16 * MIB)

    assert receipt.status is EnumLabWorkUnitStatus.REFUSED
    assert "could not grow by the RAM share" in receipt.detail
    assert receipt.output_tail == ""
    assert host.left_in_ram() == []


def test_emptying_the_ram_root_keeps_every_commit_of_the_run(host: Host) -> None:
    script = (
        "import os,shutil,subprocess,time\n"
        "open('kept','w').write('work')\n"
        "g=['git','-c','user.name=t','-c','user.email=t@example.invalid']\n"
        "if not subprocess.run(['git','log','--format=%s','-1'],"
        "capture_output=True,text=True).stdout.startswith('made'):\n"
        "    subprocess.run(g+['add','kept'],check=True)\n"
        "    subprocess.run(g+['commit','-q','-m','made'],check=True)\n"
        "print(os.getcwd())\n"
        "print(subprocess.run(['git','rev-parse','HEAD'],capture_output=True,"
        "text=True).stdout.strip())\n"
        f"if os.environ['TMPDIR'].startswith({str(host.ram.resolve())!r}):\n"
        f"    shutil.rmtree({str(host.ram / 'lab-work')!r})\n"
        "    raise SystemExit(1)\n"
    )
    receipt = host.run(script)

    assert "ram-fallback: emptied" in receipt.detail
    assert receipt.exit_code == 0
    tree, made = paths_of(receipt)[-2:]
    assert not Path(tree).is_relative_to(host.ram)
    bare = host.work / "repos" / "sample.git"
    assert git(bare, "log", "--format=%s", "-1", made) == "made"


def test_a_work_root_inside_the_ram_root_never_takes_the_ram_path(
    host: Host,
) -> None:
    receipt = host.run(REPORT, work=host.ram / "work")

    assert "overlap" in receipt.detail
    assert Path(paths_of(receipt)[0]).parent == host.ram / "work" / "tmp"


def test_a_run_that_cannot_be_started_again_stays_on_the_drive(host: Host) -> None:
    receipt = host.run(REPORT, kind="other")

    assert "cannot be run again" in receipt.detail
    assert Path(paths_of(receipt)[0]).parent == host.work / "tmp"


def test_the_receipt_names_the_bytes_in_ram_and_written_to_the_drive(
    host: Host,
) -> None:
    receipt = host.run(REPORT)

    assert ram_peak(receipt) >= 65536
    assert re.search(r"drive_write_bytes=\d+", receipt.detail)


def test_the_lane_guard_limit_of_a_placed_run_grows_by_the_share(
    host: Host,
) -> None:
    host.limit_file.write_text(f"{100 * MIB}\n")

    receipt = host.run("pass", share=16 * MIB, argv=guarded(REPORT))

    assert receipt.exit_code == 0, receipt.detail
    assert f"limit {8 * GIB + 16 * MIB}" in receipt.output_tail
    assert f"memory_limit_bytes={8 * GIB + 16 * MIB}" in receipt.detail
    assert "ram-used" in receipt.detail
    assert host.limits_set == [], "the run is not held by the serve unit's limit"
    assert host.left_in_ram() == []


def test_a_guarded_run_over_its_share_is_stopped_and_run_again_at_the_old_limit(
    host: Host,
) -> None:
    pids = host.tmp / "pids"
    script = (
        "import os,time\n"
        "t=os.environ['TMPDIR']\n"
        f"open({str(pids)!r},'a').write(str(os.getpid())+'\\n')\n"
        "open(os.path.join(t,'big'),'wb').write(b'x'*(4*1024*1024))\n"
        # Longer than the guard is given to stop: only a stop ends it in time.
        f"time.sleep(120 if t.startswith({str(host.ram.resolve())!r}) else 0)\n"
    )
    receipt = host.run("pass", share=MIB, argv=guarded(script))

    assert receipt.exit_code == 0, receipt.detail
    assert "ram-fallback: over-share" in receipt.detail
    log = Path(receipt.log_path).read_text()
    first, again = log.split("run again on the drive")
    assert f"limit {8 * GIB + MIB}" in first
    assert f"limit {8 * GIB}\n" in again
    in_ram = int(pids.read_text().split()[0])
    deadline = time.monotonic() + 10
    while is_running(in_ram) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not is_running(in_ram), "the command in RAM was left running"


def test_a_guard_limit_that_cannot_grow_keeps_the_run_on_the_drive(
    host: Host,
) -> None:
    receipt = host.run("pass", share=16 * MIB, argv=guarded(REPORT, 32 * GIB))

    assert receipt.exit_code == 0, receipt.detail
    assert "ram-fallback: the lane guard limit cannot grow" in receipt.detail
    assert f"limit {32 * GIB}\n" in receipt.output_tail


def test_a_unit_of_another_kind_that_runs_pytest_goes_to_ram(host: Host) -> None:
    argv = [sys.executable, "-c", REPORT, "pytest"]

    receipt = host.run("pass", kind="other", argv=argv)

    assert "ram-used" in receipt.detail


@pytest.mark.parametrize("kind", ["build", "lint"])
def test_a_build_or_lint_unit_goes_to_ram(host: Host, kind: str) -> None:
    seen = _Seen()
    stored = ModelLabWorkSettings(ram_root="/r", ram_share_bytes=5)
    handler = HandlerLabWorkUnitEffect("h1", seen, settings_reader=lambda _: stored)

    asyncio.run(handler.handle(host.request("pass", kind=kind)))
    receipt = host.run(REPORT, kind=kind)

    assert seen.options.get("ram") == ModelLabWorkRam(root="/r", share_bytes=5)
    assert "ram-used" in receipt.detail


@pytest.mark.parametrize(
    ("held", "space"),
    [
        (1, (24 * MIB, 24 * MIB)),
        (0, (8 * MIB, 64 * MIB)),
        (0, (64 * MIB, 8 * MIB)),
    ],
    ids=["shares-held-by-others", "mount-too-small", "not-enough-free"],
)
def test_room_is_reserved_for_every_run_that_holds_a_share(
    host: Host, held: int, space: tuple[int, int]
) -> None:
    host.space = space
    descriptors = []
    for number in range(held):
        folder = host.ram / "lab-work" / f"other{number}"
        folder.mkdir(parents=True)
        descriptors.append(os.open(folder, os.O_RDONLY))
        fcntl.flock(descriptors[-1], fcntl.LOCK_EX)
    try:
        receipt = host.run(REPORT, share=16 * MIB)
    finally:
        for descriptor in descriptors:
            os.close(descriptor)

    assert "ram-fallback: no-room" in receipt.detail


def test_a_second_run_leaves_the_folder_of_a_running_one(host: Host) -> None:
    ready, go = host.tmp / "ready", host.tmp / "go"
    script = (
        "import os,time\n"
        f"open({str(ready)!r},'w').close()\n"
        "end=time.monotonic()+60\n"
        f"while not os.path.exists({str(go)!r}) and time.monotonic()<end:\n"
        "    time.sleep(0.05)\n"
        "print(os.path.isdir(os.environ['TMPDIR']))\n"
    )
    first: list[ModelLabWorkUnitReceipt] = []
    thread = threading.Thread(target=lambda: first.append(host.run(script)))
    thread.start()
    try:
        deadline = time.monotonic() + 60
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        second = host.run(REPORT, work=host.tmp / "work2")
    finally:
        go.touch()
        thread.join(timeout=90)

    assert "ram-used" in second.detail
    assert paths_of(first[0]) == ["True"], first[0].detail
