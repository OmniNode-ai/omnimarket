# SPDX-License-Identifier: MIT
"""The delegation forwarder reads its source models from the shared models package."""

from __future__ import annotations

import importlib.util

import omnimarket.nodes.node_delegation_cloud_forward_effect.handlers.handler_delegation_cloud_forward as handler


def test_source_models_live_in_the_shared_models_package() -> None:
    from omnimarket.models import model_hook_cloud_forward as shared

    assert handler.ModelSourceRead is shared.ModelSourceRead


def test_the_hook_forwarder_no_longer_owns_the_source_models() -> None:
    old = "omnimarket.nodes.node_hook_cloud_forward_effect.models.model_hook_cloud_forward"
    assert importlib.util.find_spec(old) is None
