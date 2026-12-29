# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Hand-written cases for the four decisions of the list-only folder read, each rule from both sides."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_folder_read import (
    choose_parents,
    count_sizes,
    decide_result,
    decide_scope,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_folder_read import (
    ModelHostFolderInodeFact,
    ModelHostFolderScopeFacts,
    ModelHostFolderSizes,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("given", "declared", "expected"),
    [
        ((), (), ()),
        (("/p",), (), ("/p",)),
        (("/p",), ("/a/x",), ("/p",)),
        ((), ("/a/x",), ("/a",)),
        ((), ("/a/x", "/a/y"), ("/a",)),
        ((), ("/a/x", "/b/y", "/a/z"), ("/a", "/b")),
        (("/p", "/q"), ("/a/x",), ("/p", "/q")),
        (("/p", "/p"), (), ("/p",)),
        ((), ("/a/b/c",), ("/a/b",)),
    ],
)
def test_which_parents_are_read(
    given: tuple[str, ...], declared: tuple[str, ...], expected: tuple[str, ...]
) -> None:
    assert choose_parents(given, declared) == expected


def _facts(**changed: Any) -> ModelHostFolderScopeFacts:
    facts: dict[str, Any] = {
        "is_symlink": False,
        "holds_another_parent": False,
        "has_outside_linked_file": False,
        "has_protected_name": False,
        "has_nested_git": False,
        "has_special_entry": False,
        "has_mount_point_inside": False,
        "overlaps_archive_destination": False,
        "outside_alias": "none",
        "mount_table_read": True,
        "archive_destinations_read": True,
        "walk_finished": True,
    }
    return ModelHostFolderScopeFacts(**{**facts, **changed})


_BLOCKERS: list[dict[str, Any]] = [
    {"is_symlink": True},
    {"holds_another_parent": True},
    {"has_outside_linked_file": True},
    {"has_protected_name": True},
    {"has_nested_git": True},
    {"has_special_entry": True},
    {"has_mount_point_inside": True},
    {"overlaps_archive_destination": True},
    {"outside_alias": "proven"},
    {"outside_alias": "unresolved"},
]
_UNREAD: list[dict[str, Any]] = [
    {"mount_table_read": False},
    {"archive_destinations_read": False},
    {"walk_finished": False},
]


def test_nothing_blocks_and_everything_was_read() -> None:
    assert decide_scope(_facts()) == "ok"


@pytest.mark.parametrize("blocker", _BLOCKERS)
def test_each_blocker_alone_blocks(blocker: dict[str, Any]) -> None:
    assert decide_scope(_facts(**blocker)) == "blocked"


@pytest.mark.parametrize("unread", _UNREAD)
def test_each_piece_of_unread_evidence_is_incomplete(unread: dict[str, Any]) -> None:
    assert decide_scope(_facts(**unread)) == "incomplete"


@pytest.mark.parametrize("blocker", _BLOCKERS)
def test_a_blocker_counts_above_unread_evidence(blocker: dict[str, Any]) -> None:
    unread = {key: value for one in _UNREAD for key, value in one.items()}
    assert decide_scope(_facts(**unread, **blocker)) == "blocked"


@pytest.mark.parametrize(
    ("used", "read", "finished", "expected"),
    [
        (True, True, True, "used"),
        (True, False, True, "used"),
        (True, True, False, "used"),
        (True, False, False, "used"),
        (False, True, True, "unused"),
        (False, False, True, "not_seen"),
        (False, True, False, "not_seen"),
        (False, False, False, "not_seen"),
    ],
)
def test_the_result_of_one_reading(
    used: bool, read: bool, finished: bool, expected: str
) -> None:
    assert decide_result(used, read, finished) == expected


def _inode(
    kind: str = "file",
    *,
    size: int = 100,
    allocated: int = 4096,
    inside: int = 1,
    total: int = 1,
    store: int | None = 0,
) -> ModelHostFolderInodeFact:
    return ModelHostFolderInodeFact(
        size=size,
        allocated_bytes=allocated,
        kind=kind,
        links_inside=inside,
        links_total=total,
        links_under_package_store=store,
    )


def _sizes(
    apparent: int | None, back: int | None, files: int | None, store: int | None
) -> ModelHostFolderSizes:
    return ModelHostFolderSizes(
        bytes_apparent=apparent,
        bytes_would_come_back=back,
        outside_linked_files=files,
        outside_links_in_package_store=store,
    )


@pytest.mark.parametrize(
    ("inodes", "finished", "expected"),
    [
        pytest.param((), True, _sizes(0, 0, 0, 0), id="nothing"),
        pytest.param((_inode(),), True, _sizes(100, 4096, 0, 0), id="one-file"),
        pytest.param(
            (_inode("directory", size=4096, inside=1, total=5),),
            True,
            _sizes(0, 4096, 0, 0),
            id="directory-link-count-keeps-nothing-out",
        ),
        pytest.param(
            (_inode(total=2, store=1),),
            True,
            _sizes(100, 0, 1, 1),
            id="linked-outside",
        ),
        pytest.param(
            (_inode(inside=2, total=3),),
            True,
            _sizes(100, 0, 1, 0),
            id="two-inside-one-outside",
        ),
        pytest.param(
            (_inode(inside=2, total=2),),
            True,
            _sizes(100, 4096, 0, 0),
            id="all-links-inside",
        ),
        pytest.param(
            (_inode("symlink", total=2, store=1),),
            True,
            _sizes(0, 0, 0, 0),
            id="linked-symlink",
        ),
        pytest.param(
            (_inode("symlink"),), True, _sizes(0, 4096, 0, 0), id="own-symlink"
        ),
        pytest.param((_inode("other"),), True, _sizes(0, 4096, 0, 0), id="pipe"),
        pytest.param(
            (_inode(),), False, _sizes(None, None, None, None), id="unfinished"
        ),
        pytest.param((), False, _sizes(None, None, None, None), id="unfinished-empty"),
        pytest.param(
            (_inode(total=2, store=None), _inode()),
            True,
            _sizes(200, 4096, 1, None),
            id="store-not-read",
        ),
        pytest.param(
            (_inode(total=3, store=2), _inode(total=2, store=1)),
            True,
            _sizes(200, 0, 2, 3),
            id="store-links-add-up",
        ),
        pytest.param(
            (_inode(), _inode()), True, _sizes(200, 8192, 0, 0), id="equal-inodes-each"
        ),
    ],
)
def test_the_sizes_of_one_folder(
    inodes: tuple[ModelHostFolderInodeFact, ...],
    finished: bool,
    expected: ModelHostFolderSizes,
) -> None:
    assert count_sizes(inodes, finished) == expected
