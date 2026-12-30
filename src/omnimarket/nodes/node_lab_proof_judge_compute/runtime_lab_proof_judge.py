# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lab_proof_judge_compute <verb>``.

The pool driver's own command (OMN-23642). Each answering verb reads ONE JSON request from stdin, loads the deployment
overlay, and prints the result model as one JSON object on stdout:

``pool-run``           the same rule, handed the pool driver's clone and probe phase text unread; the pull request and its
                       changed paths are read from that text (OMN-23715). With the run's focused tests in
                       ``focused_run`` it also writes the substitute receipt they prove (OMN-28118).
``changed-path-live``  the declared not-applicable class for the changed-path-live rule; the substitute receipts at the
                       request's head are read from the store the overlay names.
``select-tests``       the repository's own marker selection, as the pool applies it.
``focused-tests``      the focused-tests verdict with every not-run test named.
``retention``          the instant the proof's log may be removed.
``record-substitute``  write one substitute receipt (a node's own run on a lab host, bound to a head).
``contract-surface``   read the contract of each node directory the given paths (or ``--changed-since REF``) touch and refuse a
                       node whose contract leaves open where the lab can see it run, or whose command topic has no publisher,
                       schedule, unit or workflow step naming it and no ``caller_owed`` block (OMN-28118). Needs no
                       deployment overlay. The hook uses ``--staged`` to read only the index. A test-side path alone
                       does not touch its node.

Exit codes: 0 answered; 1 contract-surface refused a node; 3 a deployment fact is missing (INDETERMINATE: ... on stderr).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Sequence
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from omnimarket.handlers.adapter_command_topic_callers import named_topics
from omnimarket.handlers.adapter_lab_proof_receipt_store import (
    DirectoryReceiptStore,
)
from omnimarket.handlers.adapter_local_session_files import LocalSessionFiles
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.node_start_reading import (
    ReadRepoFile,
    installer_units,
    read_node_start,
)
from omnimarket.models.test_side_paths import is_test_side_path
from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_changed_path_live import (
    HandlerChangedPathLive,
)
from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_contract_surface import (
    HandlerContractSurface,
    command_topics,
)
from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_focused_tests import (
    HandlerFocusedTests,
)
from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_log_retention import (
    HandlerLogRetention,
)
from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_pool_run import (
    HandlerPoolRun,
)
from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_test_selection import (
    HandlerTestSelection,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_surface_kind import (
    EnumSurfaceKind,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_changed_path_live import (
    ModelChangedPathLiveRequest,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_contract_surface import (
    ModelContractSurfaceRequest,
    ModelNodeContractDocument,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_focused_tests import (
    ModelFocusedTestsRequest,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_log_retention import (
    ModelLogRetentionRequest,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_pool_run import (
    ModelPoolRunRequest,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_substitute_receipt import (
    ModelSubstituteReceipt,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_test_selection import (
    ModelTestSelectionRequest,
)
from omnimarket.nodes.node_lab_proof_judge_compute.overlay import (
    NODE_NAME,
    ModelLabProofJudgeOverlay,
    load_overlay,
)
from omnimarket.protocols.protocol_session_files import ProtocolSessionFiles


def _store(overlay: ModelLabProofJudgeOverlay) -> DirectoryReceiptStore:
    return DirectoryReceiptStore.from_env(
        overlay.substitute_receipts.root_env, overlay.substitute_receipts.subdir
    )


def _answer(result: BaseModel) -> int:
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


def _changed_path_live(overlay: ModelLabProofJudgeOverlay) -> int:
    request = ModelChangedPathLiveRequest.model_validate_json(sys.stdin.read())
    receipts = _store(overlay).read_for_head(request.repo, request.head)
    request = request.model_copy(update={"substitute_receipts": receipts})
    return _answer(HandlerChangedPathLive(overlay).handle(request))


def _pool_run(overlay: ModelLabProofJudgeOverlay) -> int:
    request = ModelPoolRunRequest.model_validate_json(sys.stdin.read())
    judge = HandlerChangedPathLive(overlay)
    return _answer(HandlerPoolRun(judge, _store(overlay)).handle(request))


def _record_substitute(
    overlay: ModelLabProofJudgeOverlay, args: argparse.Namespace
) -> int:
    receipt = ModelSubstituteReceipt(
        receipt_id=f"{args.node}-{args.head[:12]}-{args.host}",
        repo=args.repo,
        node=args.node,
        head=args.head,
        host=args.host,
        host_class=args.host_class,
        command=args.command,
        exit_code=args.exit_code,
        finished_at=datetime.fromisoformat(args.finished_at),
        log_path=args.log_file,
    )
    sys.stdout.write(_store(overlay).write(receipt) + "\n")
    return 0


_NODE_PATH = re.compile(r"^src/omnimarket/nodes/(?P<node>[^/]+)/")


def _git(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args], capture_output=True, check=True
        ).stdout.decode("utf-8")
    except subprocess.CalledProcessError as exc:
        if args[0] == "grep" and exc.returncode == 1 and not exc.stderr:
            return ""
        raise ValueError(f"cannot read contract surface from git {args[0]}") from exc


def _touches_node(path: str) -> bool:
    """A test-side path does not touch a node. ``handler_*_test.py`` is production code."""
    name = path.rsplit("/", 1)[-1]
    return name.startswith(("handler_", "model_")) or not is_test_side_path(path)


def _nodes(paths: Sequence[str]) -> set[str]:
    return {
        m.group("node")
        for p in paths
        if (m := _NODE_PATH.match(p)) and _touches_node(p)
    }


def _merge_authored() -> set[str] | None:
    """Staged paths that differ from the branch being merged in; ``None`` outside a merge."""
    probe = subprocess.run(
        ["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        return None
    names = _git("diff", "--cached", "--name-only", "--no-renames", "-z", "MERGE_HEAD")
    return set(names.split("\0"))


def _staged_nodes(paths: Sequence[str]) -> set[str]:
    """Limit a hook batch to staged paths, including deletions pre-commit omits.

    A merge commit stages every change of the merged branch against ``HEAD``. A path
    identical to ``MERGE_HEAD`` was not authored here and is not judged.
    """
    fields = _git("diff", "--cached", "--name-status", "--no-renames", "-z").split("\0")
    if fields.pop():
        raise ValueError("incomplete staged diff")
    batch = set(paths)
    authored = _merge_authored()
    return _nodes(
        [
            path
            for status, path in zip(fields[::2], fields[1::2], strict=True)
            if (status == "D" or not batch or path in batch)
            and (authored is None or path in authored)
        ]
    )


def _surface_nodes(args: argparse.Namespace) -> set[str]:
    if args.staged:
        return _staged_nodes(args.paths)
    nodes = _nodes(args.paths)
    if args.changed_since:
        ref = f"{args.changed_since}...HEAD"
        changed = _git("diff", "--name-only", "--no-renames", "-z", ref)
        nodes.update(_nodes(changed.split("\0")))
    return nodes


def _tracked_contract(path: Path, *, staged: bool) -> str | None:
    """Read the same snapshot as the diff. Only a fully removed node may disappear."""
    directory = str(path.parent)
    if staged:
        listing = _git("ls-files", "--cached", "-z", "--", directory)
    else:
        listing = _git("ls-tree", "-r", "--name-only", "-z", "HEAD", "--", directory)
    if not listing:
        return None
    if str(path) not in listing.split("\0"):
        raise ValueError(f"missing {path} for a node with tracked files")
    return _git("show", f"{'' if staged else 'HEAD'}:{path}")


def _contract_text(
    node: str, files: ProtocolSessionFiles, args: argparse.Namespace
) -> str | None:
    path = Path("src/omnimarket/nodes") / node / "contract.yaml"
    if args.staged or args.changed_since:
        return _tracked_contract(path, staged=args.staged)
    return _working_tree_text(files, path)


def _working_tree_text(files: ProtocolSessionFiles, path: Path) -> str | None:
    try:
        return files.read_text(path, encoding="utf-8")
    except FileNotFoundError:
        return None


def _snapshot_reader(
    files: ProtocolSessionFiles, args: argparse.Namespace
) -> ReadRepoFile:
    """Serve a path from the snapshot the contracts are read from; None when it holds no such file."""

    def read(path: str) -> str | None:
        try:
            if args.staged or args.changed_since:
                revision = "" if args.staged else "HEAD"
                # cat-file blob refuses a directory, which ``git show`` would list.
                return _git("cat-file", "blob", f"{revision}:{path}")
            return _working_tree_text(files, Path(path))
        except (OSError, ValueError):
            return None

    return read


def _contract_surface(args: argparse.Namespace, files: ProtocolSessionFiles) -> int:
    """Check the contracts of nodes touched by the selected changes."""
    documents = {}
    for node in sorted(_surface_nodes(args)):
        text = _contract_text(node, files, args)
        if text is not None:
            documents[node] = yaml.safe_load(text) or {}
    named = named_topics(
        {n: command_topics(d) for n, d in documents.items()},
        git=_git if args.staged or args.changed_since else None,
        staged=args.staged,
    )
    read = _snapshot_reader(files, args)
    units = lru_cache(maxsize=None)(lambda: installer_units(read))
    contracts = []
    for n, d in documents.items():
        contract = ModelNodeContractDocument(node=n, document=d, named_topics=named[n])
        # The declared start is read only where the answer matters: a command topic nothing names.
        if set(command_topics(d)) - named[n]:
            start = read_node_start(n, d, units(), read)
            contract = contract.model_copy(update={"start": start})
        contracts.append(contract)
    handler = HandlerContractSurface()
    result = handler.handle(ModelContractSurfaceRequest(contracts=tuple(contracts)))
    for v in result.verdicts:
        if v.kind in (EnumSurfaceKind.UNDETERMINED, EnumSurfaceKind.UNCALLED):
            sys.stderr.write(f"REFUSED {v.node}: {v.detail}\n")
    return 0 if result.ok else 1


def _run(args: argparse.Namespace) -> int:
    if args.verb == "contract-surface":
        return _contract_surface(args, LocalSessionFiles())
    overlay = load_overlay()
    if args.verb == "changed-path-live":
        return _changed_path_live(overlay)
    if args.verb == "pool-run":
        return _pool_run(overlay)
    if args.verb == "select-tests":
        return _answer(
            HandlerTestSelection(overlay).handle(
                ModelTestSelectionRequest.model_validate_json(sys.stdin.read())
            )
        )
    if args.verb == "focused-tests":
        return _answer(
            HandlerFocusedTests(overlay).handle(
                ModelFocusedTestsRequest.model_validate_json(sys.stdin.read())
            )
        )
    if args.verb == "retention":
        return _answer(
            HandlerLogRetention(overlay).handle(
                ModelLogRetentionRequest.model_validate_json(sys.stdin.read())
            )
        )
    return _record_substitute(overlay, args)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=NODE_NAME, description=__doc__)
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in (
        "changed-path-live",
        "pool-run",
        "select-tests",
        "focused-tests",
        "retention",
    ):
        sub.add_parser(verb)
    surface = sub.add_parser("contract-surface")
    surface.add_argument("paths", nargs="*")
    scope = surface.add_mutually_exclusive_group()
    scope.add_argument("--changed-since", default="")
    scope.add_argument(
        "--staged", action="store_true", help="check staged nodes against the index"
    )
    record = sub.add_parser("record-substitute")
    for flag in (
        "repo",
        "node",
        "head",
        "host",
        "host-class",
        "command",
        "log-file",
        "finished-at",
    ):
        record.add_argument(f"--{flag}", required=True)
    record.add_argument("--exit-code", type=int, required=True)
    try:
        return _run(parser.parse_args(list(sys.argv[1:] if argv is None else argv)))
    except (NodeOverlayError, ValidationError, ValueError, OSError) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
