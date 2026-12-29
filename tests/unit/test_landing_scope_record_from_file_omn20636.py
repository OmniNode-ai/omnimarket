# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing_scope record is a generated copy of the landing controller's scope file (OMN-20636).

The command reads the file and writes the record; the hand-off applies the controller's repository rule.
The repository names below are synthetic.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.pr_handoff import (
    EnumPrHandoffErrorCode,
    ModelPrHandoffDecision,
    ModelPrHandoffDecisionRequest,
    ModelPrHandoffLandingScopeOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect import (
    runtime_overlay_setting_set as runtime,
)
from omnimarket.nodes.node_pr_handoff_decision_compute.handlers.handler_pr_handoff_decision import (
    HandlerPrHandoffDecision,
)
from omnimarket.nodes.node_pr_handoff_orchestrator.landing_scope import (
    LANDING_SCOPE_OVERLAY,
    read_landing_scope,
)
from tests.chains.pr_handoff import _builders as b
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

SCOPE_FILE: dict[str, Any] = {
    "out_of_scope": {"parked-repo": "a ruling", "admitted-repo": "another ruling"},
    "goal_admitted": {"admitted-repo": "a third ruling"},
    "goal_admitted_bot_branches": {"admitted-repo": "automation/bump"},
    "note": "not part of the record",
}
RECORD_KEYS = ("out_of_scope", "goal_admitted", "goal_admitted_bot_branches")
WRITE_TOPIC = "onex.cmd.omnimarket.overlay-store-write-requested.v1"


def _source(tmp_path: Path, content: str | None = None) -> Path:
    path = tmp_path / "sweep_scope.json"
    path.write_text(
        json.dumps(SCOPE_FILE, indent=2) if content is None else content,
        encoding="utf-8",
    )
    return path


def _run_command(
    monkeypatch: pytest.MonkeyPatch, *value_args: str
) -> tuple[int, list[dict[str, Any]]]:
    """The set command over a loopback store: its exit code and the records it published."""
    handler, bus, _ = build({})

    async def run(request: Any, *_: Any) -> Any:
        return await handler.handle(request)

    monkeypatch.setattr(
        runtime, "load_structured_overlay", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(runtime, "_run", run)
    code = runtime.main(
        [
            "--overlay",
            LANDING_SCOPE_OVERLAY,
            "--key",
            "document",
            "--actor",
            ACTOR,
            *value_args,
        ]
    )
    writes = [
        json.loads(value)
        for topic, _key, value in bus.published
        if topic == WRITE_TOPIC
    ]
    return code, writes


def test_the_command_writes_the_record_from_the_file_with_its_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path)
    code, published = _run_command(monkeypatch, "--value-from-source", str(source))
    assert code == 0
    [record] = published
    assert record["document"] == {
        **{key: SCOPE_FILE[key] for key in RECORD_KEYS},
        "scope_file_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
    }
    ModelPrHandoffLandingScopeOverlay.model_validate(record["document"])


@pytest.mark.parametrize(
    "content",
    [
        None,
        "{not json",
        "[]",
        json.dumps({k: SCOPE_FILE[k] for k in RECORD_KEYS[:2]}),
        json.dumps({**SCOPE_FILE, "out_of_scope": ["parked-repo"]}),
        json.dumps({**SCOPE_FILE, "out_of_scope": {"parked-repo": " "}}),
        json.dumps({**SCOPE_FILE, "goal_admitted": {" ": "a ruling"}}),
    ],
    ids=[
        "absent",
        "not-json",
        "not-a-mapping",
        "missing-key",
        "list-not-map",
        "blank-ruling",
        "blank-repository",
    ],
)
def test_a_bad_source_file_publishes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:
    source = tmp_path / "absent.json" if content is None else _source(tmp_path, content)
    code, published = _run_command(monkeypatch, "--value-from-source", str(source))
    assert code != 0
    assert published == []


def test_a_typed_record_is_refused_and_nothing_is_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = json.dumps(
        {
            **{key: SCOPE_FILE[key] for key in RECORD_KEYS},
            "scope_file_sha256": "0" * 64,
        }
    )
    for args in (("--value-json", typed), ("--value-file", str(_source(tmp_path)))):
        code, published = _run_command(monkeypatch, *args)
        assert code != 0
        assert published == []


def _record(**changes: Any) -> dict[str, Any]:
    record: dict[str, Any] = {key: SCOPE_FILE[key] for key in RECORD_KEYS}
    record["scope_file_sha256"] = "a" * 64
    record.update(changes)
    return {k: v for k, v in record.items() if v is not None}


def _environ(root: Path, text: str | None) -> dict[str, str]:
    directory = root / LANDING_SCOPE_OVERLAY
    directory.mkdir(parents=True)
    if text is not None:
        (directory / "overlay.yaml").write_text(text, encoding="utf-8")
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(root)}


def _decide(environ: dict[str, str], repo: str) -> ModelPrHandoffDecision:
    reading = read_landing_scope(environ)
    return HandlerPrHandoffDecision().handle(
        ModelPrHandoffDecisionRequest(
            request=b.request(b.new_cid(), repo=repo, claim_prs=()),
            landing_scope=reading.scope,
            landing_scope_problem=reading.problem,
            now=b.at(60),
        )
    )


@pytest.mark.parametrize(
    "text",
    [
        None,
        "out_of_scope: [unterminated",
        yaml.safe_dump({"repos": ["parked-repo"]}),
        yaml.safe_dump(_record(out_of_scope=None)),
        yaml.safe_dump(_record(goal_admitted=None)),
        yaml.safe_dump(_record(goal_admitted_bot_branches=None)),
        yaml.safe_dump(_record(scope_file_sha256=None)),
        yaml.safe_dump(_record(scope_file_sha256="not-a-hash")),
    ],
    ids=[
        "absent",
        "unreadable",
        "old-shape",
        "no-out-of-scope",
        "no-goal-admitted",
        "no-bot-branches",
        "no-hash",
        "bad-hash",
    ],
)
def test_a_missing_unreadable_or_malformed_record_refuses_scope_unread(
    tmp_path: Path, text: str | None
) -> None:
    decision = _decide(_environ(tmp_path, text), "unlisted-repo")
    assert decision.error_code is EnumPrHandoffErrorCode.SCOPE_UNREAD


@pytest.mark.parametrize(
    ("repo", "refused"),
    [("parked-repo", True), ("admitted-repo", False), ("unlisted-repo", False)],
)
def test_only_an_excluded_repository_the_goal_does_not_admit_is_refused(
    tmp_path: Path, repo: str, refused: bool
) -> None:
    decision = _decide(_environ(tmp_path, yaml.safe_dump(_record())), repo)
    out = EnumPrHandoffErrorCode.REPO_OUT_OF_LANDING_SCOPE
    assert (decision.error_code is out) is refused
    assert decision.error_code is not EnumPrHandoffErrorCode.SCOPE_UNREAD


def test_the_hand_off_follows_a_changed_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = {**SCOPE_FILE, "goal_admitted": {}}
    source = _source(tmp_path, json.dumps(changed))
    _, [record] = _run_command(monkeypatch, "--value-from-source", str(source))
    environ = _environ(tmp_path / "root", yaml.safe_dump(record["document"]))
    decision = _decide(environ, "admitted-repo")
    assert decision.error_code is EnumPrHandoffErrorCode.REPO_OUT_OF_LANDING_SCOPE
