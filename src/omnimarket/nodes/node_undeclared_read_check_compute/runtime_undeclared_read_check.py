# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request entry of the undeclared read check: a unified diff on stdin or in a file, the overlay roots by flag.

    python -m omnimarket.nodes.node_undeclared_read_check_compute.runtime_undeclared_read_check --diff-file change.diff --overlays-root <dir>

A read inside a node is also declared by that node's own contract.yaml (name and default), read under --repo-root.

With --setter-ceiling it judges the overlay keys instead: every key the package reads through the settings store that no
settable_settings row declares, counted against a ceiling that only falls. It needs no register.

Exit 0: no undeclared read (or the diff adds no read at all). Exit 1: a read no overlay declares is added.
Exit 3: the diff adds a read and the declared_settings register could not be read from the roots, so the
check refuses to answer rather than guess. Exit 2: a usage error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.overlay_documents_reader import (
    load_node_contracts,
    load_overlay_documents,
    read_text_file,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    read_overlay,
)
from omnimarket.nodes.node_undeclared_read_check_compute.handlers import (
    HandlerUndeclaredReadCheck,
)
from omnimarket.nodes.node_undeclared_read_check_compute.handlers.handler_undeclared_read_check import (
    SCOPE_PREFIXES,
    node_directory,
)
from omnimarket.nodes.node_undeclared_read_check_compute.models import (
    ModelUndeclaredReadCheckRequest,
)

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
EXIT_UNREAD = 3
# The declared_settings register is an operational setting: it lives in the settings store (OMN-26424), read through the
# store read node. The register file of the same name stays only as the bootstrap pointer the settings repository hook admits.
REGISTER_OVERLAY_ID = "declared_settings"

ProtocolRegisterReader = Callable[[str], Mapping[str, Any]]
# OMN-21261: the newest settings export of the register is trusted for this long. The export job runs every 6 hours and on
# every merge to main, so a day leaves room for three missed runs; a future date is allowed only this much clock skew.
REGISTER_EXPORT_MAX_AGE_SECONDS = 86400
REGISTER_EXPORT_FUTURE_SKEW_SECONDS = 300


class RegisterIndeterminateError(Exception):
    """The store gave no usable register: the check cannot say pass or fail."""


def read_register_from_store(overlay_id: str) -> Mapping[str, Any]:
    """The register document, through the settings store read node (never a file path)."""
    return dict(read_overlay(overlay_id).document)


def _register_sha256(document: Any) -> str:
    """The digest the settings export job writes: canonical JSON of the document, sorted keys, no spaces."""
    return hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def register_file_reader(
    path: str, max_age_seconds: int, now: Callable[[], datetime] | None = None
) -> ProtocolRegisterReader:
    """A reader over the settings export file (OMN-21261): trusted only when whole, matching its digest, and fresh."""

    def read(overlay_id: str) -> Mapping[str, Any]:
        try:
            text = read_text_file(path)
        except OSError as exc:
            raise RegisterIndeterminateError(
                f"the register export {path} cannot be read: {exc}"
            ) from exc
        try:
            body = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RegisterIndeterminateError(
                f"the register export {path} is not JSON: {exc}"
            ) from exc
        if not isinstance(body, dict):
            raise RegisterIndeterminateError(
                f"the register export {path} is not a JSON object"
            )
        if body.get("overlay_id") != overlay_id:
            raise RegisterIndeterminateError(
                f"the register export {path} holds overlay {body.get('overlay_id')!r}, not {overlay_id}"
            )
        document = body.get("document")
        if not isinstance(document, dict) or not document:
            raise RegisterIndeterminateError(
                f"the register export {path} carries no register document"
            )
        if body.get("sha256") != _register_sha256(document):
            raise RegisterIndeterminateError(
                f"the register export {path} does not match its sha256: the file is altered or incomplete"
            )
        stamp = body.get("exported_at")
        if not isinstance(stamp, str):
            raise RegisterIndeterminateError(
                f"the register export {path} has no exported_at"
            )
        try:
            exported = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise RegisterIndeterminateError(
                f"the register export {path} has no readable exported_at: {stamp!r}"
            ) from exc
        if exported.tzinfo is None:
            raise RegisterIndeterminateError(
                f"the register export {path} has an exported_at with no timezone: {stamp!r}"
            )
        age = ((now or (lambda: datetime.now(UTC)))() - exported).total_seconds()
        if age < -REGISTER_EXPORT_FUTURE_SKEW_SECONDS:
            raise RegisterIndeterminateError(
                f"the register export {path} is dated {int(-age)} s in the future ({stamp})"
            )
        if age > max_age_seconds:
            raise RegisterIndeterminateError(
                f"the register export {path} is {int(age)} s old, older than the {max_age_seconds} s limit ({stamp})"
            )
        return document

    return read


