# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The clause-fault report over a small made-up package in a real git repository (OMN-28559)."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_dod_verify.models.model_ticket_criteria_read import (
    ModelTicketCriteriaRead,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import DispatchBudget
from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handover_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    ChangeRuns,
    HandlerRsdHandoverCheck,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_clause_faults import (
    ModelClauseFaultReport,
    ModelClauseFaultRequest,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    ModelRsdHandoverCheckOverlay,
    ModelRsdHandoverCheckRequest,
    ModelRsdRepositoryChecks,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    build_request,
    load_policy,
    resolve_policy,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services import (
    clause_faults as clause_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.change_parts import (
    ChangeParts,
    Red,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.clause_faults import (
    ClauseFaultReading,
)
from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

AC1 = (
    "AC1: price charges 5 per item, takes 10 percent off from 10 items, "
    "and refuses a negative quantity"
)
AC2 = "AC2: the receipt names the currency"
TICKET_TEXT = f"## Acceptance criteria\n\n- [ ] {AC1}\n- [ ] {AC2}\n"

SOURCE = """def price(qty):
    if qty < 0:
        raise ValueError("negative quantity")
    total = 5 * qty
    if qty >= 10:
        total = total * 9 // 10
    return total
"""
TESTS = """from shapes.calc import price


def test_unit_price():
    assert price(2) == 10, "unit price"


def test_discount_from_ten():
    assert price(10) == 45, "discount from ten"
"""
CLAUSE_FILE = "faults/OMN-1.yaml"
COMMAND = f"{sys.executable} -m pytest tests/test_price.py -q"

Edit = Callable[[dict[str, Any]], None]


class _Reader:
    def __init__(self, description: str | None = TICKET_TEXT) -> None:
        self.description = description

    def read(self, ticket_id: str) -> ModelTicketCriteriaRead:
        return ModelTicketCriteriaRead(
            ticket_id=ticket_id, description=self.description
        )


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _clause(
    text: str, find: str, replace: str, test: str, assertion: str
) -> dict[str, Any]:
    return {
        "text": text,
        "item": "dod-price",
        "fault": {"file": "src/shapes/calc.py", "find": find, "replace": replace},
        "test": f"tests/test_price.py::{test}",
        "assertion": assertion,
    }


def _document() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "criteria": [
            {
                "label": "AC1",
                "revision": criterion_hash(AC1),
                "clauses": [
                    _clause(
                        "charges 5 per item",
                        "5 * qty",
                        "6 * qty",
                        "test_unit_price",
                        "unit price",
                    ),
                    _clause(
                        "takes 10 percent off from 10 items",
                        "qty >= 10",
                        "qty > 10",
                        "test_discount_from_ten",
                        "discount from ten",
                    ),
                    _clause(
                        "refuses a negative quantity",
                        "qty < 0",
                        "qty < -100",
                        "test_unit_price",
                        "unit price",
                    ),
                ],
            }
        ],
    }


def _repo(
    tmp_path: Path,
    *,
    edit: Edit | None = None,
    source: str = SOURCE,
    tests: str = TESTS,
    command: str = COMMAND,
    delivers: tuple[str, ...] = ("AC1", "AC2"),
    also_bound: tuple[str, ...] = (),
    digest: str | None = None,
    after: dict[str, str] | None = None,
) -> Path:
    """The package, then one commit that only names the clause file, as a job would hand over."""
    root = tmp_path / "shapes"
    subprocess.run(
        ["git", "init", "-q", "-b", "dev", str(root)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    _git(root, "config", "user.email", "fixture@example.invalid")
    _git(root, "config", "user.name", "fixture")
    _write(root, ".gitignore", "__pycache__/\n.pytest_cache/\n")
    _write(root, "src/shapes/__init__.py", "")
    _write(root, "src/shapes/calc.py", source)
    _write(root, "tests/test_price.py", tests)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    document = _document()
    document["head"] = _git(root, "rev-parse", "HEAD")
    if edit is not None:
        edit(document)
    text = yaml.safe_dump(document)
    contract = {
        "ticket_id": "OMN-1",
        "delivers": list(delivers),
        "clause_faults": {
            "file": CLAUSE_FILE,
            "sha256": digest or hashlib.sha256(text.encode()).hexdigest(),
        },
        "dod_evidence": [
            {
                "id": "dod-price",
                "binds_ac": ["AC1"],
                "checks": [{"check_type": "test_passes", "check_value": command}],
            },
            *(
                {
                    "id": f"dod-{label}",
                    "binds_ac": [label],
                    "checks": [{"check_type": "test_passes", "check_value": command}],
                }
                for label in also_bound
            ),
        ],
    }
    _write(root, CLAUSE_FILE, text)
    _write(root, "contracts/OMN-1.yaml", yaml.safe_dump(contract))
    for rel, content in (after or {}).items():
        _write(root, rel, content)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "name the faults")
    return root


def _report(
    root: Path,
    *,
    arm: str = "none",
    time_limit_s: float | None = 60,
    max_faults: int | None = 5,
    budget_s: float = 300,
    reader: _Reader | None = None,
) -> ModelClauseFaultReport:
    return ClauseFaultReading(reader or _Reader()).report(
        ModelClauseFaultRequest(
            correlation_id=uuid4(),
            ticket="OMN-1",
            worktree=str(root),
            arm=arm,
            fault_time_limit_s=time_limit_s,
            faults_per_criterion_max=max_faults,
            budget_s=budget_s,
        )
    )


def _line(report: ModelClauseFaultReport, start: str) -> str:
    found = [x for x in report.lines if x.startswith(f"clause-faults: {start}")]
    assert len(found) == 1, report.lines
    return found[0]


def _first(document: dict[str, Any]) -> dict[str, Any]:
    clause: dict[str, Any] = document["criteria"][0]["clauses"][0]
    return clause


def _set_fault(key: str, value: str) -> Edit:
    def edit(document: dict[str, Any]) -> None:
        _first(document)["fault"][key] = value

    return edit


def test_clause_fault_caught_for_the_right_reason_predicted_report(
    tmp_path: Path,
) -> None:
    """Two covered clauses are caught, the third and the unbound criterion are not."""
    root = _repo(tmp_path)
    report = _report(root)

    assert "caught" in _line(report, "AC1 [1]")
    assert "not caught" not in _line(report, "AC1 [1]")
    assert "not caught" not in _line(report, "AC1 [2]")
    assert "not caught" in _line(report, "AC1 [3]")
    assert "the intended test passed" in _line(report, "AC1 [3]")
    assert "unproven, no binding" in _line(report, "AC2")
    assert (report.caught, report.not_caught, report.unproven) == (2, 1, 1)
    assert _line(report, "total") == (
        "clause-faults: total criteria=2 caught=2 not_caught=1 unproven=1"
    )
    assert _git(root, "status", "--porcelain") == ""
    assert len(_git(root, "worktree", "list").splitlines()) == 1


@pytest.mark.parametrize(
    ("replace", "reason"),
    [
        ("5 * qty + None", "a runtime exception (TypeError)"),
        ("missing_name * qty", "a runtime exception (NameError)"),
    ],
)
def test_clause_fault_caught_for_the_right_reason_runtime_exception(
    tmp_path: Path, replace: str, reason: str
) -> None:
    report = _report(_repo(tmp_path, edit=_set_fault("replace", replace)))

    line = _line(report, "AC1 [1]")
    assert "not caught" in line
    assert reason in line


def test_clause_fault_caught_for_the_right_reason_failed_import(
    tmp_path: Path,
) -> None:
    def edit(document: dict[str, Any]) -> None:
        _first(document)["fault"] = {
            "file": "src/shapes/calc.py",
            "find": "def price(qty):",
            "replace": "def cost(qty):",
        }

    report = _report(_repo(tmp_path, edit=edit))

    assert "a failed import" in _line(report, "AC1 [1]")
    assert "not caught" in _line(report, "AC1 [1]")


def test_clause_fault_caught_for_the_right_reason_sibling(tmp_path: Path) -> None:
    """Another test failing on an assertion is not the intended one."""

    def edit(document: dict[str, Any]) -> None:
        _first(document)["test"] = "tests/test_price.py::test_discount_from_ten"
        _first(document)["fault"] = {
            "file": "src/shapes/calc.py",
            "find": "total = 5 * qty",
            "replace": "total = 6 * qty if qty < 10 else 5 * qty",
        }

    report = _report(_repo(tmp_path, edit=edit))

    assert "a sibling test failed" in _line(report, "AC1 [1]")
    assert "not caught" in _line(report, "AC1 [1]")


def test_clause_fault_caught_for_the_right_reason_other_assertion(
    tmp_path: Path,
) -> None:
    def edit(document: dict[str, Any]) -> None:
        _first(document)["assertion"] = "the currency"

    report = _report(_repo(tmp_path, edit=edit))

    assert "not judged: no assert statement" in _line(report, "AC1 [1]")
    assert report.caught == 1


def test_clause_fault_caught_for_the_right_reason_does_not_apply(
    tmp_path: Path,
) -> None:
    report = _report(_repo(tmp_path, edit=_set_fault("find", "no such text")))

    assert "the fault does not apply" in _line(report, "AC1 [1]")
    assert "not caught" in _line(report, "AC1 [1]")


def test_clause_fault_caught_for_the_right_reason_needs_clean_run(
    tmp_path: Path,
) -> None:
    """A test that already fails on the clean head catches nothing."""
    tests = TESTS.replace("price(2) == 10", "price(2) == 11")
    report = _report(_repo(tmp_path, tests=tests))

    assert report.caught == 0
    assert "the clean run did not pass" in _line(report, "AC1 [2]")


def test_clause_fault_caught_for_the_right_reason_time_limit(
    tmp_path: Path,
) -> None:
    edit = _set_fault("replace", "__import__('time').sleep(30) or 5 * qty")
    report = _report(_repo(tmp_path, edit=edit), time_limit_s=8)

    assert "the run passed the time limit" in _line(report, "AC1 [1]")


@pytest.mark.parametrize(
    ("edit", "name"),
    [
        (
            lambda d: _first(d).update(text="charges 7 per item"),
            "clause-not-criterion-text",
        ),
        (
            lambda d: d["criteria"][0].update(revision="0" * 64),
            "criterion-revision-moved",
        ),
        (lambda d: d.update(head="0" * 40), "another-head"),
        (_set_fault("file", "tests/test_price.py"), "fault-touches-protected-file"),
        (_set_fault("file", "conftest.py"), "fault-touches-protected-file"),
        (_set_fault("file", "pyproject.toml"), "fault-touches-protected-file"),
        (_set_fault("file", "scripts/ci/run.py"), "fault-touches-protected-file"),
        (_set_fault("file", "contracts/OMN-1.yaml"), "fault-touches-protected-file"),
        (_set_fault("file", CLAUSE_FILE), "fault-touches-protected-file"),
        (_set_fault("file", "docs/evidence/run.json"), "fault-touches-protected-file"),
        (_set_fault("file", "../outside.py"), "fault-touches-protected-file"),
        (lambda d: _first(d).update(item="dod-other"), "item-not-bound"),
        (lambda d: d["criteria"].append(d["criteria"][0]), "duplicate-criterion"),
    ],
)
def test_clause_file_is_pinned_refuses_by_name(
    tmp_path: Path, edit: Edit, name: str
) -> None:
    report = _report(_repo(tmp_path, edit=edit))

    assert _line(report, "refused").startswith(f"clause-faults: refused {name}")
    assert (report.caught, report.not_caught) == (0, 0)


# Every file pytest reads its settings or its plugins from, spelled here on its own.
PYTEST_FILES = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
    "conftest.py",
)


@pytest.mark.parametrize("folder", ["", "src/shapes/", "src/shapes/deep/er/"])
@pytest.mark.parametrize("name", PYTEST_FILES)
def test_clause_file_is_pinned_refuses_a_fault_on_a_pytest_file(
    tmp_path: Path, name: str, folder: str
) -> None:
    report = _report(_repo(tmp_path, edit=_set_fault("file", folder + name)))

    assert _line(report, "refused").startswith(
        "clause-faults: refused fault-touches-protected-file"
    )
    assert (report.caught, report.not_caught) == (0, 0)


@pytest.mark.parametrize("blank", [" ", "   ", "\n\t "])
def test_clause_file_is_pinned_refuses_a_blank_clause(
    tmp_path: Path, blank: str
) -> None:
    report = _report(_repo(tmp_path, edit=lambda d: _first(d).update(text=blank)))

    assert _line(report, "refused").startswith(
        "clause-faults: refused clause-not-criterion-text"
    )
    assert (report.caught, report.not_caught) == (0, 0)


def test_clause_file_is_pinned_takes_a_clause_with_outer_blanks(
    tmp_path: Path,
) -> None:
    """The right case beside the blank one: blanks around the words are trimmed."""
    report = _report(
        _repo(
            tmp_path,
            edit=lambda d: _first(d).update(text="  charges 5 per item \n"),
        )
    )

    assert " caught" in _line(report, "AC1 [1]")


def test_clause_file_is_pinned_to_its_digest(tmp_path: Path) -> None:
    report = _report(_repo(tmp_path, digest="0" * 64))

    assert _line(report, "refused").startswith("clause-faults: refused digest-changed")


def test_clause_file_is_pinned_to_the_code_head(tmp_path: Path) -> None:
    """A later commit that changes code is another head."""
    root = _repo(tmp_path, after={"src/shapes/extra.py": "X = 1\n"})

    assert _line(_report(root), "refused").startswith(
        "clause-faults: refused another-head"
    )


def test_clause_file_is_pinned_to_a_clean_head(tmp_path: Path) -> None:
    """An uncommitted file is not the head the clause file pins."""
    root = _repo(tmp_path)
    _write(root, "src/shapes/extra.py", "X = 1\n")

    report = _report(root)

    assert "the worktree is not clean" in _line(report, "not judged")
    assert (report.caught, report.not_caught, report.unproven) == (0, 0, 0)


def test_every_delivered_criterion_is_counted_once_when_named_twice(
    tmp_path: Path,
) -> None:
    report = _report(_repo(tmp_path, delivers=("AC1", "AC2", "AC2")))

    assert sum(x.startswith("clause-faults: AC2 ") for x in report.lines) == 1
    assert "total criteria=2 " in _line(report, "total")


def test_every_delivered_criterion_is_counted_with_unchanged_evidence(
    tmp_path: Path,
) -> None:
    """No base is read at all: an item the change never touched is run like any other."""
    report = _report(_repo(tmp_path))

    assert sum(x.startswith("clause-faults: AC1 ") for x in report.lines) == 3
    assert sum(x.startswith("clause-faults: AC2 ") for x in report.lines) == 1


def test_every_delivered_criterion_is_counted_clause_without_fault(
    tmp_path: Path,
) -> None:
    def edit(document: dict[str, Any]) -> None:
        clauses = document["criteria"][0]["clauses"]
        clauses[2] = {"text": clauses[2]["text"]}

    report = _report(_repo(tmp_path, edit=edit))

    assert "unproven, no fault" in _line(report, "AC1 [3]")
    assert (report.caught, report.not_caught, report.unproven) == (2, 0, 2)


def test_every_delivered_criterion_is_counted_when_the_file_omits_it(
    tmp_path: Path,
) -> None:
    report = _report(_repo(tmp_path, edit=lambda d: d.update(criteria=[])))

    assert "unproven, no clause in the file" in _line(report, "AC1")
    assert "unproven, no binding" in _line(report, "AC2")
    assert report.unproven == 2


def test_clause_report_changes_no_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path)
    monkeypatch.setattr(handover_module, "BusTicketReader", lambda **_: _Reader())

    def run(**extra: Any) -> Any:
        return HandlerRsdHandoverCheck().handle(
            ModelRsdHandoverCheckRequest(
                correlation_id=uuid4(),
                ticket="OMN-1",
                worktree=str(root),
                base="HEAD~1",
                time_limit_s=300,
                output_tail_lines=20,
                workers=2,
                direct_test_seconds=10,
                heavy_test_seconds=60,
                ticket_bus_lane="dev",
                ticket_read_timeout_s=30,
                **extra,
            )
        )

    plain = run()
    judged = run(
        arm="none", clause_fault_time_limit_s=60, clause_faults_per_criterion_max=5
    )

    assert "clause-faults: total criteria=2 caught=2 not_caught=1 unproven=1" in (
        judged.clause_report
    )
    for field in ("verdict", "item", "why", "tail", "notes", "line"):
        assert getattr(judged, field) == getattr(plain, field), field


@pytest.mark.parametrize("arm", ["rsd", "control", ""])
def test_clause_report_changes_no_verdict_and_skips_an_arm(
    tmp_path: Path, arm: str
) -> None:
    report = _report(_repo(tmp_path), arm=arm)

    assert _line(report, "not judged")
    assert len(report.lines) == 1


@pytest.mark.parametrize(
    ("time_limit_s", "max_faults"), [(None, 5), (60.0, None), (None, None)]
)
def test_clause_limits_come_from_the_store_unread_is_not_judged(
    tmp_path: Path, time_limit_s: float | None, max_faults: int | None
) -> None:
    report = _report(_repo(tmp_path), time_limit_s=time_limit_s, max_faults=max_faults)

    assert "settings store" in _line(report, "not judged")
    assert (report.caught, report.not_caught, report.unproven) == (0, 0, 0)


def test_clause_limits_come_from_the_store_and_cap_the_faults(tmp_path: Path) -> None:
    report = _report(_repo(tmp_path), max_faults=1)

    assert "over the limit of 1" in _line(report, "AC1 [2]")
    assert (report.caught, report.not_caught, report.unproven) == (1, 0, 3)


def test_clause_limits_come_from_the_store_into_the_request(tmp_path: Path) -> None:
    """The command's request carries what the store holds, not only the read policy."""

    class _Store:
        async def read_current(self, overlay_id: str) -> dict[str, Any]:
            return {
                "document": {
                    "clause_fault_time_limit_s": 7,
                    "clause_faults_per_criterion_max": 3,
                }
            }

    request = build_request("OMN-1", str(tmp_path), "HEAD~1", store=_Store())

    assert request.clause_fault_time_limit_s == 7
    assert request.clause_faults_per_criterion_max == 3


class _Holding:
    """A settings store that holds one document."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, Any]:
        return {"document": self.document}


TIME_KEY = "clause_fault_time_limit_s"
COUNT_KEY = "clause_faults_per_criterion_max"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (TIME_KEY, "sixty"),
        (TIME_KEY, "60"),
        (TIME_KEY, True),
        (TIME_KEY, 0),
        (TIME_KEY, -1.5),
        (TIME_KEY, float("inf")),
        (TIME_KEY, float("nan")),
        (TIME_KEY, [60]),
        (COUNT_KEY, "five"),
        (COUNT_KEY, "5"),
        (COUNT_KEY, True),
        (COUNT_KEY, 0),
        (COUNT_KEY, -2),
        (COUNT_KEY, 2.5),
        (COUNT_KEY, {}),
    ],
)
def test_clause_limits_come_from_the_store_bad_value_is_not_judged_by_name(
    tmp_path: Path, key: str, value: object
) -> None:
    """Only the clause report is not judged; the rest of the request is as stored."""
    other = COUNT_KEY if key == TIME_KEY else TIME_KEY
    store = _Holding({"workers": 7, TIME_KEY: 60, COUNT_KEY: 5, key: value})

    request = build_request("OMN-1", str(tmp_path), "HEAD~1", store=store)

    assert request.workers == 7
    assert getattr(request, key) is None
    assert getattr(request, other) is not None
    report = _report(
        _repo(tmp_path),
        time_limit_s=request.clause_fault_time_limit_s,
        max_faults=request.clause_faults_per_criterion_max,
    )
    line = _line(report, "not judged")
    assert key in line
    assert other not in line
    assert len(report.lines) == 1
    assert (report.caught, report.not_caught, report.unproven) == (0, 0, 0)


def test_clause_limits_come_from_the_store_bad_value_changes_no_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path)
    monkeypatch.setattr(handover_module, "BusTicketReader", lambda **_: _Reader())

    def run(store: _Holding) -> Any:
        request = build_request("OMN-1", str(root), "HEAD~1", store=store, arm="none")
        return HandlerRsdHandoverCheck().handle(request)

    plain = run(_Holding({}))
    bad = run(_Holding({TIME_KEY: "sixty", COUNT_KEY: 0}))

    for field in ("verdict", "item", "why", "tail"):
        assert getattr(bad, field) == getattr(plain, field), field
    assert len(bad.clause_report) == 1
    assert "not judged" in bad.clause_report[0]
    assert TIME_KEY in bad.clause_report[0]
    assert COUNT_KEY in bad.clause_report[0]


def test_clause_limits_come_from_the_store_by_the_declared_names() -> None:
    class _Store:
        async def read_current(self, overlay_id: str) -> dict[str, Any]:
            return {
                "document": {
                    "clause_fault_time_limit_s": 7,
                    "clause_faults_per_criterion_max": 3,
                }
            }

    policy = load_policy()
    assert policy.clause_fault_time_limit_s is None
    assert policy.clause_faults_per_criterion_max is None
    read = resolve_policy(policy, _Store())
    assert read.clause_fault_time_limit_s == 7
    assert read.clause_faults_per_criterion_max == 3
    assert set(ModelRsdHandoverCheckOverlay.model_fields) >= {
        "clause_fault_time_limit_s",
        "clause_faults_per_criterion_max",
    }


RAISES_ITSELF = SOURCE.replace(
    "    return total",
    '    assert qty != 2 or total == 10, "unit price"\n    return total',
)
UNIT = '    assert price(2) == 10, "unit price"\n'
FAILS_FIRST = (
    "    if price(2) != 10:\n"
    '        pytest.fail("unit price")\n'
    '    assert price(2) == 10, "unit price"\n'
)


def _with_unit_body(body: str) -> str:
    return "import pytest\n\n" + TESTS.replace(UNIT, body)


@pytest.mark.parametrize(
    ("source", "tests", "assertion", "word", "reason"),
    [
        pytest.param(
            SOURCE,
            TESTS.replace(UNIT, '    assert price(2) == 10, "x"; "unit price"\n'),
            "unit price",
            "unproven",
            "not judged: no assert statement",
            id="marker-only-in-the-source-line",
        ),
        pytest.param(
            RAISES_ITSELF,
            TESTS,
            "unit price",
            "not caught",
            "raised outside the test file",
            id="the-code-under-test-raises-the-assertion",
        ),
        pytest.param(
            SOURCE,
            _with_unit_body(FAILS_FIRST),
            "unit price",
            "not caught",
            "an explicit fail",
            id="explicit-fail-before-the-comparison",
        ),
        pytest.param(
            SOURCE,
            TESTS.replace(UNIT, '    assert price(1) == 5, "price of one"\n' + UNIT),
            "price",
            "unproven",
            "not judged: 2 assert statements",
            id="earlier-assertion-shares-a-word",
        ),
        pytest.param(
            SOURCE,
            TESTS.replace(UNIT, '    assert price(1) == 5, "price of one"\n' + UNIT),
            "unit price",
            "not caught",
            "not tied to the clause",
            id="earlier-assertion-fails-first",
        ),
        pytest.param(
            SOURCE,
            _with_unit_body(
                '    if price(2) != 10:\n        assert False, "unit price"\n'
            ),
            "unit price",
            "unproven",
            "not judged: the named assert statement compares nothing",
            id="an-assert-of-a-constant",
        ),
    ],
)
def test_clause_fault_caught_for_the_right_reason_assertion_line(
    tmp_path: Path,
    source: str,
    tests: str,
    assertion: str,
    word: str,
    reason: str,
) -> None:
    """A catch is the named assert of the test file, reached and found false."""

    def edit(document: dict[str, Any]) -> None:
        _first(document)["assertion"] = assertion

    report = _report(_repo(tmp_path, source=source, tests=tests, edit=edit))

    line = _line(report, "AC1 [1]")
    assert line.startswith(f"clause-faults: AC1 [1] {word} ("), line
    assert reason in line


def test_clause_fault_caught_for_the_right_reason_assert_in_a_helper(
    tmp_path: Path,
) -> None:
    """A helper of the test file that states the clause is the test file itself."""
    tests = TESTS.replace(UNIT, "    check(price(2))\n") + (
        '\n\ndef check(found):\n    assert found == 10, "unit price"\n'
    )

    report = _report(_repo(tmp_path, tests=tests))

    assert _line(report, "AC1 [1]").startswith("clause-faults: AC1 [1] caught (")


PARAMETRISED = TESTS.replace(
    "def test_unit_price():\n" + UNIT,
    '@pytest.mark.parametrize("qty", [1, 2])\n'
    "def test_unit_price(qty):\n"
    '    assert price(qty) == 5 * qty, "unit price"\n',
)


@pytest.mark.parametrize(
    ("case", "word", "reason"),
    [
        ("", "unproven", "not judged: the test has 2 parameter cases"),
        ("[2]", "caught", ""),
        ("[1]", "not caught", "a sibling test failed"),
    ],
)
def test_clause_fault_caught_for_the_right_reason_parameter_case(
    tmp_path: Path, case: str, word: str, reason: str
) -> None:
    def edit(document: dict[str, Any]) -> None:
        _first(document)["test"] = f"tests/test_price.py::test_unit_price{case}"
        _first(document)["fault"]["replace"] = "(6 if qty == 2 else 5) * qty"

    tests = "import pytest\n\n" + PARAMETRISED
    report = _report(_repo(tmp_path, tests=tests, edit=edit))

    line = _line(report, "AC1 [1]")
    assert line.startswith(f"clause-faults: AC1 [1] {word} ("), line
    assert reason in line


def _reds(tmp_path: Path, files: dict[str, str]) -> list[Red]:
    root = tmp_path / "reds"
    subprocess.run(
        ["git", "init", "-q", "-b", "dev", str(root)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    _git(root, "config", "user.email", "fixture@example.invalid")
    _git(root, "config", "user.name", "fixture")
    _write(root, ".gitignore", "__pycache__/\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    base = _git(root, "rev-parse", "HEAD")
    for rel, text in files.items():
        _write(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    parts = ChangeParts(
        BoundedCommands(root, DispatchBudget(300), 40),
        base,
        ModelRsdHandoverCheckOverlay().repositories.get(
            "none", ModelRsdRepositoryChecks()
        ),
        scratch,
        [],
    )
    try:
        return ChangeRuns().tests(parts, sorted(files))
    finally:
        parts.close()


def test_clause_fault_caught_for_the_right_reason_red_text_is_its_own(
    tmp_path: Path,
) -> None:
    """A marker in the failure of one case never stands beside another."""
    reds = _reds(
        tmp_path,
        {
            "tests/test_cases.py": (
                "import pytest\n\n\n"
                '@pytest.mark.parametrize("word", ["alpha", "omega"])\n'
                "def test_case(word):\n"
                '    assert word == "", f"marker-{word}-seen"\n'
            )
        },
    )

    texts = {red.item.rsplit("[", 1)[-1]: red.tail for red in reds}
    assert "marker-alpha-seen" in texts["alpha]"]
    assert "marker-omega-seen" not in texts["alpha]"]
    assert "marker-omega-seen" in texts["omega]"]
    assert "marker-alpha-seen" not in texts["omega]"]


def test_clause_fault_caught_for_the_right_reason_run_error_is_general(
    tmp_path: Path,
) -> None:
    reds = _reds(
        tmp_path,
        {
            "tests/test_broken.py": 'raise RuntimeError("marker-of-the-run")\n',
            "tests/test_red.py": 'def test_red():\n    assert 1 == 2, "marker-red"\n',
        },
    )

    tails = {red.item.split("::")[0]: red.tail for red in reds}
    assert all("marker-of-the-run" not in tail for tail in tails.values())
    assert "ended in an error" in tails["tests/test_broken.py"]
    assert "marker-red" in tails["tests/test_red.py"], "the other file still ran"


def _second_criterion(document: dict[str, Any], *clauses: dict[str, Any]) -> None:
    document["criteria"].append(
        {"label": "AC2", "revision": criterion_hash(AC2), "clauses": list(clauses)}
    )


@pytest.mark.parametrize(
    ("edit", "name"),
    [
        (
            lambda d: _first(d).update(text="the receipt names the currency"),
            "clause-not-criterion-text",
        ),
        (
            lambda d: d["criteria"][0].update(revision=criterion_hash(AC2)),
            "criterion-revision-moved",
        ),
        (lambda d: _first(d).update(item="dod-AC2"), "item-not-bound"),
    ],
)
def test_clause_file_is_pinned_to_its_own_criterion(
    tmp_path: Path, edit: Edit, name: str
) -> None:
    """Another criterion's words, revision or bound item do not serve this one."""
    report = _report(_repo(tmp_path, edit=edit, also_bound=("AC2",)))

    assert _line(report, "refused").startswith(f"clause-faults: refused {name}")


def test_clause_file_is_pinned_to_delivered_criteria(tmp_path: Path) -> None:
    def edit(document: dict[str, Any]) -> None:
        _second_criterion(document, {"text": "names the currency"})

    report = _report(_repo(tmp_path, edit=edit, delivers=("AC1",)))

    assert _line(report, "refused").startswith(
        "clause-faults: refused criterion-not-delivered"
    )


@pytest.mark.parametrize(
    "path",
    [
        "src/shapes/test/helper.py",
        "scripts/hooks/run.sh",
        "scripts/validation/run.py",
        ".github/workflows/ci.yml",
        "drift/record.yaml",
        "config/test_file_durations.d/entry.json",
        "scripts/ci/run.py",
        "contracts/OMN-2.yaml",
        "docs/evidence/run.json",
        "src/omnimarket/nodes/node_rsd_handover_check_effect/services/clause_faults.py",
        "src/omnimarket/nodes/node_rsd_handover_check_effect/services/clause_failure.py",
        "src/omnimarket/nodes/node_rsd_handover_check_effect/services/failure_facts_plugin.py",
        "uv.lock",
        ".pre-commit-config.yaml",
        "src/shapes/test_helper.py",
        "src/shapes/helper_test.py",
        "/etc/outside.py",
    ],
)
def test_clause_file_is_pinned_refuses_a_fault_beside_the_product(
    tmp_path: Path, path: str
) -> None:
    report = _report(_repo(tmp_path, edit=_set_fault("file", path)))

    assert _line(report, "refused").startswith(
        "clause-faults: refused fault-touches-protected-file"
    )


def test_clause_file_is_pinned_to_the_head_of_other_contracts(tmp_path: Path) -> None:
    """Only this ticket's contract and its clause file may follow the pinned head."""
    root = _repo(tmp_path, after={"contracts/OMN-2.yaml": "ticket_id: OMN-2\n"})

    assert _line(_report(root), "refused").startswith(
        "clause-faults: refused another-head"
    )


def test_every_delivered_criterion_is_counted_and_no_other(tmp_path: Path) -> None:
    report = _report(_repo(tmp_path, delivers=("AC1",)))

    assert not [x for x in report.lines if x.startswith("clause-faults: AC2 ")]
    assert "total criteria=1 " in _line(report, "total")


def test_every_delivered_criterion_is_counted_when_evidence_predates_the_head(
    tmp_path: Path,
) -> None:
    """The last commit leaves every evidence item as the commit before it had it."""
    root = _repo(tmp_path)
    contract = root / "contracts/OMN-1.yaml"
    contract.write_text(contract.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    _git(root, "commit", "-qam", "touch the contract, not its evidence")

    assert _report(root).caught == 2


def test_every_delivered_criterion_is_counted_clause_by_clause(
    tmp_path: Path,
) -> None:
    """A criterion none of whose clauses has a fault still prints each clause."""

    def edit(document: dict[str, Any]) -> None:
        criterion = document["criteria"][0]
        criterion["clauses"] = [{"text": x["text"]} for x in criterion["clauses"]]

    report = _report(_repo(tmp_path, edit=edit))

    for number in (1, 2, 3):
        assert "unproven, no fault" in _line(report, f"AC1 [{number}]")


def test_clause_limits_come_from_the_store_time_limit_bounds_a_fault_run(
    tmp_path: Path,
) -> None:
    edit = _set_fault("replace", "__import__('time').sleep(30) or 5 * qty")
    report = _report(_repo(tmp_path, edit=edit), time_limit_s=8)

    assert "the run passed the time limit" in _line(report, "AC1 [1]")


def test_clause_limits_come_from_the_store_cap_is_per_criterion(
    tmp_path: Path,
) -> None:
    def edit(document: dict[str, Any]) -> None:
        second = _clause(
            "names the currency",
            "5 * qty",
            "6 * qty",
            "test_unit_price",
            "unit price",
        )
        _second_criterion(document, {**second, "item": "dod-AC2"})

    root = _repo(tmp_path, edit=edit, also_bound=("AC2",))

    assert " caught (" in _line(_report(root, max_faults=1), "AC2 [1]")


def test_clause_limits_come_from_the_store_cap_counts_faults_only(
    tmp_path: Path,
) -> None:
    def edit(document: dict[str, Any]) -> None:
        clauses = document["criteria"][0]["clauses"]
        clauses[0] = {"text": clauses[0]["text"]}

    report = _report(_repo(tmp_path, edit=edit), max_faults=1)

    assert " caught (" in _line(report, "AC1 [2]")


@pytest.mark.parametrize(
    ("exact", "other"),
    [
        ("charges 5 per item", "Charges 5 per item"),
        ("takes 10 percent off from 10 items", "takes 10 Percent off from 10 items"),
        ("refuses a negative quantity", "refuses a negative quantitY"),
    ],
)
def test_clause_file_is_pinned_to_the_letter_case(
    tmp_path: Path, exact: str, other: str
) -> None:
    """A clause that differs from the live criterion in letter case only is not its text."""

    def edit(text: str) -> Edit:
        return lambda d: _first(d).update(text=text)

    refused = _report(_repo(tmp_path / "other", edit=edit(other)))
    accepted = _report(_repo(tmp_path / "exact", edit=edit(exact)))

    assert _line(refused, "refused").startswith(
        f"clause-faults: refused clause-not-criterion-text: AC1 {other!r}"
    )
    assert len(refused.lines) == 1
    assert (refused.caught, refused.not_caught, refused.unproven) == (0, 0, 0)
    assert exact in _line(accepted, "AC1 [1]")


@pytest.mark.parametrize(
    "text", ["charges5 per item", "charges 5 peritem", "charges 5 per it em"]
)
def test_clause_file_is_pinned_to_the_word_breaks(tmp_path: Path, text: str) -> None:
    """A re-wrapped clause is the same text; a joined or split word is not."""
    refused = _report(
        _repo(tmp_path / "other", edit=lambda d: _first(d).update(text=text))
    )
    wrapped = _report(
        _repo(
            tmp_path / "wrapped",
            edit=lambda d: _first(d).update(text="charges 5\n   per  item"),
        )
    )

    assert _line(refused, "refused").startswith(
        "clause-faults: refused clause-not-criterion-text"
    )
    assert "charges 5 per item" in _line(wrapped, "AC1 [1]")


class _AnsweringEnviron(dict[str, str]):
    """The process environment, in which every unset name reads as one valid number."""

    def __init__(self, held: dict[str, str], answer: str) -> None:
        super().__init__(held)
        self._answer = answer

    def __getitem__(self, name: str) -> str:
        if not isinstance(name, str):
            raise KeyError(name)
        return super().get(name, self._answer)

    def __contains__(self, name: object) -> bool:
        # subprocess asks for b"PATH" in the same mapping; only text names are settings.
        return isinstance(name, str)

    def get(self, name: str, default: Any = None) -> Any:
        return self[name] if isinstance(name, str) else default


def _answer_every_limit_name(monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    """Set the names a fallback would plausibly read, and answer any other name too."""
    stems = [TIME_KEY, COUNT_KEY, "fault_time_limit_s", "faults_per_criterion_max"]
    prefixes = ["", "ONEX_", "RSD_", "ONEX_RSD_", "RSD_HANDOVER_", "ONEX_RSD_HANDOVER_"]
    for prefix in prefixes:
        for stem in stems:
            monkeypatch.setenv(f"{prefix}{stem}".upper(), answer)
            monkeypatch.setenv(f"{prefix}{stem}", answer)
    monkeypatch.setattr(os, "environ", _AnsweringEnviron(dict(os.environ), answer))


class _NoRecord:
    async def read_current(self, overlay_id: str) -> None:
        return None


def _stored_report(root: Path, store: Any) -> ModelClauseFaultReport:
    """The report over the limits the command's request carries from ``store``."""
    request = build_request("OMN-1", str(root), "HEAD~1", store=store, arm="none")
    return _report(
        root,
        time_limit_s=request.clause_fault_time_limit_s,
        max_faults=request.clause_faults_per_criterion_max,
    )


@pytest.mark.parametrize(
    ("store", "unread", "read"),
    [
        pytest.param(_Holding({COUNT_KEY: 5}), [TIME_KEY], [COUNT_KEY], id="time"),
        pytest.param(_Holding({TIME_KEY: 60}), [COUNT_KEY], [TIME_KEY], id="count"),
        pytest.param(_NoRecord(), [TIME_KEY, COUNT_KEY], [], id="no-record"),
    ],
)
def test_clause_limits_come_from_the_store_and_never_from_the_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: Any,
    unread: list[str],
    read: list[str],
) -> None:
    root = _repo(tmp_path)
    _answer_every_limit_name(monkeypatch, "60")

    report = _stored_report(root, store)

    line = _line(report, "not judged")
    assert all(key in line for key in unread), line
    assert not any(key in line for key in read), line
    assert len(report.lines) == 1
    assert (report.caught, report.not_caught, report.unproven) == (0, 0, 0)


def test_clause_limits_come_from_the_store_whatever_the_environment_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path)
    store = _Holding({TIME_KEY: 60, COUNT_KEY: 1})
    plain = _stored_report(root, store)
    _answer_every_limit_name(monkeypatch, "99")

    with_environment = _stored_report(root, store)

    for report in (plain, with_environment):
        assert "over the limit of 1" in _line(report, "AC1 [2]")
        assert (report.caught, report.not_caught, report.unproven) == (1, 0, 3)


@pytest.mark.parametrize(
    "path",
    [
        "src/omnimarket/testing/publisher_contract_fixture.py",
        "src/omnimarket/testing/__init__.py",
        "src/shapes/testing/helper.py",
        "src/shapes/testing/deep/er/helper.py",
        "testing/helper.py",
        "src/shapes/deep/testing/helper.py",
        "src/shapes/deep/er/still/testing/helper.py",
        "tests/helper.py",
        "src/shapes/tests/helper.py",
    ],
)
@pytest.mark.parametrize("position", [0, 2])
def test_clause_file_is_pinned_refuses_a_fault_on_test_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, position: int
) -> None:
    """One support file among product files refuses the whole file, before any run."""

    def never(*_: object) -> None:
        raise AssertionError("a refused file ran")

    def edit(document: dict[str, Any]) -> None:
        document["criteria"][0]["clauses"][position]["fault"]["file"] = path

    monkeypatch.setattr(clause_module._Copy, "__enter__", never)

    report = _report(_repo(tmp_path, edit=edit))

    assert report.lines == (
        f"clause-faults: refused fault-touches-protected-file: AC1 {path}",
    )
    assert (report.caught, report.not_caught, report.unproven) == (0, 0, 0)


