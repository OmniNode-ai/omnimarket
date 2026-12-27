# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A round lists only what two readings and a quote check support (OMN-28236)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.inference.adapter_inference_bridge import AdapterInferenceBridge
from omnimarket.nodes.node_code_finding_round_effect.container.container_code_finding_round import (
    LocalCodeFindingRoundPorts,
    declared_topics,
    handler_for,
)
from omnimarket.nodes.node_code_finding_round_effect.handlers.handler_code_finding_round import (
    in_quiet_window,
    load_state,
)
from omnimarket.nodes.node_code_finding_round_effect.handlers.judging import (
    last_object,
)
from omnimarket.nodes.node_code_finding_round_effect.models.model_code_finding_round import (
    ModelCodeFindingRoundRequested,
    ModelFindingAnswer,
    ModelFindingModel,
    ModelRoundSettings,
)
from omnimarket.nodes.node_code_finding_round_effect.runtime_code_finding_round import (
    main,
    render_units,
)

pytestmark = pytest.mark.unit

_HANDLER = "src/demo/nodes/node_x/handlers/h.py"
_SOURCE = 'import httpx\n\nTOPIC = "onex.evt.demo.thing-done.v1"\n'
_CONTRACT = "name: node_x\npublish_topics: [onex.evt.demo.thing-finished.v1]\n"


class Ports(LocalCodeFindingRoundPorts):
    """The real commands, with the lab's clock and a recorded bus."""

    def __init__(self, lab: Lab, settings: ModelRoundSettings) -> None:
        super().__init__(settings)
        self._lab = lab

    async def ask(
        self, model: ModelFindingModel, system: str, prompt: str
    ) -> ModelFindingAnswer:
        return self._lab.reply(model.model_id, prompt)

    def now(self) -> datetime:
        return self._lab.now

    async def publish(
        self, events: Sequence[tuple[str, dict[str, object]]], lane: str
    ) -> None:
        if self._lab.bus_down:
            raise ConnectionError("bus down")
        self._lab.events.extend(events)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


