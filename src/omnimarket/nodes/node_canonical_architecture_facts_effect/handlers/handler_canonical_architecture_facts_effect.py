# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one change, or a stretch of commits, from git for the architecture check (OMN-28642)."""

from __future__ import annotations

import ast
import logging
import posixpath
import re
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import yaml

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelArchitectureCommit,
    ModelArchitectureFileChange,
    ModelCanonicalArchitectureCheckRequest,
    ModelSharedHandlerRevision,
    ModelSharedHandlers,
)
from omnimarket.nodes.node_canonical_architecture_facts_effect.models.model_canonical_architecture_facts import (
    ModelCanonicalArchitectureFactsRequest,
    ModelCanonicalArchitectureFactsResult,
)

NODE_NAME = "node_canonical_architecture_facts_effect"
CONTRACT = resources.files(f"omnimarket.nodes.{NODE_NAME}") / "contract.yaml"
CONTRACT_IN_GIT = f"src/omnimarket/nodes/{NODE_NAME}/contract.yaml"
LOG = logging.getLogger(__name__)
SHARED_HANDLER = re.compile(r"src/([^/]+)/handlers/handler_[^/]+\.py")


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


def git_name(raw: bytes, kind: str) -> str:
    """Reject ambiguous names before indexing them or sending line-based requests."""
    if b"\n" in raw or b"\r" in raw or b"\0" in raw:
        raise RuntimeError(f"invalid {kind}: line break or NUL in {raw!r}")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"invalid UTF-8 in {kind}: {raw!r}") from exc


def parse_raw_diff(raw: bytes) -> list[tuple[str, str, str, str]]:
    """Parse NUL-separated `git diff --raw -z -M` output into path and mode tuples."""
    fields = raw.split(b"\0")
    results: list[tuple[str, str, str, str]] = []
    index = 0
    while index < len(fields):
        header = fields[index]
        if not header:
            index += 1
            continue
        parts = header.decode("ascii").split()
        if len(parts) < 3:
            index += 1
            continue
        old_mode = parts[0].removeprefix(":")
        new_mode = parts[1]
        status = parts[-1]
        if status.startswith(("R", "C")) and index + 2 < len(fields):
            old_path = git_name(fields[index + 1], "old path")
            new_path = git_name(fields[index + 2], "new path")
            results.append(
                (
                    "" if status.startswith("C") else old_path,
                    new_path,
                    old_mode,
                    new_mode,
                )
            )
            index += 3
        elif index + 1 < len(fields):
            path = git_name(fields[index + 1], "changed path")
            if status.startswith("D"):
                results.append((path, "", old_mode, new_mode))
            elif status.startswith("A"):
                results.append(("", path, old_mode, new_mode))
            else:
                results.append((path, path, old_mode, new_mode))
            index += 2
        else:
            index += 1
    return results


def parse_blobs(raw: bytes, names: Sequence[str]) -> dict[str, bytes | None]:
    """Parse git cat-file --batch output for the requested names in order."""
    result: dict[str, bytes | None] = {}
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
        result[name] = raw[pos : pos + size]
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


def may_hold_code(path: str) -> bool:
    """Return True when path may hold code read by the architecture check."""
    name = path.rsplit("/", 1)[-1]
    if not name:
        return False
    return "." not in name or name.endswith(
        (".py", ".pyw", ".sh", ".bash", ".yaml", ".yml")
    )


def link_target(path: str, target: str) -> str:
    """Return the repository path a symbolic link points to, or '' if it escapes."""
    result = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
    if result == ".." or result.startswith("../") or result.startswith("/"):
        return ""
    return result


def read_blobs(
    root: str, names: Sequence[str], timeout: float
) -> dict[str, bytes | None]:
    """Read raw blobs, with exactly one object name per batch line."""
    for name in names:
        try:
            git_name(name.encode("utf-8"), "object name")
        except UnicodeEncodeError as exc:
            raise RuntimeError(f"invalid UTF-8 in object name: {name!r}") from exc
    unique = list(dict.fromkeys(names))
    if not unique:
        return {}
    stdin = "".join(f"{name}\n" for name in unique).encode("utf-8")
    return parse_blobs(git_bytes(root, ["cat-file", "--batch"], timeout, stdin), unique)


def read_texts(
    root: str, names: Sequence[str], timeout: float
) -> dict[str, str | None]:
    """Keep the existing decoding policy for ordinary source files."""
    return {
        name: blob.decode("utf-8", errors="replace") if blob is not None else None
        for name, blob in read_blobs(root, names, timeout).items()
    }


