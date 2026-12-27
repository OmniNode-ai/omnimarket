# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_overlay_main_load_check_effect added-nodes|list-missing`` (OMN-26490).

``added-nodes`` refuses the nodes a branch adds against a base ref when the document they require is not on the overlay repository's main. It
also refuses (OMN-28242) a topic-consuming node, added or changed, that starts reading or running another node whose required overlay
the settings setter does not declare: a pod reads the store, so a file in the overlay repository
does not reach it. The store is not read.
``list-missing`` lists every node in the tree that requires an overlay overlays main does not hold, with its owner.

``--store-snapshot-root`` names a host's snapshot of the settings store (the root ``node_overlay_store_read_effect`` writes); an
overlay it holds satisfies the requirement beside overlays main. Unnamed, the store is not read and each refusal says so; a named
root that is not a directory is INDETERMINATE, never a silent pass.

``http-mounts`` (OMN-26490) refuses the node contracts a branch adds or changes when the node's HTTP mount factory loads its overlay with no
default and the overlay repo's main holds no document for it (a separate check from ``added-nodes``).

``pair-prs`` prints the pull request numbers ``PR_BODY`` names. ``--pair-head-sha`` (OMN-24052) is this pull request's head: an open overlay-repo pull request the body names, fetched to
``refs/pair-overlay/<n>`` in the overlay-repo checkout, satisfies a node's requirement when it pins the node at that sha and its document
loads through this tree's model (the paired route).

``pre-push`` (OMN-26490) runs the ``added-nodes`` judgement before the push: it exports the overlay repo default branch of the clone
named by ``--overlays-clone`` and judges the node directories the push adds against ``--base-ref``. ``OVERLAYS_PAIR_PR`` names
the overlay-repo pull request (a merged one that added the document, or an open one that pins the node at this head and was fetched
to ``refs/pair-overlay/<n>``); a refusal prints the overlay path to add and the body line to write.

Exit codes: 0 nothing refused; 1 a node was refused; 3 a deployment fact is missing (INDETERMINATE).
"""

from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from functools import partial
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)
from pydantic import ValidationError

from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.adapter_git_overlay_history import (
    NODES_DIR,
    added_node_names,
    changed_node_names,
    first_commit_subject,
    merged_pr_adds_overlay,
    python_changed_node_names,
    python_files_at,
    source_at,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.adapter_node_source_reads import (
    overlay_reads_of_node,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.adapter_overlay_pair import (
    open_pair_refusal,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_http_mount_overlay_check import (
    HandlerHttpMountOverlayCheck,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    HandlerOverlayRequiredCheck,
    consumes_topics,
    missing_overlays,
    named_overlay_prs,
    nodes_requiring_overlay,
    owner_of,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.models.model_overlay_required_check import (
    ModelGainedOverlayRead,
    ModelOverlayRequiredCommand,
)

SUBCOMMANDS = (
    "added-nodes",
    "http-mounts",
    "list-missing",
    "pair-prs",
    "pre-push",
)
PR_BODY_ENV = "PR_BODY"
PAIR_PR_ENV = "OVERLAYS_PAIR_PR"
OVERLAY_REPO = "overlay" + "s"
DOCUMENTS_DIR = OVERLAY_REPO


def _store_root_or_none(args: argparse.Namespace) -> str | None:
    root = args.store_snapshot_root
    if root is not None and not Path(root).is_dir():
        raise ValueError(f"--store-snapshot-root {root} is not a directory")
    return str(root) if root is not None else None


def _gained_reads(repo: Path, base_ref: str) -> tuple[ModelGainedOverlayRead, ...]:
    """The other nodes' documents each changed topic-consuming node reads at HEAD and did not at ``base_ref``."""
    gained: list[ModelGainedOverlayRead] = []
    for node in python_changed_node_names(repo, base_ref):
        if not consumes_topics(repo / NODES_DIR / node):
            continue
        head, base = (
            overlay_reads_of_node(
                node, partial(source_at, repo, ref), partial(python_files_at, repo, ref)
            )
            for ref in ("HEAD", base_ref)
        )
        gained.extend(
            ModelGainedOverlayRead(node=node, reads=other)
            for other in sorted(head - base)
        )
    return tuple(gained)


