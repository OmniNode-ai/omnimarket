# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ask done-check request models live in the shared models package.

The effect's models package re-exports them, so both import paths name the
same classes (OMN-27026).
"""

from omnimarket.models import model_ask_done_check_request as shared
from omnimarket.nodes.node_ask_done_check_effect import models as effect_models


def test_effect_models_reexport_shared_request_models() -> None:
    assert effect_models.ModelAskDoneCheckRequest is shared.ModelAskDoneCheckRequest
    assert effect_models.ModelAskToCheck is shared.ModelAskToCheck