def overlay_documents(
    roots: list[str], register_reader: ProtocolRegisterReader | None
) -> dict[str, Any]:
    """The overlay documents; with a reader the register is the store's and the file register is never consulted."""
    documents = load_overlay_documents(roots)
    if register_reader is None:
        return documents
    try:
        register = register_reader(REGISTER_OVERLAY_ID)
    except RegisterIndeterminateError:
        raise
    except (
        Exception
    ) as exc:  # any failure to read the store is INDETERMINATE, never a pass
        raise RegisterIndeterminateError(str(exc)) from exc
    if not isinstance(register, Mapping) or not register:
        raise RegisterIndeterminateError(
            f"the store document {REGISTER_OVERLAY_ID} is empty or not a mapping"
        )
    documents[REGISTER_OVERLAY_ID] = dict(register)
    return documents


def _indeterminate(exc: RegisterIndeterminateError) -> int:
    sys.stderr.write(
        f"undeclared-read-check: INDETERMINATE, the declared_settings register could not be read: {exc}\n"
    )
    return EXIT_UNREAD


def _tree_files(repo_root: str) -> list[str]:
    """Repository-relative paths of every file the check scopes, sorted."""
    root = Path(repo_root)
    found: set[str] = set()
    for top in SCOPE_PREFIXES:
        base = root / top
        if base.is_dir():
            found.update(
                str(p.relative_to(root)) for p in base.rglob("*") if p.is_file()
            )
    found.update(
        str(p.relative_to(root)) for p in root.glob("Dockerfile*") if p.is_file()
    )
    return sorted(found)


def tree_diff(repo_root: str) -> str:
    """One unified diff that adds every line of every scoped file, so the diff check judges the whole tree."""
    parts: list[str] = []
    for path in _tree_files(repo_root):
        try:
            lines = (Path(repo_root) / path).read_text().splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        if not lines:
            continue
        body = "".join(f"+{line}\n" for line in lines)
        parts.append(
            f"diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}"
        )
    return "".join(parts)


def _ceiling(path: str) -> int:
    """The declared ceiling: how many undeclared reads the tree may still hold."""
    document = yaml.safe_load(read_text_file(path))
    value = (
        document["ceiling"]["undeclared_reads"] if isinstance(document, dict) else None
    )
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(
            f"{path}: ceiling.undeclared_reads must be a non-negative integer"
        )
    return value


def tree_main(
    ceiling_path: str,
    repo_root: str,
    roots: list[str],
    register_reader: ProtocolRegisterReader | None = None,
) -> int:
    """Judge the whole tree against the count ceiling of reads that are undeclared today (a count, not a list of exceptions)."""
    diff_text = tree_diff(repo_root)
    handler = HandlerUndeclaredReadCheck()
    first = handler.handle(
        ModelUndeclaredReadCheckRequest(diff_text=diff_text, overlay_documents={})
    )
    try:
        documents = overlay_documents(roots, register_reader)
    except RegisterIndeterminateError as exc:
        return _indeterminate(exc)
    result = handler.handle(
        ModelUndeclaredReadCheckRequest(
            diff_text=diff_text,
            overlay_documents=documents,
            contract_documents=load_node_contracts(
                repo_root,
                {
                    node
                    for read in first.reads
                    if (node := node_directory(read.path)) is not None
                },
            ),
        )
    )
    if not result.register_present and result.undeclared:
        sys.stderr.write(
            "undeclared-read-check: UNREAD, no declared_settings register was found under "
            f"{roots or 'any overlay root (none given)'}\n"
        )
        return EXIT_UNREAD
    ceiling = _ceiling(ceiling_path)
    distinct = {(r.path, r.kind.value, r.name): r for r in result.undeclared}
    count = len(distinct)
    if count > ceiling:
        for read in distinct.values():
            sys.stderr.write(
                f"undeclared-read-check: {read.path}:{read.line} reads {read.kind.value} {read.name}: no overlay or own node contract.yaml declares it\n"
            )
        sys.stderr.write(
            f"undeclared-read-check: REFUSED, the tree holds {count} undeclared read(s), the ceiling is {ceiling}; declare the new read, the ceiling never rises\n"
        )
        return EXIT_REFUSED
    if count < ceiling:
        sys.stderr.write(
            f"undeclared-read-check: STALE, the tree holds {count} undeclared read(s) and the ceiling is {ceiling}; lower ceiling.undeclared_reads to {count} (it only falls)\n"
        )
        return EXIT_REFUSED
    sys.stdout.write(
        f"undeclared-read-check: tree holds {count} undeclared read(s), at the ceiling\n"
    )
    return EXIT_OK


