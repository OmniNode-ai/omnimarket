# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How ``onex cloud`` prints what a gateway receipt says about a failed run."""

from __future__ import annotations

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt


def failure_attribution_lines(
    receipt: ModelCloudDelegationReceipt,
) -> tuple[str, ...]:
    """The gateway's typed explanation of a failed run, as printable lines.

    OMN-17372. A keyless customer's delegation is refused by name, with a
    stable code, before any provider is contacted; a provider outage is a
    different situation with a different correct response. Until the gateway
    carried the attribution both rendered here as the same two words, so this
    prints whichever of the four fields the gateway actually supplied and
    invents nothing for the ones it did not. ``code`` leads because it is the
    field a script routes on.
    """
    labelled = (
        ("code", receipt.terminal_failure_code),
        ("class", receipt.terminal_failure_class),
        ("reason", receipt.terminal_failure_reason),
        ("do", receipt.terminal_remediation),
    )
    return tuple(
        f"{label:>8}: {value}" for label, value in labelled if value is not None
    )
