# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract topic reads parse with libyaml's loader, not the pure-Python one (OMN-24052).

A handler module that resolves its topics from its node contract at import parses that contract on the
runtime's event loop. The pure-Python loader held the loop 1.24 s on a 4-core runner during the composed
boot check, over its 1 s bound. The shared libyaml loader (``omnimarket.handlers.libyaml_loader``) reads
the same document about ten times faster.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.contract_topics import (
    contract_publish_topics,
    contract_subscribe_topics,
)

pytestmark = pytest.mark.unit

_CONTRACT = """\
event_bus:
  subscribe_topics:
    - onex.cmd.omnimarket.example-requested.v1
  publish_topics:
    - onex.evt.omnimarket.example-completed.v1
"""


@pytest.fixture
def contract(tmp_path: Path) -> Path:
    path = tmp_path / "contract.yaml"
    path.write_text(_CONTRACT, encoding="utf-8")
    return path


def test_topics_are_read_without_the_pure_python_loader(
    contract: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("yaml.safe_load parses with the pure-Python loader")

    monkeypatch.setattr(yaml, "safe_load", refuse)
    assert contract_publish_topics(contract) == (
        "onex.evt.omnimarket.example-completed.v1",
    )
    assert contract_subscribe_topics(contract) == (
        "onex.cmd.omnimarket.example-requested.v1",
    )


def test_a_contract_that_is_not_a_mapping_is_still_refused_positive_control(
    tmp_path: Path,
) -> None:
    path = tmp_path / "contract.yaml"
    path.write_text("- not\n- a mapping\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must contain a mapping"):
        contract_publish_topics(path)
