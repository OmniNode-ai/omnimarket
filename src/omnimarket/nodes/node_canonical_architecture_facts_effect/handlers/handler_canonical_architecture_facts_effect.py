# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one change, or a stretch of commits, from git for the architecture check (OMN-28642)."""

from __future__ import annotations

import logging
import re
import subprocess
from collections.abc import Sequence
from importlib import resources
from pathlib import Path

import yaml

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelArchitectureCommit,
    ModelArchitectureFileChange,
    ModelCanonicalArchitectureCheckRequest,
)
from omnimarket.nodes.node_canonical_architecture_facts_effect.models.model_canonical_architecture_facts import (
    ModelCanonicalArchitectureFactsRequest,
    ModelCanonicalArchitectureFactsResult,
)

NODE_NAME = "node_canonical_architecture_facts_effect"
CONTRACT = resources.files(f"omnimarket.nodes.{NODE_NAME}") / "contract.yaml"
LOG = logging.getLogger(__name__)


def git_bytes(
    root: str, args: Sequence[str], timeout: float, stdin: bytes = b""
) -> bytes:
    """Run git in root and return its standard output as bytes."""
    result = subprocess.run(
        ["git", "-C", root, *args],
        input=stdin,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {args[0]} failed: {stderr}")
    return result.stdout


def parse_name_status(raw: bytes) -> list[tuple[str, str]]:
    """Parse NUL-separated git diff --name-status -z -M output into path pairs."""
    fields = raw.decode("utf-8", errors="replace").split("\x00")
    if fields and fields[-1] == "":
        fields.pop()
    result: list[tuple[str, str]] = []
    index = 0
    while index < len(fields):
        status = fields[index]
        index += 1
        if status.startswith(("R", "C")) and index + 1 < len(fields):
            old_path, new_path = fields[index], fields[index + 1]
            index += 2
            result.append(("" if status.startswith("C") else old_path, new_path))
        elif index < len(fields):
            path = fields[index]
            index += 1
            if status.startswith("D"):
                result.append((path, ""))
            elif status.startswith("A"):
                result.append(("", path))
            else:
                result.append((path, path))
    return result


def parse_blobs(raw: bytes, names: Sequence[str]) -> dict[str, str | None]:
    """Parse git cat-file --batch output for the requested names in order."""
    result: dict[str, str | None] = {}
    pos = 0
    for name in names:
        end = raw.find(b"\n", pos)
        if end == -1:
            result[name] = None
            break
        header = raw[pos:end]
        pos = end + 1
        if header.endswith(b" missing") or header.endswith(b" ambiguous"):
            result[name] = None
            continue
        parts = header.rsplit(b" ", 2)
        if len(parts) != 3:
            result[name] = None
            continue
        try:
            size = int(parts[2])
        except ValueError:
            result[name] = None
            continue
        if size < 0 or pos + size > len(raw):
            result[name] = None
            break
        result[name] = raw[pos : pos + size].decode("utf-8", errors="replace")
        pos += size
        if pos < len(raw) and raw[pos : pos + 1] == b"\n":
            pos += 1
    return result


def contract_path(path: str) -> str:
    """Return the contract path for a node file, or an empty string."""
    parts = path.split("/")
    if len(parts) >= 5 and parts[0] == "src" and parts[2] == "nodes":
        return "/".join(parts[:4]) + "/contract.yaml"
    return ""


def read_changes(
    root: str, merge_base: str, head: str, timeout: float
) -> list[ModelArchitectureFileChange]:
    """Read changed Python files between merge_base and head."""
    if head:
        raw = git_bytes(
            root, ["diff", "--name-status", "-z", "-M", merge_base, head], timeout
        )
    else:
        raw = git_bytes(
            root, ["diff", "--cached", "--name-status", "-z", "-M", merge_base], timeout
        )
    pairs = [
        (old, new)
        for old, new in parse_name_status(raw)
        if old.endswith(".py") or new.endswith(".py")
    ]
    if not pairs:
        return []
    names: list[str] = []
    for old, new in pairs:
        if old:
            names.append(f"{merge_base}:{old}")
        if new:
            names.append(f"{head}:{new}")
            contract = contract_path(new)
            if contract:
                names.append(f"{head}:{contract}")
    unique_names = list(dict.fromkeys(names))
    stdin = "".join(f"{name}\n" for name in unique_names).encode("utf-8")
    blobs = parse_blobs(
        git_bytes(root, ["cat-file", "--batch"], timeout, stdin), unique_names
    )
    changes: list[ModelArchitectureFileChange] = []
    for old, new in pairs:
        contract = contract_path(new) if new else ""
        changes.append(
            ModelArchitectureFileChange(
                path=new or old,
                old_path=old if old and new and old != new else None,
                base_text=blobs.get(f"{merge_base}:{old}") if old else None,
                head_text=blobs.get(f"{head}:{new}") if new else None,
                contract_text=blobs.get(f"{head}:{contract}") if contract else None,
            )
        )
    return changes


def find_merge_base(root: str, base: str, head: str, timeout: float) -> str:
    """Return the commit id to compare with."""
    if head == "":
        try:
            return (
                git_bytes(
                    root, ["rev-parse", "--verify", "--quiet", "MERGE_HEAD"], timeout
                )
                .decode()
                .strip()
            )
        except RuntimeError:
            pass
    return (
        git_bytes(root, ["merge-base", base, head or "HEAD"], timeout).decode().strip()
    )


def read_repair_commits(
    root: str, head: str, since: str, subject_pattern: str, timeout: float
) -> list[ModelArchitectureCommit]:
    """Read repair commits since a date."""
    raw = git_bytes(
        root,
        [
            "log",
            "--first-parent",
            "-m",
            "--no-renames",
            f"--since={since}",
            "--date=format:%G-W%V",
            "--name-only",
            "-z",
            "--format=%x01%cd%x02%s%x02",
            head or "HEAD",
        ],
        timeout,
    )
    text = raw.decode("utf-8", errors="replace")
    commits: list[ModelArchitectureCommit] = []
    for piece in text.split("\x01")[1:]:
        parts = piece.split("\x02", 2)
        if len(parts) != 3:
            continue
        week, subject, rest = parts
        if re.match(subject_pattern, subject) is None:
            continue
        paths = [path.strip() for path in rest.split("\x00")]
        commits.append(
            ModelArchitectureCommit(
                week=week, subject=subject, paths=[path for path in paths if path]
            )
        )
    return commits


def load_settings() -> dict[str, object]:
    """Load settings from the node's contract file."""
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    config = contract.get("config") if isinstance(contract, dict) else None
    if not isinstance(config, dict):
        raise ValueError(
            f"{NODE_NAME}: contract has no config.architecture_facts section"
        )
    architecture_facts = config.get("architecture_facts")
    if not isinstance(architecture_facts, dict):
        raise ValueError(
            f"{NODE_NAME}: contract has no config.architecture_facts section"
        )
    return {str(key): value for key, value in architecture_facts.items()}


class HandlerCanonicalArchitectureFactsEffect:
    """Handle canonical architecture facts effect requests."""

    def handle(
        self, request: ModelCanonicalArchitectureFactsRequest
    ) -> ModelCanonicalArchitectureFactsResult:
        settings = load_settings()
        timeout = float(str(settings["git_timeout_seconds"]))
        pattern = str(settings["repair_subject_pattern"])
        merge_base = ""
        changes: list[ModelArchitectureFileChange] = []
        commits: list[ModelArchitectureCommit] = []
        error = ""
        try:
            if request.since:
                commits = read_repair_commits(
                    request.root, request.head, request.since, pattern, timeout
                )
            else:
                merge_base = find_merge_base(
                    request.root, request.base, request.head, timeout
                )
                changes = read_changes(request.root, merge_base, request.head, timeout)
            target = Path(request.root) / request.output
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                ModelCanonicalArchitectureCheckRequest.model_validate(
                    {
                        "changes": changes,
                        "policy": settings["policy"],
                        "commits": commits,
                    }
                ).model_dump_json(),
                encoding="utf-8",
            )
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            error = f"the facts could not be read: {exc}"
            LOG.error("%s", error)
        return ModelCanonicalArchitectureFactsResult(
            status="failed" if error else "completed",
            output=request.output,
            merge_base=merge_base,
            changes_read=len(changes),
            commits_read=len(commits),
            error_message=error,
        )


__all__ = ["HandlerCanonicalArchitectureFactsEffect"]
