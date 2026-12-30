# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabPlacement -- what the lab host table lets each host take (OMN-17232).

Placement used to read only the capacity advertisements, so ``available: false`` in the host
table kept a host out of the ssh path alone: on 2026-10-29 a host marked unavailable ran seven or
more units from other lanes over the bus, on a CPU without AVX2 (an omnibase_core suite among them
ended 128 failed; a census of fifteen repositories on that host found one, a private repository, whose unit suite
dies of the missing instruction set, in a wheel). A host now takes a unit only when the table says so:

1. it is a row of the table (an advertising host the table does not know takes nothing);
2. the row is not ``available: false``;
3. the row takes the unit's work kind (``job_kinds``, omitted: every kind);
4. the unit's weight is no heavier than the row's ``max_weight``;
5. the row has every capability the unit needs (``avx2`` and ``docker``, boolean columns).

A unit's weight and needs come from the rules in this node's ``contract.yaml`` (``placement``)
and from the table document's ``unit_needs`` (a private repository's rule is data of the private
table, never of this public contract), keyed by the repository name and the work kind. A caller's
``--need docker`` is the same need: the advertised tool list is one constant on every host, so it cannot tell a
host that takes Docker work from one that does not (operator RULING 2026-11-01T20:24:40Z). The handler is pure: the table, the unit and
the hosts arrive in the request, and the rules are the contract's.
"""

from __future__ import annotations

import posixpath
import shlex
from collections.abc import Mapping, Sequence
from fnmatch import fnmatchcase
from importlib import resources
from typing import Literal

import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.models.model_host_table_verdict import ModelHostTableVerdict
from omnimarket.models.overlay_keys import (
    ModelLabHostRow,
    ModelLabHostsTable,
    ModelUnitNeedsRule,
)
from omnimarket.nodes.node_lab_placement_compute.models.model_lab_placement import (
    CAPABILITY_COLUMNS,
    ModelCommandNeed,
    ModelLabPlacementRequest,
    ModelLabPlacementResult,
    ModelPlacementRules,
    ModelUnitProfile,
)

NODE_PACKAGE = "omnimarket.nodes.node_lab_placement_compute"


class HostTableError(ValueError):
    """The host table or the placement rules could not be read, so nothing can be judged."""


def load_host_table(
    environ: Mapping[str, str] | None = None,
) -> ModelLabHostsTable:
    """The lab host table: the file ``ONEX_LAB_RUN_HOSTS`` names, else the ``lab_hosts`` overlay.

    Raises :class:`HostTableError` when neither supplies a valid table: placement then refuses
    instead of admitting every host that advertises."""
    try:
        return resolve_lab_hosts_table(environ)
    except NodeOverlayError as exc:
        raise HostTableError(f"the lab host table could not be read: {exc}") from None


def load_placement_rules() -> ModelPlacementRules:
    """Read and check ``placement`` from this node's ``contract.yaml``."""
    text = resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text()
    block = (yaml.safe_load(text) or {}).get("placement")
    if not isinstance(block, dict):
        raise HostTableError("the lab placement contract declares no placement rules")
    try:
        return ModelPlacementRules.model_validate(block)
    except ValidationError as exc:
        raise HostTableError(
            f"the lab placement rules are invalid: {exc.errors()[0]['msg']}"
        ) from None


def repo_name(repo: str) -> str:
    """The repository name without its owner (``OmniNode-ai/omnibase_core`` -> ``omnibase_core``)."""
    return repo.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")


#: The punctuation that ends one simple command in a shell string.
_SHELL_BREAKS = ";&|()<>\n"
_PYTEST_NAMES = frozenset({"pytest", "py.test"})


def _is_pytest(word: str, before: str) -> bool:
    """True for a word that starts a pytest run, not one that names the package to install."""
    name = word.strip("\"'").rsplit("/", 1)[-1]
    return name in _PYTEST_NAMES and before not in ("--with", "install")


