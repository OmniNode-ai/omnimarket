# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which hooks of a pre-commit config can refuse a change to the given paths and are told before writing (pure compute).

A hook is selected when its ``files`` pattern (with the config's ``exclude``) covers a path and either it runs at commit
and the config names it a ratchet, shrink-only or a count ceiling, or it runs at commit or at push and its comment has a
line starting ``# before-writing:``. A hook is also selected, with no mark, when it runs at commit or at push and its own
``files`` pattern singles out the ticket contract the work will write. No hook id is written here or in the node
contract, so another repository gets the same from its own config. The handler reads no file and runs no check: it
reports what the config says, with the comment above each hook.

It also writes the lines a brief carries. Where a selected hook runs the architecture check node, that node judges each
declared site the request holds, and a site whose logic it finds outside a handler is said to only shrink: the check
allows such a file what its merge base holds and no more. The verdict is the check's own; no file name is listed here.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import yaml

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelArchitectureFileChange,
    ModelCanonicalArchitectureCheckRequest,
)
from omnimarket.models.model_repo_commit_checks import (
    ModelRepoCommitCheck,
    ModelRepoCommitChecksRequest,
    ModelRepoCommitChecksResult,
)
from omnimarket.nodes.node_canonical_architecture_check_compute.container.container_canonical_architecture_check_compute import (
    create_handler_canonical_architecture_check,
)

_RATCHET = re.compile(
    r"ratchet|shrink-only|only\s+shrinks|shrinks\s+only|--baseline\b|_ceiling\.yaml",
    re.IGNORECASE,
)
_COMMIT_STAGES = frozenset({"pre-commit", "commit"})
_PUSH_STAGES = frozenset({"pre-push", "push"})
_MARK = "# before-writing:"
_TYPE_SUFFIXES = {
    "python": (".py", ".pyi"),
    "yaml": (".yaml", ".yml"),
    "shell": (".sh",),
    "markdown": (".md",),
}


#: A hook whose entry runs this node refuses growth of a file's logic outside a handler.
_ARCHITECTURE_CHECK = "node_canonical_architecture_check_compute"
#: ``name#123`` in a config comment, spaced so the launch text never reads it as a pull request the line cites.
_COMMENT_REF = re.compile(r"(?<=[\w.-])#(?=\d)")


def _shrink_only(request: ModelRepoCommitChecksRequest) -> frozenset[str] | None:
    """The declared sites the architecture check lets only shrink, or None when its policy cannot be read."""
    try:
        contract = yaml.safe_load(request.policy_text or "")
        policy = contract["config"]["architecture_facts"]["policy"]
        judged = create_handler_canonical_architecture_check().handle(
            ModelCanonicalArchitectureCheckRequest(
                # No base text: what the check finds is what the base holds, and so the file's whole allowance.
                changes=[
                    ModelArchitectureFileChange(
                        path=site.path,
                        head_text=site.text,
                        contract_text=site.contract_text,
                    )
                    for site in request.sites
                ],
                policy=policy,
                modules={},
                commits=[],
            )
        )
    except (yaml.YAMLError, KeyError, TypeError, ValueError):
        return None
    return frozenset(f.path for f in judged.findings if f.logic_size > 0)


def _said(
    request: ModelRepoCommitChecksRequest,
    checks: list[ModelRepoCommitCheck],
    architecture: frozenset[str],
) -> Iterator[str]:
    for check in checks:
        sites = ", ".join(f"{request.at}:{p}" for p in check.paths)
        yield f"- {check.hook_id} ({sites})"
        yield from (f"  > {_COMMENT_REF.sub(' #', line)}" for line in check.comment)
        if check.hook_id not in architecture or not request.sites:
            continue
        shrinking = _shrink_only(request)
        if shrinking is None:
            yield f"  which declared files may only grow or shrink could not be read from {request.at}"
            continue
        yield from (
            f"  {request.at}:{p} may only shrink: {check.hook_id} refuses a commit that adds logic to it; "
            "write new logic in a handler class that the node contract names."
            for p in check.paths
            if p in shrinking
        )


def _unread(
    request: ModelRepoCommitChecksRequest, why: str
) -> ModelRepoCommitChecksResult:
    return ModelRepoCommitChecksResult(
        unreadable=why,
        said=(
            f"The commit checks could not be read from {request.at} .pre-commit-config.yaml: {why}.",
        ),
    )


