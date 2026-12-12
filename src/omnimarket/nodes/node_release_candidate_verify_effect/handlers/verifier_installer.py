# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The served curl installer against the candidate manifest (OMN-25070 AC4).

The script must be the one the manifest pins by sha256, assign the manifest's customer package
exactly once, call the rendered installer's main function and its uv install, name no package index
other than PyPI and no find-links source but a plain shell variable, change no build setting through
the environment, and run every install or run command with the exact --no-build flag. The default
follows the index's latest (amendment 6, AC28). An explicit release pin must match the customer
wheel. The user can still select a version at runtime. The verifier reads refused spellings,
not as a shell: an install hidden behind eval, sh -c, a sourced file or a function, or a package
given as a URL, path or git reference, is not detected. The body of a `cat` here-doc is read as text, except
that with an unquoted delimiter each command substitution in it is checked as a command, since the shell
runs it. The words of an echo or printf that reach the terminal are text; piped, redirected or captured,
they are read as a command. A mismatch is a finding that names the line; nothing raises.
"""

from __future__ import annotations

import hashlib
import re
import shlex

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.nodes.node_release_candidate_verify_effect.models.enum_release_candidate_finding import (
    EnumReleaseCandidateFinding as K,
)
from omnimarket.nodes.node_release_candidate_verify_effect.models.model_release_candidate_manifest import (
    ModelReleaseCandidateManifest,
)
from omnimarket.nodes.node_release_candidate_verify_effect.models.model_release_candidate_verify_result import (
    ModelReleaseCandidateFinding,
)

# The one package index a customer installer may name, resolved from
# configs/service_endpoints.yaml like node_dod_verify's release index source,
# never a literal; the served installer is compared against it, never fetched.
_PYPI_BASE = service_endpoint_url("pypi.base_url").rstrip("/")
PYPI_INDEXES = frozenset({f"{_PYPI_BASE}/simple", f"{_PYPI_BASE}/simple/"})
_ASSIGNMENT = re.compile(r"^([A-Za-z_]\w*)\+?=(.*)$", re.DOTALL)
_CAT_HEREDOC = re.compile(r"""^cat\s+<<-?\s*(['"]?)(\w+)\1\s*$""")
_ASSIGNMENT_PREFIX = frozenset({"export", "readonly", "local", "declare", "typeset"})
_INDEX_FLAGS = frozenset(
    {
        "--index-url",
        "--extra-index-url",
        "--default-index",
        "--index",
        "--find-links",
        "--config-file",
        "--index-strategy",
    }
)
_INDEX_VARIABLE = re.compile(
    r"\b(UV_INDEX_URL|UV_EXTRA_INDEX_URL|UV_DEFAULT_INDEX|UV_INDEX|UV_FIND_LINKS|"
    r"UV_CONFIG_FILE|UV_INDEX_STRATEGY|PIP_INDEX_URL|PIP_EXTRA_INDEX_URL|PIP_FIND_LINKS|"
    r"PIP_CONFIG_FILE)=(\S*)"
)
_BUILD_VARIABLE = re.compile(
    r"\b(UV_NO_BUILD\w*|UV_NO_BINARY\w*|PIP_NO_BINARY|PIP_ONLY_BINARY|"
    r"PIP_NO_BUILD_ISOLATION)=(\S*)"
)
_SHORT_INDEX_FLAGS = ("-i", "-f")
_WORD_START = frozenset(";&|()")
_VARIABLE_VALUE = re.compile(r"^\$\{?[A-Za-z_]\w*\}?$")
_NO_BUILD_TOKENS = frozenset({"--no-build", "--only-binary=:all:"})
_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "(", ")", "{", "}"})
_INSTALL_TOOL = re.compile(r"pip[0-9.]*|pipx|tool|uv|uvx|\$\{?uv\}?", re.IGNORECASE)
# Options and their values can put the verb anywhere after the tool in the same command.
_INSTALL_VERBS = frozenset(
    {
        "install",
        "upgrade",
        "sync",
        "add",
        "run",
        "download",
        "wheel",
        "reinstall",
        "inject",
    }
)
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash"})
_DOWNLOADERS = frozenset({"curl", "wget"})
_PRINTERS = frozenset({"echo", "printf"})
_LEADING_KEYWORDS = frozenset(
    {"if", "then", "else", "elif", "do", "while", "until", "!"}
)
# A print ended by one of these, or by the end of the line, writes to the terminal; a pipe or a
# closing parenthesis (the end of a $( ) capture) hands its words on.
_PRINT_ENDS = frozenset({";", "&&", "||", "&", "}", ""})
# A > anywhere in a word may be a redirect attached to it (`evil>/tmp/x.sh`), so such a print is not text.
_REDIRECT = re.compile(r">")
# The tokenizer joins neighbouring punctuation into one word, such as `);`, which no separator matches.
_PUNCTUATION = re.compile(r"^[;&|(){}]+$")


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _finding(kind: K, subject: str, detail: str = "") -> ModelReleaseCandidateFinding:
    return ModelReleaseCandidateFinding(kind=kind, subject=subject, detail=detail)


