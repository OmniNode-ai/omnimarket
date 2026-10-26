# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import contextlib
import difflib
import fcntl
import importlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from . import heal_job_handler


def _load_arm_green(scripts_dir: Path) -> Any:

    path = scripts_dir.parent.parent / "arm-green" / "scripts" / "arm_green_prs.py"
    spec = importlib.util.spec_from_file_location("landing_arm_green", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


HEAL_PATH_RE = re.compile(r"^contracts/[^/]+\.yaml$")

HEAL_TAKE_DEV_RES = (
    re.compile(r"^drift/occ_bindings/OMN-\d+/occ-self-bind-pr-\d+/command\.yaml$"),
)

HEAL_BASE = "dev"


def heal_takes_dev_copy(path: str) -> bool:
    """Whether a heal conflict in ``path`` resolves by taking dev's copy (OMN-20468): a generated self-bind only."""
    return any(rx.fullmatch(path) for rx in HEAL_TAKE_DEV_RES)


HEAL_SPARSE_PATTERNS = ("/*", "!/drift/")

HEAL_SPARSE_CONFIG = (
    "-c",
    "core.sparseCheckout=true",
    "-c",
    "core.sparseCheckoutCone=false",
)

HEAL_COMMIT_TIMEOUT_S = 180


def union_append_only(base: str, ours: str, theirs: str) -> str | None:
    """The union of two sides that only inserted lines into ``base``, or None when either side changed or
    removed a base line (that conflict is not a union, it needs a person).

    At each base position the base branch's inserted lines come first (they landed first), then the
    window's; a block both sides inserted identically appears once. Every text must end in a newline, so
    no inserted line is glued onto the base line before it."""
    if any(t and not t.endswith("\n") for t in (base, ours, theirs)):
        return None
    b = base.splitlines(keepends=True)

    def inserts(side: str) -> dict[int, list[str]] | None:
        out: dict[int, list[str]] = {}
        lines = side.splitlines(keepends=True)
        for tag, i1, _i2, j1, j2 in difflib.SequenceMatcher(
            a=b, b=lines, autojunk=False
        ).get_opcodes():
            if tag == "equal":
                continue
            if tag != "insert":
                return None
            out.setdefault(i1, []).extend(lines[j1:j2])
        return out

    mine, dev = inserts(ours), inserts(theirs)
    if mine is None or dev is None:
        return None
    merged: list[str] = []
    for i in range(len(b) + 1):
        d, m = dev.get(i, []), mine.get(i, [])
        merged += d + (m if m != d else [])
        if i < len(b):
            merged.append(b[i])
    return "".join(merged)


def must(res: subprocess.CompletedProcess[str], what: str) -> str:
    # the stdout of a git call that has to succeed; any other exit raises, naming the call
    if res.returncode != 0:
        raise RuntimeError(
            f"{what} exited {res.returncode}: {(res.stderr or res.stdout).strip()[-200:]}"
        )
    return res.stdout


def _git_in(clone: Path) -> Callable[..., subprocess.CompletedProcess[str]]:
    # a git call in ``clone`` that never raises on its exit code, with a 120 s timeout
    return lambda *args: subprocess.run(
        ["git", "-C", str(clone), *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=scrub_git_location_env(os.environ),
    )


def heal_window_branch(
    clone: Path,
    workdir: Path,
    head_ref: str,
    head_sha: str,
    base: str = HEAL_BASE,
    *,
    commit_timeout_s: float = 0,
) -> tuple[str, str]:
    """Merge ``base`` into a conflicted batch companion's branch (or a product PR's, OMN-19998), union-resolving its
    contracts, and push it (OMN-17427): the move a lane made by hand on OCC#12224 (ddbf53a136, FRICTION 2026-10-01T22:34:05Z).

    Works in a detached worktree of ``clone`` at the exact head the tick read, so a branch that moved is
    left alone (``head-moved``), and the push is a fast-forward of that head, never a force. ``refused``
    names a conflict this cannot resolve (outside ``contracts/*.yaml`` and the generated self-bind allowlist,
    which takes dev's copy; a missing merge base; or a side that changed a line instead of appending); the
    caller backs that head off (OMN-19998). Any other failure raises, and the caller backs it off the same way. The commit runs the clone's own hooks."""
    # killed past ``commit_timeout_s``: ``HEAL_COMMIT_TIMEOUT_S`` when 0, a detached heal job's own budget (OMN-19998)

    def git(*args: str, cwd: Path = clone) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(cwd), *HEAL_SPARSE_CONFIG, *args],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
            env={**scrub_git_location_env(os.environ), "GIT_MERGE_AUTOEDIT": "no"},
        )

    must(
        git(
            "fetch",
            "--quiet",
            "origin",
            f"+refs/heads/{base}:refs/remotes/origin/{base}",
            f"+refs/heads/{head_ref}:refs/remotes/origin/{head_ref}",
        ),
        "git fetch",
    )
    remote = must(
        git("rev-parse", f"refs/remotes/origin/{head_ref}"), "git rev-parse"
    ).strip()
    if remote != head_sha:
        return (
            "head-moved",
            f"{head_ref} is at {remote[:10]}, not the {head_sha[:10]} this tick read",
        )
    # OMN-19998: the paths that conflict, from git merge-tree with no worktree (omnimarket checks out 13,712 files), so a
    # conflict outside the allowlist is refused before any checkout; none on a clean merge or an answer git could not give
    early = git(
        "merge-tree",
        "--write-tree",
        "--name-only",
        f"refs/remotes/origin/{base}",
        head_sha,
    ).stdout.splitlines()
    early = early[1 : early.index("")] if "" in early else []
    if outside := [
        p for p in early if not HEAL_PATH_RE.match(p) and not heal_takes_dev_copy(p)
    ]:
        return (
            "refused",
            f"conflict outside contracts/*.yaml and the self-bind allowlist ({len(outside)}): "
            + ", ".join(outside),
        )
    workdir.parent.mkdir(parents=True, exist_ok=True)
    remove_leftover_heal_worktrees(clone, workdir)
    must(
        git("worktree", "add", "--no-checkout", "--detach", str(workdir), head_sha),
        "git worktree add",
    )
    try:
        sparse = Path(
            must(
                git("rev-parse", "--git-path", "info/sparse-checkout", cwd=workdir),
                "git rev-parse",
            ).strip()
        )
        sparse = sparse if sparse.is_absolute() else workdir / sparse
        sparse.parent.mkdir(parents=True, exist_ok=True)
        sparse.write_text(
            "".join(f"{p}\n" for p in HEAL_SPARSE_PATTERNS), encoding="utf-8"
        )
        must(
            git("read-tree", "-mu", "HEAD", cwd=workdir), "git read-tree"
        )  # the sparse checkout
        merged = git(
            "merge",
            "--no-ff",
            "--no-commit",
            f"refs/remotes/origin/{base}",
            cwd=workdir,
        )
        unmerged = [
            p
            for p in must(
                git("diff", "--name-only", "--diff-filter=U", cwd=workdir), "git diff"
            ).splitlines()
            if p
        ]
        if merged.returncode != 0 and not unmerged:
            raise RuntimeError(
                f"git merge exited {merged.returncode}: {(merged.stderr or merged.stdout).strip()[-200:]}"
            )
        take_dev = [p for p in unmerged if heal_takes_dev_copy(p)]
        outside = [
            p for p in unmerged if not HEAL_PATH_RE.match(p) and p not in take_dev
        ]
        if outside:  # OMN-20468: every such file is named, so the refusal is actionable from the receipt alone
            return (
                "refused",
                f"conflict outside contracts/*.yaml and the self-bind allowlist ({len(outside)}): "
                + ", ".join(outside),
            )
        for path in take_dev:
            if git("show", f":3:{path}", cwd=workdir).returncode != 0:
                return "refused", f"{path} has no copy on {base} to take"
            # --sparse: drift/ is outside the heal worktree's sparse checkout, and the conflict put it on disk
            must(
                git("checkout", "--theirs", "--", path, cwd=workdir),
                "git checkout --theirs",
            )
            must(git("add", "--sparse", "--", path, cwd=workdir), "git add")
        for path in (p for p in unmerged if p not in take_dev):
            stages = [git("show", f":{n}:{path}", cwd=workdir) for n in (1, 2, 3)]
            if any(st.returncode != 0 for st in stages):
                return "refused", f"{path} has no common base on both sides (add/add)"
            union = union_append_only(
                stages[0].stdout, stages[1].stdout, stages[2].stdout
            )
            if union is None:
                return "refused", f"{path} is not append-only on both sides"
            (workdir / path).write_text(union, encoding="utf-8")
            must(git("add", "--", path, cwd=workdir), "git add")
        files = ", ".join(unmerged) or "no conflicting file"
        committed = _run_in_group(
            [
                "git",
                "-C",
                str(workdir),
                *HEAL_SPARSE_CONFIG,
                "commit",
                "--quiet",
                "-m",
                f"Merge {base} into {head_ref}: union of append-only contract entries ({files}); "
                + (
                    f"{base}'s copy of the generated self-bind ({', '.join(take_dev)}, OMN-20468); "
                    if take_dev
                    else ""
                )
                + "landing-controller OMN-17427",
            ],
            timeout=commit_timeout_s or HEAL_COMMIT_TIMEOUT_S,
            env={**scrub_git_location_env(os.environ), "GIT_MERGE_AUTOEDIT": "no"},
        )
        if committed is None:
            return (
                "refused",
                f"the commit's hooks ran past {commit_timeout_s or HEAL_COMMIT_TIMEOUT_S:g}s; killed, not retried at this head",
            )
        heal_job_handler.raise_commit_failure(
            committed, workdir.with_name(f"{workdir.name}.commit.log")
        )  # OMN-19998
        new = must(git("rev-parse", "HEAD", cwd=workdir), "git rev-parse").strip()
        pushed = git(
            "push", "--quiet", "origin", f"HEAD:refs/heads/{head_ref}", cwd=workdir
        )
        if pushed.returncode != 0:
            if "non-fast-forward" in pushed.stderr or "rejected" in pushed.stderr:
                return (
                    "head-moved",
                    f"{head_ref} moved before the push: {pushed.stderr.strip()[-160:]}",
                )
            raise RuntimeError(
                f"git push exited {pushed.returncode}: {pushed.stderr.strip()[-200:]}"
            )
        return "healed", f"{head_sha[:10]} -> {new[:10]} ({files})"
    finally:
        git("worktree", "remove", "--force", "--force", str(workdir))


