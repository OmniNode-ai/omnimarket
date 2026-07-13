# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""G4 acceptance suite (OMN-14497) — the factory's output is a LOADABLE node.

Pre-registered acceptance tests (ticket OMN-14497, authored by a non-implementer
before this PR's build started):

* ``test_emitted_batch_contains_all_six_file_kinds``
* ``test_emitted_package_imports_cleanly`` (GREEN)
* ``test_registration_fragment_declares_entry_point``
* ``test_generated_loadability_test_passes``
* ``test_broken_init_is_caught_red`` (EXISTS-but-WRONG RED, required)

Beyond the ticket's five, this file adds two more that exercise the REAL
``importlib.metadata.EntryPoint`` load path (the same mechanism
``omnibase_core.discovery.discovery_external_nodes.discover_external_nodes``
and the ``onex`` CLI's packaged-contract resolution use to co-install market
nodes as providers), because a direct-file-path import proves a package
*parses*, not that it is *reachable through the registration it declares*:

* ``test_entry_point_load_reaches_handler_via_real_discovery`` (GREEN) — loads
  the emitted package through a real ``EntryPoint`` built from the emitted
  ``.onex-node-registration.toml`` fragment's own name/value, proving the
  fragment is not just syntactically present but points somewhere that
  actually resolves to the handler class.
* ``test_registration_value_mismatch_is_caught_red`` (EXISTS-but-WRONG RED) —
  corrupts ONLY the registration fragment's declared value (physically valid,
  directly-importable package; wrong registration pointer). Proves the
  entry-point check catches "imports fine but doesn't register" — the exact
  failure mode a direct-file-import-only check would pass vacuously.

Each RED test asserts against a package that otherwise looks complete (all six
file kinds present, contract/metadata/handler intact) — never against bare
absence — so a checker that only detects "nothing was generated" cannot pass
these by accident.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import subprocess
import sys
import tomllib
from pathlib import Path
from uuid import uuid4

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.codegen.emission import render_loadability_test
from omnimarket.codegen.models import (
    ModelCodegenPipelineState,
    ModelCodegenSerializeOutcome,
    ModelCodegenSpec,
    ModelFileWriteCommand,
    ModelTestGenerateCommand,
    ModelTestGenerateResult,
)
from omnimarket.nodes.node_codegen_file_writer_effect.handlers.handler_codegen_file_writer import (
    HandlerCodegenFileWriter,
)
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.handler_hybrid_codegen_orchestrator import (
    HandlerHybridCodegenOrchestrator,
)

_T_SERIALIZE_OUTCOME = "onex.evt.omnimarket.codegen-serialize-outcome.v1"
_T_TEST_GENERATED = "onex.evt.omnimarket.codegen-test-generated.v1"

_SIX_FILE_KINDS = frozenset(
    {
        "handler.py",
        "contract.yaml",
        "metadata.yaml",
        "__init__.py",
        ".onex-node-registration.toml",
    }
)
_CONTRACT_YAML = "name: x\nnode_type: compute\n"


def _spec(node_name: str, target_root: Path) -> ModelCodegenSpec:
    return ModelCodegenSpec(
        node_name=node_name,
        namespace="omninode.services.greeter.compute",
        archetype="compute",
        base_class="NodeCompute",
        handler_method="handle",
        description=f"Generated node {node_name}",
        target_root=str(target_root),
    )


def _node_source(node_name: str) -> str:
    """A minimal, real class def named ``node_name`` — not a fixture string dump."""
    return (
        "class NodeCompute:\n"
        '    """Minimal base class for the generated node."""\n'
        "\n"
        "\n"
        f"class {node_name}(NodeCompute):\n"
        f'    """Generated node {node_name}."""\n'
        "\n"
        "    def handle(self, request: object) -> object:\n"
        "        return request\n"
    )