def _continues(line: str) -> bool:
    """True when the line ends in an unescaped backslash, so the shell joins it with the next line; an even run of trailing backslashes is literal text."""
    run = len(line) - len(line.rstrip("\\"))
    return run % 2 == 1


def _logical_lines(script: str) -> list[tuple[int, str]]:
    lines = script.splitlines()
    result: list[tuple[int, str]] = []
    i = 0
    n = len(lines)
    while i < n:
        start = i
        # A comment ends at its newline: a backslash inside it does not continue the line.
        text = _strip_comment(lines[i])
        continued = text == lines[i] and _continues(text)
        while continued and i + 1 < n:
            i += 1
            following = _strip_comment(lines[i])
            text = text[:-1] + " " + following
            continued = following == lines[i] and _continues(following)
        i += 1
        stripped = text.strip()
        if stripped and not stripped.startswith("#"):
            result.append((start + 1, stripped))
        # The body of `cat <<EOF` is text the shell prints, such as the usage example, not a command;
        # with an unquoted delimiter the shell first runs each command substitution in it.
        heredoc = _CAT_HEREDOC.match(stripped)
        if heredoc:
            body = i
            while i < n and lines[i].strip() != heredoc.group(2):
                i += 1
            if not heredoc.group(1):
                for offset, command in _substitutions("\n".join(lines[body:i])):
                    result.extend(_expanded(command, body + offset))
            i += 1
    return result


def _expanded(command: str, line: int) -> list[tuple[int, str]]:
    """A substitution's command lines, then those of each substitution in its double-quoted words."""
    found = [(line + number, text) for number, text in _logical_lines(command)]
    for offset, inner in _substitutions(command, code=True):
        found.extend(_expanded(inner, line + offset))
    return found


def _substitutions(body: str, code: bool = False) -> list[tuple[int, str]]:
    """Each $( ) and backquoted command in an expanding here-doc body, with the body line it starts on.

    A backslash makes the next character literal, so \\$( is text; quotes inside $( ) hide parentheses.
    With code, the body is a command: single-quoted text is literal, and only substitutions inside
    double quotes are returned, since the tokenizer already splits an unquoted $( ) into commands.
    """
    found: list[tuple[int, str]] = []
    double = False
    i = 0
    while i < len(body):
        char = body[i]
        if char == "\\":
            i += 2
            continue
        if code and not double and char == "'":
            end = body.find("'", i + 1)
            i = len(body) if end < 0 else end + 1
            continue
        if code and char == '"':
            double = not double
            i += 1
            continue
        if code and not double:
            i += 1
            continue
        if body.startswith("$(", i):
            start = i + 2
            depth = 1
            quote = ""
            i = start
            while i < len(body) and depth:
                char = body[i]
                if char == "\\" and quote != "'":
                    i += 1
                elif quote:
                    if char == quote:
                        quote = ""
                elif char in "'\"":
                    quote = char
                elif char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                i += 1
            found.append(
                (body.count("\n", 0, start), body[start : i - 1 if not depth else i])
            )
            continue
        if char == "`":
            end = i + 1
            while end < len(body) and body[end] != "`":
                end += 2 if body[end] == "\\" else 1
            found.append((body.count("\n", 0, i), body[i + 1 : end]))
            i = end + 1
            continue
        i += 1
    return found