def read_side(
    root: str, revision: str, files: Sequence[tuple[str, str]], timeout: float
) -> dict[str, str | None]:
    """Read file texts at a revision, resolving symbolic links."""
    blobs = read_blobs(
        root, [f"{revision}:{path}" for path, _ in files if path], timeout
    )
    result: dict[str, str | None] = {}
    links: list[tuple[str, str]] = []
    for path, mode in files:
        if not path:
            continue
        blob = blobs.get(f"{revision}:{path}")
        if mode == "120000" and blob is not None:
            target = git_name(blob, f"link target of {path}")
            links.append((path, link_target(path, target)))
        else:
            result[path] = (
                blob.decode("utf-8", errors="replace") if blob is not None else None
            )
    if links:
        targets = [target for _, target in links if target]
        target_texts = read_texts(
            root, [f"{revision}:{target}" for target in targets], timeout
        )
        for path, target in links:
            if not target:
                result[path] = ""
            else:
                text = target_texts.get(f"{revision}:{target}")
                result[path] = text if text is not None else ""
    return result


def shared_revision(
    root: str, revision: str, files: Sequence[tuple[str, str]], timeout: float
) -> ModelSharedHandlerRevision:
    """Read the regular node contracts for just the packages on this side."""
    packages: set[str] = set()
    regular: list[str] = []
    for path, mode in files:
        match = SHARED_HANDLER.fullmatch(path)
        if match:
            packages.add(match[1])
            if mode in ("100644", "100755"):
                regular.append(path)
    objects: dict[str, str] = {}
    if packages:
        folders = [f"src/{package}/nodes/" for package in sorted(packages)]
        listing = (
            ["ls-tree", "-r", "-z", revision]
            if revision
            else ["ls-files", "--stage", "-z"]
        )
        raw = git_bytes(
            root, ["--literal-pathspecs", *listing, "--", *folders], timeout
        )
        for row in raw.split(b"\0"):
            if not row:
                continue
            meta, _, raw_path = row.partition(b"\t")
            if not re.fullmatch(rb"src/[^/]+/nodes/[^/]+/contract\.yaml", raw_path):
                continue
            path = git_name(raw_path, "contract path")
            # ls-tree emits mode/type/oid, ls-files emits mode/oid/stage.
            file_mode, second, third = meta.split()
            if file_mode not in (b"100644", b"100755"):
                continue
            if not revision and third != b"0":
                continue
            objects[path] = (third if revision else second).decode("ascii")
    blobs = read_blobs(root, list(objects.values()), timeout)
    contracts: dict[str, str | None] = {}
    for path, oid in objects.items():
        data = blobs.get(oid)
        try:
            contracts[path] = data.decode("utf-8") if data is not None else None
        except UnicodeDecodeError:
            contracts[path] = None
    return ModelSharedHandlerRevision(contracts=contracts, regular=sorted(regular))


def read_changes(
    root: str, merge_base: str, head: str, timeout: float
) -> tuple[list[ModelArchitectureFileChange], ModelSharedHandlers | None]:
    """Read the change and its optional shared handler evidence."""
    if head:
        raw = git_bytes(
            root,
            ["diff", "--raw", "--no-abbrev", "-z", "-M", merge_base, head],
            timeout,
        )
    else:
        raw = git_bytes(
            root,
            ["diff", "--cached", "--raw", "--no-abbrev", "-z", "-M", merge_base],
            timeout,
        )
    rows = [
        (old, new, old_mode, new_mode)
        for old, new, old_mode, new_mode in parse_raw_diff(raw)
        if may_hold_code(old) or may_hold_code(new)
    ]
    base_files = [(old, old_mode) for old, _, old_mode, _ in rows] + [
        (contract_path(old), "100644") for old, _, _, _ in rows
    ]
    head_files = [(new, new_mode) for _, new, _, new_mode in rows] + [
        (contract_path(new), "100644") for _, new, _, _ in rows
    ]
    inventory = None
    if any(
        SHARED_HANDLER.fullmatch(path) for old, new, _, _ in rows for path in (old, new)
    ):
        inventory = ModelSharedHandlers(
            base=shared_revision(
                root,
                merge_base,
                [(old or new, mode) for old, new, mode, _ in rows],
                timeout,
            ),
            head=shared_revision(
                root, head, [(new or old, mode) for old, new, _, mode in rows], timeout
            ),
        )
    before = read_side(root, merge_base, base_files, timeout)
    after = read_side(root, head, head_files, timeout)
    changes = [
        ModelArchitectureFileChange(
            path=new or old,
            old_path=old if old and new and old != new else None,
            base_text=before.get(old) if old else None,
            head_text=after.get(new) if new else None,
            base_contract_text=before.get(contract_path(old)),
            contract_text=after.get(contract_path(new)),
        )
        for old, new, _, _ in rows
    ]
    return changes, inventory


