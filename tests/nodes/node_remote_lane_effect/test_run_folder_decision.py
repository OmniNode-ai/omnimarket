# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pure decisions of the removal of an ended run folder, case by case."""

from __future__ import annotations

from typing import Any

import pytest

CLAIM = "2026-10-23T00:00:00Z"


def _decide() -> Any:
    from omnimarket.nodes.node_remote_lane_effect.handlers.handler_retention_decision import (
        HandlerRetentionDecision,
    )

    return HandlerRetentionDecision()


def _readings() -> Any:
    from omnimarket.nodes.node_remote_lane_effect.models import (
        model_retention_readings,
    )

    return model_retention_readings


def _row(
    stamp: str, kind: str, lane: str = "a", run: str = "r", closes: str = ""
) -> Any:
    return _readings().LedgerRow(stamp, kind, lane, run, closes)


def _closed(stamp: str = CLAIM, lane: str = "a") -> Any:
    return _row("2026-10-23T01:00:00Z", "TERMINAL", lane, "", stamp)


def test_run_folder_kept_by_the_first_question_that_does_not_pass() -> None:
    findings = _readings().RunFindings
    names = findings._fields
    good = findings(*[""] * len(names))
    decide = _decide().handle
    assert decide(good) == (True, "")
    for index, name in enumerate(names):
        unread = good._replace(**{name: None})
        assert decide(unread) == (False, "unreadable-" + name.replace("_", "-"))
        later = good._replace(**dict.fromkeys(names[index + 1 :], "late"))
        assert decide(later._replace(**{name: "first"})) == (False, "first")


@pytest.mark.parametrize(
    ("rows", "stamp", "expected"),
    [
        ([("c", CLAIM), ("t", CLAIM)], CLAIM, ""),
        ([("c", CLAIM)], CLAIM, "claim-not-closed"),
        ([("c", CLAIM), ("t", "2026-10-22T00:00:00Z")], CLAIM, "claim-not-closed"),
        ([], CLAIM, "claim-not-in-record"),
        ([("c", CLAIM), ("t", CLAIM)], "", "claim-not-in-record"),
        ([("c", CLAIM), ("t", CLAIM)], "2026-10-24T00:00:00Z", "claim-not-in-record"),
        (
            [("c", CLAIM), ("c", CLAIM), ("t", CLAIM), ("t", CLAIM)],
            CLAIM,
            "claim-not-in-record",
        ),
        ([("c", "1"), ("c", CLAIM), ("t", CLAIM)], CLAIM, "claim-not-closed"),
        ([("c", "1"), ("t", "1"), ("c", CLAIM), ("t", CLAIM)], CLAIM, ""),
        (
            [("c", "1"), ("c", "1"), ("t", "1"), ("c", CLAIM), ("t", CLAIM)],
            CLAIM,
            "claim-not-closed",
        ),
        ([("c", CLAIM), ("t", CLAIM), ("c", "9")], CLAIM, "claim-not-closed"),
        ([("c", CLAIM), ("t", CLAIM), ("other", "9")], CLAIM, "foreign-claim"),
        ([("c", CLAIM), ("t", CLAIM), ("another-run", "9")], CLAIM, ""),
    ],
)
def test_run_folder_kept_unless_the_exact_claim_is_closed(
    rows: list[tuple[str, str]], stamp: str, expected: str
) -> None:
    make = {
        "c": lambda s: _row(s, "CLAIM"),
        "t": _closed,
        "other": lambda s: _row(s, "CLAIM", "b"),
        "another-run": lambda s: _row(s, "CLAIM", "a", "q"),
    }
    record = tuple(make[kind](value) for kind, value in rows)
    assert _decide().claim_proof(record, stamp, "a", "r") == expected


@pytest.mark.parametrize(
    ("run", "others", "expected"),
    [
        ("x", ("x", "xy", "y"), ""),
        ("x", ("x.ctx",), "unsafe-name"),
        ("x", ("out-x",), "unsafe-name"),
        ("x.ctx", (), "unsafe-name"),
        ("out-x", (), "unsafe-name"),
        ("x", ("x.ct", "ut-x", "xx.ctx"), ""),
    ],
)
def test_run_folder_kept_on_a_name_clash(
    run: str, others: tuple[str, ...], expected: str
) -> None:
    assert _decide().names_clash(run, others) == expected


