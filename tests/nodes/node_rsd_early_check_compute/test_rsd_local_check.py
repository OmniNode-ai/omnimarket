# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three local checks over a recorded contract (OMN-28584). Every contract here is invented."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.model_rsd_recorded_contract import ModelRsdRecordedContract
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_local_check import (
    HandlerRsdLocalCheck,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_local_check import (
    EnumLocalCheck as C,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_recorded_contract_read import (
    HandlerRsdRecordedContractRead,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_recorded_contract_read import (
    ModelRsdRecordedContractRequest,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_recorded_contract_read import (
    main as read_command,
)

pytestmark = pytest.mark.unit

COMMIT = "a" * 40
CLEAN = """
schema_version: "1.1.0"
ticket_id: OMN-1
delivers: [AC1]
requirements:
  - id: r
    acceptance:
      - {id: AC1, statement: s, integrated: true}
dod_evidence:
  - id: e
    binds_ac: [AC1]
    checks: [{check_type: behavior_proven, check_value: x}]
"""


def _codes(text: str | None, check: C, **over: Any) -> list[str]:
    values: dict[str, Any] = {
        "expected_ticket": "OMN-1",
        "commit": COMMIT,
        "path": "contracts/OMN-1.yaml",
        "sha256": None if text is None else hashlib.sha256(text.encode()).hexdigest(),
        "text": text,
    }
    values.update(over)
    result = HandlerRsdLocalCheck().handle(ModelRsdRecordedContract(**values))
    assert result.authority == "unknown"
    (found,) = [f for f in result.findings if f.check is check]
    codes = [c.value for c in found.codes]
    assert codes
    assert codes == sorted(set(codes))
    return codes


def _contract(
    delivers: str | None = "[AC1]",
    items: str = "  - {id: e, binds_ac: [AC1], checks: [{check_type: test_passes}]}",
    version: str = '"1.0.0"',
    ticket: str = "OMN-1",
    extra: str = "",
) -> str:
    lines = [f"schema_version: {version}", f"ticket_id: {ticket}"]
    if delivers is not None:
        lines.append(f"delivers: {delivers}")
    lines += [extra, "dod_evidence:", items]
    return "\n".join(lines) + "\n"


def test_early_check_local_wholly_clean() -> None:
    assert _codes(CLEAN, C.LOCAL_SCOPE) == ["DISTINCT_SCOPE"]
    assert _codes(CLEAN, C.LOCAL_EVIDENCE) == ["ALL_REFERENCED", "INTEGRATION_LINK"]
    assert _codes(CLEAN, C.BASE_CONTROL) == ["REPLAY_UNAVAILABLE"]


@pytest.mark.parametrize(
    ("delivers", "expected"),
    [
        (None, ["LIVE_SCOPE_UNKNOWN"]),
        ("[]", ["LIVE_SCOPE_UNKNOWN"]),
        ("[AC1, ac-01]", ["DUPLICATE_SCOPE"]),
        ("[AC1b, ac1B]", ["DUPLICATE_SCOPE"]),
        ("[AC1b, ac-1b]", ["DISTINCT_SCOPE"]),
        ("[AC1, first]", ["BAD_LABEL"]),
        ("[x, AC1, AC1]", ["BAD_LABEL", "DUPLICATE_SCOPE"]),
        ("[' AC1 ']", ["DISTINCT_SCOPE"]),
        ("null", ["UNREADABLE"]),
        ("AC1", ["UNREADABLE"]),
        ("[1]", ["UNREADABLE"]),
    ],
)
def test_early_check_local_scope(delivers: str | None, expected: list[str]) -> None:
    assert _codes(_contract(delivers=delivers), C.LOCAL_SCOPE) == expected


def test_early_check_local_repeated_reference_is_not_a_duplicate() -> None:
    item = "  - {id: e, binds_ac: [AC1, AC1], checks: []}\n  - {id: f, binds_ac: [AC1], checks: []}"
    assert _codes(_contract(items=item), C.LOCAL_SCOPE) == ["DISTINCT_SCOPE"]
    assert _codes(_contract(items=item), C.LOCAL_EVIDENCE) == ["ALL_REFERENCED"]


@pytest.mark.parametrize(
    "text",
    [
        None,
        "- a\n",
        "ticket_id: OMN-1\n",
        _contract(version='"2.0.0"'),
        _contract(version="1.0"),
        _contract(version='"1.x"'),
        _contract(extra="ticket_id: OMN-1"),
        _contract(extra="a: &x 1\nb: *x"),
        _contract(extra="a: !!python/name:os.system x"),
        _contract(extra="a: !custom x"),
        _contract(extra="<<: {a: 1}"),
        _contract(extra="extends: base.yaml"),
        _contract(ticket="7"),
        "a: 1\n---\nb: 2\n",
    ],
)
def test_early_check_local_unreadable(text: str | None) -> None:
    assert _codes(text, C.LOCAL_SCOPE) == ["UNREADABLE"]
    assert _codes(text, C.LOCAL_EVIDENCE) == ["UNREADABLE"]
    assert _codes(text, C.BASE_CONTROL) == ["REPLAY_UNAVAILABLE"]


def test_early_check_local_id_mismatch() -> None:
    text = _contract(ticket="OMN-2")
    assert _codes(text, C.LOCAL_SCOPE) == ["ID_MISMATCH"]
    assert _codes(text, C.LOCAL_EVIDENCE) == ["UNREADABLE"]


def test_early_check_local_digest_that_differs_is_unreadable() -> None:
    assert _codes(CLEAN, C.LOCAL_SCOPE, sha256="0" * 64) == ["UNREADABLE"]


def test_early_check_local_path_that_is_not_conventional_is_unreadable() -> None:
    assert _codes(CLEAN, C.LOCAL_SCOPE, path="contracts/x.yaml") == ["UNREADABLE"]


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        (
            "  - {id: e, binds_ac: [], checks: [{check_type: lab_receipt}]}",
            ["FORBIDDEN_BIND_KIND", "UNBOUND"],
        ),
        (
            "  - {id: e, binds_ac: [AC1], checks: [{check_type: lab_receipt}]}",
            ["ALL_REFERENCED", "FORBIDDEN_BIND_KIND"],
        ),
        (
            "  - {id: e, checks: [{check_type: lab_receipt}]}",
            ["UNBOUND"],
        ),
        (
            "  - {id: e, binds_ac: [AC1b], checks: []}",
            ["BAD_BIND_LABEL", "COVERAGE_UNKNOWN"],
        ),
        (
            "  - {id: e, delivered_by: [{label: nope, change: 'r#1'}]}",
            ["BAD_CARRY_LABEL", "COVERAGE_UNKNOWN"],
        ),
        (
            "  - {id: e, delivered_by: [{label: ac-1, change: 'r#1'}]}",
            ["ALL_REFERENCED"],
        ),
        ("  - {id: e, binds_ac: null}", ["UNREADABLE"]),
        ("  - {id: e, binds_ac: AC1}", ["UNREADABLE"]),
        ("  - {id: 3}", ["UNREADABLE"]),
        ("  - {id: e, checks: [{check_type: invented}]}", ["UNREADABLE"]),
        ("  - {id: e, execution_scope: invented}", ["UNREADABLE"]),
    ],
)
def test_early_check_local_evidence(items: str, expected: list[str]) -> None:
    assert _codes(_contract(items=items), C.LOCAL_EVIDENCE) == expected


def test_early_check_local_bad_scope_gives_unknown_coverage() -> None:
    assert _codes(_contract(delivers=None), C.LOCAL_EVIDENCE) == ["COVERAGE_UNKNOWN"]


def _v11(acceptance: str, items: str, extra: str = "") -> str:
    req = f"{extra}\nrequirements:\n  - id: r\n    acceptance:\n{acceptance}"
    return _contract(version='"1.1.0"', items=items, extra=req)


BOUND = "  - {id: e, binds_ac: [AC1], checks: [{check_type: endpoint}]}"
UNIT = "  - {id: e, binds_ac: [AC1], checks: [{check_type: test_passes}]}"


@pytest.mark.parametrize(
    ("acceptance", "items", "extra", "expected"),
    [
        (
            "      - {id: AC1, integrated: true}",
            BOUND,
            "",
            ["ALL_REFERENCED", "INTEGRATION_LINK"],
        ),
        (
            "      - {id: AC1, integrated: false}",
            BOUND,
            "",
            ["ALL_REFERENCED", "NO_INTEGRATION_LINK"],
        ),
        (
            "      - {id: AC1}",
            BOUND,
            "",
            ["ALL_REFERENCED", "INTEGRATED_FLAG_MISSING", "NO_INTEGRATION_LINK"],
        ),
        (
            "      - {id: AC1, integrated: true}",
            UNIT,
            "",
            ["ALL_REFERENCED", "NO_INTEGRATION_LINK"],
        ),
        (
            "      - {id: AC1, integrated: true}",
            "  - {id: e, delivered_by: [{label: AC1, change: 'r#1'}], checks: [{check_type: endpoint}]}",
            "",
            ["ALL_REFERENCED", "NO_INTEGRATION_LINK"],
        ),
        (
            "      - {id: AC1}",
            UNIT,
            "proof_class: code-only",
            ["ALL_REFERENCED", "INTEGRATED_FLAG_MISSING"],
        ),
        (
            "      - {id: AC1, integrated: true}",
            "  []",
            "",
            ["NO_INTEGRATION_LINK", "NO_ITEMS", "UNBOUND"],
        ),
        ("      - {id: AC1, integrated: 'yes'}", BOUND, "", ["UNREADABLE"]),
    ],
)
def test_early_check_local_integration(
    acceptance: str, items: str, extra: str, expected: list[str]
) -> None:
    assert _codes(_v11(acceptance, items, extra), C.LOCAL_EVIDENCE) == expected


def test_early_check_local_items_keep_omission_as_null() -> None:
    text = _contract(items="  - {id: e}\n  - {id: f, binds_ac: []}")
    record = ModelRsdRecordedContract(
        expected_ticket="OMN-1",
        commit=COMMIT,
        path="contracts/OMN-1.yaml",
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        text=text,
    )
    items = HandlerRsdLocalCheck().handle(record).items
    assert [(i.id, i.binds_ac) for i in items] == [("e", None), ("f", ())]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def test_early_check_local_reads_the_blob_at_the_commit(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "contracts").mkdir()
    target = tmp_path / "contracts" / "OMN-1.yaml"
    target.write_text(CLEAN)
    (tmp_path / "contracts" / "OMN-2.yaml").symlink_to("OMN-1.yaml")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "c")
    commit = _git(tmp_path, "rev-parse", "HEAD")
    target.write_text("changed after the commit\n")

    def read(ticket: str, at: str = commit) -> ModelRsdRecordedContract:
        return HandlerRsdRecordedContractRead().handle(
            ModelRsdRecordedContractRequest(
                repository_path=tmp_path, commit=at, expected_ticket=ticket
            )
        )

    found = read("OMN-1")
    assert found.text == CLEAN
    assert found.sha256 == hashlib.sha256(CLEAN.encode()).hexdigest()
    assert read("OMN-2").unavailable == "not a regular blob"
    assert read("OMN-3").unavailable == "no file at the conventional path"
    assert read("OMN-1", "b" * 40).unavailable == "commit not found"


def test_early_check_local_read_command_answers_every_request_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "contracts").mkdir()
    (tmp_path / "contracts" / "OMN-1.yaml").write_text(CLEAN)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "c")
    commit = _git(tmp_path, "rev-parse", "HEAD")
    lines = [
        json.dumps(
            {
                "repository_path": str(tmp_path),
                "commit": commit,
                "expected_ticket": ticket,
            }
        )
        + "\n"
        for ticket in ("OMN-1", "OMN-2")
    ]

    code = read_command([lines[0], "\n", lines[1]], HandlerRsdRecordedContractRead())

    assert code == 0
    records = [
        ModelRsdRecordedContract.model_validate_json(line)
        for line in capsys.readouterr().out.splitlines()
    ]
    assert [(r.expected_ticket, r.text, r.unavailable) for r in records] == [
        ("OMN-1", CLEAN, ""),
        ("OMN-2", None, "no file at the conventional path"),
    ]


