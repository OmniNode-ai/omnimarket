# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28737 AC10: the name check of a computer's report, reached as its node's contract names it.

The rules themselves are in ``test_omn28737_computer_providers``. This one fails when the
contract names another handler or other models than the ones that check a report."""

from __future__ import annotations

from importlib import import_module
from importlib.resources import files

import pytest
import yaml

pytestmark = pytest.mark.unit


def _named(path: str) -> type:
    module, _, name = path.rpartition(".")
    found = getattr(import_module(module), name)
    assert isinstance(found, type)
    return found


@pytest.mark.parametrize(
    ("name", "to_send"),
    [
        ("vendor/model-7b", "vendor/model-7b"),
        ("/srv/models/model-7b.gguf", "model-7b.gguf"),
        ("192.0.2.7:8000", None),
    ],
)
def test_the_contract_leads_to_the_name_that_may_go_up(
    name: str, to_send: str | None
) -> None:
    text = files("omnimarket.nodes.node_computer_names_compute").joinpath(
        "contract.yaml"
    )
    handler = yaml.safe_load(text.read_text(encoding="utf-8"))["handler"]
    check = _named(f"{handler['module']}.{handler['class']}")()

    answer = check.handle(_named(handler["input_model"])(name=name))

    assert type(answer) is _named(handler["output_model"])
    assert answer.name == to_send
