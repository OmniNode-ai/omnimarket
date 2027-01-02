# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read job-bound proofs. Only the separate trusted harness calls check_reference."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections import Counter
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.model_delegated_code_edit import ModelDelegatedCodeEditRequest
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    writable,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_reference_proof import (
    ModelReferenceBinding,
    ModelReferenceProof,
)


def _digest(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def proof_id(record: ModelReferenceProof) -> str:
    """The address binds every field except the address itself."""
    return _digest(record.model_dump(mode="json", exclude={"reference_id"}))


def _git(root: Path, *args: str, timeout_s: int, index: Path | None = None) -> str:
    env = scrub_git_location_env()
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    return subprocess.run(
        ["git", "-C", str(root), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=timeout_s,
    ).stdout.strip()


def current_binding(request: ModelDelegatedCodeEditRequest) -> ModelReferenceBinding:
    """Snapshot tracked and new files without altering the operator's index."""
    git = partial(
        _git, timeout_s=max(check.timeout_seconds for check in request.checks)
    )
    root = Path(request.workspace_root).resolve(strict=True)
    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("workspace is not the repository root")
    base = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    with TemporaryDirectory() as directory:
        index = Path(directory) / "index"
        git(root, "read-tree", base, index=index)
        git(root, "add", "--all", index=index)
        frame = git(root, "write-tree", index=index)
    job = request.model_dump(
        mode="json",
        exclude={
            "reference_id",
            "workspace_root",
            "correlation_id",
            "file_list",
            "writable_globs",
        },
    )
    return ModelReferenceBinding(
        base=base,
        frame=frame,
        question=_digest(job),
        writable=_digest([request.writable_globs, request.file_list]),
    )


def read_reference(
    request: ModelDelegatedCodeEditRequest, *, state_root: Path
) -> tuple[ModelReferenceBinding | None, ModelReferenceProof | None]:
    """Read only an immutable proof from the operator's separate checker store."""
    key = request.reference_id
    if key is None:
        return None, None
    root = state_root.resolve(strict=True)
    directory = root / "reference-checks"
    path = directory / f"{key}.json"
    workspace = Path(request.workspace_root).resolve(strict=True)
    if (
        path.resolve(strict=True) != path
        or path.parent != directory
        or path.is_relative_to(workspace)
        or not path.is_file()
        or path.stat().st_size > 4096
    ):
        return None, None
    proof = ModelReferenceProof.model_validate_json(path.read_bytes())
    if proof_id(proof) != key:
        return None, None
    try:
        return current_binding(request), proof
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, proof


class HandlerReferenceEvidence:
    """Read existing proof only, using a store bound by the composition root."""

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    @staticmethod
    def handle(
        request: ModelDelegatedCodeEditRequest, *, state_root: Path
    ) -> tuple[ModelReferenceBinding | None, ModelReferenceProof | None]:
        return read_reference(request, state_root=state_root)


_HEADER = re.compile(r"^.+?\.{3,}(?:\(no files to check\))?(Passed|Failed|Skipped)\s*$")
_SUMMARY = re.compile(r"^RC (-?\d+) passed (\d+) skipped (\d+) failed (\d+)$")


def gate_counts(output: str, rc: int) -> tuple[int, int, int]:
    """Count complete hook headers, or one concordant machine summary."""
    lines = output.splitlines()
    counts = Counter(m[1] for line in lines if (m := _HEADER.fullmatch(line)))
    observed = counts["Passed"], counts["Skipped"], counts["Failed"]
    summaries = [m for line in lines if (m := _SUMMARY.fullmatch(line))]
    if len(summaries) == 1:
        code, passed, skipped, failed = map(int, summaries[0].groups())
        declared = passed, skipped, failed
        if code == rc and (not counts or observed == declared):
            return declared
    elif not summaries and counts:
        return observed
    raise ValueError("missing or conflicting gate counts")


def _entries(root: Path, tree: str, timeout_s: int) -> dict[str, str]:
    raw = _git(root, "ls-tree", "-r", "-z", tree, timeout_s=timeout_s)
    return {
        path: entry
        for row in raw.split("\0")
        if row
        for entry, path in [row.split("\t", 1)]
    }


def _check(root: Path, timeout_s: int) -> tuple[int, int, int, int]:
    env = scrub_git_location_env()
    env.pop("SKIP", None)
    env.pop("VIRTUAL_ENV", None)
    result = subprocess.run(
        ["pre-commit", "run", "--all-files", "--color", "never"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_s,
    )
    return result.returncode, *gate_counts(result.stdout, result.returncode)


def check_reference(
    request: ModelDelegatedCodeEditRequest,
    *,
    answer: Path,
    base_ref: str,
    state_root: Path,
    gate_timeout_s: int | None = None,
) -> ModelReferenceProof:
    """Run the commit checks in a separately staged copy. Its output stays here."""
    timeout_s = max(check.timeout_seconds for check in request.checks)
    git = partial(_git, timeout_s=timeout_s)
    if gate_timeout_s is not None and gate_timeout_s <= 0:
        raise ValueError("gate budget must be positive")
    work = Path(request.workspace_root).resolve(strict=True)
    answer = answer.resolve(strict=True)
    state = state_root.resolve(strict=True)
    if (
        work.is_relative_to(answer)
        or answer.is_relative_to(work)
        or state.is_relative_to(work)
        or state.is_relative_to(answer)
    ):
        raise ValueError("reference, workspace and proof location must be separate")
    if not base_ref.startswith(("refs/heads/", "refs/remotes/")):
        raise ValueError("a base branch is required")
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    if Path(git(work, *common)).samefile(git(answer, *common)):
        raise ValueError("reference cannot share the generation object store")
    git(answer, "check-ref-format", base_ref)
    if git(answer, "show-ref", "--verify", "--hash", base_ref) != git(
        work, "rev-parse", "HEAD"
    ):
        raise ValueError("base branch does not match the generation revision")
    job = current_binding(request)
    right = request.model_copy(update={"workspace_root": str(answer)})
    other = current_binding(right)
    if (
        other.base != job.base
        or git(answer, "rev-parse", "--verify", f"{base_ref}^{{commit}}") != job.base
    ):
        raise ValueError("base mismatch")
    if git(answer, "write-tree") != other.frame:
        raise ValueError("reference must be fully staged")
    before, after = (
        _entries(work, job.frame, timeout_s),
        _entries(answer, other.frame, timeout_s),
    )
    paths = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    if not paths or any(
        not writable(request, p) or (request.file_list and p not in request.file_list)
        for p in paths
    ):
        raise ValueError("invalid reference scope")
    rc, passed, skipped, failed = _check(
        answer, gate_timeout_s if gate_timeout_s is not None else timeout_s
    )
    if current_binding(right) != other or git(answer, "write-tree") != other.frame:
        raise ValueError("commit checks changed the reference")
    proof = ModelReferenceProof(
        reference_id="0" * 64,
        binding=job,
        tree=other.frame,
        changed=len(paths),
        outside=0,
        rc=rc,
        passed=passed,
        skipped=skipped,
        failed=failed,
    )
    proof = proof.model_copy(update={"reference_id": proof_id(proof)})
    directory = state / "reference-checks"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("invalid proof location")
    target = directory / f"{proof.reference_id}.json"
    try:
        with target.open("x", encoding="utf-8") as output:
            output.write(proof.model_dump_json())
    except FileExistsError:
        if (
            target.is_symlink()
            or target.read_bytes() != proof.model_dump_json().encode()
        ):
            raise ValueError("conflicting proof") from None
    return proof
