# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hand-over check runs omnibase_infra's ONEX Validators job (OMN-28204 AC13).

The fixture repository carries a stand-in for each script the job's steps run; a step is red
when the change adds the file named for it under ``red/``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    load_policy,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    ADJACENCY,
    PASSES,
    _check,
    _contract,
    _git,
    _repo,
)

pytestmark = pytest.mark.unit

# The fixture contract's evidence test, red on the base as the check asks.
SHOWS_CHANGE = "def test_it():\n    assert open('value.txt').read() == '2\\n'\n"
STAND_IN = """import pathlib
import sys

key = "-".join([pathlib.Path(sys.argv[0]).stem, *sys.argv[1:2]])
if pathlib.Path("red", key).exists():
    print(f"FAIL {key}")
    sys.exit(1)
print("ok")
"""
IO_PURITY = """from pathlib import Path


class TestCIGateIOPurity:
    def test_pure(self):
        assert not Path("red/io-purity").exists()
"""
SCRIPTS = (
    "scripts/validate.py",
    "scripts/ci/check_incident_replay_coverage.py",
    "scripts/validation/check_published_events_consistency.py",
    "scripts/batch_validate_node_contracts.py",
    "scripts/ci/validate_lab_proof_profiles.py",
    "scripts/ci/check_no_credential_in_log.py",
)
# Each blocking step of the job and what turns its stand-in red.
STEPS = {
    "validators-architecture-layers": "red/validate-architecture_layers",
    "validators-unused-exemptions": "red/validate-unused_exemptions",
    "validators-all": "red/validate-all",
    "validators-io-purity": "red/io-purity",
    "validators-incident-replay": "red/check_incident_replay_coverage",
    "validators-orchestrator-reducer-state": "red/validate-orchestrator_reducer_state",
    "validators-markdown-links": "red/validate-markdown_links",
    "validators-db-quality-gate": "red/validate-db_quality_gate",
    "validators-no-consul": "src/probe.env",
    "validators-published-events": "red/check_published_events_consistency",
    "validators-contract-batch": "red/batch_validate_node_contracts---verbose",
    "validators-lab-proof-profiles": "red/validate_lab_proof_profiles",
    "validators-lab-proof-profiles-self-test": "red/validate_lab_proof_profiles---self-test",
    "validators-credential-in-log": "red/check_no_credential_in_log---root",
    "validators-credential-in-log-self-test": "red/check_no_credential_in_log---mode=self-test",
    "validators-spdx-headers": "src/no_header.py",
}
# The year omnibase_core's header check expects.
HEADER = (
    "# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.\n# SPDX-License-Identifier: MIT\n"
)


def _infra_repo(tmp_path: Path, change_files: dict[str, str]) -> Path:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            ".pre-commit-config.yaml": "repos: []\n",
            "src/keep.txt": "kept\n",
            "scripts/ci/test_selection_adjacency.yaml": HEADER + ADJACENCY,
            **dict.fromkeys(SCRIPTS, HEADER + STAND_IN),
            "tests/audit/test_io_violations.py": HEADER + IO_PURITY,
            # The base passes the header step, as the repository's own base does.
            "tests/gates/test_gate.py": HEADER + PASSES,
            "tests/test_triggered.py": HEADER + PASSES,
            "tests/test_not_triggered.py": HEADER + PASSES,
            "tests/test_value.py": HEADER + PASSES,
        },
        change_files={
            **change_files,
            "tests/test_value.py": HEADER + SHOWS_CHANGE,
            "tests/test_selected.py": HEADER + PASSES,
        },
    )
    _git(
        root, "remote", "set-url", "origin", "git@example.invalid:o/omnibase_infra.git"
    )
    return root


def _infra_check(root: Path) -> ModelRsdHandoverCheckResult:
    """The contract's own validator commands, without the gates tested elsewhere."""
    policy = load_policy()
    infra = policy.repositories["omnibase_infra"]
    only = infra.model_copy(
        update={
            "commands": {
                name: argv
                for name, argv in infra.commands.items()
                if name.startswith("validators-")
            },
            "hooks": (),
            "tests": (),
        }
    )
    return _check(
        root,
        policy=policy.model_copy(update={"repositories": {"omnibase_infra": only}}),
    )


# What omnibase_infra's job runs, step by step ({python} is the job's interpreter).
ARGUMENTS = {
    "architecture-layers": "scripts/validate.py architecture_layers --verbose",
    "unused-exemptions": "scripts/validate.py unused_exemptions --verbose",
    "all": "scripts/validate.py all --verbose",
    "io-purity": "-m pytest tests/audit/test_io_violations.py::TestCIGateIOPurity -q --no-cov",
    "incident-replay": "scripts/ci/check_incident_replay_coverage.py",
    "orchestrator-reducer-state": "scripts/validate.py orchestrator_reducer_state --verbose",
    "markdown-links": "scripts/validate.py markdown_links --verbose",
    "db-quality-gate": "scripts/validate.py db_quality_gate --verbose",
    "published-events": "scripts/validation/check_published_events_consistency.py",
    "contract-batch": "scripts/batch_validate_node_contracts.py --verbose",
    "lab-proof-profiles": "scripts/ci/validate_lab_proof_profiles.py",
    "lab-proof-profiles-self-test": "scripts/ci/validate_lab_proof_profiles.py --self-test",
    "credential-in-log": "scripts/ci/check_no_credential_in_log.py --root src/omnibase_infra",
    "credential-in-log-self-test": (
        "scripts/ci/check_no_credential_in_log.py --mode=self-test "
        "--fixture scripts/ci/tests/fixtures/credential_in_log_fixture.py --expected 9"
    ),
}


def test_the_contract_declares_every_blocking_step_with_its_arguments() -> None:
    declared = load_policy().repositories["omnibase_infra"].commands

    assert {name for name in declared if name.startswith("validators-")} == set(STEPS)
    for step, arguments in ARGUMENTS.items():
        assert " ".join(declared[f"validators-{step}"]) == f"{{python}} {arguments}"
    assert declared["validators-no-consul"] == (
        "bash",
        "-c",
        "! grep -rn CONSUL_HOST src/",
    )
    assert " ".join(declared["validators-spdx-headers"]) == (
        "ONEX_CLI_SHOW_ALL_COMMANDS=1 {python} -m omnibase_core.cli.cli_commands "
        "spdx validate src tests scripts"
    )


def test_every_failed_step_is_named(tmp_path: Path) -> None:
    change = dict.fromkeys(STEPS.values(), HEADER + "x = 1\n")
    change["src/probe.env"] = "CONSUL_HOST=x\n"
    change["src/no_header.py"] = "x = 1\n"
    result = _infra_check(_infra_repo(tmp_path, change))

    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    for step in STEPS:
        assert f"red: {step}" in result.notes, result


def test_a_change_no_step_refuses_passes(tmp_path: Path) -> None:
    root = _infra_repo(tmp_path, {"src/fine.py": HEADER + "x = 1\n"})
    result = _infra_check(root)

    assert result.verdict is EnumHandoverVerdict.READY, result
