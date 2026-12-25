# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The package the factory writes passes this repository's own checks (OMN-28400).

One compute spec, carrying the facts of a real counting node, goes through the orchestrator. The files it asks to have
written are laid out in a copy of the parts of the tree each check reads, and the repository's own check functions run
on that copy. No rule of a check is restated here.

Checks that need the whole git tree (commit hooks, the topic lint of the sibling repository, the duration record hook)
are not run here; they are run by hand on a real tree.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

import omnimarket.nodes as nodes_package
from omnimarket.codegen.models import (
    EnumCodegenStatus,
    ModelCodegenCompleted,
    ModelCodegenHandlerTestResult,
    ModelCodegenPipelineState,
    ModelFileWriteCommand,
    ModelLlmGenerateCommand,
)
from omnimarket.handlers.node_start_reading import installer_units, read_node_start
from omnimarket.models.model_codegen_spec import ModelCodegenSpec
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.handler_hybrid_codegen_orchestrator import (
    HandlerHybridCodegenOrchestrator,
)
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.program_package import (
    render_contract,
)
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.program_structure import (
    render_decision_frame,
)
from omnimarket.nodes.node_llm_codegen_effect.handlers.decision_join import (
    join_answer,
    undefined_names,
)
from omnimarket.nodes.node_llm_codegen_effect.handlers.handler_llm_codegen import (
    _build_prompt,
)

_REPO = Path(__file__).resolve().parents[3]
# The models of the spec without row fields, as rendered before row fields existed.
_PLAIN_MODELS = "d80a3efef5236ee1bc1560e94dd4f80e1207ded6214d7ef96973bc6781384099"
_NODE = "node_contract_bound_check_counts"
_PACKAGE = f"omnimarket/nodes/{_NODE}"
_COMMAND = "onex.cmd.omnimarket.contract-bound-check-counts-requested.v1"
_TERMINAL = "onex.evt.omnimarket.contract-bound-check-counts-counted.v1"
_FACTS: dict[str, Any] = {
    "node_name": "ContractBoundCheckCounts",
    "namespace": "omnimarket.contract_bound_check_counts",
    "archetype": "compute",
    "description": "Count the bound checks a change adds to a ticket contract.",
    "inputs": {"before_text": {"type": "string"}, "after_text": {"type": "string"}},
    "outputs": {
        "bound_checks": {"type": "integer", "minimum": 0, "maximum": 1000},
        "items": {"type": "list", "items": {"type": "string"}},
    },
    "rule": "Count the checks that are new in the second text.",
    "command_topic": _COMMAND,
    "terminal_topic": _TERMINAL,
    "owner": "OmniNode Platform Team",
    "target_root": "build/x",
    "caller_ticket": "OMN-28400",
    "caller_criterion": "AC5",
    "handler_test_source": "def test_placeholder() -> None:\n    assert 1 + 1 == 2\n",
}


def _spec(**changes: Any) -> ModelCodegenSpec:
    """The spec; a fact the model does not declare yet is left out, so an older tree fails on behaviour."""
    facts = {**_FACTS, **changes}
    return ModelCodegenSpec.model_validate(
        {k: v for k, v in facts.items() if k in ModelCodegenSpec.model_fields}
    )


def _state(spec: ModelCodegenSpec) -> ModelCodegenPipelineState:
    frame = render_decision_frame(spec)
    source = (
        f"{frame.handler_imports}\n\n{frame.decide_signature}\n"
        f"    return Model{spec.node_name}Result(bound_checks=0, items=[])\n\n\n"
        f"{frame.handler_class}"
    )
    return ModelCodegenPipelineState(
        spec=spec,
        models_source=frame.models_source,
        source_text=source,
        contract_yaml="metadata:\n  author: factory\n",
    )


def _write_command() -> ModelFileWriteCommand:
    command = HandlerHybridCodegenOrchestrator().handle(
        ModelCodegenHandlerTestResult(
            state=_state(_spec()),
            real_outcome="passed",
            mutant_outcome="failed_call",
            grade_status="accepted_call",
            accepted=True,
        )
    )
    assert isinstance(command, ModelFileWriteCommand)
    return command


def _files() -> dict[str, str]:
    return {f.relative_path: f.content for f in _write_command().files}


