# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The program writes the whole handler module from one request and the stored bodies (OMN-28641 AC5).

The protocol, the stored bodies and every expected value were written by hand. The written package is imported from
an empty folder, its own files are looked at, and it is strictly type checked.
"""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_compute import (
    HandlerNodeFrameCompute,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
)

_EXAMPLES = Path(__file__).parent / "examples"
_ROOT = "frames_under_test"

_HEAD = """from __future__ import annotations

from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class Phase(StrEnum):
    FREE = "free"
    HELD = "held"


class Kind(StrEnum):
    TAKE = "take"
    DROP = "drop"
    RECALL = "recall"


class Answer(StrEnum):
    APPLIED = "applied"
    BAD_ROW = "bad_row"
    BAD_EVENT = "bad_event"
    WRONG_PHASE = "wrong_phase"
    WRONG_KEEPER = "wrong_keeper"
    KEEPER_LIVE = "keeper_live"


class Note(StrEnum):
    WRITE = "write"
    RECALL = "recall"
    LOG = "log"


class Slot(BaseModel):
    model_config = ConfigDict(strict=True)
    key: Annotated[str, Field(min_length=1)]
    phase: Phase
    keeper: Annotated[str, Field(min_length=1)] | None
    since: AwareDatetime | None
    count: int


class Move(BaseModel):
    model_config = ConfigDict(strict=True)
    kind: Kind
    at: AwareDatetime
    keeper: Annotated[str, Field(min_length=1)] | None = None
    live: bool | None = None


class Order(BaseModel):
    model_config = ConfigDict(strict=True)
    note: Note
    version: str | None = None
    keeper: str | None = None


class Step(BaseModel):
    row: Slot
    reason: Answer


class Outcome(BaseModel):
    model_config = ConfigDict(strict=True)
    row: Slot
    intents: tuple[Order, ...]
    reason: Answer
"""

_METHODS = {
    "row_fault": """    def row_fault(self, row: Slot) -> Answer | None:
        \"\"\"A held slot without a keeper or a time, or a count below zero, is a bad row.\"\"\"
        ...
""",
    "event_fault": """    def event_fault(self, event: Move) -> Answer | None:
        \"\"\"A recall says whether the keeper is live; a take and a drop name the keeper.\"\"\"
        ...
""",
    "first_refusal": """    def first_refusal(
        self, row_fault: Answer | None, event_fault: Answer | None
    ) -> Answer | None:
        \"\"\"A bad row is answered before a bad event.\"\"\"
        ...
""",
    "take": """    def take(self, row: Slot, event: Move) -> Step:
        \"\"\"A free slot is taken until five minutes after the event.\"\"\"
        ...
""",
    "drop": """    def drop(self, row: Slot, event: Move) -> Step:
        \"\"\"The keeper gives the slot back.\"\"\"
        ...
""",
    "recall": """    def recall(self, row: Slot, event: Move) -> Step:
        \"\"\"A held slot whose keeper is not live is recalled; the row stays.\"\"\"
        ...
""",
    "row_after": """    def row_after(self, row: Slot, stepped: Slot, reason: Answer) -> Slot:
        \"\"\"The stepped row only when applied, else the given row.\"\"\"
        ...
""",
    "orders": """    def orders(
        self,
        row: Slot,
        row_version: str,
        event: Move,
        after: Slot,
        reason: Answer,
    ) -> tuple[Order, ...]:
        \"\"\"Write, then recall, then log; nothing when not applied.\"\"\"
        ...
""",
}

_BODIES = {
    "row_fault": """def row_fault(row: Slot) -> Answer | None:
    if row.phase is Phase.HELD and (row.keeper is None or row.since is None):
        return Answer.BAD_ROW
    if row.count < 0:
        return Answer.BAD_ROW
    return None
""",
    "event_fault": """def event_fault(event: Move) -> Answer | None:
    if event.kind is Kind.RECALL:
        return Answer.BAD_EVENT if event.live is None else None
    return Answer.BAD_EVENT if event.keeper is None else None
