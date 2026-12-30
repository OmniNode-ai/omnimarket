# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A draft whose lane asked for a second reader gets one stored reading line from the plan step (OMN-27838)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    END_MARK,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_second_reader_lines import (
    second_reader_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    HeadDelivers,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_placement_check import (
    ModelPlacementLineNote,
    ModelPlacementLook,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderDraft,
    ModelSecondReaderLimits,
    ModelSecondReaderRequest,
    ModelSecondReaderRow,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_fill_lane_plan import (
    declares_test_run,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

PR = "omnimarket#7"
LANE_STEM = "reading2-omnimarket-7-"
ASK = "wants a second reader from another lane"
REMOTE = "actor=script:onex-remote-lane | host=h1 | run=r1"

_READER = """
import json, sys
rows = json.load(open(sys.argv[1]))
query = json.loads(sys.stdin.read())
with open(sys.argv[1] + ".queries", "a") as log:
    log.write(query.get("term", "") + "\\n")
if len(sys.argv) > 2 and query.get("term", "") == sys.argv[2]:
    sys.exit(1)
kept = [
    r for r in rows
    if r["row_type"] in query["kinds"] and query.get("term", "") in r["raw_row"]
]
print(json.dumps({"status": "ok", "truncated": False, "rows": kept}))
"""


_REAL_LIMITS = fill.read_second_reader_limits


@pytest.fixture(autouse=True)
def _stored_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings store holds the read's limits; a test of the store itself puts the real read back."""
    monkeypatch.setattr(
        fill,
        "read_second_reader_limits",
        lambda *_args, **_kwargs: ModelSecondReaderLimits(
            lookback_seconds=172800, max_lines_per_pass=4
        ),
    )


def _git(clone: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(clone),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _binding(accepted_by: str | None) -> dict[str, str]:
    record = {"label": "AC1", "criterion_hash": "a" * 64, "proposed_by": "lane=q-built"}
    if accepted_by:
        record |= {"accepted_by": accepted_by, "accepted_at": "2026-01-01T00:00:00Z"}
    return record


class _Draft:
    """A registry root with one clone, one open draft at a head, and a ledger."""

    def __init__(self, root: Path, contract: dict[str, Any] | None = None) -> None:
        self.root = root
        clone = root / "omnimarket"
        clone.mkdir()
        _git(clone, "init", "-q", "-b", "dev")
        _git(clone, "commit", "-q", "--allow-empty", "-m", "base")
        _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
        document = contract or {
            "delivers": ["AC1"],
            "dod_evidence": [{"id": "d", "ac_bindings": [_binding(None)]}],
        }
        (clone / "contracts").mkdir()
        (clone / "contracts" / "OMN-1.yaml").write_text(yaml.safe_dump(document))
        _git(clone, "add", "-A")
        _git(clone, "commit", "-q", "-m", "change")
        self.head = _git(clone, "rev-parse", "HEAD")
        self.facts = {
            "state": "OPEN",
            "draft": True,
            "head_sha": self.head,
            "base": "dev",
            "title": "feat(OMN-1): change",
        }
        self.rows: list[dict[str, str]] = [self.ask()]
        self.store = InMemoryFloorStateStore()
        # Other changes the watcher holds, beside this draft.
        self.others: dict[str, dict[str, Any]] = {}

    def row(
        self, kind: str, lane: str, cells: str, text: str = "", hours: int = 1
    ) -> dict[str, str]:
        stamp = f"{datetime.now(UTC) - timedelta(hours=hours):%Y-%m-%dT%H:%M:%SZ}"
        return {
            "row_type": kind,
            "row_lane": lane,
            "raw_row": f"{stamp} | {kind} | lane={lane} | {cells} | {text}",
        }

    def ask(
        self, kind: str = "MSG", lane: str = "q-built", text: str = ""
    ) -> dict[str, str]:
        said = text or f"OmniNode-ai/{PR} (draft) head {self.head} {ASK}."
        return self.row(kind, lane, "ticket=OMN-1", said)

    def plan(self, **env: str) -> list[str]:
        """Run the real queue-plan verb; answer the stored reading lines' names."""
        watcher = self.root / ".claude_scratch" / "pr-watcher" / "state.json"
        watcher.parent.mkdir(parents=True, exist_ok=True)
        watcher.write_text(
            json.dumps(
                {
                    "prs": {
                        key: {"facts": facts}
                        for key, facts in {PR: self.facts, **self.others}.items()
                    },
                    "last_tick": "now",
                }
            )
        )
        ledger = self.root / "rows.json"
        ledger.write_text(json.dumps(self.rows))
        reader = self.root / "reader.py"
        reader.write_text(_READER)
        cfg = fill.load_queue_config(str(self.root))["lane_rows"]
        settings = self.root / "settings.json"
        settings.write_text(
            lane_queue.ModelLaneQueueSettings(
                max_running_lanes=6,
                runner="/runner.py",
                place_flags=("--parent", "p"),
                secret_folder="/folder",
                secret_names=(),
            ).model_dump_json()
        )
        root = ["--registry-root", str(self.root)]
        assert self._run(["queue-settings", "--file", str(settings), *root], {}) == 0
        environ = {
            cfg["command_env"]: f"{sys.executable} {reader} {ledger}",
            fill.ENV_STEP_KEY: "run-1/plan",
            **env,
        }
        assert self._run(["queue-plan", *root], environ) == 0
        return sorted(n for n in self.queue().rows() if n.startswith(LANE_STEM))

    def _run(self, argv: list[str], environ: dict[str, str]) -> int:
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="verb", required=True)
        for verb in fill.VERBS:
            fill.add_arguments(sub.add_parser(verb), verb)
        return fill.run_verb(parser.parse_args(argv), store=self.store, environ=environ)

    def queue(self) -> HandlerFloorFillWorkQueue:
        return HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
        )

    def cells(self, lane: str) -> list[str]:
        return (self.queue().document(lane) or "").split("\t")


def test_a_request_gets_one_stored_line_per_head(tmp_path: Path) -> None:
    draft = _Draft(tmp_path)
    name = f"{LANE_STEM}{draft.head[:8]}-v"
    assert draft.plan() == [name]
    cells = draft.cells(name)
    brief = cells[5].replace("\\n", "\n")
    assert (cells[1], cells[2], cells[4]) == ("OMN-1", "omnimarket", PR)
    for wanted in (
        f"continues-pr={PR}",
        "Lane kind: review-readiness",
        "Exclusion:",
        "proves: AC1",
        draft.head,
    ):
        assert wanted in brief
    # Below P0 while the lab is full.
    assert not draft.queue().is_p0(name)
    stored = draft.queue().document(name)
    draft.rows.append(draft.ask(lane="q-again"))
    assert draft.plan() == [name]
    assert draft.queue().document(name) == stored


@pytest.mark.parametrize(
    "shape",
    ["terminal_cells", "head_equals", "no_ticket_cell"],
)
def test_the_shapes_a_request_is_written_in(tmp_path: Path, shape: str) -> None:
    draft = _Draft(tmp_path)
    if shape == "terminal_cells":
        draft.rows = [
            draft.row(
                "TERMINAL",
                "q-built",
                f"ticket=OMN-1 | pr={PR} | head={draft.head}",
                f"Draft, {ASK}.",
            )
        ]
    elif shape == "head_equals":
        draft.rows = [draft.ask(text=f"{PR} head={draft.head[:12]} {ASK}")]
    else:
        draft.rows = [
            draft.row("MSG", "q-built", "to=x", f"{PR} (draft) head {draft.head} {ASK}")
        ]
    assert draft.plan() == [f"{LANE_STEM}{draft.head[:8]}-v"]


@pytest.mark.parametrize(
    "case",
    ["quoted_words", "no_request", "ready", "merged", "head_moved", "no_head"],
)
def test_no_line_when_nothing_waits(tmp_path: Path, case: str) -> None:
    draft = _Draft(tmp_path)
    if case == "quoted_words":
        draft.rows = [
            draft.ask(text=f"{PR} head {draft.head}: no program turns '{ASK}' on")
        ]
    elif case == "no_request":
        draft.rows = [draft.ask(text=f"{PR} head {draft.head} is green")]
    elif case == "ready":
        draft.facts["draft"] = False
    elif case == "merged":
        draft.facts["state"] = "MERGED"
    elif case == "head_moved":
        draft.rows = [draft.ask(text=f"{PR} head {'0' * 40} {ASK}")]
    else:
        draft.rows = [draft.ask(text=f"{PR} {ASK}")]
    assert draft.plan() == []


def test_the_newest_request_of_a_change_decides_the_head(tmp_path: Path) -> None:
    draft = _Draft(tmp_path)
    draft.rows = [
        draft.row("MSG", "q-built", "ticket=OMN-1", f"{PR} head {draft.head} {ASK}", 5),
        draft.row("MSG", "q-built", "ticket=OMN-1", f"{PR} head {'0' * 40} {ASK}", 1),
    ]
    assert draft.plan() == []


@pytest.mark.parametrize("holder", ["asker", "claim", "queued_line"])
def test_no_line_while_a_lane_holds_the_change_then_one(
    tmp_path: Path, holder: str
) -> None:
    draft = _Draft(tmp_path)
    if holder == "asker":
        draft.rows.append(draft.row("CLAIM", "q-built", REMOTE, "building", 2))
    elif holder == "claim":
        draft.rows.append(draft.row("CLAIM", "reader-1", f"pr={PR}", "reading", 2))
    else:
        draft.queue().enqueue_documents(
            {
                "q-held": f"q-held\tOMN-9\tomnimarket\tlab\t{PR}\tkind: analysis\\nRead at: 2026-01-01T00:00:00Z\tsonnet"
            }
        )
    assert draft.plan() == []
    if holder == "queued_line":
        # The pass above leased the held line; its end is what lets the reading line be loaded.
        assert draft.queue().complete("q-held", "run-1")
    else:
        ended = "q-built" if holder == "asker" else "reader-1"
        draft.rows.append(draft.row("TERMINAL", ended, "outcome=done", "", 0))
    assert draft.plan() == [f"{LANE_STEM}{draft.head[:8]}-v"]


@pytest.mark.parametrize("where", ["ac_bindings", "provenance", "both"])
def test_no_line_when_the_head_carries_the_acceptance(
    tmp_path: Path, where: str
) -> None:
    record = _binding("lane=q-read")
    contract: dict[str, Any] = {"delivers": ["AC1"]}
    if where == "ac_bindings":
        contract["dod_evidence"] = [{"id": "d", "ac_bindings": [record]}]
    else:
        contract["context"] = {"ac_binding_provenance": {"d": [record]}}
        if where == "both":
            contract["dod_evidence"] = [{"id": "d", "ac_bindings": [_binding(None)]}]
    assert _Draft(tmp_path, contract).plan() == []


def test_a_self_acceptance_is_not_the_acceptance(tmp_path: Path) -> None:
    contract = {
        "delivers": ["AC1"],
        "dod_evidence": [{"id": "d", "ac_bindings": [_binding("lane=q-built")]}],
    }
    assert len(_Draft(tmp_path, contract).plan()) == 1


def test_a_head_with_no_delivers_list_is_named_and_loads_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _Draft(tmp_path, {"dod_evidence": []}).plan() == []
    assert "SECOND-READER-UNREAD" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("lookback_seconds", "max_lines_per_pass", "loaded"),
    [(172800, 4, 1), (172800, 0, 0), (60, 4, 0)],
)
def test_the_stored_limits_bound_the_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lookback_seconds: int,
    max_lines_per_pass: int,
    loaded: int,
) -> None:
    limits = ModelSecondReaderLimits(
        lookback_seconds=lookback_seconds, max_lines_per_pass=max_lines_per_pass
    )
    monkeypatch.setattr(fill, "read_second_reader_limits", lambda *_a, **_k: limits)
    since: list[datetime] = []
    real = fill._status_rows

    def rows(
        config: Any, argv: Any, start: datetime, until: datetime, *rest: Any
    ) -> list[dict[str, Any]]:
        if rest and rest[-1] == "second reader":
            since.append(start)
            # The stand-in ledger ignores the window, so it is applied here.
            return [
                row
                for row in real(config, argv, start, until, *rest)
                if row["raw_row"].partition(" | ")[0] >= f"{start:%Y-%m-%dT%H:%M:%SZ}"
            ]
        return real(config, argv, start, until, *rest)

    monkeypatch.setattr(fill, "_status_rows", rows)
    assert len(_Draft(tmp_path).plan()) == loaded
    assert len(since) == 1
    age = datetime.now(UTC) - since[0]
    assert abs(age.total_seconds() - lookback_seconds) < 120


