# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Bind red-facts to the exact gateway observation and forget diagnostic fields."""

import pytest
from pydantic import JsonValue

from omnimarket.models.scm import (
    EnumScmLocalRead,
    ModelScmLocalReadRequest,
    ModelScmLocalReadResult,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    read_red_facts,
)

pytestmark = pytest.mark.unit


class _Read:
    def __init__(self, head: str) -> None:
        self.head = head
        self.calls = 0

    def handle(self, request: ModelScmLocalReadRequest) -> ModelScmLocalReadResult:
        assert request.read == EnumScmLocalRead.RED_FACTS
        self.calls += 1
        pr: dict[str, JsonValue] = {
            "repo": request.repo,
            "pr_number": request.pr_number,
            "head_sha": self.head,
        }
        record: dict[str, JsonValue] = {
            **pr,
            "check": "CI",
            "job_id": 12,
            "digest_kind": "junit",
            "digest_lines": ["omitted"],
            "cache_path": "omitted",
        }
        return ModelScmLocalReadResult(
            read=request.read,
            repo=request.repo,
            pr_number=request.pr_number,
            answered=True,
            source="watcher",
            result={**pr, "status": "found", "records": [record]},
        )


def test_old_records_lack_a_verdict_and_cannot_expose_log_text() -> None:
    port = _Read("a" * 40)
    result = read_red_facts(port, "org/project", 9, port.head)
    assert port.calls == 1
    assert result.records[0].outcome is None
    assert "omitted" not in result.model_dump_json()


def test_other_heads_refused() -> None:
    with pytest.raises(ValueError, match="red_facts_mismatch"):
        read_red_facts(_Read("b" * 40), "org/project", 9, "a" * 40)