def _added_nodes(args: argparse.Namespace) -> int:
    repo = Path(args.repo_root)
    store_root = _store_root_or_none(args)
    try:
        nodes = added_node_names(repo, args.base_ref)
        gained = _gained_reads(repo, args.base_ref)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3
    result = HandlerOverlayRequiredCheck(
        merged_pr_adds=merged_pr_adds_overlay, open_pair_refusal=open_pair_refusal
    ).handle(
        ModelOverlayRequiredCommand(
            repo_root=str(repo),
            overlays_root=args.overlays_root,
            overlays_checkout=args.overlays_checkout,
            store_snapshot_root=store_root,
            nodes=nodes,
            gained_reads=gained,
            pr_body=os.environ.get(PR_BODY_ENV, ""),
            pair_head_sha=args.pair_head_sha,
        )
    )
    for line in result.paired:
        sys.stdout.write(f"{line}\n")
    for finding in result.findings:
        sys.stdout.write(f"refused {finding.node}: {finding.detail}\n")
    sys.stdout.write(
        f"overlay-required: added={len(nodes)} refused={len(result.findings)} "
        f"store={'read' if store_root else 'unread'} gained-reads={len(gained)}\n"
    )
    return 0 if result.ok else 1


DOCUMENTS_ROOT_ENV = "OVERLAY_DOCUMENTS_ROOT"
CHECKOUT_ROOT_ENV = "OVERLAY_CHECKOUT_ROOT"


def _http_mounts(args: argparse.Namespace) -> int:
    """Run the http-mounts check; the document root and the checkout come from the flags or, unset, from the two env variables."""
    repo = Path(args.repo_root)
    documents_root = args.overlays_root or os.environ.get(DOCUMENTS_ROOT_ENV)
    if not documents_root:
        sys.stderr.write(
            f"INDETERMINATE: no document root ({DOCUMENTS_ROOT_ENV} or --overlays-root)\n"
        )
        return 3
    try:
        nodes = changed_node_names(repo, args.base_ref)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3
    result = HandlerHttpMountOverlayCheck(merged_pr_adds=merged_pr_adds_overlay).handle(
        ModelOverlayRequiredCommand(
            repo_root=str(repo),
            overlays_root=documents_root,
            overlays_checkout=args.overlays_checkout
            or os.environ.get(CHECKOUT_ROOT_ENV),
            nodes=nodes,
            pr_body=os.environ.get(PR_BODY_ENV, ""),
        )
    )
    for finding in result.findings:
        sys.stdout.write(f"refused {finding.node}: {finding.detail}\n")
    sys.stdout.write(
        f"http-mount-overlay: judged={len(nodes)} refused={len(result.findings)}\n"
    )
    return 0 if result.ok else 1


