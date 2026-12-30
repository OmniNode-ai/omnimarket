# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The omnidash host node: newest-branch choice, build and health refusals, status file, idempotent install.

The in-memory profile: every side effect of a tick sits behind the handler's ports, so the decision
logic runs against fakes. The node publishes and subscribes to no topic, so there is no bus profile.
The hosts, addresses and ports here are synthetic fixtures; a grep test holds the package to naming none.
"""

from __future__ import annotations

import io
import os
import re
import subprocess
import tarfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
import yaml
from omnibase_core.types import JsonType
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.model_omnidash_host import (
    ModelOmnidashBranchTip,
    ModelOmnidashHostOverlay,
    ModelOmnidashHostRow,
    ModelOmnidashHostSchedule,
    ModelOmnidashHostStatus,
    ModelOmnidashHostUpdateCommand,
    contract_local_text,
    declared_env_file_of,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_omnidash_host_effect.handlers import (
    adapter_omnidash_host_install as install_module,
)
from omnimarket.nodes.node_omnidash_host_effect.handlers.adapter_omnidash_host_install import (
    OVERLAY_FILE_ENV,
    OmnidashHostInstaller,
    host_gaps,
    interval_of,
    load_overlay,
    load_schedule,
    provision_node,
    render_units,
)
from omnimarket.nodes.node_omnidash_host_effect.handlers.adapter_omnidash_host_system import (
    SystemOmnidashHostPorts,
    build_dir_name,
    health_path_of,
    node_archive,
    serve_candidate,
)
from omnimarket.nodes.node_omnidash_host_effect.handlers.handler_omnidash_host_effect import (
    HandlerOmnidashHostEffect,
    OmnidashPollError,
    newest_branch,
    read_status,
    write_status,
)

pytestmark = pytest.mark.unit

NODE_DIR = Path(install_module.__file__).resolve().parents[1]
MODEL_FILE = Path(__file__).resolve().parents[1] / (
    "src/omnimarket/models/model_omnidash_host.py"
)
SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
SHA_D = "d" * 40


def row(tmp_path: Path, **overrides: object) -> ModelOmnidashHostRow:
    values: dict[str, object] = {
        "name": "host-a",
        "ssh_target": "host-a",
        "bind_address": "192.0.2.10",
        "port": 18080,
        "scratch_port": 18081,
        "serve_url": "http://host-a.example.test:18080/",
        "repo_url": "https://example.test/org/dashboard.git",
        "build_root": str(tmp_path / "root"),
        "node_version": "22.13.0",
        "tools_root": str(tmp_path / "tools"),
        "node_dist_base": "https://example.test/node-dist",
        "status_path": str(tmp_path / "status.json"),
        "bus_lane": "dev",
        "projection_api_url": "http://192.0.2.20:3002",
        "projection_tenant_id": "00000000-0000-0000-0000-000000000000",
        "python": "/opt/venv/bin/python",
    }
    values.update(overrides)
    return ModelOmnidashHostRow.model_validate(values)


def tip(branch: str, sha: str, at: int) -> ModelOmnidashBranchTip:
    return ModelOmnidashBranchTip(branch=branch, sha=sha, committed_at=at)


class FakePorts:
    def __init__(
        self,
        tips: Sequence[ModelOmnidashBranchTip],
        *,
        build_fails: set[str] | None = None,
        health_fails: set[str] | None = None,
        switch_fails: set[str] | None = None,
        poll_error: str | None = None,
    ) -> None:
        self.tips = list(tips)
        self.build_fails = build_fails or set()
        self.health_fails = health_fails or set()
        self.switch_fails = switch_fails or set()
        self.poll_error = poll_error
        self.calls: list[tuple[str, str]] = []
        self.serving: str | None = None
        self.pruned: frozenset[str] = frozenset()

    def list_branches(
        self, host: ModelOmnidashHostRow, schedule: ModelOmnidashHostSchedule
    ) -> list[ModelOmnidashBranchTip]:
        if self.poll_error:
            raise OmnidashPollError(self.poll_error)
        return list(self.tips)

    def resolve_commit(
        self,
        host: ModelOmnidashHostRow,
        schedule: ModelOmnidashHostSchedule,
        sha: str,
    ) -> ModelOmnidashBranchTip | None:
        return next((t for t in self.tips if t.sha == sha), None)

    def build(
        self, host: ModelOmnidashHostRow, schedule: ModelOmnidashHostSchedule, sha: str
    ) -> str | None:
        self.calls.append(("build", sha))
        return "npm run build failed (exit 2)" if sha in self.build_fails else None

    def check_health(
        self, host: ModelOmnidashHostRow, schedule: ModelOmnidashHostSchedule, sha: str
    ) -> str | None:
        self.calls.append(("health", sha))
        return (
            "health check answered 500 within 90s" if sha in self.health_fails else None
        )

    def switch(
        self, host: ModelOmnidashHostRow, schedule: ModelOmnidashHostSchedule, sha: str
    ) -> str | None:
        self.calls.append(("switch", sha))
        if sha in self.switch_fails:
            return "switch: restart failed"
        self.serving = sha
        return None

    def prune(
        self,
        host: ModelOmnidashHostRow,
        schedule: ModelOmnidashHostSchedule,
        keep: frozenset[str],
    ) -> None:
        self.pruned = keep


def moment(minute: int) -> datetime:
    return datetime(2026, 11, 2, 12, minute, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.minute = 0

    def __call__(self) -> datetime:
        self.minute += 1
        return moment(self.minute)


def tick(
    tmp_path: Path, ports: FakePorts, clock: Clock, *, pin: str | None = None
) -> tuple[str, Path]:
    host = row(tmp_path)
    result = HandlerOmnidashHostEffect(ports, clock=clock).handle(
        ModelOmnidashHostUpdateCommand(host=host, schedule=load_schedule(), pin_sha=pin)
    )
    return result.outcome, Path(host.status_path)


# -- newest branch -----------------------------------------------------------------------------
def test_omnidash_host_newest_branch_is_by_committer_date_not_name_or_order() -> None:
    tips = [tip("zeta", SHA_A, 100), tip("alpha", SHA_B, 300), tip("dev", SHA_C, 200)]
    chosen = newest_branch(tips)
    assert chosen is not None
    assert chosen.branch == "alpha"
    assert newest_branch([]) is None


def test_omnidash_host_result_status_equals_the_status_file_record(
    tmp_path: Path,
) -> None:
    ports = FakePorts([tip("dev", SHA_A, 100), tip("feature", SHA_B, 200)])
    host = row(tmp_path)
    result = HandlerOmnidashHostEffect(ports, clock=Clock()).handle(
        ModelOmnidashHostUpdateCommand(host=host, schedule=load_schedule())
    )
    assert result.status == read_status(Path(host.status_path))
    assert result.status.served_sha == SHA_B


def test_omnidash_host_tick_serves_the_newest_branch_and_writes_status(
    tmp_path: Path,
) -> None:
    ports = FakePorts([tip("dev", SHA_A, 100), tip("feature", SHA_B, 200)])
    outcome, status_path = tick(tmp_path, ports, Clock())
    assert outcome == "switched"
    assert ports.calls == [("build", SHA_B), ("health", SHA_B), ("switch", SHA_B)]
    status = read_status(status_path)
    assert status.served_branch == "feature"
    assert status.served_sha == SHA_B
    assert status.served_committed_at == 200
    assert status.switched_at is not None
    assert status.last_poll_at is not None
    assert status.last_result == "switched"
    assert status.refusal_reason is None
    document = yaml.safe_load(status_path.read_text(encoding="utf-8"))
    assert {
        "served_branch",
        "served_sha",
        "switched_at",
        "last_poll_at",
        "last_result",
        "refusal_reason",
    } <= set(document)


def test_omnidash_host_unchanged_tip_builds_nothing(tmp_path: Path) -> None:
    ports = FakePorts([tip("dev", SHA_A, 100)])
    clock = Clock()
    tick(tmp_path, ports, clock)
    ports.calls.clear()
    outcome, status_path = tick(tmp_path, ports, clock)
    assert outcome == "unchanged"
    assert ports.calls == []
    assert read_status(status_path).served_sha == SHA_A


def test_omnidash_host_newer_commit_after_serving_switches_and_moves_the_times(
    tmp_path: Path,
) -> None:
    ports = FakePorts([tip("dev", SHA_A, 100)])
    clock = Clock()
    tick(tmp_path, ports, clock)
    first = read_status(tmp_path / "status.json")
    ports.tips = [tip("dev", SHA_A, 100), tip("dev2", SHA_B, 400)]
    outcome, status_path = tick(tmp_path, ports, clock)
    second = read_status(status_path)
    assert outcome == "switched"
    assert (first.served_sha, second.served_sha) == (SHA_A, SHA_B)
    assert second.switched_at is not None
    assert first.switched_at is not None
    assert second.switched_at > first.switched_at
    assert ports.pruned == frozenset({SHA_A, SHA_B})


# -- refusals keep the last good build ---------------------------------------------------------
def test_omnidash_host_failed_build_keeps_the_old_build_serving(
    tmp_path: Path,
) -> None:
    ports = FakePorts([tip("dev", SHA_A, 100)])
    clock = Clock()
    tick(tmp_path, ports, clock)
    ports.tips = [tip("dev", SHA_A, 100), tip("bad", SHA_B, 500)]
    ports.build_fails = {SHA_B}
    outcome, status_path = tick(tmp_path, ports, clock)
    status = read_status(status_path)
    assert outcome == "refused-build"
    assert ports.serving == SHA_A
    assert ("switch", SHA_B) not in ports.calls
    assert ("health", SHA_B) not in ports.calls
    assert status.served_sha == SHA_A
    assert status.newest_branch == "bad"
    assert status.newest_sha == SHA_B
    assert status.refusal_reason == "npm run build failed (exit 2)"
    assert status.last_result == "refused-build"


def test_omnidash_host_failed_health_keeps_the_old_build_serving(
    tmp_path: Path,
) -> None:
    ports = FakePorts([tip("dev", SHA_A, 100)])
    clock = Clock()
    tick(tmp_path, ports, clock)
    ports.tips = [tip("dev", SHA_A, 100), tip("sick", SHA_B, 500)]
    ports.health_fails = {SHA_B}
    outcome, status_path = tick(tmp_path, ports, clock)
    status = read_status(status_path)
    assert outcome == "refused-health"
    assert ports.serving == SHA_A
    assert ("switch", SHA_B) not in ports.calls
    assert status.served_sha == SHA_A
    assert status.refusal_reason is not None
    assert "500" in status.refusal_reason


def test_omnidash_host_failed_switch_keeps_the_old_build_in_the_status(
    tmp_path: Path,
) -> None:
    ports = FakePorts([tip("dev", SHA_A, 100)])
    clock = Clock()
    tick(tmp_path, ports, clock)
    ports.tips = [tip("new", SHA_B, 500)]
    ports.switch_fails = {SHA_B}
    outcome, status_path = tick(tmp_path, ports, clock)
    assert outcome == "refused-health"
    assert read_status(status_path).served_sha == SHA_A


def test_omnidash_host_a_refused_sha_is_not_rebuilt_until_the_tip_moves(
    tmp_path: Path,
) -> None:
    ports = FakePorts([tip("bad", SHA_B, 500)], build_fails={SHA_B})
    clock = Clock()
    tick(tmp_path, ports, clock)
    ports.calls.clear()
    outcome, status_path = tick(tmp_path, ports, clock)
    assert outcome == "refused-already"
    assert ports.calls == []
    assert read_status(status_path).refusal_reason == "npm run build failed (exit 2)"
    ports.tips = [tip("bad", SHA_C, 600)]
    ports.build_fails = set()
    outcome, status_path = tick(tmp_path, ports, clock)
    assert outcome == "switched"
    status = read_status(status_path)
    assert status.refusal_reason is None
    assert status.refused_sha is None


def test_omnidash_host_poll_failure_keeps_what_is_served(tmp_path: Path) -> None:
    ports = FakePorts([tip("dev", SHA_A, 100)])
    clock = Clock()
    tick(tmp_path, ports, clock)
    ports.poll_error = "fetch failed: network is unreachable"
    outcome, status_path = tick(tmp_path, ports, clock)
    status = read_status(status_path)
    assert outcome == "poll-failed"
    assert status.served_sha == SHA_A
    assert status.refusal_reason == "fetch failed: network is unreachable"


def test_omnidash_host_no_branches_changes_nothing_served(tmp_path: Path) -> None:
    outcome, status_path = tick(tmp_path, FakePorts([]), Clock())
    assert outcome == "no-branches"
    assert read_status(status_path).served_sha is None


def test_omnidash_host_pinned_commit_is_served_then_the_tip_takes_over(
    tmp_path: Path,
) -> None:
    ports = FakePorts([tip("dev", SHA_A, 100), tip("dev", SHA_B, 200)])
    clock = Clock()
    outcome, status_path = tick(tmp_path, ports, clock, pin=SHA_A)
    assert outcome == "switched"
    assert read_status(status_path).served_sha == SHA_A
    outcome, status_path = tick(tmp_path, ports, clock)
    assert outcome == "switched"
    assert read_status(status_path).served_sha == SHA_B


# -- units and idempotent install --------------------------------------------------------------
def test_omnidash_host_units_bind_one_address_and_read_the_interval(
    tmp_path: Path,
) -> None:
    schedule = load_schedule()
    host = row(tmp_path)
    service, updater, timer = render_units(
        schedule, host, overlay_path=tmp_path / "overlay.yaml", home=tmp_path
    )
    assert "--host 192.0.2.10 --port 18080 --strictPort" in service
    assert "0.0.0.0" not in service
    assert f"OnUnitActiveSec={schedule.poll_interval_seconds}s" in timer
    assert "update --host host-a" in updater
    faster = row(tmp_path, poll_interval_seconds=7)
    assert interval_of(faster, schedule) == 7
    assert (
        "OnUnitActiveSec=7s"
        in render_units(
            schedule, faster, overlay_path=tmp_path / "overlay.yaml", home=tmp_path
        )[2]
    )


def test_omnidash_host_wildcard_bind_and_duplicate_rows_are_gaps(
    tmp_path: Path,
) -> None:
    overlay = ModelOmnidashHostOverlay(
        hosts=(row(tmp_path, bind_address="0.0.0.0"), row(tmp_path))
    )
    gaps = host_gaps(overlay)
    assert any("not a single interface address" in gap for gap in gaps)
    assert any("declared more than once" in gap for gap in gaps)
    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="other", target="other"),))
    assert any(
        "lab host table does not have" in gap
        for gap in host_gaps(ModelOmnidashHostOverlay(hosts=(row(tmp_path),)), table)
    )


def node_tarball(version: str) -> tuple[bytes, str]:
    import hashlib
    import platform

    os_name = {"Linux": "linux", "Darwin": "darwin"}[platform.system()]
    arch = {"x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}[platform.machine()]
    name = f"node-v{version}-{os_name}-{arch}"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as tar:
        payload = b"#!/bin/sh\n"
        info = tarfile.TarInfo(f"{name}/bin/node")
        info.size = len(payload)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(payload))
    blob = buffer.getvalue()
    sums = f"{hashlib.sha256(blob).hexdigest()}  {name}.tar.xz\n"
    return blob, sums


class FakeSystemd:
    """Remembers enabled units, as systemd would across two runs."""

    def __init__(self) -> None:
        self.enabled: set[str] = set()
        self.active: set[str] = set()
        self.reloads = 0
        self.commands: list[list[str]] = []

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        argv = list(command)
        self.commands.append(argv)
        if argv[0] == "loginctl":
            return subprocess.CompletedProcess(argv, 0, "Linger=yes\n", "")
        verb, unit = argv[2], argv[-1]
        if verb == "daemon-reload":
            self.reloads += 1
        elif verb == "is-enabled":
            return subprocess.CompletedProcess(
                argv,
                0 if unit in self.enabled else 1,
                "enabled\n" if unit in self.enabled else "disabled\n",
                "",
            )
        elif verb == "is-active":
            return subprocess.CompletedProcess(
                argv, 0, "active\n" if unit in self.active else "inactive\n", ""
            )
        elif verb == "enable":
            self.enabled.add(unit)
            if "--now" in argv:
                self.active.add(unit)
        return subprocess.CompletedProcess(argv, 0, "", "")


def installer(tmp_path: Path, systemd: FakeSystemd) -> OmnidashHostInstaller:
    blob, sums = node_tarball("22.13.0")

    def fetch(url: str) -> bytes:
        return sums.encode() if url.endswith("SHASUMS256.txt") else blob

    return OmnidashHostInstaller(
        schedule=load_schedule(),
        overlay=ModelOmnidashHostOverlay(hosts=(row(tmp_path),)),
        home=tmp_path / "home",
        overlay_path=tmp_path / "overlay.yaml",
        run=systemd,
        fetch=fetch,
        user="tester",
    )


def test_omnidash_host_install_twice_the_second_run_changes_nothing(
    tmp_path: Path,
) -> None:
    systemd = FakeSystemd()
    first = installer(tmp_path, systemd).install("host-a")
    assert first.exit_code == 0
    assert first.changed
    assert "install host-a: changed" in first.stdout
    units = tmp_path / "home/.config/systemd/user"
    assert sorted(p.name for p in units.iterdir()) == [
        "omnidash-host-update.service",
        "omnidash-host-update.timer",
        "omnidash-host.service",
    ]
    reloads = systemd.reloads
    before = len(systemd.commands)
    second = installer(tmp_path, systemd).install("host-a")
    assert second.exit_code == 0
    assert not second.changed
    assert "install host-a: no change" in second.stdout
    assert systemd.reloads == reloads
    assert not any(c[2:3] == ["enable"] for c in systemd.commands[before:])


def test_omnidash_host_install_refuses_an_undeclared_host_and_missing_linger(
    tmp_path: Path,
) -> None:
    systemd = FakeSystemd()
    result = installer(tmp_path, systemd).install("elsewhere")
    assert result.exit_code == 1
    assert "not in the node_omnidash_host_effect overlay" in result.stderr

    def no_linger(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(command), 0, "Linger=no\n", "")

    target = installer(tmp_path, systemd)
    target.run = no_linger
    refused = target.install("host-a")
    assert refused.exit_code == 1
    assert "enable-linger" in refused.stderr


def _units_dir(tmp_path: Path) -> Path:
    return tmp_path / "home/.config/systemd/user"


def _installed_host(tmp_path: Path, systemd: FakeSystemd) -> OmnidashHostInstaller:
    """A host with its three units installed, a build, a tools root and a status file in place."""
    target = installer(tmp_path, systemd)
    assert target.install("host-a").exit_code == 0
    (tmp_path / "root/build-x").mkdir(parents=True, exist_ok=True)
    (tmp_path / "root/build-x/served.txt").write_text("a build", encoding="utf-8")
    (tmp_path / "status.json").write_text('{"served_sha": "x"}', encoding="utf-8")
    return target


def test_omnidash_host_uninstall_removes_the_three_units_and_keeps_builds_tools_and_status(
    tmp_path: Path,
) -> None:
    systemd = FakeSystemd()
    target = _installed_host(tmp_path, systemd)
    before = len(systemd.commands)
    reloads = systemd.reloads
    result = target.uninstall("host-a")
    assert result.exit_code == 0
    assert result.changed
    assert "uninstall host-a: removed" in result.stdout
    assert sorted(p.name for p in _units_dir(tmp_path).iterdir()) == []
    ran = [tuple(c[2:]) for c in systemd.commands[before:]]
    assert ("disable", "--now", "omnidash-host-update.timer") in ran
    assert ("stop", "omnidash-host-update.service") in ran
    assert ("disable", "--now", "omnidash-host.service") in ran
    assert ran.index(("disable", "--now", "omnidash-host-update.timer")) < ran.index(
        ("disable", "--now", "omnidash-host.service")
    )
    assert systemd.reloads == reloads + 1
    assert (tmp_path / "root/build-x/served.txt").read_text() == "a build"
    assert (tmp_path / "tools").is_dir()
    assert (tmp_path / "status.json").read_text() == '{"served_sha": "x"}'


def test_omnidash_host_uninstall_with_the_units_already_gone_exits_zero_and_says_so(
    tmp_path: Path,
) -> None:
    systemd = FakeSystemd()
    target = _installed_host(tmp_path, systemd)
    assert target.uninstall("host-a").exit_code == 0
    before = len(systemd.commands)
    again = target.uninstall("host-a")
    assert again.exit_code == 0
    assert not again.changed
    assert "uninstall host-a: units already gone" in again.stdout
    assert systemd.commands[before:] == []


def test_omnidash_host_uninstall_refuses_a_host_that_is_not_in_the_overlay(
    tmp_path: Path,
) -> None:
    systemd = FakeSystemd()
    target = _installed_host(tmp_path, systemd)
    result = target.uninstall("elsewhere")
    assert result.exit_code == 1
    assert "not in the node_omnidash_host_effect overlay" in result.stderr
    assert len(list(_units_dir(tmp_path).iterdir())) == 3


def test_omnidash_host_uninstall_keeps_the_unit_files_when_systemd_refuses_to_stop(
    tmp_path: Path,
) -> None:
    systemd = FakeSystemd()
    target = _installed_host(tmp_path, systemd)

    def refuses(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        argv = list(command)
        if argv[2:3] == ["disable"]:
            return subprocess.CompletedProcess(argv, 1, "", "stop refused\n")
        return systemd(command)

    target.run = refuses
    result = target.uninstall("host-a")
    assert result.exit_code == 1
    assert "stop refused" in result.stderr
    assert len(list(_units_dir(tmp_path).iterdir())) == 3


def test_omnidash_host_uninstall_is_a_verb_of_the_command_line() -> None:
    from omnimarket.nodes.node_omnidash_host_effect.__main__ import _parser

    parsed = _parser().parse_args(["uninstall", "--host", "host-a"])
    assert parsed.verb == "uninstall"
    assert parsed.host == "host-a"


def test_omnidash_host_node_provision_checks_the_published_checksum(
    tmp_path: Path,
) -> None:
    blob, sums = node_tarball("22.13.0")
    host = row(tmp_path)

    def tampered(url: str) -> bytes:
        return sums.encode() if url.endswith("SHASUMS256.txt") else blob + b"x"

    with pytest.raises(ValueError, match="checksum"):
        provision_node(host, load_schedule(), tampered)
    assert not (Path(host.tools_root)).exists()


# -- real git, no network ----------------------------------------------------------------------
def git(cwd: Path, *args: str, date: str | None = None) -> str:
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.test",
    }
    if date:
        env["GIT_COMMITTER_DATE"] = date
        env["GIT_AUTHOR_DATE"] = date
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env={**scrub_git_location_env(os.environ), **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_omnidash_host_real_git_lists_tips_newest_committer_date_first(
    tmp_path: Path,
) -> None:
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "--quiet", "-b", "dev")
    (origin / "f").write_text("1")
    git(origin, "add", "f")
    git(origin, "commit", "--quiet", "-m", "one", date="2026-10-01T00:00:00Z")
    git(origin, "checkout", "--quiet", "-b", "zzz-old")
    git(origin, "checkout", "--quiet", "-b", "aaa-new")
    (origin / "f").write_text("2")
    git(origin, "commit", "--quiet", "-am", "two", date="2026-11-01T00:00:00Z")
    newest_sha = git(origin, "rev-parse", "HEAD")
    host = row(tmp_path, repo_url=str(origin))
    tips = SystemOmnidashHostPorts().list_branches(host, load_schedule())
    chosen = newest_branch(tips)
    assert chosen is not None
    assert (chosen.branch, chosen.sha) == ("aaa-new", newest_sha)
    assert {t.branch for t in tips} == {"dev", "zzz-old", "aaa-new"}
    pinned = SystemOmnidashHostPorts().resolve_commit(host, load_schedule(), newest_sha)
    assert pinned is not None
    assert pinned.branch == "aaa-new"
    missing = host.model_copy(update={"repo_url": str(tmp_path / "nowhere")})
    with pytest.raises(OmnidashPollError):
        SystemOmnidashHostPorts().list_branches(missing, load_schedule())


# -- the package names no host and holds no interval literal -------------------------------------
HOST_FACT_PATTERNS = (
    r"\bh0\d\d\b",
    r"hp-gen\d",
    r"\.ts\.net",
    r"\b100\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
    r"\b192\.168\.\d{1,3}\.\d{1,3}\b",
    r"\b8088\b",
)


def literal_offenders(files: Sequence[Path], patterns: Sequence[str]) -> list[str]:
    found = []
    for file in files:
        for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
            for pattern in patterns:
                if re.search(pattern, line):
                    found.append(f"{file.name}:{number}: {pattern}")
    return found


def package_code() -> list[Path]:
    return [*NODE_DIR.rglob("*.py"), MODEL_FILE, *NODE_DIR.glob("metadata.yaml")]


def test_omnidash_host_package_names_no_host_address_port_or_interval() -> None:
    interval = load_schedule().poll_interval_seconds
    patterns = (*HOST_FACT_PATTERNS, rf"\b{interval}\b")
    assert literal_offenders(package_code(), patterns) == []


def test_omnidash_host_literal_scan_catches_a_planted_literal(tmp_path: Path) -> None:
    planted = tmp_path / "planted.py"
    planted.write_text(
        f"BIND = '{'.'.join(('100', '64', '0', '9'))}'\nINTERVAL = 120\nHOST = 'hp-gen{8}'\n",
        encoding="utf-8",
    )
    found = literal_offenders([planted], (*HOST_FACT_PATTERNS, r"\b120\b"))
    assert len(found) == 3


def test_omnidash_host_example_overlay_validates_and_uses_documentation_addresses() -> (
    None
):
    document = yaml.safe_load(
        (NODE_DIR / "overlay.example.yaml").read_text(encoding="utf-8")
    )
    overlay = ModelOmnidashHostOverlay.model_validate(document)
    assert overlay.hosts[0].name == "host-a"
    assert host_gaps(overlay) == ()
    assert overlay.hosts[0].bind_address.startswith("192.0.2.")


def test_omnidash_host_contract_owns_the_interval_default() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    assert contract["schedule"]["poll_interval_seconds"] > 0
    assert list(contract["schedule"]["schedulers"]) == ["systemd-user"]


@pytest.mark.parametrize("page_name", ["simple.html", "detail.html"])
def test_omnidash_host_floor_page_has_no_links_area(page_name: str) -> None:
    page = (
        Path(__file__).resolve().parents[1]
        / "src/omnimarket/nodes/node_factory_floor_publish_effect/page"
        / page_name
    )
    text = page.read_text(encoding="utf-8")
    assert not re.search(r"<nav|class=\"[^\"]*links|id=\"[^\"]*links", text, re.I)


def test_omnidash_host_floor_main_page_tab_bar_is_a_div_with_both_tabs() -> None:
    page = (
        Path(__file__).resolve().parents[1]
        / "src/omnimarket/nodes/node_factory_floor_publish_effect/page/simple.html"
    )
    text = page.read_text(encoding="utf-8")
    assert re.search(r"<div class=\"tabs\" role=\"tablist\"", text)
    assert 'href="#process"' in text
    assert 'href="#machines"' in text


@pytest.mark.parametrize(
    ("system", "machine", "suffix"),
    [
        ("Linux", "x86_64", "linux-x64"),
        ("Linux", "aarch64", "linux-arm64"),
        ("Darwin", "arm64", "darwin-arm64"),
        ("Darwin", "x86_64", "darwin-x64"),
    ],
)
def test_omnidash_host_node_archive_names_the_distribution_for_each_system_and_machine(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    system: str,
    machine: str,
    suffix: str,
) -> None:
    import platform

    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    assert node_archive(row(tmp_path)) == f"node-v22.13.0-{suffix}"


def test_omnidash_host_node_archive_refuses_an_unknown_machine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import platform

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "riscv64")
    with pytest.raises(ValueError, match="no node distribution"):
        node_archive(row(tmp_path))


def test_omnidash_host_node_archive_refuses_an_unknown_system(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import platform

    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    with pytest.raises(ValueError, match="no node distribution for system"):
        node_archive(row(tmp_path))


# -- serve mode: a pinned ref, the server entry, the declared env files and port --------------
def serve_row(tmp_path: Path, **overrides: object) -> ModelOmnidashHostRow:
    values: dict[str, object] = {
        "mode": "serve",
        "serve_ref": SHA_A,
        "env_files": [str(tmp_path / "a.env"), str(tmp_path / "b.env")],
    }
    values.update(overrides)
    return row(tmp_path, **values)


def test_omnidash_host_serve_unit_runs_the_server_entry_with_env_files_and_port(
    tmp_path: Path,
) -> None:
    schedule = load_schedule()
    host = serve_row(tmp_path)
    service, _updater, _timer = render_units(
        schedule, host, overlay_path=tmp_path / "overlay.yaml", home=tmp_path
    )
    assert f"ExecStart=/{schedule.current_link}" not in service
    assert (
        f"ExecStart={host.build_root}/{schedule.current_link}/{schedule.serve_runner} "
        f"{schedule.serve_entry}\n" in service
    )
    assert f"EnvironmentFile={tmp_path / 'a.env'}\n" in service
    assert f"EnvironmentFile={tmp_path / 'b.env'}\n" in service
    assert service.index("a.env") < service.index("b.env")
    assert 'Environment="PORT=18080"' in service
    assert "npm run dev" not in service
    assert "--strictPort" not in service


def test_omnidash_host_dev_unit_is_unchanged_by_serve_mode(tmp_path: Path) -> None:
    service = render_units(
        load_schedule(), row(tmp_path), overlay_path=tmp_path / "o.yaml", home=tmp_path
    )[0]
    assert "npm run dev" in service
    assert "EnvironmentFile" not in service
    assert "PORT=" not in service


def test_omnidash_host_serve_row_needs_a_ref_and_absolute_env_files(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="serve_ref"):
        serve_row(tmp_path, serve_ref="")
    with pytest.raises(ValueError, match="absolute"):
        serve_row(tmp_path, env_files=["relative.env"])
    with pytest.raises(ValueError, match="serve mode"):
        row(tmp_path, serve_ref="dev")


class RefPorts(FakePorts):
    """Resolves a ref name the way the mirror does: a branch name or a commit."""

    def resolve_commit(
        self,
        host: ModelOmnidashHostRow,
        schedule: ModelOmnidashHostSchedule,
        sha: str,
    ) -> ModelOmnidashBranchTip | None:
        self.calls.append(("resolve", sha))
        return next((t for t in self.tips if sha in (t.sha, t.branch)), None)


def test_omnidash_host_serve_mode_serves_its_ref_not_the_newest_branch(
    tmp_path: Path,
) -> None:
    ports = RefPorts([tip("pr-branch", SHA_A, 100), tip("newer", SHA_B, 900)])
    host = serve_row(tmp_path, serve_ref="pr-branch")
    result = HandlerOmnidashHostEffect(ports, clock=Clock()).handle(
        ModelOmnidashHostUpdateCommand(host=host, schedule=load_schedule())
    )
    assert result.outcome == "switched"
    assert ports.serving == SHA_A
    assert ("build", SHA_B) not in ports.calls


def test_omnidash_host_serve_mode_unresolvable_ref_changes_nothing_served(
    tmp_path: Path,
) -> None:
    ports = RefPorts([tip("newer", SHA_B, 900)])
    host = serve_row(tmp_path, serve_ref="gone")
    result = HandlerOmnidashHostEffect(ports, clock=Clock()).handle(
        ModelOmnidashHostUpdateCommand(host=host, schedule=load_schedule())
    )
    assert result.outcome == "no-branches"
    assert ports.serving is None


def test_omnidash_host_serve_candidate_runs_the_server_entry_on_the_scratch_port(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.env").write_text("# note\nFIRST=1\nexport SECOND='two'\n")
    (tmp_path / "b.env").write_text('FIRST="override"\n\nTHIRD=3\n')
    schedule = load_schedule()
    host = serve_row(tmp_path)
    argv, env = serve_candidate(host, schedule, tmp_path / "build")
    assert argv == [
        str(tmp_path / "build" / schedule.serve_runner),
        schedule.serve_entry,
    ]
    assert env["PORT"] == "18081"
    assert (env["FIRST"], env["SECOND"], env["THIRD"]) == ("override", "two", "3")


def test_omnidash_host_serve_contract_declares_the_server_entry_and_runner() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    assert contract["schedule"]["serve_entry"] == "server/index.ts"
    assert contract["schedule"]["serve_runner"].endswith("tsx")


def test_omnidash_host_row_may_take_over_a_named_service_unit(tmp_path: Path) -> None:
    host = serve_row(tmp_path, service_unit="taken-over")
    assert (
        "SyslogIdentifier=taken-over\n"
        in render_units(
            load_schedule(), host, overlay_path=tmp_path / "o.yaml", home=tmp_path
        )[0]
    )
    systemd = FakeSystemd()
    blob, sums = node_tarball("22.13.0")
    adopter = OmnidashHostInstaller(
        schedule=load_schedule(),
        overlay=ModelOmnidashHostOverlay(hosts=(host,)),
        home=tmp_path / "home",
        overlay_path=tmp_path / "overlay.yaml",
        run=systemd,
        fetch=lambda url: sums.encode() if url.endswith("SHASUMS256.txt") else blob,
        user="tester",
    )
    assert adopter.install("host-a").exit_code == 0
    units = tmp_path / "home/.config/systemd/user"
    assert "taken-over.service" in {p.name for p in units.iterdir()}
    assert "omnidash-host.service" not in {p.name for p in units.iterdir()}
    assert ["systemctl", "--user", "enable", "taken-over.service"] in systemd.commands


def test_omnidash_host_serve_mode_health_reads_the_probe_route_not_the_signed_in_page(
    tmp_path: Path,
) -> None:
    schedule = load_schedule()
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    assert contract["schedule"]["serve_health_path"] == "/api/health-probe"
    assert health_path_of(serve_row(tmp_path), schedule) == "/api/health-probe"
    assert health_path_of(row(tmp_path), schedule) == schedule.health_path == "/"


def test_omnidash_host_serve_mode_retries_a_refused_pin_on_the_next_poll(
    tmp_path: Path,
) -> None:
    ports = RefPorts([tip("pr-branch", SHA_A, 100)], health_fails={SHA_A})
    host = serve_row(tmp_path, serve_ref="pr-branch")
    handler = HandlerOmnidashHostEffect(ports, clock=Clock())
    command = ModelOmnidashHostUpdateCommand(host=host, schedule=load_schedule())
    assert handler.handle(command).outcome == "refused-health"
    ports.health_fails = set()
    assert handler.handle(command).outcome == "switched"
    assert ports.serving == SHA_A


# -- serve mode: the declared env the node writes (OMN-25104) --------------------------------
def test_omnidash_host_serve_unit_reads_the_declared_env_file_last(
    tmp_path: Path,
) -> None:
    schedule = load_schedule()
    host = serve_row(tmp_path, env={"OMNIDASH_DATA_SOURCE": "http"})
    service, _updater, _timer = render_units(
        schedule, host, overlay_path=tmp_path / "overlay.yaml", home=tmp_path
    )
    declared = declared_env_file_of(host)
    assert service.rstrip().count(f"EnvironmentFile={declared}\n") == 1
    assert service.index("b.env") < service.index(declared)
    assert service.index(declared) < service.index("ExecStart")


def test_omnidash_host_serve_unit_without_declared_env_has_no_declared_file(
    tmp_path: Path,
) -> None:
    host = serve_row(tmp_path)
    service = render_units(
        load_schedule(), host, overlay_path=tmp_path / "o.yaml", home=tmp_path
    )[0]
    assert ".declared.env" not in service


@pytest.mark.parametrize(
    "name",
    ["KEYCLOAK_CLIENT_SECRET", "SOME_PASSWORD", "API_TOKEN", "DB_DSN", "lower_case"],
)
def test_omnidash_host_declared_env_refuses_a_secret_looking_or_malformed_name(
    tmp_path: Path, name: str
) -> None:
    with pytest.raises(ValueError, match="declared env name"):
        serve_row(tmp_path, env={name: "x"})


def test_omnidash_host_declared_env_accepts_a_secret_store_path(tmp_path: Path) -> None:
    host = serve_row(tmp_path, env={"OMNIDASH_SECRET_STORE_PATH": "/shared/env"})
    assert host.env == {"OMNIDASH_SECRET_STORE_PATH": "/shared/env"}


@pytest.mark.parametrize("value", ["hunter2-literal-secret", "relative/path", "/a b"])
def test_omnidash_host_declared_env_refuses_a_literal_value_for_the_store_path_name(
    tmp_path: Path, value: str
) -> None:
    with pytest.raises(ValueError, match="store path"):
        serve_row(tmp_path, env={"OMNIDASH_SECRET_STORE_PATH": value})


def test_omnidash_host_declared_env_belongs_to_serve_mode_only(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="serve mode only"):
        row(tmp_path, env={"OMNIDASH_DATA_SOURCE": "http"})


def test_omnidash_host_serve_candidate_applies_the_declared_env_over_the_files(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.env").write_text("OMNIDASH_DATA_SOURCE=postgres\n")
    host = serve_row(
        tmp_path,
        env_files=[str(tmp_path / "a.env")],
        env={"OMNIDASH_DATA_SOURCE": "http"},
    )
    _argv, env = serve_candidate(host, load_schedule(), tmp_path / "build")
    assert env["OMNIDASH_DATA_SOURCE"] == "http"


def test_omnidash_host_install_writes_the_declared_env_file_and_restarts_once(
    tmp_path: Path,
) -> None:
    schedule = load_schedule()
    host = serve_row(
        tmp_path,
        build_root=str(tmp_path / "root"),
        status_path=str(tmp_path / "root" / "status.json"),
        env={
            "OMNIDASH_DATA_SOURCE": "http",
            "KEYCLOAK_ISSUER": "http://kc.example.test/realms/r",
        },
    )
    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        out = {"show-user": "Linger=yes", "is-active": "active"}.get(
            argv[1] if argv[0] == "loginctl" else argv[2], "enabled"
        )
        return subprocess.CompletedProcess(argv, 0, out, "")

    installer = OmnidashHostInstaller(
        schedule=schedule,
        overlay=ModelOmnidashHostOverlay(hosts=(host,)),
        home=tmp_path / "home",
        overlay_path=tmp_path / "o.yaml",
        run=run,
        fetch=lambda _url: b"",
    )
    # the pinned node is already unpacked
    node_dir = Path(host.tools_root) / node_archive(host) / "bin"
    node_dir.mkdir(parents=True)
    (node_dir / "node").write_text("")
    first = installer.install(host.name)
    assert first.exit_code == 0, first.stderr
    text = Path(declared_env_file_of(host)).read_text()
    assert text == (
        "KEYCLOAK_ISSUER=http://kc.example.test/realms/r\nOMNIDASH_DATA_SOURCE=http\n"
    )
    restarts = [c for c in calls if c[:3] == ["systemctl", "--user", "restart"]]
    assert len(restarts) == 1
    calls.clear()
    second = installer.install(host.name)
    assert second.changed is False
    assert not [c for c in calls if c[:3] == ["systemctl", "--user", "restart"]]


# -- serve mode: the Keycloak client secret by store reference (OMN-25104) --------------------
def test_omnidash_host_contract_local_names_the_store_ref_never_a_value(
    tmp_path: Path,
) -> None:
    host = serve_row(
        tmp_path, keycloak_client_secret_ref="store:KEYCLOAK_CLIENT_SECRET"
    )
    written = yaml.safe_load(contract_local_text(host))
    assert written["auth"] == {
        "keycloak_client_secret_ref": "store:KEYCLOAK_CLIENT_SECRET"
    }
    assert written["data_source"]["url"] == host.projection_api_url


def test_omnidash_serve_contract_local_reads_projection_same_origin_when_bridge_is_declared(
    tmp_path: Path,
) -> None:
    # The browser cannot read the projection API cross-origin (no CORS headers), so a serve row that declares the
    # server's upstream (OMNIDASH_BRIDGE_URL) bakes an empty, same-origin browser URL into the build.
    host = serve_row(
        tmp_path,
        env={"OMNIDASH_BRIDGE_URL": "http://projection.example:8085/projection-api"},
    )
    written = yaml.safe_load(contract_local_text(host))
    assert written["data_source"]["url"] == ""
    assert written["data_source"]["projection_tenant_id"] == host.projection_tenant_id


def test_omnidash_serve_contract_local_empty_url_is_a_double_quoted_empty_string(
    tmp_path: Path,
) -> None:
    # The dashboard's own generate:config reads contract.local.yaml line by line with
    # /^\s+(\w+):\s+"?([^"]*)"?\s*$/ and strips only double quotes: a single-quoted empty string ('') is read as
    # the two characters '' and the built page fetched "''/projections" (read live on h201, 2026-11-30).
    host = serve_row(
        tmp_path,
        env={"OMNIDASH_BRIDGE_URL": "http://projection.example:8085/projection-api"},
    )
    text = contract_local_text(host)
    url_line = next(
        line for line in text.splitlines() if line.lstrip().startswith("url:")
    )
    match = re.match(r'^\s+(\w+):\s+"?([^"]*)"?\s*$', url_line)
    assert match is not None
    assert match.group(2) == ""
    assert yaml.safe_load(text)["data_source"]["url"] == ""


def test_omnidash_serve_contract_local_keeps_the_url_without_a_declared_bridge(
    tmp_path: Path,
) -> None:
    host = serve_row(tmp_path)
    written = yaml.safe_load(contract_local_text(host))
    assert written["data_source"]["url"] == host.projection_api_url


def test_omnidash_host_contract_local_has_no_auth_block_without_a_ref(
    tmp_path: Path,
) -> None:
    assert "auth" not in yaml.safe_load(contract_local_text(serve_row(tmp_path)))


@pytest.mark.parametrize("ref", ["plainvalue", "file:X", "store:", "store:lower"])
def test_omnidash_host_secret_ref_refuses_anything_but_a_named_store_or_env_ref(
    tmp_path: Path, ref: str
) -> None:
    with pytest.raises(ValueError, match="secret ref"):
        serve_row(tmp_path, keycloak_client_secret_ref=ref)


def test_omnidash_host_secret_ref_belongs_to_serve_mode_only(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="serve mode only"):
        row(tmp_path, keycloak_client_secret_ref="store:KEYCLOAK_CLIENT_SECRET")


def test_omnidash_host_install_rewrites_the_served_builds_contract_and_restarts(
    tmp_path: Path,
) -> None:
    schedule = load_schedule()
    host = serve_row(
        tmp_path,
        build_root=str(tmp_path / "root"),
        status_path=str(tmp_path / "root" / "status.json"),
        keycloak_client_secret_ref="store:KEYCLOAK_CLIENT_SECRET",
    )
    served = tmp_path / "root" / "builds" / "abc"
    served.mkdir(parents=True)
    (served / "contract.local.yaml").write_text("data_source: {}\n")
    (tmp_path / "root" / schedule.current_link).symlink_to(served)
    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        out = {"show-user": "Linger=yes", "is-active": "active"}.get(
            argv[1] if argv[0] == "loginctl" else argv[2], "enabled"
        )
        return subprocess.CompletedProcess(argv, 0, out, "")

    installer = OmnidashHostInstaller(
        schedule=schedule,
        overlay=ModelOmnidashHostOverlay(hosts=(host,)),
        home=tmp_path / "home",
        overlay_path=tmp_path / "o.yaml",
        run=run,
        fetch=lambda _url: b"",
    )
    node_dir = Path(host.tools_root) / node_archive(host) / "bin"
    node_dir.mkdir(parents=True)
    (node_dir / "node").write_text("")
    assert installer.install(host.name).exit_code == 0
    assert (served / "contract.local.yaml").read_text() == contract_local_text(host)
    assert [c for c in calls if c[:3] == ["systemctl", "--user", "restart"]]
    calls.clear()
    assert installer.install(host.name).changed is False
    assert not [c for c in calls if c[:3] == ["systemctl", "--user", "restart"]]


# -- a changed rendered contract rebuilds even when the source sha is the same ---------------------
def test_omnidash_host_changed_rendered_contract_rebuilds_the_same_sha(
    tmp_path: Path,
) -> None:
    # Five whys: the page still fetched the absolute projection URL -> the build kept the old contract.local.yaml ->
    # the updater answered "unchanged" because the sha equalled served_sha -> its only key was the sha -> a
    # rendered-config change was never part of the key. The digest of the rendered contract is part of it now.
    clock = Clock()
    ports = RefPorts([tip("pr-branch", SHA_A, 100)])
    before = serve_row(tmp_path, serve_ref="pr-branch")
    after = serve_row(
        tmp_path,
        serve_ref="pr-branch",
        env={"OMNIDASH_BRIDGE_URL": "http://projection.example:8085/projection-api"},
    )
    schedule = load_schedule()

    def run(host: ModelOmnidashHostRow) -> str:
        return (
            HandlerOmnidashHostEffect(ports, clock=clock)
            .handle(ModelOmnidashHostUpdateCommand(host=host, schedule=schedule))
            .outcome
        )

    assert run(before) == "switched"
    assert run(before) == "unchanged"
    ports.calls.clear()
    assert run(after) == "switched"
    assert ("build", SHA_A) in ports.calls
    assert ("switch", SHA_A) in ports.calls
    assert run(after) == "unchanged"


def test_omnidash_host_status_without_a_contract_digest_rebuilds_once(
    tmp_path: Path,
) -> None:
    # A status written before the digest existed cannot say what contract the served build holds.
    ports = RefPorts([tip("pr-branch", SHA_A, 100)])
    host = serve_row(tmp_path, serve_ref="pr-branch")
    write_status(
        Path(host.status_path),
        ModelOmnidashHostStatus(served_branch="pr-branch", served_sha=SHA_A),
    )
    result = HandlerOmnidashHostEffect(ports, clock=Clock()).handle(
        ModelOmnidashHostUpdateCommand(host=host, schedule=load_schedule())
    )
    assert result.outcome == "switched"
    assert result.status.served_contract_digest is not None


def test_omnidash_host_build_directory_follows_the_rendered_contract(
    tmp_path: Path,
) -> None:
    plain = serve_row(tmp_path)
    bridged = serve_row(
        tmp_path, env={"OMNIDASH_BRIDGE_URL": "http://projection.example:8085/p"}
    )
    assert build_dir_name(plain, SHA_A) != build_dir_name(bridged, SHA_A)
    assert build_dir_name(plain, SHA_A) == build_dir_name(plain, SHA_A)
    assert build_dir_name(plain, SHA_A).startswith(SHA_A)


# OMN-28085 (parent OMN-24239): the updater reads its hosts from the settings store first.
STORE_ROW = {
    "name": "host-a",
    "ssh_target": "host-a",
    "bind_address": "192.0.2.10",
    "port": 18080,
    "scratch_port": 18081,
    "serve_url": "http://host-a.example.test:18080/",
    "repo_url": "https://example.test/org/dashboard.git",
    "build_root": "/example/omnidash-host",
    "node_version": "22.13.0",
    "tools_root": "/example/omnidash-host/tools",
    "node_dist_base": "https://example.test/node-dist",
    "status_path": "/example/omnidash-host/status.json",
    "bus_lane": "dev",
    "projection_tenant_id": "00000000-0000-0000-0000-000000000000",
    "python": "/example/venv/bin/python",
}


class FakeOverlayStore(InMemoryOverlayStore):
    """The one method the reader calls: the store's current record of an overlay, or none."""

    def __init__(self, document: dict[str, object] | None) -> None:
        super().__init__()
        self.document = document
        self.read: list[str] = []

    async def read_current(self, overlay_id: str) -> Mapping[str, JsonType] | None:
        self.read.append(overlay_id)
        if self.document is None:
            return None
        return {"document": cast("dict[str, JsonType]", self.document)}


