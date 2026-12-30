# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The golden delegation command declares the house tenant (OMN-26044).

The delegation terminal writer refuses a terminal with no declared, registry
resolved tenant (OMN-20651), and takes the request's tenant, else the runtime's.
The stability lane's runtimes declared none, so every golden case read
"no tenant_id declared and resolved" and the lab check could not pass. The
corpus is the platform's own workload, so its commands declare the house
tenant themselves and no longer depend on how a runtime is configured.
"""

from __future__ import annotations

import pytest

from omnimarket.projection.tenant_isolation import HOUSE_TENANT_SLUG
from tests.delegation_golden.corpus_loader import ModelCorpusCase, load_corpus
from tests.delegation_golden.runner import _command_payload

_CORPUS = load_corpus()


@pytest.mark.unit
@pytest.mark.parametrize("case", list(_CORPUS.integration_cases()), ids=lambda c: c.id)
def test_every_integration_command_declares_the_house_tenant(
    case: ModelCorpusCase,
) -> None:
    payload = _command_payload(case, "00000000-0000-4000-8000-000000000001")
    assert payload["tenant_id"] == HOUSE_TENANT_SLUG
