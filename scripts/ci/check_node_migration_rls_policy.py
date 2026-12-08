#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CI gate: a node migration that turns RLS on must create a policy in the same file (OMN-24286).

This is Rule A of omnibase_infra's ``check_migration_rls_policy_atomicity.py``,
which judges each migration file's own bytes after the sibling vendors it with
``scripts/sync-node-migrations.sh``. A file that runs ``ENABLE`` or ``FORCE ROW
LEVEL SECURITY`` on a relation and never runs ``CREATE POLICY`` on that relation
fails there even when an earlier file of the same node created the policy, so
the vendor step is refused after this repository has merged. Running the same
rule here, on every ``src/omnimarket/nodes/*/migrations/*.sql``, refuses the
file before it is pushed.

The scrub (comments and string literals blanked, dollar-quoted bodies kept) is
the sibling's, so a policy named only in prose does not count.

Exit codes: 0 = clean; 1 = at least one violation.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_NODES_GLOB = "src/omnimarket/nodes/*/migrations/*.sql"

# An SQL identifier: bare, double-quoted, or schema-qualified with either half
# spelled in either style.
_IDENT = r'(?:"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)'
_QUALIFIED = rf"(?:{_IDENT}\s*\.\s*)?{_IDENT}"

# `NO FORCE` and `DISABLE` are excluded by the negative lookahead: they turn
# enforcement OFF or narrow it, and neither can strand a relation policy-less.
_RLS_ON = re.compile(
    rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?({_QUALIFIED})\s+"
    r"(?!NO\s+FORCE)(?:ENABLE|FORCE)\s+ROW\s+LEVEL\s+SECURITY\b",
    re.IGNORECASE,
)
_CREATE_POLICY = re.compile(
    rf"\bCREATE\s+POLICY\s+{_IDENT}\s+ON\s+(?:ONLY\s+)?({_QUALIFIED})\b",
    re.IGNORECASE,
)
_DOLLAR_TAG = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


def _relation(raw: str) -> str:
    """Normalize a possibly-qualified, possibly-quoted relation name.

    The schema half is dropped on purpose. These migrations address relations
    unqualified, qualified as ``public.``, and (post-cutover) under a domain
    schema, and all three spellings name the same physical table for the
    purposes of "was a policy created for the thing whose RLS you just turned
    on". Comparing the bare name is the conservative choice: it can only make
    the gate more permissive about spelling, never about the missing policy.
    """
    tail = raw.split(".")[-1].strip()
    if tail.startswith('"') and tail.endswith('"') and len(tail) >= 2:
        tail = tail[1:-1].replace('""', '"')
    return tail.lower()


def scrub(sql: str) -> str:
    """Blank comments and string literals; record dollar-quoted block spans.

    This is not optional cleverness. Migration 0033's own header comment quotes
    the three statements that made 0032 defective, verbatim:

        --   DROP POLICY IF EXISTS tenant_isolation ON delegation_events;
        --   CREATE POLICY tenant_isolation ON delegation_events ...;

    A regex run over raw bytes reads that prose as code and reports the fixed
    file as broken. Likewise ``RAISE EXCEPTION`` messages in these migrations
    discuss ROW LEVEL SECURITY in English. Both are blanked here.

    Dollar-quoted bodies are NOT blanked -- in a ``DO $$ ... $$`` block that
    body IS the code. Only the delimiters are.
    """
    out = list(sql)
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "-" and sql.startswith("--", i):
            end = sql.find("\n", i)
            end = n if end == -1 else end
            for j in range(i, end):
                out[j] = " "
            i = end
            continue
        if ch == "/" and sql.startswith("/*", i):
            # PostgreSQL block comments nest.
            depth = 1
            j = i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth += 1
                    j += 2
                elif sql.startswith("*/", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        if ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        if ch == "$":
            opener = _DOLLAR_TAG.match(sql, i)
            if opener is not None:
                tag = opener.group(0)
                body_start = opener.end()
                close = sql.find(tag, body_start)
                if close == -1:
                    # Unterminated: treat the remainder as body rather than
                    # silently passing the file.
                    i = n
                    continue
                # Blank only the delimiters; the body is real code.
                for k in range(i, body_start):
                    out[k] = " "
                for k in range(close, close + len(tag)):
                    out[k] = " "
                i = close + len(tag)
                continue
        i += 1
    return "".join(out)


def violations_for(path: Path, sql: str) -> list[str]:
    """Rule A evaluated against one migration's scrubbed bytes."""
    text = scrub(sql)
    created = {_relation(m.group(1)) for m in _CREATE_POLICY.finditer(text)}
    found: list[str] = []
    for match in _RLS_ON.finditer(text):
        relation = _relation(match.group(1))
        if relation not in created:
            found.append(
                f"{path}: RULE A -- turns ROW LEVEL SECURITY on for {relation!r} "
                "but never CREATEs a policy on it in the same file. A relation "
                "with RLS enabled and zero policies denies every row to every "
                "non-owner principal (42501 InsufficientPrivilege). Add the "
                "CREATE POLICY at the top level of this file, with the same "
                "predicate as the policy it repeats, or do not enable RLS here."
            )
    return found


def check(root: Path) -> list[str]:
    """Violations across every node migration under ``root``."""
    found: list[str] = []
    for path in sorted(root.glob(_NODES_GLOB)):
        found.extend(violations_for(path.relative_to(root), path.read_text()))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="repository root to scan"
    )
    args = parser.parse_args(argv)
    found = check(args.root)
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