def _comment_above(lines: list[str], index: int) -> tuple[str, ...]:
    """The unbroken run of ``#`` lines directly above ``lines[index]``."""
    found: list[str] = []
    for line in reversed(lines[:index]):
        if not (text := line.strip()).startswith("#"):
            break
        found.append(text)
    return tuple(reversed(found))


def _value(node: yaml.Node, key: str) -> yaml.Node | None:
    if isinstance(node, yaml.MappingNode):
        for name, value in node.value:
            if name.value == key:
                found: yaml.Node = value
                return found
    return None


def _items(node: yaml.Node | None) -> list[yaml.Node]:
    return list(node.value) if isinstance(node, yaml.SequenceNode) else []


def _hooks(text: str) -> Iterator[tuple[dict[str, Any], tuple[str, ...]]]:
    """Each hook mapping with its comment; a repository's first hook takes the comment above the repository."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    lines = text.splitlines()
    loader = yaml.SafeLoader("")
    for repo in _items(None if root is None else _value(root, "repos")):
        for position, hook in enumerate(_items(_value(repo, "hooks"))):
            comment = _comment_above(lines, hook.start_mark.line)
            if not comment and position == 0:
                comment = _comment_above(lines, repo.start_mark.line)
            yield loader.construct_object(hook, deep=True), comment


def _type_covers(hook: dict[str, Any], path: str) -> bool:
    for name in hook.get("types") or ():
        if name in _TYPE_SUFFIXES and not path.endswith(_TYPE_SUFFIXES[name]):
            return False
    either = hook.get("types_or") or ()
    if either and all(name in _TYPE_SUFFIXES for name in either):
        return any(path.endswith(_TYPE_SUFFIXES[name]) for name in either)
    return True


def _covers(config: dict[str, Any], hook: dict[str, Any], path: str) -> bool:
    for scope in (config, hook):
        if not re.search(str(scope.get("files") or ""), path):
            return False
        if (exclude := scope.get("exclude")) and re.search(str(exclude), path):
            return False
    return _type_covers(hook, path)


def _singles_out(config: dict[str, Any], hook: dict[str, Any], path: str) -> bool:
    """The hook's ``files`` pattern covers ``path`` and not a file of the same name in another directory."""
    files = str(hook.get("files") or "")
    if not files or not _covers(config, hook, path):
        return False
    return not re.search(files, f"elsewhere/{path.rsplit('/', 1)[-1]}")


class HandlerRepoCommitChecks:
    """Select the commit ratchets, marked hooks and ticket contract hooks of a config for the declared work."""

    def handle(
        self, request: ModelRepoCommitChecksRequest
    ) -> ModelRepoCommitChecksResult:
        if request.config_text is None:
            return _unread(request, "no clone or no such file")
        try:
            config = yaml.safe_load(request.config_text)
            if not isinstance(config, dict) or not isinstance(
                config.get("repos"), list
            ):
                return _unread(request, "it lists no repos")
            default_stages = config.get("default_stages")
            checks: list[ModelRepoCommitCheck] = []
            architecture: set[str] = set()
            for hook, comment in _hooks(request.config_text):
                marked = any(line.startswith(_MARK) for line in comment)
                contract = request.contract_path
                judges_contract = bool(contract) and _singles_out(
                    config, hook, contract
                )
                told = (
                    _COMMIT_STAGES | _PUSH_STAGES
                    if marked or judges_contract
                    else _COMMIT_STAGES
                )
                stages = hook.get("stages") or default_stages
                if stages and not told.intersection(stages):
                    continue
                said = " ".join(
                    [
                        *(str(hook.get(k) or "") for k in ("id", "name", "entry")),
                        *(str(arg) for arg in hook.get("args") or ()),
                        *comment,
                    ]
                )
                if not (marked or judges_contract or _RATCHET.search(said)):
                    continue
                paths = list(request.paths)
                if judges_contract and contract not in paths:
                    paths.append(contract)
                covered = tuple(path for path in paths if _covers(config, hook, path))
                if covered:
                    if _ARCHITECTURE_CHECK in str(hook.get("entry") or ""):
                        architecture.add(str(hook["id"]))
                    checks.append(
                        ModelRepoCommitCheck(
                            hook_id=str(hook["id"]), paths=covered, comment=comment
                        )
                    )
        except (yaml.YAMLError, re.error, KeyError, TypeError, AttributeError) as exc:
            return _unread(request, f"it does not parse ({type(exc).__name__})")
        return ModelRepoCommitChecksResult(
            checks=tuple(checks),
            said=tuple(_said(request, checks, frozenset(architecture))),
        )
