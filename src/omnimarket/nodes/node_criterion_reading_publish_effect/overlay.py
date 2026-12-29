# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored setting of node_criterion_reading_publish_effect: whether the control fields are sent (OMN-28328).

The record ``node_criterion_reading_publish_effect`` of the injected settings store holds ``send_control_fields``, a
boolean. A projection writer and a reader that predate the fields refuse them, so it is set only after both are
installed. No value lives in code or in the contract and no environment variable stands in: an absent, false or
unreadable setting means the fields are not sent, and the publisher's answer names which.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError

NODE_NAME = "node_criterion_reading_publish_effect"


class ModelCriterionReadingPublishOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    send_control_fields: bool = Field(
        strict=True,
        description="Whether the publisher sends control_command, control_line and refusal.",
    )


def control_fields_withheld(
    environ: Mapping[str, str], *, store: ProtocolOverlayStore | None = None
) -> str:
    """Why the control fields are not sent; empty when the stored setting says to send them."""
    try:
        setting = load_store_setting(
            NODE_NAME, ModelCriterionReadingPublishOverlay, environ, store=store
        )
    except NodeOverlayNotFoundError:
        return "setting_absent"
    except Exception as exc:  # any other failure is one fact: the setting was not read
        return f"setting_unreadable ({type(exc).__name__})"
    return "" if setting.send_control_fields else "setting_false"


__all__ = [
    "NODE_NAME",
    "ModelCriterionReadingPublishOverlay",
    "control_fields_withheld",
]
