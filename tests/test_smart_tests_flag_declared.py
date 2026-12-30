# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CI reads the smart-tests flag by the name and scope an overlay declares it (OMN-26424, AC4).

The declaration is the line `OmniNode-ai/omnimarket ENABLE_SMART_TESTS=true` of the declared_settings register's
declared_repo_variables list. The register itself is not in this repository, so the declared line is spelled here as the
contract and the workflow is judged against it: every `vars.<NAME>` read of the smart-tests flag in ci.yml carries exactly
the declared name, and the undeclared-read check refuses a read under any other name.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from omnimarket.nodes.node_undeclared_read_check_compute.handlers import (
    HandlerUndeclaredReadCheck,
)
from omnimarket.nodes.node_undeclared_read_check_compute.models import (
    ModelUndeclaredReadCheckRequest,
)

pytestmark = pytest.mark.unit

DECLARED_LINE = "OmniNode-ai/omnimarket ENABLE_SMART_TESTS=true"
DECLARED_NAME = DECLARED_LINE.split(" ", 1)[1].split("=", 1)[0]
REGISTER = {"schema_version": 1, "declared_repo_variables": [DECLARED_LINE]}
CI_YML = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def _judge(added: str):
    path = ".github/workflows/ci.yml"
    text = (
        f"diff --git a/{path} b/{path}\nindex 1111111..2222222 100644\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -10,0 +10,1 @@ jobs:\n+{added}\n"
    )
    return HandlerUndeclaredReadCheck().handle(
        ModelUndeclaredReadCheckRequest(
            diff_text=text, overlay_documents={"declared_settings": REGISTER}
        )
    )


def _smart_flag_reads() -> list[str]:
    return re.findall(r"vars\.([A-Z0-9_]*SMART[A-Z0-9_]*)", CI_YML.read_text())


def test_ci_reads_the_smart_tests_flag_at_least_once() -> None:
    """Positive control: the scan finds reads, so the equality below is not over an empty list."""
    assert len(_smart_flag_reads()) >= 5


def test_every_smart_flag_read_in_ci_uses_the_declared_name() -> None:
    assert set(_smart_flag_reads()) == {DECLARED_NAME}


def test_the_declared_name_is_admitted_by_the_undeclared_read_check() -> None:
    result = _judge(f"        if: vars.{DECLARED_NAME} == 'true'")
    assert len(result.reads) == 1
    assert not result.refused


@pytest.mark.parametrize("wrong", ["ENABLE_SMART_TEST", "SMART_TESTS_ENABLED"])
def test_a_read_under_another_name_is_refused(wrong: str) -> None:
    assert _judge(f"        if: vars.{wrong} == 'true'").refused