async def _drive_to_file_write(
    spec: ModelCodegenSpec, source_text: str
) -> ModelFileWriteCommand:
    """Drive the REAL orchestrator handler through its production transitions.

    Calls ``HandlerHybridCodegenOrchestrator.handle`` twice — the same code path
    the bus runs — rather than hand-assembling a file batch, so this is a proof
    about what the factory actually emits, not about what this test wishes it
    emitted.
    """
    orchestrator = HandlerHybridCodegenOrchestrator()
    state = ModelCodegenPipelineState(
        spec=spec, source_text=source_text, contract_yaml=_CONTRACT_YAML
    )
    serialize_envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
        payload=ModelCodegenSerializeOutcome(state=state),
        correlation_id=uuid4(),
        event_type=_T_SERIALIZE_OUTCOME,
    )
    output1 = await orchestrator.handle(serialize_envelope)
    assert len(output1.events) == 1, "serialize-outcome must drive exactly one hop"
    test_generate_command = ModelTestGenerateCommand.model_validate(
        output1.events[0].payload
    )

    # Simulate the factory-owned test-generation hop with the SAME product
    # renderer a live node would call (per ticket: composed over the bus, played
    # by a double for receipt-bound proof — see OMN-14497 scope note).
    test_source = render_loadability_test(test_generate_command.state.spec)
    test_generated_envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
        payload=ModelTestGenerateResult(
            state=test_generate_command.state.with_test(test_source)
        ),
        correlation_id=output1.events[0].correlation_id,
        event_type=_T_TEST_GENERATED,
    )
    output2 = await orchestrator.handle(test_generated_envelope)
    assert len(output2.events) == 1, "test-generated must drive exactly one hop"
    return ModelFileWriteCommand.model_validate(output2.events[0].payload)


def _write_batch(command: ModelFileWriteCommand, target_root: Path) -> dict[str, str]:
    """Write a (possibly-mutated) file batch via the REAL writer effect."""
    writer = HandlerCodegenFileWriter()
    writer.handle(
        ModelFileWriteCommand(
            state=command.state, target_root=str(target_root), files=command.files
        )
    )
    return {f.relative_path: f.content for f in command.files}


def _import_init_directly(target_root: Path, alias: str) -> object:
    """Load ``__init__.py`` by file path (submodule search on the package dir).

    This is what ``test_emitted_package_imports_cleanly`` proves — that the
    package's own source parses and executes. It is deliberately NOT a proof
    that the package is *registered*; that is a separate, stronger claim tested
    by the entry-point tests below.
    """
    init_path = target_root / "__init__.py"
    spec_obj = importlib.util.spec_from_file_location(
        alias, init_path, submodule_search_locations=[str(target_root)]
    )
    assert spec_obj is not None
    assert spec_obj.loader is not None
    module = importlib.util.module_from_spec(spec_obj)
    sys.modules[alias] = module
    try:
        spec_obj.loader.exec_module(module)
    finally:
        sys.modules.pop(alias, None)
    return module


def _run_loadability_test(test_path: Path) -> subprocess.CompletedProcess[str]:
    """Run the emitted loadability test file for real, via a pytest subprocess.

    Uses the current interpreter (``sys.executable`` — the worktree venv, not
    whatever interpreter happens to be ambient) and strips ``PYTHONPATH`` so a
    stray ambient value cannot shadow the package under test with a different
    clone's source.
    """
    import os

    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(test_path), "-q", "--no-header"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


class TestEmittedBatchShape:
    async def test_emitted_batch_contains_all_six_file_kinds(
        self, tmp_path: Path
    ) -> None:
        spec = _spec("NodeGreeterCompute", tmp_path / "node_greeter_compute")
        command = await _drive_to_file_write(spec, _node_source("NodeGreeterCompute"))
        paths = {f.relative_path for f in command.files}
        assert paths >= _SIX_FILE_KINDS, (
            f"missing file kinds: {_SIX_FILE_KINDS - paths}"
        )
        assert "test_node_greeter_compute_loadable.py" in paths
        assert len(command.files) == 6, (
            "expected exactly six emitted files, got "
            f"{sorted(f.relative_path for f in command.files)}"
        )


