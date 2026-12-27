# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Logic lives only in node handlers, declarations only in contracts (OMN-28642).

Each planted break is refused with its file, line, rule and canonical place; each canonical change is accepted.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelArchitectureCommit,
    ModelArchitectureFileChange,
    ModelCanonicalArchitectureCheckRequest,
    ModelCanonicalArchitectureCheckResult,
)
from omnimarket.nodes.node_canonical_architecture_check_compute.handlers.handler_canonical_architecture_check_compute import (
    HandlerCanonicalArchitectureCheckCompute,
)

pytestmark = pytest.mark.unit

NODE = "src/pkg/nodes/node_sample_compute"
POLICY = yaml.safe_load(
    (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_canonical_architecture_facts_effect/contract.yaml"
    ).read_text(encoding="utf-8")
)["config"]["architecture_facts"]["policy"]
CONTRACT = (
    "handler:\n  module: pkg.nodes.node_sample_compute.handlers.handler_sample\n"
    "  class: HandlerSample\n"
)
ROOT_CONTRACT = CONTRACT.replace("handlers.handler_sample", "handler")
HANDLER = (
    "class HandlerSample:\n    def handle(self, request):\n        return request\n"
)
HELPER = "LIMIT = 3\n\n\ndef pick(rows):\n    return rows[:LIMIT]\n"
GROWN = (
    "LIMIT = 3\n\n\ndef pick(rows):\n    rows = sorted(rows)\n    return rows[:LIMIT]\n"
)
MODEL = (
    "from pydantic import BaseModel, field_validator\n\n\nclass ModelSample(BaseModel):\n    size: int\n\n"
    '    @field_validator("size")\n    @classmethod\n    def _positive(cls, value: int) -> int:\n'
    '        if value < 1:\n            raise ValueError("size")\n        return value\n'
)
MODEL_WITH_LOGIC = (
    MODEL + "\n    def doubled(self) -> int:\n        return self.size * 2\n"
)


def _judge(
    path: str,
    head: str | None,
    *,
    base: str | None = None,
    old_path: str | None = None,
    contract: str | None = CONTRACT,
) -> ModelCanonicalArchitectureCheckResult:
    change = ModelArchitectureFileChange(
        path=path,
        old_path=old_path,
        base_text=base,
        head_text=head,
        contract_text=contract,
        base_contract_text=contract,
    )
    return HandlerCanonicalArchitectureCheckCompute().handle(
        ModelCanonicalArchitectureCheckRequest(
            changes=[change], policy=POLICY, modules={}, commits=[]
        )
    )


@pytest.mark.parametrize(
    ("path", "head", "base", "rule", "line"),
    [
        pytest.param(f"{NODE}/handlers/rules.py", HELPER, None, "helper-module", 4, id="new-helper-inside-handlers"),
        pytest.param(f"{NODE}/overlay.py", HELPER, None, "helper-module", 4, id="new-helper-beside-handlers"),
        pytest.param(f"{NODE}/handlers/handler_pick.py", HELPER, None, "helper-module", 4, id="helper-named-like-a-handler"),
        pytest.param(f"{NODE}/node.py", HELPER, None, "node-shell-logic", 4, id="logic-in-node-py"),
        pytest.param(f"{NODE}/__main__.py", HELPER, None, "node-shell-logic", 4, id="logic-in-main"),
        pytest.param(f"{NODE}/plugin.py", HELPER, None, "node-shell-logic", 4, id="logic-in-plugin"),
        pytest.param(f"{NODE}/handlers/__init__.py", HELPER, None, "node-shell-logic", 4, id="logic-in-init"),
        pytest.param(f"{NODE}/handlers/rules.py", GROWN, HELPER, "helper-module", 4, id="grown-old-helper"),
        pytest.param("src/pkg/runtime/pick.py", HELPER, None, "logic-outside-nodes", 4, id="new-shared-module"),
        pytest.param("src/pkg/handlers/handler_pick.py", HANDLER, None, "logic-outside-nodes", 2, id="new-shared-handler"),
        pytest.param("scripts/ci/pick.py", HELPER, None, "logic-outside-nodes", 4, id="new-script"),
        pytest.param("scripts/ci/pick.sh", "ls -la\n", "ls\n", "shell-script", 1, id="grown-shell-script"),
        pytest.param(f"{NODE}/models/model_sample.py", MODEL_WITH_LOGIC, None, "logic-in-data-shape", 14, id="logic-in-a-new-model"),
        pytest.param(f"{NODE}/models/model_sample.py", MODEL_WITH_LOGIC, MODEL, "logic-in-data-shape", 14, id="logic-added-to-a-model"),
        pytest.param(f"{NODE}/handlers/rules.py", "def broken(:\n", None, "unreadable-python", 1, id="python-that-does-not-parse"),
    ],
)  # fmt: skip
def test_refused(path: str, head: str, base: str | None, rule: str, line: int) -> None:
    result = _judge(path, head, base=base)
    assert result.status == "failed"
    (finding,) = result.findings
    assert (finding.path, finding.rule, finding.line) == (path, rule, line)
    assert finding.message.startswith(f"{path}:{line}: [{rule}] ")
    if rule != "unreadable-python":
        assert "/handlers/handler_<name>.py" in finding.message


