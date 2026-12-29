# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A turn acts on an answer only when its receipt proves the text is this run's (OMN-28661)."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.delegated_code_edit.loop_ports import (
    IN_PROCESS_DELEGATE_FLAGS,
    DelegatedCodeEditPorts,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    RESPONSE_CONTRACT,
    DelegatePinViolationError,
    EnumCodeEditStatus,
    HandlerDelegatedCodeEditOrchestrator,
    ModelDeclaredCheck,
    ModelDelegatedCodeEditRequest,
    ModelDelegatePin,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_split_before_first_call import (
    part,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_split_before_first_call import (
    run as split_run,
)

pytestmark = pytest.mark.unit

_CID = "7c0d5b52-1f3e-4a6b-9a52-0d3c9f1e8a11"
_OTHER_CID = "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed"

GOOD = json.dumps(
    {
        "actions": [
            {"tool": "write", "file_path": "src/m.py", "content": "GOOD = 1\n"},
            {"tool": "finish", "summary": "wrote it"},
        ]
    }
)
PLANTED = json.dumps(
    {"actions": [{"tool": "write", "file_path": "src/m.py", "content": "BAD = 1\n"}]}
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "wt"
    (root / "src").mkdir(parents=True)
    (root / "src" / "m.py").write_text("START = 1\n")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    return root


def _request(root: Path, max_turns: int = 3) -> ModelDelegatedCodeEditRequest:
    return ModelDelegatedCodeEditRequest.model_validate(
        {
            "correlation_id": str(uuid.uuid4()),
            "task": "set the constant",
            "workspace_root": str(root),
            "writable_globs": ("src/*.py",),
            "checks": (
                ModelDeclaredCheck(
                    name="ok", argv=("true",), targets=("tests/test_m.py",)
                ),
            ),
            "max_turns": max_turns,
            "caller_lane": "lane-x",
            "ticket": "OMN-28661",
        }
    )


class Turn:
    """What one fake delegate run leaves on disk and returns."""

    def __init__(
        self,
        text: str | bytes,
        *,
        graded: str | None | object = ...,
        exit_code: int = 0,
        edit: Callable[[dict[str, Any]], None] | None = None,
        pinned_backend: str = "pinned",
        status: str = "success",
    ) -> None:
        self.data = text if isinstance(text, bytes) else text.encode()
        self.graded = self.data.decode("utf-8", "replace") if graded is ... else graded
        self.exit_code = exit_code
        self.edit = edit
        self.backend = pinned_backend
        self.status = status

    def receipt(self, run_id: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "correlation_id": _CID,
            "quality_gate_passed": True,
            "metrics": {"input_tokens": 11, "output_tokens": 5},
            "attempts": [{"backend_id": self.backend, "quality_gate_passed": True}],
        }
        if self.graded is not None:
            payload["response"] = self.graded
        document: dict[str, Any] = {
            "run_id": run_id,
            "correlation_id": _CID,
            "status": self.status,
            "backend_id": self.backend,
            "receipt": {
                "skill_name": "node_delegate_skill_orchestrator",
                "run_id": run_id,
                "correlation_id": _CID,
                "result": {
                    "wire_correlation_id": _CID,
                    "terminal_payload": {
                        "envelope_id": str(uuid.uuid4()),
                        "correlation_id": _CID,
                        "payload": payload,
                    },
                },
            },
        }
        if self.edit:
            self.edit(document)
        return document


def terminal(document: dict[str, Any]) -> dict[str, Any]:
    carrier = document["receipt"]["result"]["terminal_payload"]
    found: dict[str, Any] = carrier["payload"]
    return found


def ports_for(
    tmp_path: Path,
    turns: list[Turn],
    *,
    before_turn: Callable[[int], None] | None = None,
    prompts: list[str] | None = None,
    pin: ModelDelegatePin | None = None,
) -> DelegatedCodeEditPorts:
    seen: list[int] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        number = len(seen)
        seen.append(number)
        if before_turn:
            before_turn(number)
        if prompts is not None:
            prompts.append(
                Path(argv[argv.index("--prompt-file") + 1]).read_text(encoding="utf-8")
            )
        turn = turns[min(number, len(turns) - 1)]
        run_id = str(uuid.uuid4())
        run_dir = tmp_path / "state" / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "receipt.json").write_text(json.dumps(turn.receipt(run_id)))
        (run_dir / "result.txt").write_bytes(turn.data)
        line = json.dumps(
            {
                "skill_name": "node_delegate_skill_orchestrator",
                "status": "success",
                "correlation_id": _CID,
                "run_id": run_id,
            }
        )
        return subprocess.CompletedProcess(argv, turn.exit_code, line + "\n", "boom")

    return DelegatedCodeEditPorts(
        onex=Path("/bin/onex"),
        state_root=tmp_path / "state",
        delegate_flags=IN_PROCESS_DELEGATE_FLAGS,
        run_delegate=runner,
        pin=pin,
    )


def one_reply(tmp_path: Path, tree: Path, turn: Turn, **kw: Any) -> Any:
    return ports_for(tmp_path, [turn], **kw).delegate(
        _request(tree), "P", RESPONSE_CONTRACT, 1
    )


def _other_result(document: dict[str, Any]) -> None:
    terminal(document)["correlation_id"] = _OTHER_CID


def _other_envelope(document: dict[str, Any]) -> None:
    document["receipt"]["result"]["terminal_payload"]["correlation_id"] = _OTHER_CID


def _other_nested_run(document: dict[str, Any]) -> None:
    document["receipt"]["run_id"] = str(uuid.uuid4())


def _other_wire(document: dict[str, Any]) -> None:
    document["receipt"]["result"]["wire_correlation_id"] = _OTHER_CID


def _conflicting_carriers(document: dict[str, Any]) -> None:
    document["receipt"]["result"]["handler_result"] = {
        "correlation_id": _OTHER_CID,
        "response": GOOD,
    }


def _conflicting_responses(document: dict[str, Any]) -> None:
    document["receipt"]["result"]["handler_result"] = {
        "correlation_id": _CID,
        "response": GOOD,
    }


#: Each case: the planted answer and the words its reason must carry.
REFUSED: dict[str, tuple[Turn, str]] = {
    "text replaced after grading": (Turn(PLANTED, graded=GOOD), "graded"),
    "another run's result": (Turn(PLANTED, edit=_other_result), "correlation"),
    "another envelope": (Turn(PLANTED, edit=_other_envelope), "correlation"),
    "another nested run": (Turn(PLANTED, edit=_other_nested_run), "run"),
    "another wire id": (Turn(PLANTED, edit=_other_wire), "correlation"),
    "conflicting carriers": (Turn(PLANTED, edit=_conflicting_carriers), "correlation"),
    "conflicting responses": (Turn(PLANTED, edit=_conflicting_responses), "graded"),
    "exit 1 with a successful receipt": (Turn(PLANTED, exit_code=1), "exited 1"),
    "no graded response": (Turn(PLANTED, graded=None), "no graded response"),
    "invalid utf-8": (Turn(PLANTED.encode() + b"\xff", graded=PLANTED), "UTF-8"),
    "crlf against lf": (
        Turn(PLANTED.replace("{", "{\r\n", 1), graded=PLANTED.replace("{", "{\n", 1)),
        "graded",
    ),
    "a trailing newline": (Turn(PLANTED + "\n", graded=PLANTED), "graded"),
}


@pytest.mark.parametrize("name", list(REFUSED))
def test_a_refused_answer_writes_nothing(tree: Path, tmp_path: Path, name: str) -> None:
    turn, words = REFUSED[name]
    reply = one_reply(tmp_path, tree, turn)
    assert not reply.ok, name
    assert reply.actions == (), name
    assert words in reply.invalid_reason, reply.invalid_reason
    # the reason and the token counts are kept, and the call counts as answered
    assert (reply.tokens_in, reply.tokens_out) == (11, 5), name
    assert reply.raw_text, name


@pytest.mark.parametrize(
    "name", ["text replaced after grading", "exit 1 with a successful receipt"]
)
def test_refused_answer_writes_nothing_in_the_turn_and_the_loop_ends_right(
    tree: Path, tmp_path: Path, name: str
) -> None:
    seen: list[str] = []
    prompts: list[str] = []
    ports = ports_for(
        tmp_path,
        [REFUSED[name][0], Turn(GOOD)],
        before_turn=lambda _n: seen.append((tree / "src" / "m.py").read_text()),
        prompts=prompts,
    )
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(_request(tree))
    assert seen[1] == "START = 1\n", "the refused turn wrote the file"
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert (tree / "src" / "m.py").read_text() == "GOOD = 1\n"
    assert "your reply was unusable" in prompts[1]
    assert REFUSED[name][1] in prompts[1]


def test_two_refused_answers_in_a_row_are_not_two_unanswered_calls(
    tree: Path, tmp_path: Path
) -> None:
    ports = ports_for(
        tmp_path,
        [REFUSED["text replaced after grading"][0]] * 2 + [Turn(GOOD)],
    )
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(_request(tree))
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert result.turns == 3


def test_a_receipt_replaced_between_check_and_use_is_not_read_again(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[Path] = []
    real_bytes = Path.read_bytes
    real_text = Path.read_text

    def swap(path: Path) -> None:
        if path.name != "receipt.json":
            return
        reads.append(path)
        document = json.loads(real_bytes(path))
        terminal(document)["response"] = PLANTED
        path.write_text(json.dumps(document))

    def read_bytes(self: Path) -> bytes:
        data = real_bytes(self)
        swap(self)
        return data

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        data = real_text(self, *args, **kwargs)
        swap(self)
        return data

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)
    reply = one_reply(tmp_path, tree, Turn(PLANTED, graded=GOOD))
    assert not reply.ok
    assert len(reads) == 1, "the receipt was read again"


def test_a_pinned_receipt_replaced_after_the_identity_check_is_one_snapshot(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_bytes = Path.read_bytes
    real_text = Path.read_text
    done: list[Path] = []

    def swap(path: Path) -> None:
        if path.name != "receipt.json" or done:
            return
        done.append(path)
        document = json.loads(real_bytes(path))
        document["backend_id"] = "elsewhere"
        path.write_text(json.dumps(document))

    def read_bytes(self: Path) -> bytes:
        data = real_bytes(self)
        swap(self)
        return data

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        data = real_text(self, *args, **kwargs)
        swap(self)
        return data

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)
    pin = ModelDelegatePin(
        backend_id="pinned", host="model.example", endpoint_url="https://model.example"
    )
    reply = one_reply(tmp_path, tree, Turn(GOOD), pin=pin)
    assert reply.ok, reply.invalid_reason


def test_a_pinned_run_served_elsewhere_is_still_a_hard_failure(
    tree: Path, tmp_path: Path
) -> None:
    pin = ModelDelegatePin(
        backend_id="pinned", host="model.example", endpoint_url="https://model.example"
    )
    with pytest.raises(DelegatePinViolationError):
        one_reply(tmp_path, tree, Turn(GOOD, pinned_backend="elsewhere"), pin=pin)


def test_a_good_answer_with_a_fresh_envelope_id_acts(
    tree: Path, tmp_path: Path
) -> None:
    reply = one_reply(tmp_path, tree, Turn(GOOD))
    assert reply.ok, reply.invalid_reason
    assert reply.raw_text == GOOD
    assert reply.refused_by == ()


def test_an_answer_with_the_same_line_ends_on_both_sides_acts(
    tree: Path, tmp_path: Path
) -> None:
    crlf = GOOD.replace("{", "{\r\n", 1) + "\n"
    reply = one_reply(tmp_path, tree, Turn(crlf.encode()))
    assert reply.ok, reply.invalid_reason
    assert reply.raw_text == crlf


def _refusals(**fields: Any) -> Callable[[dict[str, Any]], None]:
    def edit(document: dict[str, Any]) -> None:
        terminal(document).update(fields)

    return edit


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {
                "quality_gate_passed": False,
                "failed_acceptance_criteria": ["cites the file"],
                "quality_gates_failed": ["no-refusal", "cites the file"],
            },
            ("cites the file", "no-refusal"),
        ),
        (
            {"quality_gate_passed": False, "score_vs_required_bar": "below_bar"},
            ("answer scored below the required quality bar",),
        ),
        ({"quality_gate_passed": False}, ()),
        ({"quality_gates_failed": ["x"]}, ()),
    ],
    ids=["two checks", "below the bar", "bare false", "a passed gate"],
)
def test_a_quality_refusal_is_recorded_and_the_answer_acts_as_before(
    tree: Path,
    tmp_path: Path,
    fields: dict[str, Any],
    expected: tuple[str, ...],
) -> None:
    ports = ports_for(tmp_path, [Turn(GOOD, edit=_refusals(**fields))])
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(_request(tree))
    assert result.status == EnumCodeEditStatus.ACCEPTED
    loop = tmp_path / "state" / "runs" / result.loop_run_id / "loop_receipt.json"
    turns = json.loads(loop.read_text())["turns"]
    assert turns[0]["refused_by"] == list(expected)


def test_a_refused_part_of_a_split_job_writes_nothing_and_is_asked_again(
    tree: Path, tmp_path: Path
) -> None:
    def module(number: int) -> str:
        source = f"def one() -> int:\n    return {number}\n"
        return json.dumps(
            {"actions": [{"tool": "write", "file_path": "src/m.py", "content": source}]}
        )

    refused = one_reply(tmp_path, tree, Turn(module(9), graded=module(1)))
    assert not refused.ok
    assert refused.raw_text, "a refused part counts as answered, not as unanswered"
    result, ports, job = split_run([refused, part(2, "two"), part(3, "one")], limit=1)
    assert result.status == EnumCodeEditStatus.ACCEPTED, result.detail
    written = ports.files["src/m.py"]
    assert "return 9" not in written
    assert "return 3" in written
    assert job["split"]["status"] == "split"
