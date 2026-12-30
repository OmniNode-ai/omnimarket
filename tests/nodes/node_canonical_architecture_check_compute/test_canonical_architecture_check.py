# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Logic lives only in node handlers, declarations only in contracts (OMN-28642).

Each planted break is refused with its file, line, rule and canonical place; each canonical change is accepted.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelArchitectureCommit,
    ModelArchitectureFileChange,
    ModelCanonicalArchitectureCheckRequest,
    ModelCanonicalArchitectureCheckResult,
)
from omnimarket.nodes.node_canonical_architecture_check_compute.handlers.handler_canonical_architecture_check_compute import (
    HandlerCanonicalArchitectureCheckCompute,
)
from tests.ci.test_canonical_architecture_gate_wiring import REPO_ROOT, _hook
from tests.nodes.node_canonical_architecture_check_compute import (
    shared_handler_cases as shared,
)
from tests.nodes.node_canonical_architecture_facts_effect.test_canonical_architecture_facts import (
    AFTER_GO_LIVE,
    BEFORE_GO_LIVE,
    _facts,
    _git,
    _write,
)
from tests.nodes.node_canonical_architecture_facts_effect.test_canonical_architecture_planted_changes import (
    ALLOWED,
    BREAKS,
    Checkout,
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


def _check(
    request: ModelCanonicalArchitectureCheckRequest,
) -> ModelCanonicalArchitectureCheckResult:
    return HandlerCanonicalArchitectureCheckCompute().handle(request)


def _new_file(
    example: shared.Example, via: str, root: Path
) -> ModelCanonicalArchitectureCheckResult:
    request = example.direct(POLICY) if via == "compute" else example.committed(root)
    assert [(c.path, c.head_text) for c in request.changes] == [
        (example.path, example.source)
    ]
    return _check(request)


def _outside(
    result: ModelCanonicalArchitectureCheckResult,
    path: str = shared.PATH,
    *,
    name: str = "HandlerSample.handle",
    size: int = 6,
    allowed: int = 0,
    line: int = 2,
    old: bool = False,
) -> str:
    assert result.status == ("passed" if old else "failed"), result.findings
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert (finding.path, finding.line, finding.rule, finding.name) == (
        path,
        line,
        shared.MISPLACED,
        name,
    )
    assert finding.logic_size == size
    assert finding.allowed_size == allowed
    assert finding.message.startswith(f"{path}:{line}: [{shared.MISPLACED}] {name} ")
    assert "/handlers/handler_" in finding.message
    return finding.message


@pytest.mark.parametrize("via", ["compute", "git"])
@pytest.mark.parametrize("example", shared.ACCEPTED, ids=lambda e: e.label)
def test_shared_handler_folder_accepted(
    tmp_path: Path, via: str, example: shared.Example
) -> None:
    result = _new_file(example, via, tmp_path)
    assert result.findings == []
    assert result.status == "passed"


@pytest.mark.parametrize("via", ["compute", "git"])
@pytest.mark.parametrize("example", shared.REFUSED, ids=lambda e: e.label)
def test_shared_handler_folder_refused(
    tmp_path: Path, via: str, example: shared.Example
) -> None:
    message = _outside(
        _new_file(example, via, tmp_path), name=example.name, size=example.size
    )
    assert "src/pkg/handlers/handler_" in message.removeprefix(shared.PATH)
    assert all(word in message.lower() for word in ("module", "class", "contract"))
    if example.reason:
        assert example.reason in message.lower()


@pytest.mark.parametrize("via", ["compute", "git"])
@pytest.mark.parametrize("example", shared.WRONG_PLACES, ids=lambda e: e.label)
def test_shared_handler_folder_unchanged_refused_other_places(
    tmp_path: Path, via: str, example: shared.Example
) -> None:
    _outside(_new_file(example, via, tmp_path), example.path)


def test_shared_handler_folder_accepted_mixed_change_and_refused_sibling(
    tmp_path: Path,
) -> None:
    _write(tmp_path, shared.CONTRACT, CONTRACT)
    _write(tmp_path, shared.SECOND, shared.DECLARATION)
    shared.base_commit(tmp_path)
    _write(tmp_path, shared.PATH, HANDLER)
    _write(tmp_path, f"{NODE}/handlers/handler_sample.py", HANDLER)
    sibling = "src/pkg/handlers/helper.py"
    _write(tmp_path, sibling, HANDLER)
    request = shared.read_change(tmp_path)
    assert len(request.changes) == 3
    _outside(_check(request), sibling)


@pytest.mark.parametrize("staged", [True, False], ids=["index", "commit"])
@pytest.mark.parametrize("fits", [True, False], ids=["accepted", "refused"])
def test_shared_handler_folder_unchanged_revision_source(
    tmp_path: Path, staged: bool, fits: bool
) -> None:
    correct, wrong = shared.DECLARATION, shared.OTHER
    chosen, other = (correct, wrong) if fits else (wrong, correct)
    _write(tmp_path, shared.CONTRACT, other)
    shared.base_commit(tmp_path)
    _write(tmp_path, shared.CONTRACT, chosen)
    _write(tmp_path, shared.PATH, HANDLER)
    _git(tmp_path, "add", "-A")
    if not staged:
        _git(tmp_path, "commit", "-q", "-m", "head")
    _write(tmp_path, shared.CONTRACT, other)
    if not staged:
        _git(tmp_path, "add", "-A")
    facts = _facts(tmp_path, head="" if staged else "HEAD", opened_at=AFTER_GO_LIVE)
    assert facts.status == "completed", facts.error_message
    request = ModelCanonicalArchitectureCheckRequest.model_validate_json(
        (tmp_path / facts.output).read_bytes()
    )
    result = _check(request)
    if fits:
        assert (result.status, result.findings) == ("passed", [])
    else:
        _outside(result)
    inventory = request.model_dump().get("shared_handlers")
    assert inventory is not None
    assert inventory["head"] == {
        "contracts": {shared.CONTRACT: chosen},
        "regular": [shared.PATH],
    }


@pytest.mark.parametrize("staged", [False, True], ids=["commit", "index"])
def test_shared_handler_folder_accepted_complete_inventory(
    tmp_path: Path, staged: bool
) -> None:
    """Include unchanged and unreadable contracts, exclude links, unrelated packages and subfolders."""
    shared.write_blob(tmp_path, shared.CONTRACT, shared.BAD_BYTES)
    _write(tmp_path, shared.SECOND, shared.DECLARATION)
    (tmp_path / shared.SECOND).chmod(0o755)
    _write(tmp_path, "src/other/nodes/node_x/contract.yaml", shared.DECLARATION)
    _write(tmp_path, f"{NODE}/sub/contract.yaml", shared.DECLARATION)
    link = tmp_path / "src/pkg/nodes/node_link/contract.yaml"
    link.parent.mkdir()
    link.symlink_to("../node_z_effect/contract.yaml")
    _write(tmp_path, shared.PATH, shared.LARGER)
    shared.base_commit(tmp_path)
    _write(tmp_path, shared.PATH, HANDLER)
    (tmp_path / shared.PATH).chmod(0o755)
    request = shared.read_change(tmp_path, staged=staged)
    assert _check(request).findings == []
    both = {
        "contracts": {shared.CONTRACT: None, shared.SECOND: shared.DECLARATION},
        "regular": [shared.PATH],
    }
    assert request.model_dump().get("shared_handlers") == {"base": both, "head": both}


@pytest.mark.parametrize(
    "dest",
    [
        shared.PATH,
        "src/pkg/services/handler_sample.py",
        "src/pkg/handlers/helper.py",
        "src/other/handlers/handler_sample.py",
    ],
    ids=["undeclared", "moved-out", "helper", "cross-package"],
)
@pytest.mark.parametrize("via", ["compute", "git"])
def test_shared_handler_folder_refused_shrinking_declared_base(
    tmp_path: Path, dest: str, via: str
) -> None:
    if via == "git":
        _write(tmp_path, shared.CONTRACT, shared.DECLARATION)
        _write(tmp_path, shared.PATH, shared.LARGER)
        shared.base_commit(tmp_path)
        (tmp_path / shared.PATH).unlink()
        _write(tmp_path, dest, HANDLER)
        if dest == shared.PATH:
            _write(tmp_path, shared.CONTRACT, shared.OTHER)
        request = shared.read_change(tmp_path)
        (change,) = [c for c in request.changes if c.path == dest]
        assert change.base_text == shared.LARGER
        assert change.old_path == (shared.PATH if dest != shared.PATH else None)
    else:
        request = ModelCanonicalArchitectureCheckRequest.model_validate(
            {
                "changes": [
                    {
                        "path": dest,
                        "old_path": shared.PATH if dest != shared.PATH else None,
                        "base_text": shared.LARGER,
                        "head_text": HANDLER,
                    }
                ],
                "modules": {},
                "policy": POLICY,
                "commits": [],
                "shared_handlers": {
                    "base": {
                        "contracts": {shared.CONTRACT: shared.DECLARATION},
                        "regular": [shared.PATH],
                    },
                    "head": {
                        "contracts": {shared.CONTRACT: shared.OTHER}
                        if dest == shared.PATH
                        else {},
                        "regular": [dest]
                        if dest.endswith("/handlers/handler_sample.py")
                        else [],
                    },
                },
            }
        )
    _outside(_check(request), dest)
    inventory = request.model_dump().get("shared_handlers")
    assert inventory is not None
    assert inventory["base"] == {
        "contracts": {shared.CONTRACT: shared.DECLARATION},
        "regular": [shared.PATH],
    }


@pytest.mark.parametrize(
    ("base", "head", "size"),
    [
        (shared.LARGER, HANDLER, 0),
        (HANDLER, HANDLER + "# comment\n", 0),
        (HANDLER, shared.LARGER, 9),
    ],
    ids=["shrinks", "same", "grows"],
)
def test_shared_handler_folder_unchanged_allowance(
    tmp_path: Path, base: str, head: str, size: int
) -> None:
    _write(tmp_path, shared.PATH, base)
    shared.base_commit(tmp_path)
    _write(tmp_path, shared.PATH, head)
    result = _check(shared.read_change(tmp_path))
    if size:
        _outside(result, size=size, allowed=6)
    else:
        assert (result.status, result.findings) == ("passed", [])


@pytest.mark.parametrize(
    ("before", "after", "allowed"),
    [("regular", "link", False), ("link", "regular", True), ("link", "missing", True)],
    ids=["refused-lost", "accepted-restored", "unchanged-never-declared"],
)
def test_shared_handler_folder_contract_mode(
    tmp_path: Path, before: str, after: str, allowed: bool
) -> None:
    """The regular contract and the link have the very same blob id."""
    contract = tmp_path / shared.CONTRACT
    contract.parent.mkdir(parents=True)
    _write(contract.parent, shared.DECLARATION, shared.DECLARATION)
    if before == "regular":
        _write(tmp_path, shared.CONTRACT, shared.DECLARATION)
    else:
        contract.symlink_to(shared.DECLARATION)
    _write(tmp_path, shared.PATH, shared.LARGER)
    shared.base_commit(tmp_path)
    contract.unlink()
    if after == "regular":
        _write(tmp_path, shared.CONTRACT, shared.DECLARATION)
    elif after == "link":
        contract.symlink_to(shared.DECLARATION)
    _write(tmp_path, shared.PATH, HANDLER)
    request = shared.read_change(tmp_path)
    result = _check(request)
    if allowed:
        assert (result.status, result.findings) == ("passed", [])
    else:
        _outside(result)
    inventory = request.model_dump().get("shared_handlers")
    assert inventory is not None
    for side, mode in (("base", before), ("head", after)):
        wanted = {shared.CONTRACT: shared.DECLARATION} if mode == "regular" else {}
        assert inventory[side]["contracts"] == wanted


@pytest.mark.parametrize(
    "before",
    ["missing", "regular", "link"],
    ids=["refused-link", "refused-replaced", "unchanged-link-base"],
)
def test_shared_handler_folder_handler_mode(tmp_path: Path, before: str) -> None:
    target = "helper.py"
    _write(tmp_path, shared.CONTRACT, shared.DECLARATION)
    _write(
        tmp_path,
        f"src/pkg/handlers/{target}",
        shared.LARGER if before == "link" else HANDLER,
    )
    path = tmp_path / shared.PATH
    if before == "link":
        path.symlink_to(target)
    elif before == "regular":
        _write(tmp_path, shared.PATH, shared.LARGER)
    shared.base_commit(tmp_path)
    path.unlink(missing_ok=True)
    if before == "link":
        _write(tmp_path, shared.PATH, HANDLER)
        (tmp_path / shared.CONTRACT).unlink()
    else:
        path.symlink_to(target)
    request = shared.read_change(tmp_path)
    (change,) = [c for c in request.changes if c.path == shared.PATH]
    assert change.head_text == HANDLER
    result = _check(request)
    if before == "link":
        assert (result.status, result.findings) == ("passed", [])
    else:
        _outside(result)
    inventory = request.model_dump().get("shared_handlers")
    assert inventory is not None
    for side, regular in (("base", before == "regular"), ("head", before == "link")):
        assert inventory[side]["regular"] == ([shared.PATH] if regular else [])


def test_shared_handler_folder_refused_exact_link_target(tmp_path: Path) -> None:
    _write(tmp_path, "helper ", HANDLER)
    _write(tmp_path, "helper", "")
    shared.base_commit(tmp_path)
    (tmp_path / "entry.py").symlink_to("helper ")
    request = shared.read_change(tmp_path)
    assert request.changes[0].head_text == HANDLER
    _outside(_check(request), "entry.py")


@pytest.mark.parametrize(
    "case",
    [
        "changed-lf",
        "changed-cr",
        "colliding-bytes",
        "node-lf",
        "node-bytes",
        "link-lf",
        "link-end-lf",
        "link-bytes",
    ],
)
def test_shared_handler_folder_refused_unsafe_names(tmp_path: Path, case: str) -> None:
    if case.startswith("node-"):
        name = "a\nb" if case == "node-lf" else os.fsdecode(b"a\xffb")
        _write(tmp_path, f"src/pkg/nodes/{name}/contract.yaml", shared.DECLARATION)
    shared.base_commit(tmp_path)
    if case.startswith("node-"):
        _write(tmp_path, shared.PATH, HANDLER)
    elif case.startswith("link-"):
        target = {
            "link-lf": b"part\nfile",
            "link-end-lf": b"file\n",
            "link-bytes": b"file\xff",
        }[case]
        (tmp_path / "entry.py").symlink_to(os.fsdecode(target))
    elif case == "colliding-bytes":
        for path in (b"a\xff.py", b"a\xfe.py"):
            _write(tmp_path, os.fsdecode(path), HANDLER)
    else:
        _write(tmp_path, "a\nb.py" if case == "changed-lf" else "a\rb.py", HANDLER)
    _git(tmp_path, "add", "-A")
    facts = _facts(tmp_path, head="")
    assert facts.status == "failed", facts
    assert facts.error_message.startswith("the facts could not be read:")
    reason = facts.error_message.lower()
    assert any(
        word in reason
        for word in ("line", "utf", "decode", "invalid", "path", "target", "carriage")
    )
    assert not (tmp_path / facts.output).exists()


def test_shared_handler_folder_refused_stale_success(tmp_path: Path) -> None:
    """Run the hook's actual two commands and observe which one the shell starts."""
    shared.base_commit(tmp_path)
    request = tmp_path.parent / f"{tmp_path.name}.json"
    request.write_text(
        json.dumps({"root": str(tmp_path), "base": "dev"}), encoding="utf-8"
    )
    command = shlex.split(str(_hook()["entry"]))
    # The installed interpreter loads this checkout while the runtime writes only to tmp_path.
    python = shlex.join(["env", f"PYTHONPATH={REPO_ROOT / 'src'}", sys.executable])
    command[2] = command[2].replace("uv run --frozen python", python)
    command.insert(1, "-x")

    def run_hook() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*command, "--input", str(request)],
            cwd=tmp_path,
            env=scrub_git_location_env(os.environ),
            capture_output=True,
            text=True,
            check=False,
        )

    check = " node node_canonical_architecture_check_compute "
    first = run_hook()
    assert first.returncode == 0, first.stderr
    assert check in first.stderr, first.stderr
    output = tmp_path / ".onex_state/canonical_architecture/facts.json"
    assert (
        _check(
            ModelCanonicalArchitectureCheckRequest.model_validate_json(
                output.read_bytes()
            )
        ).status
        == "passed"
    )
    (tmp_path / "entry.py").symlink_to(os.fsdecode(b"invalid\xff"))
    _git(tmp_path, "add", "entry.py")
    failed = run_hook()
    assert failed.returncode != 0, failed.stderr
    assert "the facts could not be read" in failed.stderr
    assert check not in failed.stderr


