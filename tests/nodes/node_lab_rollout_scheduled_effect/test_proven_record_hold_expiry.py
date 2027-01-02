# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A proven build record names holds that expire (OMN-28116 AC61).

A hold names one container that stays on another build, why, and until when. The record carries it; a hold past its
end refuses the record, both when it is written and when a following namespace reads it.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelWorkloadImage
from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_tick,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ModelRuntimeContainer,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_proven_build import (
    FileProvenBuild,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_record_proven_build import (
    HandlerRecordProvenBuild,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelRecordProvenBuildRequest,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_proven_build import (
    ModelProvenBuild,
    ModelProvenBuildHold,
)
from tests.nodes.node_lab_rollout_scheduled_effect.test_golden_chain_lab_rollout_scheduled import (
    FakeCheck,
    FakeRegistry,
    FakeWorkloads,
)
from tests.nodes.node_lab_rollout_scheduled_effect.test_proven_build import (
    BEFORE,
    NOW,
    OLD,
    PROVEN,
    TAGS,
    _hand_applied,
    _run,
)

pytestmark = pytest.mark.unit

LATER = "2126-01-02T18:00:00Z"
PAST = "2000-01-02T18:00:00Z"


def _hold(workload: str = "sign-in/seed", **over: Any) -> str:
    fields = {"workload": workload, "reason": "no restart today", "until": LATER}
    return json.dumps({**fields, **over})


def _by_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *holds: str,
    **case: Any,
) -> tuple[int, ModelProvenBuild]:
    """``--record-running`` of PROVEN with the sign-in container left on BEFORE, over a record of OLD."""
    asked = f'{{"tag": "{PROVEN}", "holds": [{", ".join(holds)}]}}'
    argv = ["--record-running", asked]
    case = {"running": PROVEN, "sidecar": BEFORE, **case}
    code, port = _hand_applied(
        tmp_path, held=OLD, argv=tuple(argv), monkeypatch=monkeypatch, **case
    )
    recorded = port.read()
    assert recorded is not None
    return code, recorded


def test_a_live_hold_records_the_build_and_names_the_held_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, recorded = _by_command(tmp_path, monkeypatch, _hold())
    assert code == runtime_lab_rollout_tick.EXIT_COMPLETED
    assert recorded.tag == PROVEN
    assert [(h.workload, h.reason) for h in recorded.holds] == [
        ("sign-in/seed", "no restart today")
    ]
    detail = json.loads(capsys.readouterr().out)["detail"]
    assert "held: sign-in/seed until 2126-01-02T18:00:00+00:00 (no restart today)" in (
        detail
    )


@pytest.mark.parametrize(
    ("holds", "case", "why"),
    [
        ((_hold(until=PAST),), {}, "the hold on sign-in/seed ended at 2000-01-02"),
        (
            (_hold(), _hold("gone/away")),
            {},
            "the hold on gone/away names no runtime container behind",
        ),
        (
            (_hold(), _hold("omninode-runtime/rt")),
            {},
            "the hold on omninode-runtime/rt names no runtime container behind",
        ),
        (
            (_hold("omninode-runtime/rt"),),
            {"running": BEFORE},
            "no declared container runs it",
        ),
        ((_hold(),), {"ready": 0}, "is not Ready"),
        ((_hold(),), {"moves_to": BEFORE}, "no declared container runs it"),
    ],
    ids=[
        "ended",
        "holds-nothing",
        "already-moved",
        "all-held",
        "held-but-not-ready",
        "moved-in-check",
    ],
)
def test_a_hold_that_does_not_stand_records_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    holds: tuple[str, ...],
    case: dict[str, Any],
    why: str,
) -> None:
    code, recorded = _by_command(tmp_path, monkeypatch, *holds, **case)
    assert code == runtime_lab_rollout_tick.EXIT_FAILED
    assert recorded.tag == OLD
    assert why in json.loads(capsys.readouterr().out)["detail"]


@pytest.mark.parametrize(
    "holds",
    [
        ("not json",),
        (_hold(reason="   "),),
        (_hold(reason="x" * 301),),
        (_hold(until="2126-01-02T18:00:00"),),
        (_hold("sign-in"),),
        (json.dumps({"workload": "sign-in/seed", "reason": "no end"}),),
        (json.dumps({"workload": "sign-in/seed", "until": LATER}),),
        (_hold(), _hold(reason="twice")),
        tuple(_hold(f"w{i}/c") for i in range(21)),
    ],
    ids=[
        "not-json",
        "blank-reason",
        "reason-too-long",
        "end-without-zone",
        "no-container",
        "no-end",
        "no-reason",
        "twice",
        "too-many",
    ],
)
def test_a_hold_that_is_not_valid_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, holds: tuple[str, ...]
) -> None:
    with pytest.raises(ValueError, match="validation error for ModelRecordProven"):
        _by_command(tmp_path, monkeypatch, *holds)
    recorded = FileProvenBuild(
        tmp_path / "state" / runtime_lab_rollout_tick.PROVEN_BUILD_FILE
    ).read()
    assert recorded is not None
    assert recorded.tag == OLD


