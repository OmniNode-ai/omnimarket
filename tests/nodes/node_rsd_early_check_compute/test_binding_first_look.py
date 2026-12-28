# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The first look at a complete contract, through its real callers (OMN-28620).

Every contract here is invented. The one call goes to the effect's command, which asks
the early check and the evidence-binds rule by their commands; the hand-over's command runs beside it.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys

from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
    HandlerDodEvidenceBindsCheck,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.runtime_dod_evidence_binds_check import (
    main as binds_command,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_first_look_record import (
    HandlerRsdFirstLookRecord,
)

_CALL = HandlerRsdFirstLookRecord.__module__


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _contract(*items: str) -> str:
    evidence = "\n".join(items)
    return (
        "requirements:\n"
        "  - id: r1\n"
        "    acceptance:\n"
        "      - id: AC1\n"
        "dod_evidence:\n"
        f"{evidence}\n"
    )


def _item(
    item_id: str,
    *,
    binds_ac=None,
    execution_scope=None,
    check_type: str = "test_passes",
    check_value: str = "x",
) -> str:
    lines = [f"  - id: {item_id}"]
    if binds_ac is not None:
        lines.append(f"    binds_ac: [{', '.join(binds_ac)}]")
    if execution_scope is not None:
        lines.append(f"    execution_scope: {execution_scope}")
    lines.append("    checks:")
    lines.append(f"      - check_type: {check_type}")
    lines.append(f"        check_value: {check_value}")
    return "\n".join(lines)


def _call(
    tmp_path,
    *,
    complete: bool = True,
    head_text=None,
    base_state: str = "absent",
    base_text=None,
    assignment_revision: str = "1",
    run_id: str = "run-1",
    ticket_id: str = "OMN-999",
    rule_commit: str = "rule-1",
) -> dict:
    payload = {
        "ticket_id": ticket_id,
        "run_id": run_id,
        "assignment_revision": assignment_revision,
        "rule_commit": rule_commit,
        "complete": complete,
        "scope": ["AC1"],
        "head_text": head_text,
        "base_state": base_state,
        "base_text": base_text,
    }
    env = os.environ.copy()
    env["ONEX_STATE_DIR"] = str(tmp_path)
    result = _run(env, json.dumps(payload))
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _run(
    env: dict[str, str], text: str = "", *arguments: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", _CALL, *arguments],
        input=text,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _count(tmp_path) -> dict:
    env = {**os.environ, "ONEX_STATE_DIR": str(tmp_path)}
    result = _run(env, "", "count")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _stored(tmp_path) -> list[dict]:
    lines: list[dict] = []
    for path in sorted(tmp_path.rglob("*")):
        if path.is_file():
            lines += [json.loads(line) for line in path.read_text().splitlines()]
    return lines


def _file_count(tmp_path) -> int:
    return sum(1 for path in tmp_path.rglob("*") if path.is_file())


def _judged_by_id(record: dict) -> dict:
    return {entry["item_id"]: entry["answer"] for entry in record["judged"]}


def test_once_first_complete_call_is_judged_with_head_sha256(tmp_path):
    head = _contract(_item("e1", binds_ac=["AC1"]))
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "judged"
    assert record["phase"] == "first_look"
    assert record["head_sha256"] == _sha256(head)
    assert record["invocation_id"]
    assert record["at"]
    assert record["rule_commit"] == "rule-1"
    assert record["assignment_revision"] == "1"
    assert _stored(tmp_path) == [record]
    assert "already" not in record


def test_once_draft_stores_nothing_so_next_complete_is_first_look(tmp_path):
    head = _contract(_item("e1", binds_ac=["AC1"]))
    draft = _call(tmp_path, complete=False, head_text=head)
    assert draft["outcome"] == "draft"
    assert _stored(tmp_path) == []
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "judged"
    assert record["phase"] == "first_look"


def test_once_same_call_again_adds_no_new_first_look(tmp_path):
    head = _contract(_item("e1", binds_ac=["AC1"]))
    first = _call(tmp_path, head_text=head)
    count_after_first = _file_count(tmp_path)
    assert count_after_first >= 1
    second = _call(tmp_path, head_text=head)
    assert second == first
    assert _file_count(tmp_path) == count_after_first


def test_once_corrected_head_text_on_same_revision_is_correction(tmp_path):
    first_head = _contract(_item("e1", binds_ac=["AC1"]))
    first = _call(tmp_path, head_text=first_head, assignment_revision="7")
    corrected_head = _contract(_item("e1", binds_ac=["AC1"], check_value="y"))
    record = _call(tmp_path, head_text=corrected_head, assignment_revision="7")
    assert record["phase"] == "correction"
    assert record["head_sha256"] == _sha256(corrected_head)
    assert record["first_invocation_id"] == first["invocation_id"]
    assert record["judged"] == []
    _call(tmp_path, head_text=corrected_head, assignment_revision="7")
    assert [r["phase"] for r in _stored(tmp_path)] == ["first_look", "correction"]


def test_once_null_head_is_missing_and_later_complete_is_still_judged(tmp_path):
    missing = _call(tmp_path, head_text=None)
    assert missing["outcome"] == "missing"
    head = _contract(_item("e1", binds_ac=["AC1"]))
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "judged"
    assert record["phase"] == "first_look"


def test_four_answers_good(tmp_path):
    head = _contract(_item("e1", binds_ac=["AC1"]))
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "judged"
    assert _judged_by_id(record) == {"e1": "good"}


def test_four_answers_missing_entry(tmp_path):
    head = _contract(_item("e1", binds_ac=None))
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "judged"
    assert _judged_by_id(record) == {"e1": "missing_entry"}


def test_four_answers_invalid_entry(tmp_path):
    head = _contract(_item("e1", binds_ac=["AC9"]))
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "judged"
    assert _judged_by_id(record) == {"e1": "invalid_entry"}


def test_four_answers_no_hosted_proof(tmp_path):
    head = _contract(_item("e1", binds_ac=None, check_type="command"))
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "judged"
    assert _judged_by_id(record) == {"e1": "no_hosted_proof"}


def test_four_answers_not_covered(tmp_path):
    head = _contract(
        _item("e1", binds_ac=["AC1"]),
        _item("e2", binds_ac=None, execution_scope="local_done_gate"),
    )
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "judged"
    assert _judged_by_id(record) == {"e1": "good", "e2": "not_covered"}


def test_four_answers_deploy_probe_beside_good_is_good(tmp_path):
    head = _contract(
        _item("e1", binds_ac=["AC1"]),
        _item("probe", binds_ac=None, check_type="command"),
    )
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "judged"
    assert _judged_by_id(record) == {"e1": "good", "probe": "good"}


def test_four_answers_unchanged_entry_is_not_named(tmp_path):
    base = _contract(_item("e1", binds_ac=["AC1"]))
    head = _contract(
        _item("e1", binds_ac=["AC1"]),
        _item("e2", binds_ac=["AC1"], check_value="new"),
    )
    record = _call(tmp_path, head_text=head, base_state="read", base_text=base)
    assert record["outcome"] == "judged"
    assert _judged_by_id(record) == {"e2": "good"}
    assert "e1" not in _judged_by_id(record)


def test_not_judged_base_unread(tmp_path):
    head = _contract(_item("e1", binds_ac=["AC1"]))
    record = _call(tmp_path, head_text=head, base_state="unread", base_text=None)
    assert record["outcome"] == "not_judged"


def test_not_judged_duplicate_item_ids(tmp_path):
    head = _contract(
        _item("e1", binds_ac=["AC1"]),
        _item("e1", binds_ac=["AC1"], check_value="duplicate"),
    )
    record = _call(tmp_path, head_text=head)
    assert record["outcome"] == "not_judged"


def test_not_judged_base_equal_head(tmp_path):
    text = _contract(_item("e1", binds_ac=["AC1"]))
    record = _call(tmp_path, head_text=text, base_state="read", base_text=text)
    assert record["outcome"] == "not_judged"
    assert record["judged"] == []


def test_not_judged_observer_fails_on_malformed_head(tmp_path):
    record = _call(tmp_path, head_text="dod_evidence: [")
    assert record["outcome"] == "not_judged"


def test_once_a_draft_after_the_first_look_links_nothing(tmp_path):
    head = _contract(_item("e1", binds_ac=["AC1"]))
    _call(tmp_path, head_text=head)
    _call(tmp_path, complete=False, head_text=head + "# draft\n")
    assert len(_stored(tmp_path)) == 1


def test_once_a_catch_needs_a_second_answer_before_the_correction(tmp_path):
    bad = _contract(_item("e1", binds_ac=["AC9"]))
    good = _contract(_item("e1", binds_ac=["AC1"]))
    first = _call(tmp_path, head_text=bad)
    second = _call(tmp_path, head_text=bad, run_id="run-2")
    assert second["phase"] == "second_answer"
    assert second["first_invocation_id"] == first["invocation_id"]
    assert second["judged"] == first["judged"]
    assert _count(tmp_path)["catches"] == 0  # no correction yet
    _call(tmp_path, head_text=good)
    assert _count(tmp_path) == {
        "first_looks": 1,
        "not_judged": 0,
        "without_second_answer": 0,
        "catches": 1,
    }


def test_once_an_answer_after_the_correction_makes_no_catch(tmp_path):
    bad = _contract(_item("e1", binds_ac=["AC9"]))
    _call(tmp_path, head_text=bad)
    _call(tmp_path, head_text=_contract(_item("e1", binds_ac=["AC1"])))
    late = _call(tmp_path, head_text=bad, run_id="run-2")
    assert late["phase"] == "first_look"
    assert _count(tmp_path) == {
        "first_looks": 1,
        "not_judged": 0,
        "without_second_answer": 1,
        "catches": 0,
    }


def test_four_answers_rule_names_judged_ids_and_keeps_its_violations():
    head = _contract(
        _item("e1", binds_ac=None, execution_scope="local_done_gate"),
        _item("e2", binds_ac=["AC9"]),
        _item("e3", binds_ac=["AC1"]),
    )
    result = HandlerDodEvidenceBindsCheck().handle(
        ModelBindsCheckRequest(head_text=head)
    )
    assert [(j.item_id, j.answer.value) for j in result.judged] == [
        ("e1", "not_covered"),
        ("e2", "invalid_entry"),
        ("e3", "good"),
    ]
    assert result.violations == (
        "e2: binds_ac names AC9, which the contract requirements do not list (listed: AC1)",
    )


def test_four_answers_retired_pair_stays_good(tmp_path):
    head = _contract(
        _item("e1", binds_ac=["AC9"]),
        "  - id: e2\n    binds_ac: [AC1]\n    supersedes_ac_binding:\n"
        "      - {item: e1, label: AC9}\n"
        "    checks:\n      - {check_type: test_passes, check_value: x}",
    )
    record = _call(tmp_path, head_text=head)
    assert _judged_by_id(record) == {"e1": "good", "e2": "good"}


def test_not_judged_counts_in_the_denominator(tmp_path):
    _call(tmp_path, head_text="dod_evidence: [")
    assert _count(tmp_path) == {
        "first_looks": 1,
        "not_judged": 1,
        "without_second_answer": 1,
        "catches": 0,
    }


def _repository(root, head: str) -> None:
    for args in (
        ["init", "-q"],
        [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "base",
        ],
    ):
        subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    (root / "contracts").mkdir()
    (root / "contracts" / "OMN-999.yaml").write_text(head)


def test_not_judged_changes_nothing_of_the_hand_over(tmp_path, capsys):
    bad = _contract(_item("e1", binds_ac=["AC9"]))
    root = tmp_path / "repo"
    root.mkdir()
    _repository(root, bad)
    argv = ["--root", str(root), "--base-ref", "HEAD", "contracts/OMN-999.yaml"]
    before = (binds_command(argv), capsys.readouterr().out)
    # A crash of the observer, and a store that cannot be written.
    crashed = _call(tmp_path / "state", head_text="dod_evidence: [")
    assert crashed["outcome"] == "not_judged"
    assert crashed["reason"].startswith("observer fault: ")
    blocked = tmp_path / "a-file"
    blocked.write_text("")
    env = {**os.environ, "ONEX_STATE_DIR": str(blocked)}
    unstored = _run(
        env,
        "first-look",
        json.dumps(
            {
                "ticket_id": "OMN-999",
                "run_id": "r",
                "assignment_revision": "1",
                "rule_commit": "c",
                "complete": True,
                "scope": [],
                "head_text": bad,
                "base_state": "absent",
            }
        ),
    )
    assert (unstored.returncode, unstored.stdout) == (0, "")
    assert unstored.stderr.startswith("first look not stored: ")
    assert _run(env, "not json").returncode == 0
    assert (binds_command(argv), capsys.readouterr().out) == before
    assert before[0] == 1
    assert (root / "contracts" / "OMN-999.yaml").read_text() == bad


def test_not_judged_a_value_the_yaml_reader_cannot_build_is_still_stored(tmp_path):
    record = _call(tmp_path, head_text="d: 2026-13-45\n")
    assert record["outcome"] == "not_judged"
    assert record["reason"].startswith("observer fault: ")
    assert _stored(tmp_path) == [record]