@pytest.mark.parametrize("declared", [True, False])
@pytest.mark.parametrize("legacy", [True, False])
def test_shared_handler_folder_unchanged_weekly_counts(
    tmp_path: Path, declared: bool, legacy: bool
) -> None:
    if declared:
        _write(tmp_path, shared.CONTRACT, shared.DECLARATION)
    shared.base_commit(tmp_path)
    _write(tmp_path, shared.PATH, HANDLER)
    _write(tmp_path, f"{NODE}/handlers/handler_sample.py", HANDLER)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "fix: both files")
    facts = _facts(tmp_path, since=BEFORE_GO_LIVE)
    assert facts.status == "completed", facts.error_message
    data = json.loads((tmp_path / facts.output).read_bytes())
    if legacy:
        data.pop("shared_handlers", None)
    else:
        data["shared_handlers"] = {
            "base": {"contracts": {}, "regular": []},
            "head": {
                "contracts": {shared.CONTRACT: shared.DECLARATION} if declared else {},
                "regular": [shared.PATH],
            },
        }
    result = _check(ModelCanonicalArchitectureCheckRequest.model_validate(data))
    assert [(s.node_repairs, s.canonical_repairs) for s in result.shares] == [(1, 0)]


def test_shared_handler_folder_unchanged_legacy_and_pre_go_live(tmp_path: Path) -> None:
    shared.base_commit(tmp_path)
    _write(tmp_path, shared.PATH, HANDLER)
    request = shared.read_change(tmp_path)
    data = request.model_dump(exclude={"shared_handlers"})
    legacy = ModelCanonicalArchitectureCheckRequest.model_validate(data)
    _outside(_check(legacy))
    _outside(_check(legacy.model_copy(update={"opened_at": BEFORE_GO_LIVE})), old=True)