def test_refused_handler_the_contract_does_not_name() -> None:
    result = _judge(f"{NODE}/handlers/handler_sample.py", HANDLER, contract="name: x\n")
    assert [f.rule for f in result.findings] == ["handler-not-in-contract"]
    assert "contract.yaml" in result.findings[0].message
    without = _judge(f"{NODE}/handlers/handler_sample.py", HANDLER, contract=None)
    assert [f.rule for f in without.findings] == ["handler-not-in-contract"]


def test_refused_handler_logic_moved_into_a_helper() -> None:
    result = _judge(
        f"{NODE}/handlers/rules.py",
        HANDLER,
        base=HANDLER,
        old_path=f"{NODE}/handlers/handler_sample.py",
    )
    assert [f.rule for f in result.findings] == ["helper-module"]
    assert result.findings[0].allowed_size == 0


def test_refused_file_that_was_gone_comes_back() -> None:
    # The merge base no longer holds the file, so nothing of it is allowed.
    assert _judge("src/pkg/utils/pick.py", None, base=HELPER).status == "passed"
    assert _judge("src/pkg/utils/pick.py", HELPER).status == "failed"


@pytest.mark.parametrize(
    ("path", "head", "base"),
    [
        pytest.param(f"{NODE}/handlers/handler_sample.py", HANDLER, None, id="new-handler"),
        pytest.param(f"{NODE}/handlers/handler_sample.py", HANDLER + HELPER, HANDLER, id="grown-handler"),
        pytest.param(f"{NODE}/contract.yaml", "name: node_sample\n", "name: x\n", id="contract-edit"),
        pytest.param(f"{NODE}/models/model_sample.py", MODEL, None, id="new-model-with-a-field-rule"),
        pytest.param("src/pkg/models/model_sample.py", "class ModelSample(BaseModel):\n    size: int\n", None, id="new-shared-model"),
        pytest.param(f"{NODE}/handlers/rules.py", HELPER, GROWN, id="shrunk-helper"),
        pytest.param(f"{NODE}/handlers/rules.py", HELPER.replace("LIMIT", "BOUND"), HELPER, id="helper-at-its-size"),
        pytest.param(f"{NODE}/handlers/rules.py", '"""Why."""\n\n# A note.\n' + HELPER, HELPER, id="comment-and-docstring"),
        pytest.param(f"{NODE}/handlers/rules.py", "LIMIT = 3\n\n\ndef pick(\n    rows,\n):\n    return rows[\n        :LIMIT\n    ]\n", HELPER, id="reformatted-helper"),
        pytest.param(f"{NODE}/handlers/rules.py", None, HELPER, id="deleted-helper"),
        pytest.param(f"{NODE}/__init__.py", 'from .handlers import HandlerSample\n\n__all__ = ["HandlerSample"]\n', None, id="declaring-init"),
        pytest.param(f"{NODE}/node.py", "class NodeSample(NodeCompute):\n    def __init__(self, container):\n        super().__init__(container)\n", None, id="declaring-node-py"),
        pytest.param("src/pkg/protocols/protocol_sample.py", "class ProtocolSample(Protocol):\n    def go(self) -> int: ...\n", None, id="new-protocol"),
        pytest.param("tests/unit/test_sample.py", HELPER, None, id="test-code"),
    ],
)  # fmt: skip
def test_accepted(path: str, head: str | None, base: str | None) -> None:
    result = _judge(path, head, base=base)
    assert (result.status, result.findings) == ("passed", [])


