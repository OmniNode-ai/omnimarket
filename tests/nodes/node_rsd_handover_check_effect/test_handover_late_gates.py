# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two late gates, the boundary examples and the environment's own bytes (OMN-28852)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import JsonValue

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    HandlerRsdHandoverCheck,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckPolicy,
    ModelRsdHandoverCheckResult,
    ModelRsdRepositoryChecks,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    build_request,
    load_policy,
    resolve_policy,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE = REPO_ROOT / "tests/fixtures/rsd_handover_check/unbound_delivered_label.yaml"

PASSES = "def test_it():\n    assert True\n"
FACT_GATE_ENTRY = "src/omnimarket/nodes/node_deployment_fact_gate_effect/__init__.py"
UNIMPORTED_SCRIPT = "scripts/ci/check_unimported_handlers.py"


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(dict(os.environ)),
    )
    return done.stdout


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _contract(*, delivers: str = '["AC1"]') -> str:
    text = FIXTURE.read_text(encoding="utf-8").replace(
        "@PYTEST@", f"{sys.executable} -m pytest"
    )
    one_criterion = text.replace(
        '      - id: "AC2"\n        statement: "AC2: the second behaviour"\n', ""
    )
    assert one_criterion != text
    return one_criterion.replace('["AC1", "AC2"]', delivers)