def test_no_stored_record_loads_nothing_and_names_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unheld(overlay_id: str, environ: Any, store: Any = None) -> Any:
        return _REAL_LIMITS(overlay_id, {}, store=store)

    monkeypatch.setattr(fill, "read_second_reader_limits", unheld)
    assert _Draft(tmp_path).plan() == []
    said = capsys.readouterr().err
    assert "SECOND-READER-UNREAD pass failed" in said
    assert "second_reader_limits" in said


def _set_record(value: dict[str, int]) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": "second_reader_limits",
            "key": "document",
            "value": value,
            "actor": ACTOR,
        }
    )


async def test_the_set_verb_creates_the_record_from_both_keys() -> None:
    handler, bus, _ = build({})
    value = {"lookback_seconds": 172800, "max_lines_per_pass": 4}
    await handler.handle(_set_record(value))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    assert [
        row["document"]
        for row in stored
        if row.get("overlay_id") == "second_reader_limits" and "document" in row
    ] == [value]


@pytest.mark.parametrize(
    "value",
    [
        {"lookback_seconds": 172800},
        {"lookback_seconds": 0, "max_lines_per_pass": 4},
        {"lookback_seconds": 172800, "max_lines_per_pass": -1},
    ],
)
async def test_the_set_verb_refuses_a_record_the_read_cannot_use(
    value: dict[str, int],
) -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_set_record(value))
    assert not bus.published