def test_accepted_handler_at_the_node_root() -> None:
    path = f"{NODE}/handler.py"
    assert _judge(path, HANDLER, contract=ROOT_CONTRACT).status == "passed"
    assert _judge(path, HANDLER, contract=CONTRACT).status == "failed"


def test_accepted_handler_that_inherits_its_handle_method() -> None:
    writer = (
        "from pkg.handlers import HandlerBase\n\n\nclass HandlerSample(HandlerBase):\n"
        "    def topics(self):\n        return [1]\n"
    )
    path = f"{NODE}/handlers/handler_sample.py"
    assert _judge(path, writer).status == "passed"
    assert _judge(path, writer, contract="# HandlerSample\n").status == "failed"
    assert _judge(path, writer.replace("HandlerBase", "Base")).status == "failed"


def test_refused_growth_names_both_sizes_in_syntax_nodes() -> None:
    (finding,) = _judge(f"{NODE}/handlers/rules.py", GROWN, base=HELPER).findings
    assert finding.logic_size > finding.allowed_size > 0
    grew = f"from {finding.allowed_size} to {finding.logic_size} syntax nodes"
    assert grew in finding.message


def test_accepted_renamed_helper_at_its_size() -> None:
    result = _judge(f"{NODE}/rules.py", HELPER, base=HELPER, old_path=f"{NODE}/r.py")
    assert result.status == "passed"


def test_refused_findings_are_sorted_and_counted() -> None:
    changes = [
        ModelArchitectureFileChange(path=p, head_text=HELPER)
        for p in ("scripts/b.py", "scripts/a.py")
    ]
    result = HandlerCanonicalArchitectureCheckCompute().handle(
        ModelCanonicalArchitectureCheckRequest(
            changes=changes, policy=POLICY, modules={}, commits=[]
        )
    )
    assert [f.path for f in result.findings] == ["scripts/a.py", "scripts/b.py"]
    assert result.files_judged == 2


@pytest.mark.parametrize(
    ("opened_at", "status"),
    [
        ("2026-12-28T04:59:59Z", "passed"),
        ("2026-12-28T05:00:00Z", "failed"),
        ("", "failed"),
    ],
)
def test_refused_from_the_go_live_day_on_and_only_named_before(
    opened_at: str, status: str, caplog: pytest.LogCaptureFixture
) -> None:
    result = HandlerCanonicalArchitectureCheckCompute().handle(
        ModelCanonicalArchitectureCheckRequest(
            changes=[
                ModelArchitectureFileChange(path="scripts/a.py", head_text=HELPER)
            ],
            policy={**POLICY, "go_live_at": ["2026-12-28T05:00:00Z"]},
            modules={},
            commits=[],
            opened_at=opened_at,
        )
    )
    assert result.status == status
    assert [f.path for f in result.findings] == ["scripts/a.py"]
    assert result.findings[0].message in caplog.text


def test_repair_share_counts_repairs_that_stay_in_handlers_contracts_and_models() -> (
    None
):
    def commit(week: str, *paths: str) -> ModelArchitectureCommit:
        return ModelArchitectureCommit(week=week, subject="fix: x", paths=list(paths))

    result = HandlerCanonicalArchitectureCheckCompute().handle(
        ModelCanonicalArchitectureCheckRequest(
            changes=[],
            policy=POLICY,
            modules={},
            commits=[
                commit(
                    "2026-W51", f"{NODE}/handlers/handler_sample.py", "tests/test_a.py"
                ),
                commit(
                    "2026-W51", f"{NODE}/contract.yaml", f"{NODE}/models/model_a.py"
                ),
                commit("2026-W51", f"{NODE}/handlers/rules.py"),
                commit("2026-W50", f"{NODE}/contract.yaml", "src/pkg/runtime/x.py"),
                commit("2026-W49", "src/pkg/runtime/x.py"),
            ],
        )
    )
    assert [(s.week, s.node_repairs, s.canonical_repairs) for s in result.shares] == [
        ("2026-W50", 1, 0),
        ("2026-W51", 3, 2),
    ]
    assert result.status == "passed"