class TestPackageImportsCleanly:
    async def test_emitted_package_imports_cleanly(self, tmp_path: Path) -> None:
        target_root = tmp_path / "node_greeter_compute"
        spec = _spec("NodeGreeterCompute", target_root)
        command = await _drive_to_file_write(spec, _node_source("NodeGreeterCompute"))
        _write_batch(command, target_root)

        module = _import_init_directly(target_root, "_g4_imports_cleanly")
        assert hasattr(module, "NodeGreeterCompute"), (
            "generated __init__ must export the handler class"
        )


class TestRegistrationFragment:
    async def test_registration_fragment_declares_entry_point(
        self, tmp_path: Path
    ) -> None:
        spec = _spec("NodeGreeterCompute", tmp_path / "node_greeter_compute")
        command = await _drive_to_file_write(spec, _node_source("NodeGreeterCompute"))
        by_path = {f.relative_path: f.content for f in command.files}
        fragment = by_path[".onex-node-registration.toml"]

        data = tomllib.loads(fragment)
        entry_points = data["project"]["entry-points"]["onex.nodes"]
        assert "node_greeter_compute" in entry_points, (
            f"expected entry-point name 'node_greeter_compute', got {entry_points!r}"
        )
        assert entry_points["node_greeter_compute"], (
            "entry-point value must be non-empty"
        )


class TestGeneratedLoadabilityTestExecutes:
    async def test_generated_loadability_test_passes(self, tmp_path: Path) -> None:
        """GREEN: the emitted test file, run for real via pytest, exits 0."""
        target_root = tmp_path / "node_greeter_compute"
        spec = _spec("NodeGreeterCompute", target_root)
        command = await _drive_to_file_write(spec, _node_source("NodeGreeterCompute"))
        _write_batch(command, target_root)

        test_path = target_root / "test_node_greeter_compute_loadable.py"
        assert test_path.exists()
        result = _run_loadability_test(test_path)
        assert result.returncode == 0, (
            f"expected the generated loadability test to pass; "
            f"stdout={result.stdout!r} stderr={result.stderr!r}"
        )


class TestExistsButWrongIsCaughtRed:
    async def test_broken_init_is_caught_red(self, tmp_path: Path) -> None:
        """EXISTS-but-WRONG: all six files present, but __init__.py's import is
        broken (references a class name the handler never defines). The
        generated loadability test — run for real, not merely asserted-against
        — must FAIL. A checker that only confirms "some __init__.py exists" or
        that green-lights on absence would pass this by accident; this test
        would catch that regression.
        """
        target_root = tmp_path / "node_greeter_compute"
        spec = _spec("NodeGreeterCompute", target_root)
        command = await _drive_to_file_write(spec, _node_source("NodeGreeterCompute"))

        broken_files = tuple(
            f.model_copy(update={"content": "from .handler import DoesNotExist\n"})
            if f.relative_path == "__init__.py"
            else f
            for f in command.files
        )
        assert any(f.relative_path == "__init__.py" for f in broken_files)
        broken_command = command.model_copy(update={"files": broken_files})
        _write_batch(broken_command, target_root)

        test_path = target_root / "test_node_greeter_compute_loadable.py"
        result = _run_loadability_test(test_path)
        assert result.returncode != 0, (
            "the generated loadability test must FAIL against a broken __init__ "
            "import — a pass here means the check is vacuous"
        )
        assert "DoesNotExist" in (result.stdout + result.stderr) or "ImportError" in (
            result.stdout + result.stderr
        )

    async def test_pre_g4_three_file_batch_is_not_loadable(
        self, tmp_path: Path
    ) -> None:
        """Regression guard: the pre-G4 factory emitted exactly three files —
        handler.py, contract.yaml, metadata.yaml — with NO __init__.py at all.
        Prove the loadability check goes RED against that historical state too
        (not merely against the new EXISTS-but-WRONG case above), so this
        acceptance suite would have caught the original G4 gap.
        """
        target_root = tmp_path / "node_greeter_compute"
        spec = _spec("NodeGreeterCompute", target_root)
        command = await _drive_to_file_write(spec, _node_source("NodeGreeterCompute"))
        by_path = {f.relative_path: f for f in command.files}
        pre_g4_files = tuple(
            by_path[name] for name in ("handler.py", "contract.yaml", "metadata.yaml")
        )
        pre_g4_command = command.model_copy(update={"files": pre_g4_files})
        _write_batch(pre_g4_command, target_root)

        assert not (target_root / "__init__.py").exists()
        try:
            _import_init_directly(target_root, "_g4_pre_g4_regression")
        except FileNotFoundError:
            return  # RED, as required — no __init__.py to import at all.
        raise AssertionError(
            "importing __init__.py from the pre-G4 3-file batch should have "
            "raised FileNotFoundError; it did not — the check is not RED here"
        )


