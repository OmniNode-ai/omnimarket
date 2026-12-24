# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway session event that binds a machine to a tenant."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

# The gateway attach request bounds a machine's name (its edge_instance_id) at the same length.
MAX_RUNTIME_ID_CHARS = 255


class ModelRuntimeSessionEvent(BaseModel):
    """The fields of a gateway session event that say which tenant a machine attached for."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    event_type: str
    session_id: str
    tenant_id: str
    edge_instance_id: str
    emitted_at: datetime
    served_models: tuple[str, ...] = ()
    # The tenant's topic prefix and login name; the machine refuses a request that does not name both.
    tenant_slug: str = ""
    principal_id: str = ""


__all__ = ["MAX_RUNTIME_ID_CHARS", "ModelRuntimeSessionEvent"]
