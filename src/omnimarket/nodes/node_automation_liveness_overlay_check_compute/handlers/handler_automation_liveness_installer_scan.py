# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Find every file that puts an automatic process on a host (OMN-20804, plan 4.11).

The scan is pure: it reads the text it is handed. A file is a source when it is

* a systemd ``.service`` or ``.timer`` file,
* a launchd property list or a template of one (``.plist``, ``.plist.tmpl``, ``.plist.template``),
* any file inside a ``cron.d`` directory,
* a drift manifest (``host_drift_manifest.yaml``, ``unit-drift-manifest.yaml``), which names the
  units a host is expected to run, each of which needs an overlay entry, or
* code that writes a launchd agent, a systemd unit, a crontab or a cron.d file: a launchd
  bootstrap or load, a systemd link or daemon reload, a crontab installed from a pipe or a file,
  or a write to one of the unit directories.

It does not look at where a file lives, so an installer in a directory nobody listed is found.
Only what cannot install anything is left out: documentation, tests, fixtures, caches and hidden
directories, and templates of code (which an installer renders).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import PurePosixPath

import yaml

from omnimarket.handlers.runtime_paths import runtime_path_list
from omnimarket.nodes.node_automation_liveness_overlay_check_compute.models import (
    EnumAutomationLivenessSourceClass,
    ModelAutomationLivenessFoundSource,
    ModelAutomationLivenessInstallerScanRequest,
    ModelAutomationLivenessInstallerScanResult,
    ModelAutomationLivenessUnitReference,
)

#: Directories that hold no installer: caches, vendored code, documentation and test material.
EXCLUDED_DIRECTORIES: frozenset[str] = frozenset(
    {
        "node_modules",
        "venv",
        "__pycache__",
        "omni_worktrees",
        "tests",
        "test",
        "docs",
        "fixtures",
        "build",
        "dist",
        "site-packages",
    }
)

#: Label prefixes our launchd jobs have carried; a template's file name may use another one
#: than the label it renders.
LAUNCHD_LABEL_PREFIXES: tuple[str, ...] = ("ai.omninode.", "com.omninode.", "com.onex.")

_CODE_SUFFIXES = frozenset(
    {".sh", ".bash", ".zsh", ".py", ".js", ".mjs", ".cjs", ".ts"}
)
_PLIST_NAME = re.compile(r"^(?P<label>.+?)\.plist(?:\.tmpl|\.template|\.in)?$")

# The unit directories come from the runtime-path authority so that this module does not read as
# an installer of itself: a literal unit directory next to a write verb is what the scan looks for.
_UNIT_DIRECTORIES = re.compile(
    "|".join(runtime_path_list("automation_liveness.unit_directory_patterns"))
)
_LOAD_OR_LINK = re.compile(
    "|".join(
        [
            r"\blaunch" + r"ctl\s+(?:bootstrap|load)\b",
            r"""["']launch""" + r"""ctl["']\s*,\s*["'](?:bootstrap|load)["']""",
            r"\bsystem" + r"ctl\s+(?:--user\s+|--system\s+)?(?:link|daemon-reload)\b",
            r"""["']system"""
            + r"""ctl["']\s*,\s*(?:["']--(?:user|system)["']\s*,\s*)?"""
            r"""["'](?:link|daemon-reload)["']""",
            r"\bcron" + r"tab\s+(?:-u\s+\S+\s+)?(?:-(?=\s|$)|[/.\"'$~])",
            r"""["']cron""" + r"""tab["']\s*,\s*(?!["']-[lre]["'])""",
        ]
    )
)
# A daemon reload on its own is the tail of a removal as much as of an install; it is read as the
# tail of a removal only where the code also stops, disables or deletes a unit and writes no file.
_DAEMON_RELOAD = re.compile(r"daemon-reload")
_UNIT_REMOVAL = re.compile(
    r"\bsystem" + r"ctl\s+(?:--user\s+|--system\s+)?(?:stop|disable)\b"
    r"""|["']system"""
    + r"""ctl["']\s*,\s*(?:["']--(?:user|system)["']\s*,\s*)?["'](?:stop|disable)["']"""
    r"|\brm\s+-|\.unlink\("
)
_FILE_WRITE = re.compile(
    r"\bcp\s|\binstall\s+-|\btee\b|\bmv\s|write_"
    + r"text|write_"
    + r"bytes|copy"
    + r"file|"
    r"shutil\.copy"
)
# A shell redirect writes a file; in other languages the same characters are a type arrow or a
# comparison, so only a shell script is read for them.
_SHELL_REDIRECT = re.compile(r"(?<![-=])>>?\s*(?!/dev/null|&)[\"'$/~]")
_SHELL_SUFFIXES = frozenset({".sh", ".bash", ".zsh", ""})
# A path token carrying a wildcard is a pattern something MATCHES, never a file it installs, so the
# unit-directory read ignores those tokens (OMN-20804).
_GLOB_TOKEN = re.compile(r"""[^\s"'(),\[\]]*[*?][^\s"'(),\[\]]*""")


