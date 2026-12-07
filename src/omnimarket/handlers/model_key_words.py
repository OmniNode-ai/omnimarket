# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The plain lines ``onex models add`` says when a key's model list refuses it (OMN-26620)."""

from __future__ import annotations

from typing import Any

from omnimarket.handlers.model_provider_labels import MODEL_LABELS


def key_check_refusal(
    provider: str, discovery: Any, *, adding: bool = True
) -> str | None:
    """Why the provider's model list refused this key, in one plain line, or ``None``.

    OMN-26620 Amendment 23 fixer f10, item 1: the provider by its label, never a typed
    code, the raw id or the provider's own text. Fixer f17, item 1: every refusal
    outcome has its own line here, so the coded form ``describe_discovery_refusal``
    keeps for machine channels never reaches a person. ``adding`` is false for a
    command that saves nothing (the default-model picker): no "Nothing was saved.".
    """
    label = MODEL_LABELS.get(provider, provider)
    fixes = {
        "rejected": f"{label} refused this key. Nothing was saved. Copy the whole key "
        "from the provider's key page, then add it again.",
        "billing": f"{label} says this account has no credit. Nothing was saved. Add "
        "credit with the provider, then add it again.",
        "refused": f"{label} refused this account. Nothing was saved. Check the "
        "account with the provider, then add it again.",
        "not_listed": f"{label} does not list {getattr(discovery, 'chosen', None)} for "
        "this key. Nothing was saved. Check the model id on the provider's model "
        "page, then add it again.",
        "no_match": f"{label} lists no model onex can use with this key. Nothing was "
        "saved. Name one with --model, then add it again.",
    }
    line = fixes.get(str(getattr(discovery, "outcome", "")))
    if line is None or adding:
        return line
    return line.replace(" Nothing was saved.", "").replace(
        "add it again.", "try again."
    )


def model_not_chosen_line(provider: str) -> str:
    """The plain line a person reads when their key has no model chosen (OMN-20844).

    OMN-26620 Amendment 23: the provider by its label and the command, never the
    internal ``BYOK_MODEL_NOT_CHOSEN`` code, which stays on the machine channel.
    """
    label = MODEL_LABELS.get(provider, provider)
    return (
        f"{label} needs you to choose the model your key runs. Nothing was saved. "
        f"Name one with onex models add {provider} --model <model id>; "
        f"{label}'s model page lists the ids."
    )


def key_was_kept(status: str) -> bool:
    """Whether :func:`add_key` keeps a key whose first test ended ``status``.

    A throttled test is no verdict on the key (OMN-21464).
    """
    return status in ("passed", "throttled")
