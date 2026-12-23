# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a passing check ran every test a criterion's falsifier names.

Pure and fail closed: a falsifier or a check command with anything this module does not recognise answers nothing, so
the criterion stays open.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import NamedTuple

from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    ModelCheckResult,
)

_CRITERION = re.compile(r"^\s*[-*]\s*\[[ xX]\]\s*\**\s*(AC\d+)\b")
_MARKER = re.compile(r"(?i)\bfalsifier\s*:|\bfalsified by\b")
_ESCAPE = re.compile(r"\\([^\w\s])")
_TOKEN = re.compile(r""""[^"]*"|'[^']*'|[^\s"']+""")
_TEST_PATH = re.compile(r"^[A-Za-z0-9_./-]+(::[A-Za-z0-9_\[\]:-]+)?$")
_TAIL = re.compile(
    r"(?i)(?:[\s,;.]*(?:in (?:omni[a-z_]+|onex_change_control)|passes|passing"
    r"|(?:and )?(?:it )?(?:failing|fails|red) (?:at|on) (?:the )?(?:merge base|base)))*"
)
_UV_FLAGS = frozenset({"--frozen", "--offline", "--no-sync"})
_FALSIFIER_FLAGS = frozenset({"-q", "-v", "-vv", "-x"})
_RUN_FLAGS = _FALSIFIER_FLAGS | {"-s", "--no-cov", "--strict-markers"}
_RUN_VALUE_FLAGS = frozenset({"-n", "-p"})
_RUN_PREFIXES = ("--tb=", "--timeout=", "--maxfail=")


class _Target(NamedTuple):
    path: str
    node: str | None
    k: str | None
    m: str | None


def parse_falsifiers(description: str) -> tuple[tuple[str, str], ...]:
    """(label, falsifier text) of each criterion line, with its wrapped lines, that states one."""
    blocks: list[tuple[str, list[str]]] = []
    open_block: list[str] | None = None
    for line in (description or "").splitlines():
        criterion = _CRITERION.match(line)
        if criterion:
            open_block = [line]
            blocks.append((criterion.group(1), open_block))
        elif not line.strip() or line.strip()[0] in "-*#":
            open_block = None
        elif open_block is not None:
            open_block.append(line)
    found: list[tuple[str, str]] = []
    for label, lines in blocks:
        text = _ESCAPE.sub(r"\1", " ".join(part.strip() for part in lines))
        marker = _MARKER.search(text)
        if marker:
            found.append((label, text[marker.end() :].strip()))
    return tuple(found)


def _tokens(text: str) -> list[str] | None:
    """Words and quoted strings; None when a quote is unbalanced."""
    text = text.replace("`", "")
    return None if _TOKEN.sub("", text).strip() else _TOKEN.findall(text)


def _head(tokens: Sequence[str], start: int) -> int | None:
    """The index after a pytest run head at ``start``; None when there is none."""
    i = start
    if list(tokens[i : i + 2]) == ["uv", "run"]:
        i += 2
        while i < len(tokens) and tokens[i] in _UV_FLAGS:
            i += 1
    if list(tokens[i : i + 3]) == ["python", "-m", "pytest"]:
        return i + 3
    return i + 1 if i < len(tokens) and tokens[i] == "pytest" else None


def _test_path(token: str) -> str | None:
    token = token.removeprefix("./")
    bare = token.split("::", 1)[0]
    if not _TEST_PATH.match(token) or token.startswith(("/", "-")):
        return None
    if ".." in bare.split("/") or not (
        "/" in bare or bare == "tests" or bare.endswith(".py")
    ):
        return None
    return token


def _targets(paths: Sequence[str], exprs: dict[str, str]) -> list[_Target] | None:
    targets = []
    for token in paths:
        path, _, node = token.partition("::")
        targets.append(_Target(path, node or None, exprs.get("-k"), exprs.get("-m")))
    return targets or None