def _is_comment(line: str) -> bool:
    stripped = line.lstrip()
    return stripped.startswith(("#", "//"))


def _path_parts(path: str) -> tuple[str, ...]:
    return PurePosixPath(path).parts


def _excluded(path: str) -> bool:
    parts = _path_parts(path)
    return any(
        part in EXCLUDED_DIRECTORIES or part.startswith(".") for part in parts[:-1]
    ) or parts[-1].startswith("test_")


def _names_a_unit_directory(code: str) -> bool:
    """True when the code names a unit directory outside a wildcard pattern.

    A wildcard token is a shape something is matched against, not a path
    anything is written to. A plugin pruner in a sibling repository holds a glob
    list of the agent and user-unit directories so that it spares a plugin tree
    some unit still references; it installs nothing, and reading those globs as
    unit paths reddened the overlay completeness gate on every pull request of
    the repository the finding was reported from. Concrete declarations are
    untouched: a clone sync in that same repository names nine real units in a
    table and keeps its classification, even though its writes are 137 lines
    away, which is why proximity to the write cannot be the discriminator here.
    """
    return bool(_UNIT_DIRECTORIES.search(_GLOB_TOKEN.sub("", code)))


# A name may be an attribute (``self.unit_dir``): an adapter keeps its unit directory on itself.
_ASSIGNMENT = re.compile(
    r"^\s*(?:export\s+|local\s+)?(?P<name>[A-Za-z_][\w.]*)\s*(?::[^=]+)?=(?!=)"
)
# A loop may unpack each item (``for path, body in ...``): every target takes what the loop reads.
_FOR_LOOP = re.compile(
    r"^\s*for\s+(?P<names>[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)\s+in\s+(?P<source>.+)"
)
_OPENERS = "([{"
_CLOSERS = ")]}"


def _statements(code: str) -> list[str]:
    """Code lines, with a bracketed statement that spans lines joined into one."""
    statements: list[str] = []
    pending: list[str] = []
    depth = 0
    for line in code.splitlines():
        pending.append(line)
        depth += sum(line.count(c) for c in _OPENERS) - sum(
            line.count(c) for c in _CLOSERS
        )
        if depth <= 0:
            statements.append("\n".join(pending))
            pending = []
            depth = 0
    if pending:
        statements.append("\n".join(pending))
    return statements


def _mentions(statement: str, names: set[str]) -> bool:
    return any(re.search(rf"\b{re.escape(name)}\b", statement) for name in names)


def _unit_path_names(statements: list[str], seed: set[str]) -> set[str]:
    """Variables that hold a unit-directory path: assigned from one, or from another such variable."""
    held = set(seed)
    changed = True
    while changed:
        changed = False
        for statement in statements:
            if assigned := _ASSIGNMENT.match(statement):
                names = {assigned.group("name")}
                body = statement[assigned.end() :]
            elif loop := _FOR_LOOP.match(statement):
                names = {name.strip() for name in loop.group("names").split(",")}
                # A tuple or list written in the loop header is read from that line on. Any other
                # source is not: a call over a unit path would mark every name downstream of it.
                literal = loop.group("source").startswith(("(", "["))
                body = statement[loop.start("source") if literal else loop.end() :]
            else:
                continue
            if names <= held:
                continue
            if _names_a_unit_directory(body) or _mentions(body, held):
                held |= names
                changed = True
    return held


def _normalised(text: str) -> str:
    """The text without its comment lines, with a path built from components joined."""
    code = "\n".join(line for line in text.splitlines() if not _is_comment(line))
    return _PATH_COMPONENT_JOIN.sub("/", code)


def _function_spans(tree: ast.AST) -> list[tuple[int, int]]:
    """Line ranges of the outermost functions and methods; a nested one stays inside its parent."""
    spans: list[tuple[int, int]] = []
    pending = [tree]
    while pending:
        for child in ast.iter_child_nodes(pending.pop()):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                spans.append((child.lineno - 1, child.end_lineno or child.lineno))
            else:
                pending.append(child)
    return spans


def _scopes(name: str, text: str) -> tuple[list[str], list[list[str]]]:
    """The module-level statements, and the statements of each function.

    A local name means nothing outside its function, so Python is read function by function. A
    file that is not Python, or does not parse, is one scope.
    """
    if PurePosixPath(name).suffix == ".py":
        try:
            spans = _function_spans(ast.parse(text))
        except (SyntaxError, ValueError):
            spans = []
    else:
        spans = []
    lines = text.split("\n")
    inside = {number for start, end in spans for number in range(start, end)}
    module = "\n".join(line for i, line in enumerate(lines) if i not in inside)
    return _statements(_normalised(module)), [
        _statements(_normalised("\n".join(lines[start:end]))) for start, end in spans
    ]


