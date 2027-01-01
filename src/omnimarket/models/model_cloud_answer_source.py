# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who answered a cloud task and with whose key, as the receipt names it."""

from __future__ import annotations

from pydantic import BaseModel


class ModelCloudAnswerSource(BaseModel):
    """The part of a receipt that says where its answer came from."""

    # OMN-18196 / OMN-18079: the provenance of the call that answered.
    #
    # ``credential_source`` is the one fact that distinguishes a run on the
    # customer's OWN registered provider key from one served by a house
    # credential: ``customer_key``, ``house``, or ``none`` for a call that ran
    # with no credential attached. Axiom 9 forbids a customer route binding a
    # house credential, and a model name cannot witness that -- the same model
    # is reachable on both -- so the gateway stamps this from the resolution
    # the effect boundary actually performed.
    #
    # Typed as ``str`` rather than an enum ON PURPOSE, here and only here. This
    # is a client read model for a CLI installed on customer laptops and
    # upgraded on the customer's schedule. A closed enum would make the next
    # value the server learns to emit a parse failure on every installed copy
    # at once, which is the same server-improvement-becomes-client-outage this
    # module's ``extra="ignore"`` exists to prevent. Callers compare against
    # the three known strings and treat anything else as unrecognised.
    #
    # Defaulted so a receipt from a gateway that predates it still parses: a
    # client that refuses to read an older server's receipt turns a missing
    # explanation into no receipt at all. Same discipline as the four
    # ``terminal_failure_*`` fields below.
    credential_source: str | None = None
    # OMN-28703: whether the person's own connected computer answered and which one, or that it was
    # away and another model answered. Absent on a gateway that predates them.
    answering_backend: str | None = None
    target_runtime_id: str | None = None
    own_machine_away: str | None = None


__all__ = ["ModelCloudAnswerSource"]