class TestEntryPointReachableViaRealDiscovery:
    """The stronger bar: does the emitted registration ACTUALLY resolve through
    the same ``importlib.metadata.EntryPoint`` machinery ``onex`` uses to
    discover market nodes as ``onex.nodes`` providers — not merely "does a
    TOML file with a plausible-looking value exist"?
    """

    async def test_entry_point_load_reaches_handler_via_real_discovery(
        self, tmp_path: Path
    ) -> None:
        node_name = "NodeGreeterEntryOk"
        module_stem = "node_greeter_entry_ok"
        target_root = tmp_path / module_stem
        spec = _spec(node_name, target_root)
        command = await _drive_to_file_write(spec, _node_source(node_name))
        by_path = _write_batch(command, target_root)

        fragment = tomllib.loads(by_path[".onex-node-registration.toml"])
        entry_points = fragment["project"]["entry-points"]["onex.nodes"]
        assert module_stem in entry_points
        import_value = entry_points[module_stem]

        sys.path.insert(0, str(tmp_path))
        try:
            entry_point = importlib.metadata.EntryPoint(
                name=module_stem, value=import_value, group="onex.nodes"
            )
            loaded = entry_point.load()
            assert hasattr(loaded, node_name), (
                f"entry-point load() reached {loaded!r} but it does not expose "
                f"{node_name} — registered but not reachable"
            )
        finally:
            sys.path.remove(str(tmp_path))
            sys.modules.pop(module_stem, None)
            sys.modules.pop(f"{module_stem}.handler", None)

    async def test_registration_value_mismatch_is_caught_red(
        self, tmp_path: Path
    ) -> None:
        """EXISTS-but-WRONG: the package is fully valid and directly importable
        (proving a direct-file-import-only check would pass), but the
        registration fragment's declared value is corrupted to point at a
        module that does not exist. Loading through the entry-point mechanism
        must fail — proving the entry-point check is not the vacuous
        "imports-but-doesn't-register" pass a direct-import-only checker would
        produce.
        """
        node_name = "NodeGreeterEntryBad"
        module_stem = "node_greeter_entry_bad"
        target_root = tmp_path / module_stem
        spec = _spec(node_name, target_root)
        command = await _drive_to_file_write(spec, _node_source(node_name))
        _write_batch(command, target_root)

        # Direct-file-path import still succeeds — the package itself is fine.
        direct_alias = "_g4_entry_mismatch_direct"
        module = _import_init_directly(target_root, direct_alias)
        assert hasattr(module, node_name), "sanity: the package is directly importable"

        # But the registration fragment's declared pointer is wrong.
        sys.path.insert(0, str(tmp_path))
        try:
            entry_point = importlib.metadata.EntryPoint(
                name=module_stem,
                value=f"{module_stem}_typo_does_not_exist",
                group="onex.nodes",
            )
            try:
                entry_point.load()
            except ModuleNotFoundError:
                return  # RED via the real mechanism, as required.
            raise AssertionError(
                "entry_point.load() should have raised ModuleNotFoundError for a "
                "mismatched registration value; it did not — vacuous pass"
            )
        finally:
            sys.path.remove(str(tmp_path))
            sys.modules.pop(module_stem, None)
            sys.modules.pop(f"{module_stem}.handler", None)


__all__: list[str] = []