""",
    "first_refusal": """def first_refusal(
    row_fault: Answer | None, event_fault: Answer | None
) -> Answer | None:
    if row_fault is not None:
        return row_fault
    return event_fault
""",
    "take": """def take(row: Slot, event: Move) -> Step:
    taken = row.model_copy(
        update={
            "phase": Phase.HELD,
            "keeper": event.keeper,
            "since": event.at + timedelta(minutes=5),
            "count": row.count + 1,
        }
    )
    if row.phase is not Phase.FREE:
        return Step(row=taken, reason=Answer.WRONG_PHASE)
    return Step(row=taken, reason=Answer.APPLIED)
""",
    "drop": """def drop(row: Slot, event: Move) -> Step:
    # The freed row is built first; a refusal is not taken into the result.
    freed = row.model_copy(update={"phase": Phase.FREE, "keeper": None, "since": None})
    if row.phase is not Phase.HELD:
        return Step(row=freed, reason=Answer.WRONG_PHASE)
    if event.keeper != row.keeper:
        return Step(row=freed, reason=Answer.WRONG_KEEPER)
    return Step(row=freed, reason=Answer.APPLIED)
""",
    "recall": """def recall(row: Slot, event: Move) -> Step:
    if row.phase is not Phase.HELD:
        return Step(row=row, reason=Answer.WRONG_PHASE)
    if event.live:
        return Step(row=row, reason=Answer.KEEPER_LIVE)
    return Step(row=row, reason=Answer.APPLIED)
""",
    "row_after": """def row_after(row: Slot, stepped: Slot, reason: Answer) -> Slot:
    return stepped if reason is Answer.APPLIED else row
""",
    "orders": """def orders(
    row: Slot, row_version: str, event: Move, after: Slot, reason: Answer
) -> tuple[Order, ...]:
    if reason is not Answer.APPLIED:
        return ()
    out: list[Order] = []
    if after != row:
        out.append(Order(note=Note.WRITE, version=row_version))
    if event.kind is Kind.RECALL:
        out.append(Order(note=Note.RECALL, keeper=row.keeper))
    if after != row:
        out.append(Order(note=Note.LOG, keeper=after.keeper))
    return tuple(out)
""",
}

_ROLES: dict[str, Any] = {
    "row_fault": "row_fault",
    "event_fault": "event_fault",
    "first_refusal": "first_refusal",
    "result_row": "row_after",
    "intents": "orders",
    "steps": {"take": "take", "drop": "drop", "recall": "recall"},
    "result_record": "Outcome",
}


def _protocol(methods: dict[str, str], head: str = _HEAD) -> str:
    return f"{head}\n\nclass Bay(Protocol):\n" + "\n".join(methods.values())


def _request(
    *,
    bodies: dict[str, str] | None = None,
    roles: dict[str, Any] | None = None,
    methods: dict[str, str] | None = None,
    head: str = _HEAD,
) -> ModelNodeFrameComputeRequest:
    given = _BODIES if bodies is None else bodies
    return ModelNodeFrameComputeRequest.model_validate(
        {
            "node_name": "BayDesk",
            "node_kind": EnumCodeNodeKind.REDUCER,
            "protocol_name": "Bay",
            "protocol_source": _protocol(methods or _METHODS, head),
            "package_root": _ROOT,
            "bodies": [{"name": n, "source": s} for n, s in given.items()],
            "versioned_reducer": _ROLES if roles is None else roles,
        }
    )


def _run(request: ModelNodeFrameComputeRequest) -> ModelNodeFrameComputeResult:
    return HandlerNodeFrameCompute().handle(request)


@cache
def _bay() -> ModelNodeFrameComputeResult:
    result = _run(_request())
    assert result.refusals == ()
    return result


def _complete(result: ModelNodeFrameComputeResult) -> dict[str, str]:
    return {item.relative_path: item.content for item in result.complete_files}


def _write(root: Path, files: dict[str, str]) -> None:
    for relative, content in {"__init__.py": "", **files}.items():
        path = root / _ROOT / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


_PROBE = """
import inspect, json, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from frames_under_test.node_bay_desk.handlers import handler_bay_desk as h
from frames_under_test.node_bay_desk.models import model_bay_desk as m
out = {"files": [inspect.getfile(h.HandlerBayDesk), inspect.getfile(m.ModelBayDeskRequest)]}
job = json.loads(sys.stdin.read())
for name, request in job.get("handle", {}).items():
    decision = h.HandlerBayDesk().handle(m.ModelBayDeskRequest.model_validate_json(json.dumps(request)))
    out[name] = decision.model_dump(mode="json")
