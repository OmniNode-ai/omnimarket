# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fixture-row refusal of the work-ledger writer (OMN-28426).

Problem (fact). On 2026-12-26 tests run as scripts wrote rows under fixture tickets into the
live work ledger: the writer checked no ticket number and no principal.

Rule. The writer refuses a payload, before its lock and with nothing appended, when a row

* names in a ``ticket=`` or ``existing=`` cell a ticket number inside the declared fixture
  range, whoever sends it; or
* declares ``delegation=na:sandbox-fixture`` and its principal is not a declared sandbox.

Only declared cells are read. A row whose free text mentions either spelling is not refused.
The range and the sandbox principals are the ``fixture_rows`` section of the writer node's
contract.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from importlib import resources

import yaml

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.handlers.ledger_accounting_cells import accounting_cells
from omnimarket.models.model_ledger_fixture_row_policy import (
    ModelLedgerFixtureRowPolicy,
)

ERROR_NAME = "LEDGER-FIXTURE-ROW-REFUSED"
SANDBOX_MARKER = ("delegation", "na:sandbox-fixture")
_TICKET_KEYS = ("ticket", "existing")
_TICKET_NUMBER = re.compile(r"\bOMN-(\d+)", re.IGNORECASE)
# A later word of a ticket cell that still belongs to its list of tickets.
_TICKET_LIST_WORD = re.compile(r"(?:OMN-\d+|,)+", re.IGNORECASE)


def load_fixture_row_policy() -> ModelLedgerFixtureRowPolicy:
    """The writer contract's ``fixture_rows`` section; an absent section fails to load."""
    # Anchored on the root package: anchoring on the node package imports the writer handler,
    # which imports this module, and the first import of this module would fail.
    contract = yaml.safe_load(
        resources.files("omnimarket")
        .joinpath("nodes/node_work_ledger_append_effect/contract.yaml")
        .read_text(encoding="utf-8")
    )
    return ModelLedgerFixtureRowPolicy.model_validate(contract.get("fixture_rows"))


# Read once from the packaged contract: a writer built without a policy still refuses.
DECLARED_FIXTURE_ROW_POLICY = load_fixture_row_policy()


def _listed_numbers(value: str) -> Iterator[int]:
    """The ticket numbers a cell lists: its first word, then each word that only lists more.

    The first other word starts the prose, and nothing from there on is read.
    """
    for position, word in enumerate(value.split()):
        if position and not _TICKET_LIST_WORD.fullmatch(word):
            return
        yield from (int(number) for number in _TICKET_NUMBER.findall(word))


def _row_reason(
    line: str, principal: str, policy: ModelLedgerFixtureRowPolicy
) -> str | None:
    row = grammar.parse_row(line)
    if row is None:
        return None
    for key in _TICKET_KEYS:
        for value in row.fields.get(key, []):
            for number in _listed_numbers(value):
                if policy.ticket_number_min <= number <= policy.ticket_number_max:
                    return (
                        f"{key}=OMN-{number} is in the fixture range "
                        f"OMN-{policy.ticket_number_min} to "
                        f"OMN-{policy.ticket_number_max}"
                    )
    if SANDBOX_MARKER in accounting_cells(line) and (
        principal not in policy.sandbox_principals
    ):
        return (
            f"{'='.join(SANDBOX_MARKER)} comes from {principal}, "
            "which is not a declared sandbox"
        )
    return None


def fixture_row_refusal(
    rows: str, principal: str, policy: ModelLedgerFixtureRowPolicy
) -> str | None:
    """The named refusal of the first fixture row in ``rows``, or None."""
    row_number = 0
    for line in rows.splitlines():
        if grammar.parse_row(line) is None:
            continue
        row_number += 1
        reason = _row_reason(line, principal, policy)
        if reason is not None:
            return f"{ERROR_NAME}: row {row_number}: {reason}; nothing was appended"
    return None