class _Containers(FakeWorkloads):
    """Containers by name and tag; the image list is derived from them."""

    def __init__(self, **tags: str) -> None:
        super().__init__(
            tuple(
                ModelWorkloadImage(image="r.example/rt", tag=t) for t in tags.values()
            )
        )
        self._found = tuple(
            ModelRuntimeContainer(
                kind="Deployment",
                name=name,
                container="c",
                image="r.example/rt",
                tag=tag,
            )
            for name, tag in tags.items()
        )

    def read_runtime_containers(
        self, namespace: str
    ) -> tuple[ModelRuntimeContainer, ...]:
        return self._found


def _judge(
    tmp_path: Path, workloads: _Containers, until: Any, *held: str
) -> tuple[bool, str]:
    handler = HandlerRecordProvenBuild(
        namespace="first",
        registry=FakeRegistry(TAGS),
        workloads=workloads,
        check=FakeCheck(),
        proven=FileProvenBuild(tmp_path / "proven-build.json"),
        clock=lambda: NOW,
    )
    result = handler.handle(
        ModelRecordProvenBuildRequest(
            tag=PROVEN,
            holds=tuple(
                ModelProvenBuildHold(workload=name, reason="why", until=until)
                for name in held
            ),
        )
    )
    return result.recorded, result.detail


def test_a_hold_that_ends_at_this_moment_has_ended(tmp_path: Path) -> None:
    workloads = _Containers(a=PROVEN, b=BEFORE)
    assert not _judge(tmp_path, workloads, NOW, "b/c")[0]
    assert _judge(tmp_path, workloads, NOW + timedelta(seconds=1), "b/c")[0]


def test_a_container_behind_that_no_hold_names_still_refuses(tmp_path: Path) -> None:
    workloads = _Containers(a=PROVEN, b=BEFORE, d=OLD)
    recorded, detail = _judge(tmp_path, workloads, NOW + timedelta(days=1), "b/c")
    assert not recorded
    assert f"also running {OLD} (d/c)" in detail


def test_a_held_runtime_container_does_not_cover_another_image(
    tmp_path: Path,
) -> None:
    workloads = _Containers(a=PROVEN, b=BEFORE)
    workloads._images += (ModelWorkloadImage(image="r.example/migrate", tag=BEFORE),)
    recorded, detail = _judge(tmp_path, workloads, NOW + timedelta(days=1), "b/c")
    assert not recorded
    assert f"also running {BEFORE}" in detail


def test_a_record_with_no_hold_is_written_as_before(tmp_path: Path) -> None:
    path = tmp_path / "proven-build.json"
    FileProvenBuild(path).write(
        ModelProvenBuild(namespace="first", tag=PROVEN, proven_at=NOW)
    )
    assert "holds" not in json.loads(path.read_text())


@pytest.mark.parametrize(
    ("until", "rolls"),
    [(NOW + timedelta(seconds=1), True), (NOW, False)],
    ids=["live", "ended"],
)
def test_a_following_namespace_refuses_a_record_whose_hold_ended(
    tmp_path: Path, until: Any, rolls: bool
) -> None:
    follows = FileProvenBuild(tmp_path / "proven-build.json")
    hold = ModelProvenBuildHold(workload="sign-in/seed", reason="why", until=until)
    follows.write(
        ModelProvenBuild(namespace="first", tag=PROVEN, proven_at=NOW, holds=(hold,))
    )
    event, applier, _ = _run(running=OLD, follows=follows)
    assert [r.to_tag for r in applier.applied] == ([PROVEN] if rolls else [])
    assert event.outcome == ("completed" if rolls else "failed")
    if not rolls:
        assert "names a hold that ended: sign-in/seed" in event.detail


def test_a_container_read_that_fails_records_nothing(tmp_path: Path) -> None:
    class Unreadable(_Containers):
        def read_runtime_containers(
            self, namespace: str
        ) -> tuple[ModelRuntimeContainer, ...]:
            raise RuntimeError("cluster unreachable")

    workloads = Unreadable(a=PROVEN, b=BEFORE)
    recorded, detail = _judge(tmp_path, workloads, NOW + timedelta(days=1), "b/c")
    assert not recorded
    assert "a step could not run: RuntimeError" in detail
    assert not (tmp_path / "proven-build.json").exists()