def overlay_file_with(tmp_path: Path, url: str) -> dict[str, str]:
    path = tmp_path / "overlay.yaml"
    path.write_text(
        yaml.safe_dump({"hosts": [{**STORE_ROW, "projection_api_url": url}]}),
        encoding="utf-8",
    )
    return {OVERLAY_FILE_ENV: str(path)}


def test_omnidash_host_projection_api_url_store_value_wins_over_the_file(
    tmp_path: Path,
) -> None:
    environ = overlay_file_with(tmp_path, "http://192.0.2.1:3002")
    store = FakeOverlayStore(
        {"hosts": [{**STORE_ROW, "projection_api_url": "http://192.0.2.2:33002"}]}
    )
    loaded = load_overlay(environ, store=store)
    assert [h.projection_api_url for h in loaded.hosts] == ["http://192.0.2.2:33002"]
    assert store.read == ["node_omnidash_host_effect"]


def test_omnidash_host_projection_api_url_store_without_a_record_leaves_the_file(
    tmp_path: Path,
) -> None:
    environ = overlay_file_with(tmp_path, "http://192.0.2.1:3002")
    loaded = load_overlay(environ, store=FakeOverlayStore(None))
    assert [h.projection_api_url for h in loaded.hosts] == ["http://192.0.2.1:3002"]


