# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A retired label is never probed again and only adding a login again brings it back (OMN-24226).

The operator declares that an account is gone for good. The pool, the revoke recheck compute and the rotation
tick are the real handlers over a temporary store with a fixed clock; the probe records every label it is
asked about. The control in each probing test is a plain revoked label, which is still re-tested.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from omnimarket.models.model_claude_pool_revoke_recheck import (
    ModelRevokeRecheckCommand,
)
from omnimarket.models.model_claude_pool_revoke_staleness import (
    ModelClearRevokeCommand,
)
from omnimarket.nodes.node_claude_token_pool_effect import runtime_claude_token_pool
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool_status_view import (
    HandlerClaudeTokenPoolStatusView,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_rotation_tick import (
    HandlerClaudeTokenRotation,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolEntry,
    ModelClaudeTokenPoolRequest,
    ModelClaudeTokenPoolResult,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool_status_view import (
    ModelPoolStatusViewRequest,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_rotation import (
    ModelClaudeTokenRotationRequest,
    ModelClaudeTokenRotationResult,
    ModelRotationMark,
    ModelRotationMarksRead,
    ModelRotationOverlay,
)
from tests.nodes.node_claude_token_pool_effect.test_revoke_recheck import (
    NOW,
    REVOKED_INSTANT,
    REVOKED_STAMP,
    FakeProbe,
    Rig,
    answer,
    fake_token,
    overlay,
)

pytestmark = pytest.mark.unit

RETIRED = "acct-a"
REVOKED = "onexbot"
#: Invented host names: the first holds the marks, the second copies them.
SOURCE = "host-a"
OTHER = "host-b"


class _NoMarks:
    def read(self) -> ModelRotationMarksRead:
        return ModelRotationMarksRead(state="read", at=NOW, marks=())


def _overlay() -> ModelRotationOverlay:
    """The recheck suite's overlay with invented host names."""
    body = overlay().model_dump()
    for row, name in zip(body["hosts"], (SOURCE, OTHER), strict=True):
        row["name"] = name
    body["marks_source"]["host"] = SOURCE
    return ModelRotationOverlay.model_validate(body)


def _rig(tmp: Path, host: str, probe: FakeProbe | None) -> Rig:
    """The recheck suite's rig, its tick rebuilt over the invented hosts."""
    rig = Rig(tmp, host, probe)
    rig.handler = HandlerClaudeTokenRotation(
        login_board=None,
        pool=rig.pool,
        token_file=rig.token_file,
        marks_source=_NoMarks(),
        overlay=_overlay(),
        host=host,
        events_path=rig.tmp / "state" / "events.jsonl",
        now=rig.clock,
        limit_probe=probe,
    )
    return rig


def _op(rig: Rig, operation: str, **kw: object) -> ModelClaudeTokenPoolResult:
    return rig.pool.handle(
        ModelClaudeTokenPoolRequest.model_validate({"operation": operation, **kw})
    )


def _entry(rig: Rig, label: str = RETIRED) -> ModelClaudeTokenPoolEntry:
    return next(e for e in _op(rig, "status").tokens if e.label == label)


def _tick(rig: Rig) -> ModelClaudeTokenRotationResult:
    return rig.handler.handle(ModelClaudeTokenRotationRequest(host=rig.host))


def _retired_rig(tmp: Path, host: str = SOURCE) -> tuple[Rig, FakeProbe]:
    """``acct-a`` revoked and then retired, ``onexbot`` only revoked; the probe would clear either."""
    probe = FakeProbe({RETIRED: answer("ok"), REVOKED: answer("ok")})
    rig = _rig(tmp, host, probe)
    rig.revoke(RETIRED, at=REVOKED_INSTANT)
    rig.revoke(REVOKED, at=REVOKED_INSTANT)
    _op(rig, "mark_retired", label=RETIRED)
    return rig, probe


@pytest.mark.parametrize("host", [SOURCE, OTHER])
def test_the_tick_never_probes_a_retired_label(tmp_path: Path, host: str) -> None:
    rig, probe = _retired_rig(tmp_path, host)
    for _ in range(3):
        rig.clock.at += timedelta(days=30)
        probe.answers[REVOKED] = answer("refused")
        result = _tick(rig)
        assert {o.label: o.outcome for o in result.revoke_rechecks}[
            RETIRED
        ] == "retired"
    assert RETIRED not in probe.asked
    assert REVOKED in probe.asked, "control: a plain revoke is still re-tested"
    assert _entry(rig).revoke_cause == "retired"


def test_lanes_skip_it_and_status_names_it_retired(tmp_path: Path) -> None:
    rig = _rig(tmp_path, SOURCE, None)
    done = _op(rig, "mark_retired", label=RETIRED, actor="operator")
    assert done.retired == (RETIRED,)
    assert done.revoked == (RETIRED,), "readers of revoked keep it out"
    assert done.status_line.endswith(f" retired={RETIRED}")
    assert " revoked=" not in done.status_line
    assert [e.change for e in done.mark_events] == ["retired"]
    assert _op(rig, "resolve").chosen != RETIRED


def test_a_later_refusal_leaves_it_retired(tmp_path: Path) -> None:
    rig, _ = _retired_rig(tmp_path)
    _op(rig, "mark_revoked", label=RETIRED, cause="challenged")
    _op(rig, "mark_revoked", label=RETIRED)
    assert _entry(rig).revoke_cause == "retired"


def test_neither_recheck_command_nor_stale_rule_removes_it(tmp_path: Path) -> None:
    rig, _ = _retired_rig(tmp_path)
    held = _entry(rig)
    at = datetime.fromisoformat(str(held.revoked_at))
    recheck = ModelRevokeRecheckCommand(
        label=RETIRED,
        fingerprint=held.fingerprint,
        expected_revoked_at=at,
        action="clear",
        probed_at=NOW,
    )
    done = _op(rig, "apply_revoke_rechecks", revoke_commands=(recheck,))
    assert done.revoke_rechecks_cleared == ()
    stale = ModelClearRevokeCommand(
        label=RETIRED,
        fingerprint=held.fingerprint,
        expected_revoked_at=at,
        evidence_host=OTHER,
        evidence_kind="ok",
        evidence_at=NOW,
    )
    assert _op(rig, "clear_revokes", clear_commands=(stale,)).cleared == ()
    assert _entry(rig).revoke_cause == "retired"


@pytest.mark.parametrize(
    "source",
    [
        ModelRotationMark(label=RETIRED),
        ModelRotationMark(label=RETIRED, probed_at="2027-01-01T00:00:00Z"),
        ModelRotationMark(label=RETIRED, revoked=True, revoke_cause="revoked"),
    ],
    ids=["source-usable", "source-probed-later", "source-revoked"],
)
def test_a_sync_keeps_a_mark_declared_here(
    tmp_path: Path, source: ModelRotationMark
) -> None:
    rig, _ = _retired_rig(tmp_path)
    for _i in range(2):
        _op(rig, "sync_marks", marks=(source,), marks_at=NOW + timedelta(hours=1))
    assert _entry(rig).revoke_cause == "retired"


def test_a_copied_mark_follows_the_source(tmp_path: Path) -> None:
    rig = _rig(tmp_path, OTHER, None)
    copied = ModelRotationMark(
        label=RETIRED, revoked=True, revoke_cause="retired", revoked_at=REVOKED_STAMP
    )
    _op(rig, "sync_marks", marks=(copied,), marks_at=NOW)
    assert _entry(rig).revoke_cause == "retired"
    _op(rig, "sync_marks", marks=(ModelRotationMark(label=RETIRED),), marks_at=NOW)
    assert _entry(rig).revoked is False, "the source was given a new login"


def test_adding_a_login_again_removes_it(tmp_path: Path) -> None:
    rig, _ = _retired_rig(tmp_path)
    _op(
        rig,
        "add",
        label=RETIRED,
        force=True,
        setup_token_output=SecretStr(fake_token("acct-new")),
    )
    held = _entry(rig)
    assert held.revoked is False
    assert held.revoke_cause is None


def test_the_cli_verb_marks_a_label_retired(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = _rig(tmp_path, SOURCE, None)
    code = runtime_claude_token_pool.main(
        ["mark-retired", "--label", RETIRED], handler=rig.pool
    )
    assert code == 0
    assert f"retired={RETIRED}" in capsys.readouterr().out


def test_the_status_view_names_it_retired(tmp_path: Path) -> None:
    rig = _rig(tmp_path, SOURCE, None)
    _op(rig, "mark_retired", label=RETIRED)
    view = HandlerClaudeTokenPoolStatusView(pool=rig.pool, overlay=_overlay()).handle(
        ModelPoolStatusViewRequest(host=SOURCE)
    )
    assert f"retired={RETIRED}" in view.status_line
    assert {s.label: s.state for s in view.label_states}[RETIRED] == "retired"
