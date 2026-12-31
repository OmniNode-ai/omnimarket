# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sweep reads the run folder and the context folder of an ended lane before it removes anything (OMN-28854).

The first three cases rebuild recorded ones with invented names: run folders that were linked work trees, holding
uncommitted work, with no tree below the worktree folder. Each test runs real git over real folders.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import shutil
import tarfile
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.lane_closeout.model_lane_closeout_record import (
    ModelLaneCloseoutRecord,
)
from omnimarket.models.lane_closeout.model_lane_closeout_sweep_settings import (
    ModelLaneCloseoutSweepSettings,
)
from omnimarket.nodes.node_lane_closeout_sweep_effect.handlers.handler_lane_closeout_sweep import (
    HandlerLaneCloseoutSweep,
)
from tests.nodes.lane_closeout_support import commit, git
from tests.nodes.node_lane_closeout_sweep_effect.test_golden_chain_lane_closeout_sweep import (
    FILL_LANE,
    NOW,
    Host,
    request,
    settings,
)

pytestmark = pytest.mark.unit

RUN = f"rlane-{FILL_LANE}-abc123"


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }.items():
        monkeypatch.setenv(key, value)


def sweep(tmp_path: Path, cwds: list[str] | None = None, **over: Any) -> Any:
    fields: dict[str, Any] = {}
    if over:
        fields["settings"] = settings(tmp_path).model_copy(update=over)
    return HandlerLaneCloseoutSweep(live_cwds=lambda: cwds or []).handle(
        request(tmp_path, **fields)
    )


def lane(tmp_path: Path, host: Host, name: str = FILL_LANE, run: str = RUN) -> Path:
    """One ended lane with no tree below the worktree folder; returns its run folder."""
    host.lane(name, ctx=run)
    shutil.rmtree(tmp_path / "registry" / "omni_worktrees" / name)
    git(host.canon, "worktree", "prune")
    git(host.canon, "branch", "-q", "-D", f"lane-{name}")
    return host.runs / run


def context_of(folder: Path) -> Path:
    return folder.with_name(f"{folder.name}.ctx")


def as_tree(host: Host, folder: Path, branch: str | None = None) -> Path:
    """Turn the empty run folder into a linked work tree, detached or on a branch."""
    folder.rmdir()
    argv = ["-b", branch] if branch else ["--detach"]
    git(host.canon, "worktree", "add", "-q", *argv, str(folder))
    return folder


def end(tmp_path: Path, folder: Path) -> None:
    """Age the context folder again after files were written into it."""
    context = context_of(folder)
    old = NOW - 7200
    for path in (*context.iterdir(), context):
        os.utime(path, (old, old))


def entry(host: Host, role: str, run: str = RUN) -> dict[str, Any]:
    found = [f for f in host.record(run)["folders"] if f["role"] == role]
    assert found, f"the record names no {role}"
    return found[-1]


def saved(host: Host, role: str, run: str = RUN) -> dict[str, bytes]:
    """The members of the saved copy of one folder, by name."""
    path = Path(entry(host, role, run)["saved_path"])
    assert path.is_file(), "nothing was saved"
    out: dict[str, bytes] = {}
    with tarfile.open(path) as archive:
        for member in archive.getmembers():
            if member.issym():
                out[member.name] = f"-> {member.linkname}".encode()
                continue
            source = archive.extractfile(member)
            assert source is not None
            out[member.name] = source.read()
    return out


def all_saved(tmp_path: Path) -> dict[str, bytes]:
    """Every member of every saved copy on the host."""
    out: dict[str, bytes] = {}
    for path in sorted((tmp_path / "saved").glob("*.tar.gz")):
        with tarfile.open(path) as archive:
            for member in archive.getmembers():
                source = archive.extractfile(member) if member.isfile() else None
                if source is not None:
                    out[f"{path.name}:{member.name}"] = source.read()
    return out


def holds(tmp_path: Path, content: bytes) -> bool:
    return content in all_saved(tmp_path).values()