def test_a_head_whose_line_ended_is_not_answered_again(tmp_path: Path) -> None:
    draft = _Draft(tmp_path)
    name = f"{LANE_STEM}{draft.head[:8]}-v"
    assert draft.plan() == [name]
    # The pass leased its own line; ended, it no longer holds the change, and only the settled head keeps it from a reload.
    assert draft.queue().complete(name, "run-1")
    draft.queue().put_document(name, "kept")
    draft.plan()
    assert draft.queue().document(name) == "kept"


def test_a_contract_that_cannot_be_read_is_named_and_loads_nothing() -> None:
    head = "a" * 40
    result = second_reader_lines(
        ModelSecondReaderRequest(
            rows=(
                ModelSecondReaderRow(
                    row_lane="q-built",
                    raw_row=f"2026-01-01T00:00:00Z | MSG | ticket=OMN-1 | {PR} head {head} {ASK}",
                ),
            ),
            drafts={
                PR: ModelSecondReaderDraft(state="OPEN", draft=True, head_sha=head)
            },
            read_at=datetime(2026, 1, 1, tzinfo=UTC),
            max_lines=1,
            phrase="wants a second reader",
            line_host="lab",
        ),
        lambda _pr, _ticket: HeadDelivers(("AC1",)),
        lambda _pr, _ticket, _head: None,
    )
    assert result.lines == ()
    assert result.unread == (f"{PR}: the contract at head {head} is not readable",)


