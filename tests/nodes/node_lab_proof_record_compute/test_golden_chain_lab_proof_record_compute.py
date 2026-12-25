# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve the packaged Lab proof record contract and run its handler through it."""

from __future__ import annotations

import importlib
from importlib.resources import files

import pytest
import yaml

pytestmark = pytest.mark.unit

NAME = "node_lab_proof_record_compute"


def test_golden_chain_lab_proof_record_compute() -> None:
    contract = yaml.safe_load(
        files(f"omnimarket.nodes.{NAME}").joinpath("contract.yaml").read_text()
    )
    assert contract["name"] == NAME
    assert contract["node_type"] == "compute"

    (entry,) = contract["handler_routing"]["handlers"]
    handler_type = getattr(
        importlib.import_module(entry["handler"]["module"]), entry["handler"]["name"]
    )
    input_module, _, input_name = entry["input_model"].rpartition(".")
    output_module, _, output_name = entry["output_model"].rpartition(".")
    request_type = getattr(importlib.import_module(input_module), input_name)
    result_type = getattr(importlib.import_module(output_module), output_name)

    result = handler_type().handle(request_type(operation="check", head="a" * 40))
    assert isinstance(result, result_type)
    assert result.code == 65
    assert "holds no Lab proof record" in result.stderr
