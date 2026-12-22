# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab parity statements a PR body must carry (OMN-18257).

The repository's deploy gate reads a manifest of surfaces the lab does not cover
and fails a PR that changes one without carrying its statement as a visible body
line. This module reads the manifest the way that gate does (same manifest
shape, path globs and visible-line rule), so the write node supplies what the
gate asks for. The gate stays the only verdict. It builds requests and text;
the handler sends them.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

import yaml

from omnimarket.github_landing.github_landing_requests import split_repository
from omnimarket.github_landing.model_github_http_exchange import ModelGithubHttpRequest
from omnimarket.nodes.node_github_repo_write_effect.models.model_repo_write_lab_parity import (
    ModelRepoWriteLabParity,
)

LIMITS = ModelRepoWriteLabParity.from_contract(
    Path(__file__).resolve().parents[1] / "contract.yaml"
)
_HEADING = "### Lab parity exclusions (manifest supplied)"


def _repo_path(repository: str) -> str:
    owner, name = split_repository(repository)
    return f"/repos/{owner}/{name}"


def pr_files_request(repository: str, number: int) -> ModelGithubHttpRequest:
    """GET the first page of a PR's changed files."""
    return ModelGithubHttpRequest(
        method="GET",
        path=f"{_repo_path(repository)}/pulls/{number}/files?per_page=100",
    )


def compare_request(repository: str, base: str, head: str) -> ModelGithubHttpRequest:
    """GET the files ``head`` changes since its merge base with ``base``."""
    return ModelGithubHttpRequest(
        method="GET",
        path=(
            f"{_repo_path(repository)}/compare/"
            f"{quote(base, safe='/:')}...{quote(head, safe='/:')}"
        ),
    )


def manifest_request(repository: str, path: str, ref: str) -> ModelGithubHttpRequest:
    """GET the manifest at ``ref``."""
    return ModelGithubHttpRequest(
        method="GET",
        path=f"{_repo_path(repository)}/contents/{path}?ref={quote(ref, safe='')}",
    )


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    wildcards = {"**": ".*", "*": "[^/]*", "?": "[^/]"}
    parts = re.split(r"(\*\*|\*|\?)", pattern)
    return re.compile("".join(wildcards.get(p, re.escape(p)) for p in parts))


def required_statements(manifest_text: str, changed: list[str] | None) -> list[str]:
    """The statements ``changed`` paths require, in manifest order.

    ``changed`` None means the file list is cut short, so every uncovered
    surface is named: a disclosure too many claims nothing, one too few fails
    the gate. A manifest with no surface extension requires nothing; one that
    declares it and is malformed raises ``ValueError``.
    """
    try:
        data = yaml.safe_load(manifest_text)
    except yaml.YAMLError as exc:
        raise ValueError("the manifest is not valid YAML") from exc
    if not isinstance(data, dict):
        raise ValueError("the manifest is not a mapping")
    if "surfaces_schema_version" not in data and "surfaces" not in data:
        return []
    surfaces = data.get("surfaces")
    if data.get("surfaces_schema_version") != 1:
        raise ValueError("expected surfaces_schema_version: 1")
    if not isinstance(surfaces, list) or not surfaces:
        raise ValueError("surfaces must be a non-empty list")
    statements: list[str] = []
    for surface in surfaces:
        if not isinstance(surface, dict):
            raise ValueError("each surface must be a mapping")
        covered, paths = surface.get("lab_covered"), surface.get("paths")
        if type(covered) is not bool:
            raise ValueError("lab_covered must be a boolean")
        if (
            not isinstance(paths, list)
            or not paths
            or not all(isinstance(p, str) and p.strip() for p in paths)
        ):
            raise ValueError("paths must be a non-empty list of globs")
        if covered:
            continue
        statement = surface.get("statement")
        if (
            not isinstance(statement, str)
            or not statement.strip()
            or statement != statement.strip()
            or len(statement.splitlines()) != 1
        ):
            raise ValueError("an uncovered surface needs a single-line statement")
        patterns = [_glob_to_regex(p) for p in paths]
        if statement not in statements and (
            changed is None
            or any(p.fullmatch(path) for path in changed for p in patterns)
        ):
            statements.append(statement)
    return statements


def _visible_lines(body: str) -> set[str]:
    """Lines outside comments, quotes and code blocks."""
    body = re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.DOTALL)
    lines: set[str] = set()
    fence: str | None = None
    for line in body.splitlines():
        stripped = line.strip()
        match = re.match(r"^(`{3,}|~{3,})", stripped)
        if match:
            marker = match.group(1)
            if fence is None:
                fence = marker
            elif (
                marker[0] == fence[0]
                and len(marker) >= len(fence)
                and stripped == marker
            ):
                fence = None
            continue
        if (
            fence is None
            and not line.startswith(("    ", "\t"))
            and not stripped.startswith(">")
        ):
            lines.add(stripped)
    return lines


def missing_statements(body: str, statements: list[str]) -> list[str]:
    visible = _visible_lines(body)
    return [s for s in statements if s not in visible]


def supply_statements(body: str, missing: list[str]) -> str:
    """``body`` with the missing statements appended under one heading."""
    return f"{body.rstrip()}\n\n{_HEADING}\n\n" + "\n\n".join(missing) + "\n"


__all__: list[str] = [
    "LIMITS",
    "compare_request",
    "manifest_request",
    "missing_statements",
    "pr_files_request",
    "required_statements",
    "supply_statements",
]
