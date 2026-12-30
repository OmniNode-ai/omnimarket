# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command line of an assigned start, with its settings loading (OMN-28588 AC2)."""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_remote_lane_start_orchestrator import (
    runtime_remote_lane_start as entry,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.lane_start_fixtures import (
    settings,
    snapshot,
)
from tests.nodes.node_remote_lane_start_orchestrator.placer_start_builders import (
    BRIEF,
    HOST,
    LANE,
    OWNER,
    REFUSED_WORDS,
    REPO,
    SHA,
    TICKET,
    assignment,
    facts,
    identity_digest,
    run_id,
    run_identity,
)

pytestmark = pytest.mark.unit

#: Far ahead: the command line reads the real clock.
FAR = "2999-01-01T00:00:00+00:00"


class Line:
    def __init__(
        self,
        tmp: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        argv: list[str] | None = None,
    ) -> None:
        self.capsys = capsys
        monkeypatch.setattr(
            entry,
            "build_real",
            functools.partial(entry.build_real, host_availability=lambda: {}),
        )
        self.ledger = tmp / "ledger.md"
        self.ledger.write_text("# fixture ledger\n", encoding="utf-8")
        cfg = settings(
            start_mode="observe", receipt_dir=str(tmp / "receipts")
        ).model_dump(mode="json")
        if argv is not None:
            cfg["engine_argv"] = argv
        overlay = tmp / "overlay.yaml"
        overlay.write_text(json.dumps({"remote_lane_start": cfg}), encoding="utf-8")
        pool = tmp / "pool.json"
        pool.write_text(snapshot(name=HOST).model_dump_json(), encoding="utf-8")
        self.brief = tmp / "brief.md"
        self.brief.write_bytes(BRIEF.encode("utf-8"))
        self.run = run_identity()
        self.flags: dict[str, str | None] = {
            "--overlay": str(overlay),
            "--ledger": str(self.ledger),
            "--pool-snapshot": str(pool),
            "--lane": LANE,
            "--ticket": TICKET,
            "--model": "sonnet",
            "--brief": str(self.brief),
            "--run-id": run_id(self.run),
            "--attempt": "1",
            "--repo": REPO,
            "--owner": OWNER,
            "--sha": SHA,
        }
        value = assignment(self.run)
        value["lease_ends_at"] = FAR
        self.value: dict[str, Any] = value

    def __call__(
        self, *given: str, raw: list[str] | None = None, **flags: str | None
    ) -> tuple[int, str]:
        values = self.flags | {f"--{k.replace('_', '-')}": v for k, v in flags.items()}
        words = [
            word for name, v in values.items() if v is not None for word in (name, v)
        ]
        for text in given or ([json.dumps(self.value)] if raw is None else []):
            words += ["--assignment", text]
        words += raw or []
        try:
            code = entry.main(words)
        except SystemExit as done:
            code = int(done.code or 0)
        out = self.capsys.readouterr()
        return code, out.out + out.err

    def refused(self, field: str, *given: str, **kwargs: Any) -> None:
        code, text = self(*given, **kwargs)
        assert code != 0, text
        lines = [line for line in text.splitlines() if REFUSED_WORDS in line]
        assert len(lines) == 1, text
        assert f"field={field}" in lines[0], text
        assert "Traceback" not in text
        assert "REMOTE-LANE-OBSERVED" not in text
        assert self.ledger.read_text(encoding="utf-8") == "# fixture ledger\n"


@pytest.fixture
def line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Line:
    return Line(tmp_path, monkeypatch, capsys)


def test_a_right_assignment_is_observed_with_its_identity_cell(line: Line) -> None:
    code, text = line()
    assert code == 0, text
    assert f"assignment={identity_digest(line.run)}" in text


@pytest.mark.parametrize(
    "text",
    [
        "null",
        "",
        "[]",
        "3",
        '"x"',
        "{",
        '{"run": null}',
        '{"extra": 1}',
        '{"run": {}, "run": {}}',
    ],
)
def test_a_malformed_argument_names_the_assignment(line: Line, text: str) -> None:
    line.refused("assignment", text)
    line.refused("assignment", text, run_id="rlane-plain-1")