@pytest.mark.parametrize(
    ("branch", "changed", "untracked"),
    [
        pytest.param(None, ("a.py", "b.py", "c.py", "d.py"), (), id="four-detached"),
        pytest.param(
            "work", ("f.txt",), ("bin/tool", "tmpd/n.json", "txt/body.md"), id="branch"
        ),
        pytest.param(None, ("f.txt", "new.py"), (), id="stopped-at-a-usage-limit"),
    ],
)
def test_run_folder_with_unsaved_work_stays_until_saved_and_read_back(
    tmp_path: Path,
    branch: str | None,
    changed: tuple[str, ...],
    untracked: tuple[str, ...],
) -> None:
    host = Host(tmp_path)
    for name in ("a.py", "b.py", "c.py", "d.py", "new.py"):
        commit(host.canon, name)
    git(host.canon, "push", "-q", "origin", "HEAD:main")
    folder = as_tree(host, lane(tmp_path, host), branch)
    bytes_of = {}
    for index, name in enumerate((*changed, *untracked)):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"work {index}\r\n\x00".encode())
        bytes_of[name] = path.read_bytes()
    got = sweep(tmp_path)
    for name, content in bytes_of.items():
        assert holds(tmp_path, content), f"{name} is gone and was saved nowhere"
    members = saved(host, "run-folder")
    for name, content in bytes_of.items():
        assert members[f"files/{name}"] == content
    found = entry(host, "run-folder")
    assert (found["kind"], found["state"]) == ("linked-tree", "removed")
    assert (found["changed"], found["untracked"]) == (len(changed), len(untracked))
    assert not folder.exists()
    assert got.closed[0].complete is True
    assert host.salvage_branches() == [], "run folder work is never pushed"


def test_run_folder_with_unsaved_work_stays_when_it_cannot_be_saved(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host))
    (folder / "f.txt").write_text("edited\n", encoding="utf-8")
    (tmp_path / "saved").write_text("a file where the folder should be", "utf-8")
    got = sweep(tmp_path)
    assert (folder / "f.txt").read_text(encoding="utf-8") == "edited\n"
    found = entry(host, "run-folder")
    assert (found["word"], found["state"]) == ("keep", "kept")
    assert found["reason"].startswith("save-failed:")
    assert entry(host, "context-folder")["state"] == "kept"
    assert got.closed[0].complete is False


def test_run_folder_with_unsaved_work_stays_on_a_copy_that_differs_by_one_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host))
    (folder / "f.txt").write_text("edited\n", encoding="utf-8")
    real = tarfile.TarFile.add

    def one_byte_off(self: tarfile.TarFile, name: Any, arcname: str, **kw: Any) -> None:
        if arcname != "files/f.txt":
            real(self, name, arcname=arcname, **kw)
            return
        data = b"editeD\n"
        info = tarfile.TarInfo(arcname)
        info.size = len(data)
        self.addfile(info, io.BytesIO(data))

    monkeypatch.setattr(tarfile.TarFile, "add", one_byte_off)
    sweep(tmp_path)
    assert (folder / "f.txt").is_file()
    assert "differs" in entry(host, "run-folder")["reason"]


def test_run_folder_with_unsaved_work_stays_when_the_disk_is_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host))
    (folder / "f.txt").write_text("edited\n", encoding="utf-8")

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(tarfile.TarFile, "add", full)
    sweep(tmp_path)
    assert (folder / "f.txt").is_file()
    assert "No space left" in entry(host, "run-folder")["reason"]
    assert list((tmp_path / "saved").iterdir()) == [], "a half copy stays behind"


def test_clean_tree_is_removed_and_nothing_of_it_is_copied(tmp_path: Path) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host))
    sweep(tmp_path)
    assert not folder.exists()
    found = entry(host, "run-folder")
    assert (found["changed"], found["untracked"], found["unpushed"]) == (0, 0, 0)
    assert (found["word"], found["saved_path"]) == ("remove", "")