@pytest.mark.parametrize(
    "path",
    [
        "src/shapes/testing.py",
        "src/shapes/testingkit/helper.py",
        "src/shapes/contest/helper.py",
        "testingkit/helper.py",
        "src/shapes/deep/contest/helper.py",
        "src/shapes/deep/er/still/testingkit/helper.py",
    ],
)
def test_clause_file_is_pinned_takes_a_fault_beside_test_support(
    tmp_path: Path, path: str
) -> None:
    """Product code whose name only resembles a support folder stays allowed."""

    def edit(document: dict[str, Any]) -> None:
        _first(document)["fault"]["file"] = path

    report = _report(_repo(tmp_path, edit=edit))

    assert "the fault does not apply" in _line(report, "AC1 [1]")
    assert "total criteria=2 " in _line(report, "total")


class _Store:
    """A settings store with no record."""

    async def read_current(self, overlay_id: str) -> None:
        return None


def test_handover_declared_folder_fault_run_collects_only_selected_files(
    tmp_path: Path,
) -> None:
    """The clean run collects the folder; each fault run only the file it selected from."""
    log = tmp_path / "collected.log"
    other = (
        "import pathlib\n\n"
        f"with pathlib.Path({str(log)!r}).open('a') as seen:\n"
        "    seen.write('other\\n')\n\n\n"
        "def test_unrelated():\n    assert True\n"
    )

    def add_other(document: dict[str, Any]) -> None:
        tree = tmp_path / "shapes"
        _write(tree, "tests/test_other.py", other)
        _git(tree, "add", "-A")
        _git(tree, "commit", "-qm", "another test file")
        document["head"] = _git(tree, "rev-parse", "HEAD")

    root = _repo(
        tmp_path,
        command=f"{sys.executable} -m pytest tests -k 'price or discount' -q",
        edit=add_other,
    )
    request = build_request(
        "OMN-1", str(root), "origin/dev", load_policy(), _Store()
    ).model_copy(
        update={
            "arm": "none",
            "clause_fault_time_limit_s": 60.0,
            "clause_faults_per_criterion_max": 5,
        }
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(handover_module, "BusTicketReader", lambda **_: _Reader())
        lines = handover_module._clause_report(request, 0.0)

    total = "clause-faults: total criteria=2 caught=2 not_caught=1 unproven=1"
    assert total in lines, lines
    # The first clean run selects; the second clean run and the three fault runs do not.
    assert log.read_text(encoding="utf-8").splitlines() == ["other"], lines