class Lab:
    """A source repository, one fake sweep, scripted models and a recorded bus."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.source = tmp_path / "source"
        (self.source / _HANDLER).parent.mkdir(parents=True)
        (self.source / _HANDLER).write_text(_SOURCE)
        (self.source / "src/demo/nodes/node_x/contract.yaml").write_text(_CONTRACT)
        _git(self.source, "init", "--quiet", "-b", "dev")
        _git(self.source, "add", ".")
        _git(self.source, "commit", "--quiet", "-m", "one")
        self.sweep_output = tmp_path / "sweep.json"
        self.raise_claim(True)
        self.verdict: dict[str, Any] = {
            "finding": True,
            "sentence": "The handler sends a topic the contract does not declare.",
            "breaks": "The reader of the declared topic never gets it.",
            "severity": "will_break",
            "evidence": [
                {"path": f"demo/{_HANDLER}", "line": 2, "quote": "thing-done.v1"},
                {
                    "path": "demo/src/demo/nodes/node_x/contract.yaml",
                    "line": 2,
                    "quote": "thing-finished.v1",
                },
            ],
        }
        self.answer: dict[str, Any] = {"stands": True, "reason": "both lines differ"}
        self.prompts: list[str] = []
        self.events: list[tuple[str, dict[str, object]]] = []
        self.now = datetime(2026, 12, 23, 2, 0, tzinfo=UTC)
        self.model_down = False
        self.bus_down = False
        self.cut_after = 0

    def raise_claim(self, raised: bool) -> None:
        claim = {
            "handler_path": _HANDLER,
            "node_name": "node_x",
            "violation_type": "HARDCODED_TOPIC",
            "message": "Hardcoded topic string",
            "line": 3,
        }
        self.sweep_output.write_text(
            json.dumps({"violations": [claim] if raised else []})
        )

    def settings(self, **changes: Any) -> ModelRoundSettings:
        model = {
            "base_url": "http://model.lan:8000",
            "locality": "lab",
            "timeout_seconds": 5,
        }
        data: dict[str, Any] = {
            "agent": "seams",
            "brief": "Look for seams.",
            "code_root": str(self.tmp / "copy"),
            "state_dir": str(self.tmp / "state"),
            "python": sys.executable,
            "repos": [
                {
                    "name": "demo",
                    "visibility": "public",
                    "source": str(self.source),
                    "source_refspec": "+refs/heads/*:refs/remotes/origin/*",
                    "ref": "origin/dev",
                    "review": True,
                }
            ],
            "sweeps": [
                {
                    "id": "compliance",
                    "parser": "compliance",
                    "argv": [
                        "{python}",
                        "-c",
                        f"print(open({str(self.sweep_output)!r}).read())",
                    ],
                }
            ],
            "judge": {"model_id": "judge", **model},
            "second_reader": {"model_id": "reader", **model},
            "limits": {
                "max_runs_per_day": 5,
                "quiet_start_hour": 0,
                "quiet_end_hour": 6,
                "max_model_seconds": 600,
                "max_candidates": 5,
                "max_leads": 2,
                "max_consecutive_failures": 2,
                "max_model_errors": 3,
                "sweep_timeout_seconds": 60,
            },
            "bus_lane": "lane",
        }
        data.update(changes)
        return ModelRoundSettings.model_validate(data)

    def reply(self, model: str, prompt: str) -> ModelFindingAnswer:
        if self.model_down:
            return ModelFindingAnswer(error="ConnectError: down")
        if self.cut_after and len(self.prompts) >= self.cut_after:
            raise KeyboardInterrupt
        self.prompts.append(prompt)
        reply = self.verdict if model == "judge" else self.answer
        return ModelFindingAnswer(raw_output="thinking {not json} " + json.dumps(reply))

    def handler(self, **changes: Any) -> Any:
        settings = self.settings(**changes)
        return handler_for(Ports(self, settings))

    def round(self, **changes: Any) -> Any:
        handler = self.handler(**changes)
        return asyncio.run(
            handler.handle(ModelCodeFindingRoundRequested(correlation_id="c-1"))
        )

    def sent(self, name: str) -> list[dict[str, object]]:
        return [p for t, p in self.events if t == declared_topics()[name]]


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def test_two_model_readings_make_a_lead_never_a_list_entry(lab: Lab) -> None:
    first = lab.round()
    assert (first.status, first.added) == ("completed", 1)
    assert (first.open_total, first.leads_total) == (0, 1)
    page = (lab.tmp / "state/list.md").read_text()
    assert "0 on the list, 1 leads" in page
    assert page.index("# Leads (1)") < page.index("thing-finished.v1")
    assert first.published == "bus:lane"
    (entry,) = lab.sent("recorded")
    assert entry["path"] == f"demo/{_HANDLER}"
    assert entry["line"] == 3  # corrected to the line that holds the quote
    assert entry["commit"] == first.commit

    again = lab.round()
    assert (again.added, again.judged, again.leads_total) == (0, 0, 1)
    assert len(lab.sent("recorded")) == 1


def test_an_entry_closes_when_the_sweep_no_longer_finds_it(lab: Lab) -> None:
    lab.round()
    lab.raise_claim(False)
    result = lab.round()
    assert (result.closed, result.leads_total) == (1, 0)
    assert lab.sent("closed")[0]["status"] == "closed"


def test_a_failed_sweep_closes_nothing(lab: Lab) -> None:
    lab.round()
    lab.sweep_output.write_text("Traceback")
    result = lab.round()
    assert (result.status, result.closed, result.leads_total) == ("failed", 0, 1)
    assert result.sweeps_failed == ("compliance",)


@pytest.mark.parametrize(
    "quote", ["a line that is nowhere", "x"], ids=["invented", "trivial"]
)
def test_a_quote_that_is_not_at_the_place_is_refused(lab: Lab, quote: str) -> None:
    lab.verdict["evidence"][1]["quote"] = quote
    result = lab.round()
    assert (result.added, result.refused, result.refused_total) == (0, 1, 1)
    assert lab.sent("recorded") == []


def test_the_second_reader_refuses_and_the_claim_is_not_read_again(lab: Lab) -> None:
    lab.answer = {"stands": False, "reason": "an alias covers it"}
    assert (lab.round().refused, len(lab.prompts)) == (1, 2)
    assert (lab.round().judged, len(lab.prompts)) == (0, 2)


def test_a_private_repository_never_goes_to_a_cloud_model(lab: Lab) -> None:
    settings = lab.settings().model_dump()
    settings["repos"][0]["visibility"] = "private"
    settings["judge"].update(locality="cloud", base_url="https://api.example.com")
    result = lab.round(repos=settings["repos"], judge=settings["judge"])
    assert result.status == "refused"
    assert lab.prompts == []
    assert not (lab.tmp / "copy").exists()


def test_a_model_declared_lab_at_a_public_address_is_refused(lab: Lab) -> None:
    judge = {
        "model_id": "judge",
        "base_url": "https://api.example.com",
        "locality": "lab",
        "timeout_seconds": 5,
    }
    assert lab.round(judge=judge).status == "refused"


def test_quiet_hours_and_the_daily_count_hold(lab: Lab) -> None:
    lab.now = lab.now.replace(hour=14)
    assert lab.round().status == "skipped"
    lab.now = lab.now.replace(hour=2)
    limits = {**lab.settings().limits.model_dump(), "max_runs_per_day": 1}
    assert lab.round(limits=limits).status == "completed"
    assert lab.round(limits=limits).reason == "the day's runs are used"
    assert in_quiet_window(23, 22, 6)
    assert not in_quiet_window(12, 22, 6)


def test_repeated_failures_stop_the_agent_with_one_alarm(lab: Lab) -> None:
    lab.model_down = True
    statuses = [lab.round().status for _ in range(4)]
    assert statuses == ["failed", "failed", "halted", "halted"]
    assert len(lab.sent("round-halted")) == 1
    assert load_state(lab.tmp / "state").halted
    assert lab.sent("recorded") == []


def test_the_last_json_object_with_the_key_is_read() -> None:
    text = 'maybe {"finding": false} no, {"finding": true, "evidence": [{"a": 1}]} done'
    assert last_object(text, "finding") == {"finding": True, "evidence": [{"a": 1}]}
    assert last_object("nothing here", "finding") is None


def test_the_installed_units_run_this_node_without_new_privileges(
    tmp_path: Path,
) -> None:
    units = render_units(tmp_path)
    service = units["onex-code-findings.service"]
    assert "node_code_finding_round_effect.runtime_code_finding_round run" in service
    assert "NoNewPrivileges=yes" in service
    assert str(tmp_path) in service
    assert "OnCalendar=hourly" in units["onex-code-findings.timer"]


def test_both_readers_are_told_what_they_cannot_see(lab: Lab) -> None:
    lab.round()
    judge, reader = lab.prompts
    assert "Today is 2026-12-23." in judge  # or no dated exemption can lapse
    assert "parts of each file" in reader  # an absence is not proved by a part


def test_an_entry_a_hand_check_refutes_is_counted_and_never_read_again(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.round()
    path = lab.tmp / "state/state.json"
    (key,) = load_state(path.parent).findings
    assert main(["refute", str(path), key]) == 0
    result = lab.round()
    assert (result.judged, result.leads_total, result.refused_total) == (0, 0, 1)
    main(["page", str(path)])
    assert "0 on the list, 0 leads, 0 closed, 1 refused" in capsys.readouterr().out


def test_a_round_cut_off_keeps_the_count_of_what_it_refused(lab: Lab) -> None:
    claims = [
        {
            "handler_path": _HANDLER,
            "node_name": "node_x",
            "violation_type": kind,
            "message": kind,
            "line": line,
        }
        for kind, line in (("HARDCODED_TOPIC", 3), ("UNDECLARED_TRANSPORT", 1))
    ]
    lab.sweep_output.write_text(json.dumps({"violations": claims}))
    lab.answer = {"stands": False, "reason": "an alias covers it"}
    lab.cut_after = 2  # the first claim's two readings, then the process dies
    with pytest.raises(KeyboardInterrupt):
        lab.round()
    assert load_state(lab.tmp / "state").refused_total == 1


_DEAD = "src/demo/models.py"


def _reading(lab: Lab, *symbols: str) -> dict[str, Any]:
    """A stored graph reading of the source as it is now, served by a sweep that prints it."""
    (lab.source / _DEAD).write_text(
        "class ModelNeverRead:\n    pass\n\n\nclass ModelAlsoUnread:\n    pass\n"
    )
    _git(lab.source, "add", ".")
    _git(lab.source, "commit", "--quiet", "-m", "dead code")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=lab.source,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()
    reading = lab.tmp / "reading.json"
    reading.write_text(
        json.dumps(
            {
                "sha": head,
                "findings": [
                    {
                        "file_path": _DEAD,
                        "finding_type": "CODE_UNREACHED",
                        "symbol": symbol,
                        "detail": "nothing uses this class",
                    }
                    for symbol in symbols
                ],
            }
        )
    )
    return {
        "id": "graph",
        "parser": "dependency_health",
        "proves": True,
        "argv": ["cat", str(reading)],
        "include_types": ["CODE_UNREACHED"],
    }


def test_a_reading_lists_its_claim_whatever_the_model_says(lab: Lab) -> None:
    lab.verdict = {"finding": False}
    sweep = _reading(lab, "ModelNeverRead")
    result = lab.round(sweeps=[sweep])
    assert (result.added, result.open_total, result.leads_total) == (1, 1, 0)
    (entry,) = lab.sent("recorded")
    assert (entry["basis"], entry["line"]) == ("reading", 1)
    assert len(lab.prompts) == 1  # explained and ranked; no second reader
    assert "# List (1)" in (lab.tmp / "state/list.md").read_text()


def test_a_reading_is_listed_even_when_no_model_answers(lab: Lab) -> None:
    lab.model_down = True
    result = lab.round(sweeps=[_reading(lab, "ModelNeverRead")])
    assert result.open_total == 1
    assert lab.sent("recorded")[0]["severity"] == "untidy"


def test_an_entry_closes_once_its_name_gets_a_reader(lab: Lab) -> None:
    sweep = _reading(lab, "ModelNeverRead")
    lab.round(sweeps=[sweep])
    (lab.source / "src/demo/reader.py").write_text(
        "from demo.models import ModelNeverRead\n\nVALUE = ModelNeverRead()\n"
    )
    _git(lab.source, "add", ".")
    _git(lab.source, "commit", "--quiet", "-m", "read it")
    result = lab.round(sweeps=[sweep])
    assert (result.closed, result.open_total) == (1, 0)


def test_a_hand_checked_claim_is_listed_as_such_and_stays(lab: Lab) -> None:
    sweep = _reading(lab, "ModelNeverRead", "ModelAlsoUnread")
    sweep["include_types"] = ["HANDLER_WITHOUT_CONTRACT"]  # a round would skip both
    handler = lab.handler(sweeps=[sweep])
    added = asyncio.run(handler.admit("demo", "graph", ["ModelAlsoUnread"]))
    assert [(f.basis, f.line) for f in added] == [("hand", 5)]
    result = lab.round(sweeps=[sweep])
    assert (result.open_total, result.closed) == (1, 0)
    assert "checked by hand" in (lab.tmp / "state/list.md").read_text()
    with pytest.raises(ValueError, match="raises no claim"):
        asyncio.run(handler.admit("demo", "graph", ["ModelNowhere"]))


def test_a_stopped_agent_raises_the_lab_alarm_and_ends_it_on_recovery(lab: Lab) -> None:
    lab.model_down = True
    changes = {"alarm_lane": "lane"}
    lab.round(**changes)
    assert lab.sent("alarm") == []
    lab.round(**changes)
    (raised,) = lab.sent("alarm")
    assert (raised["outcome"], raised["alarms"][0]["subject"]) == ("ALARM", "seams")
    assert "the model did not answer" in raised["alarms"][0]["detail"]

    lab.model_down = False
    assert main_resume(lab) == 0
    assert lab.round(**changes).status == "completed"
    assert lab.sent("alarm")[-1]["outcome"] == "OK"
    lab.round(**changes)
    assert len(lab.sent("alarm")) == 2


def test_an_alarm_the_bus_refused_is_sent_again_next_hour(lab: Lab) -> None:
    lab.model_down = lab.bus_down = True
    changes = {"alarm_lane": "lane"}
    lab.round(**changes)
    assert "publish failed" in lab.round(**changes).published
    lab.bus_down = False
    again = lab.round(**changes)
    assert (again.status, again.published) == ("halted", "bus:lane")
    assert lab.sent("alarm")[0]["outcome"] == "ALARM"


def main_resume(lab: Lab) -> int:
    path = lab.tmp / "settings.yaml"
    path.write_text(json.dumps(lab.settings().model_dump(mode="json")))
    return main(["resume", "--settings", str(path)])


def test_the_model_call_goes_through_the_shared_bridge(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, str]] = []

    async def infer(self: object, **kwargs: Any) -> str:
        sent.append((kwargs["model_key"], kwargs["user_prompt"]))
        if kwargs["model_key"] == "reader":
            raise ValueError("no content")
        return "ok"

    monkeypatch.setattr(AdapterInferenceBridge, "infer", infer)
    settings = lab.settings()
    ports = LocalCodeFindingRoundPorts(settings)
    answer = asyncio.run(ports.ask(settings.judge, "system", "prompt"))
    assert (answer.raw_output, answer.error) == ("ok", "")
    failed = asyncio.run(ports.ask(settings.second_reader, "system", "prompt"))
    assert failed.error == "ValueError: no content"
    assert sent == [("judge", "prompt"), ("reader", "prompt")]