@pytest.mark.parametrize("branch", [None, "work"], ids=["detached", "branch"])
def test_run_folder_with_unsaved_work_stays_as_commits_in_the_saved_bundle(
    tmp_path: Path, branch: str | None
) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host), branch)
    commit(folder, "only_here.py")
    head = git(folder, "rev-parse", "HEAD")
    sweep(tmp_path)
    assert not folder.exists()
    assert entry(host, "run-folder")["unpushed"] == 1
    bundle = tmp_path / "out.bundle"
    bundle.write_bytes(saved(host, "run-folder")["commits.bundle"])
    fresh = tmp_path / "restore"
    git(tmp_path, "clone", "-q", str(host.origin), str(fresh))
    git(fresh, "fetch", "-q", str(bundle), "HEAD")
    assert git(fresh, "rev-parse", "FETCH_HEAD") == head
    assert git(fresh, "show", f"{head}:only_here.py") == "work"


def test_run_folder_with_unsaved_work_stays_under_a_broken_git_entry(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host))
    (folder / ".git").write_text("gitdir: /nowhere/at/all\n", encoding="utf-8")
    sweep(tmp_path)
    assert (folder / "f.txt").is_file()
    found = entry(host, "run-folder")
    assert (found["readable"], found["state"]) == (False, "kept")
    assert found["reason"] == "git-unreadable"


def test_run_folder_with_unsaved_work_stays_when_a_file_cannot_be_read(
    tmp_path: Path,
) -> None:
    if os.geteuid() == 0:
        pytest.fail("this test needs a user that file modes bind")
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    locked = folder / "answer.txt"
    locked.write_text("answer\n", encoding="utf-8")
    locked.chmod(0)
    try:
        sweep(tmp_path)
        assert locked.exists()
        found = entry(host, "run-folder")
        assert (found["readable"], found["state"]) == (False, "kept")
        assert found["reason"] == "unreadable:PermissionError"
    finally:
        locked.chmod(0o600)


def test_run_folder_with_unsaved_work_stays_while_a_process_is_inside(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    (folder / "answer.txt").write_text("answer\n", encoding="utf-8")
    got = sweep(tmp_path, cwds=[str(folder)])
    assert folder.exists()
    assert got.skipped_live == (FILL_LANE,)


def test_run_folder_with_unsaved_work_stays_beside_a_nested_repository(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host))
    inner = folder / "scratch"
    inner.mkdir()
    git(inner, "init", "-q")
    (inner / "x.py").write_text("x\n", encoding="utf-8")
    sweep(tmp_path)
    assert (inner / "x.py").is_file()
    assert entry(host, "run-folder")["reason"] == "nested-repository"