@pytest.mark.parametrize(
    ("linked", "times", "expected"),
    [
        (True, (1, 2, 3, 4), ""),
        (False, (1, 2, 3, 4), "no-creation-proof"),
        (True, (None, 2, 3, 4), "no-creation-proof"),
        (True, (1, None, 3, 4), "start-not-shown"),
        (True, (1, 2, None, 4), "start-not-shown"),
        (True, (1, 2, 3, None), "start-not-shown"),
        (True, (2, 2, 3, 4), "start-not-shown"),
        (True, (1, 3, 3, 4), "start-not-shown"),
        (True, (1, 2, 4, 4), "start-not-shown"),
        (True, (3, 2, 4, 5), "start-not-shown"),
        (True, (1, 3, 2, 4), "start-not-shown"),
        (True, (1, 2, 5, 4), "start-not-shown"),
    ],
)
def test_run_folder_kept_unless_the_start_is_shown(
    linked: bool, times: tuple[int | None, ...], expected: str
) -> None:
    rows = (_row(CLAIM, "CLAIM"),)
    assert _decide().start_proof(linked, *times, rows, CLAIM, "a", "r") == expected


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [("9", "a", "r")],
        [(CLAIM, "b", "r")],
        [(CLAIM, "a", "r"), ("9", "a", "r")],
    ],
)
def test_run_folder_kept_unless_the_record_copy_holds_that_claim_alone(
    rows: list[tuple[str, str, str]],
) -> None:
    record = tuple(_row(s, "CLAIM", lane, run) for s, lane, run in rows)
    assert (
        _decide().start_proof(True, 1, 2, 3, 4, record, CLAIM, "a", "r")
        == "start-not-shown"
    )


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("__pycache__", False, False, False), True),
        ((".mypy_cache", False, False, False), True),
        ((".ruff_cache", False, False, False), True),
        ((".pytest_cache", False, False, False), True),
        (("node_modules", False, False, False), True),
        ((".venv", True, True, False), True),
        (("env", True, False, True), True),
        ((".venv", True, False, False), False),
        ((".venv", False, True, True), False),
        (("build", False, False, False), False),
        (("__pycache__x", False, False, False), False),
    ],
)
def test_run_folder_ends_dropping_only_declared_folders(
    args: tuple[str, bool, bool, bool], expected: bool
) -> None:
    assert _decide().is_disposable_folder(*args) is expected


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("p", False, False, False, False), "keep"),
        (("p", False, True, False, False), "keep"),
        ((".git", True, False, False, False), "own-link"),
        (("e/.git", True, False, False, False), "archived"),
        (("e/x", True, True, False, False), "disposable"),
        (("e/x", True, True, True, True), "head"),
        (("e/x", True, True, True, False), "archived"),
        (("x", True, False, True, True), "head"),
        (("x", True, False, True, False), "archived"),
        (("x", True, False, False, False), "archived"),
    ],
)
def test_run_folder_ends_with_every_file_in_one_class(
    args: tuple[str, bool, bool, bool, bool], expected: str
) -> None:
    assert _decide().classify_entry(*args) == expected


def test_run_folder_kept_on_any_unknown_private_git_name() -> None:
    plain = (
        "HEAD",
        "index",
        "commondir",
        "gitdir",
        "logs/HEAD",
        "ORIG_HEAD",
        "FETCH_HEAD",
        "COMMIT_EDITMSG",
    )
    state = _decide().private_git_state
    assert state(plain) == ""
    assert state(()) == ""
    for name in ("MERGE_HEAD", "logs/refs/x", "index.lock", "modules/s/HEAD", "head"):
        assert state((*plain, name)) == "private-git-state", name


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("dev", "t", ("dev", "main"), True), "t"),
        (("main", "t", ("dev", "main"), True), "t"),
        (("feature", "t", ("dev", "main"), True), None),
        (("dev", "t", ("dev", "main"), False), None),
        ((None, "t", ("dev", "main"), True), None),
        (("dev", None, ("dev", "main"), True), None),
    ],
)
def test_run_folder_kept_history_vouched_only_by_a_protected_tip(
    args: tuple[Any, ...], expected: str | None
) -> None:
    assert _decide().proven_tip(*args) == expected


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("loaded", "inactive", 0, 0, 0, False), ""),
        (("loaded", "failed", 0, 0, 0, True), ""),
        (("not-found", "inactive", 0, 0, 0, True), ""),
        (("not-found", "inactive", 0, 0, 0, False), "stop-not-shown"),
        (("loaded", "active", 0, 0, 0, True), "stop-not-shown"),
        (("loaded", "deactivating", 0, 0, 0, True), "stop-not-shown"),
        ((None, None, 0, 0, 0, True), "stop-not-shown"),
        (("loaded", "inactive", 1, 0, 0, True), "stop-not-shown"),
        (("loaded", "inactive", None, 0, 0, True), "stop-not-shown"),
        (("loaded", "inactive", 0, 1, 0, True), "stop-not-shown"),
        (("loaded", "inactive", 0, None, 0, True), "stop-not-shown"),
    ],
)
def test_run_folder_kept_unless_the_stop_is_shown(
    args: tuple[Any, ...], expected: str
) -> None:
    assert _decide().stop_proof(*args) == expected


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [
        ((False, False, False, False), ""),
        ((True, True, True, True), ""),
        ((True, True, True, False), ""),
        ((False, False, False, True), "archive-in-memory"),
        ((True, False, True, True), "archive-in-memory"),
        ((True, True, False, True), "archive-in-memory"),
        ((False, True, True, True), "archive-in-memory"),
        ((None, False, False, False), "unreadable-archive-place"),
        ((False, False, False, None), "unreadable-archive-place"),
    ],
)
def test_run_folder_kept_when_the_archive_would_not_last(
    kinds: tuple[bool | None, ...], expected: str
) -> None:
    assert _decide().archive_place(*kinds) == expected


