# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Name the declared external tool a command check needs and the host lacks (OMN-28460).

A check whose program is not on the machine was never run, so it is not a finding
about the product. The tool is looked up here, on the search path the check would
have used; the command's output is never read. The caller passes the declared
tools, the ``missing_tool.external_tools`` list of this node's ``contract.yaml``.
"""

from __future__ import annotations

import re
import shlex
import shutil
from collections.abc import Collection

__all__ = ["missing_declared_tool"]

_KEYWORDS = frozenset(
    {"if", "then", "else", "elif", "do", "while", "until", "!", "time", "{"}
)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_PUNCTUATION = "();<>|&\n"
_PUNCTUATION_CHARS = frozenset(_PUNCTUATION)
_COMMENT_LINE = re.compile(r"(?m)^[ \t]*#.*$")
_SHELL_NOT_FOUND = 127


def missing_declared_tool(
    command: str,
    *,
    declared_tools: Collection[str],
    search_path: str | None,
    exit_code: int | None,
) -> str | None:
    """The declared tool ``command`` needs that ``search_path`` does not hold.

    ``exit_code`` is None when the command was never started because its first
    word is no program; only that word is looked at. A shell that answered 127
    did not find some program, so every command word is looked up. Any other
    exit code is the command's own answer and returns None.
    """
    if exit_code is not None and exit_code != _SHELL_NOT_FOUND:
        return None

    lexer = shlex.shlex(
        _COMMENT_LINE.sub("", command.replace("\\\n", " ")),
        posix=True,
        punctuation_chars=_PUNCTUATION,
    )
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None

    def _missing(name: str) -> bool:
        return name in declared_tools and shutil.which(name, path=search_path) is None

    if exit_code is None:
        for token in tokens:
            if token and all(char in _PUNCTUATION_CHARS for char in token):
                return None
            if _ASSIGNMENT.match(token):
                continue
            return token if _missing(token) else None
        return None

    expect_command = True
    skip_next_word = False
    for token in tokens:
        if skip_next_word:
            skip_next_word = False
            continue
        if token and all(char in _PUNCTUATION_CHARS for char in token):
            if "<" in token or ">" in token:
                skip_next_word = True
                expect_command = False
            else:
                expect_command = True
            continue
        if not expect_command:
            continue
        if _ASSIGNMENT.match(token):
            continue
        if token in _KEYWORDS:
            continue
        expect_command = False
        if _missing(token):
            return token
    return None