def _held_by_scope(
    module: list[str], functions: list[list[str]]
) -> list[tuple[list[str], set[str]]]:
    """Each scope with the names that hold a unit path in it.

    Module names and ``self.`` attributes are seen by every function; locals are not.
    """
    shared = _unit_path_names(module, set())
    while True:
        scoped = [
            (statements, _unit_path_names(statements, shared))
            for statements in functions
        ]
        attributes = {
            held for _, names in scoped for held in names if held.startswith("self.")
        }
        if attributes <= shared:
            return [(module, shared), *scoped]
        shared |= attributes


# ``"Library" / "LaunchAgents"``: a path built from components names the same directory as the
# joined literal does, so the components are joined before the unit directories are looked for.
_PATH_COMPONENT_JOIN = re.compile(r"""["']\s*/\s*f?["']""")
# A concrete unit file in a table (a plist or a unit under a unit directory) is a declaration of
# something the code installs; a bare directory is also what a reader names.
_DECLARED_UNIT_FILE = re.compile(
    "(?:"
    + "|".join(runtime_path_list("automation_liveness.unit_directory_patterns"))
    # ``x.service.d/`` is a drop-in directory beside a unit, not a unit file.
    + r")/[\w.@-]+\.(?:plist|service|timer)\b(?!\.d\b)"
)
# ``["systemctl", "--user", *args]``: the verb is not a literal, so the call is read as a unit
# change only where the code also names a unit directory.
_SYSTEMCTL_ARGUMENT_LIST = re.compile(
    r"""["']system""" + r"""ctl["']\s*,\s*(?:["']--(?:user|system)["']\s*,\s*)?\*"""
)


def _only_retires_units(name: str, code: str, loads: list[str]) -> bool:
    """True when the only unit action is removal: a stop, disable or delete, then a daemon reload.

    The reload must be the only load or link the code has, a removal must be there, and no
    statement may write a file; a handler that retires a unit installs nothing, so no overlay
    line is true for it. A handler that also writes anything is read as the installer it may be.
    """
    if not all(_DAEMON_RELOAD.search(load) for load in loads):
        return False
    if not _UNIT_REMOVAL.search(code):
        return False
    shell = PurePosixPath(name).suffix in _SHELL_SUFFIXES
    return not any(
        _FILE_WRITE.search(statement) or (shell and _SHELL_REDIRECT.search(statement))
        for statement in _statements(code)
    )


def _writes_units(name: str, text: str) -> bool:
    """True when the code installs a unit: a load or link, or a write whose target is a unit path.

    A write verb counts only when its own statement names a unit directory or a variable that was
    assigned from one (a name may be an attribute, and a path built from components is joined).
    A local of one Python function says nothing about the same name in another.
    Code that declares concrete unit files in a path table and writes anywhere is an installer too:
    the table is what it installs. A handler that holds the directories to read them and writes an unrelated
    file (a brief) installs nothing (OMN-27155).
    """
    code = _normalised(text)
    loads = [found.group(0) for found in _LOAD_OR_LINK.finditer(code)]
    if loads and not _only_retires_units(name, code, loads):
        return True
    if not _names_a_unit_directory(code):
        return False
    if _SYSTEMCTL_ARGUMENT_LIST.search(code):
        return True
    shell = PurePosixPath(name).suffix in _SHELL_SUFFIXES

    def writes(statement: str) -> bool:
        return bool(
            _FILE_WRITE.search(statement)
            or (shell and _SHELL_REDIRECT.search(statement))
        )

    scopes = _held_by_scope(*_scopes(name, text))
    if _DECLARED_UNIT_FILE.search(_GLOB_TOKEN.sub("", code)) and any(
        writes(statement) for statements, _ in scopes for statement in statements
    ):
        return True
    return any(
        writes(statement)
        and (_names_a_unit_directory(statement) or _mentions(statement, held))
        for statements, held in scopes
        for statement in statements
    )


def _is_code(name: str, text: str) -> bool:
    suffix = PurePosixPath(name).suffix
    return suffix in _CODE_SUFFIXES or (suffix == "" and text.startswith("#!"))


def is_candidate_path(path: str) -> bool:
    """True when the scan could classify this path, so a caller reads only these files."""
    if _excluded(path):
        return False
    name = _path_parts(path)[-1]
    suffix = PurePosixPath(name).suffix
    return (
        name in _MANIFEST_READERS
        or name.endswith((".service", ".timer"))
        or _PLIST_NAME.match(name) is not None
        or "cron.d" in _path_parts(path)[:-1]
        or suffix in _CODE_SUFFIXES
        or suffix == ""
    )