@pytest.mark.parametrize("part", ["send_number", "attempt", "revision", "lease_number"])
@pytest.mark.parametrize("wrong", [True, "1", 1.0])
def test_another_json_type_names_the_assignment(
    line: Line, part: str, wrong: Any
) -> None:
    value = json.loads(json.dumps(line.value))
    value["run"][part] = wrong
    line.refused("assignment", json.dumps(value))


def test_an_unknown_key_names_the_assignment(line: Line) -> None:
    value = json.loads(json.dumps(line.value))
    value["run"]["facts"]["note"] = "x"
    line.refused("assignment", json.dumps(value))


def test_the_argument_twice_names_the_assignment(line: Line) -> None:
    good = json.dumps(line.value)
    other = json.dumps(line.value | {"lease_ends_at": "2998-01-01T00:00:00+00:00"})
    for pair in (("null", good), (good, other), (other, good), (good, good)):
        line.refused("assignment", *pair)


def test_the_argument_without_a_value_is_the_parsers_refusal(line: Line) -> None:
    code, text = line(raw=["--assignment"])
    assert code != 0
    assert "Traceback" not in text
    assert "REMOTE-LANE-OBSERVED" not in text


@pytest.mark.parametrize(
    ("flag", "field"),
    [
        ("ticket", "ticket"),
        ("sha", "commit"),
        ("repo", "repository"),
        ("owner", "repository"),
        ("attempt", "attempt"),
        ("brief", "brief_digest"),
    ],
)
def test_a_flag_left_out_is_named(line: Line, flag: str, field: str) -> None:
    line.refused(field, **{flag: None})


def test_of_several_flags_left_out_the_first_in_order_is_named(line: Line) -> None:
    line.refused("commit", sha=None, ticket=None, attempt=None)


def test_a_missing_part_of_the_assignment_is_named_before_the_brief_is_read(
    line: Line,
) -> None:
    value = json.loads(json.dumps(line.value))
    value["run"]["facts"]["host"] = None
    line.refused("host", json.dumps(value), brief="/nonexistent/brief.md")
    del value["run"]["attempt"]
    value["run"]["facts"]["host"] = HOST
    line.refused("attempt", json.dumps(value), brief="/nonexistent/brief.md")


def test_an_unreadable_brief_names_the_brief_digest(line: Line) -> None:
    line.refused("brief_digest", brief="/nonexistent/brief.md", attempt="x", sha=None)
    line.refused("brief_digest", brief="/nonexistent/brief.md")


@pytest.mark.parametrize(
    ("brief", "flags", "field"),
    [
        (BRIEF.replace("arm=rsd", "x=1"), {"attempt": None}, "arm"),
        (BRIEF.replace("proves: AC2", ""), {"attempt": "x"}, "criteria"),
        (BRIEF, {"attempt": "x"}, "attempt"),
        (BRIEF, {"attempt": "x", "repo": None}, "repository"),
    ],
)
def test_the_briefs_facts_are_judged_before_the_attempt(
    line: Line, brief: str, flags: dict[str, str | None], field: str
) -> None:
    line.brief.write_bytes(brief.encode("utf-8"))
    value = json.loads(json.dumps(line.value))
    value["run"]["facts"] = facts(brief) | {"arm": "rsd", "criteria": ["AC2"]}
    line.refused(field, json.dumps(value), **flags)


def test_newlines_are_not_translated(line: Line) -> None:
    line.brief.write_bytes(BRIEF.replace("\n", "\r\n").encode("utf-8"))
    line.refused("brief_digest")


@pytest.mark.parametrize(
    "argv",
    [
        ["claude", "{brief.missing}"],
        ["claude", "{brief}", "{brief.missing}"],
        ["claude", "{brief:.8}"],
    ],
)
def test_a_template_without_one_whole_place_is_one_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    Line(tmp_path, monkeypatch, capsys, argv).refused("brief_digest")


@pytest.mark.parametrize("chosen", ["asn-x", "ASN-x"])
def test_an_unassigned_start_with_the_reserved_run_id_is_refused(
    line: Line, chosen: str
) -> None:
    code, text = line(raw=["--placement", "lab"], run_id=chosen)
    assert code != 0, text
    assert "REMOTE-LANE-OBSERVED" not in text