def _required(text: str) -> list[_Target] | None:
    """Every test a falsifier names; None when it is anything but test runs and a known qualifier."""
    tokens = _tokens(text)
    if tokens is None:
        return None
    required: list[_Target] = []
    i = 0
    while (after := _head(tokens, i)) is not None:
        i = after
        paths: list[str] = []
        exprs: dict[str, str] = {}
        while i < len(tokens):
            raw = tokens[i]
            token = raw.rstrip(",.;")
            if token in _FALSIFIER_FLAGS:
                i += 1
            elif token in ("-k", "-m") and i + 1 < len(tokens):
                raw = tokens[i + 1]
                exprs[token] = raw.rstrip(",.;").strip("\"'")
                i += 2
            elif path := _test_path(token):
                paths.append(path)
                i += 1
            else:
                break
            if raw.rstrip(",.;") != raw:
                break
        run = _targets(paths, exprs)
        if run is None:
            return None
        required += run
        joined = i
        while joined < len(tokens) and tokens[joined] in ("and", "&&", ";"):
            joined += 1
        if _head(tokens, joined) is not None:
            i = joined
    tail = " ".join(tokens[i:]).strip(" ,;.")
    return required if required and _TAIL.fullmatch(tail) else None


def _ran(command: str) -> list[_Target]:
    """The targets one check command runs; empty unless the whole command is one unnarrowed-by-unknowns run."""
    tokens = _tokens(command)
    if tokens is None:
        return []
    i = 0
    if tokens[:1] == ["env"]:
        i = 1
        while i < len(tokens):
            if tokens[i] == "-u":
                i += 2
            elif tokens[i] == "PYTHONDONTWRITEBYTECODE=1":
                i += 1
            else:
                break
    after = _head(tokens, i)
    if after is None:
        return []
    i = after
    paths: list[str] = []
    exprs: dict[str, str] = {}
    while i < len(tokens):
        token = tokens[i]
        if token in _RUN_FLAGS or token.startswith(_RUN_PREFIXES):
            i += 1
        elif token in _RUN_VALUE_FLAGS:
            i += 2
        elif token in ("-k", "-m") and i + 1 < len(tokens):
            exprs[token] = tokens[i + 1].strip("\"'")
            i += 2
        elif path := _test_path(token):
            paths.append(path)
            i += 1
        else:
            return []
    return _targets(paths, exprs) or []


def _covers(run: _Target, need: _Target) -> bool:
    if run.path != need.path and not need.path.startswith(run.path.rstrip("/") + "/"):
        return False
    if run.node is not None and not (
        need.node is not None
        and (
            need.node == run.node
            or need.node.startswith((f"{run.node}::", f"{run.node}["))
        )
    ):
        return False
    return run.k in (None, need.k) and run.m in (None, need.m)


def open_reason(
    label: str,
    falsifiers: tuple[tuple[str, str], ...],
    checks: Sequence[ModelCheckResult],
) -> str | None:
    """Why the criterion ``label`` is open; None when one passing behaviour check bound to it answers its falsifier."""
    bound = [c for c in checks if label in c.binds]
    if not bound:
        return f"{label} is bound by no dod_verify check in the contract"
    texts = [text for name, text in falsifiers if name == label]
    if not texts:
        return f"{label} states no falsifier, so no check run can answer it"
    required: list[_Target] = []
    for text in texts:
        targets = _required(text)
        if targets is None:
            return f"{label}: its falsifier is not a test run a check can answer: {text[:160]}"
        required += targets
    for check in bound:
        if check.status is not EnumCheckStatus.PASS or check.proof_class != "behavior":
            continue
        ran = [t for command in check.test_commands for t in _ran(command)]
        if all(any(_covers(run, need) for run in ran) for need in required):
            return None
    named = ", ".join(dict.fromkeys(t.path for t in required))
    return f"{label}: no passing behaviour check bound to it runs every test its falsifier names ({named})"
