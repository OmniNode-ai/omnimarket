# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19998: a dod_evidence command that binds two test modules gives a space-separated selector.

The contracts are valid; the reader refused them as ``test-selector-not-a-test-id``. A space
list of pytest node ids is admitted; options, shell separators and substitutions stay refused.
"""

from __future__ import annotations

import pytest

from omnimarket.models.dod_closeout_sweep import ModelBindingCheck
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_binding_rules import (
    refusal_of,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)

pytestmark = pytest.mark.unit


def _refusal(selector: str) -> str | None:
    check = ModelBindingCheck(
        label="AC1",
        kind="test",
        expect="passes",
        selector=selector,
        repo="omnimarket",
        ref="origin/dev",
    )
    return refusal_of(check, load_scope_overlay())


@pytest.mark.parametrize(
    "selector",
    [
        "tests/test_a.py tests/test_b.py",
        "tests/test_a.py::test_x tests/test_b.py::test_y",
        "tests/test_a.py tests/test_b.py::test_y[p1] tests/test_c.py",
    ],
)
def test_a_space_list_of_node_ids_is_admitted(selector: str) -> None:
    assert _refusal(selector) is None


@pytest.mark.parametrize(
    "selector",
    [
        "tests/test_a.py -k foo",
        "tests/test_a.py tests/test_b.py -k foo",
        "tests/test_a.py; tests/test_b.py",
        "tests/test_a.py ; rm tests/test_b.py",
        "tests/test_a.py && tests/test_b.py",
        "tests/test_a.py $(id)",
        "tests/test_a.py `id`",
        "tests/test_a.py | tests/test_b.py",
        "tests/test_a.py\ntests/test_b.py",
        "tests/test_a.py  tests/test_b.py",
    ],
)
def test_options_separators_and_substitution_stay_refused(selector: str) -> None:
    assert _refusal(selector) == "test-selector-not-a-test-id"
