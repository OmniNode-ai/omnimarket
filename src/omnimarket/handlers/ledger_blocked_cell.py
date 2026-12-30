# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The credential cells of a blocked or partial TERMINAL row.

Problem (fact). Lanes ended ``outcome=blocked`` on "the lane lacks <credential>" without
running the command that gets the credential, so the row recorded an assumption, not a
refusal. Nothing on the ledger refused such a row.

Rule. When ``ONEX_LEDGER_REQUIRE_BLOCKED_CELL`` names a cutover (default OFF), a TERMINAL
stamped at or after it whose ``outcome=`` is ``blocked`` or ``partial`` and whose text names a
credential-class word carries

* ``refused-by=<command that was run>`` with ``exit=<code or HTTP status>``, or
* ``needs=operator:<what>`` for a value only a person holds.

The credential words are a setting: ``ONEX_LEDGER_BLOCKED_CREDENTIAL_WORDS`` (comma separated)
overrides ``DEFAULT_CREDENTIAL_WORDS``. The refusal names the owning command.

Exempt, as for the running-path cell: a machine identity (the caller applies
``_governed_terminal_row``). A runner row that closes ``outcome=unknown`` with
``class=blocked-unstated`` is not blocked or partial, so it is never judged here.

THE HONEST LIMIT. Shape only: it cannot tell that the named command was really run.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

ENFORCE_FROM_ENV = "ONEX_LEDGER_REQUIRE_BLOCKED_CELL"
WORDS_ENV = "ONEX_LEDGER_BLOCKED_CREDENTIAL_WORDS"

JUDGED_OUTCOMES = frozenset({"blocked", "partial"})
DEFAULT_CREDENTIAL_WORDS = (
    "credential",
    "secret",
    "key",
    "token",
    "login",
    "kubeconfig",
    "kubectl",
    "workspace id",
    "signing",
    "node list",
)
OPTIONAL_CELLS = ("refused-by", "exit", "needs")
PLACEHOLDERS = frozenset({"", "-", "none", "n/a", "na", "tbd", "unknown", "x"})
_CUTOVER_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_TRUTHY = frozenset({"1", "true", "yes", "on"})
EVERY_ROW_STAMP = "0000-00-00T00:00:00Z"

SHAPE = "refused-by=<command that was run> exit=<code or HTTP status>, or needs=operator:<what>"
OWNING_COMMANDS = (
    "signed dev roll: onex run-node node_branch_deploy_command_effect "
    "--timeout 120 --input '<json>'; lab kubectl: the lab kubectl wrapper command"
)


def enforced_from(environ: Mapping[str, str] | None = None) -> str | None:
    """The cutover stamp rows are judged from, or None when the rule is off."""
    source = os.environ if environ is None else environ
    value = source.get(ENFORCE_FROM_ENV, "").strip()
    if not value:
        return None
    if value.lower() in _TRUTHY:
        return EVERY_ROW_STAMP
    return value if _CUTOVER_RE.match(value) else None


def credential_words(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The credential-class words, from the setting when it is set."""
    source = os.environ if environ is None else environ
    raw = source.get(WORDS_ENV, "").strip()
    if not raw:
        return DEFAULT_CREDENTIAL_WORDS
    return tuple(w.strip().lower() for w in raw.split(",") if w.strip())


def names_a_credential(text: str, words: tuple[str, ...]) -> str | None:
    """The first credential word ``text`` names as a whole word, or None."""
    lowered = text.lower()
    for word in words:
        if re.search(rf"(?<![a-z0-9]){re.escape(word)}s?(?![a-z0-9])", lowered):
            return word
    return None


_LEADING_KV_RE = re.compile(r"^(?:[A-Za-z][A-Za-z0-9_-]*=\S*\s*)+")


def free_text(cells: list[str], blockers: list[str]) -> str:
    """The words of a row that are not ``key=value`` cells (a cell may share its pipe field with
    leading ``key=value`` words), plus the ``blocker=`` values the runner writes."""
    parts = [_LEADING_KV_RE.sub("", cell.strip()) for cell in cells[2:]]
    return " ".join([*parts, *blockers])


def _stated(values: list[str]) -> bool:
    return any(v.strip().lower() not in PLACEHOLDERS for v in values)


def terminal_refusal(
    *,
    stamp: str,
    outcome: str | None,
    text: str,
    refused_by: list[str],
    exit_codes: list[str],
    needs: list[str],
    from_stamp: str | None,
    words: tuple[str, ...],
) -> str | None:
    """Why a TERMINAL breaks the credential-cell rule, or None."""
    if from_stamp is None or stamp < from_stamp:
        return None
    if (outcome or "").strip().lower() not in JUDGED_OUTCOMES:
        return None
    word = names_a_credential(text, words)
    if word is None:
        return None
    if any(
        v.strip().lower().startswith("operator:") and v.strip()[9:].strip()
        for v in needs
    ):
        return None
    if _stated(refused_by) and _stated(exit_codes):
        return None
    return (
        f"TERMINAL outcome={(outcome or '').strip()} names {word!r} but carries no "
        f"refused-by= with exit= or needs=operator:<what> (OMN-20872): run the command "
        f"that gets it first ({OWNING_COMMANDS}) and add {SHAPE}"
    )
