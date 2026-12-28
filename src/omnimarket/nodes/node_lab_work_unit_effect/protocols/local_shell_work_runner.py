# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runs one lab work unit on the host this process runs on (OMN-20105).

The sequence is the one ``onex-lab-run`` (OMN-20101) runs over ssh, now run by
the host itself: fetch the exact pushed sha into a bare repository under
``<work_root>/repos``, add a detached worktree of it, run the argv there with
its output written to ``<work_root>/logs/<work_unit_id>.log``, and remove the
worktree. The log stays, so the receipt's ``log_path`` can be read afterwards.

Each unit gets its own temp folder under ``<work_root>/tmp``, removed at its end
however it ends, with pytest told to keep no temp folders (contract ``test_run``).
A test run with a stored file-entry budget is ended once that folder passes it.

A private repository is fetched through ``gh auth git-credential``; a host with
no ``gh`` login can fetch public repositories only, which is why a caller
placing a private-repository unit asks for the ``gh`` tool.

Before it looks for the sha, the bare repository borrows the objects of the
host's canonical clone under ``OMNI_HOME``, when there is one (OMN-28212). It
then takes that clone's tags from its path, because the fetch from GitHub asks
for none and a test may read a release tag (OMN-28415).

Pytest units keep only failed tests' ``tmp_path`` folders by default, unless
the repository sets ``tmp_path_retention_policy`` itself.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import time
import uuid
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path
from typing import Protocol

import yaml
from omnibase_core.enums.enum_delegation_traffic_class import (
    EnumDelegationTrafficClass,
)
from pydantic import BaseModel, ConfigDict

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.models.model_delegated_code_edit import (
    ModelCodeEditResult,
    ModelDelegatedCodeEditRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    MAX_TAIL_CHARS,
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
    split_env_prefix,
)

_EXTRA_PATH = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")
_GIT_TIMEOUT_SECONDS = 600


class _TestRunBudgetSetting(BaseModel):
    model_config = ConfigDict(extra="ignore")
    folder: str
    key: str


class _TestRunConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    pytest_addopts: str
    file_entry_budget_setting: _TestRunBudgetSetting
    budget_poll_seconds: float
    budget_exceeded_reason: str


def load_test_run_config() -> _TestRunConfig:
    contract = files("omnimarket.nodes.node_lab_work_unit_effect") / "contract.yaml"
    data = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return _TestRunConfig.model_validate(data["test_run"])


class ProtocolLabWorkRunner(Protocol):
    def run(
        self,
        request: ModelLabWorkUnitRequest,
        host_name: str,
        *,
        file_entry_budget: int | None = None,
    ) -> ModelLabWorkUnitReceipt: ...


def _env() -> dict[str, str]:
    env = dict(os.environ)
    # A serve process started from a git hook would otherwise carry the hook's
    # repository location into every git call and every unit it runs.
    for name in (
        "PYTHONPATH",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
    ):
        env.pop(name, None)
    extra = [str(Path(p).expanduser()) for p in _EXTRA_PATH]
    # Fallbacks go after the caller's PATH: they help a non-login shell find
    # user-level tools and must never shadow a tool the caller placed first.
    env["PATH"] = os.pathsep.join([env.get("PATH", ""), *extra])
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _tail(path: Path) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - MAX_TAIL_CHARS * 2))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    return text[-MAX_TAIL_CHARS:]


_PYTEST_CONFIG_FILES = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
)