for name, (record, value) in job.get("python", {}).items():
    try:
        getattr(m, record).model_validate(eval(value, vars(m) | {"datetime": __import__("datetime")}))
        out[name] = "accepted"
    except ValueError:
        out[name] = "refused"
print(json.dumps(out))
"""


def _probe(root: Path, job: dict[str, Any]) -> dict[str, Any]:
    run = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=root,
        input=json.dumps(job),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    loaded: dict[str, Any] = json.loads(run.stdout)
    for source in loaded["files"]:
        assert Path(source).resolve().is_relative_to(root.resolve()), source
    return loaded


def _row(**change: object) -> dict[str, object]:
    free: dict[str, object] = {
        "key": "s1",
        "phase": "free",
        "keeper": None,
        "since": None,
        "count": 0,
    }
    return free | change


_HELD = _row(phase="held", keeper="ann", since="2030-01-01T00:00:00Z", count=1)


def _order(
    note: str, *, version: str | None = None, keeper: str | None = None
) -> dict[str, object]:
    return {"note": note, "version": version, "keeper": keeper}


def _case(row: dict[str, object], kind: str, **fields: object) -> dict[str, object]:
    event = {"kind": kind, "at": "2030-01-01T10:00:00Z", **fields}
    return {"row": row, "row_version": "v7", "event": event}


# name: request, row after, reason, intents
_CASES: dict[str, tuple[dict[str, object], dict[str, object], str, list[object]]] = {
    "taken": (
        _case(_row(), "take", keeper="ann"),
        _row(phase="held", keeper="ann", since="2030-01-01T10:05:00Z", count=1),
        "applied",
        [_order("write", version="v7"), _order("log", keeper="ann")],
    ),
    "recalled_without_a_row_change": (
        _case(_HELD, "recall", live=False),
        _HELD,
        "applied",
        [_order("recall", keeper="ann")],
    ),
    "wrong_keeper_keeps_the_given_row": (
        _case(_HELD, "drop", keeper="bob"),
        _HELD,
        "wrong_keeper",
        [],
    ),
    "live_keeper_is_not_recalled": (
        _case(_HELD, "recall", live=True),
        _HELD,
        "keeper_live",
        [],
    ),
    "bad_row_wins_over_an_incomplete_event": (
        _case(_row(phase="held"), "take"),
        _row(phase="held"),
        "bad_row",
        [],
    ),
    "incomplete_event": (_case(_row(), "take"), _row(), "bad_event", []),
}


@pytest.mark.unit
@pytest.mark.parametrize("name", _CASES)
def test_versioned_reducer_decides(tmp_path: Path, name: str) -> None:
    request, row, reason, intents = _CASES[name]
    _write(tmp_path, _complete(_bay()))
    got = _probe(tmp_path, {"handle": {name: request}})[name]
    assert got == {"row": row, "intents": intents, "reason": reason}


_AWARE = "datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC)"
_GOOD = f"dict(key='s1', phase=Phase.HELD, keeper='ann', since={_AWARE}, count=1)"
_STRICT = {
    "control": ("Slot", _GOOD, "accepted"),
    "word_for_an_enum": (
        "Slot",
        _GOOD.replace("Phase.HELD", "'held'"),
        "refused",
    ),
    "time_without_a_zone": (
        "Slot",
        _GOOD.replace(", tzinfo=datetime.UTC", ""),
        "refused",
    ),
    "empty_name": ("Slot", _GOOD.replace("keeper='ann'", "keeper=''"), "refused"),
    "invalid_finished_instance": (
        "Step",
        "dict(row=Slot.model_construct(key='', phase=Phase.FREE, keeper=None,"
        " since=None, count=0), reason=Answer.APPLIED)",
        "refused",
    ),
    "undeclared_record_reads_words": (
        "Step",
        f"dict(row={_GOOD}, reason='applied')",
        "accepted",
    ),
}


@pytest.mark.unit
def test_strict_records_refuse(tmp_path: Path) -> None:
    _write(tmp_path, _complete(_bay()))
    job = {"python": {n: (r, v) for n, (r, v, _) in _STRICT.items()}}
    got = _probe(tmp_path, job)
    assert {n: got[n] for n in _STRICT} == {n: w for n, (_, _, w) in _STRICT.items()}


def _handler_path(result: ModelNodeFrameComputeResult) -> str:
    return str(result.handler_path)


@pytest.mark.unit
def test_stored_bodies_stand_unchanged_and_the_frame_stays_beside() -> None:
    result = _bay()
    module = _complete(result)[_handler_path(result)]
    for source in _BODIES.values():
        assert source.strip("\n") in module
    frame = {item.relative_path: item.content for item in result.files}
    assert frame[_handler_path(result)].count("raise NotImplementedError") == 8
    assert "raise NotImplementedError" not in module
    assert set(frame) == set(_complete(result))


@pytest.mark.unit
def test_handle_holds_dispatch_calls_and_assembly_only() -> None:
    result = _bay()
    tree = ast.parse(_complete(result)[_handler_path(result)])
    handler = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    handle = next(n for n in handler.body if isinstance(n, ast.FunctionDef))
    called = set()
    for node in ast.walk(handle):
        assert not isinstance(node, ast.BoolOp | ast.BinOp | ast.UnaryOp | ast.IfExp)
        if isinstance(node, ast.Compare):
            assert all(isinstance(op, ast.Is | ast.IsNot) for op in node.ops)
            assert ast.unparse(node.comparators[0]) == "None"
        if isinstance(node, ast.Constant):
            assert node.value is None
        if isinstance(node, ast.Call):
            called.add(ast.unparse(node.func))
    assert set(_BODIES) <= called <= set(_BODIES) | {"Step", "Outcome"}


@pytest.mark.unit
def test_complete_package_is_strictly_typed_and_imports_only_what_it_uses(
    tmp_path: Path,
) -> None:
    _write(tmp_path, _complete(_bay()))
    mypy = [sys.executable, "-m", "mypy", "--strict", "--config-file", "/dev/null"]
    ruff = [sys.executable, "-m", "ruff", "check", "--isolated", "--no-cache"]
    for command in (
        [*mypy, "--no-incremental", "-p", _ROOT],
        [*ruff, "--select=F,I,E9", "--target-version=py312", _ROOT],
    ):
        run = subprocess.run(
            command, cwd=tmp_path, capture_output=True, text=True, check=False
        )
        assert run.returncode == 0, run.stdout + run.stderr


def _refusal(result: ModelNodeFrameComputeResult) -> list[tuple[str, str, str]]:
    assert result.files == ()
    assert result.complete_files == ()
    return [(r.method, r.parameter, r.reason) for r in result.refusals]


def _bodies(name: str, old: str, new: str) -> dict[str, str]:
    assert old in _BODIES[name]
    return _BODIES | {name: _BODIES[name].replace(old, new)}


@pytest.mark.unit
def test_name_the_frame_cannot_place_is_refused() -> None:
    bodies = _bodies("take", "timedelta(minutes=5)", "relativedelta(minutes=5)")
    assert _refusal(_run(_request(bodies=bodies))) == [
        ("take", "relativedelta", "a name the frame cannot place")
    ]


@pytest.mark.unit
def test_name_with_two_meanings_is_refused() -> None:
    head = _HEAD.replace(
        "from enum import StrEnum\n",
        "from enum import StrEnum\nfrom math import tau as Note\n",
    )
    assert _refusal(_run(_request(head=head))) == [
        ("orders", "Note", "a name with two meanings")
    ]


@pytest.mark.unit
def test_decision_without_a_body_is_refused() -> None:
    bodies = {n: s for n, s in _BODIES.items() if n != "recall"}
    assert _refusal(_run(_request(bodies=bodies))) == [
        ("recall", "", "a decision without a body")
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    "role", ["row_fault", "event_fault", "first_refusal", "result_row", "intents"]
)
def test_rule_without_a_decision_is_refused_by_its_name(role: str) -> None:
    roles = {n: v for n, v in _ROLES.items() if n != role}
    assert _refusal(_run(_request(roles=roles))) == [
        ("", role, "no decision for this rule")
    ]


@pytest.mark.unit
def test_event_kind_without_a_decision_is_refused() -> None:
    roles = _ROLES | {"steps": {"take": "take", "drop": "drop"}}
    assert _refusal(_run(_request(roles=roles))) == [
        ("", "recall", "a kind without a decision")
    ]


@pytest.mark.unit
def test_two_argument_form_keeps_refusing_two_decisions() -> None:
    request = ModelNodeFrameComputeRequest.model_validate(
        _request().model_dump() | {"versioned_reducer": None, "bodies": []}
    )
    assert [r.reason for r in _run(request).refusals] == ["a reducer has one decision"]


# sha256 of the whole result at the merge base, without the new field.
_AT_MERGE_BASE = {
    "locker": (
        "LockerPrice",
        "LockerRules",
        EnumCodeNodeKind.COMPUTE,
        "aa7ef86951146f4c203e1305ef7f8f6d27eed1eb3b2908386ad954562ab22bde",
    ),
    "tray": (
        "TraySales",
        "Tray",
        EnumCodeNodeKind.REDUCER,
        "b2bdebb0154ebb4276310e5319db7502044aada562667373fac68a1868c64fe1",
    ),
}


@pytest.mark.unit
@pytest.mark.parametrize("example", _AT_MERGE_BASE)
def test_present_form_keeps_its_bytes_and_takes_stored_bodies(example: str) -> None:
    node_name, protocol, kind, digest = _AT_MERGE_BASE[example]
    facts: dict[str, object] = {
        "node_name": node_name,
        "node_kind": kind,
        "protocol_name": protocol,
        "protocol_source": (_EXAMPLES / f"{example}_protocol.txt").read_text("utf-8"),
    }
    plain = _run(ModelNodeFrameComputeRequest.model_validate(facts)).model_dump(
        mode="json"
    )
    plain.pop("complete_files", None)
    encoded = json.dumps(plain, sort_keys=True).encode()
    assert hashlib.sha256(encoded).hexdigest() == digest

    right = (_EXAMPLES / f"{example}_right.txt").read_text("utf-8")
    bodies = [
        {"name": node.name, "source": ast.get_source_segment(right, node)}
        for node in ast.parse(right).body
        if isinstance(node, ast.FunctionDef)
    ]
    full = _run(ModelNodeFrameComputeRequest.model_validate(facts | {"bodies": bodies}))
    assert full.refusals == ()
    for body in bodies:
        assert str(body["source"]) in _complete(full)[_handler_path(full)]


@pytest.mark.unit
def test_command_answers_the_same_complete_module(tmp_path: Path) -> None:
    (tmp_path / "request.json").write_text(
        _request().model_dump_json(), encoding="utf-8"
    )
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnibase_core.cli.cli_commands",
            "node",
            "node_node_frame_compute",
            "--input",
            "request.json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    state = json.loads(
        (tmp_path / ".onex_state" / "workflow_result.json").read_text("utf-8")
    )
    written = {
        item["relative_path"]: item["content"]
        for item in state["terminal_payload"]["complete_files"]
    }
    assert written == _complete(_bay())
