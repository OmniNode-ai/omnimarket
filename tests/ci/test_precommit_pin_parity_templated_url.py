# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "validation"
    / "validate_precommit_pin_parity.py"
)
_spec = importlib.util.spec_from_file_location(
    "validate_precommit_pin_parity", _SCRIPT_PATH
)
assert _spec is not None
assert _spec.loader is not None
module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(module)

repo_url = module.PIN_PAIRS[0][1]
repo_substring = module.PIN_PAIRS[0][2]
templated_owner = "${{ github.server_url }}/${{ github.repository_owner }}"
sha = "a" * 40


@pytest.mark.unit
def test_templated_url_finds_pin() -> None:
    ci_text = "omnibase-core @ git+" + templated_owner + "/omnibase_core@" + sha
    assert module._find_ci_pins(ci_text, repo_substring) == [sha]


@pytest.mark.unit
def test_templated_url_other_repo_returns_empty() -> None:
    ci_text = "omnibase-core @ git+" + templated_owner + "/omnibase_other@" + sha
    assert module._find_ci_pins(ci_text, repo_substring) == []


@pytest.mark.unit
def test_literal_url_finds_pin() -> None:
    ci_text = "omnibase-core @ git+" + repo_url + "@" + sha
    assert module._find_ci_pins(ci_text, repo_substring) == [sha]
