# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The callers' pin policy: the public ones in the contract, the private ones in a setting.

The public callers are contract data of node_receipt_gate_pin_advance_compute.
That node is pure and reads no file, so the effect step, which may, loads the
data and passes it in the planning request (OMN-20134). A private caller is
named in no file: it is read from the ``private_callers`` setting of the compute
node's overlay in the settings store, and an absent setting is said, never taken
as "there are none" in silence (OMN-28193). A declared store that does not
answer raises, so the trigger is dead-lettered and nothing is half advanced.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import resources

import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.models.model_receipt_gate_pin_advance import (
    ModelReceiptGatePinPolicy,
)
from omnimarket.models.overlay_documents.model_receipt_gate_private_callers_overlay import (
    ModelReceiptGatePrivateCallersOverlay,
)
from omnimarket.nodes.node_receipt_gate_pin_advance_effect.models import (
    ModelLoadedPinPolicy,
)

_COMPUTE_NODE = "node_receipt_gate_pin_advance_compute"
_COMPUTE_PACKAGE = f"omnimarket.nodes.{_COMPUTE_NODE}"
_POLICY_KEY = "receipt_gate_pin_policy"
_SETTING = f"{_COMPUTE_NODE}.private_callers"


def load_contract_pin_policy() -> ModelReceiptGatePinPolicy:
    """The ``receipt_gate_pin_policy`` block of the compute node's contract."""
    text = (
        resources.files(_COMPUTE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    )
    return ModelReceiptGatePinPolicy.model_validate(yaml.safe_load(text)[_POLICY_KEY])


def load_pin_policy(
    *,
    store: ProtocolOverlayStore | None = None,
    environ: Mapping[str, str] | None = None,
) -> ModelLoadedPinPolicy:
    """The contract's callers plus the stored private ones."""
    policy = load_contract_pin_policy()
    try:
        stored = load_store_setting(
            _COMPUTE_NODE,
            ModelReceiptGatePrivateCallersOverlay,
            environ,
            store=store,
        ).private_callers
    except NodeOverlayNotFoundError:
        stored = ()
    if not stored:
        return ModelLoadedPinPolicy(
            policy=policy,
            private_callers_note=(
                f"setting {_SETTING} is absent: only the callers declared in the "
                "contract are advanced"
            ),
        )
    merged = {
        **policy.model_dump(mode="json"),
        "callers": [c.model_dump(mode="json") for c in (*policy.callers, *stored)],
    }
    return ModelLoadedPinPolicy(policy=ModelReceiptGatePinPolicy.model_validate(merged))
