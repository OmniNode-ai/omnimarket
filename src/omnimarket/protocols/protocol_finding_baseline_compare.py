# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The comparison of findings with a shrink-only list, as a ratchet depends on it (OMN-27106).

omnibase_core's ``HandlerFindingBaseline`` is the implementation; a composition root registers it under this name.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from omnibase_core.models.finding_baseline.model_finding_baseline import (
    ModelFindingBaseline,
)
from omnibase_core.models.finding_baseline.model_finding_baseline_comparison import (
    ModelFindingBaselineComparison,
)
from omnibase_core.models.finding_baseline.model_finding_baseline_entry import (
    ModelFindingBaselineEntry,
)
from omnibase_core.models.finding_baseline.model_finding_baseline_scope import (
    ModelFindingBaselineScope,
)
from omnibase_core.models.finding_baseline.model_finding_baseline_shrink import (
    ModelFindingBaselineShrink,
)
from omnibase_core.models.finding_baseline.model_source_finding import (
    ModelSourceFinding,
)


class ProtocolFindingBaselineCompare(Protocol):
    """Compare, shrink, create and render one list document."""

    def compare(
        self,
        findings: Sequence[ModelSourceFinding],
        entries: Sequence[ModelFindingBaselineEntry],
        scope: ModelFindingBaselineScope,
    ) -> ModelFindingBaselineComparison: ...

    def shrink(
        self,
        findings: Sequence[ModelSourceFinding],
        entries: Sequence[ModelFindingBaselineEntry],
        scope: ModelFindingBaselineScope,
    ) -> ModelFindingBaselineShrink: ...

    def create(
        self, hook_id: str, findings: Sequence[ModelSourceFinding]
    ) -> ModelFindingBaseline: ...

    def render(self, baseline: ModelFindingBaseline) -> str: ...


# The key the implementation is registered and resolved under.
FINDING_BASELINE_COMPARE: type[Any] = ProtocolFindingBaselineCompare