def _apply_pytest_tmp_retention(tree: Path, env: dict[str, str]) -> None:
    for name in _PYTEST_CONFIG_FILES:
        try:
            text = (tree / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "tmp_path_retention_policy" in text:
            return
    existing = env.get("PYTEST_ADDOPTS", "").strip()
    env["PYTEST_ADDOPTS"] = "-o tmp_path_retention_policy=failed" + (
        f" {existing}" if existing else ""
    )


def draft_correlation_id(work_unit_id: str) -> uuid.UUID:
    """The loop's correlation id for one unit: the same on every read of it."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"lab-work-unit:{work_unit_id}")


class LocalShellLabWorkExecutor:
    """Fetch, worktree, run, clean up; all local to this host."""

    def __init__(
        self,
        work_root: Path | None = None,
        url_base: str = service_endpoint_url(
            "github.web_url"
        ),  # tests pass a file:// base
    ) -> None:
        self._root = work_root or Path.home() / "lab-run"
        self._url_base = url_base.rstrip("/")

    def _git(self, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
            env=env,
        )

    def _ensure_origin(self, bare: Path, url: str, env: dict[str, str]) -> str:
        """Give the bare cache the repository's ``origin`` when it has none (OMN-19998).

        ``git init --bare`` plus a fetch by URL leaves no remote, and a worktree
        shares its cache's config, so every lane tree had no ``origin`` and its
        push died with "'origin' does not appear to be a git repository". An
        origin already set is left alone, so an existing cache is repaired and a
        good one is not rewritten; the ssh lab-run path applies the same rule.
        Returns the failure detail, empty on success.
        """
        has = self._git("-C", str(bare), "remote", "get-url", "origin", env=env)
        if has.returncode == 0:
            return ""
        added = self._git("-C", str(bare), "remote", "add", "origin", url, env=env)
        if added.returncode != 0:
            return f"git remote add origin failed: {added.stderr.strip()[:500]}"
        return ""

    @contextlib.contextmanager
    def _cache_setup_lock(self, bare: Path) -> Iterator[None]:
        """Hold one repository's cache while a unit sets it up (OMN-28415).

        Units started together share the cache, and ``git init``, ``remote add``,
        the alternates file and a ref update each fail or tear when two run at
        once. The lock file sits beside the cache, which may not exist yet.
        """
        bare.parent.mkdir(parents=True, exist_ok=True)
        with bare.with_suffix(".lock").open("a", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield

    def _borrow_canonical_objects(
        self, bare: Path, name: str, env: dict[str, str]
    ) -> None:
        """List ``$OMNI_HOME/<name>``'s objects in the bare cache's alternates.

        A shallow clone lacks the parents below its boundary, so it is listed only
        when the cache already holds the history of every boundary commit.
        """
        registry_root = env.get("OMNI_HOME")
        if not registry_root:
            return
        git_dir = Path(registry_root).resolve() / name / ".git"
        objects = git_dir / "objects"
        if not objects.is_dir():
            return
        alternates = bare / "objects" / "info" / "alternates"
        listed = (
            alternates.read_text(encoding="utf-8").splitlines()
            if alternates.exists()
            else []
        )
        if str(objects) in listed:
            return
        shallow = git_dir / "shallow"
        if shallow.exists():
            for boundary in shallow.read_text(encoding="utf-8").split():
                walk = self._git(
                    "-C", str(bare), "rev-list", "--quiet", boundary, env=env
                )
                if walk.returncode != 0:
                    return
        alternates.parent.mkdir(parents=True, exist_ok=True)
        alternates.write_text(
            "".join(f"{line}\n" for line in [*listed, str(objects)]), encoding="utf-8"
        )

    def _borrow_canonical_tags(self, bare: Path, name: str, env: dict[str, str]) -> str:
        """Give the bare cache every tag of ``$OMNI_HOME/<name>`` (OMN-28415).

        The fetch names the clone's path, so GitHub is never asked, and forces
        each ref, so a tag moved in the clone moves in the cache. It runs on
        every unit: the alternates line says nothing about the tags. Returns why
        the tags were not read, empty on success.
        """
        registry_root = env.get("OMNI_HOME")
        if not registry_root:
            return "canonical clone tags not read: OMNI_HOME is not set"
        git_dir = Path(registry_root).resolve() / name / ".git"
        if not git_dir.is_dir():
            return f"canonical clone tags not read: {git_dir} is missing"
        before, failure = self._tag_listing(git_dir, env)
        if failure:
            return failure
        fetch_env = dict(env)
        fetch_env["GIT_NO_LAZY_FETCH"] = "1"
        fetched = self._git(
            "-C",
            str(bare),
            "fetch",
            "--no-tags",
            "--no-write-fetch-head",
            "-q",
            str(git_dir),
            "+refs/tags/*:refs/tags/*",
            env=fetch_env,
        )
        if fetched.returncode != 0:
            return f"canonical clone tags not read: {fetched.stderr.strip()[:500]}"
        after, failure = self._tag_listing(git_dir, env)
        if failure:
            return failure
        bare_tags, failure = self._tag_listing(bare, env)
        if failure:
            return failure
        common = before & after
        missing = common - bare_tags
        if not missing:
            return ""
        examples = sorted(
            line.split(" ", 1)[1].removeprefix("refs/tags/")
            for line in missing
            if " " in line
        )[:3]
        return (
            f"canonical clone tags not read: the copy lacks {len(missing)} "
            f"of {len(common)} tags (e.g. {', '.join(examples)})"
        )

    def _tag_listing(self, path: Path, env: dict[str, str]) -> tuple[set[str], str]:
        """Tag lines ``<objectname> <refname>`` at ``path``, or a failure."""
        listed = self._git(
            "-C",
            str(path),
            "for-each-ref",
            "--format=%(objectname) %(refname)",
            "refs/tags",
            env=env,
        )
        if listed.returncode != 0:
            return set(), (
                f"canonical clone tags not read: {listed.stderr.strip()[:500]}"
            )
        return {line for line in listed.stdout.splitlines() if line.strip()}, ""

    def _staged_diff(
        self,
        tree: Path,
        commit_sha: str,
        cap: int,
        env: dict[str, str],
        seeded: tuple[str, ...] = (),
    ) -> tuple[str, bool]:
        """The worktree's edits against ``commit_sha``, cut to ``cap`` bytes.

        ``seeded`` paths were put there by the runner, not the model: they stay out.
        """
        if not tree.is_dir():
            return "", False
        self._git("-C", str(tree), "add", "-A", env=env)
        if seeded:
            self._git("-C", str(tree), "reset", "-q", "--", *seeded, env=env)
        diff = subprocess.run(
            ["git", "-C", str(tree), "diff", "--cached", "--no-color", commit_sha],
            capture_output=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
            env=env,
        ).stdout
        if len(diff) <= cap:
            return diff.decode("utf-8", errors="replace"), False
        return diff[:cap].decode("utf-8", errors="replace"), True

    @staticmethod
    def _loop_result(state_dir: Path, work_unit_id: str) -> ModelCodeEditResult | None:
        """The loop receipt's ``result``, when the loop wrote one."""
        path = (
            state_dir
            / "runs"
            / str(draft_correlation_id(work_unit_id))
            / "loop_receipt.json"
        )
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return ModelCodeEditResult.model_validate(raw["result"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _draft_argv(
        self, request: ModelLabWorkUnitRequest, tree: Path, state_dir: Path
    ) -> list[str]:
        """The caller's argv plus the loop request file, an outside state root
        and the pinned backend, for a ``code_draft`` unit."""
        draft = request.code_draft
        if draft is None:
            return list(request.argv)
        loop_request = ModelDelegatedCodeEditRequest(
            correlation_id=str(draft_correlation_id(request.work_unit_id)),
            task=draft.task,
            workspace_root=str(tree),
            writable_globs=draft.writable_globs,
            context_paths=draft.context_paths,
            file_list=draft.file_list,
            checks=draft.checks,
            formatter=draft.formatter,
            max_turns=draft.max_turns,
            wall_budget_seconds=draft.wall_budget_seconds,
            **(
                {}
                if draft.max_no_change_finishes is None
                else {"max_no_change_finishes": draft.max_no_change_finishes}
            ),
            caller_lane=draft.caller_lane,
            ticket=draft.ticket,
            traffic_class=(
                draft.traffic_class
                if draft.traffic_class is not None
                else EnumDelegationTrafficClass.UNCLASSIFIED
            ),
            source_surface=draft.source_surface,
            code_interface=draft.code_interface,
        )
        request_file = self._root / "requests" / f"{request.work_unit_id}.json"
        request_file.parent.mkdir(parents=True, exist_ok=True)
        request_file.write_text(
            loop_request.model_dump_json(exclude_none=True), encoding="utf-8"
        )
        state_dir.mkdir(parents=True, exist_ok=True)
        return [
            *request.argv,
            "--request",
            str(request_file),
            "--state-root",
            str(state_dir),
            "--backend-id",
            draft.backend_id,
        ]

    @staticmethod
    def _count_entries(root: Path, budget: int) -> int:
        count = 0
        stack: list[Path] = [root]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        count += 1
                        if count > budget:
                            return count
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(Path(entry.path))
                        except OSError:
                            continue
            except OSError:
                continue
        return count

    @staticmethod
    def _remove_tree(path: Path) -> None:
        """Remove a unit's temp folder, folders a test left read-only included."""

        def open_up(folder: str) -> None:
            if not os.path.islink(folder):
                with contextlib.suppress(OSError):
                    os.chmod(folder, stat.S_IMODE(os.stat(folder).st_mode) | 0o700)

        open_up(str(path))
        for current, folders, _ in os.walk(path):
            for folder in folders:
                open_up(os.path.join(current, folder))
        shutil.rmtree(path, ignore_errors=True)

    def run(
        self,
        request: ModelLabWorkUnitRequest,
        host_name: str,
        *,
        file_entry_budget: int | None = None,
    ) -> ModelLabWorkUnitReceipt:
        env = _env()
        tmp_dir = (
            self._root
            / "tmp"
            / hashlib.sha1(request.work_unit_id.encode()).hexdigest()[:12]
        )
        name = request.repo.rsplit("/", 1)[1]
        bare = self._root / "repos" / f"{name}.git"
        tree = self._root / "runs" / request.work_unit_id
        log = self._root / "logs" / f"{request.work_unit_id}.log"
        state_dir = self._root / "state" / request.work_unit_id
        log.parent.mkdir(parents=True, exist_ok=True)
        tree.parent.mkdir(parents=True, exist_ok=True)
        canonical_tags_failure = ""

        def receipt(
            status: EnumLabWorkUnitStatus,
            *,
            exit_code: int | None = None,
            duration: float = 0.0,
            detail: str = "",
        ) -> ModelLabWorkUnitReceipt:
            diff, truncated, loop_result = "", False, None
            if request.code_draft is not None:
                # Taken now, while the worktree exists: the finally below only
                # removes it, and a killed loop's edits are still in it.
                diff, truncated = self._staged_diff(
                    tree,
                    request.commit_sha,
                    request.code_draft.max_diff_bytes,
                    env,
                    tuple(seed.path for seed in request.code_draft.seed_files),
                )
                loop_result = self._loop_result(state_dir, request.work_unit_id)
            return ModelLabWorkUnitReceipt(
                diff=diff,
                diff_truncated=truncated,
                code_edit_result=loop_result,
                work_unit_id=request.work_unit_id,
                target_host=request.target_host,
                host=host_name,
                repo=request.repo,
                commit_sha=request.commit_sha,
                lane=request.lane,
                kind=request.kind,
                status=status,
                exit_code=exit_code,
                log_path=str(log) if log.exists() else "",
                output_tail=_tail(log),
                duration_seconds=round(duration, 1),
                detail="; ".join(
                    part for part in (detail, canonical_tags_failure) if part
                )[:2000],
            )

        try:
            with self._cache_setup_lock(bare):
                if not bare.is_dir():
                    made = self._git("init", "--bare", "-q", str(bare), env=env)
                    if made.returncode != 0:
                        return receipt(
                            EnumLabWorkUnitStatus.INFRA_ERROR,
                            detail=f"git init --bare failed: {made.stderr.strip()}",
                        )
                origin_failure = self._ensure_origin(
                    bare, f"{self._url_base}/{request.repo}.git", env
                )
                if origin_failure:
                    return receipt(
                        EnumLabWorkUnitStatus.INFRA_ERROR, detail=origin_failure
                    )
                self._borrow_canonical_objects(bare, name, env)
                canonical_tags_failure = self._borrow_canonical_tags(bare, name, env)
            has = self._git(
                "-C",
                str(bare),
                "cat-file",
                "-e",
                f"{request.commit_sha}^{{commit}}",
                env=env,
            )
            if has.returncode != 0:
                fetched = self._git(
                    "-c",
                    "credential.helper=",
                    "-c",
                    "credential.helper=!gh auth git-credential",
                    "-C",
                    str(bare),
                    "fetch",
                    "--no-tags",
                    "-q",
                    f"{self._url_base}/{request.repo}.git",
                    request.commit_sha,
                    env=env,
                )
                if fetched.returncode != 0:
                    return receipt(
                        EnumLabWorkUnitStatus.INFRA_ERROR,
                        detail=(
                            f"fetch of {request.commit_sha[:12]} from {request.repo} failed "
                            f"on {host_name}: {fetched.stderr.strip()[:500]}"
                        ),
                    )
            added = self._git(
                "-C",
                str(bare),
                "worktree",
                "add",
                "--detach",
                "-q",
                str(tree),
                request.commit_sha,
                env=env,
            )
            if added.returncode != 0:
                return receipt(
                    EnumLabWorkUnitStatus.INFRA_ERROR,
                    detail=f"worktree add failed: {added.stderr.strip()[:500]}",
                )
            unit_env, command = split_env_prefix(request.argv)
            if not command:
                return receipt(
                    EnumLabWorkUnitStatus.INFRA_ERROR,
                    detail="env names no command to run after its assignments",
                )
            exe = shutil.which(command[0], path=env["PATH"])
            if exe is None:
                return receipt(
                    EnumLabWorkUnitStatus.INFRA_ERROR,
                    detail=f"{command[0]!r} is not on this host's PATH",
                )
            env.update(unit_env)
            test_run = load_test_run_config()
            tmp_dir.mkdir(parents=True, exist_ok=True)
            # pytest reads its own temp root before TMPDIR.
            env["TMPDIR"] = env["PYTEST_DEBUG_TEMPROOT"] = str(tmp_dir)
            env["PYTEST_ADDOPTS"] = (
                f"{env.get('PYTEST_ADDOPTS', '')} {test_run.pytest_addopts}".strip()
            )
            env.update(
                LAB_WORK_UNIT_ID=request.work_unit_id,
                LAB_WORK_SHA=request.commit_sha,
                LAB_WORK_REPO=request.repo,
                LAB_WORK_LANE=request.lane,
            )
            _apply_pytest_tmp_retention(tree, env)
            if request.code_draft is not None:
                for seed in request.code_draft.seed_files:
                    target = tree / seed.path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(seed.content, encoding="utf-8")
            argv = [
                *command,
                *self._draft_argv(request, tree, state_dir)[len(request.argv) :],
            ]
            started = time.monotonic()
            with log.open("wb") as out:
                process = subprocess.Popen(
                    [exe, *argv[1:]],
                    cwd=tree,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    env=env,
                    start_new_session=True,
                )
                deadline = started + request.timeout_seconds

                def over_budget() -> bool:
                    return (
                        file_entry_budget is not None
                        and self._count_entries(tmp_dir, file_entry_budget)
                        > file_entry_budget
                    )

                code: int | None = None
                ended_over_budget = False
                while code is None and not ended_over_budget:
                    remaining = max(0.0, deadline - time.monotonic())
                    step = (
                        remaining
                        if file_entry_budget is None
                        else min(test_run.budget_poll_seconds, remaining)
                    )
                    try:
                        code = process.wait(timeout=step)
                    except subprocess.TimeoutExpired:
                        ended_over_budget = over_budget()
                        if ended_over_budget or time.monotonic() >= deadline:
                            os.killpg(process.pid, signal.SIGKILL)
                            process.wait()
                            if not ended_over_budget:
                                return receipt(
                                    EnumLabWorkUnitStatus.TIMED_OUT,
                                    duration=time.monotonic() - started,
                                    detail=f"killed after {request.timeout_seconds}s",
                                )
                if ended_over_budget or over_budget():
                    return receipt(
                        EnumLabWorkUnitStatus.INFRA_ERROR,
                        duration=time.monotonic() - started,
                        detail=(
                            f"{test_run.budget_exceeded_reason}: the run's temp folder "
                            f"passed {file_entry_budget} entries; ended"
                        ),
                    )
            return receipt(
                EnumLabWorkUnitStatus.COMPLETED,
                exit_code=code,
                duration=time.monotonic() - started,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return receipt(
                EnumLabWorkUnitStatus.INFRA_ERROR, detail=f"{type(exc).__name__}: {exc}"
            )
        finally:
            if tmp_dir.exists():
                self._remove_tree(tmp_dir)
            if tree.exists():
                self._git(
                    "-C", str(bare), "worktree", "remove", "--force", str(tree), env=env
                )
                shutil.rmtree(tree, ignore_errors=True)
                self._git("-C", str(bare), "worktree", "prune", env=env)


__all__ = ["LocalShellLabWorkExecutor", "ProtocolLabWorkRunner"]