@pytest.mark.parametrize("state", ["ready", "merged"])
def test_another_open_draft_does_not_make_a_settled_change_wait(
    tmp_path: Path, state: str
) -> None:
    draft = _Draft(tmp_path)
    draft.others["omnimarket#8"] = dict(draft.facts)
    if state == "ready":
        draft.facts["draft"] = False
    else:
        draft.facts["state"] = "MERGED"
    assert draft.plan() == []


def test_no_open_draft_reads_no_request_rows(tmp_path: Path) -> None:
    draft = _Draft(tmp_path)
    draft.facts["draft"] = False
    assert draft.plan() == []
    asked_terms = (tmp_path / "rows.json.queries").read_text().splitlines()
    assert "second reader" not in asked_terms


def test_the_owner_prefix_names_the_same_change(tmp_path: Path) -> None:
    draft = _Draft(tmp_path)
    draft.rows = [
        draft.row(
            "MSG",
            "q-built",
            f"ticket=OMN-1 | pr=OmniNode-ai/{PR} | head={draft.head}",
            ASK,
        ),
        draft.row("CLAIM", "reader-1", f"pr=OmniNode-ai/{PR}", "reading", 2),
    ]
    assert draft.plan() == []
    draft.rows.append(draft.row("TERMINAL", "reader-1", "outcome=done", "", 0))
    assert draft.plan() == [f"{LANE_STEM}{draft.head[:8]}-v"]


