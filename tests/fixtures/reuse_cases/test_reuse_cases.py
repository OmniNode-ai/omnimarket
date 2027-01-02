# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The frozen set of real duplicate parts, checked against this repository's history.

``cases.json`` judges a search for existing parts. This check reads every commit a
case names and refuses a case that does not hold there. A commit that cannot be
read is a failure, never a skip: a depth-1 checkout obtains the named commit from
``origin`` first, and reports it when that does not work.
"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
CASES_FILE = Path(__file__).with_name("cases.json")
RECORDED_DIGEST = "974d8e42f0189f48ea55d6a48043795638ef9c10ac104919557387fff67ce66a"
_SET: dict[str, Any] = json.loads(CASES_FILE.read_text(encoding="utf-8"))
_GIT_LOCATION_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}
    return subprocess.run(
        ["git", "-C", str(ROOT), *args],
        capture_output=True,
        text=True,
        errors="replace",
        env=env,
        check=False,
    )


def _readable(sha: str) -> bool:
    """Whether the commit and its tree are here, obtaining them in a shallow checkout."""
    probe = ("cat-file", "-e", f"{sha}^{{tree}}")
    if _git(*probe).returncode == 0:
        return True
    if _git("rev-parse", "--is-shallow-repository").stdout.strip() != "true":
        return False
    common = ROOT / _git("rev-parse", "--git-common-dir").stdout.strip()
    with (common / "reuse-cases-fetch.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if _git(*probe).returncode != 0:
            _git("fetch", "--quiet", "--no-tags", "--depth=1", "origin", sha)
    return _git(*probe).returncode == 0


def _first_parent(sha: str) -> str:
    # The raw object keeps its parent lines in a shallow checkout; rev-parse does not.
    for line in _git("cat-file", "commit", sha).stdout.splitlines():
        if line.startswith("parent "):
            return line.split()[1]
    return ""


def _message(sha: str) -> str:
    return _git("cat-file", "commit", sha).stdout.partition("\n\n")[2]


def _written_at(sha: str) -> int:
    for line in _git("cat-file", "commit", sha).stdout.splitlines():
        if line.startswith("committer "):
            return int(line.split()[-2])
    raise ValueError(f"no committer line in {sha}")


def _exists(sha: str, path: str) -> bool:
    return _git("cat-file", "-e", f"{sha}:{path}").returncode == 0


def _holds(sha: str, path: str, symbol: str) -> bool:
    """Whether ``symbol`` stands as a word in the file or folder ``path`` at ``sha``."""
    found = _git("grep", "-q", "-F", "-w", "-e", symbol, sha, "--", path)
    return found.returncode == 0


def _grep(sha: str, pattern: str, paths: list[str]) -> set[str]:
    out = _git("grep", "-l", "-i", "-E", "-e", pattern, sha, "--", *paths).stdout
    return {line.split(":", 1)[1] for line in out.splitlines()}


def wish_problems(
    *,
    wish: str,
    message: str,
    names: tuple[str, ...],
    known_from: str | None,
    written: int,
    landed: int,
) -> list[str]:
    def _norm(text: str) -> str:
        return " ".join(text.split()).casefold()

    norm_wish = _norm(wish)
    norm_message = _norm(message)
    problems: list[str] = []
    if len(norm_wish.split()) < 5:
        problems.append("the wish is too short to search with")
    if norm_wish not in norm_message:
        problems.append("the wish is not in the commit message")

    def _named(text: str) -> str:
        return " ".join(_norm(text).replace("_", " ").replace("-", " ").split())

    norm_named_wish = _named(wish)
    if any(_named(name) and _named(name) in norm_named_wish for name in names):
        problems.append("the wish names the part")
    if known_from is not None:
        norm_known = _norm(known_from)
        known_pos = norm_message.find(norm_known)
        if known_pos == -1 or norm_message.find(norm_wish) >= known_pos:
            problems.append("the wish was written after the part was known")
    if written > landed:
        problems.append("the wish is newer than the duplicate")
    return problems


def _unreadable(case: dict[str, Any], keys: tuple[str, ...]) -> list[str]:
    return [
        f"{case['id']}: {key} commit cannot be read: {case[key]}"
        for key in keys
        if not _readable(case[key])
    ]


def duplicate_problems(case: dict[str, Any]) -> list[str]:
    """Why one duplicate case does not hold in history; empty when it holds."""
    unread = _unreadable(case, ("before", "landed", "wish_commit", "source"))
    if unread:
        return unread
    before, landed, part = case["before"], case["landed"], case["part"]
    problems = []
    if _first_parent(landed) != before:
        problems.append("before is not the last commit before the duplicate landed")
    node_contract = f"src/omnimarket/nodes/{part['node']}/contract.yaml"
    if not _exists(before, node_contract):
        problems.append("the part's node did not exist at the commit")
    if not _holds(before, part["path"], part["symbol"]):
        problems.append("the part did not exist at the commit")
    duplicate = case["duplicate"]
    if duplicate and any(
        _holds(sha, duplicate["path"], duplicate["symbol"]) for sha in (before, landed)
    ):
        problems.append("the duplicate stands at the commit")
    if case["form"] == "planned_not_built":
        added = _git(
            "diff", "--name-only", "--diff-filter=A", before, landed, "--", "src"
        ).stdout.splitlines()
        if [path for path in added if "/tests/" not in path]:
            problems.append("a part recorded as never built added source files")
    if case["known_from"] not in " ".join(_message(case["source"]).split()):
        problems.append("the source does not record that the part was known")
    problems += wish_problems(
        wish=case["wish"],
        message=_message(case["wish_commit"]),
        names=(part["node"].removeprefix("node_"), part["symbol"]),
        known_from=case["known_from"]
        if case["wish_commit"] == case["source"]
        else None,
        written=_written_at(case["wish_commit"]),
        landed=_written_at(landed),
    )
    return [f"{case['id']}: {problem}" for problem in problems]


def nothing_served_problems(case: dict[str, Any]) -> list[str]:
    """Why one wish recorded as unserved does not hold in history."""
    unread = _unreadable(case, ("before", "landed", "wish_commit"))
    if unread:
        return unread
    before, landed, search = case["before"], case["landed"], case["search"]
    problems = []
    if _first_parent(landed) != before:
        problems.append("before is not the commit just before the part was built")
    if _exists(before, case["built_path"]) or not _exists(landed, case["built_path"]):
        problems.append("the part built for the wish is not new at that commit")
    hits = _grep(before, search["pattern"], search["paths"])
    if hits != set(search["hits"]) or not all(search["hits"].values()):
        problems.append(
            f"the search does not return exactly the files read: {sorted(hits)}"
        )
    after = _grep(landed, search["pattern"], search["paths"])
    if not any(path.startswith(case["built_path"] + "/") for path in after):
        problems.append("the search cannot find the part once it exists")
    problems += wish_problems(
        wish=case["wish"],
        message=_message(case["wish_commit"]),
        names=(case["built_node"].removeprefix("node_"),),
        known_from=None,
        written=_written_at(case["wish_commit"]),
        landed=_written_at(landed),
    )
    return [f"{case['id']}: {problem}" for problem in problems]


def digest_problems(content: bytes) -> list[str]:
    digest = hashlib.sha256(content).hexdigest()
    if digest == RECORDED_DIGEST:
        return []
    return [f"the set was changed: digest {digest}, recorded {RECORDED_DIGEST}"]


def _case(case_id: str) -> dict[str, Any]:
    return copy.deepcopy(next(c for c in _SET["cases"] if c["id"] == case_id))


@pytest.mark.parametrize("case", _SET["cases"], ids=lambda c: c["id"])
def test_part_existed_before_each_duplicate(case: dict[str, Any]) -> None:
    assert duplicate_problems(case) == []


def test_part_existed_before_refuses_a_part_that_did_not_exist() -> None:
    case = _case("D1")
    earlier = "eea85bbec52428d236907ed6fbca608328feb6e7"  # the commit before the flush node was added
    assert _readable(earlier)
    case["before"] = earlier
    assert "D1: the part did not exist at the commit" in duplicate_problems(case)


def test_part_existed_before_refuses_a_duplicate_already_there() -> None:
    case = _case("D1")
    case["duplicate"] = {key: case["part"][key] for key in ("path", "symbol")}
    assert "D1: the duplicate stands at the commit" in duplicate_problems(case)


def test_part_existed_before_refuses_a_wish_written_after() -> None:
    case = _case("D1")
    case["wish"] = (
        "the pull request added a second outbox flush (handler, route, models, "
        "publisher) to the provision node"
    )
    assert "D1: the wish was written after the part was known" in duplicate_problems(
        case
    )


def test_part_existed_before_refuses_a_commit_that_cannot_be_read() -> None:
    case = _case("D1")
    case["before"] = "0" * 40
    assert duplicate_problems(case) == [f"D1: before commit cannot be read: {'0' * 40}"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"wish": "flush the outbox rows"}, "the wish is too short to search with"),
        (
            {"wish": "a wish nobody ever wrote down"},
            "the wish is not in the commit message",
        ),
        ({"names": ("outbox row",)}, "the wish names the part"),
        ({"written": 11}, "the wish is newer than the duplicate"),
        (
            {"known_from": "Cause: known"},
            "the wish was written after the part was known",
        ),
    ],
)
def test_part_existed_before_wish_rule(change: dict[str, Any], expected: str) -> None:
    good: dict[str, Any] = {
        "wish": "Publish each unpublished outbox_row once",
        "message": "title\n\nPublish each unpublished\noutbox_row once.\n",
        "names": ("tenant_outbox_flush",),
        "known_from": None,
        "written": 10,
        "landed": 10,
    }
    assert wish_problems(**good) == []
    bad = good | change
    if "known_from" in change:
        bad["message"] = "Cause: known\n\n" + good["message"]
    if "wish" in change and expected == "the wish is too short to search with":
        bad["message"] = change["wish"]
    assert wish_problems(**bad) == [expected]


