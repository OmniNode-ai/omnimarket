# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The borrower search goes on where it stopped, and re-reads what changed before it says a folder is free (OMN-28934).

Folders, git repositories and alternates files are real, under ``tmp_path``. The clock is a counter, so a pass reads
a fixed few places and no test depends on the speed of the machine.
"""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelBorrows,
    ModelHostDiskEvictInput,
    ModelJobReadingSettings,
)
from tests.nodes.node_lab_disk_watermark_effect.test_host_disk_borrowed_and_linked_root_omn28934 import (
    FOLDER,
    _borrow,
    _checks,
    _pushed_clone,
    _settings,
)

pytestmark = pytest.mark.unit

PLACES_PER_PASS = 5


def _pass(
    settings: ModelJobReadingSettings,
    roots: tuple[Path, ...],
    state: Path,
    places: int = PLACES_PER_PASS,
) -> ModelBorrows:
    """One pass with a fresh handler, as a new process would run it, that may read about ``places`` places."""
    handler = _checks()
    ticks = itertools.count()
    handler.monotonic = lambda: float(next(ticks))
    return handler.read_borrows(
        roots, settings, deadline=float(places), state_file=state
    )


def _until_complete(
    settings: ModelJobReadingSettings, roots: tuple[Path, ...], state: Path
) -> tuple[ModelBorrows, int]:
    for passes in range(1, 200):
        borrows = _pass(settings, roots, state, places=40 * passes)
        if borrows.complete:
            return borrows, passes
    raise AssertionError("the search never finished")


def _many_folders(parent: Path, count: int) -> None:
    for number in range(count):
        (parent / f"folder-{number:03d}" / "inner").mkdir(parents=True)


def _world(tmp_path: Path) -> tuple[Path, Path, ModelJobReadingSettings]:
    root = tmp_path / "runs"
    clone = _pushed_clone(tmp_path, root / FOLDER)
    elsewhere = tmp_path / "elsewhere"
    _many_folders(elsewhere, 30)
    return root, clone, _settings(elsewhere)


def test_a_search_cut_short_goes_on_where_it_stopped(tmp_path: Path) -> None:
    root, _, settings = _world(tmp_path)
    state = tmp_path / "search.sqlite"
    handler = _checks()

    first = _pass(settings, (root,), state)
    assert not first.complete
    assert handler.borrowed(root / FOLDER, first) is None
    # Every later pass is as short as the first: only the saved places let the search end.
    for _ in range(200):
        last = _pass(settings, (root,), state, places=150)
        if last.complete:
            break

    assert last.complete
    assert handler.borrowed(root / FOLDER, last) is False


def test_a_search_cut_short_without_a_state_file_never_finishes(
    tmp_path: Path,
) -> None:
    root, _, settings = _world(tmp_path)
    handler = _checks()
    for _ in range(3):
        ticks = itertools.count()
        handler.monotonic = lambda ticks=ticks: float(next(ticks))
        assert not handler.read_borrows(
            (root,), settings, deadline=float(PLACES_PER_PASS)
        ).complete


def test_a_borrower_made_after_its_place_was_read_is_found(tmp_path: Path) -> None:
    root, clone, settings = _world(tmp_path)
    state = tmp_path / "search.sqlite"
    handler = _checks()
    finished, _ = _until_complete(settings, (root,), state)
    assert handler.borrowed(root / FOLDER, finished) is False

    _borrow(clone, tmp_path / "elsewhere" / "folder-003" / "inner" / "borrower")
    again = _pass(settings, (root,), state, places=10_000)

    assert again.complete
    assert handler.borrowed(root / FOLDER, again) is True


def test_an_alternates_file_rewritten_in_place_is_read_again(tmp_path: Path) -> None:
    root, clone, settings = _world(tmp_path)
    state = tmp_path / "search.sqlite"
    handler = _checks()
    (tmp_path / "other").mkdir()
    other = _pushed_clone(tmp_path / "other", tmp_path / "other" / "kept")
    borrower = tmp_path / "elsewhere" / "folder-004" / "borrower"
    _borrow(other, borrower)
    finished, _ = _until_complete(settings, (root,), state)
    assert handler.borrowed(root / FOLDER, finished) is False

    with (borrower / ".git" / "objects" / "info" / "alternates").open("a") as stream:
        stream.write(f"{clone / '.git' / 'objects'}\n")
    again = _pass(settings, (root,), state, places=10_000)

    assert handler.borrowed(root / FOLDER, again) is True


def test_a_re_read_that_does_not_fit_in_the_pass_is_not_complete(
    tmp_path: Path,
) -> None:
    root, _, settings = _world(tmp_path)
    state = tmp_path / "search.sqlite"
    _until_complete(settings, (root,), state)

    short = _pass(settings, (root,), state, places=PLACES_PER_PASS)

    assert not short.complete


def test_a_changed_set_of_search_roots_starts_the_search_again(tmp_path: Path) -> None:
    root, _, settings = _world(tmp_path)
    state = tmp_path / "search.sqlite"
    _until_complete(settings, (root,), state)
    more = tmp_path / "more"
    _many_folders(more, 30)

    wider = _pass(_settings(tmp_path / "elsewhere", more), (root,), state)

    assert not wider.complete


def test_a_state_file_that_is_not_a_database_keeps_and_is_replaced(
    tmp_path: Path,
) -> None:
    root, _, settings = _world(tmp_path)
    state = tmp_path / "search.sqlite"
    state.write_bytes(b"not a database " * 200)

    assert not _pass(settings, (root,), state).complete
    borrows, _ = _until_complete(settings, (root,), state)

    assert borrows.complete


def test_the_executor_reads_changes_again_before_it_removes(tmp_path: Path) -> None:
    from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict import (
        HandlerHostDiskEvict,
    )
    from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict_command import (
        HostDiskFolderChecksContainer,
    )
    from tests.nodes.node_lab_disk_watermark_effect.test_host_disk_evict_consumer_omn28939 import (
        HOST,
        _command,
    )

    root, clone, settings = _world(tmp_path)
    reading_file = tmp_path / "reading.json"
    checks: Any = _checks()
    state = checks.borrower_search_file(str(reading_file))
    finished, _ = _until_complete(settings, (root,), state)
    assert finished.complete
    own_work = checks.own_work

    def borrow_during_the_folder_checks(folder: Path, settings_: Any) -> Any:
        result = own_work(folder, settings_)
        _borrow(clone, tmp_path / "elsewhere" / "folder-007" / "late-borrower")
        return result

    checks.own_work = borrow_during_the_folder_checks
    container: Any = HostDiskFolderChecksContainer(checks)
    result: Any = HandlerHostDiskEvict(container).handle(
        ModelHostDiskEvictInput(
            evict=_command(FOLDER),
            host_name=HOST,
            roots={"lab_run": str(root)},
            job_reading=settings,
            reading_file=str(reading_file),
        )
    )

    assert result.evicted_count == 0
    assert (root / FOLDER).is_dir()
