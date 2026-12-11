# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A local-gate run must not leave the clone-refresh default in the process.

``apply_execution_audience_defaults`` does ``os.environ.setdefault`` for the
local Done gate, so any test that drives ``EvidenceCollector.collect`` with that
audience sets ``DOD_VERIFY_REFRESH_PRODUCT_CLONE=1`` for every later test in the
same pytest process. In a CI split that fast-forwarded the deliberately stale
clone of ``test_omn_16846_product_clone_freshness`` to FRESH and failed four of
its tests. The package conftest restores the variable around every test.
"""

from __future__ import annotations

import os

import pytest

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    apply_execution_audience_defaults,
)

pytestmark = pytest.mark.unit

_ENV = "DOD_VERIFY_REFRESH_PRODUCT_CLONE"


def test_a_local_gate_run_sets_the_refresh_default_in_its_own_process() -> None:
    apply_execution_audience_defaults(EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE)

    assert os.environ[_ENV] == "1"


def test_the_next_test_does_not_inherit_the_refresh_default() -> None:
    assert _ENV not in os.environ
