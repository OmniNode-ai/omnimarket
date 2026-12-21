# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide a Slack recipient by exact profile email, never by name alone.

The owner summary direct-messages one person. Slack's user search matches names and handles, so
a search by the whole email often returns nothing; the run then falls back to the email's local
part and then the display name. Those fallbacks only find candidates. The one candidate whose
Slack profile email equals the account email, case aside, is the recipient (the same rule the
reply-check skill applies to its allowlist).

The run records the searches it made, each with the Slack users it got back and the profile email
read for each, and this module decides:

* the steps run in a fixed order, ``email``, ``local_part``, ``display_name``; the first step that
  returns any user is the only one judged, so a later step never rescues an earlier one that found
  people with the wrong email;
* a step's recorded query must be the one its name claims;
* of the judged step's users, those whose profile email equals the account email are kept, counted
  by distinct Slack id. One is the recipient; none, or two and more, is a refusal. A user with no
  profile email never matches;
* the answer names the step that found the recipient, so a status line can say how it was found
  and cannot call a name search an email match.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

STEPS: tuple[str, ...] = ("email", "local_part", "display_name")
METHOD = {
    "email": "email_search",
    "local_part": "local_part_search",
    "display_name": "display_name_search",
}
SLACK_ID_RE = re.compile(r"^[UW][A-Z0-9]{2,}$")
EXIT_RESOLVED = 0
EXIT_REFUSED = 3


class RecordingError(ValueError):
    """The recorded searches are not in the documented shape."""


@dataclass(frozen=True)
class Candidate:
    slack_id: str
    profile_email: str | None


@dataclass(frozen=True)
class Attempt:
    step: str
    query: str
    candidates: tuple[Candidate, ...]


@dataclass(frozen=True)
class Recording:
    linear_email: str
    display_name: str
    attempts: tuple[Attempt, ...]


@dataclass(frozen=True)
class Resolution:
    resolved: bool
    slack_id: str
    step: str
    reason: str
    judged: int
    exact: int

    @property
    def method(self) -> str:
        return METHOD.get(self.step, "none")

    def status_line(self) -> str:
        if self.resolved:
            return (
                f"RECIPIENT resolved method={self.method} verified=profile_email_exact "
                f"slack_id={self.slack_id} candidates={self.judged}"
            )
        return (
            f"RECIPIENT refused reason={self.reason} method_judged={self.method} "
            f"candidates={self.judged} exact_matches={self.exact} send=none"
        )


def _same_email(left: str, right: str) -> bool:
    left, right = left.strip().casefold(), right.strip().casefold()
    return left != "" and left == right


def expected_query(step: str, email: str, display_name: str) -> str:
    if step == "email":
        return email
    if step == "local_part":
        return email.split("@", 1)[0]
    return display_name


def parse_recording(raw: object) -> Recording:
    """Read the recorded searches, refusing any shape the resolver does not document."""
    if not isinstance(raw, dict):
        raise RecordingError("the recording must be a JSON object")
    email = raw.get("linear_email")
    if not isinstance(email, str) or email.count("@") != 1 or email.startswith("@"):
        raise RecordingError("linear_email must be one email address")
    name = raw.get("linear_display_name", "")
    items = raw.get("attempts")
    if not isinstance(name, str) or not isinstance(items, list):
        raise RecordingError("linear_display_name must be text and attempts a list")
    attempts: list[Attempt] = []
    for position, item in enumerate(items):
        if not isinstance(item, dict) or item.get("step") not in STEPS:
            raise RecordingError(
                f"attempt {position}: step must be one of {', '.join(STEPS)}"
            )
        query, found = item.get("query"), item.get("candidates")
        if not isinstance(query, str) or not isinstance(found, list):
            raise RecordingError(
                f"attempt {position}: query must be text and candidates a list"
            )
        candidates: list[Candidate] = []
        for entry in found:
            slack_id = entry.get("slack_id") if isinstance(entry, dict) else None
            profile = entry.get("profile_email") if isinstance(entry, dict) else None
            if not isinstance(slack_id, str) or not SLACK_ID_RE.fullmatch(slack_id):
                raise RecordingError(
                    f"attempt {position}: a candidate slack_id is not a Slack id"
                )
            if profile is not None and not isinstance(profile, str):
                raise RecordingError(
                    f"attempt {position}: profile_email must be text or null"
                )
            candidates.append(Candidate(slack_id, profile or None))
        attempts.append(Attempt(item["step"], query, tuple(candidates)))
    return Recording(email, name, tuple(attempts))


def resolve(recording: Recording) -> Resolution:
    """Judge the first step that returned users; accept only one exact profile-email match."""
    by_step: dict[str, Attempt] = {}
    for attempt in recording.attempts:
        if attempt.step in by_step:
            return Resolution(False, "", attempt.step, "step_recorded_twice", 0, 0)
        by_step[attempt.step] = attempt
    for step in STEPS:
        recorded = by_step.get(step)
        if recorded is None:
            return Resolution(False, "", step, "step_not_recorded", 0, 0)
        attempt = recorded
        want = expected_query(step, recording.linear_email, recording.display_name)
        if not want.strip():
            return Resolution(False, "", step, "nothing_to_search_for", 0, 0)
        if attempt.query.strip().casefold() != want.strip().casefold():
            return Resolution(False, "", step, "query_does_not_match_step", 0, 0)
        found = {c.slack_id for c in attempt.candidates}
        if not found:
            continue
        exact = {
            c.slack_id
            for c in attempt.candidates
            if c.profile_email and _same_email(c.profile_email, recording.linear_email)
        }
        if len(exact) == 1:
            return Resolution(True, next(iter(exact)), step, "", len(found), 1)
        reason = (
            "ambiguous_exact_email"
            if exact
            else "no_candidate_has_the_exact_profile_email"
        )
        return Resolution(False, "", step, reason, len(found), len(exact))
    return Resolution(False, "", STEPS[-1], "no_candidates_from_any_search", 0, 0)


def resolve_file(path: Path) -> tuple[int, str]:
    """Return (exit code, status line) for a recorded-searches file."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        result = resolve(parse_recording(raw))
    except (OSError, ValueError) as exc:
        kind = (
            "recording_unreadable"
            if isinstance(exc, OSError | json.JSONDecodeError)
            else "recording_malformed"
        )
        return (
            EXIT_REFUSED,
            f"RECIPIENT refused reason={kind} method_judged=none send=none",
        )
    return (EXIT_RESOLVED if result.resolved else EXIT_REFUSED), result.status_line()