def test_omnidash_host_projection_api_url_store_record_makes_the_file_literal_unneeded(
    tmp_path: Path,
) -> None:
    path = tmp_path / "overlay.yaml"
    path.write_text(yaml.safe_dump({"hosts": [STORE_ROW]}), encoding="utf-8")
    store = FakeOverlayStore(
        {"hosts": [{**STORE_ROW, "projection_api_url": "http://192.0.2.2:33002"}]}
    )
    loaded = load_overlay({OVERLAY_FILE_ENV: str(path)}, store=store)
    assert loaded.hosts[0].projection_api_url == "http://192.0.2.2:33002"


def test_omnidash_host_projection_api_url_store_file_without_it_refuses_when_no_store(
    tmp_path: Path,
) -> None:
    path = tmp_path / "overlay.yaml"
    path.write_text(yaml.safe_dump({"hosts": [STORE_ROW]}), encoding="utf-8")
    with pytest.raises(NodeOverlayError):
        load_overlay({OVERLAY_FILE_ENV: str(path)}, store=None)


def test_omnidash_host_updater_unit_declares_the_store_it_reads_first(
    tmp_path: Path,
) -> None:
    declared = row(
        tmp_path,
        settings_bootstrap_file="/example/settings-store.bootstrap",
        store_env_command=(
            "/usr/bin/python3",
            "/example/store_env.py",
            "/example/identity.env",
            "--",
        ),
    )
    _, updater, _ = render_units(
        load_schedule(), declared, overlay_path=tmp_path / "o.yaml", home=tmp_path
    )
    assert "EnvironmentFile=/example/settings-store.bootstrap\n" in updater
    assert (
        "ExecStart=/usr/bin/python3 /example/store_env.py /example/identity.env -- "
        "/opt/venv/bin/python -m omnimarket.nodes.node_omnidash_host_effect update "
        "--host host-a\n"
    ) in updater
    _, plain, _ = render_units(
        load_schedule(), row(tmp_path), overlay_path=tmp_path / "o.yaml", home=tmp_path
    )
    assert "EnvironmentFile=" not in plain
    assert "ExecStart=/opt/venv/bin/python -m omnimarket.nodes" in plain


