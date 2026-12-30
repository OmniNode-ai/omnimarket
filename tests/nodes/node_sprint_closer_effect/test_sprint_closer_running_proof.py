# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Proof of running for every repository a ticket merged into (OMN-28339)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.declared_repositories import (
    PACKAGED_OVERLAY,
    load_scope_overlay,
)
from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    EnumRuntimeReceiptKind,
    ModelRuntimeReceipt,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_repository_merges import (
    RepositoryMergeReader,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_image import (
    running_image,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_proof import (
    ModelRunningReading,
    RunningBuildReader,
    repository_holds,
    with_declared_sources,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelCloseoutRuling,
)
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    DESCRIPTION,
    MERGED_REF,
    TICKET,
    Dod,
    Linear,
    World,
    assert_done,
    assert_held,
)

pytestmark = pytest.mark.unit

PLUGIN = "onex@omninode-tools"
ENTRIES = {
    "omnimarket": {"running_receipt": "lab_pass"},
    "omnibase_infra": {"running_receipt": "runtime_base_label"},
    "omnibase_core": {"running_receipt": "lock_pin"},
    "omnibase_spi": {"running_receipt": "lock_pin"},
    "omniclaude": {"running_receipt": "installed_plugin", "plugin_id": PLUGIN},
    "omnidash": {},
    "omnimemory": {"running_receipt": "excused"},
}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


def _git(clone: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(clone: Path, message: str, files: dict[str, str] | None = None) -> str:
    if not (clone / ".git").exists():
        clone.mkdir(parents=True, exist_ok=True)
        _git(clone, "init", "-q")
    for name, text in (files or {}).items():
        (clone / name).write_text(text, encoding="utf-8")
        _git(clone, "add", name)
    _git(clone, "commit", "-q", "--allow-empty", "-m", message)
    return _git(clone, "rev-parse", "HEAD")


def _overlay() -> ModelCloseoutScopeOverlay:
    scope = yaml.safe_load(PACKAGED_OVERLAY.read_text(encoding="utf-8"))
    scope["pr_repositories"] = [
        {"name": n, "default_branch": "dev", "location": "under_registry", **extra}
        for n, extra in ENTRIES.items()
    ]
    return ModelCloseoutScopeOverlay.model_validate(scope)


def _labels(commit: str, **changed: str) -> dict[str, str]:
    return {
        "com.omninode.dev_build.runtime_base": f"stack/infra-runtime-base:20261226T131212Z-{commit}",
        "org.opencontainers.image.revision": commit,
        "com.omninode.build_source": "release",
        **changed,
    }


def _lock(core_sha: str, spi_version: str) -> str:
    return f"""
[[package]]
name = "omnibase-core"
version = "0.47.100"
source = {{ git = "https://github.com/OmniNode-ai/omnibase_core.git?tag=dev-1#{core_sha}" }}

[[package]]
name = "omnibase-spi"
version = "{spi_version}"
source = {{ registry = "https://pypi.org/simple" }}
"""


def _record(path: Path, commit: str) -> Path:
    path.write_text(
        json.dumps({"version": 2, "plugins": {PLUGIN: [{"gitCommitSha": commit}]}}),
        encoding="utf-8",
    )
    return path


def _reading(
    home: Path, labels: dict[str, str] | None, record: Path | None = None
) -> ModelRunningReading:
    return RunningBuildReader(
        home,
        _overlay(),
        lab_pass=None,
        image_labels=lambda: labels,
        plugin_record=record,
    ).read()


def _of(reading: ModelRunningReading, repository: str) -> list[str]:
    return [r.revision for r in reading.receipts if r.repository == repository]


def test_running_proof_every_repo_holds_and_names_each_unproven(tmp_path: Path) -> None:
    merges: dict[str, tuple[str, str]] = {}
    for name in ENTRIES:
        clone = tmp_path / name
        merges[name] = (str(clone), _commit(clone, f"fix({TICKET}): {name}"))
    reading = ModelRunningReading(
        receipts=(
            ModelRuntimeReceipt(
                kind=EnumRuntimeReceiptKind.LAB_PASS,
                passed=True,
                revision=merges["omnimarket"][1],
            ),
        )
    )
    text = "\n".join(repository_holds(merges, _overlay(), reading))
    for name in (
        "omnibase_infra",
        "omnibase_core",
        "omnibase_spi",
        "omniclaude",
        "omnidash",
    ):
        assert f"{name}: " in text, text
    assert "omnimarket: " not in text, text
    assert "omnimemory" not in text, "an excused entry needs no receipt"
    assert (
        repository_holds({"omnimarket": merges["omnimarket"]}, _overlay(), reading)
        == ()
    )


def test_running_proof_every_repo_needs_that_repositorys_receipt(
    tmp_path: Path,
) -> None:
    clone = tmp_path / "omnibase_infra"
    sha = _commit(clone, f"fix({TICKET}): infra")
    foreign = ModelRuntimeReceipt(
        kind=EnumRuntimeReceiptKind.LAB_PASS, passed=True, revision=sha
    )
    named = ModelRuntimeReceipt(
        kind=EnumRuntimeReceiptKind.RUNNING_BUILD,
        passed=True,
        revision=sha,
        repository="omnimarket",
    )
    held = repository_holds(
        {"omnibase_infra": (str(clone), sha)},
        _overlay(),
        ModelRunningReading(receipts=(foreign, named)),
    )
    assert len(held) == 1
    assert "omnibase_infra" in held[0]


def test_running_proof_every_repo_holds_an_older_merge_in_another_repository(
    world: World,
) -> None:
    """The decision node allows the omnimarket merge; an unrun merge elsewhere still holds."""
    scope = yaml.safe_load(world.scope_path.read_text(encoding="utf-8"))
    scope["pr_repositories"].append(
        {"name": "omnidash", "default_branch": "dev", "location": "under_registry"}
    )
    world.scope_path.write_text(yaml.safe_dump(scope), encoding="utf-8")
    other = world.home / "omnidash"
    sha = _commit(other, f"fix({TICKET}): dash")
    _git(other, "update-ref", "refs/remotes/origin/dev", sha)
    linear = Linear(DESCRIPTION + f"\nLanded in {MERGED_REF}\n")
    assert_held(world.run(linear), linear, "omnidash")


def test_running_proof_every_repo_sets_done_when_each_is_proven(world: World) -> None:
    linear = Linear(DESCRIPTION + f"\nLanded in {MERGED_REF}\n")
    assert_done(world.run(linear), linear)


def test_running_proof_every_repo_reader_not_reached_is_unread(tmp_path: Path) -> None:
    for name in list(ENTRIES)[:2]:
        clone = tmp_path / name
        sha = _commit(clone, f"fix({TICKET}): {name}")
        _git(clone, "update-ref", "refs/remotes/origin/dev", sha)
    reader = RepositoryMergeReader(tmp_path, _overlay())
    found = reader.merges_by_repository(TICKET)
    assert set(found) == set(list(ENTRIES)[:2])
    assert set(reader.unread_repositories) == set(list(ENTRIES)[2:])


def _repository_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    missing: str | None = None,
    failed: str | None = None,
) -> World:
    """Twenty listed repositories; only the twentieth has the ticket's merge."""
    world = World(
        tmp_path, monkeypatch, repository="project-20", running_receipt="lab_pass"
    )
    scope = yaml.safe_load(world.scope_path.read_text(encoding="utf-8"))
    seed = tmp_path / "seed"
    sha = _commit(seed, "unrelated work")
    _git(seed, "update-ref", "refs/remotes/origin/dev", sha)
    entries = []
    for number in range(1, 20):
        name = f"project-{number}"
        branch = "absent" if name == failed else "dev"
        entries.append(
            {"name": name, "default_branch": branch, "location": "under_registry"}
        )
        if name != missing:
            clone = world.home / name
            _git(world.home, "clone", "-q", str(seed), name)
            _git(clone, "update-ref", "refs/remotes/origin/dev", sha)
    scope["pr_repositories"] = entries + scope["pr_repositories"]
    world.scope_path.write_text(yaml.safe_dump(scope), encoding="utf-8")
    return world


def _ruling(world: World) -> ModelCloseoutRuling:
    dod = Dod(world.sha)
    sources = world.sources(Linear(), dod=dod)
    assert sources.closeout is not None
    assert sources.pr_state is not None
    return sources.closeout.ask(
        ticket_id=TICKET,
        read=sources.linear.read_issue(TICKET).read,
        criteria=("AC1",),
        watcher=sources.pr_state(),
        dod_state=dod.state,
    )


def test_every_listed_repository_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _repository_scope(tmp_path, monkeypatch)
    reader = RepositoryMergeReader(world.home, load_scope_overlay(world.scope_path))
    assert reader.merges_by_repository(TICKET) == {
        world.clone.name: (str(world.clone), world.sha)
    }
    assert reader.unread_repositories == ()


def test_every_listed_repository_is_read_by_closeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ruling = _ruling(_repository_scope(tmp_path, monkeypatch))
    assert ruling.may_close, ruling.missing


def test_unreadable_repository_still_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing, failed, slow = "project-2", "project-7", "project-11"
    world = _repository_scope(tmp_path, monkeypatch, missing=missing, failed=failed)
    overlay = load_scope_overlay(world.scope_path)
    unread = (missing, failed, slow)
    successful = []
    real_git = RepositoryMergeReader._git

    def read(clone: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if clone.name == slow:
            raise subprocess.TimeoutExpired(["git", *args], timeout=1)
        result = real_git(clone, *args)
        if args[0] == "log" and result.returncode == 0:
            successful.append(clone.name)
        return result

    monkeypatch.setattr(RepositoryMergeReader, "_git", staticmethod(read))
    reader = RepositoryMergeReader(world.home, overlay)
    found = reader.merges_by_repository(TICKET)
    assert reader.unread_repositories == unread
    assert successful == [
        r.name for r in overlay.pr_repositories if r.name not in unread
    ]
    assert found == {world.clone.name: (str(world.clone), world.sha)}
    ruling = _ruling(world)
    assert not ruling.may_close
    assert (
        f"not read: the merges of {', '.join(unread)} were not read" in ruling.missing
    )


def _inside_parent_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """The listed folders of ``_repository_scope`` with a registry root that is itself
    a repository, whose own log does not name the ticket."""
    world = _repository_scope(tmp_path, monkeypatch)
    sha = _commit(world.home, "parent work")
    _git(world.home, "update-ref", "refs/remotes/origin/dev", sha)
    return world


def _empty_folder(folder: Path) -> None:
    folder.mkdir()


def _empty_git_folder(folder: Path) -> None:
    (folder / ".git").mkdir(parents=True)


def _damaged_head(folder: Path) -> None:
    _git(folder.parent, "init", "-q", folder.name)
    (folder / ".git" / "HEAD").write_text("damaged", encoding="utf-8")


def _assert_only_unread(world: World, name: str) -> None:
    overlay = load_scope_overlay(world.scope_path)
    reader = RepositoryMergeReader(world.home, overlay)
    found = reader.merges_by_repository(TICKET)
    assert reader.unread_repositories == (name,)
    assert found == {world.clone.name: (str(world.clone), world.sha)}
    ruling = _ruling(world)
    assert not ruling.may_close
    assert f"not read: the merges of {name} were not read" in ruling.missing


@pytest.mark.parametrize("broken", [_empty_folder, _empty_git_folder, _damaged_head])
def test_unreadable_repository_still_holds_a_folder_that_is_no_clone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    broken: Callable[[Path], None],
) -> None:
    world = _inside_parent_repository(tmp_path, monkeypatch)
    folder = world.home / "project-2"
    shutil.rmtree(folder)
    broken(folder)
    _assert_only_unread(world, "project-2")


@pytest.mark.parametrize("answer", ["times out", "fails"])
def test_unreadable_repository_still_holds_when_its_root_is_not_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """The question whether the folder is a clone's own root gets no answer, though
    the log of the folder could be read."""
    world = _inside_parent_repository(tmp_path, monkeypatch)
    real_git = RepositoryMergeReader._git

    def read(clone: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if clone.name == "project-11" and "--show-cdup" in args:
            if answer == "times out":
                raise subprocess.TimeoutExpired(["git", *args], timeout=1)
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal")
        return real_git(clone, *args)

    monkeypatch.setattr(RepositoryMergeReader, "_git", staticmethod(read))
    _assert_only_unread(world, "project-11")


@pytest.mark.parametrize("shape", ["worktree", "link"])
def test_every_listed_repository_is_read_through_a_worktree_or_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    world = _inside_parent_repository(tmp_path, monkeypatch)
    real = tmp_path / "real"
    world.clone.rename(real)
    if shape == "worktree":
        _git(real, "worktree", "add", "-q", "--detach", str(world.clone))
        assert (world.clone / ".git").is_file()
    else:
        world.clone.symlink_to(real, target_is_directory=True)
    reader = RepositoryMergeReader(world.home, load_scope_overlay(world.scope_path))
    assert reader.merges_by_repository(TICKET) == {
        world.clone.name: (str(world.clone), world.sha)
    }
    assert reader.unread_repositories == ()
    ruling = _ruling(world)
    assert ruling.may_close, ruling.missing


@pytest.mark.parametrize(
    "labels",
    [
        None,
        {},
        _labels("a" * 40, **{"org.opencontainers.image.revision": "b" * 40}),
        _labels(
            "a" * 40, **{"com.omninode.dev_build.runtime_base": "stack/base:latest"}
        ),
    ],
    ids=["unread", "absent", "disagree", "no-commit"],
)
def test_running_infra_label_none(
    tmp_path: Path, labels: dict[str, str] | None
) -> None:
    assert _of(_reading(tmp_path, labels), "omnibase_infra") == []


def test_running_infra_label_is_the_recorded_commit(tmp_path: Path) -> None:
    assert _of(_reading(tmp_path, _labels("a" * 40)), "omnibase_infra") == ["a" * 40]


def _world_of_locks(
    home: Path, spi_version: str, *, tagged: bool = True
) -> tuple[str, str, str]:
    core_sha = _commit(home / "omnibase_core", "core release")
    spi_sha = _commit(home / "omnibase_spi", "spi release")
    if tagged:
        _git(home / "omnibase_spi", "tag", "v0.23.15")
    infra = _commit(
        home / "omnibase_infra", "lock", {"uv.lock": _lock(core_sha, spi_version)}
    )
    # The lock of omnimarket names other commits and is never read.
    _commit(home / "omnimarket", "lock", {"uv.lock": _lock("f" * 40, "9.9.9")})
    return infra, core_sha, spi_sha


def test_running_lock_pins_of_infra_at_the_running_commit(tmp_path: Path) -> None:
    infra, core_sha, spi_sha = _world_of_locks(tmp_path, "0.23.15")
    _commit(tmp_path / "omnibase_infra", "later", {"uv.lock": _lock("e" * 40, "8.8.8")})
    reading = _reading(tmp_path, _labels(infra))
    assert _of(reading, "omnibase_core") == [core_sha]
    assert _of(reading, "omnibase_spi") == [spi_sha]


def test_running_lock_pins_none_for_a_version_with_no_tag(tmp_path: Path) -> None:
    infra, core_sha, _ = _world_of_locks(tmp_path, "0.23.15", tagged=False)
    reading = _reading(tmp_path, _labels(infra))
    assert _of(reading, "omnibase_core") == [core_sha]
    assert _of(reading, "omnibase_spi") == []
    assert "v0.23.15" in reading.reasons["omnibase_spi"]


def test_running_lock_pins_none_for_a_workspace_build(tmp_path: Path) -> None:
    infra, _, _ = _world_of_locks(tmp_path, "0.23.15")
    reading = _reading(
        tmp_path, _labels(infra, **{"com.omninode.build_source": "workspace"})
    )
    assert _of(reading, "omnibase_core") == []
    assert _of(reading, "omnibase_spi") == []


def _plugin_case(tmp_path: Path) -> tuple[str, str, str]:
    clone = tmp_path / "omniclaude"
    old = _commit(clone, "older")
    merge = _commit(clone, f"fix({TICKET}): plugin")
    return str(clone), old, merge


def test_installed_plugin_receipt_covers_the_merge(tmp_path: Path) -> None:
    clone, _, merge = _plugin_case(tmp_path)
    reading = _reading(tmp_path, None, _record(tmp_path / "installed.json", merge))
    assert repository_holds({"omniclaude": (clone, merge)}, _overlay(), reading) == ()


@pytest.mark.parametrize("case", ["absent", "unread", "no-entry", "older"])
def test_installed_plugin_receipt_holds_with_the_reason(
    tmp_path: Path, case: str
) -> None:
    clone, old, merge = _plugin_case(tmp_path)
    record = tmp_path / "installed.json"
    if case == "unread":
        record.write_text("{", encoding="utf-8")
    elif case == "no-entry":
        record.write_text(json.dumps({"version": 2, "plugins": {}}), encoding="utf-8")
    elif case == "older":
        _record(record, old)
    reading = _reading(tmp_path, None, record)
    held = repository_holds({"omniclaude": (clone, merge)}, _overlay(), reading)
    expected = {
        "absent": "no plugin installation record",
        "unread": "was not read",
        "no-entry": "holds no revision",
        "older": "lacks",
    }[case]
    assert len(held) == 1
    assert held[0].startswith("omniclaude: ")
    assert expected in held[0], held


def _pod(owner: str, digest: str, *, ready: bool = True) -> dict[str, object]:
    return {
        "metadata": {"ownerReferences": [{"name": owner}]},
        "status": {
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
            "containerStatuses": [
                {
                    "name": "omninode-runtime",
                    "imageID": f"registry.example:5000/stack/omninode-runtime@{digest}",
                }
            ],
        },
    }


def test_running_infra_label_image_is_the_ready_runtime_pods() -> None:
    pods = {
        "items": [
            _pod("omninode-runtime-6dc6d4fcf4", "sha256:aa"),
            _pod("omninode-runtime-5b754cc886", "sha256:bb", ready=False),
            _pod("omninode-runtime-effects-5b754cc886", "sha256:cc"),
        ]
    }
    assert running_image(pods, "omninode-runtime") == (
        "stack/omninode-runtime",
        "sha256:aa",
    )
    pods["items"].append(_pod("omninode-runtime-7777777777", "sha256:dd"))
    assert running_image(pods, "omninode-runtime") is None


def test_running_proof_every_repo_source_is_declared_and_excuse_is_stored() -> None:
    scope = yaml.safe_load(PACKAGED_OVERLAY.read_text(encoding="utf-8"))
    scope["pr_repositories"] = [
        {"name": n, "default_branch": "dev", "location": "under_registry", **extra}
        for n, extra in (
            ("omnimarket", {}),
            ("omnibase_infra", {"running_receipt": "excused"}),
            ("omnidash", {}),
        )
    ]
    declared = {
        "omnimarket": {"running_receipt": "lab_pass"},
        "omnibase_infra": {"running_receipt": "runtime_base_label"},
    }
    entries = with_declared_sources(
        ModelCloseoutScopeOverlay.model_validate(scope), declared
    ).pr_repositories
    assert [e.running_receipt for e in entries] == ["lab_pass", "excused", None]