def _strip_comment(line: str) -> str:
    """Cut a shell comment: a # outside quotes at the start of a word, as the shell reads it.

    A # inside a word (a#b, $#, ${#1}, a URL fragment) is text, not a comment.
    """
    quote = ""
    escaped = False
    previous = ""
    for index, char in enumerate(line):
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == "#" and (
            not previous or previous.isspace() or previous in _WORD_START
        ):
            return line[:index]
        previous = char
    return line


def _tokens(line: str) -> list[str]:
    code = _strip_comment(line)
    try:
        lex = shlex.shlex(code, posix=True, punctuation_chars=";&|(){}")
        lex.whitespace_split = True
        lex.commenters = ""
        return list(lex)
    except ValueError:
        return code.split()


def _ended_segments(tokens: list[str]) -> list[tuple[list[str], str]]:
    """Each command with the separator that ends it, or "" at the end of the line."""
    segments: list[tuple[list[str], str]] = []
    current: list[str] = []
    for token in tokens:
        if token in _SEPARATORS:
            if current:
                segments.append((current, token))
                current = []
        else:
            current.append(token)
    if current:
        segments.append((current, ""))
    return segments


def _segments(tokens: list[str]) -> list[list[str]]:
    return [segment for segment, _end in _ended_segments(tokens)]


def _prints(segment: list[str], end: str) -> bool:
    """True for an echo or printf whose words go to the terminal: not piped, captured or redirected."""
    if end not in _PRINT_ENDS or any(
        _REDIRECT.search(word) or _PUNCTUATION.match(word) for word in segment
    ):
        return False
    for word in segment:
        if word in _LEADING_KEYWORDS or _ASSIGNMENT.match(word):
            continue
        return word in _PRINTERS
    return False


def _commands(tokens: list[str]) -> list[list[str]]:
    """The commands whose words can run: every segment but a print to the terminal."""
    return [
        segment for segment, end in _ended_segments(tokens) if not _prints(segment, end)
    ]


def _basename(token: str) -> str:
    stripped = token.strip("\"'")
    return stripped.rsplit("/", 1)[-1]


def _assignments(segment: list[str], variable: str) -> list[str]:
    """Read every declaration argument, but stop at an ordinary command name."""
    values: list[str] = []
    declaration = False
    for word in segment:
        if word in _ASSIGNMENT_PREFIX:
            declaration = True
        elif match := _ASSIGNMENT.match(word):
            if match.group(1) == variable:
                values.append(match.group(2))
        elif not declaration:
            break
    return values


def _is_install(segment: list[str]) -> bool:
    """True when the command fetches or builds a package: a whole-word tool, any options, then an install-like verb."""
    seen_tool = False
    for token in segment:
        if seen_tool and token in _INSTALL_VERBS:
            return True
        name = _basename(token)
        if name == "uvx":
            return True
        if _INSTALL_TOOL.fullmatch(name):
            seen_tool = True
    return False


def _cannot_use_no_build(tokens: list[str]) -> bool:
    """True for pipx run, and for a downloaded script piped into a shell: no --no-build flag covers them."""
    stages: list[tuple[str, list[str]]] = []
    current: list[str] = []
    separator = ""
    for token in [*tokens, ";"]:
        if token in _SEPARATORS:
            if current:
                stages.append((separator, current))
            current = []
            separator = token
        else:
            current.append(token)
    for index, (sep, stage) in enumerate(stages):
        names = [_basename(token) for token in stage]
        end = stages[index + 1][0] if index + 1 < len(stages) else ""
        if (
            "pipx" in names
            and "run" in names[names.index("pipx") + 1 :]
            and not _prints(stage, end)
        ):
            return True
        if (
            sep == "|"
            and index > 0
            and names[0] in _SHELLS
            and _basename(stages[index - 1][1][0]) in _DOWNLOADERS
        ):
            return True
    return False


