# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only their owner can read onex's event files (OMN-28240).

Without a message server, the normal case for a customer, onex stores each event as
a file. Some of these files hold the text of a task and of its answer.

What can go wrong, and the test that sees it:

1. the computer's settings give more rights than asked for: ``rights``
2. a new file is open to others for a moment: ``rights`` (from its first moment)
3. the folder was there with wider rights, and only new files become private:
   ``older_files``
4. a file is lost while its rights change, or another onex takes it then:
   ``older_files``
5. another account made the folder first, or put a link in its place:
   ``other_owner``
6. the refusal stops the task: ``other_owner`` (through the task's own publisher)
7. a folder that somebody set by hand loses rights other services need: ``by_hand``

Every test but the last kind fails on the code before this ticket. The ``by_hand``
ones fail when the change is made for every folder.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.events.emit_effect_topic_publisher import EmitEffectTopicPublisher
from omnimarket.nodes.node_event_emit_effect.handlers import handler_event_emit_effect
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.spool.model_quarantine_reason import (
    ModelQuarantineReason,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import SpoolRecord
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    EnumDurabilityTier,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(os.name != "posix", reason="Windows has no such rights"),
]

_OTHERS = 0o077
_ANSWER = "the answer of a task"

#: ``tests/conftest.py`` replaces it, so that no other test stores real files.
_REAL_PUBLISH = EmitEffectTopicPublisher.publish


@pytest.fixture(autouse=True)
def _usual_mask() -> Iterator[None]:
    """The rights a computer gives by default: everyone may read."""
    before = os.umask(0o022)
    yield
    os.umask(before)


@pytest.fixture(params=["run folder", "shared folder"])
def folder(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """The folder onex chooses itself, in each of its two places. Not made yet."""
    monkeypatch.setattr(EmitEffectTopicPublisher, "publish", _REAL_PUBLISH)
    monkeypatch.delenv("ONEX_EMIT_EFFECT_SPOOL_DIR", raising=False)
    # These cases are about the default folder, which is inside ``tmp_path`` here,
    # so the handler's refusal of it under pytest (OMN-28158) is set aside.
    monkeypatch.setattr(
        handler_event_emit_effect,
        "_runs_under_pytest_with_no_spool_folder",
        lambda: False,
    )
    if request.param == "run folder":
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        return tmp_path / "onex" / "event-emit-effect-spool"
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(handler_event_emit_effect, "_SHARED_PLACE", tmp_path)
    return tmp_path / "onex-event-emit-effect-spool"


def _store() -> None:
    """Store one event the way a task does without a message server."""
    HandlerEventEmitEffect().handle(
        ModelEmitRequest(
            event_type="session.started", payload={"session_id": "s", "text": _ANSWER}
        )
    )


def _store_as_a_task_does() -> bool:
    """The way ``onex delegate`` stores its events: whether it was accepted."""
    return EmitEffectTopicPublisher().publish(
        topic="onex.evt.omniclaude.session-started.v1",
        event_type="session.started",
        payload={"session_id": "s", "text": _ANSWER},
        event_id="e",
    )


def _rights(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def _files(folder: Path) -> list[Path]:
    """Every file but the count of the events, which holds nothing of a task."""
    files = sorted(path for path in folder.rglob("*") if path.is_file())
    return [path for path in files if path.name != _COUNT]


#: Beside older files onex keeps one of its own: the tier of each (OMN-26620 AC215).
_NOTE = 1
#: And how many events there are.
_COUNT = "counted"


def _older(folder: Path, name: str, text: str = "{}") -> Path:
    """A file as an older onex left it: everyone may read it."""
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o644)
    return path


# ---------------------------------------------------------------- AC1: rights


@pytest.mark.parametrize("mask", [0o000, 0o022], ids=["no mask", "usual mask"])
def test_rights_are_the_owners_only(folder: Path, mask: int) -> None:
    os.umask(mask)
    _store()
    assert _store_as_a_task_does()
    assert _rights(folder) == 0o700
    files = _files(folder)
    assert len(files) == 2
    assert {_rights(path) for path in files} == {0o600}
    assert _rights(folder / _COUNT) == 0o600
    assert _ANSWER not in (folder / _COUNT).read_text(encoding="utf-8")
    assert [
        json.loads(path.read_text(encoding="utf-8"))["event_type"] for path in files
    ] == ["session.started", "session.started"]


@pytest.mark.parametrize(
    "wide", [0o755, 0o777, 0o711, 0o722], ids=["readable", "all", "enter", "write"]
)
def test_rights_of_a_folder_that_was_there(folder: Path, wide: int) -> None:
    folder.mkdir(parents=True)
    folder.chmod(wide)
    _store()
    assert _rights(folder) == 0o700
    assert [_rights(path) for path in _files(folder)] == [0o600]


def test_rights_hold_from_a_files_first_moment(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rights taken away a moment later leave that moment to others."""
    os.umask(0)
    made: dict[int, int] = {}
    real_open = os.open

    def opened(path: str | Path, flags: int, *mode: int, **named: int) -> int:
        descriptor = real_open(path, flags, *mode, **named)
        if flags & os.O_CREAT:
            found = os.fstat(descriptor)
            made[found.st_ino] = stat.S_IMODE(found.st_mode)
        return descriptor

    monkeypatch.setattr(os, "open", opened)
    _store()
    (event,) = _files(folder)
    for path in (event, folder / _COUNT):
        assert made.get(path.stat().st_ino) == 0o600


def test_rights_of_a_record_that_is_set_aside(folder: Path) -> None:
    """A record the message server refuses goes to a folder of its own, with the reason."""
    now = datetime.now(UTC)
    spool = HandlerEventEmitEffect()._build_default_spool()
    stored = spool.append(
        SpoolRecord(
            event_id="e",
            event_type="session.started",
            topic="t",
            tier=EnumDurabilityTier.DUTY_CRITICAL,
            payload={"text": _ANSWER},
            partition_key=None,
            correlation_id=None,
            queued_at=now,
        )
    ).spool_file
    assert stored is not None
    spool.quarantine(
        stored.path,
        ModelQuarantineReason(
            quarantined_at=now,
            reason_code="topic_authorization_denied",
            detail="refused",
            event_id="e",
            event_type="session.started",
            topic="t",
            queued_at=now,
        ),
    )
    assert _rights(folder / "quarantine") == 0o700
    aside = _files(folder)
    assert [path.parent.name for path in aside] == ["quarantine", "quarantine"]
    assert [_rights(path) for path in aside] == [0o600, 0o600]


# ---------------------------------------------------------- AC2: older files


def test_older_files_are_closed_and_none_is_lost(folder: Path) -> None:
    older = {
        _older(folder, name, f'{{"text": "{name}"}}')
        for name in (
            "00000000000000000001_a.json",
            "00000000000000000002_b.json",
            "00000000000000000003_c.tmp-77-1",
            "quarantine/00000000000000000004_d.json",
            "quarantine/00000000000000000004_d.reason.json",
            "publish-backoff/0123456789abcdef.json",
        )
    }
    folder.chmod(0o755)
    before = {path: path.read_bytes() for path in older}

    _store()

    now = _files(folder)
    assert len(now) == len(older) + 1 + _NOTE
    assert {path: path.read_bytes() for path in older} == before
    assert [path.name for path in now if _rights(path) & _OTHERS] == []
    folders = [folder, folder / "quarantine", folder / "publish-backoff"]
    assert [path.name for path in folders if _rights(path) & _OTHERS] == []


def test_older_files_added_to_a_folder_already_closed(folder: Path) -> None:
    """An older onex may still run beside the new one and add files of its own."""
    _store()
    added = _older(folder, "00000000000000000001_a.json")
    assert (_rights(folder), _rights(added)) == (0o700, 0o644)
    _store()
    assert [_rights(path) for path in _files(folder)] == [0o600] * (3 + _NOTE)


def test_older_files_keep_what_their_owner_may_do(folder: Path) -> None:
    """Only the rights of others go: a file its owner set to read-only stays so."""
    kept = _older(folder, "00000000000000000001_a.json")
    kept.chmod(0o444)
    _store()
    assert _rights(kept) == 0o400


def test_older_files_taken_by_another_onex_meanwhile(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another onex may deliver and remove a file just as its rights change."""
    older = [_older(folder, f"{number:020d}_x.json") for number in range(1, 6)]
    real_chmod = os.chmod
    taken: list[str] = []

    def chmod(
        path: str | int | Path, mode: int, *, follow_symlinks: bool = True
    ) -> None:
        if not taken and str(path).endswith("_x.json"):
            taken.append(str(path))
            Path(str(path)).unlink()
        real_chmod(path, mode, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "chmod", chmod)
    _store()
    left = [path for path in older if str(path) not in taken]
    assert len(taken) == 1
    assert [_rights(path) for path in left] == [0o600] * 4
    assert len(_files(folder)) == 5 + _NOTE


# ----------------------------------- AC3: never another account's, nor a link


def _refused(folder: Path) -> None:
    """Storing is refused, and a task that stores through its publisher goes on."""
    with pytest.raises(PermissionError, match=re.escape(folder.name)):
        _store()
    assert not _store_as_a_task_does()


def test_other_owner_of_the_folder(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second account cannot be had in a test: this one's number is changed."""
    folder.mkdir(parents=True)
    folder.chmod(0o777)
    me = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: me + 1)
    _refused(folder)
    assert _files(folder) == []
    assert _rights(folder) == 0o777


@pytest.mark.parametrize("target", ["a folder", "nothing"])
def test_other_owner_through_a_link(folder: Path, tmp_path: Path, target: str) -> None:
    elsewhere = tmp_path / "elsewhere"
    if target == "a folder":
        elsewhere.mkdir()
        elsewhere.chmod(0o755)
        _older(elsewhere, "note.json")
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.symlink_to(elsewhere)
    _refused(folder)
    assert elsewhere.exists() == (target == "a folder")
    if target == "a folder":
        assert _rights(elsewhere) == 0o755
        assert [_rights(path) for path in _files(elsewhere)] == [0o644]


def test_other_owner_of_what_a_link_in_the_folder_names(
    folder: Path, tmp_path: Path
) -> None:
    """While the folder was open to others, they could put links in it."""
    note = _older(tmp_path / "elsewhere", "note.txt")
    note.parent.chmod(0o755)
    folder.mkdir(parents=True)
    folder.chmod(0o777)
    (folder / "00000000000000000001_a.txt").symlink_to(note)
    (folder / "quarantine").symlink_to(note.parent)
    _store()
    assert _rights(note) == 0o644
    assert _rights(note.parent) == 0o755
    assert _rights(folder) == 0o700


# ------------------------------------------------- a folder somebody set by hand


@pytest.mark.parametrize("how", ["setting", "argument", "setting names our own place"])
def test_by_hand_a_folder_stays_as_it_is(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Two services of the development stack share such a folder on purpose."""
    chosen = folder if how == "setting names our own place" else tmp_path / "chosen"
    older = _older(chosen, "00000000000000000001_a.json")
    chosen.chmod(0o777)
    request = ModelEmitRequest(
        event_type="session.started", payload={"session_id": "s"}
    )
    if how == "argument":
        HandlerEventEmitEffect(spool_dir=chosen).handle(request)
    else:
        monkeypatch.setenv("ONEX_EMIT_EFFECT_SPOOL_DIR", str(chosen))
        HandlerEventEmitEffect().handle(request)
    assert _rights(chosen) == 0o777
    assert _rights(older) == 0o644
    assert [_rights(path) for path in _files(chosen)] == [0o644] * (2 + _NOTE)
    assert _rights(chosen / _COUNT) == 0o600


__all__: list[str] = ["pytestmark"]
