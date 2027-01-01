# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why the arm decision withheld a green head on its ledger or goal facts (OMN-20866)."""

from __future__ import annotations

from enum import StrEnum


class EnumPrLandingWithheldReason(StrEnum):
    """One code per gate fact that stops an arm; the transition names it."""

    # The active lane no longer permits this mutation for the repository.
    MUTATION_NOT_AUTHORIZED = "mutation_not_authorized"
    # Retired (OMN-28628): no HOLD row withholds any more. Kept so a result
    # published before the change still validates.
    LEDGER_HOLD_IN_FORCE = "ledger_hold_in_force"
    # A grant: a PR into main of an operator-gated repository (OMN-28628).
    GRANT_REQUIRED = "grant_required"
    # The ledger projection could not be read, or has not moved within its bound.
    LEDGER_HOLDS_UNKNOWN = "ledger_holds_unknown"
    # A lab-proof repository's head has no PASS lab proof.
    LAB_PASS_MISSING = "lab_pass_missing"
    # The lab proof projection could not be read.
    LAB_PASS_UNKNOWN = "lab_pass_unknown"
    # The goal-scope rule keeps the PR out (OMN-20866).
    GOAL_HELD = "goal_held"
    # No usable goal judgment of this head: missing, of another subject, from
    # the future or older than its bound.
    GOAL_UNKNOWN = "goal_unknown"
    # The one-target window is open for another change (OMN-28609). Named only by
    # the failure reason of its own; a gate_withheld event may not carry it.
    WINDOW_NOT_THIS_CHANGE = "window_not_this_change"
    # The window dispatch ended without a request.
    WINDOW_UNSENT = "window_unsent"
    # The authority that holds the judgment could not be read (OMN-20866).
    GOAL_UNREADABLE = "goal_unreadable"
    # The judgment the command was made from is no longer the newest one.
    GOAL_REPLACED = "goal_replaced"


__all__: list[str] = ["EnumPrLandingWithheldReason"]