def _option_value(value: str) -> bool:
    return bool(value) and not value.startswith("-")


def _install_options_only(arguments: list[str]) -> bool:
    """Leave exactly one positional slot for the package appended by the renderer."""
    switches = _NO_BUILD_TOKENS | {"--no-progress", "--verbose", "--no-build-isolation"}
    options = _INDEX_FLAGS | {"--python", "--with", "--no-build-package", "-i", "-f"}
    remaining = iter(arguments)
    for token in remaining:
        if token in switches:
            continue
        if token[:2] in _SHORT_INDEX_FLAGS and len(token) > 2:
            continue
        flag, attached, value = token.partition("=")
        if flag not in options:
            return False
        if not _option_value(value if attached else next(remaining, "")):
            return False
    return True


def _has_installer_command(lines: list[tuple[int, str]]) -> bool:
    """Follow the renderer's positional arguments from tool install to uv."""
    if not lines or _tokens(lines[-1][1]) != ["main", "$@"]:
        return False
    building = False
    has_package = False
    for _, text in lines:
        for command in _segments(_tokens(text)):
            if command[:4] == ["set", "--", "tool", "install"]:
                if not _install_options_only(command[4:]):
                    return False
                building = True
                has_package = False
            elif building and command[:2] == ["set", "--"]:
                # Before the package the renderer can append local wheels and
                # extra requirements. Neither option supplies the tool itself.
                if (
                    not has_package
                    and len(command) == 5
                    and command[2] == "$@"
                    and command[3] in {"--find-links", "--with"}
                    and _option_value(command[4])
                ):
                    continue
                # shlex removes quotes, so a single-quoted literal would also
                # appear to expand the package and preserve the previous args.
                if has_package or not re.fullmatch(
                    r'set\s+--\s+"\$@"\s+"\$ONEX_PACKAGE==\$ONEX_VERSION"', text
                ):
                    return False
                has_package = True
            elif building and command[0] == "shift":
                return False
            elif building and command[:3] == ["if", "!", "run_with_bar"]:
                return has_package and bool(
                    re.fullmatch(
                        r'if\s+!\s+run_with_bar\s+\d+\s+\d+\s+"\$UV"\s+"\$@"\s*;\s*then',
                        text,
                    )
                )
    return False


def _index_flags(tokens: list[str]) -> list[tuple[str, str]]:
    """Every index or package-source flag with its value, as `flag value` or `flag=value`.

    The short forms -i and -f (also attached, as in -ihttps://...) count only in an install
    command or a `set --` that builds one, so a `[ -f file ]` test is not a find-links flag.
    """
    pairs: list[tuple[str, str]] = []
    for segment in _commands(tokens):
        short = _is_install(segment) or segment[0] == "set"
        i = 0
        while i < len(segment):
            token = segment[i]
            if short and token in _SHORT_INDEX_FLAGS:
                pairs.append((token, segment[i + 1] if i + 1 < len(segment) else ""))
                i += 2
                continue
            if short and token[:2] in _SHORT_INDEX_FLAGS and len(token) > 2:
                pairs.append((token[:2], token[2:]))
                i += 1
                continue
            if token in _INDEX_FLAGS:
                pairs.append((token, segment[i + 1] if i + 1 < len(segment) else ""))
                i += 2
                continue
            flag, _, value = token.partition("=")
            if value and flag in _INDEX_FLAGS:
                pairs.append((flag, value))
            i += 1
    return pairs


