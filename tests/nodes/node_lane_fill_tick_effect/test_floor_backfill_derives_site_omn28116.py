"""AC8 (OMN-28116): a ticket with no ``fix-site:`` line gets its site derived from files at the base branch, else it is
parked needs-site.

Each test builds real git clones under a temporary ``OMNI_HOME`` and runs ``main``, the CronJob's own entry, with the
fakes of ``test_floor_backfill``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import _issue, _Lab

pytestmark = pytest.mark.unit

BASELINE = ".onex_ratchets/canonical_file_shape_baseline.txt"
CRITERION = "- [ ] AC1: the change does its thing -- falsifier: pytest"


def _git(clone: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(),
    )


def _commit(clone: Path, subject: str, files: dict[str, str]) -> None:
    for name, body in files.items():
        path = clone / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-q", "-m", subject)
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    clone = tmp_path / "home" / "omnimarket"
    clone.mkdir(parents=True)
    _git(clone, "init", "-q")
    _commit(
        clone,
        "start",
        {
            "src/omnimarket/handlers/named_thing.py": "x = 1\n",
            "src/omnimarket/handlers/old_debt.py": "x = 1\n",
            "src/omnimarket/handlers/only_one_of_these.py": "x = 1\n",
            "src/omnimarket/nodes/node_sample_effect/contract.yaml": "name: n\n",
            BASELINE: "# shrink-only\nsrc/omnimarket/handlers/old_debt.py\n",
        },
    )
    return tmp_path / "home"


def _run(tmp_path: Path, home: Path, *issues: dict[str, Any]) -> _Lab:
    lab = _Lab(tmp_path, list(issues))
    lab.environ = {"OMNI_HOME": str(home)}
    assert lab.run() == 0
    return lab


def _brief(lab: _Lab, number: int) -> str:
    text = lab.queue.document(f"q-sprint-omn-{number}") or ""
    assert text, lab.kept()["floor"]
    return lane_queue.parse_line(text).brief


def _plain(number: int, body: str) -> dict[str, Any]:
    return _issue(number, description=f"{body}\n\n{CRITERION}")


def _site(path: str) -> str:
    return f"fix-site: omnimarket@dev:{path}"


def test_a_path_named_in_the_ticket_text_is_the_site(
    tmp_path: Path, home: Path
) -> None:
    lab = _run(
        tmp_path,
        home,
        _plain(9001, "Fix `src/omnimarket/handlers/named_thing.py` please."),
    )
    assert _site("src/omnimarket/handlers/named_thing.py") in _brief(lab, 9001)


def test_a_commit_citing_the_ticket_gives_the_site_and_the_merged_ack(
    tmp_path: Path, home: Path
) -> None:
    _commit(
        home / "omnimarket",
        "fix(OMN-9002): a change",
        {
            "contracts/OMN-9002.yaml": "a: 1\n",
            "config/test_file_durations.d/a.json": "{}\n",
            "tests/test_cited.py": "x = 1\n",
            "src/omnimarket/handlers/cited.py": "x = 1\n",
        },
    )
    brief = _brief(_run(tmp_path, home, _plain(9002, "no path here")), 9002)
    assert _site("src/omnimarket/handlers/cited.py") in brief
    assert "ticket-state-ack=OMN-9002:merged" in brief


def test_a_named_node_package_is_the_site(tmp_path: Path, home: Path) -> None:
    lab = _run(tmp_path, home, _plain(9003, "node_sample_effect drops a reading"))
    brief = _brief(lab, 9003)
    assert _site("src/omnimarket/nodes/node_sample_effect/contract.yaml") in brief
    assert "ticket-state-ack" not in brief


def test_a_unique_file_name_is_the_site(tmp_path: Path, home: Path) -> None:
    lab = _run(tmp_path, home, _plain(9004, "only_one_of_these.py is wrong"))
    assert _site("src/omnimarket/handlers/only_one_of_these.py") in _brief(lab, 9004)


def test_a_path_absent_at_the_base_parks_the_ticket_needs_site(
    tmp_path: Path, home: Path
) -> None:
    uncommitted = home / "omnimarket" / "src" / "omnimarket" / "uncommitted.py"
    uncommitted.write_text("x = 1\n", encoding="utf-8")
    lab = _run(
        tmp_path,
        home,
        _plain(9005, "see src/omnimarket/uncommitted.py and nothing_here.py"),
    )
    assert lab.lanes() == []
    assert lab.kept()["floor"]["skipped"] == {"needs-site": 1}


def test_a_shrink_only_site_is_skipped_where_another_resolves(
    tmp_path: Path, home: Path
) -> None:
    both = (
        "src/omnimarket/handlers/old_debt.py and src/omnimarket/handlers/named_thing.py"
    )
    lab = _run(
        tmp_path,
        home,
        _plain(9006, both),
        _plain(9007, "src/omnimarket/handlers/old_debt.py"),
    )
    assert _site("src/omnimarket/handlers/named_thing.py") in _brief(lab, 9006)
    assert _site("src/omnimarket/handlers/old_debt.py") in _brief(lab, 9007)


def test_only_a_criterion_with_a_falsifier_is_quoted(
    tmp_path: Path, home: Path
) -> None:
    description = (
        f"{_site('src/omnimarket/handlers/named_thing.py')}\n\n"
        "- [ ] AC1: it reads well\n"
        "- [ ] AC2: the change does its thing -- falsifier: pytest"
    )
    lab = _run(tmp_path, home, _issue(9008, description=description))
    brief = _brief(lab, 9008)
    assert "> AC2: the change does its thing" in brief
    assert "AC1" not in brief


def test_a_test_only_commit_is_not_a_merged_change(tmp_path: Path, home: Path) -> None:
    _commit(home / "omnimarket", "test(OMN-9009): cover it", {"tests/test_a.py": "x\n"})
    lab = _run(
        tmp_path,
        home,
        _plain(9009, "src/omnimarket/handlers/named_thing.py"),
    )
    assert "ticket-state-ack" not in _brief(lab, 9009)


def test_the_sources_are_tried_in_the_criterion_order(
    tmp_path: Path, home: Path
) -> None:
    for ticket in ("OMN-9010", "OMN-9011"):
        _commit(
            home / "omnimarket",
            f"fix({ticket}): a change",
            {f"src/omnimarket/handlers/cited_{ticket[-4:]}.py": "x = 1\n"},
        )
    later = "node_sample_effect and only_one_of_these.py"
    lab = _run(
        tmp_path,
        home,
        _plain(9010, f"src/omnimarket/handlers/named_thing.py {later}"),
        _plain(9011, later),
        _plain(9012, "only_one_of_these.py and node_sample_effect"),
    )
    assert _site("src/omnimarket/handlers/named_thing.py") in _brief(lab, 9010)
    assert _site("src/omnimarket/handlers/cited_9011.py") in _brief(lab, 9011)
    node = "src/omnimarket/nodes/node_sample_effect/contract.yaml"
    assert _site(node) in _brief(lab, 9012)


def test_a_derived_line_quotes_only_checkbox_criteria(
    tmp_path: Path, home: Path
) -> None:
    """OMN-28003 AC7: the brief check compares a quote with the checkbox lines alone, so a plain repeat is left out."""
    body = (
        f"{_site('src/omnimarket/handlers/named_thing.py')}\n\n{CRITERION}\n"
        "\n## Bindings\n\nAC1: `the change` does its thing -- falsifier: f at a commit"
    )
    lab = _run(tmp_path, home, _issue(1, description=body))
    quoted = [line for line in _brief(lab, 1).splitlines() if line.startswith("> ")]
    assert quoted == [f"> {CRITERION.removeprefix('- [ ] ')}"]


def test_fill_line_site_declared_but_absent_at_base_is_derived_instead(
    tmp_path: Path, home: Path
) -> None:
    body = (
        f"{_site('src/omnimarket/handlers/absent.py')}\n\n"
        "Fix `src/omnimarket/handlers/named_thing.py` please."
    )
    brief = _brief(_run(tmp_path, home, _plain(9011, body)), 9011)
    assert _site("src/omnimarket/handlers/named_thing.py") in brief
    assert "fix-site: omnimarket@dev:src/omnimarket/handlers/absent.py" not in [
        line for line in brief.splitlines() if not line.startswith(">")
    ]


def test_fill_line_site_parked_when_only_the_declared_path_is_absent_at_base(
    tmp_path: Path, home: Path
) -> None:
    lab = _run(tmp_path, home, _plain(9012, _site("src/omnimarket/handlers/absent.py")))
    assert not lab.queue.document("q-sprint-omn-9012")
    assert lab.kept()["floor"]["skipped"]["needs-site"] == 1


def test_fill_line_site_declared_at_a_base_not_read_is_kept(
    tmp_path: Path, home: Path
) -> None:
    declared = "fix-site: omnimarket@main:src/omnimarket/handlers/absent.py"
    assert declared in _brief(_run(tmp_path, home, _plain(9013, declared)), 9013)