def _shell_words(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=_SHELL_BREAKS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:  # an unbalanced quote
        return text.split()


def _command_words(command: Sequence[str], value_options: frozenset[str]) -> list[str]:
    """The command's words. An argument that is itself a shell string running pytest is opened; an option's value
    (``-k "not slow"``) stays one word."""
    words: list[str] = []
    before = ""
    for part in command:
        inner = _shell_words(part)
        is_value = before in value_options and before != "-c"
        if not is_value and any(_is_pytest(word, "") for word in inner):
            words.extend(inner)
        else:
            words.append(part)
        before = part
    return words


def _pytest_runs(
    command: Sequence[str], value_options: frozenset[str]
) -> list[tuple[list[str], list[str]]]:
    """(paths named, paths left out) of each pytest run in the command, read as pytest reads its options.

    Words before ``pytest`` belong to the launcher (the lane guard passes ``--kind tests``), so they are not paths."""
    runs: list[list[str]] = []
    current: list[str] | None = None
    before = ""
    for word in _command_words(command, value_options):
        if word and set(word) <= set(_SHELL_BREAKS):
            current = None
        elif _is_pytest(word, before) and before not in value_options - {"-c", "-m"}:
            current = []
            runs.append(current)
        elif current is not None:
            current.append(word)
        before = word
    return [_pytest_arguments(run, value_options) for run in runs]


def _pytest_arguments(
    words: Sequence[str], value_options: frozenset[str]
) -> tuple[list[str], list[str]]:
    paths: list[str] = []
    left_out: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if not word.startswith("-"):
            paths.append(word)
            continue
        flag, joined, value = word.partition("=")
        leaves_out = flag in ("--ignore", "--deselect")
        takes_next = not joined and (leaves_out or flag in value_options)
        if not word.startswith("--"):
            # ``-qk EXPR``: the last letter of a cluster takes the next word; ``-n4`` carries its value.
            letters = word[1:]
            first = next(
                (i for i, c in enumerate(letters) if f"-{c}" in value_options), None
            )
            takes_next = first == len(letters) - 1
        if takes_next and index < len(words) and not words[index].startswith("-"):
            value = words[index]
            index += 1
        if leaves_out:
            left_out.append(value)
    return paths, left_out


def _repo_path(word: str, root: str) -> str:
    """A command word as a repository path: no quote or node id, ``.``, ``..`` and repeated slashes resolved, and a
    path given from outside the tree (``/clone/tests``, ``$PWD/tests``) cut to start at its last ``root``."""
    path = posixpath.normpath(word.strip("\"';").split("::", 1)[0] or ".")
    parts = path.split("/")
    if path.startswith(("/", "$", "~", "..")) and root in parts:
        return "/".join(parts[len(parts) - 1 - parts[::-1].index(root) :])
    return path


def _covers(path: str, folder: str) -> tuple[bool, bool]:
    """(the path is the folder or in it, the path holds the folder); a ``*`` in the path matches as the shell would."""
    parts = [] if path == "." else path.split("/")
    wanted = folder.split("/")
    agree = all(
        fnmatchcase(want, part) for want, part in zip(wanted, parts, strict=False)
    )
    return agree and len(parts) >= len(wanted), agree and len(parts) < len(wanted)


def command_needs_of(
    command: Sequence[str],
    rules: Sequence[ModelCommandNeed],
    held_folders: frozenset[str],
    value_options: frozenset[str],
) -> dict[str, str]:
    """The tools a command's test run needs, each with why. ``held_folders`` are the rule folders the unit's
    repository holds, so a run of a parent folder or of no test path takes them in."""
    runs = _pytest_runs(command, value_options)
    needs: dict[str, str] = {}
    for rule in rules:
        folder = rule.folder
        root = folder.split("/", 1)[0]
        for words, ignored in runs:
            paths = [_repo_path(word, root) for word in words]
            covers = [_covers(path, folder) for path in paths]
            named = any(inside for inside, _ in covers)
            # A deselected node id leaves the rest of the folder in the run.
            left_out = [_repo_path(word, root) for word in ignored if "::" not in word]
            test_paths = [p for p in paths if root in p.split("/") or p.endswith(".py")]
            whole = (
                folder in held_folders
                and not any(folder == x or folder.startswith(x + "/") for x in left_out)
                and (any(holds for _, holds in covers) or not test_paths)
            )
            if named or whole:
                needs[rule.tool] = f"{rule.tool}: {rule.reason}"
    return needs


class HandlerLabPlacement:
    """COMPUTE handler: judge hosts against the host table for one unit."""

    def __init__(self, rules: ModelPlacementRules | None = None) -> None:
        self._rules = rules or load_placement_rules()

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["COMPUTE"]:
        return "COMPUTE"

    @property
    def rules(self) -> ModelPlacementRules:
        return self._rules

    def unit_profile(
        self,
        *,
        repo: str,
        kind: str,
        weight: str | None,
        table_needs: tuple[ModelUnitNeedsRule, ...] = (),
        need_tools: tuple[str, ...] = (),
    ) -> ModelUnitProfile:
        """The unit's weight (declared, else the rules' weight for its kind) and the needs its repo carries,
        from the contract's rules and from the table document's ``unit_needs`` (private repositories), plus any
        tool the caller asked for that names a capability column."""
        rules = self._rules
        name = repo_name(repo)
        chosen = (
            weight or rules.weight_by_kind.get(kind) or rules.host_defaults.max_weight
        )
        try:
            rules.weight_rank(chosen)
        except ValueError as exc:
            raise HostTableError(str(exc)) from None
        try:
            rules.check_needs(table_needs)
        except ValueError as exc:
            raise HostTableError(str(exc)) from None
        needs: dict[str, str] = {}
        for rule in (*rules.unit_needs, *table_needs):
            if rule.repo == name and rule.kind in (None, kind):
                for need in rule.needs:
                    needs.setdefault(need, f"{need}: {rule.reason}")
        for tool in need_tools:
            if tool in CAPABILITY_COLUMNS:
                needs.setdefault(tool, f"{tool}: the caller asked for it")
        return ModelUnitProfile(
            repo=name,
            kind=kind,
            weight=chosen,
            needs=tuple(sorted(needs)),
            need_reasons=tuple(needs[need] for need in sorted(needs)),
        )

    def judge_host(
        self, host_name: str, row: ModelLabHostRow | None, unit: ModelUnitProfile
    ) -> ModelHostTableVerdict:
        """The host table's verdict for one host."""
        rules = self._rules
        if row is None:
            return ModelHostTableVerdict(
                host_name=host_name,
                eligible=False,
                reason="not a row of the host table",
            )
        speed = row.speed if row.speed is not None else rules.host_defaults.speed
        own_bar = row.min_free_gb

        def refuse(reason: str) -> ModelHostTableVerdict:
            return ModelHostTableVerdict(
                host_name=host_name,
                eligible=False,
                reason=reason,
                min_free_gb=own_bar,
                max_cpu_c=row.max_cpu_c,
                speed=speed,
            )

        if not row.available:
            why = row.unavailable_reason or "no reason recorded"
            return refuse(f"unavailable in the host table: {why}")
        if row.job_kinds is not None and unit.kind not in row.job_kinds:
            return refuse(
                f"takes only {sorted(row.job_kinds)} units, not {unit.kind} "
                "(host table job_kinds)"
            )
        max_weight = row.max_weight or rules.host_defaults.max_weight
        try:
            too_heavy = rules.weight_rank(unit.weight) > rules.weight_rank(max_weight)
        except ValueError as exc:
            raise HostTableError(f"host {host_name}: {exc}") from None
        if too_heavy:
            return refuse(
                f"takes {max_weight} units at most, this one is {unit.weight} "
                "(host table max_weight)"
            )
        for need, why in zip(unit.needs, unit.need_reasons, strict=True):
            declared = getattr(row, need)
            has = getattr(rules.host_defaults, need) if declared is None else declared
            if not has:
                return refuse(f"lacks {need}, which a {unit.repo} unit needs ({why})")
        return ModelHostTableVerdict(
            host_name=host_name,
            eligible=True,
            reason="eligible",
            min_free_gb=own_bar,
            max_cpu_c=row.max_cpu_c,
            speed=speed,
        )

    def handle(self, request: ModelLabPlacementRequest) -> ModelLabPlacementResult:
        unit = self.unit_profile(
            repo=request.repo,
            kind=request.kind,
            weight=request.weight,
            table_needs=request.unit_needs,
            need_tools=request.need_tools,
        )
        rows = {row.name: row for row in request.table}
        return ModelLabPlacementResult(
            unit=unit,
            verdicts=tuple(
                self.judge_host(name, rows.get(name), unit)
                for name in sorted(set(request.host_names))
            ),
        )


__all__ = [
    "HandlerLabPlacement",
    "HostTableError",
    "command_needs_of",
    "load_host_table",
    "load_placement_rules",
    "repo_name",
]
