# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One Lab proof record, one writer, one parser; the record is core's ModelDodReceipt (OMN-19998).

At landing tick 13230 (2026-11-29T01:36Z) the controller deferred five handed-off changes because each body held a Lab
line that named its head in prose, which each reader parsed its own way. The bodies below are those prose forms (heads as
read at the tick). They are the refused cases; the writer's own output is the accepted case.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest
import yaml
from omnibase_core.models.contracts.ticket.model_dod_receipt import ModelDodReceipt

from omnimarket.nodes.node_lab_proof_record_compute.handlers import (
    handler_lab_proof_record as lp,
)
from omnimarket.nodes.node_lab_proof_record_compute.models.model_lab_proof_request import (
    ModelLabProofRequest,
)
from omnimarket.nodes.node_lab_proof_record_compute.runtime_lab_proof_record_cli import (
    main,
)

pytestmark = pytest.mark.unit

HEAD = "ac004eb2" + "0123456789abcdef0123456789abcdef"
assert len(HEAD) == 40
DEFERRED_BODIES = {
    "pr-1": f"Adds a file.\n\nLab: host h053, head {HEAD[:8]}... pytest ok\n\nCloses OMN-1",
    "pr-2": f"Doc.\n\nLab: host h053, head {HEAD}, observation ok\n",
    "pr-3": f"Fix.\n\nLab: observation ok on head {HEAD[:12]} (host h053)\n",
    "pr-4": f"Fix.\n\nLab: host h053, lane x, the run showed ok on head {HEAD[:8]}\n",
    "pr-5": f"Fix.\n\nLab: host h053 observation ok on head {HEAD[:8]}...\n",
}
FIELDS = {
    "ticket": "OMN-19998",
    "lane": "q-labform2-151000",
    "host": "h053",
    "head": HEAD,
    "command": "pytest tests/test_lab_proof_record.py -q",
    "observed": "12 passed",
    "known-good": "the writer's record passes the parser",
    "known-bad": "a prose Lab line is refused",
    "read-at": "2026-11-29T02:00:00Z",
}


def _write(**over: str) -> tuple[int, str, str]:
    fields = {**FIELDS, **over}
    argv = ["write"] + [a for k, v in fields.items() for a in (f"--{k}", v)]
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def _record_text() -> str:
    code, out, _ = _write()
    assert code == 0
    return out


def _block(text: str) -> dict[str, object]:
    loaded = yaml.safe_load(text.split("```yaml lab-proof\n")[1].split("```")[0])
    assert isinstance(loaded, dict)
    return loaded


@pytest.mark.parametrize(("pr", "body"), sorted(DEFERRED_BODIES.items()))
def test_the_five_deferred_prose_bodies_are_refused(pr: str, body: str) -> None:
    ok, named = lp.lab_verdict([body], HEAD)
    assert not ok, (pr, named)
    assert named == [], (pr, named)
    res = lp.HandlerLabProofRecord().handle(
        ModelLabProofRequest(operation="check", text=body, head=HEAD)
    )
    assert res.code == 65
    assert "holds no Lab proof record" in res.stderr
    assert "node_lab_proof_record_compute write" in res.stderr


def test_the_writers_output_is_accepted_and_round_trips_through_the_model() -> None:
    text = _record_text()
    assert text.startswith(f"Lab: head={HEAD}\n\n```yaml lab-proof\n")
    assert text.endswith("```\n")
    records, refused = lp.parse_records(text)
    assert refused == []
    assert len(records) == 1
    assert records[0] == ModelDodReceipt.model_validate(_block(text))
    assert (records[0].host, records[0].known_good, records[0].known_bad) == (
        "h053",
        FIELDS["known-good"],
        FIELDS["known-bad"],
    )
    assert lp.lab_verdict([text], HEAD) == (True, [])
    assert lp.lab_verdict(["a body\n", text], HEAD[:12]) == (True, [])
    res = lp.HandlerLabProofRecord().handle(
        ModelLabProofRequest(operation="check", text=text, head=HEAD)
    )
    assert res.code == 0
    assert res.stdout.startswith("OK")


def test_a_record_of_an_earlier_head_proves_that_head_only() -> None:
    ok, named = lp.lab_verdict([_record_text()], "f" * 40)
    assert not ok
    assert named == [HEAD]


def test_the_serialization_is_identical_every_time() -> None:
    assert _record_text() == _record_text()
    assert _write(host="h200")[1] != _record_text()


@pytest.mark.parametrize(
    "missing",
    [
        "ticket",
        "lane",
        "host",
        "head",
        "command",
        "observed",
        "known-good",
        "known-bad",
    ],
)
def test_the_writer_refuses_a_missing_field(missing: str) -> None:
    fields = {k: v for k, v in FIELDS.items() if k != missing}
    argv = ["write"] + [a for k, v in fields.items() for a in (f"--{k}", v)]
    with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
        assert main(argv) == 64


@pytest.mark.parametrize("missing", list(lp.REQUIRED_FIELDS))
def test_the_handler_refuses_a_missing_field_by_name(missing: str) -> None:
    fields = {
        "ticket_id": "OMN-19998",
        "host": "h053",
        "runner": "lane",
        "commit_sha": HEAD,
        "probe_command": "c",
        "probe_stdout": "o",
        "known_good": "g",
        "known_bad": "b",
        "run_timestamp": "2026-11-29T02:00:00Z",
    }
    del fields[missing]
    res = lp.HandlerLabProofRecord().handle(
        ModelLabProofRequest(operation="write", fields=fields)
    )
    assert res.code == 65
    assert res.stdout == ""
    assert missing in res.stderr


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("head", "ac004eb2"),
        ("known-good", "two\nlines"),
        ("known-bad", " padded"),
        ("ticket", "x"),
    ],
)
def test_the_writer_refuses_an_invalid_field(field: str, value: str) -> None:
    code, out, err = _write(**{field: value})
    assert code == 65
    assert out == ""
    assert "refused" in err


def test_a_hand_edited_record_is_refused_by_the_parser() -> None:
    text = _record_text()
    no_host = "\n".join(
        line for line in text.splitlines() if not line.startswith("host:")
    )
    for bad in (
        text.replace("known_bad:", "known_worse:"),
        text.replace(f"commit_sha: {HEAD}", "commit_sha: ac004eb2"),
        no_host + "\n",
        text.replace("status: PASS", "status: FAIL"),
    ):
        records, refused = lp.parse_records(bad)
        assert records == [], bad
        assert len(refused) == 1, bad
        assert not lp.lab_verdict([bad], HEAD)[0]


def test_a_single_line_head_cell_is_not_a_record() -> None:
    assert not lp.lab_verdict([f"Lab: head={HEAD} host=h053 lane=x"], HEAD)[0]


def test_check_reads_a_comment_on_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(_record_text()))
    with redirect_stdout(io.StringIO()):
        assert main(["check", "--head", HEAD]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(DEFERRED_BODIES["pr-4"]))
    with redirect_stderr(io.StringIO()):
        assert main(["check", "--head", HEAD]) == 65