def _repo(
    tmp_path: Path,
    *,
    contract: str | None = None,
    base_files: dict[str, str] | None = None,
    change_files: dict[str, str] | None = None,
    advance_dev: bool = False,
) -> Path:
    """The fixture repository of the other hand-over tests, with ``.venv`` ignored."""
    remote = tmp_path / "omnimarket.git"
    subprocess.run(
        ["git", "init", "--bare", "-q", str(remote)],
        check=True,
        env=scrub_git_location_env(dict(os.environ)),
    )
    root = tmp_path / "job"
    subprocess.run(
        ["git", "init", "-q", "-b", "dev", str(root)],
        check=True,
        env=scrub_git_location_env(dict(os.environ)),
    )
    _git(root, "config", "user.email", "fixture@example.invalid")
    _git(root, "config", "user.name", "fixture")
    _git(root, "remote", "add", "origin", str(remote))
    _write(root, ".gitignore", "__pycache__/\n.pytest_cache/\n.onex_state/\n.venv/\n")
    _write(root, "value.txt", "1\n")
    _write(root, "tests/test_value.py", PASSES)
    _write(root, "tests/gates/test_gate.py", PASSES)
    for rel, text in (base_files or {}).items():
        _write(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    _git(root, "push", "-q", "origin", "dev")
    _git(root, "switch", "-qc", "change")
    _write(root, "value.txt", "2\n")
    _write(root, "tests/test_selected.py", PASSES)
    if contract is not None:
        _write(root, "contracts/OMN-1.yaml", contract)
    for rel, text in (change_files or {}).items():
        _write(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    _git(root, "push", "-qu", "origin", "change")
    if advance_dev:
        _git(root, "switch", "-q", "dev")
        _write(root, "dev_moves.txt", "1\n")
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "dev moves")
        _git(root, "push", "-q", "origin", "dev")
        _git(root, "switch", "-q", "change")
    return root


class _Store:
    """The settings store's read side: one record, or none."""

    def __init__(self, document: dict[str, JsonValue] | None = None) -> None:
        self._document = document

    async def read_current(self, overlay_id: str) -> dict[str, JsonValue] | None:
        return None if self._document is None else {"document": self._document}


class _Ticket:
    """The live ticket's read side: the given criteria."""

    def read(self, ticket_id: str) -> Any:
        class _Read:
            description = (
                "## Acceptance criteria\n\n- [ ] AC1: the file holds the value\n"
            )
            unavailable_reason = ""

        return _Read()


def _policy(**update: object) -> ModelRsdHandoverCheckPolicy:
    update["repositories"] = {"omnimarket": ModelRsdRepositoryChecks()}
    return load_policy().model_copy(update=update)


def _check(
    root: Path,
    *,
    policy: ModelRsdHandoverCheckPolicy | None = None,
    store: _Store | None = None,
    boundary_file: str = "",
    gates: tuple[Any, Any] | None = None,
) -> ModelRsdHandoverCheckResult:
    request = build_request(
        "OMN-1", str(root), "origin/dev", policy or _policy(), store or _Store()
    )
    request = request.model_copy(update={"boundary_examples_file": boundary_file})
    reader = _Ticket()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(handler_module, "BusTicketReader", lambda **_: reader)
        if gates is not None:
            fact, unimported = gates
            patch.setattr(handler_module, "_fact_gate_command", fact)
            patch.setattr(handler_module, "_unimported_command", unimported)
        return HandlerRsdHandoverCheck().handle(request)


def _ran(result: ModelRsdHandoverCheckResult) -> str:
    return "\n".join(result.notes)


def _constant(argv: list[str] | None) -> Any:
    """A stand-in gate command: the argv as given, or None for a repository without it."""

    def _command(_root: Path, _base: str | None = None) -> list[str] | None:
        return argv

    return _command


def _with_gates(
    tmp_path: Path,
    name: str,
    *,
    fact: str | None = None,
    unimported: str | None = None,
) -> tuple[Path, Any, Any]:
    """One fixture repository whose committed stand-in gates answer as asked."""
    root = _repo(
        tmp_path / name,
        contract=_contract(),
        base_files={
            rel: body
            for rel, body in (
                ("scripts/ci/fake_fact_gate.py", fact),
                ("scripts/ci/fake_unimported_gate.py", unimported),
            )
            if body is not None
        },
    )
    fact_command = (
        None
        if fact is None
        else _constant([sys.executable, str(root / "scripts/ci/fake_fact_gate.py")])
    )
    unimported_command = (
        None
        if unimported is None
        else _constant(
            [sys.executable, str(root / "scripts/ci/fake_unimported_gate.py")]
        )
    )
    return root, fact_command, unimported_command


RED_GATE = "import sys\nsys.exit(1)\n"
GREEN_GATE = "import sys\nsys.exit(0)\n"
REFUSED_GATE = "import sys\nsys.exit(2)\n"
NOT_STARTED_GATE = "import sys\nsys.exit(127)\n"


def test_handover_asks_the_two_gates(tmp_path: Path) -> None:
    # A repository without the gate and without the script says so and stays green.
    root = _repo(tmp_path, contract=_contract())
    plain = _check(root)
    assert "deployment-fact-gate: not asked" in _ran(plain), plain
    assert "check-unimported-handlers: not asked" in _ran(plain), plain
    assert plain.verdict is EnumHandoverVerdict.READY, plain

    # A red of either gate is NOT-READY with its own name.
    root, fact, _none = _with_gates(tmp_path, "fact_red", fact=RED_GATE)
    red = _check(root, gates=(fact, _constant(None)))
    assert red.verdict is EnumHandoverVerdict.NOT_READY, red
    assert red.item == "deployment-fact-gate", red

    root, _none, unimported = _with_gates(
        tmp_path, "unimported_red", unimported=RED_GATE
    )
    red = _check(root, gates=(_constant(None), unimported))
    assert red.verdict is EnumHandoverVerdict.NOT_READY, red
    assert red.item == "check-unimported-handlers", red

    # One that could not run is CANNOT-CHECK with its name.
    root, refused, _none = _with_gates(tmp_path, "fact_refused", fact=REFUSED_GATE)
    grey = _check(root, gates=(refused, _constant(None)))
    assert grey.verdict is EnumHandoverVerdict.CANNOT_CHECK, grey
    assert "deployment-fact-gate" in grey.why, grey
    assert "could not run" in grey.why, grey

    root, _none, not_started = _with_gates(
        tmp_path, "unimported_dead", unimported=NOT_STARTED_GATE
    )
    grey = _check(root, gates=(_constant(None), not_started))
    assert grey.verdict is EnumHandoverVerdict.CANNOT_CHECK, grey
    assert "check-unimported-handlers" in grey.why, grey

    # A green gate changes no verdict.
    root, green, _none = _with_gates(tmp_path, "fact_green", fact=GREEN_GATE)
    fine = _check(root, gates=(green, _constant(None)))
    assert fine.verdict is EnumHandoverVerdict.READY, fine
    assert "deployment-fact-gate: green" in _ran(fine), fine


def test_handover_asks_the_two_gates_by_their_documented_commands(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    assert handler_module._fact_gate_command(root, "abc123") is None
    assert handler_module._unimported_command(root) is None

    marked = _repo(
        tmp_path / "marked",
        change_files={
            FACT_GATE_ENTRY: "# fixture marker\n",
            UNIMPORTED_SCRIPT: GREEN_GATE,
        },
    )
    fact = handler_module._fact_gate_command(marked, "abc123")
    assert fact == [
        "env",
        f"PYTHONPATH={marked / 'src'}",
        sys.executable,
        "-m",
        "omnimarket.nodes.node_deployment_fact_gate_effect",
        "--base",
        "abc123",
        "--repo-root",
        str(marked),
    ], fact
    unimported = handler_module._unimported_command(marked)
    assert unimported == [sys.executable, str(marked / UNIMPORTED_SCRIPT)]


def test_handover_asks_the_two_gates_against_the_merge_base_not_the_tip(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        advance_dev=True,
        change_files={FACT_GATE_ENTRY: "# fixture marker\n"},
    )
    real = handler_module._fact_gate_command
    asked: list[tuple[str, list[str]]] = []

    def recording(tree: Path, base: str) -> list[str] | None:
        argv = real(tree, base)
        asked.append((base, list(argv or [])))
        return argv

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(handler_module, "_fact_gate_command", recording)
        _check(root)

    merge_base = _git(root, "merge-base", "origin/dev", "HEAD").strip()
    dev_tip = _git(root, "rev-parse", "origin/dev").strip()
    assert merge_base != dev_tip
    assert asked, "the deployment-fact gate was never asked"
    base, argv = asked[0]
    assert base == merge_base, (base, merge_base)
    assert argv[argv.index("--base") + 1] == merge_base, argv


def test_handover_asks_the_two_gates_and_hides_no_red(
    tmp_path: Path,
) -> None:
    # The confirmed red is named although the other gate could not run.
    root, fact_red, unimported_grey = _with_gates(
        tmp_path, "hidden", fact=RED_GATE, unimported=REFUSED_GATE
    )
    result = _check(root, gates=(fact_red, unimported_grey))
    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    assert result.item == "deployment-fact-gate", result

    # The other way round: the unimported gate's red keeps its own name too.
    root, fact_green, unimported_red = _with_gates(
        tmp_path, "hidden_other", fact=GREEN_GATE, unimported=RED_GATE
    )
    result = _check(root, gates=(fact_green, unimported_red))
    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    assert result.item == "check-unimported-handlers", result

    # Both red: both are named, the second is not hidden behind the first.
    root, fact_red, unimported_red = _with_gates(
        tmp_path, "both", fact=RED_GATE, unimported=RED_GATE
    )
    result = _check(root, gates=(fact_red, unimported_red))
    assert "red: deployment-fact-gate" in result.notes, result
    assert "red: check-unimported-handlers" in result.notes, result


def test_handover_asks_the_two_gates_a_crashed_gate_is_not_a_red(
    tmp_path: Path,
) -> None:
    # A gate that raised exits 1 like a red one; it judged nothing.
    root, _none, crashed = _with_gates(
        tmp_path, "crashed", unimported="raise RuntimeError('boom')\n"
    )

    result = _check(root, gates=(_constant(None), crashed))

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert "check-unimported-handlers could not run" in result.why, result


def test_handover_integrated_unimported_head_is_refused_and_its_repair_is_not(
    tmp_path: Path,
) -> None:
    # The repository's own check script, on a change that adds a handler nothing imports.
    script = {
        rel: (REPO_ROOT / rel).read_text(encoding="utf-8")
        for rel in (
            UNIMPORTED_SCRIPT,
            "src/omnimarket/handlers/unimported_handler_baseline.py",
        )
    }
    handler = "src/omnimarket/nodes/node_late/handlers/handler_late.py"
    lone = {handler: "class HandlerLate:\n    pass\n"}
    refused = _repo(
        tmp_path / "refused",
        contract=_contract(),
        base_files=script,
        change_files=lone,
    )
    repaired = _repo(
        tmp_path / "repaired",
        contract=_contract(),
        base_files=script,
        change_files={
            **lone,
            "src/omnimarket/nodes/node_late/__init__.py": (
                "from .handlers.handler_late import HandlerLate\n"
            ),
        },
    )

    red = _check(refused)
    green = _check(repaired)

    assert red.verdict is EnumHandoverVerdict.NOT_READY, red
    assert red.item == "check-unimported-handlers", red
    assert "HandlerLate" in red.tail, red
    assert "check-unimported-handlers: green" in _ran(green), green
    assert "red: check-unimported-handlers" not in green.notes, green


def test_handover_asks_the_two_gates_one_that_could_not_start(
    tmp_path: Path,
) -> None:
    root, _none, not_started = _with_gates(
        tmp_path, "dead", unimported=NOT_STARTED_GATE
    )

    result = _check(root, gates=(_constant(None), not_started))
    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert "check-unimported-handlers" in result.why, result
    assert result.item == "", result


def test_boundary_example_per_criterion(tmp_path: Path) -> None:
    root = _repo(tmp_path, contract=_contract())

    # No file named: the delivered criterion without an example is named as missing.
    none_named = _check(root)
    assert "boundary examples: missing=AC1" in _ran(none_named), none_named
    assert "boundary examples: not required" in _ran(none_named), none_named
    assert "the check does not run them" in _ran(none_named), none_named
    assert none_named.verdict is EnumHandoverVerdict.READY, none_named

    # Required by the settings record: the hand-over is refused.
    required = _check(root, policy=_policy(boundary_examples_required=True))
    assert required.verdict is EnumHandoverVerdict.NOT_READY, required
    assert required.item == "boundary-examples:missing=AC1", required

    # A complete example (criterion, real caller, input, observed answer) settles it.
    file = tmp_path / "examples.json"
    file.write_text(
        json.dumps(
            [
                {
                    "criterion": "AC1",
                    "caller": "runtime_rsd_handover_check.main",
                    "input": "value.txt=2",
                    "observed_answer": "RSD-HANDOVER READY owed=0",
                }
            ]
        ),
        encoding="utf-8",
    )
    settled = _check(
        root,
        policy=_policy(boundary_examples_required=True),
        boundary_file=str(file),
    )
    assert settled.verdict is EnumHandoverVerdict.READY, settled
    assert "boundary examples: missing=" not in _ran(settled), settled

    # An empty field in an example counts as missing.
    file.write_text(
        json.dumps(
            [
                {
                    "criterion": "AC1",
                    "caller": "",
                    "input": "value.txt=2",
                    "observed_answer": "RSD-HANDOVER READY owed=0",
                }
            ]
        ),
        encoding="utf-8",
    )
    empty_field = _check(
        root,
        policy=_policy(boundary_examples_required=True),
        boundary_file=str(file),
    )
    assert empty_field.verdict is EnumHandoverVerdict.NOT_READY, empty_field
    assert empty_field.item == "boundary-examples:missing=AC1", empty_field

    # A field that holds only blanks counts as empty.
    file.write_text(
        json.dumps(
            [
                {
                    "criterion": "AC1",
                    "caller": "  ",
                    "input": "value.txt=2",
                    "observed_answer": "RSD-HANDOVER READY owed=0",
                }
            ]
        ),
        encoding="utf-8",
    )
    blank_field = _check(
        root,
        policy=_policy(boundary_examples_required=True),
        boundary_file=str(file),
    )
    assert blank_field.item == "boundary-examples:missing=AC1", blank_field

    # A file that holds no list is not read as "no examples".
    file.write_text("{}", encoding="utf-8")
    no_list = _check(root, boundary_file=str(file))
    assert no_list.verdict is EnumHandoverVerdict.CANNOT_CHECK, no_list

    # A file that is not readable ends the check as CANNOT-CHECK.
    unread = _check(
        root,
        boundary_file=str(tmp_path / "no-such-examples.json"),
    )
    assert unread.verdict is EnumHandoverVerdict.CANNOT_CHECK, unread
    assert "boundary examples" in unread.why, unread


def test_boundary_example_per_criterion_an_unset_record_is_not_required(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract())

    # The record unset: not required, and the answer says so.
    unset = _check(root, store=_Store())
    assert unset.verdict is EnumHandoverVerdict.READY, unset
    assert "boundary examples: not required" in _ran(unset), unset

    # The record set to no: still not required.
    stored_no = _check(root, store=_Store({"boundary_examples_required": False}))
    assert stored_no.verdict is EnumHandoverVerdict.READY, stored_no
    assert "boundary examples: not required" in _ran(stored_no), stored_no

    # The record set to yes: the refusal comes from the store, not from the default.
    stored_yes = _check(root, store=_Store({"boundary_examples_required": True}))
    assert stored_yes.verdict is EnumHandoverVerdict.NOT_READY, stored_yes
    assert stored_yes.item == "boundary-examples:missing=AC1", stored_yes

    # A value of the wrong type reads as unset, never as required.
    stored_wrong = _check(root, store=_Store({"boundary_examples_required": "yes"}))
    assert stored_wrong.verdict is EnumHandoverVerdict.READY, stored_wrong
    assert "boundary examples: not required" in _ran(stored_wrong), stored_wrong


def _invented_environment(root: Path, *, linked: bool) -> None:
    """Two invented packages: copied files, or one file the second package links."""
    packages = root / ".venv/lib/python3.12/site-packages"
    one = packages / "invented_one"
    two = packages / "invented_two"
    one.mkdir(parents=True, exist_ok=True)
    two.mkdir(parents=True, exist_ok=True)
    (one / "module.py").write_text("value = '" + "x" * 20000 + "'\n", encoding="utf-8")
    if linked:
        os.link(one / "module.py", two / "module.py")
    else:
        (two / "module.py").write_text(
            "value = '" + "y" * 20000 + "'\n", encoding="utf-8"
        )


def test_environment_own_bytes(tmp_path: Path) -> None:
    copied = _repo(tmp_path, contract=_contract())
    _invented_environment(copied, linked=False)

    # The ceiling unset: not judged, and the answer says so.
    unset = _check(copied)
    assert unset.verdict is EnumHandoverVerdict.READY, unset
    assert "environment own bytes: not judged" in _ran(unset), unset

    # A copied environment above the ceiling is named and refuses the hand-over.
    refused = _check(copied, policy=_policy(environment_own_bytes_ceiling_bytes=4096))
    assert refused.verdict is EnumHandoverVerdict.NOT_READY, refused
    assert refused.item == "environment-own-bytes", refused
    assert "one link" in _ran(refused), refused

    # The ceiling comes from the settings store, not from the code.
    from_store = _check(
        copied, store=_Store({"environment_own_bytes_ceiling_bytes": 4096})
    )
    assert from_store.verdict is EnumHandoverVerdict.NOT_READY, from_store
    assert from_store.item == "environment-own-bytes", from_store

    # A linked environment owns no bytes of its own and passes the same ceiling.
    linked_root = _repo(tmp_path / "linked", contract=_contract())
    _invented_environment(linked_root, linked=True)
    passed = _check(
        linked_root, policy=_policy(environment_own_bytes_ceiling_bytes=4096)
    )
    assert passed.verdict is EnumHandoverVerdict.READY, passed
    assert "environment own bytes: 0 " in _ran(passed), passed

    # A repository with no environment directory owns no bytes either.
    bare = _repo(tmp_path / "bare", contract=_contract())
    none_built = _check(bare, policy=_policy(environment_own_bytes_ceiling_bytes=4096))
    assert none_built.verdict is EnumHandoverVerdict.READY, none_built
    assert "environment own bytes: no environment" in _ran(none_built), none_built


def test_environment_own_bytes_an_unset_ceiling_is_not_judged(
    tmp_path: Path,
) -> None:
    copied = _repo(tmp_path, contract=_contract())
    _invented_environment(copied, linked=False)

    result = _check(copied, store=_Store())

    assert result.verdict is EnumHandoverVerdict.READY, result
    assert "environment own bytes: not judged" in _ran(result), result
    assert "environment-own-bytes" not in result.item + result.why, result


def test_environment_own_bytes_hard_links_are_not_own_bytes(
    tmp_path: Path,
) -> None:
    linked_root = _repo(tmp_path, contract=_contract())
    _invented_environment(linked_root, linked=True)

    result = _check(
        linked_root, policy=_policy(environment_own_bytes_ceiling_bytes=4096)
    )

    assert result.verdict is EnumHandoverVerdict.READY, result
    assert "environment own bytes: 0 " in _ran(result), result


def test_boundary_and_environment_settings_resolve_from_the_store() -> None:
    policy = load_policy()
    assert policy.boundary_examples_required is False
    assert policy.environment_own_bytes_ceiling_bytes is None

    kept = resolve_policy(policy, _Store())
    assert kept.boundary_examples_required is False
    assert kept.environment_own_bytes_ceiling_bytes is None

    stored = resolve_policy(
        policy,
        _Store(
            {
                "boundary_examples_required": True,
                "environment_own_bytes_ceiling_bytes": 4096,
            }
        ),
    )
    assert stored.boundary_examples_required is True
    assert stored.environment_own_bytes_ceiling_bytes == 4096

    # Values of the wrong type read as unset.
    wrong = resolve_policy(
        policy,
        _Store(
            {
                "boundary_examples_required": "yes",
                "environment_own_bytes_ceiling_bytes": -1,
            }
        ),
    )
    assert wrong.boundary_examples_required is False
    assert wrong.environment_own_bytes_ceiling_bytes is None