def test_empty_tree_list_is_no_permission_for_a_generated_answer(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    (folder / "answer.txt").write_bytes(b"the generated answer\n")
    (tmp_path / "saved").write_text("not a folder", encoding="utf-8")
    sweep(tmp_path)
    assert (folder / "answer.txt").is_file(), "removed with no saved copy"
    assert entry(host, "run-folder")["state"] == "kept"
    (tmp_path / "saved").unlink()
    sweep(tmp_path)
    assert not folder.exists()
    assert saved(host, "run-folder")["files/answer.txt"] == b"the generated answer\n"
    assert saved(host, "context-folder")["files/run.out"] == b"out\n"


def test_empty_tree_list_is_no_permission_for_an_unsent_ledger_row(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    outbox = context_of(folder) / "ledger-outbox.rows"
    outbox.write_text("2026-01-01T00:00:00Z | STATUS | lane=x\n", encoding="utf-8")
    end(tmp_path, folder)
    got = sweep(tmp_path)
    assert outbox.is_file()
    assert entry(host, "context-folder")["reason"] == "unsent-ledger-rows"
    assert got.closed[0].complete is False


def test_empty_tree_list_is_no_permission_without_every_setting(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    tree = host.lane(FILL_LANE)
    folder = host.runs / RUN
    (folder / "answer.txt").write_text("a\n", encoding="utf-8")
    sweep(tmp_path, saved_dir=None, save_max_bytes=None)
    assert tree.exists()
    assert folder.exists()
    assert context_of(folder).exists()
    assert entry(host, "run-folder")["reason"] == (
        "setting-missing:saved_dir,save_max_bytes"
    )


def test_empty_tree_list_is_no_permission_over_the_declared_size(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    (folder / "big.bin").write_bytes(b"x" * 101)
    sweep(tmp_path, save_max_bytes=100)
    assert folder.exists()
    assert entry(host, "run-folder")["reason"] == "over-the-declared-size"
    assert not (tmp_path / "saved").exists()


def test_empty_tree_list_is_no_permission_for_a_saved_folder_inside_the_run_root(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    (folder / "answer.txt").write_text("a\n", encoding="utf-8")
    sweep(tmp_path, saved_dir=str(host.runs / "kept"))
    assert folder.exists()
    assert "inside" in entry(host, "run-folder")["reason"]


def test_throwaway_is_left_out_and_counted_and_a_secret_is_never_copied(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    (folder / ".venv").mkdir()
    (folder / ".venv" / "lib.py").write_text("env\n", encoding="utf-8")
    (folder / ".env").write_text("TOKEN=invented\n", encoding="utf-8")
    (folder / "note.md").write_text("note\n", encoding="utf-8")
    sweep(tmp_path)
    assert not folder.exists()
    found = entry(host, "run-folder")
    assert (found["throwaway_files"], found["secret_files"]) == (1, 1)
    assert set(saved(host, "run-folder")) == {"files/note.md", "manifest.json"}


def test_a_secret_named_file_keeps_its_folder_when_the_settings_say_keep(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    (folder / "key.pem").write_text("invented\n", encoding="utf-8")
    sweep(tmp_path, secret_action="keep")
    assert (folder / "key.pem").is_file()
    assert entry(host, "run-folder")["reason"] == "secret-named-file"


def test_ignored_and_staged_then_edited_content_is_saved(tmp_path: Path) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host))
    exclude = Path(git(folder, "rev-parse", "--git-common-dir")) / "info" / "exclude"
    exclude.write_text("out/\n", encoding="utf-8")
    (folder / "out").mkdir()
    (folder / "out" / "result.json").write_bytes(b"{}\n")
    (folder / "f.txt").write_bytes(b"staged\n")
    git(folder, "add", "f.txt")
    (folder / "f.txt").write_bytes(b"later\n")
    sweep(tmp_path)
    members = saved(host, "run-folder")
    assert members["files/out/result.json"] == b"{}\n"
    assert members["files/f.txt"] == b"later\n"
    assert members["index/f.txt"] == b"staged\n"
    assert entry(host, "run-folder")["unsaved_files"] == 1


def test_leftover_files_below_the_worktree_folder_are_saved_too(tmp_path: Path) -> None:
    host = Host(tmp_path)
    tree = host.lane(FILL_LANE)
    (tree.parent / "notes.txt").write_bytes(b"beside the tree\n")
    sweep(tmp_path)
    assert not tree.parent.exists()
    assert saved(host, "worktree-folder")["files/notes.txt"] == b"beside the tree\n"


def test_record_names_every_folder_removed_or_kept(tmp_path: Path) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    outbox = context_of(folder) / "ledger-outbox.rows"
    outbox.write_text("row\n", encoding="utf-8")
    end(tmp_path, folder)
    (folder / "answer.txt").write_text("a\n", encoding="utf-8")
    sweep(tmp_path)
    removed = entry(host, "run-folder")
    assert (removed["state"], removed["unsaved_files"]) == ("removed", 1)
    path = Path(removed["saved_path"])
    assert removed["saved_digest"] == hashlib.sha256(path.read_bytes()).hexdigest()
    kept = entry(host, "context-folder")
    assert (kept["state"], kept["reason"]) == ("kept", "unsent-ledger-rows")
    assert (kept["kind"], kept["path"]) == ("no-tree", str(context_of(folder)))
    sweep(tmp_path)
    names = [f["saved_path"] for f in host.record(RUN)["folders"]]
    assert str(path) in names, "the second sweep lost the saved copy of the first"


def test_record_names_every_folder_when_the_sweep_is_killed_before_removing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    (folder / "answer.txt").write_text("a\n", encoding="utf-8")

    real = shutil.rmtree

    def killed(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == folder:
            raise SystemExit("killed")
        real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", killed)
        with pytest.raises(SystemExit):
            sweep(tmp_path)
    assert folder.exists()
    planned = entry(host, "run-folder")
    assert planned["state"] == "planned"
    assert Path(planned["saved_path"]).is_file()
    again = sweep(tmp_path)
    assert not folder.exists()
    assert again.closed[0].complete is True
    assert entry(host, "run-folder")["saved_path"] == planned["saved_path"]


def test_record_names_every_folder_that_was_only_partly_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(tmp_path)
    folder = lane(tmp_path, host)
    for name in ("one.txt", "two.txt"):
        (folder / name).write_text(name, encoding="utf-8")

    real = shutil.rmtree

    def half(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == folder:
            (folder / "one.txt").unlink()
            return
        real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", half)
        sweep(tmp_path)
    found = entry(host, "run-folder")
    assert (found["state"], found["reason"]) == ("partly-removed", "partly-removed")
    assert entry(host, "context-folder")["state"] == "kept"


def test_record_names_every_folder_of_two_lanes_with_one_name(tmp_path: Path) -> None:
    host = Host(tmp_path)
    counter = count()
    runs = (RUN, f"rlane-{FILL_LANE}-def456")
    for run in runs:
        folder = lane(tmp_path, host, run=run)
        (folder / "answer.txt").write_text(f"{next(counter)}\n", encoding="utf-8")
    sweep(tmp_path)
    assert [saved(host, "run-folder", run)["files/answer.txt"] for run in runs] == [
        b"0\n",
        b"1\n",
    ]


def test_record_written_before_these_fields_stays_readable() -> None:
    old = {
        "lane": "a",
        "run": "b",
        "host": "c",
        "closed_at": "2026-01-01T00:00:00Z",
        "ended_by": "run.rc",
        "run_dir_removed": True,
        "complete": True,
    }
    record = ModelLaneCloseoutRecord.model_validate_json(json.dumps(old))
    assert record.folders == ()


def test_settings_written_before_these_keys_still_load(tmp_path: Path) -> None:
    fields = settings(tmp_path).model_dump(
        exclude={
            "saved_dir",
            "throwaway_names",
            "secret_names",
            "secret_action",
            "outbox_names",
            "save_max_bytes",
        }
    )
    assert ModelLaneCloseoutSweepSettings.model_validate(fields).saved_dir is None


def test_changed_tracked_secret_named_file_keeps_folder(tmp_path: Path) -> None:
    host = Host(tmp_path)
    commit(host.canon, "key.pem")
    git(host.canon, "push", "-q", "origin", "HEAD:main")
    folder = as_tree(host, lane(tmp_path, host))
    (folder / "key.pem").write_text("edited\n", encoding="utf-8")
    sweep(tmp_path)
    assert folder.exists()
    assert (folder / "key.pem").read_text(encoding="utf-8") == "edited\n"
    assert entry(host, "run-folder")["reason"] == "secret-named-file"


def test_staged_secret_named_file_keeps_folder(tmp_path: Path) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host))
    (folder / "key.pem").write_text("staged\n", encoding="utf-8")
    git(folder, "add", "key.pem")
    sweep(tmp_path)
    assert folder.exists()
    assert (folder / "key.pem").read_text(encoding="utf-8") == "staged\n"
    assert entry(host, "run-folder")["reason"] == "secret-named-file"


def test_untracked_secret_named_file_is_removed_with_folder(tmp_path: Path) -> None:
    host = Host(tmp_path)
    folder = as_tree(host, lane(tmp_path, host))
    (folder / "key.pem").write_text("untracked\n", encoding="utf-8")
    sweep(tmp_path)
    assert not folder.exists()


def test_unpushed_clean_commit_secret_named_file_keeps_folder(tmp_path: Path) -> None:
    host = Host(tmp_path)
    commit(host.canon, "key.pem")
    git(host.canon, "push", "-q", "origin", "HEAD:main")
    folder = as_tree(host, lane(tmp_path, host))
    commit(folder, "notes.txt")
    (folder / "key.pem").write_text("edited\n", encoding="utf-8")
    sweep(tmp_path)
    assert folder.exists()
    assert (folder / "key.pem").read_text(encoding="utf-8") == "edited\n"
    assert entry(host, "run-folder")["reason"] == "secret-named-file"
