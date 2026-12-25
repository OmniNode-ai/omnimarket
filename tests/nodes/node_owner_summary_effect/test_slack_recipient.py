# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The owner summary's recipient command: an exact profile email decides, never a name.

The recordings under fixtures/slack_recipient are the searches a run makes, scrubbed to
placeholder ids and addresses. The case that matters is the reported one: the whole-email search
returned nothing and the only candidate came from the display name.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers import owner_summary_recipient as sr
from omnimarket.nodes.node_owner_summary_effect.__main__ import main

pytestmark = pytest.mark.unit
FIXTURES = Path(__file__).parent / "fixtures" / "slack_recipient"


def _load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text())
    return data


def _resolve(name: str) -> sr.Resolution:
    return sr.resolve(sr.parse_recording(_load(name)))


def test_name_only_candidate_is_refused_when_the_email_search_returned_nothing() -> (
    None
):
    result = _resolve("email_empty_name_only")
    assert not result.resolved
    assert result.slack_id == ""
    assert result.reason == "no_candidate_has_the_exact_profile_email"
    assert result.method == "display_name_search"


def test_name_only_candidate_with_another_profile_email_is_refused() -> None:
    assert _resolve("email_empty_name_other_email").reason == (
        "no_candidate_has_the_exact_profile_email"
    )


def test_two_users_with_the_exact_email_are_ambiguous_and_refused() -> None:
    result = _resolve("email_empty_name_two_exact")
    assert not result.resolved
    assert (result.reason, result.exact) == ("ambiguous_exact_email", 2)


def test_the_first_step_with_candidates_is_the_only_one_judged() -> None:
    result = _resolve("local_part_wrong_email_then_name")
    assert not result.resolved
    assert result.method == "local_part_search"


def test_method_names_a_display_name_find_and_never_calls_it_an_email_search() -> None:
    result = _resolve("email_empty_display_name_exact")
    assert result.resolved
    assert result.slack_id == "U0AAAA111"
    line = result.status_line()
    assert "method=display_name_search" in line
    assert "verified=profile_email_exact" in line
    assert "method=email_search" not in line


def test_method_is_email_search_when_the_whole_email_search_found_the_user() -> None:
    assert "method=email_search" in _resolve("email_search_exact").status_line()


def test_a_step_that_was_not_recorded_is_refused_not_assumed_empty() -> None:
    recording = _load("email_empty_display_name_exact")
    recording["attempts"] = recording["attempts"][:1]
    assert sr.resolve(sr.parse_recording(recording)).reason == "step_not_recorded"


def test_a_step_whose_query_is_not_the_one_it_names_is_refused() -> None:
    recording = _load("email_empty_display_name_exact")
    recording["attempts"][2]["query"] = "Someone Else"
    assert (
        sr.resolve(sr.parse_recording(recording)).reason == "query_does_not_match_step"
    )


def test_a_candidate_that_is_not_a_slack_id_is_a_bad_recording() -> None:
    recording = _load("email_search_exact")
    recording["attempts"][0]["candidates"][0]["slack_id"] = "owner@example.test"
    with pytest.raises(sr.RecordingError):
        sr.parse_recording(recording)


def test_the_command_prints_the_status_line_and_exits_3_on_a_refusal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(
        ["recipient", "--attempts", str(FIXTURES / "email_empty_name_only.json")]
    )
    assert code == sr.EXIT_REFUSED
    out = capsys.readouterr().out
    assert out.startswith(
        "RECIPIENT refused reason=no_candidate_has_the_exact_profile_email"
    )
    assert "send=none" in out


def test_the_command_exits_0_and_names_the_method_when_resolved(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(
        [
            "recipient",
            "--attempts",
            str(FIXTURES / "email_empty_display_name_exact.json"),
        ]
    )
    assert code == sr.EXIT_RESOLVED
    assert capsys.readouterr().out.startswith(
        "RECIPIENT resolved method=display_name_search verified=profile_email_exact slack_id=U0AAAA111"
    )


def test_the_command_refuses_an_unreadable_or_malformed_recording(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        main(["recipient", "--attempts", str(tmp_path / "none.json")])
        == sr.EXIT_REFUSED
    )
    assert "reason=recording_unreadable" in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text("[1]")
    assert main(["recipient", "--attempts", str(bad)]) == sr.EXIT_REFUSED
    assert "reason=recording_malformed" in capsys.readouterr().out