def _entry_point_line() -> str:
    return _files().get("repository/pyproject.toml.entry-point", "").strip()


def _copy_tree(root: Path) -> Path:
    """The package under ``src/``, its companion files at the root, and the entry point line in ``pyproject.toml``."""
    for path, content in _files().items():
        relative = (
            path.removeprefix("repository/")
            if path.startswith("repository/")
            else f"src/{path}"
        )
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    header = '[project.entry-points."onex.nodes"]\n'
    (root / "pyproject.toml").write_text(
        f"{header}{_entry_point_line()}\n", encoding="utf-8"
    )
    return root


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    return _copy_tree(tmp_path)


def _contract(tree: Path) -> dict[str, Any]:
    loaded = yaml.safe_load((tree / "src" / _PACKAGE / "contract.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


@pytest.fixture
def importable(tree: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Let the copied node be imported as ``omnimarket.nodes.<node>``."""
    nodes = tree / "src" / "omnimarket" / "nodes"
    monkeypatch.setattr(
        nodes_package, "__path__", [*nodes_package.__path__, str(nodes)]
    )
    monkeypatch.setattr("sys.dont_write_bytecode", True)
    importlib.invalidate_caches()
    yield tree
    import sys

    for name in [m for m in sys.modules if m.startswith(f"omnimarket.nodes.{_NODE}")]:
        del sys.modules[name]


def test_package_passes_checks_of_contract_and_entry_point(tree: Path) -> None:
    from scripts import validate_node_drift as drift
    from scripts.ci import check_entry_point_format, check_node_metadata_dependencies

    node_dir = tree / "src" / _PACKAGE
    nodes_dir = node_dir.parent
    entry_points = drift._load_entry_points(tree / "pyproject.toml")

    result = drift.validate_node(
        node_dir, entry_points, strict=True, check_orphan_nodes=True
    )
    assert [f for f in result.findings if f.level == "FAIL"] == []
    assert check_entry_point_format.main([str(tree / "pyproject.toml")]) == 0
    assert (
        check_node_metadata_dependencies.check_node_dependency_scope(
            nodes_dir=nodes_dir
        )
        == []
    )


def test_package_passes_checks_of_state_coverage(tree: Path) -> None:
    from scripts import validate_state_coverage as coverage

    corpus = [(p.as_posix(), p.read_text()) for p in (tree / "tests").rglob("*.py")]
    result = coverage.validate_node(
        tree / "src" / _PACKAGE, baseline=set(), strict=True, test_corpus=corpus
    )
    assert result.declared, "the contract declares no state to cover"
    assert result.uncovered == []


def test_package_passes_checks_of_topics_callers_and_broker(tree: Path) -> None:
    from omnimarket.models.broker_acl import (
        EnumAclResourceType,
        ModelBrokerAclCoverageRequest,
        ModelBrokerAclRow,
    )
    from omnimarket.nodes.node_broker_acl_overlay_render_compute.handlers.handler_broker_acl_coverage_gate import (
        HandlerBrokerAclCoverageGate,
    )
    from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.contract_topics import (
        load_topic_uses,
        load_write_moves,
    )
    from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.handler_broker_acl_reconcile import (
        aggregate_declared_grants,
    )
    from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_contract_surface import (
        HandlerContractSurface,
    )
    from omnimarket.nodes.node_lab_proof_judge_compute.models.model_contract_surface import (
        ModelContractSurfaceRequest,
        ModelNodeContractDocument,
    )
    from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
        HandlerTriggerDeclarationCheck,
    )
    from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
        ModelTriggerCheckRequest,
    )

    contract = _contract(tree)
    nodes_dir = tree / "src" / "omnimarket" / "nodes"

    def read(path: str) -> str | None:
        target = tree / path
        return target.read_text() if target.is_file() else None

    surface = HandlerContractSurface().handle(
        ModelContractSurfaceRequest(
            contracts=(
                ModelNodeContractDocument(
                    node=_NODE,
                    document=contract,
                    start=read_node_start(_NODE, contract, installer_units(read), read),
                ),
            )
        )
    )
    assert surface.ok, [v.detail for v in surface.verdicts]

    triggers = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(
            root=str(tree), contracts=(f"src/{_PACKAGE}/contract.yaml",)
        )
    )
    assert triggers.needing_trigger == 1
    assert triggers.findings == ()

    uses = load_topic_uses(nodes_dir)
    assert uses, "the contract uses no topic"
    coverage = HandlerBrokerAclCoverageGate().handle(
        ModelBrokerAclCoverageRequest(
            topic_uses=uses,
            base_topic_uses=(),
            declared_rows=tuple(
                ModelBrokerAclRow(**row)
                for row in aggregate_declared_grants(nodes_dir)
                if row["resource_type"] == EnumAclResourceType.TOPIC.value
            ),
            declared_moves=load_write_moves(nodes_dir),
        )
    )
    assert coverage.status == "covered", [f.detail for f in coverage.findings]


def test_package_passes_checks_of_handler_imports_and_boot(
    importable: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.ci.check_unimported_handlers import scan_unimported_handlers
    from tests import test_handler_routing_boot_resolvable as boot
    from tests import test_no_cross_node_reach_in as reach_in

    empty_baseline = tmp_path / "unimported.txt"
    empty_baseline.write_text("")
    stale, dead = scan_unimported_handlers(
        importable / "src" / "omnimarket", empty_baseline
    )
    assert (list(stale), list(dead)) == ([], [])

    monkeypatch.setattr(boot, "_NODES_DIR", importable / "src" / "omnimarket" / "nodes")
    assert len(boot._iter_declared_handlers()) == 1
    boot.test_all_handler_routing_targets_are_boot_resolvable()

    monkeypatch.setattr(reach_in, "_SRC_ROOT", importable / "src")
    assert reach_in._collect_reach_ins() == []


def test_handler_and_bounds(importable: Path) -> None:
    files = _files()
    handler_source = files[
        f"{_PACKAGE}/handlers/handler_contract_bound_check_counts.py"
    ]
    classes = [
        n.name for n in ast.parse(handler_source).body if isinstance(n, ast.ClassDef)
    ]
    assert classes == ["HandlerContractBoundCheckCounts"]

    routing = _contract(importable)["handler_routing"]["handlers"][0]
    handler = getattr(
        importlib.import_module(routing["handler"]["module"]),
        routing["handler"]["name"],
    )
    models = importlib.import_module(
        f"omnimarket.nodes.{_NODE}.models.model_contract_bound_check_counts"
    )
    result_model = models.ModelContractBoundCheckCountsResult
    request = models.ModelContractBoundCheckCountsRequest(before_text="", after_text="")
    assert handler().handle(request) == result_model(bound_checks=0, items=[])
    for accepted in (0, 1000):
        assert result_model(bound_checks=accepted, items=[]).bound_checks == accepted
    for refused in (-1, 1001):
        with pytest.raises(ValidationError):
            result_model(bound_checks=refused, items=[])


def test_companion_files_are_returned_with_the_same_bytes() -> None:
    first, second = _files(), _files()
    assert first == second
    assert _entry_point_line() == f'{_NODE} = "omnimarket.nodes.{_NODE}"'

    test_path = f"tests/nodes/{_NODE}/test_contract_bound_check_counts.py"
    record = "config/test_file_durations.d/" + test_path.replace("/", "__").replace(
        ".py", ".json"
    )
    assert f"repository/{test_path}" in first
    assert list(json.loads(first[f"repository/{record}"])) == [test_path]
    assert _TERMINAL in first[f"repository/{test_path}"]


def test_companion_files_topic_test_passes_on_the_package(
    importable: Path,
) -> None:
    path = importable / "tests" / "nodes" / _NODE
    copied = importable / "topic_test_copy.py"
    shutil.copy(path / "test_contract_bound_check_counts.py", copied)
    namespace: dict[str, Any] = {"__file__": str(copied), "__name__": "topic_test"}
    exec(compile(copied.read_text(), str(copied), "exec"), namespace)
    tests = [v for k, v in namespace.items() if k.startswith("test_")]
    assert tests
    for test in tests:
        test()


@pytest.mark.parametrize(
    "fact",
    ["command_topic", "terminal_topic", "owner", "caller_ticket", "caller_criterion"],
)
def test_missing_fact_is_refused_by_name_before_any_model_call(fact: str) -> None:
    result = HandlerHybridCodegenOrchestrator().handle(_spec(**{fact: ""}))

    assert not isinstance(result, ModelLlmGenerateCommand)
    assert isinstance(result, ModelCodegenCompleted)
    assert result.status is EnumCodegenStatus.REJECTED_SPEC
    assert any(fact in issue for issue in result.issues), result.issues


def test_missing_fact_complete_spec_reaches_the_model() -> None:
    result = HandlerHybridCodegenOrchestrator().handle(_spec())

    assert isinstance(result, ModelLlmGenerateCommand)


def test_package_passes_checks_of_form_for_the_joined_decision() -> None:
    frame = render_decision_frame(_spec())
    answer = (
        f"{frame.decide_signature}\n"
        "    # 'bound checks'\n"
        "    total = sum((1 for x in ['a'] if x))\n"
        "    return ModelContractBoundCheckCountsResult(bound_checks=total, items=[])\n"
    )
    source, refusals = join_answer(frame, answer)
    assert refusals == ()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--stdin-filename",
            "src/omnimarket/nodes/node_x/handlers/handler_x.py",
            "-",
        ],
        input=source,
        cwd=_REPO,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "format",
            "--check",
            "--stdin-filename",
            "src/omnimarket/nodes/node_x/handlers/handler_x.py",
            "-",
        ],
        input=source,
        cwd=_REPO,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0


def test_package_passes_checks_of_contract_after_a_bus_round_trip() -> None:
    spec = _spec()
    travelled = ModelCodegenSpec.model_validate_json(spec.model_dump_json())
    assert render_contract(
        travelled, "metadata:\n  author: factory\n"
    ) == render_contract(spec, "metadata:\n  author: factory\n")


def test_package_passes_checks_of_no_operating_number_in_the_contract() -> None:
    body = "metadata:\n  author: factory\nadvanced_features:\n  retry:\n    max_attempts: 3\n"
    contract = yaml.safe_load(render_contract(_spec(), body))
    assert "advanced_features" not in contract


_CHECK_ROWS: dict[str, Any] = {
    "type": "object",
    "fields": {
        "check_type": {"type": "string", "required": True},
        "check_value": {"type": "string", "required": True},
    },
}
_ITEM_ROWS: dict[str, Any] = {
    "type": "object",
    "fields": {
        "id": {"type": "string", "required": True},
        "binds_ac": {
            "type": "list",
            "items": {"type": "string"},
            "required": False,
        },
        "checks": {"type": "list", "required": True, "items": _CHECK_ROWS},
    },
}
_GOOD_ROW: dict[str, Any] = {
    "id": "a",
    "binds_ac": ["AC1"],
    "checks": [{"check_type": "command", "check_value": "x"}],
}


def _row_spec(rows: dict[str, Any] = _ITEM_ROWS) -> ModelCodegenSpec:
    return _spec(
        inputs={
            "before": {"type": "list", "items": rows},
            "after": {"type": "list", "items": rows},
        }
    )


def _row_models() -> dict[str, Any]:
    namespace: dict[str, Any] = {}
    exec(render_decision_frame(_row_spec()).models_source, namespace)
    request = namespace["ModelContractBoundCheckCountsRequest"]
    request.model_rebuild(_types_namespace=namespace)
    return namespace


def test_typed_rows_are_held_by_frozen_row_models() -> None:
    request = _row_models()["ModelContractBoundCheckCountsRequest"]
    built = request.model_validate({"before": [], "after": [_GOOD_ROW]})

    row = built.after[0]
    assert (row.id, row.binds_ac, row.checks[0].check_value) == ("a", ["AC1"], "x")
    assert row.model_config == {"frozen": True, "extra": "forbid", "strict": True}
    with pytest.raises(ValidationError):
        row.id = "b"


def test_typed_rows_optional_field_may_be_absent() -> None:
    request = _row_models()["ModelContractBoundCheckCountsRequest"]
    row = {k: v for k, v in _GOOD_ROW.items() if k != "binds_ac"}

    assert request(before=[row], after=[]).before[0].binds_ac is None


@pytest.mark.parametrize(
    "row",
    [
        pytest.param({"id": "a"}, id="checks_missing"),
        pytest.param({**_GOOD_ROW, "checks": "x"}, id="checks_is_text"),
        pytest.param({**_GOOD_ROW, "binds_ac": "AC1"}, id="binds_ac_is_text"),
        pytest.param({**_GOOD_ROW, "id": 7}, id="id_is_a_number"),
        pytest.param({**_GOOD_ROW, "description": "d"}, id="extra_key"),
        pytest.param(
            {**_GOOD_ROW, "checks": [{"check_type": "command"}]},
            id="nested_field_missing",
        ),
        pytest.param(
            {**_GOOD_ROW, "checks": [{**_GOOD_ROW["checks"][0], "cwd": "."}]},
            id="nested_extra_key",
        ),
        pytest.param(
            {**_GOOD_ROW, "checks": [{"check_type": 1, "check_value": "x"}]},
            id="nested_wrong_type",
        ),
        pytest.param("a", id="row_is_text"),
    ],
)
def test_typed_rows_bad_row_is_refused_before_the_decision(row: object) -> None:
    namespace = _row_models()
    request = namespace["ModelContractBoundCheckCountsRequest"]

    with pytest.raises(ValidationError):
        request.model_validate({"before": [], "after": [row]})


def test_typed_rows_are_shown_in_the_prompt_and_imported_when_named() -> None:
    frame = render_decision_frame(_row_spec())
    result = HandlerHybridCodegenOrchestrator().handle(_row_spec())
    assert isinstance(result, ModelLlmGenerateCommand)
    prompt = _build_prompt(result.state.spec, result.frame)
    for name in frame.row_models:
        assert f"class {name}(BaseModel):" in prompt
    assert len(frame.row_models) == 2

    item_row = frame.row_models[-1]
    answer = (
        f"def _size(item: {item_row}) -> int:\n"
        "    return len(item.checks)\n\n\n"
        f"{frame.decide_signature}\n"
        "    total = sum(_size(item) for item in request.after)\n"
        "    return ModelContractBoundCheckCountsResult(bound_checks=total, items=[])\n"
    )
    source, refusals = join_answer(frame, answer)
    assert refusals == ()
    assert f"    {item_row},\n" in source
    assert frame.row_models[0] not in source
    assert undefined_names(source) == ()


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param(
            {"type": "object", "fields": {"a": {"type": "nothing"}}},
            id="unknown_type",
        ),
        pytest.param(
            {
                "type": "object",
                "fields": {
                    "a": {
                        "type": "list",
                        "items": {
                            "type": "object",
                            "fields": {"b": {"type": "list", "items": _CHECK_ROWS}},
                        },
                    }
                },
            },
            id="third_level",
        ),
        pytest.param({"type": "object", "fields": {}}, id="no_fields"),
        pytest.param({"type": "string", "fields": {"a": {"type": "str"}}}, id="scalar"),
    ],
)
def test_typed_rows_unusable_declaration_is_refused(rows: dict[str, Any]) -> None:
    result = HandlerHybridCodegenOrchestrator().handle(_row_spec(rows))

    assert isinstance(result, ModelCodegenCompleted)
    assert result.status is EnumCodegenStatus.REJECTED_SPEC


def test_typed_rows_package_holds_them_and_passes_the_contract_check(
    tmp_path: Path,
) -> None:
    spec = _row_spec()
    frame = render_decision_frame(spec)
    contract = yaml.safe_load(render_contract(spec, "metadata:\n  author: factory\n"))

    assert contract["inputs"]["after"]["items"]["fields"]["id"] == {
        "type": "string",
        "required": True,
    }
    travelled = ModelCodegenSpec.model_validate_json(spec.model_dump_json())
    assert render_decision_frame(travelled) == frame


def test_typed_rows_absent_leaves_the_bytes_as_they_were() -> None:
    frame = render_decision_frame(_spec())

    assert frame.row_models == ()
    assert hashlib.sha256(frame.models_source.encode()).hexdigest() == _PLAIN_MODELS


def test_typed_rows_package_returns_only_files_of_the_part() -> None:
    paths = set(_files())

    assert "omnimarket/__init__.py" not in paths
    assert "omnimarket/nodes/__init__.py" not in paths
    assert all(p.startswith((f"{_PACKAGE}/", "repository/")) for p in paths), sorted(
        paths
    )