def test_omnidash_host_store_declaration_is_all_or_nothing(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="together or not at all"):
        row(tmp_path, settings_bootstrap_file="/example/settings-store.bootstrap")
    with pytest.raises(ValueError, match="together or not at all"):
        row(tmp_path, store_env_command=("/usr/bin/python3",))
    with pytest.raises(ValueError, match="absolute path"):
        row(
            tmp_path,
            settings_bootstrap_file="relative.bootstrap",
            store_env_command=("/usr/bin/python3",),
        )


# -- serve mode: settings come from the settings store, not an env file (OMN-27050) ------------
def test_omnidash_host_serve_unit_with_store_names_carries_no_environment_file_line(
    tmp_path: Path,
) -> None:
    host = serve_row(
        tmp_path,
        env_files=[],
        store_names=["OMNIDASH_DATA_SOURCE"],
        registry_root=str(tmp_path / "registry"),
    )
    service = render_units(
        load_schedule(), host, overlay_path=tmp_path / "o.yaml", home=tmp_path
    )[0]
    # An EnvironmentFile line added to the renderer for a store row turns this assertion red.
    assert "EnvironmentFile" not in service
    assert ".env" not in service.replace("/.omnibase/.env", "")


def test_omnidash_host_install_writes_no_declared_env_file_for_a_store_row(
    tmp_path: Path,
) -> None:
    host = serve_row(
        tmp_path,
        env_files=[],
        store_names=["OMNIDASH_DATA_SOURCE"],
        registry_root=str(tmp_path / "registry"),
    )
    assert declared_env_file_of(host) == ""