def heal_base_head(remote: str) -> str:
    """The head of ``remote``'s heal base branch (dev), by one ``git ls-remote`` (no API call), or "" when it
    cannot be read (OMN-20468). A refused heal is tried again once this moves; "" keeps every refusal."""
    try:
        res = subprocess.run(
            ["git", "ls-remote", remote, f"refs/heads/{HEAL_BASE}"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=scrub_git_location_env(os.environ),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    sha = res.stdout.split()[0] if res.returncode == 0 and res.stdout.split() else ""
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else ""


def heal_base_touches(
    clone: Path, old_base: str, new_base: str, head: str
) -> bool | None:
    """Whether change-control dev's commits ``old_base..new_base`` changed a file the window ``head`` changes
    (its diff from its merge base with ``old_base``), or None when that cannot be read (OMN-19998).

    A merge's conflicts are only in files both sides changed, so when dev's advance touched none of the
    window's files, a heal refused at ``old_base`` meets the same conflicts at ``new_base``, and the retry
    is skipped. ``new_base`` is fetched into ``clone`` only when it is not there yet."""

    git = _git_in(clone)

    try:
        if git("cat-file", "-e", f"{new_base}^{{commit}}").returncode != 0:
            git(
                "fetch",
                "--quiet",
                "origin",
                f"+refs/heads/{HEAL_BASE}:refs/remotes/origin/{HEAL_BASE}",
            )
        mb = git("merge-base", old_base, head)
        dev = git("diff", "--name-only", old_base, new_base)
        if mb.returncode != 0 or dev.returncode != 0:
            return None
        mine = git("diff", "--name-only", mb.stdout.strip(), head)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if mine.returncode != 0:
        return None
    return bool(set(dev.stdout.split()) & set(mine.stdout.split()))


def _run_in_group(
    argv: list[str], *, timeout: float, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str] | None:
    """Run ``argv`` as the leader of a new process group; on timeout kill the whole group (hooks included) and
    return None. ``subprocess.run(timeout=)`` kills only the direct child, which orphans its hook processes."""
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        env=dict(env),
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return None
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def remove_leftover_heal_worktrees(clone: Path, workdir: Path) -> list[str]:
    """Remove the heal worktrees a killed tick left registered beside ``workdir`` (OMN-20438).

    A tick holds the tick lock while it heals, so any registered ``*-heal-*`` worktree of ``clone`` in the heal
    worktree group, or one at ``workdir`` itself, belongs to a tick that is gone (launchd kickstart -k, the 30
    minute watchdog). ``git worktree remove --force --force`` also removes one left locked mid ``worktree add``.
    A fix worker's worktree in the same group (``-L<lease>``) is never touched."""
    listed = subprocess.run(
        ["git", "-C", str(clone), "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=scrub_git_location_env(os.environ),
    )
    group = workdir.parent.resolve()
    removed: list[str] = []
    for line in listed.stdout.splitlines():
        if not line.startswith("worktree "):
            continue
        path = Path(line[len("worktree ") :])
        if path.resolve().parent != group or not (
            path.name == workdir.name or "-heal-" in path.name
        ):
            continue
        res = subprocess.run(
            [
                "git",
                "-C",
                str(clone),
                "worktree",
                "remove",
                "--force",
                "--force",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
            env=scrub_git_location_env(os.environ),
        )
        if res.returncode == 0:
            removed.append(path.name)
    subprocess.run(
        ["git", "-C", str(clone), "worktree", "prune"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=scrub_git_location_env(os.environ),
    )
    return removed


ANNOTATION_CHUNK = 6


def annotation_chunks(shorts: Sequence[str]) -> list[list[str]]:
    ordered = sorted(set(shorts))
    return [
        ordered[i : i + ANNOTATION_CHUNK]
        for i in range(0, len(ordered), ANNOTATION_CHUNK)
    ]


class FileGitHub:
    """A fake GitHub in one JSON file (tests only). ``prs`` are keyed ``repo#n``."""

    def __init__(self, path: Path, scripts_dir: Path | None = None) -> None:
        self.path = path
        self.scripts_dir = scripts_dir
        self._ag: Any = None

    def _disarmed(self, p: dict[str, Any]) -> bool:
        """A world PR's ``arm_events`` (the GraphQL ``armEvents`` nodes), read by the same function the
        live read uses (OMN-20249). A PR with no ``arm_events`` key carries no decision."""
        if "arm_events" not in p:
            return False
        if self._ag is None:
            self._ag = _load_arm_green(
                self.scripts_dir or Path(__file__).resolve().parent
            )
        return bool(self._ag.disarmed_by_hand(p["arm_events"]))

    def _edit(self, fn: Any) -> Any:
        with open(self.path, "r+", encoding="utf-8") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            world = json.load(f)
            out = fn(world)
            f.seek(0)
            f.truncate()
            json.dump(world, f, indent=1, sort_keys=True)
            return out

    def world(self) -> dict[str, Any]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _log(self, world: dict[str, Any], kind: str, short: str, **extra: Any) -> None:
        world.setdefault("log", []).append(
            {"kind": kind, "pr": short, "at": datetime.now(UTC).isoformat(), **extra}
        )

    def quota(self) -> int | None:
        return self.world().get("quota", 5000)

    def base_heads(self, bases: Sequence[str]) -> dict[str, str]:
        world = self.world()
        return {
            key: str(world["base_heads"][key])
            for key in bases
            if key in world.get("base_heads", {})
        }

    def contains_base(
        self, short: str, head: str, tip: str, registry_root: Path
    ) -> bool | None:
        p = self.world().get("prs", {}).get(short) or {}
        return p.get("contains_base") if p.get("head") == head else None

    def live(self, shorts: Sequence[str]) -> dict[str, Any]:
        world = self.world()
        # ``watcher_evicted``: PRs GitHub still serves that the watcher state no longer holds (a merged PR, some time
        # after its merge); the controller's world read never sees them, only a live read that names them (OMN-20864)
        prs = {**(world.get("watcher_evicted") or {}), **world.get("prs", {})}
        out: dict[str, Any] = {}
        for s in shorts:
            p = prs.get(s)
            out[s] = (
                None
                if p is None
                else SimpleNamespace(
                    state=p.get("state", "OPEN"),
                    head=p["head"],
                    draft=p.get("draft", False),
                    mergeable=p.get("mergeable", "MERGEABLE"),
                    merge_state=p.get("merge_state", "CLEAN"),
                    rollup=p.get("rollup", "PENDING"),
                    armed=p.get("armed", False),
                    labels=tuple(p.get("labels", ())),
                    base=p.get("base", "dev"),
                    author=p.get("author", "ops"),
                    author_is_bot=p.get("author_is_bot", False),
                    repo_auto_merge=True,
                    failed_dequeues=p.get("failed_dequeues", 0),
                    queued=p.get("queued", False),
                    queue_rejected=p.get("queue_rejected_head") == p["head"],
                    base_blocked=p.get("base_blocked")
                    if p.get("queue_rejected_head") == p["head"]
                    else None,
                    queue_transient=p.get("queue_transient")
                    if p.get("queue_rejected_head") == p["head"]
                    else None,
                    queue_ejected_at=p.get("queue_ejected_at", "")
                    if p.get("queue_rejected_head") == p["head"]
                    else "",
                    disarmed=self._disarmed(p),
                )
            )
        return out

    # OMN-20750: the world is both the watcher and GitHub, so the watcher-first reads are the plain ones
    def live_watched(self, shorts: Sequence[str]) -> dict[str, Any]:
        return self.live(shorts)

    def base_heads_watched(self, bases: Sequence[str]) -> dict[str, str]:
        return self.base_heads(bases)

    def watch_touched(self, subjects: Iterable[str], ts: str) -> None:
        return None

    def watch_summary(self) -> dict[str, Any] | None:
        return None

    def ref_updates(
        self, short: str, entries: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return list(self.world().get("prs", {}).get(short, {}).get("ref_updates", []))

    def head_now(self, short: str) -> str:
        """GitHub's own head, which a test world sets apart from the watcher's with ``head_now`` (OMN-19998)."""
        p = self.world().get("prs", {}).get(short) or {}
        return str(p.get("head_now") or p.get("head") or "")

    def merge_facts(self, short: str) -> dict[str, str] | None:
        p = self.world().get("prs", {}).get(short)
        if p is None or p.get("state") != "MERGED" or p.get("merge_facts_fail"):
            return None
        return {
            "base": p.get("base", "dev"),
            "merge_sha": p.get("merge_sha", "9" * 40),
            "merged_at": "2026-10-04T14:20:00Z",
        }

    def rerun_runs(self, short: str, head: str) -> list[dict[str, Any]]:
        return [
            r
            for r in self.world().get("prs", {}).get(short, {}).get("rerun_runs", [])
            if r.get("head_sha") == head
        ]

    def merge(self, short: str, head: str) -> tuple[str, str]:
        def fn(w: dict[str, Any]) -> tuple[str, str]:
            p = w["prs"].get(short)
            if p is None:
                p = next(
                    (c for c in w.get("companions", []) if c["short"] == short), None
                )
            if p is None or p.get("state", "OPEN") != "OPEN" or p["head"] != head:
                self._log(w, "merge-refused", short, head=head)
                return "failed", "head moved or not open"
            if p.get("merge_fails"):
                self._log(w, "merge-failed", short, head=head)
                return "failed", p["merge_fails"] if isinstance(
                    p["merge_fails"], str
                ) else "GraphQL: Pull Request is not mergeable (mergePullRequest)"
            # a strict base (``strict_bases``, ``repo:base``) refuses a head that is behind it: GitHub reads the
            # required check on the merge result as expected (OMN-20497)
            key = f"{short.partition('#')[0]}:{p.get('base', 'dev')}"
            moves = w.setdefault("base_moves", {})
            # a merge-queue base (``queue_bases``) builds the entry on its latest tip, so a behind head is enqueued
            if (
                key in w.get("strict_bases", ())
                and key not in w.get("queue_bases", ())
                and p.get("based_on", 0) != moves.get(key, 0)
            ):
                self._log(w, "merge-behind", short, head=head)
                return (
                    "failed",
                    'GraphQL: Required status check "validate-plugin" is expected. (mergePullRequest)',
                )
            if p.get(
                "queue_fails"
            ):  # each removal has its own time, as GitHub's timeline gives it
                p["queue_rejected_head"], p["queue_ejected_at"] = (
                    head,
                    datetime.now(UTC).isoformat(),
                )
                self._log(w, "merge-dequeued", short, head=head)
                return "dequeued", "failed_checks"
            if p.get(
                "merge_enqueues"
            ):  # a merge-queue base takes the PR into its queue and merges it later
                p["queued"] = True
                self._log(w, "merge-enqueued", short, head=head)
                return "enqueued", "squash merge enqueued (merge queue), not yet merged"
            p["state"] = "MERGED"
            moves[key] = moves.get(key, 0) + 1
            self._log(w, "merge", short, head=head)
            return "merged", ""

        return self._edit(fn)

    def jump_queue(self, short: str, head: str) -> tuple[str, str]:
        return self._edit(
            lambda w: (
                self._log(w, "jump_queue", short, head=head),
                ("jumped", "position=1"),
            )[1]
        )

    def dequeue(self, short: str, head: str) -> tuple[str, str]:
        def fn(w: dict[str, Any]) -> tuple[str, str]:
            p = w["prs"].get(short)
            if p is not None:
                p["queued"] = False
            self._log(w, "dequeue", short, head=head)
            return "dequeued", f"head {head[:10]}"

        return self._edit(fn)

    def rerun(self, short: str, head: str) -> tuple[str, str]:
        return self._edit(
            lambda w: (self._log(w, "rerun", short, head=head), ("rerun", ""))[1]
        )

    def rerun_failed(self, short: str, head: str) -> tuple[str, str]:
        return self._edit(
            lambda w: (self._log(w, "rerun_failed", short, head=head), ("rerun", ""))[1]
        )

    def workflow_runs(
        self, repo_full: str, workflow: str, branch: str
    ) -> list[dict[str, Any]] | None:
        def fn(w: dict[str, Any]) -> list[dict[str, Any]] | None:
            self._log(w, "workflow_runs", repo_full, workflow=workflow, branch=branch)
            if w.get("workflow_runs_fail"):
                return None
            return list(w.get("workflow_runs", {}).get(f"{repo_full}/{workflow}", []))

        return self._edit(fn)

    def job_log_tail(self, short: str, job_id: str) -> str | None:
        logs = self.world().get("job_logs") or {}
        return None if str(job_id) not in logs else str(logs[str(job_id)])

    def rerun_job(self, short: str, head: str, job_id: str) -> tuple[str, str]:
        return self._edit(
            lambda w: (
                self._log(w, "rerun_job", short, head=head, job=job_id),
                ("rerun", f"job {job_id}:ok"),
            )[1]
        )

    def rerun_failed_run(self, short: str, head: str, run_id: str) -> tuple[str, str]:
        return self._edit(
            lambda w: (
                self._log(w, "rerun_failed_run", short, head=head, run=run_id),
                ("rerun", f"{run_id}:ok"),
            )[1]
        )

    def retarget(self, short: str, base: str) -> tuple[str, str]:
        def fn(w: dict[str, Any]) -> tuple[str, str]:
            p = w["prs"].get(short)
            if p is None:
                return "failed", "no such PR"
            p["base"] = base
            self._log(w, "retarget", short, base=base)
            return "retargeted", ""

        return self._edit(fn)

    def comment(self, short: str, body: str) -> tuple[str, str]:
        return self._edit(
            lambda w: (self._log(w, "comment", short, body=body), ("commented", ""))[1]
        )

    def required_contexts(self, repo: str, base: str) -> list[str] | None:
        """The world's ``required_contexts`` (``repo:base``: names); a base it does not name has none."""

        def fn(w: dict[str, Any]) -> list[str] | None:
            self._log(w, "required_read", f"{repo}:{base}")
            if w.get("required_read_fails"):
                return None
            return list((w.get("required_contexts") or {}).get(f"{repo}:{base}") or [])

        return self._edit(fn)

    def update_branch(
        self,
        short: str,
        head: str,
        head_ref: str = "",
        registry_root: Path | None = None,
    ) -> tuple[str, str]:
        def fn(w: dict[str, Any]) -> tuple[str, str]:
            p = w["prs"].get(short)
            detail = ""
            if p is not None:  # the PR is now current with its base (``base_moves``)
                p["based_on"] = w.get("base_moves", {}).get(
                    f"{short.partition('#')[0]}:{p.get('base', 'dev')}", 0
                )
                # what the update leaves on the PR (its new head, CI and merge state; OMN-20502), and what the
                # update reports (the controller's own update names the head it pushed)
                p.update(p.pop("after_update", None) or {})
                detail = str(p.pop("update_detail", "") or "")
            self._log(w, "update_branch", short, head=head)
            return "updated", detail

        return self._edit(fn)

    def merge_queue_base(self, repo: str, base: str) -> bool:
        """The world's ``queue_bases`` (``repo:base``)."""
        return f"{repo}:{base}" in self.world().get("queue_bases", ())

    def strict_base(self, repo: str, base: str) -> bool | None:
        """The world's ``strict_bases`` (``repo:base``); ``strict_read_fails`` makes the read fail (None)."""

        def fn(w: dict[str, Any]) -> bool | None:
            self._log(w, "strict_read", f"{repo}:{base}")
            if w.get("strict_read_fails"):
                return None
            return f"{repo}:{base}" in w.get("strict_bases", ())

        return self._edit(fn)

    def diff_facts(self, short: str) -> dict[str, Any] | None:
        p = self.world().get("prs", {}).get(short)
        if p is None:
            return None
        # an unmarked world PR carries a diff, so no test closes one by accident
        return {
            "state": p.get("state", "OPEN"),
            "head": p["head"],
            "additions": p.get("additions", 1),
            "deletions": p.get("deletions", 0),
            "changed_files": p.get("changed_files", 1),
        }

    def change_on_base(
        self, short: str, head: str, base: str, registry_root: Path
    ) -> bool | None:
        """The world PR's ``on_base`` (whether its change is already on its base); unmarked reads None."""
        p = self.world().get("prs", {}).get(short) or {}
        return p.get("on_base") if p.get("head") == head else None

    def claim_close(self, short: str, registry_root: Path) -> tuple[bool, str]:
        def fn(w: dict[str, Any]) -> tuple[bool, str]:
            if short in w.get("claim_refused", []):
                self._log(w, "claim-refused", short)
                return False, "held by another lane"
            self._log(w, "claim", short, action="close")
            return True, ""

        return self._edit(fn)

    def autobind_check_runs(self, short: str, head: str) -> dict[str, Any] | None:
        """A recorded check-runs listing from the world's ``autobind_outcomes`` (keyed ``<short>@<head>``)."""
        world = self.world()
        self._edit(lambda w: self._log(w, "autobind_read", short, head=head))
        return (world.get("autobind_outcomes") or {}).get(f"{short}@{head}")

    def annotations(
        self, heads: Mapping[str, str], budget: int
    ) -> tuple[dict[str, dict[str, str] | None], int]:
        """The world PR's ``annotations`` (``{check: first failure annotation}``), one logged read per chunk."""
        prs = self.world().get("prs", {})
        out: dict[str, dict[str, str] | None] = dict.fromkeys(heads)
        used = 0
        for chunk in annotation_chunks(list(heads)):
            if used >= budget:
                break
            used += 1
            self._edit(lambda w, c=chunk: self._log(w, "annotations_read", ",".join(c)))
            for short in chunk:
                p = prs.get(short) or {}
                if p.get("head") == heads[short] and isinstance(
                    p.get("annotations"), dict
                ):
                    out[short] = {
                        str(k): str(v) for k, v in sorted(p["annotations"].items())
                    }
        return out, used

    def dispatch_autobind(self, short: str, workflow: str) -> tuple[str, str]:
        def fn(w: dict[str, Any]) -> tuple[str, str]:
            self._log(w, "autobind_dispatch", short, workflow=workflow)
            return "dispatched", f"{workflow} pr_number={short.partition('#')[2]}"

        return self._edit(fn)

    def heal_window(
        self,
        short: str,
        head_ref: str,
        head: str,
        registry_root: Path,
        base: str = HEAL_BASE,
    ) -> tuple[str, str]:
        """The live heal, run against a clone of the world's ``occ_origin`` git repository (a product PR's: its
        ``origins[<repo>]``); a healed head becomes the world PR's head and it reads mergeable."""
        origin = (self.world().get("origins") or {}).get(
            short.partition("#")[0]
        ) or self.world().get("occ_origin")
        if not origin:
            return "refused", "the world names no occ_origin"
        work = self.path.parent / f"heal-{short.replace('#', '-')}-{head[:8]}"
        shutil.rmtree(
            work, ignore_errors=True
        )  # a head tried again after dev moved (OMN-20468) heals afresh
        subprocess.run(
            ["git", "clone", "--quiet", str(origin), str(work / "clone")],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
            env=scrub_git_location_env(os.environ),
        )
        res = heal_window_branch(work / "clone", work / "wt", head_ref, head, base)

        def fn(w: dict[str, Any]) -> tuple[str, str]:
            self._log(w, "heal_window", short, head=head, outcome=res[0])
            if res[0] == "healed":
                new = subprocess.run(
                    ["git", "-C", str(origin), "rev-parse", f"refs/heads/{head_ref}"],
                    capture_output=True,
                    text=True,
                    check=True,
                    env=scrub_git_location_env(os.environ),
                ).stdout.strip()
                w["prs"][short].update(
                    head=new, mergeable="MERGEABLE", merge_state="CLEAN"
                )
            return res

        return self._edit(fn)

    def heal_base_touches(
        self, registry_root: Path, old_base: str, new_base: str, head: str
    ) -> bool | None:
        """Whether dev's advance changed a file the window changes, read in the world's ``occ_origin``."""
        origin = self.world().get("occ_origin")
        return (
            heal_base_touches(Path(str(origin)), old_base, new_base, head)
            if origin
            else None
        )

    def heal_base(self, registry_root: Path) -> str:
        """dev's head in the world's ``occ_origin`` git repository, or "" when it names none or cannot be read."""
        origin = self.world().get("occ_origin")
        return heal_base_head(str(origin)) if origin else ""

    def close(self, short: str, comment: str) -> tuple[str, str]:
        def fn(w: dict[str, Any]) -> tuple[str, str]:
            for c in w.get("companions", []):
                if c["short"] == short:
                    c["state"] = "CLOSED"
            if short in w.get("prs", {}):
                w["prs"][short]["state"] = "CLOSED"
            self._log(w, "close", short)
            return "closed", ""

        return self._edit(fn)


def make(source, scripts_dir):
    if source.startswith("file:"):
        return FileGitHub(Path(source[5:]), scripts_dir)
    raise RuntimeError("historical fixture permits recorded file reads only")


def _load_arm_green(scripts_dir):
    from . import arm_green_prs

    return arm_green_prs