def _local_command(text: str) -> subprocess.CompletedProcess[str]:
    record = ModelRsdRecordedContract(
        expected_ticket="OMN-1",
        commit=COMMIT,
        path="contracts/OMN-1.yaml",
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        text=text,
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_rsd_early_check_compute",
            "local",
        ],
        input=record.model_dump_json(),
        capture_output=True,
        text=True,
        check=False,
    )


def test_early_check_local_operation_answers_from_the_entry_point() -> None:
    done = _local_command(CLEAN)

    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    assert [(f["check"], f["codes"]) for f in result["findings"]] == [
        ("local_scope", ["DISTINCT_SCOPE"]),
        ("local_evidence", ["ALL_REFERENCED", "INTEGRATION_LINK"]),
        ("base_control", ["REPLAY_UNAVAILABLE"]),
    ]


# More digits than the interpreter turns into a number.
LONG_LABEL = "AC" + "1" * 5000


@pytest.mark.parametrize(
    ("text", "scope", "evidence"),
    [
        (
            _contract(delivers=f"[{LONG_LABEL}]"),
            ["BAD_LABEL"],
            ["COVERAGE_UNKNOWN"],
        ),
        (
            _contract(items=f"  - {{id: e, binds_ac: [{LONG_LABEL}]}}"),
            ["DISTINCT_SCOPE"],
            ["BAD_BIND_LABEL", "COVERAGE_UNKNOWN"],
        ),
        (
            _contract(
                items="  - {id: e, delivered_by: [{change: c, label: "
                + LONG_LABEL
                + "}]}"
            ),
            ["DISTINCT_SCOPE"],
            ["BAD_CARRY_LABEL", "COVERAGE_UNKNOWN"],
        ),
        (
            _v11(
                "      - {id: " + LONG_LABEL + ", statement: s, integrated: true}",
                "  - {id: e, binds_ac: [AC1], checks: [{check_type: behavior_proven}]}",
            ),
            ["DISTINCT_SCOPE"],
            ["ALL_REFERENCED", "NO_INTEGRATION_LINK"],
        ),
    ],
    ids=["delivers", "binds_ac", "delivered_by", "criterion_id"],
)
def test_early_check_local_label_too_long_to_read_is_a_code(
    text: str, scope: list[str], evidence: list[str]
) -> None:
    done = _local_command(text)

    assert done.returncode == 0, done.stderr[-300:]
    codes = {f["check"]: f["codes"] for f in json.loads(done.stdout)["findings"]}
    assert codes["local_scope"] == scope
    assert codes["local_evidence"] == evidence