@pytest.mark.parametrize("case", _SET["nothing_served"], ids=lambda c: c["id"])
def test_nothing_served_it_each_wish(case: dict[str, Any]) -> None:
    assert nothing_served_problems(case) == []


def test_nothing_served_it_refuses_a_search_with_an_unread_find() -> None:
    case = copy.deepcopy(_SET["nothing_served"][0])
    case["search"]["hits"].popitem()
    assert any("files read" in p for p in nothing_served_problems(case))


def test_nothing_served_it_counts_every_candidate_read() -> None:
    record = _SET["collection"]
    left_out = record["rejected"] + record["dropped_at_second_reading"]
    assert record["candidates_read"] == len(_SET["cases"]) + len(left_out)
    assert all(entry["reason"] for entry in left_out)
    assert len({entry["source"] for entry in left_out}) == len(left_out)
    assert not {entry["source"] for entry in left_out} & {
        case["source"] for case in _SET["cases"]
    }
    assert len(_SET["nothing_served"]) >= len(_SET["cases"]) // 2


def test_changed_set_is_refused() -> None:
    content = CASES_FILE.read_bytes()
    assert digest_problems(content) == []
    assert digest_problems(content.replace(b"D1", b"D9", 1)) != []
    assert digest_problems(content + b"\n") != []