def test_a_claim_written_after_the_lane_ended_holds_again(tmp_path: Path) -> None:
    draft = _Draft(tmp_path)
    draft.rows += [
        draft.row("TERMINAL", "reader-1", "outcome=done", "", 3),
        draft.row("CLAIM", "reader-1", f"pr={PR}", "reading again", 2),
    ]
    assert draft.plan() == []


def test_a_request_with_no_ticket_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = _Draft(tmp_path)
    draft.facts["title"] = "change"
    draft.rows = [draft.row("MSG", "q-built", "to=x", f"{PR} head {draft.head} {ASK}")]
    assert draft.plan() == []
    assert "no ticket in its title or its request" in capsys.readouterr().err


def test_an_acceptance_of_one_delivered_label_of_two_still_waits(
    tmp_path: Path,
) -> None:
    contract = {
        "delivers": ["AC1", "AC2"],
        "dod_evidence": [{"id": "d", "ac_bindings": [_binding("lane=q-read")]}],
    }
    assert len(_Draft(tmp_path, contract).plan()) == 1


def test_a_failed_request_read_is_named_and_the_plan_still_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = _Draft(tmp_path)
    key = fill.load_queue_config(str(tmp_path))["lane_rows"]["command_env"]
    failing = (
        f"{sys.executable} {tmp_path / 'reader.py'} {tmp_path / 'rows.json'} "
        "'second reader'"
    )
    assert draft.plan(**{key: failing}) == []
    assert "SECOND-READER-UNREAD pass failed" in capsys.readouterr().err


def test_the_named_watcher_file_is_the_one_read(tmp_path: Path) -> None:
    draft = _Draft(tmp_path)
    named = tmp_path / "named-state.json"
    named.write_text(
        json.dumps({"prs": {PR: {"facts": draft.facts}}, "last_tick": "now"})
    )
    draft.facts = {**draft.facts, "draft": False}
    assert draft.plan(**{fill.WATCHER_STATE_ENV: str(named)}) == [
        f"{LANE_STEM}{str(draft.head)[:8]}-v"
    ]


def test_the_built_line_names_the_criteria_it_reads() -> None:
    head = "a" * 40
    result = second_reader_lines(
        ModelSecondReaderRequest(
            rows=(
                ModelSecondReaderRow(
                    row_lane="q-built",
                    raw_row=f"2026-01-01T00:00:00Z | MSG | ticket=OMN-1 | {PR} head {head} {ASK}",
                ),
            ),
            drafts={
                PR: ModelSecondReaderDraft(state="OPEN", draft=True, head_sha=head)
            },
            read_at=datetime(2026, 1, 1, tzinfo=UTC),
            max_lines=1,
            phrase="wants a second reader",
            line_host="lab",
        ),
        lambda _pr, _ticket: HeadDelivers(("AC1", "AC2")),
        lambda _pr, _ticket, _head: False,
    )
    assert "proves: AC1, AC2" in result.lines[0].raw
    # A reader runs the bound checks, so its line waits for a test place (OMN-28167).
    assert declares_test_run(result.lines[0].raw, END_MARK)


def test_intake_placement_parity_a_second_reader_line_stored_unknown_is_settled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = _Draft(tmp_path)
    asked: list[str] = []

    def unread(*args: Any) -> Any:
        asked.extend(args[4])
        notes = tuple(
            ModelPlacementLineNote(lane=lane, reason="placement-unknown")
            for lane in args[4]
        )
        look = ModelPlacementLook(looked=len(notes), unknown=notes)
        return dict(args[4]), [], look

    monkeypatch.setattr(fill, "_placement_check", unread)
    assert draft.plan() == [f"{LANE_STEM}{draft.head[:8]}-v"]
    draft.plan()
    assert asked == [f"{LANE_STEM}{draft.head[:8]}-v"], "a settled head is not reloaded"