def _source_documents(package: Path) -> dict[str, str]:
    """The Python source of the package, keyed by path relative to it."""
    return {
        path.relative_to(package).as_posix(): read_text_file(str(path))
        for path in sorted(package.rglob("*.py"))
    }


def _setter_ceiling(path: str) -> int:
    document = yaml.safe_load(read_text_file(path))
    value = (
        document["ceiling"]["setter_undeclared_keys"]
        if isinstance(document, dict)
        else None
    )
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(
            f"{path}: ceiling.setter_undeclared_keys must be a non-negative integer"
        )
    return value


def setter_main(
    ceiling_path: str,
    base_ceiling_path: str | None,
    contract_path: str,
    package_dir: str,
    repo_root: str,
) -> int:
    """Judge the overlay keys the package reads against the setter's rows and the count ceiling."""
    contract = yaml.safe_load(read_text_file(str(Path(repo_root) / contract_path)))
    rows = contract.get("settable_settings") if isinstance(contract, dict) else None
    if not rows:
        sys.stderr.write(
            f"undeclared-read-check: UNREAD, {contract_path} holds no settable_settings\n"
        )
        return EXIT_UNREAD
    sources = _source_documents(Path(repo_root) / package_dir)
    if not sources:
        sys.stderr.write(
            f"undeclared-read-check: UNREAD, {package_dir} holds no Python source\n"
        )
        return EXIT_UNREAD
    nodes = {
        f"{package_dir}/nodes/{path.split('/')[1]}"
        for path in sources
        if path.startswith("nodes/") and path.count("/") > 1
    }
    handler = HandlerUndeclaredReadCheck()
    found = handler.handle(
        ModelUndeclaredReadCheckRequest(
            diff_text="",
            overlay_documents={},
            contract_documents=load_node_contracts(repo_root, nodes),
            source_documents=sources,
            settable_settings=rows,
        )
    ).setter_undeclared
    count = len(found)
    ceiling = _setter_ceiling(ceiling_path)
    if base_ceiling_path:
        base = _setter_ceiling(base_ceiling_path)
        if ceiling > base:
            sys.stderr.write(
                f"undeclared-read-check: REFUSED, the setter ceiling rose from {base} to {ceiling}; it only falls\n"
            )
            return EXIT_REFUSED
    if count > ceiling:
        for item in found:
            sys.stderr.write(
                f"undeclared-read-check: {package_dir}/{item.path}:{item.line} reads key {item.key} of overlay "
                f"{item.overlay_id}: no settable_settings row declares it\n"
            )
        sys.stderr.write(
            f"undeclared-read-check: REFUSED, {count} overlay key(s) are read that the settings setter does not declare, "
            f"the ceiling is {ceiling}; add a settable_settings row in {contract_path}\n"
        )
        return EXIT_REFUSED
    if count < ceiling:
        sys.stderr.write(
            f"undeclared-read-check: STALE, {count} setter-undeclared key(s) and the ceiling is {ceiling}; "
            f"lower ceiling.setter_undeclared_keys to {count} (it only falls)\n"
        )
        return EXIT_REFUSED
    sys.stdout.write(
        f"undeclared-read-check: {count} setter-undeclared key(s), at the ceiling\n"
    )
    return EXIT_OK