def test_omnidash_host_install_restarts_the_active_unit_when_it_moves_to_the_store(
    tmp_path: Path,
) -> None:
    host = serve_row(
        tmp_path,
        env_files=[],
        build_root=str(tmp_path / "root"),
        status_path=str(tmp_path / "root" / "status.json"),
        store_names=["OMNIDASH_DATA_SOURCE"],
        registry_root=str(tmp_path / "registry"),
    )
    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        out = {"show-user": "Linger=yes", "is-active": "active"}.get(
            argv[1] if argv[0] == "loginctl" else argv[2], "enabled"
        )
        return subprocess.CompletedProcess(argv, 0, out, "")

    installer = OmnidashHostInstaller(
        schedule=load_schedule(),
        overlay=ModelOmnidashHostOverlay(hosts=(host,)),
        home=tmp_path / "home",
        overlay_path=tmp_path / "o.yaml",
        run=run,
        fetch=lambda _url: b"",
    )
    node_dir = Path(host.tools_root) / node_archive(host) / "bin"
    node_dir.mkdir(parents=True)
    (node_dir / "node").write_text("")
    first = installer.install(host.name)
    assert first.exit_code == 0, first.stderr
    assert not list((tmp_path / "root").glob("*.env"))
    restarts = [c for c in calls if c[:3] == ["systemctl", "--user", "restart"]]
    assert len(restarts) == 1
    calls.clear()
    assert installer.install(host.name).exit_code == 0
    assert [c for c in calls if c[:3] == ["systemctl", "--user", "restart"]] == []