def _git_out(cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=False,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _overlays_default_ref(clone: Path) -> str:
    head = _git_out(clone, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    name = head.stdout.decode().strip()
    return name if head.returncode == 0 and name else "origin/main"


URL_ENV = "OVERLAYS_REPO_URL"
OMNI_HOME_ENV = "OMNI_HOME"


def _sibling_clone_url(repo: Path) -> str | None:
    """The ``origin`` URL of a sibling overlay-repo clone: beside the registry root (``OMNI_HOME``) or beside this repo's own clone."""
    roots: list[Path] = []
    home = os.environ.get(OMNI_HOME_ENV)
    if home:
        roots.append(Path(home))
    common = _git_out(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common.returncode == 0 and common.stdout.strip():
        roots.append(Path(common.stdout.decode().strip()).parent.parent)
    for root in roots:
        sibling = root / OVERLAY_REPO
        if (sibling / ".git").exists():
            url = _git_out(sibling, "remote", "get-url", "origin")
            if url.returncode == 0 and url.stdout.strip():
                return url.stdout.decode().strip()
    return None


def _fetch_overlays_clone(
    repo: Path, args: argparse.Namespace, into: Path
) -> tuple[Path, str]:
    """Shallow-fetch the overlay repo default branch into ``into``; returns the clone and the URL; raises ``ValueError`` naming the URL and the error."""
    url = args.overlays_url or _sibling_clone_url(repo)
    if not url:
        raise ValueError(
            f"no overlay-repo clone named and no URL to fetch one from (set {URL_ENV} for the hook, pass --overlays-url, "
            f"or keep a sibling {OVERLAY_REPO} clone beside {OMNI_HOME_ENV})"
        )
    target = into / OVERLAY_REPO
    done = _git_out(into, "clone", "--quiet", "--depth", "1", url, str(target))
    if done.returncode != 0:
        raise ValueError(
            f"shallow fetch (depth 1) of {url} failed: {done.stderr.decode().strip()}"
        )
    return target, url


def _redact(url: str) -> str:
    """The URL without any ``user:password@`` part, so the hook output never carries a credential."""
    return re.sub(r"(?<=://)[^/@]*@", "", url)


def _pre_push(args: argparse.Namespace) -> int:
    repo = Path(args.repo_root)
    nodes = added_node_names(repo, args.base_ref)
    if not nodes:
        sys.stdout.write("overlay-pair-pre-push: added=0 refused=0\n")
        return 0
    try:
        needing = nodes_requiring_overlay(repo, nodes)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3
    if not needing:
        sys.stdout.write(
            f"overlay-pair-pre-push: added={len(nodes)} refused=0 (no added node requires an overlay, none fetched)\n"
        )
        return 0
    named = Path(args.overlays_clone) if args.overlays_clone else None
    if named is not None and (named / ".git").exists():
        return _judge_pre_push(args, repo, nodes, needing, named)
    with tempfile.TemporaryDirectory() as fetched:
        try:
            clone, url = _fetch_overlays_clone(repo, args, Path(fetched))
        except ValueError as exc:
            sys.stderr.write(
                f"INDETERMINATE: no overlay-repo clone at {named}; fetching one failed: {exc}\n"
            )
            return 3
        sys.stdout.write(f"overlay-pair-pre-push: fetched {_redact(url)} (depth 1)\n")
        return _judge_pre_push(args, repo, nodes, needing, clone)


PAIR_BRANCH_PREFIX = "refs/pair-overlay-branch"


def _fetch_pair_ref(clone: Path, source: str, target: str) -> None:
    """Best effort: fetch ``source`` of the clone's origin to ``target``; a clone with no origin or a missing ref leaves ``target`` unset."""
    _git_out(clone, "fetch", "--quiet", "--depth", "1", "origin", f"+{source}:{target}")


def _prepared_branch_ref(clone: Path, branch: str) -> str:
    """The ref of the prepared overlay-repo branch: the branch in the clone when it holds one, else the branch fetched from origin."""
    if _git_out(clone, "rev-parse", "--verify", "--quiet", branch).returncode == 0:
        return branch
    target = f"{PAIR_BRANCH_PREFIX}/{branch}"
    _fetch_pair_ref(clone, f"refs/heads/{branch}", target)
    return target


def _judge_pre_push(
    args: argparse.Namespace,
    repo: Path,
    nodes: tuple[str, ...],
    needing: tuple[str, ...],
    clone: Path,
) -> int:
    ref = args.overlays_ref or _overlays_default_ref(clone)
    archive = _git_out(clone, "archive", "--format=tar", ref, DOCUMENTS_DIR)
    if archive.returncode != 0:
        sys.stderr.write(
            f"INDETERMINATE: git archive {ref} {DOCUMENTS_DIR} failed: {archive.stderr.decode().strip()}\n"
        )
        return 3
    pair_sha = _git_out(clone, "rev-parse", ref).stdout.decode().strip()[:12]
    sys.stdout.write(
        f"overlay-pair-pre-push: judged {', '.join(needing)} against {ref}@{pair_sha}\n"
    )
    head = _git_out(repo, "rev-parse", "HEAD").stdout.decode().strip()
    raw_pr = os.environ.get(PAIR_PR_ENV, "")
    if raw_pr and not raw_pr.isdigit():
        sys.stderr.write(f"INDETERMINATE: {PAIR_PR_ENV}={raw_pr!r} is not a number\n")
        return 3
    refused = 0
    if raw_pr:
        _fetch_pair_ref(
            clone, f"refs/pull/{raw_pr}/head", f"refs/pair-overlay/{raw_pr}"
        )
    branch_ref = (
        _prepared_branch_ref(clone, args.overlays_pair_branch)
        if args.overlays_pair_branch and not raw_pr
        else None
    )
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(tmp, filter="data")
        missing = missing_overlays(repo, Path(tmp) / DOCUMENTS_DIR, nodes)
        for requirement in missing:
            oid = requirement.overlay_id
            if branch_ref is not None:
                reason = open_pair_refusal(
                    clone, DOCUMENTS_DIR, 0, oid, head, ref=branch_ref
                )
                if reason is None:
                    continue
                sys.stdout.write(f"pair refused: {reason}\n")
            elif raw_pr:
                pr = int(raw_pr)
                if merged_pr_adds_overlay(clone, pr, oid):
                    continue
                reason = open_pair_refusal(clone, DOCUMENTS_DIR, pr, oid, head)
                if reason is None:
                    continue
                sys.stdout.write(f"pair refused: {reason}\n")
            refused += 1
            sys.stdout.write(
                f"refused {requirement.node}: {OVERLAY_REPO}/{oid}/overlay.yaml is not on {ref}\n"
                f"  add it in an overlay-repo pull request that pins {oid} at {head[:12]}, "
                f"then set {PAIR_PR_ENV}=<n> and write this line in the body: {OVERLAY_REPO}#<n>\n"
            )
    sys.stdout.write(f"overlay-pair-pre-push: added={len(nodes)} refused={refused}\n")
    return 0 if refused == 0 else 1


def _list_missing(args: argparse.Namespace) -> int:
    repo = Path(args.repo_root)
    store_root = _store_root_or_none(args)
    missing = missing_overlays(
        repo,
        Path(args.overlays_root),
        store_snapshot_root=Path(store_root) if store_root else None,
    )
    for requirement in missing:
        owner = owner_of(
            repo / NODES_DIR / requirement.node,
            lambda node: first_commit_subject(repo, node),
        )
        sys.stdout.write(f"{requirement.node} | {requirement.overlay_id} | {owner}\n")
    sys.stdout.write(
        f"overlay-required: missing={len(missing)} store={'read' if store_root else 'unread'}\n"
    )
    return 0


def _pair_prs() -> int:
    """The pull request numbers the body (``PR_BODY``) names, one per line: what the CI step fetches for the paired route."""
    for number in sorted(set(named_overlay_prs(os.environ.get(PR_BODY_ENV, "")))):
        sys.stdout.write(f"{number}\n")
    return 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="overlay-required", description=__doc__)
    parser.add_argument("command", choices=SUBCOMMANDS)
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--overlays-root")
    parser.add_argument("--overlays-clone")
    parser.add_argument("--overlays-url")
    parser.add_argument("--overlays-ref")
    parser.add_argument("--overlays-pair-branch")
    parser.add_argument("--overlays-checkout")
    parser.add_argument("--store-snapshot-root")
    parser.add_argument("--base-ref")
    parser.add_argument("--pair-head-sha")
    args = parser.parse_args(list(argv))
    try:
        if args.command == "pre-push":
            if not args.base_ref:
                args.base_ref = "origin/dev"
            return _pre_push(args)
        if args.command == "http-mounts":
            if not args.base_ref:
                parser.error("http-mounts needs --base-ref")
            return _http_mounts(args)
        if not args.overlays_root:
            parser.error(f"{args.command} needs --overlays-root")
        if args.command == "pair-prs":
            return _pair_prs()
        if args.command == "added-nodes":
            if not args.base_ref:
                parser.error("added-nodes needs --base-ref")
            return _added_nodes(args)
        return _list_missing(args)
    except (OSError, ValidationError, ValueError) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3