def main(
    argv: list[str] | None = None,
    register_reader: ProtocolRegisterReader | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="node_undeclared_read_check_compute")
    parser.add_argument(
        "--diff-file", default="-", help="unified diff to judge; - reads stdin"
    )
    parser.add_argument(
        "--overlays-root",
        action="append",
        default=[],
        help="an overlays directory (holding <name>/overlay.yaml); a path list with : is split",
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="the repository root holding the nodes whose contract.yaml may declare an env read",
    )
    parser.add_argument(
        "--tree-ceiling",
        default="",
        help="judge the whole tree against this count-ceiling yaml (ceiling.undeclared_reads) instead of a diff",
    )
    parser.add_argument(
        "--setter-ceiling",
        default="",
        help="judge the overlay keys the package reads against the settings setter's rows and this count-ceiling yaml (ceiling.setter_undeclared_keys)",
    )
    parser.add_argument(
        "--setter-base-ceiling",
        default="",
        help="the merge base's copy of --setter-ceiling; a higher ceiling than it is refused",
    )
    parser.add_argument(
        "--setter-contract",
        default="",
        help="the settings setter's contract.yaml, relative to --repo-root",
    )
    parser.add_argument(
        "--package-dir",
        default="",
        help="the package whose reads --setter-ceiling judges, relative to --repo-root",
    )
    parser.add_argument(
        "--register-from-store",
        action="store_true",
        help="read the declared_settings register through the settings store read node instead of an overlay file",
    )
    parser.add_argument(
        "--register-file",
        default=None,
        help="read the declared_settings register from the settings export file (OMN-21261) instead of an overlay file",
    )
    parser.add_argument(
        "--register-max-age-seconds",
        type=int,
        default=REGISTER_EXPORT_MAX_AGE_SECONDS,
        help="the oldest --register-file export trusted, by its exported_at",
    )
    args = parser.parse_args(argv)
    if args.setter_ceiling:
        if not args.setter_contract or not args.package_dir:
            parser.error("--setter-ceiling needs --setter-contract and --package-dir")
        return setter_main(
            args.setter_ceiling,
            args.setter_base_ceiling,
            args.setter_contract,
            args.package_dir,
            args.repo_root,
        )
    if args.register_file is not None and not args.register_file.strip():
        # OMN-21261: an empty path is a broken setting, never a reason to read the overlay file register instead.
        return _indeterminate(
            RegisterIndeterminateError(
                "--register-file names no file, and an empty path never falls back to the overlay file register"
            )
        )
    if args.register_file and args.register_from_store:
        parser.error(
            "--register-file and --register-from-store each name the register: give one"
        )
    if args.register_file:
        register_reader = register_file_reader(
            args.register_file, args.register_max_age_seconds
        )
    elif args.register_from_store and register_reader is None:
        register_reader = read_register_from_store
    elif not args.register_from_store:
        register_reader = None
    roots = [part for value in args.overlays_root for part in value.split(":") if part]
    if args.tree_ceiling:
        return tree_main(args.tree_ceiling, args.repo_root, roots, register_reader)
    if args.diff_file == "-":
        diff_text = sys.stdin.read()
    else:
        diff_text = read_text_file(args.diff_file)
    handler = HandlerUndeclaredReadCheck()
    first = handler.handle(
        ModelUndeclaredReadCheckRequest(diff_text=diff_text, overlay_documents={})
    )
    if not first.reads:
        sys.stdout.write("undeclared-read-check: the diff adds no read of a setting\n")
        return EXIT_OK
    try:
        documents = overlay_documents(roots, register_reader)
    except RegisterIndeterminateError as exc:
        return _indeterminate(exc)
    result = handler.handle(
        ModelUndeclaredReadCheckRequest(
            diff_text=diff_text,
            overlay_documents=documents,
            contract_documents=load_node_contracts(
                args.repo_root,
                {
                    node
                    for read in first.reads
                    if (node := node_directory(read.path)) is not None
                },
            ),
        )
    )
    if not result.register_present and result.undeclared:
        sys.stderr.write(
            f"undeclared-read-check: UNREAD, the diff adds {len(result.reads)} read(s) and no declared_settings "
            f"register was found under {roots or 'any overlays root (none given)'}\n"
        )
        return EXIT_UNREAD
    for read in result.undeclared:
        sys.stderr.write(
            f"undeclared-read-check: REFUSED {read.path}:{read.line} reads {read.kind.value} {read.name}, "
            "which no overlay and no contract.yaml of its own node declares; declare it with its default in the node contract.yaml\n"
        )
    if result.refused:
        return EXIT_REFUSED
    sys.stdout.write(
        f"undeclared-read-check: {len(result.reads)} added read(s), all declared\n"
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