def base_modules(module: str, text: str) -> list[str]:
    """Return sorted unique dotted module names imported as class bases."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                current: ast.expr = (
                    base.value if isinstance(base, ast.Subscript) else base
                )
                while isinstance(current, ast.Attribute):
                    current = current.value
                if isinstance(current, ast.Name):
                    used.add(current.id)
    kept: set[str] = set()
    is_package = module.endswith(".__init__")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level == 0:
                source = node.module or ""
            else:
                source = ".".join(
                    module.split(".")[: -node.level]
                    + ([node.module] if node.module else [])
                )
            if not source:
                continue
            if is_package or any(
                (alias.asname or alias.name) in used for alias in node.names
            ):
                kept.add(source)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound in used:
                    kept.add(alias.name)
    return sorted(kept)


def read_modules(
    root: str, revision: str, start: Sequence[tuple[str, str]], timeout: float
) -> dict[str, str]:
    """Read transitive base modules for the given starting modules."""
    found: dict[str, str] = {}
    seen: set[str] = set()
    frontier: list[tuple[str, str]] = list(start)
    for _ in range(5):
        if not frontier:
            break
        wanted_set: set[str] = set()
        for name, text in frontier:
            for base in base_modules(name, text):
                if base not in seen:
                    wanted_set.add(base)
        wanted = sorted(wanted_set)
        seen.update(wanted)
        if not wanted:
            break
        candidates: list[tuple[str, str]] = []
        names: list[str] = []
        for m in wanted:
            stem = f"{revision}:src/" + m.replace(".", "/")
            candidates.append((m, stem + ".py"))
            candidates.append((m + ".__init__", stem + "/__init__.py"))
            names.append(stem + ".py")
            names.append(stem + "/__init__.py")
        texts = read_texts(root, names, timeout)
        frontier = []
        for candidate_name, object_name in candidates:
            content = texts.get(object_name)
            if content is not None:
                found[candidate_name] = content
                frontier.append((candidate_name, content))
    return found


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


def settle_policy(own: object, base_contract_text: str | None) -> dict[str, list[str]]:
    """Settle the policy, letting the merge base override the own policy."""

    def extract(value: object) -> dict[str, list[str]]:
        if not isinstance(value, dict):
            return {}
        return {
            str(k): [str(item) for item in v]
            for k, v in value.items()
            if isinstance(v, list)
        }

    policy = extract(own)
    if base_contract_text is None:
        return policy
    try:
        contract = yaml.safe_load(base_contract_text)
    except yaml.YAMLError as exc:
        raise RuntimeError(
            f"the policy at the merge base cannot be read: {exc}"
        ) from exc
    node: object = contract
    for key in ("config", "architecture_facts", "policy"):
        if not isinstance(node, dict):
            return policy
        node = node.get(key)
    return {**policy, **extract(node)}


def change_opened_at(root: str, merge_base: str, head: str, timeout: float) -> str:
    """Return the oldest commit author time in the change as UTC text, or '' if none."""
    raw = git_bytes(
        root, ["log", "--format=%at", f"{merge_base}..{head or 'HEAD'}"], timeout
    )
    times: list[int] = []
    for line in raw.decode("utf-8", errors="ignore").splitlines():
        try:
            times.append(int(line.strip()))
        except ValueError:
            continue
    if not times:
        return ""
    return datetime.fromtimestamp(min(times), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class HandlerCanonicalArchitectureFactsEffect:
    """Handle canonical architecture facts requests."""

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
        opened_at = ""
        modules: dict[str, str] = {}
        inventory = None
        try:
            base_contract: str | None = None
            if request.since:
                commits = read_repair_commits(
                    request.root, request.head, request.since, pattern, timeout
                )
            else:
                merge_base = find_merge_base(
                    request.root, request.base, request.head, timeout
                )
                changes, inventory = read_changes(
                    request.root, merge_base, request.head, timeout
                )
                opened_at = request.opened_at or change_opened_at(
                    request.root, merge_base, request.head, timeout
                )
                name = f"{merge_base}:{CONTRACT_IN_GIT}"
                base_contract = read_texts(request.root, [name], timeout).get(name)
                start: list[tuple[str, str]] = []
                for change in changes:
                    for path, text in (
                        (change.path, change.head_text),
                        (change.old_path or change.path, change.base_text),
                    ):
                        if (
                            text is not None
                            and path.startswith("src/")
                            and path.endswith(".py")
                            and path.rsplit("/", 1)[-1].startswith("handler")
                        ):
                            module = "/".join(path.split("/")[1:])[:-3].replace(
                                "/", "."
                            )
                            start.append((module, text))
                modules = read_modules(request.root, request.head, start, timeout)
            policy = settle_policy(settings["policy"], base_contract)
            target = Path(request.root) / request.output
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                ModelCanonicalArchitectureCheckRequest(
                    changes=changes,
                    policy=policy,
                    modules=modules,
                    commits=commits,
                    opened_at=opened_at,
                    shared_handlers=inventory,
                ).model_dump_json(
                    exclude={"shared_handlers"} if inventory is None else set()
                ),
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
