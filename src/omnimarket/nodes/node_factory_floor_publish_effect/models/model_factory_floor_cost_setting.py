# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Validate the complete publisher document before a cost timeout is written."""

from __future__ import annotations

from collections.abc import Callable

import yaml
from pydantic import field_validator

from omnimarket.nodes.node_factory_floor_publish_effect.models.model_factory_floor_publish import (
    ModelFactoryFloorPublishOverlay,
    ModelFactoryFloorPublishRuntime,
    ModelPublishLimits,
    PublishLimitBoundError,
    PublishLimitMissingError,
)


def bind_cost_setting(
    read_runtime: Callable[[], ModelFactoryFloorPublishRuntime],
    deadline_ms: Callable[[str], int],
) -> type[ModelFactoryFloorPublishOverlay]:
    """Resolve both deadlines on each write, without reading files at import time."""

    class ModelFactoryFloorCostSetting(ModelFactoryFloorPublishOverlay):
        """The store retains the original JSON, so timeouts must already be integers."""

        @field_validator("limits", mode="before")
        @classmethod
        def _strict_limits(cls, value: object) -> ModelPublishLimits:
            limits = ModelPublishLimits.model_validate(value, strict=True)
            try:
                runtime = read_runtime().with_limits(limits)
                step = next(
                    (s for s in runtime.steps if s.name == "cost_throughput"), None
                )
                if step is None or not step.module:
                    raise ValueError("cost_throughput must declare its module")
                if step.seconds * 1000 <= deadline_ms(step.module):
                    raise ValueError(
                        "cost_throughput must outlast its declared timeout"
                    )
            except (PublishLimitBoundError, PublishLimitMissingError) as exc:
                raise ValueError(str(exc)) from exc
            except (ImportError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
                raise ValueError(
                    "cannot read the cost_throughput publishing contracts"
                ) from exc
            return limits

    return ModelFactoryFloorCostSetting