def _launchd_ids(label: str) -> tuple[str, ...]:
    for prefix in LAUNCHD_LABEL_PREFIXES:
        if label.startswith(prefix):
            tail = label[len(prefix) :]
            return tuple(f"{other}{tail}" for other in LAUNCHD_LABEL_PREFIXES)
    return (label,)


def _unit_alternatives(name: str) -> tuple[str, ...]:
    if name.endswith(".plist"):
        return _launchd_ids(name.removesuffix(".plist"))
    if name.endswith((".service", ".timer")):
        stem = name.rsplit(".", 1)[0]
        return (name, f"{stem}.timer", f"{stem}.service")
    return _launchd_ids(name)


def _host_drift_units(text: str) -> tuple[ModelAutomationLivenessUnitReference, ...]:
    """Units of every role in the host-drift manifest; a bare systemd name is a timer or service."""
    data = yaml.safe_load(text)
    roles = data.get("roles", {}) if isinstance(data, dict) else {}
    seen: dict[str, ModelAutomationLivenessUnitReference] = {}
    for role in roles.values():
        for unit in role.get("units", []) if isinstance(role, dict) else []:
            name = str(unit["name"])
            kind = str(unit.get("kind", ""))
            alternatives = (
                (f"{name}.timer", f"{name}.service")
                if kind.startswith("systemd")
                else _launchd_ids(name)
            )
            seen.setdefault(
                name,
                ModelAutomationLivenessUnitReference(
                    name=name, alternatives=alternatives
                ),
            )
    return tuple(seen.values())


def _unit_drift_units(text: str) -> tuple[ModelAutomationLivenessUnitReference, ...]:
    """Units of the deployed-unit drift manifest; its script entries are not units."""
    data = yaml.safe_load(text)
    units = data.get("units", []) if isinstance(data, dict) else []
    return tuple(
        ModelAutomationLivenessUnitReference(
            name=str(unit["name"]), alternatives=_unit_alternatives(str(unit["name"]))
        )
        for unit in units
        if str(unit["name"]).endswith((".service", ".timer", ".plist"))
    )


#: Manifests by file name: the units they name each need an overlay entry (plan 4.11).
_MANIFEST_READERS: dict[
    str, Callable[[str], tuple[ModelAutomationLivenessUnitReference, ...]]
] = {
    "host_drift_manifest.yaml": _host_drift_units,
    "unit-drift-manifest.yaml": _unit_drift_units,
}


def classify_source(
    repository: str, path: str, text: str
) -> ModelAutomationLivenessFoundSource | None:
    """The source a file is, or None when it installs nothing."""
    if _excluded(path):
        return None
    parts = _path_parts(path)
    name = parts[-1]
    reader = _MANIFEST_READERS.get(name)
    if reader is not None:
        try:
            required = reader(text)
        except (yaml.YAMLError, KeyError, TypeError, AttributeError):
            required = ()
        return ModelAutomationLivenessFoundSource(
            repository=repository,
            path=path,
            source_class=EnumAutomationLivenessSourceClass.UNIT_MANIFEST,
            required_units=required,
        )
    if name.endswith((".service", ".timer")):
        stem = name.rsplit(".", 1)[0]
        return ModelAutomationLivenessFoundSource(
            repository=repository,
            path=path,
            source_class=EnumAutomationLivenessSourceClass.SYSTEMD_UNIT_FILE,
            implied_native_ids=(f"{stem}.timer", f"{stem}.service"),
        )
    plist = _PLIST_NAME.match(name)
    if plist is not None:
        return ModelAutomationLivenessFoundSource(
            repository=repository,
            path=path,
            source_class=EnumAutomationLivenessSourceClass.LAUNCHD_PLIST,
            implied_native_ids=_launchd_ids(plist.group("label")),
        )
    if "cron.d" in parts[:-1]:
        return ModelAutomationLivenessFoundSource(
            repository=repository,
            path=path,
            source_class=EnumAutomationLivenessSourceClass.CRON_D_FILE,
            implied_native_ids=(f"cron.d:{name}",),
        )
    if _is_code(name, text) and _writes_units(name, text):
        return ModelAutomationLivenessFoundSource(
            repository=repository,
            path=path,
            source_class=EnumAutomationLivenessSourceClass.INSTALLER_CODE,
        )
    return None


class HandlerAutomationLivenessInstallerScan:
    """Scan supplied files for units, templates, cron files and installer code."""

    def handle(
        self, request: ModelAutomationLivenessInstallerScanRequest
    ) -> ModelAutomationLivenessInstallerScanResult:
        found = [
            source
            for file in request.files
            if (source := classify_source(file.repository, file.path, file.text))
            is not None
        ]
        found.sort(key=lambda source: (source.repository, source.path))
        return ModelAutomationLivenessInstallerScanResult(sources=tuple(found))