def test_shared_handler_folder_accepted_request_matches_contract() -> None:
    spec = yaml.safe_load(
        (
            REPO_ROOT
            / "src/omnimarket/nodes/node_canonical_architecture_check_compute/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    fields = ModelCanonicalArchitectureCheckRequest.model_fields
    assert "shared_handlers" in spec["inputs"]
    assert set(fields) == set(spec["inputs"])
    assert spec["inputs"]["shared_handlers"]["required"] is False
    assert not fields["shared_handlers"].is_required()
    request = shared.Example("two", shared.BAD_BYTES, second=shared.DECLARATION).direct(
        POLICY
    )
    assert (
        ModelCanonicalArchitectureCheckRequest.model_validate_json(
            request.model_dump_json()
        )
        == request
    )


@pytest.mark.parametrize("name", [*BREAKS, *ALLOWED])
def test_shared_handler_folder_unchanged_recorded_change(
    tmp_path: Path, name: str
) -> None:
    recorded = json.loads(
        Path(__file__).with_name("shared_handler_regression.json").read_bytes()
    )
    assert set(recorded) == BREAKS.keys() | ALLOWED.keys()
    checkout = Checkout(tmp_path / "repo")
    change = BREAKS[name][1] if name in BREAKS else ALLOWED[name]
    change(checkout)
    result = checkout.judge()
    assert [f.model_dump(exclude={"message"}) for f in result.findings] == recorded[
        name
    ]
    assert result.status == ("failed" if name in BREAKS else "passed")