def test_run_folder_kept_history_needs_the_owner_of_this_very_job() -> None:
    def record(**changed: str) -> dict[str, object]:
        values = {"job": "j", "repo": "o/n", "ref": "s", "lane": "a", "run": "r"}
        values.update(changed)
        return {
            "spec": {
                "job_id": values["job"],
                "repo": values["repo"],
                "ref": values["ref"],
            },
            "lane": values["lane"],
            "run_id": values["run"],
        }

    accept = _decide().accept_owner
    assert accept(record(), "j", "a", "r", "n", "s") == "o"
    for changed in (
        {"job": "k"},
        {"lane": "b"},
        {"run": "q"},
        {"repo": "o/m"},
        {"ref": "t"},
        {"repo": "n"},
    ):
        assert accept(record(**changed), "j", "a", "r", "n", "s") is None, changed
    assert accept(None, "j", "a", "r", "n", "s") is None
    assert accept(record(job=""), "", "a", "r", "n", "s") is None


@pytest.mark.parametrize(
    ("cgroup", "form"),
    [
        ("/system.slice/ssh.service", "login-session"),
        ("/system.slice/sshd.service", "login-session"),
        ("/user.slice/user-7.slice/session-12.scope", "login-session"),
        ("/user.slice/user-8.slice/session-12.scope", ""),
        ("/user.slice/user-7.slice/user@7.service/init.scope", "user-manager"),
        (
            "/user.slice/user-7.slice/user@7.service/app.slice/gpg-agent.service",
            "gpg-agent-service",
        ),
        ("/user.slice/user-7.slice/user@7.service/app.slice/other.service", ""),
        ("/kubepods.slice/a.slice/cri-containerd-0a1b.scope", "cluster-container"),
        ("/system.slice/cri-containerd-0a1b.scope", ""),
        ("/system.slice/docker-0a1b.scope", "login-server-container"),
        ("/system.slice/docker-0a1b.scope/inner", ""),
        ("/user.slice/system.slice/ssh.service", ""),
    ],
)
def test_run_folder_kept_outside_the_declared_cgroup_forms(
    cgroup: str, form: str
) -> None:
    assert _decide().cgroup_form(cgroup, 7) == form


@pytest.mark.parametrize(
    ("index", "value", "expected"),
    [
        (None, None, "sshd"),
        (0, None, ""),
        (1, None, ""),
        (2, "user-manager", ""),
        (3, (), ""),
        (4, False, ""),
        (5, False, ""),
        (6, True, ""),
        (7, True, ""),
        (8, False, ""),
        (9, "session-1", ""),
    ],
)
def test_run_folder_kept_unless_every_condition_of_the_exception_holds(
    index: int | None, value: Any, expected: str
) -> None:
    args: list[Any] = [
        "sshd",
        "/a/session-1.scope",
        "login-session",
        (("sshd", "login-session"),),
        True,
        True,
        False,
        False,
        True,
        "unit-x",
        False,
    ]
    if index is not None:
        args[index] = value
    assert _decide().admits_unreadable(*args) == expected


@pytest.mark.parametrize(
    ("image", "sources", "clean"),
    [
        ("i/k:1", (), True),
        ("i/k", ("/other",), True),
        ("i/k:1", ("/lab/runs/rx",), True),
        ("reg:5/i/k", (), False),
        ("i/k:1", ("/lab/runs/r",), False),
        ("i/k:1", ("/lab/runs/r/f",), False),
        ("i/k:1", ("/lab",), False),
        ("i/k:1", ("/",), False),
        ("i/k:1", (None,), False),
        ("i/k:1", None, False),
        ("i/kk:1", (), False),
    ],
)
def test_run_folder_kept_unless_the_container_is_clean(
    image: str, sources: tuple[str | None, ...] | None, clean: bool
) -> None:
    answer = {"Id": "c", "Config": {"Image": image}}
    judge = _decide().login_server_clean
    assert judge("c", answer, "i/k", sources, "/lab/runs/r") is clean
    assert judge("d", answer, "i/k", sources, "/lab/runs/r") is False
    assert judge("c", None, "i/k", sources, "/lab/runs/r") is False