def _refused_source(flag: str, value: str) -> bool:
    """--index-strategy and --config-file are always refused; find-links only from a plain variable."""
    if flag in ("--index-strategy", "--config-file"):
        return True
    if flag in ("--find-links", "-f"):
        return _VARIABLE_VALUE.match(value) is None
    return value not in PYPI_INDEXES


def verify_installer(
    manifest: ModelReleaseCandidateManifest, script: str
) -> list[ModelReleaseCandidateFinding]:
    findings: list[ModelReleaseCandidateFinding] = []
    installer = manifest.installer
    if installer is None:
        return [
            _finding(
                K.INSTALLER_MISSING_FROM_MANIFEST,
                "installer",
                "the manifest pins no installer sha256",
            )
        ]

    actual = hashlib.sha256(script.encode("utf-8")).hexdigest()
    if actual != installer.sha256:
        findings.append(
            _finding(
                K.INSTALLER_SHA256,
                "installer",
                f"{actual}, manifest {installer.sha256}",
            )
        )

    lines = _logical_lines(script)
    if not _has_installer_command(lines):
        findings.append(
            _finding(
                K.INSTALLER_COMMAND,
                "installer",
                "the script must invoke main and run the rendered uv tool install",
            )
        )
    packages: list[str] = []
    versions: list[str] = []
    for _n, text in lines:
        for segment in _segments(_tokens(text)):
            packages.extend(_assignments(segment, "ONEX_PACKAGE"))
            versions.extend(_assignments(segment, "ONEX_VERSION"))

    if len(packages) != 1 or (
        packages and _normalize(packages[0]) != _normalize(installer.package)
    ):
        findings.append(
            _finding(
                K.INSTALLER_PACKAGE,
                "ONEX_PACKAGE",
                f"{', '.join(packages) or 'none'}, manifest {installer.package}",
            )
        )

    expected_version = next(
        (
            dist.version
            for dist in manifest.distributions
            if _normalize(dist.name) == _normalize(installer.package)
        ),
        None,
    )
    if expected_version is None:
        findings.append(
            _finding(
                K.INSTALLER_PACKAGE,
                installer.package,
                "the manifest pins an installer package it does not list",
            )
        )
    else:
        for version in versions:
            # Empty follows the index. Runtime assignments read the index or --version.
            if version and not version.startswith("$") and version != expected_version:
                findings.append(
                    _finding(
                        K.DISTRIBUTION_VERSION,
                        "ONEX_VERSION",
                        f"{version}, manifest {expected_version}",
                    )
                )

    for n, text in lines:
        for flag, value in _index_flags(_tokens(text)):
            if _refused_source(flag, value):
                findings.append(
                    _finding(K.INSTALLER_INDEX, f"line {n}", f"{flag} {value}: {text}")
                )

        for match in _INDEX_VARIABLE.finditer(text):
            name, value = match.group(1), match.group(2)
            clean = value.strip("\"'")
            allowed = (
                name
                in {
                    "UV_INDEX_URL",
                    "UV_DEFAULT_INDEX",
                    "UV_INDEX",
                    "PIP_INDEX_URL",
                }
                and clean in PYPI_INDEXES
            )
            if not allowed:
                findings.append(
                    _finding(
                        K.INSTALLER_INDEX,
                        f"line {n}",
                        f"{name}={value}: {text}",
                    )
                )

        for match in _BUILD_VARIABLE.finditer(text):
            findings.append(
                _finding(
                    K.INSTALLER_BUILD,
                    f"line {n}",
                    f"{match.group(1)}={match.group(2)}: {text}",
                )
            )

        if _cannot_use_no_build(_tokens(text)):
            findings.append(_finding(K.INSTALLER_BUILD, f"line {n}", text))
        for segment in _commands(_tokens(text)):
            if _is_install(segment) and not any(
                token in _NO_BUILD_TOKENS for token in segment
            ):
                findings.append(_finding(K.INSTALLER_BUILD, f"line {n}", text))

    return findings
