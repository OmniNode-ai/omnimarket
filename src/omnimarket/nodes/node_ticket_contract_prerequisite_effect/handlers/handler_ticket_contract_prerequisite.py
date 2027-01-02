# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Git boundary for the ticket-contract prerequisite, repairing absent remote bases."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import yaml

from omnimarket.handlers.scm.scm_gh_read_runner import gh_runner
from omnimarket.nodes.contract_topics import contract_section
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    cited_tickets,
    contract_prerequisite,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers.deploy_gate_probe_check import (
    check_deploy_gate_probe,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers.handler_integration_proof import (
    check_integration_proof,
    runtime_paths,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.models.model_integration_proof_request import (
    ModelIntegrationProofRequest,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.models.model_ticket_contract_prerequisite_request import (
    ModelTicketContractPrerequisiteRequest,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.models.model_ticket_contract_prerequisite_result import (
    ModelTicketContractPrerequisiteResult,
)
from omnimarket.nodes.node_umbrella_ticket_compute.handlers.handler_umbrella_ticket import (
    PR_FIX,
    umbrella_evidence,
)
from omnimarket.occ_content_probe import classify_dependency_pin_only

_CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
_UMBRELLA_ENV = "ONEX_UMBRELLA_TICKETS"
_BODY_ENV = "PR_BODY"
_ENTRY_SECTIONS = ("requirements", "dod_evidence")


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, timeout=60
    ).stdout.strip()


def default_head() -> str:
    """The hook-run ref when this repository holds it, else HEAD.

    A lab pre-check exports ``PRE_COMMIT_TO_REF`` naming a commit of its own worktree to every
    hook it runs; in another repository that ref does not resolve and the lookup exits 128
    (OMN-23283).
    """
    ref = os.environ.get("PRE_COMMIT_TO_REF")
    if ref:
        found = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            capture_output=True,
            check=False,
            timeout=60,
        )
        if found.returncode == 0:
            return ref
    return "HEAD"


def _resolve_base(base: str) -> str | None:
    """Pin the base, fetching only an absent configured remote-tracking branch.

    A single-branch worker clone need not have origin/dev, even when its objects
    are present. An explicit destination refspec repairs that clone regardless
    of its configured fetch refspec. Local refs and object ids are never guessed
    into remote branches. Fetch errors propagate to the failed typed verdict. A
    base that is unreadable and names no remote returns None, which callers treat
    as an unreadable diff (the refusal stands).
    """
    try:
        return _git("rev-parse", "--verify", f"{base}^{{commit}}")
    except subprocess.CalledProcessError:
        tracking = base.removeprefix("refs/remotes/")
        remotes = sorted(_git("remote").splitlines(), key=len, reverse=True)
        remote = next((r for r in remotes if tracking.startswith(f"{r}/")), None)
        if remote is None:
            return None
        branch = tracking[len(remote) + 1 :]
        _git("check-ref-format", f"refs/heads/{branch}")
        _git(
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            "--no-write-fetch-head",
            "--",
            remote,
            f"refs/heads/{branch}:refs/remotes/{remote}/{branch}",
        )
        return _git("rev-parse", "--verify", f"{base}^{{commit}}")


# The receipt gate admits a release cut only while its diff against the merge base
# stays inside these root paths, so a cut cannot carry a contracts/ file. No
# changelog is listed: the release train reads this set from the checkout and writes
# CHANGELOG.md into a cut only while it is listed, and the file is removed prose
# (OMN-25958), so the cut's notes ride in the release pull request body.
_RELEASE_CUT_PATHS = frozenset({"pyproject.toml", "uv.lock"})


def _is_release_cut(sha: str, base: str | None) -> bool:
    """Whether the diff against the merge base is a release cut.

    A cut stays inside the root allowlist and carries a version bump
    (pyproject.toml); a cut that adds no CHANGELOG.md is a cut (OMN-25958), and
    one that changes nothing needs no contract either.
    """
    try:
        base_sha = _resolve_base(base) if base is not None else None
        if base_sha is None:
            return False
        merge_base = _git("merge-base", base_sha, sha)
        listing = _git("diff", "--name-only", "--no-renames", "-z", merge_base, sha)
    except (OSError, subprocess.SubprocessError):
        return False
    paths = {path for path in listing.split("\0") if path}
    if not paths <= _RELEASE_CUT_PATHS:
        return False
    return not paths or "pyproject.toml" in paths


# GitHub alone commits a squash merge to dev, as this committer, and names the
# pull request at the end of the subject.
_GITHUB_COMMITTER = "noreply@github.com"
_SQUASH_MERGED_SUBJECT = re.compile(r" \(#[0-9]+\)$")


def _own_revisions(sha: str, base_sha: str) -> tuple[str, ...]:
    """Revision arguments that select the commits this push owns.

    A clone's ``origin/dev`` can sit hours behind the branch it pushes, and then
    every pull request that landed in between lies in ``base..sha``. Those are
    the squash merges GitHub made on dev; they, and everything beneath them, are
    dev's and are hidden. A commit a lane wrote carries the lane's own committer,
    so a subject that merely ends ``(#N)`` hides nothing.
    """
    listing = _git(
        "log", "--no-merges", "--format=%H%x09%ce%x09%s", f"{base_sha}..{sha}"
    )
    merged: list[str] = []
    for line in listing.splitlines():
        commit, _, rest = line.partition("\t")
        committer, _, subject = rest.partition("\t")
        if committer == _GITHUB_COMMITTER and _SQUASH_MERGED_SUBJECT.search(subject):
            merged.append(commit)
    return (sha, "--not", base_sha, *merged)


def _contract_at_base(path: str, sha: str, base: str | None) -> str | None:
    """A file (a contract, or the root manifest) where the outgoing head left the base; ``None`` when absent or unread."""
    try:
        base_sha = _resolve_base(base) if base is not None else None
        if base_sha is None:
            return None
        return _git("show", f"{_git('merge-base', base_sha, sha)}:{path}")
    except (OSError, subprocess.SubprocessError):
        return None


def _owes_own_evidence(sha: str, base: str | None, changed: tuple[str, ...]) -> bool:
    """Whether carried evidence alone is refused: the change runs and is not a pin.

    The hosted gate refuses a contract that adds no evidence, and exempts a
    dependency-pin-only and a release diff. A release cut and a root pin bump
    touch no path that runs; a manifest or lock under a runtime root can, and is
    judged by the hosted gate's own pin classifier on the root manifest, as the
    gate reads it (OMN-28359).
    """
    if not runtime_paths(changed):
        return False
    pin_only, _ = classify_dependency_pin_only(
        changed,
        pyproject_head=_blob(sha, "pyproject.toml") or None,
        pyproject_base=_contract_at_base("pyproject.toml", sha, base),
    )
    return not pin_only


def _changed_paths(sha: str, base: str | None) -> tuple[str, ...]:
    """The paths this push's own commits change; unreadable fails closed.

    A merge commit contributes only what its resolution added beyond both
    parents (``--cc``), so a clean merge of dev adds nothing and a conflict
    resolved into new code still counts.
    """
    try:
        base_sha = _resolve_base(base) if base is not None else None
        if base_sha is None:
            return ("src/<unreadable diff>",)
        listing = _git(
            "log",
            "--cc",
            "--no-renames",
            "--format=",
            "--name-only",
            "-z",
            *_own_revisions(sha, base_sha),
        )
    except (OSError, subprocess.SubprocessError):
        # An unreadable diff cannot show that nothing runs, so it counts as a
        # change that runs (unknown fails closed as runtime).
        return ("src/<unreadable diff>",)
    paths = tuple(dict.fromkeys(path for path in listing.split("\0") if path))
    return _not_already_on_base(sha, base_sha, paths)


def _not_already_on_base(
    sha: str, base_sha: str, paths: tuple[str, ...]
) -> tuple[str, ...]:
    """The paths whose content at the head differs from the base tip.

    A caller that runs the hook before the commit exists hands it the staged tree with the
    branch head as its only parent, so a clean merge of dev reads as one commit carrying every
    dev change since the fork (OMN-23283). A path that holds the same bytes on the base tip as on
    the head is the base's, never this push's: it adds nothing to it. A path the pull request
    itself adds or changes differs from the tip, so it stays.
    """
    differing = {
        path
        for path in _git(
            "diff", "--name-only", "--no-renames", "-z", base_sha, sha
        ).split("\0")
        if path
    }
    return tuple(path for path in paths if path in differing)


def umbrella_ticket_set() -> tuple[str, ...]:
    """The umbrella tickets: the deployment variable when set, else the contract's list."""
    declared = os.environ.get(_UMBRELLA_ENV, "").strip()
    if declared:
        return tuple(ticket.strip() for ticket in declared.split(",") if ticket.strip())
    listed = contract_section(_CONTRACT_PATH, "config", "umbrella_tickets")
    if not isinstance(listed, list) or not listed:
        raise ValueError(f"{_CONTRACT_PATH}: config.umbrella_tickets is empty")
    return tuple(str(ticket) for ticket in listed)


def _entries(text: str) -> dict[str, str]:
    """Each contract entry's id with a canonical form of its content."""
    loaded = yaml.safe_load(text) if text else None
    entries: dict[str, str] = {}
    if not isinstance(loaded, dict):
        return entries
    for section in _ENTRY_SECTIONS:
        listed = loaded.get(section)
        for entry in listed if isinstance(listed, list) else ():
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                entries[entry["id"]] = yaml.safe_dump(entry, sort_keys=True)
    return entries


def _entry_ids(text: str) -> set[str]:
    return set(_entries(text))


def _blob(sha: str, path: str) -> str:
    """A file at a commit; empty when the commit does not hold it."""
    exists = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}:{path}"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return "" if exists.returncode else _git("show", f"{sha}:{path}")


def umbrella_appends(sha: str, base: str | None, body: str | None) -> tuple[str, ...]:
    """A refusal per umbrella contract this head adds an entry to (OMN-21301).

    Every pull request that appends to one contract conflicts every other at the same place, so
    each landing re-conflicts the rest: 25 of 31 conflicted omnimarket pull requests on
    2026-11-05. The comparison is against the merge base, so taking the base branch adds nothing.
    """
    base_sha = _resolve_base(base) if base is not None else None
    if base_sha is None:
        return (
            "umbrella contract appends cannot be checked: the base is unreadable "
            "and names no remote, and an unreadable comparison is a refusal",
        )
    try:
        fork = _git("merge-base", sha, base_sha)
    except subprocess.CalledProcessError:
        # A shallow base shares no history with the head: the base tip stands in.
        fork = base_sha
    messages = _git("log", "--format=%B", f"{base_sha}..{sha}")
    text = f"{body or os.environ.get(_BODY_ENV, '')}\n{messages}"
    failures = []
    for ticket in umbrella_ticket_set():
        path = f"contracts/{ticket}.yaml"
        head_entries = _entries(_blob(sha, path))
        fork_ids = _entry_ids(_blob(fork, path))
        base_entries = _entries(_blob(base_sha, path))
        # An entry the base tip already holds, with these bytes, came from the base: a staged
        # merge of dev is one commit on the old head, so the merge base is the old fork and
        # dev's entries would read as the push's own (OMN-23283).
        added = sorted(
            entry_id
            for entry_id, content in head_entries.items()
            if entry_id not in fork_ids and base_entries.get(entry_id) != content
        )
        if added and umbrella_evidence(text) is None:
            failures.append(
                f"{path}: this head adds {len(added)} entries ({', '.join(added[:3])}) to an "
                "umbrella contract, which conflicts every other open pull request on it. "
                + PR_FIX.format(umbrella=ticket)
            )
    return tuple(failures)


def _origin_repo() -> str | None:
    """``owner/repo`` of this checkout's origin, or None when it names no GitHub repo."""
    try:
        url = _git("remote", "get-url", "origin")
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", url)
    return match.group(1) if match else None


def _title_from_scm_node(name: str) -> str | None:
    """The open pull request title for ``name`` from ``onex scm pr-list``, or None.

    A lane is refused every ``gh`` read (OMN-22539), so the node the lanes may use is
    asked first. Any answer that cannot be parsed or names no such branch is None.
    """
    repo = _origin_repo()
    if repo is None:
        return None
    try:
        done = subprocess.run(
            ["onex", "scm", "pr-list", repo],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode:
        return None
    # The command may print a warning line before its one JSON line.
    for line in reversed(done.stdout.splitlines()):
        if not line.startswith("{"):
            continue
        try:
            answer = json.loads(line)
        except ValueError:
            return None
        result = answer.get("result") if isinstance(answer, dict) else None
        rows = result.get("prs") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            return None
        for row in rows:
            if not isinstance(row, dict) or row.get("head_ref") != name:
                continue
            title = row.get("title")
            if isinstance(title, str) and title.strip():
                return title
        return None
    return None


def open_pr_title(branch: str) -> str | None:
    """Title of the open pull request whose head is ``branch``, or None.

    The source-control node answers first (a lane's ``gh`` is refused, OMN-22539);
    ``gh`` is the second reading. None means no open pull request, or one that could
    not be read; the caller then keeps the branch and newest commit subject rule.
    """
    name = branch.removeprefix("refs/heads/")
    if not name or name == "HEAD":
        return None
    from_node = _title_from_scm_node(name)
    if from_node is not None:
        return from_node
    code, out, _err = gh_runner(
        [
            "pr",
            "list",
            "--head",
            name,
            "--state",
            "open",
            "--json",
            "title",
            "--limit",
            "1",
        ]
    )
    if code:
        return None
    try:
        rows = json.loads(out)
    except ValueError:
        return None
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return None
    title = rows[0].get("title")
    return title if isinstance(title, str) and title.strip() else None


def check(
    head: str, base: str | None, title: str | None = None, body: str | None = None
) -> tuple[str, ...]:
    """Read immutable git blobs, including when the working tree has a repair.

    ``base`` is None when the caller could not read it and it names no remote: a
    title taken from the commits cannot be built without it, and an explicit title
    still gets the contract refusal, with every comparison that needs the base
    failing closed.
    """
    sha = _git("rev-parse", "--verify", f"{head}^{{commit}}")
    if title is None:
        base = _resolve_base(base) if base is not None else None
        if base is None:
            raise subprocess.CalledProcessError(
                128, ["git", "rev-parse", "--verify", "<base>^{commit}"]
            )
        branch = os.environ.get("PRE_COMMIT_LOCAL_BRANCH") or _git(
            "rev-parse", "--abbrev-ref", "HEAD"
        )
        # The hand-off gate judges the pull request title, so when the branch has
        # an open pull request the hook judges the same title (OMN-27176). With no
        # open pull request, or when it cannot be read, the branch and the NEWEST
        # commit subject stand: an older subject names a ticket the branch has
        # moved past (OMN-22539).
        title = open_pr_title(branch)
        if not title:
            try:
                newest = _git(
                    "log",
                    "--first-parent",
                    "--no-merges",
                    "-n",
                    "1",
                    "--format=%s",
                    *_own_revisions(sha, base),
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return (
                    "ticket-contract-prerequisite: the open pull request could not be "
                    "read (onex scm pr-list, gh) and neither could the newest commit "
                    f"subject: {exc}",
                )
            title = f"{branch.upper()}\n{newest}"
    tickets = cited_tickets(title)
    if not tickets:
        # Unticketed pushes (e.g. integration branches) do not invent a ticket.
        # CI's explicit PR title still must cite one, as receipt-gate requires.
        return ()
    failures = []
    release_cut: bool | None = None
    changed: tuple[str, ...] | None = None
    for ticket in tickets:
        path = f"contracts/{ticket}.yaml"
        exists = subprocess.run(
            ["git", "cat-file", "-e", f"{sha}:{path}"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        # Unreadable objects never count as a present contract.
        text = None if exists.returncode else _git("show", f"{sha}:{path}")
        if text is not None and changed is None:
            changed = _changed_paths(sha, base)
        failure = contract_prerequisite(
            ticket,
            text,
            base_text=_contract_at_base(path, sha, base) if text else None,
            refuse_carried=_owes_own_evidence(sha, base, changed or ()),
        )
        if failure and text is None:
            if release_cut is None:
                release_cut = _is_release_cut(sha, base)
            if release_cut:
                continue
        if failure:
            failures.append(failure)
            continue
        if text is None or changed is None:
            continue
        proof_request = ModelIntegrationProofRequest(
            ticket_id=ticket, contract_text=text, changed_paths=changed
        )
        proof = check_integration_proof(proof_request)
        if proof.failure:
            failures.append(proof.failure)
            continue
        hosted = check_deploy_gate_probe(proof_request)
        if hosted.failure:
            failures.append(hosted.failure)
    if not failures:
        failures.extend(umbrella_appends(sha, base, body))
    return tuple(failures)


class HandlerTicketContractPrerequisite:
    """Run the declared check, fetching an absent base without executing evidence."""

    def handle(
        self, request: ModelTicketContractPrerequisiteRequest
    ) -> ModelTicketContractPrerequisiteResult:
        try:
            if request.title is not None and not cited_tickets(request.title):
                return ModelTicketContractPrerequisiteResult(
                    failures=(
                        "pull request title must cite at least one OMN-[0-9]+ ticket",
                    ),
                )
            sha = _git("rev-parse", "--verify", f"{request.head}^{{commit}}")
            # Resolve deployment refs at the effect boundary. The check helper
            # retains its conservative refusal when a comparison is unreadable.
            base = _resolve_base(request.base)
            if base is None and request.title is None:
                _git("rev-parse", "--verify", f"{request.base}^{{commit}}")
            failures = check(sha, base, request.title, request.body)
            return ModelTicketContractPrerequisiteResult(
                head_sha=sha, failures=failures
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return ModelTicketContractPrerequisiteResult(
                failures=(
                    f"ticket contract preflight could not read the pushed commit: {exc}",
                ),
            )
