# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Unit and CLI coverage for the plain-language standup draft gate (OMN-26999: the Milestone lead)."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import asdict
from datetime import date
from io import BytesIO, TextIOWrapper
from pathlib import Path

import pytest

from omnimarket.nodes.node_standup_draft_check_compute.__main__ import main
from omnimarket.nodes.node_standup_draft_check_compute.handlers.handler_standup_draft_check import (
    JARGON_WORDS,
    PREAMBLE_OPENERS,
    HandlerStandupDraftCheck,
    check,
    jargon_found,
    m4_delegation_warnings,
    milestone_warnings,
    visible_text,
)
from omnimarket.nodes.node_standup_draft_check_compute.models import (
    ModelStandupDraftCheckRequest,
    ModelStandupDraftCheckResult,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"
REFERENCE = (FIXTURES / "pass_reference.md").read_text(encoding="utf-8")


M4_LINE = "M4 delegation: 8 of 9 checks pass as of the 14:00 UTC scheduled run; one check has failed since Oct 8."


MILESTONE_LINE = (
    "Milestone: Cloud dev working. It does not work yet: the sign-in page loads, but the gateway cannot reach its "
    "database, so nobody can send work; the database connection fix is in review."
)


THEMES = (
    "*Reliability:* Delegation no longer stalls when the message service restarts. (about 6 changes)\n"
    "*Speed of shipping:* Approved changes reach users sooner. (about 9 changes)"
)


CURRENT_MILESTONE = {
    "configured": True,
    "name": "Cloud dev working",
    "overall": "fails",
    "steps": [],
    "date": {"source": "ledger_ruling", "ref": "cloud-dev-working", "value": ""},
}
MILESTONE_WORK = {
    "read": True,
    "linked_changes": 14,
    "merged_total": 60,
    "linked_tickets": {},
}
MILESTONE_WARNING = "STANDUP-CHECK WARN milestone transition absent from draft: C90"


M4_WARNING = "STANDUP-CHECK WARN no sentence on where M4 delegation stands"


def draft(
    headline: str | None = None,
    themes: str = THEMES,
    blocked: str = "Still blocked: nothing.",
    milestone: str = MILESTONE_LINE,
) -> str:
    """A valid message whose parts a test replaces one at a time; `headline` replaces the whole lead line."""
    lead = milestone if headline is None else headline
    body = f"{lead}\n\n" + (f"{themes}\n\n" if themes else "")
    return f"{body}{M4_LINE}\n\n{blocked}\n"


def rule_ids(text: str) -> list[str]:
    """Return just the violated rule IDs, in order, for focused assertions."""
    return [finding.rule for finding in check(text).findings]


def cli(*args: str, text: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run the node CLI without writing Python bytecode."""
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "omnimarket.nodes.node_standup_draft_check_compute",
            *args,
        ],
        input=text,
        capture_output=True,
        text=True,
        check=False,
    )


def test_reference_passes() -> None:
    """The unmodified reference passes with its exact metrics."""
    result = check(REFERENCE)
    assert result.ok
    assert not result.findings
    assert result.words <= 200
    assert (result.themes, result.links, result.refs) == (3, 1, 1)
    output = cli(text=REFERENCE)
    assert output.returncode == 0
    assert not output.stderr
    assert (
        output.stdout
        == f"STANDUP-CHECK OK words={result.words} themes=3 links=1 refs=1\n"
    )


def test_pr_list_fixture_fails() -> None:
    """The legacy PR and ticket lists fail every rule that applies to a list."""
    output = cli(text=(FIXTURES / "fail_pr_list.md").read_text(encoding="utf-8"))
    assert output.returncode == 1
    assert not output.stdout
    findings = output.stderr.splitlines()
    rules = {line.split(":", 1)[0].removeprefix("FAIL ") for line in findings[:-1]}
    assert {
        "first-sentence",
        "milestone-line",
        "still-blocked",
        "ref-list",
        "refs",
    } <= rules
    assert all(line.startswith("FAIL ") for line in findings[:-1])
    assert findings[-1].startswith("STANDUP-CHECK FAIL words=")


def test_previous_internal_voice_fails_on_jargon_and_shape() -> None:
    """The report that prompted the format fails: no groups, internal words, ids."""
    result = check((FIXTURES / "fail_internal_voice.md").read_text("utf-8"))
    rules = [finding.rule for finding in result.findings]
    assert "milestone-line" in rules
    assert "jargon" in rules
    assert "refs-in-body" not in rules
    message = next(f.message for f in result.findings if f.rule == "jargon")
    for word in ("controller", "ledger", "PRs", "lane", "ulimit", "criterion id 'C28'"):
        assert word in message


@pytest.mark.parametrize("count", [200, 201])
def test_word_boundary(count: int) -> None:
    """Exactly 200 words passes while 201 triggers the word rule."""
    base = check(REFERENCE).words
    text = REFERENCE.replace("\n\n", " " + "extra " * (count - base) + "\n\n", 1)
    result = check(text)
    assert result.words == count
    assert result.ok == (count == 200)
    if count == 201:
        assert result.findings[0].message.startswith("201 words, limit 200")


@pytest.mark.parametrize("count", [3, 4])
def test_link_boundary(count: int) -> None:
    """Three links pass while four trigger only the link rule."""
    forms = [
        "<https://example.test/a|context>",
        "[context](https://example.test/c)",
        "https://example.test/d",
        "<https://example.test/f|more context>",
    ]
    result = check(draft(blocked="Still blocked: " + " ".join(forms[:count])))
    assert result.links == count
    assert result.ok == (count == 3)
    assert rule_ids(draft(blocked="Still blocked: " + " ".join(forms))) == ["links"]


@pytest.mark.parametrize("count", [2, 3])
def test_reference_boundary(count: int) -> None:
    """Two references in the last paragraph pass; a third trips only the limit."""
    refs = ["OMN-9001", "alpha#102", "https://example.test/alpha/pull/103"]
    result = check(draft(blocked="Still blocked: " + " ".join(refs[:count])))
    assert result.refs == count
    assert result.ok == (count == 2)
    assert rule_ids(draft(blocked="Still blocked: " + " ".join(refs))) == ["refs"]


@pytest.mark.parametrize(
    "ref", ["OMN-9001", "alpha#101", "#101", "https://example.test/a/pull/101"]
)
def test_reference_above_the_blocked_paragraph_fails(ref: str) -> None:
    """A ticket or pull request reference belongs only where someone must act."""
    assert rule_ids(draft(milestone=MILESTONE_LINE + f" ({ref})")) == ["refs-in-body"]
    themed = THEMES.replace("restarts.", f"restarts ({ref}).")
    assert rule_ids(draft(themes=themed)) == ["refs-in-body"]


def test_reference_deduplication() -> None:
    """A ticket id and its Linear link, or a pull request token and its link, count once."""
    body = (
        "Still blocked: OMN-9001 <https://linear.app/example/issue/OMN-9001/retries|OMN-9001> "
        "[alpha#101](https://example.test/alpha/pull/101) alpha#101 "
        "<https://example.test/beta/issues/101|#101>"
    )
    result = check(draft(blocked=body))
    assert result.ok
    assert result.refs == 2
    assert result.links == 3
    assert check(draft(blocked="Still blocked: alpha#101 OMN-9001 OMN-9002")).refs == 3


def test_long_link_labels_and_raw_urls() -> None:
    """Long destinations never inflate visible word counts."""
    base = check(REFERENCE).words
    url = "https://example.test/" + "a" * 99
    linked = REFERENCE.replace("Users can now", f"<{url}|Users can now>", 1)
    raw = REFERENCE.replace("Users can now", url, 1)
    assert check(linked).words == base
    assert check(raw).words == base - 2


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("<https://example.test/a|two words>", 2),
        ("<https://example.test/a>", 1),
        ("<@U1|operator>", 1),
        ("<#C1|channel>", 1),
        ("[two words](url)", 2),
        ("https://example.test/a", 1),
        ("*word* _word_ ~word~ >word", 4),
        ("- • ◦ \u2013 — * _ ~ > `", 0),
    ],
)
def test_visible_words(text: str, count: int) -> None:
    """Visible conversion handles links, mentions, markup, and empty glyphs."""
    assert len(visible_text(text).split()) == count
    assert check(text).words == count


@pytest.mark.parametrize("opener", PREAMBLE_OPENERS)
def test_preamble_openers(opener: str) -> None:
    """Each preamble opener fails with a message naming that opener."""
    result = check(draft(headline=f"> *{opener.upper()}* investigated retries."))
    finding = next(f for f in result.findings if f.rule == "first-sentence")
    assert repr(opener) in finding.message
    assert "claim of change" in finding.message


@pytest.mark.parametrize(
    "sentence",
    [
        "Standup reports now share one format.",
        "Today, deploys work again.",
        "Yesterday, the queue drained for the first time.",
        "Retry failures now produce receipts!",
        "Nothing new for users to try yet; 42 changes shipped and 50 more are in review.",
    ],
)
def test_change_claims(sentence: str) -> None:
    """Concrete claims pass the first sentence rule."""
    assert "first-sentence" not in rule_ids(draft(headline=sentence))


@pytest.mark.parametrize(
    "heading", ["Today I", "Yesterday I", "Worked on", "My status", "Standup:"]
)
def test_preamble_headings_still_fail(heading: str) -> None:
    """First-person and status headings stay rejected."""
    assert "first-sentence" in rule_ids(draft(headline=f"{heading} deploys."))


@pytest.mark.parametrize(
    "ending",
    ["Still blocked: nothing.", "*Still blocked:* nothing.", "still blocked: none."],
)
def test_blocker_formatting(ending: str) -> None:
    """Bold and lowercase blocker prefixes pass the final paragraph rule."""
    assert check(draft(blocked=ending)).ok


def test_single_newline_paragraphs_pass() -> None:
    """A status pasted with single newlines between its paragraphs is the same message."""
    text = REFERENCE.replace("\n\n", "\n")
    assert "\n\n" not in text
    assert check(text).ok


def test_blockers_must_be_final() -> None:
    """An earlier blocker paragraph cannot satisfy the final paragraph rule."""
    text = draft(blocked="Still blocked: retries.\n\nThe operator will investigate.")
    assert rule_ids(text) == ["still-blocked"]
    single = draft(blocked="Still blocked: retries.").rstrip() + "\n\nMore prose."
    assert rule_ids(single) == ["still-blocked"]


@pytest.mark.parametrize("text", ["", "* • >", "Still blocked: none."])
def test_empty_or_blocker_first_sentence(text: str) -> None:
    """Empty openers and a blocker-only paragraph fail the change claim rule."""
    assert "first-sentence" in rule_ids(text)


@pytest.mark.parametrize(
    "marker", ["-", "*", "+", "•", "◦", "\u2013", "—", "1.", "2)", "> -"]
)
def test_reference_list_markers(marker: str) -> None:
    """Every supported list marker rejects ticket references with raw line numbers."""
    text = f"Deploys work again.\n\n  {marker} OMN-9001 — Retry coverage\n\nStill blocked: none."
    findings = check(text).findings
    assert "ref-list" in {f.rule for f in findings}
    assert next(f for f in findings if f.rule == "ref-list").message.startswith(
        "line 3 is a list"
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://example.test/alpha/pull/42",
        "https://example.test/alpha/issues/42",
        "https://linear.app/example/issue/OMN-9001/retries",
    ],
)
def test_list_link_url_is_checked(url: str) -> None:
    """A list link with plain prose still fails when its destination is a reference."""
    assert "ref-list" in rule_ids(
        draft(headline=f"Deploys work.\n- <{url}|retry context>")
    )


@pytest.mark.parametrize(
    ("labels", "ok"), [(0, True), (1, True), (2, True), (5, True), (6, False)]
)
def test_group_count_bounds(labels: int, ok: bool) -> None:
    """None (a day when nothing moved on the milestone) to five groups pass; a list of six does not."""
    themes = "\n".join(
        f"*Group {n}:* It improved. (about {n} changes)" for n in range(1, labels + 1)
    )
    assert check(draft(themes=themes)).ok == ok
    if not ok:
        assert "themes" in rule_ids(draft(themes=themes))


def test_a_flat_list_of_changes_is_not_grouping() -> None:
    """Prose and bullets with no bold label are not themes."""
    flat_list = "- Retries improved.\n- Receipts are readable."
    assert check(draft(themes=flat_list)).themes == 0


def test_theme_marker_and_label_forms() -> None:
    """A bullet before the label, and a colon inside or outside the bold, both count."""
    themes = "• *Reliability:* It improved. (about 3 changes)\n*Cost*: It fell. (roughly 4 small fixes)"
    result = check(draft(themes=themes))
    assert result.ok
    assert result.themes == 2


def test_blocked_and_m4_lines_are_never_themes() -> None:
    """A bolded blocker or delegation line does not add a theme."""
    text = draft(blocked="*Still blocked:* nothing.").replace(
        "M4 delegation:", "*M4 delegation:*"
    )
    result = check(text)
    assert result.themes == 2
    assert result.ok


@pytest.mark.parametrize(
    "line",
    ["*Reliability:* It improved.", "*Reliability:* It improved a lot (many changes)."],
)
def test_every_theme_needs_a_rough_count(line: str) -> None:
    """A theme with no number of changes names the line to fix."""
    findings = check(
        draft(themes=f"{line}\n*Cost:* It fell. (about 2 changes)")
    ).findings
    assert [f.rule for f in findings] == ["theme-count"]
    assert "line 3 ('Reliability')" in findings[0].message


@pytest.mark.parametrize(
    "count",
    [
        "about 12 changes",
        "roughly 9 small fixes",
        "3 updates",
        "1 change",
        "about 1,200 improvements",
    ],
)
def test_rough_count_forms(count: str) -> None:
    """The count phrases a writer naturally uses all pass."""
    assert check(
        draft(themes=f"*Alpha:* It improved. ({count})\n*Beta:* It fell. ({count})")
    ).ok


def test_theme_is_one_outcome_sentence() -> None:
    """A theme past 40 words or two sentences fails; the count is not a sentence."""
    second = "\n*Cost:* It fell. (about 2 changes)"
    three = "*Reliability:* " + "It improved. " * 3 + "(about 4 changes)"
    assert "theme-long" in rule_ids(draft(themes=three + second))
    wordy = "*Reliability:* " + "word " * 40 + "(about 4 changes)"
    assert "theme-long" in rule_ids(draft(themes=wordy + second))
    two = "*Reliability:* It improved. Services reconnect alone. (about 4 changes)"
    assert "theme-long" not in rule_ids(draft(themes=two + second))


def test_message_cannot_open_with_a_theme() -> None:
    """The first block is one plain headline sentence, not a themed line."""
    text = f"{THEMES}\n\n{M4_LINE}\n\nStill blocked: nothing.\n"
    assert "headline" in rule_ids(text)


@pytest.mark.parametrize("word", JARGON_WORDS)
def test_each_banned_word_fails_in_a_theme(word: str) -> None:
    """Every word of the list is refused, in any case, naming the word."""
    themes = THEMES.replace("Approved changes", f"The {word.upper()} thing")
    result = check(draft(themes=themes))
    message = next(f.message for f in result.findings if f.rule == "jargon")
    assert word in message


def test_banned_word_list_covers_the_objections() -> None:
    """The list names at least the words the operator and the cofounder objected to."""
    words = set(JARGON_WORDS)
    assert {
        "lane",
        "lanes",
        "controller",
        "ledger",
        "CI",
        "hooks",
        "pytest",
        "guard",
    } <= words
    assert {
        "flake",
        "crash-loop",
        "restart count",
        "pull request",
        "merge",
        "PRs",
    } <= words


@pytest.mark.parametrize(
    "plain",
    [
        "The guardian watched the emergence of flaky-free ledgers.",
        "Specifically, the pytester plugin is unrelated.",
        "A commitment was made and the train carried on.",
        "Services reconnect and recover on their own.",
    ],
)
def test_whole_words_only(plain: str) -> None:
    """Substrings of other words never match."""
    assert jargon_found(plain) == []


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("Criterion C28 is red.", "criterion id"),
        ("The `run` is quick.", "code mark"),
        ("It reads standup_check.py.", "file name"),
        ("The node_dispatch_port is up.", "identifier"),
        ("It takes --result-only now.", "command flag"),
    ],
)
def test_code_and_internal_id_shapes_fail(text: str, label: str) -> None:
    """Criterion ids, code marks, file names, snake_case names and flags are refused."""
    assert any(found.startswith(label) for found in jargon_found(text))
    assert "jargon" in rule_ids(draft(headline=text))


def test_banned_words_are_caught_in_the_last_paragraph_and_the_m4_line() -> None:
    """The ban covers the whole message, not only the themes."""
    assert "jargon" in rule_ids(draft(blocked="Still blocked: the controller is down."))
    assert "jargon" in rule_ids(draft().replace("checks pass", "CI checks pass"))


def test_m4_is_not_banned() -> None:
    """The milestone name the cofounder uses stays allowed."""
    assert jargon_found("M4 delegation: 8 of 9 checks pass.") == []


def test_all_findings_in_rule_order() -> None:
    """All violations appear together in the specified rule order."""
    text = (
        "Today I investigated the ledger. "
        + "extra " * 201
        + "\n- OMN-9001 OMN-9002 OMN-9003\n"
    )
    text += " ".join(f"https://example.test/{number}" for number in range(4))
    assert rule_ids(text) == [
        "words",
        "first-sentence",
        "still-blocked",
        "milestone-line",
        "jargon",
        "ref-list",
        "links",
        "refs-in-body",
        "refs",
    ]


def test_cli_stdin() -> None:
    """Stdin alone returns the same passing metrics."""
    output = cli(text=REFERENCE)
    result = check(REFERENCE)
    assert output.returncode == 0
    assert not output.stderr
    assert (
        output.stdout
        == f"STANDUP-CHECK OK words={result.words} themes=3 links=1 refs=1\n"
    )


def test_cli_positional_argument() -> None:
    """A positional path is rejected with the usage error exit code."""
    output = cli("missing.md", text=REFERENCE)
    assert output.returncode == 2
    assert "unrecognized arguments: missing.md" in output.stderr
    assert not output.stdout


def test_cli_invalid_utf8() -> None:
    """Invalid UTF-8 is reported as unreadable input without a traceback."""
    output = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "omnimarket.nodes.node_standup_draft_check_compute",
        ],
        input=b"\xff",
        capture_output=True,
        check=False,
    )
    assert output.returncode == 2
    assert b"cannot read input" in output.stderr
    assert b"Traceback" not in output.stderr


@pytest.mark.parametrize("args", [("--facts-json",), ("--unknown",)])
def test_cli_usage_errors(args: tuple[str, ...]) -> None:
    """Missing option values and invalid flags use argparse's usage error exit code."""
    assert cli(*args).returncode == 2


@pytest.mark.parametrize(
    "fixture",
    [
        "pass_reference.md",
        "pass_linked_three.md",
        "fail_pr_list.md",
        "fail_internal_voice.md",
    ],
)
def test_cli_json(fixture: str) -> None:
    """JSON includes all metrics and findings and agrees with the process exit code."""
    text = (FIXTURES / fixture).read_text(encoding="utf-8")
    expected = check(text)
    output = cli("--json", text=text)
    data = json.loads(output.stdout)
    data.pop("warnings", None)
    assert data == asdict(expected)
    assert len(output.stdout.splitlines()) == 1
    assert output.returncode == (0 if expected.ok else 1)
    assert not output.stderr


def test_linked_example_passes_with_three_links() -> None:
    """The linked example carries 3 links and 1 reference and passes."""
    result = check((FIXTURES / "pass_linked_three.md").read_text("utf-8"))
    assert (result.links, result.refs) == (3, 1), result.findings
    assert result.ok, result.findings


def facts_cli(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    facts: object = None,
    *,
    text: str | None = None,
    as_json: bool = False,
    with_facts: bool = True,
    raw_facts: str | None = None,
) -> tuple[int, str, str]:
    """Supply facts in memory and run the CLI without creating input files."""
    if facts is None:
        facts = {
            "milestone": {
                "transitions": [{"criterion": "C90", "probe": "recovery-probe"}]
            }
        }
    if isinstance(facts, dict) and "current_milestone" not in facts:
        facts = dict(
            facts, current_milestone=CURRENT_MILESTONE, milestone_work=MILESTONE_WORK
        )

    monkeypatch.setattr(
        sys,
        "stdin",
        TextIOWrapper(BytesIO((text if text is not None else draft()).encode("utf-8"))),
    )
    facts_json = json.dumps(facts) if raw_facts is None else raw_facts
    args = (["--facts-json", facts_json] if with_facts else []) + (
        ["--json"] if as_json else []
    )
    code = main(args)
    output = capsys.readouterr()
    return code, output.out, output.err


def test_facts_transition_omitted_warns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An absent transition warns without changing a passing exit code."""
    code, output, error = facts_cli(monkeypatch, capsys)
    assert code == 0
    assert not error
    lines = output.splitlines()
    assert lines[0] == MILESTONE_WARNING
    assert lines[1].startswith("STANDUP-CHECK OK")
    assert len(lines) == 2


def test_facts_transition_named_by_id_or_probe_is_silent() -> None:
    """The criterion token, or a case-insensitive probe substring, covers the transition."""
    facts = {
        "milestone": {"transitions": [{"criterion": "C90", "probe": "recovery-probe"}]}
    }
    assert milestone_warnings("(C90) recovered.", facts) == []
    assert milestone_warnings("RECOVERY-PROBE recovered.", facts) == []
    assert milestone_warnings("C900 improved.", facts) == [MILESTONE_WARNING]
    assert milestone_warnings("c90 improved.", facts) == [MILESTONE_WARNING]


def test_facts_transition_named_by_its_description_is_silent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The plain draft carries no id: half of the board description's longer words cover it."""
    description = "A developer delegates a reasoning task with a bring-your-own key"
    facts = {
        "milestone": {
            "transitions": [
                {
                    "criterion": "C90",
                    "probe": "recovery-probe",
                    "description": description,
                }
            ]
        }
    }
    covered = draft(
        milestone=MILESTONE_LINE
        + " A developer can delegate a reasoning task with their own key."
    )
    code, output, error = facts_cli(monkeypatch, capsys, facts, text=covered)
    assert code == 0
    assert not error
    assert output.startswith("STANDUP-CHECK OK")
    code, output, _ = facts_cli(monkeypatch, capsys, facts, text=draft())
    assert output.startswith(MILESTONE_WARNING)


@pytest.mark.parametrize("as_json", [False, True])
def test_no_facts_option_keeps_the_plain_contract(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], as_json: bool
) -> None:
    """Without facts and without a warning the output has no warnings at all."""
    code, output, error = facts_cli(
        monkeypatch, capsys, as_json=as_json, with_facts=False, text=REFERENCE
    )
    assert code == 0
    assert not error
    if as_json:
        assert json.loads(output) == asdict(check(REFERENCE))
    else:
        assert output.startswith("STANDUP-CHECK OK")
        assert "WARN" not in output


@pytest.mark.parametrize("raw_facts", ["", "not JSON", "{"])
def test_facts_unreadable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    raw_facts: str,
) -> None:
    """Invalid JSON facts exit two with a single input error."""
    code, output, error = facts_cli(monkeypatch, capsys, raw_facts=raw_facts)
    assert code == 2
    assert not output
    assert error.startswith("STANDUP-CHECK ERROR: cannot read facts: ")
    assert "Traceback" not in error


def test_facts_json_warnings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Facts add a warnings list to the otherwise unchanged JSON result."""
    code, output, error = facts_cli(monkeypatch, capsys, as_json=True)
    data = json.loads(output)
    assert code == 0
    assert not error
    warnings = data.pop("warnings")
    assert warnings == [MILESTONE_WARNING]
    assert data == asdict(check(draft()))


def test_facts_failure_stream(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Warnings precede the failing result on stderr and leave exit one intact."""
    code, output, error = facts_cli(
        monkeypatch, capsys, text=f"Today I investigated. {M4_LINE}"
    )
    assert code == 1
    assert not output
    lines = error.splitlines()
    assert lines[-1].startswith("STANDUP-CHECK FAIL")
    warned = [
        n for n, line in enumerate(lines) if line.startswith("STANDUP-CHECK WARN")
    ]
    assert warned == list(range(warned[0], len(lines) - 1))
    assert lines[warned[0]] == MILESTONE_WARNING


@pytest.mark.parametrize(
    "facts",
    [
        {},
        [],
        {"milestone": []},
        {"milestone": {"transitions": "invalid"}},
        {"milestone": {"transitions": [None, {}, {"criterion": [], "probe": {}}]}},
    ],
)
def test_facts_wrong_shapes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], facts: object
) -> None:
    """Missing or malformed transition shapes behave like an empty list."""
    code, output, error = facts_cli(monkeypatch, capsys, facts=facts, as_json=True)
    assert code == 0
    assert not error
    assert json.loads(output)["warnings"] == []


def test_facts_empty_criterion(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Unknown criteria fall back to the probe name once per transition."""
    facts = {
        "milestone": {
            "transitions": [
                {"criterion": "", "probe": "recovery-probe"},
                {"criterion": "C91", "probe": "other-probe"},
            ]
        }
    }
    code, output, error = facts_cli(monkeypatch, capsys, facts=facts, as_json=True)
    assert code == 0
    assert not error
    assert json.loads(output)["warnings"] == [
        "STANDUP-CHECK WARN milestone transition absent from draft: recovery-probe",
        "STANDUP-CHECK WARN milestone transition absent from draft: C91",
    ]


def test_standup_delegation_section_missing_sentence_warns_without_changing_exit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A draft with no M4 delegation sentence warns; the exit code stays zero."""
    text = draft().replace(M4_LINE + "\n\n", "")
    assert m4_delegation_warnings(text) == [M4_WARNING]
    code, output, error = facts_cli(monkeypatch, capsys, with_facts=False, text=text)
    assert code == 0
    assert not error
    assert output.splitlines()[0] == M4_WARNING


@pytest.mark.parametrize(
    "sentence",
    [
        "M4 delegation: 8 of 9 checks pass, the plugin check has failed since Oct 8, 12 of 20 build tasks are done.",
        "M4 delegation: unread tonight, because the progress board was not published.",
        "m4 delegation is 8 of 9 checks passing.",
    ],
)
def test_standup_delegation_section_sentence_present_is_silent(sentence: str) -> None:
    """The sentence is found case-insensitively anywhere in the draft."""
    assert m4_delegation_warnings(draft().replace(M4_LINE, sentence)) == []


def test_standup_delegation_section_warning_in_json() -> None:
    """The JSON result lists the warning when the sentence is missing."""
    line = next(p for p in REFERENCE.split("\n\n") if p.startswith("M4 delegation"))
    text = REFERENCE.replace(line + "\n\n", "")
    assert "M4 delegation" not in text
    assert json.loads(cli("--json", text=text).stdout)["warnings"] == [M4_WARNING]


def test_standup_delegation_section_reference_carries_the_sentence_inside_the_limit() -> (
    None
):
    """The reference draft carries the plain-language sentence and stays inside the limit."""
    assert check(REFERENCE).words <= 200
    assert m4_delegation_warnings(REFERENCE) == []
    assert "build tasks" not in REFERENCE
    assert "carrier" not in REFERENCE


def test_handler_reference_result() -> None:
    """The typed handler returns the reference draft's exact metrics and verdict."""
    result = HandlerStandupDraftCheck().handle(
        ModelStandupDraftCheckRequest(text=REFERENCE)
    )
    assert isinstance(result, ModelStandupDraftCheckResult)
    assert result.ok is True
    assert (result.words, result.themes, result.links, result.refs) == (170, 3, 1, 1)
    assert result.findings == ()
    assert result.warnings == ()


# --- OMN-26999: every report leads with the milestone, read from a declared setting ----------------------


TODAY = date(2026, 12, 6)


def rules_today(text: str, facts: object = None) -> list[str]:
    """The rule ids for a draft judged on 2026-12-06."""
    assert facts is None or isinstance(facts, dict)
    return [f.rule for f in check(text, facts, TODAY).findings]


def with_facts(**sections: object) -> dict[str, object]:
    """A fact sheet that reads the milestone and its work, with any section replaced."""
    base: dict[str, object] = {
        "current_milestone": CURRENT_MILESTONE,
        "milestone_work": MILESTONE_WORK,
    }
    return base | sections


def test_milestone_line_is_required_and_first() -> None:
    """milestone_line: a report with no Milestone paragraph, or one that is not first, fails."""
    assert "milestone-line" in rules_today(
        draft(headline="Staging deploys work again.")
    )
    late = f"Staging deploys work again.\n\n{MILESTONE_LINE}\n\n{M4_LINE}\n\nStill blocked: nothing.\n"
    assert "milestone-first" in rules_today(late)
    assert rules_today(draft()) == []


@pytest.mark.parametrize(
    "lead",
    [
        "Milestone: Cloud dev working. It does not work yet: sign-in fails; the fix is in review.",
        "Milestone: Cloud dev working. It does not work yet: sign-in fails. There is no date.",
        "Milestone: Cloud dev working. It does not work yet: sign-in fails. No customer date is set.",
        "Milestone: Cloud dev working. It does not work yet: sign-in fails. Estimate: soon.",
        "Milestone: Cloud dev working. It works: every step passes.",
    ],
)
def test_no_date_is_required(lead: str) -> None:
    """RULING 2026-12-06T21:01:36Z, amended: no date, no estimate and no basis is needed; a report with none passes."""
    assert rules_today(draft(milestone=lead)) == []


@pytest.mark.parametrize(
    "when", ["Ready by Dec 10.", "It will work on 12 Dec.", "Target date 2026-12-11."]
)
def test_a_stated_future_date_passes_without_facts(when: str) -> None:
    """A date that is not past is not judged when no facts say what is recorded."""
    lead = f"Milestone: Cloud dev working. It does not work yet: sign-in fails. {when}"
    assert rules_today(draft(milestone=lead)) == []


def test_a_past_date_cannot_be_when_it_will_work() -> None:
    """milestone-past-date: still refused; a date that has passed is wrong."""
    lead = "Milestone: Cloud dev working. It does not work yet: sign-in fails. Ready by Dec 4."
    assert "milestone-past-date" in rules_today(draft(milestone=lead))
    with_year = lead.replace("Dec 4", "2026-12-04")
    assert "milestone-past-date" in rules_today(draft(milestone=with_year))


def test_a_stated_date_must_be_the_recorded_one() -> None:
    """milestone-date: a date, when stated, is the recorded one and never a guess; stating none is always fine."""
    recorded = {
        **CURRENT_MILESTONE,
        "date": {"source": "ledger_ruling", "ref": "k", "value": "2026-12-10"},
    }
    lead = "Milestone: Cloud dev working. It does not work yet: sign-in fails; a fix is in review. Ready by Dec 10."
    assert (
        rules_today(draft(milestone=lead), with_facts(current_milestone=recorded)) == []
    )
    other = lead.replace("Dec 10", "Dec 12")
    assert "milestone-date" in rules_today(
        draft(milestone=other), with_facts(current_milestone=recorded)
    )
    assert "milestone-date" in rules_today(draft(milestone=lead), with_facts())
    assert rules_today(draft(), with_facts(current_milestone=recorded)) == []


def test_estimate_wording_has_no_special_meaning() -> None:
    """The estimate machinery is gone: an estimate is plain words, and a labelled estimate date is judged as any date."""
    lead = "Milestone: Cloud dev working. It does not work yet: sign-in fails. Estimate: ready by Dec 13, based on 4 items left."
    assert "milestone-date" in rules_today(draft(milestone=lead), with_facts())
    assert rules_today(draft(milestone=lead)) == []


def test_state_and_name_must_match_the_facts() -> None:
    """milestone_line: with the facts, the paragraph names the milestone and says what the facts read."""
    works = {**CURRENT_MILESTONE, "overall": "works"}
    assert "milestone-state" in rules_today(
        draft(), with_facts(current_milestone=works)
    )
    ok = draft(milestone="Milestone: Cloud dev working. It works: every step passes.")
    assert rules_today(ok, with_facts(current_milestone=works)) == []
    renamed = MILESTONE_LINE.replace("Cloud dev working", "Something else")
    assert "milestone-name" in rules_today(draft(milestone=renamed), with_facts())
    unread = {**CURRENT_MILESTONE, "overall": "unread"}
    assert "milestone-state" in rules_today(
        draft(), with_facts(current_milestone=unread)
    )
    cannot = draft(
        milestone="Milestone: Cloud dev working. It cannot be read tonight: the gateway check did not answer."
    )
    assert rules_today(cannot, with_facts(current_milestone=unread)) == []


def test_swapping_the_milestone_swaps_what_the_checker_demands() -> None:
    """Nothing here names cloud dev: the facts' milestone is the only thing a draft is held to."""
    other = {
        **CURRENT_MILESTONE,
        "name": "Customers can invite a teammate",
        "overall": "works",
    }
    lead = "Milestone: Customers can invite a teammate. It works: an invitation arrives and can be accepted."
    assert rules_today(draft(milestone=lead), with_facts(current_milestone=other)) == []
    assert "milestone-name" in rules_today(draft(), with_facts(current_milestone=other))
    assert "milestone-name" in rules_today(draft(milestone=lead), with_facts())


def test_a_missing_setting_fails_every_draft() -> None:
    """milestone_line: the facts sheet says the setting is missing, so the checker fails the draft."""
    missing = {
        "configured": False,
        "problem": "no overlay found",
        "overall": "unconfigured",
        "steps": [],
    }
    assert "milestone-setting" in rules_today(
        draft(), with_facts(current_milestone=missing)
    )
    assert "milestone-setting" in rules_today(draft(), {"merged": []})


def test_sprint_names_fail() -> None:
    """sprint: a sprint name or planning label means nothing to this reader."""
    for text in (
        "The Customer Ready week runs 7 to 13 December.",
        "This is the Zero to Cloud sprint.",
        "Sprint work is behind.",
    ):
        assert "sprint" in rules_today(draft(milestone=MILESTONE_LINE + " " + text)), (
            text
        )


def test_a_missed_goal_or_a_past_goal_date_fails() -> None:
    """past_goal: everybody knows the goal was missed; the report says what works and what is being done."""
    for text in (
        "The 4 December goal was not met.",
        "We missed the goal.",
        "The goal of Dec 4 slipped.",
        "A deadline was missed.",
    ):
        assert "past-goal" in rules_today(
            draft(milestone=MILESTONE_LINE + " " + text)
        ), text
    assert "past-goal" not in rules_today(draft())


def test_a_future_goal_date_is_not_a_past_goal_date() -> None:
    assert "past-goal" not in rules_today(
        draft(milestone=MILESTONE_LINE + " The goal is Dec 20.")
    )


@pytest.mark.parametrize(
    "term",
    [
        "tool server",
        "tool servers",
        "delegation tools",
        "protocol",
        "protocols",
        "MCP",
        "dependency",
        "overlay",
        "manifest",
        "kubernetes",
        "docker",
        "container",
    ],
)
def test_jargon_component_names_fail(term: str) -> None:
    """jargon_component: a component name a non-engineer cannot place is refused."""
    themes = f"*Reliability:* The {term} got fixes. (about 3 changes)"
    assert "jargon" in rules_today(draft(themes=themes))


def test_the_operators_delegation_tools_group_is_refused() -> None:
    themes = "*Delegation tools:* The tool server got its protocol and dependency fixes. (about 3 changes)"
    message = next(
        f.message
        for f in check(draft(themes=themes), None, TODAY).findings
        if f.rule == "jargon"
    )
    for word in ("tool server", "delegation tools", "protocol", "dependency"):
        assert word in message


def test_m4_scheduled_only_refuses_board_counts_and_needs_a_time() -> None:
    """m4_scheduled_only: the sentence quotes the scheduled runs' count with its time and nothing from the board."""
    board = draft().replace(
        M4_LINE,
        "M4 delegation: 8 of 9 checks pass as of 14:00 UTC, and 12 of 20 build tasks are done.",
    )
    assert "m4-board" in rules_today(board)
    untimed = draft().replace(
        M4_LINE, "M4 delegation: 8 of 9 checks pass; one check has failed since Oct 8."
    )
    assert "m4-time" in rules_today(untimed)
    assert rules_today(draft()) == []
    unread = draft().replace(
        M4_LINE, "M4 delegation: unread tonight (the scheduled runs file is missing)."
    )
    assert rules_today(unread) == []


def test_m4_scheduled_only_count_must_equal_the_scheduled_runs() -> None:
    facts = with_facts(m4_delegation={"proofs_green": 9, "proofs_total": 10})
    assert "m4-count" in rules_today(draft(), facts)
    exact = draft().replace(
        M4_LINE, "M4 delegation: 9 of 10 checks pass as of the 14:00 UTC scheduled run."
    )
    assert rules_today(exact, facts) == []


BLOCKER_OPEN = {
    "repo": "omnimarket",
    "number": 7,
    "blocking": True,
    "state": "OPEN",
    "reason": "a review is requested of reviewer-one",
    "named_people": ["reviewer-one"],
}
BLOCKERS = with_facts(
    blockers=[
        {
            "repo": "alpha_service",
            "number": 2281,
            "blocking": False,
            "state": "MERGED",
            "reason": "already merged; nothing waits on it",
            "named_people": [],
        },
        {
            "repo": "omnimarket",
            "number": 7,
            "blocking": True,
            "state": "OPEN",
            "reason": "a review is requested of reviewer-one",
            "named_people": ["reviewer-one"],
        },
    ]
)


def test_still_blocked_live_refuses_a_merged_or_unread_change() -> None:
    """still_blocked_live: Still blocked names only what a live reading says blocks."""
    merged = draft(
        blocked="Still blocked: the gateway update needs <https://github.com/OmniNode-ai/alpha_service/pull/2281|one approval>."
    )
    assert "blocked-not-blocking" in rules_today(merged, BLOCKERS)
    unread = draft(
        blocked="Still blocked: the fix needs <https://github.com/OmniNode-ai/omnimarket/pull/99|a review>."
    )
    assert "blocked-unread" in rules_today(unread, BLOCKERS)
    live = draft(
        blocked="Still blocked: the fix needs <https://github.com/OmniNode-ai/omnimarket/pull/7|a review> from reviewer-one."
    )
    assert rules_today(live, BLOCKERS) == []


def test_still_blocked_live_names_a_person_only_when_a_reading_does() -> None:
    guess = draft(
        blocked="Still blocked: the cloud gateway update needs one approval; Zed can give it."
    )
    assert "blocked-person" in rules_today(guess, BLOCKERS)
    assert "blocked-person" in rules_today(guess)
    asked = draft(
        blocked="Still blocked: the cloud gateway update needs approval from Zed."
    )
    assert "blocked-person" in rules_today(asked, BLOCKERS)
    named = with_facts(blockers=[{**BLOCKER_OPEN, "named_people": ["Zed"]}])
    assert "blocked-person" not in rules_today(asked, named)
    assert "blocked-person" not in rules_today(
        draft(
            blocked="Still blocked: the Claude Code plugin cannot connect to cloud dev yet."
        )
    )


# --- correction 2: groups of work only from the milestone's own work -----------------------------------


def test_a_group_may_not_count_more_changes_than_are_linked_to_the_milestone() -> None:
    """group_linked: each group's count is at most the merged changes under the milestone's blocking work."""
    themes = "*Reliability:* Sign-in survives a restart. (about 9 changes)"
    assert (
        rules_today(
            draft(themes=themes),
            with_facts(milestone_work={**MILESTONE_WORK, "linked_changes": 9}),
        )
        == []
    )
    found = rules_today(
        draft(themes=themes),
        with_facts(milestone_work={**MILESTONE_WORK, "linked_changes": 8}),
    )
    assert found == ["group-linked"]
    message = next(
        f.message
        for f in check(
            draft(themes=themes),
            with_facts(milestone_work={**MILESTONE_WORK, "linked_changes": 8}),
            TODAY,
        ).findings
    )
    assert "counts 9 changes but only 8" in message


def test_groups_with_no_linked_change_fail_and_no_groups_pass() -> None:
    """group_linked: no merged change sits under the milestone, so a group (factory work) is refused; none is fine."""
    none_linked = with_facts(milestone_work={**MILESTONE_WORK, "linked_changes": 0})
    assert "group-linked" in rules_today(draft(), none_linked)
    assert rules_today(draft(themes=""), none_linked) == []


def test_groups_need_the_linked_count_to_have_been_read() -> None:
    """group_linked: an unread count (no Linear key, Linear down) is not a licence to write groups."""
    unread = with_facts(
        milestone_work={"read": False, "error": "LINEAR_API_KEY is not set"}
    )
    found = [
        f for f in check(draft(), unread, TODAY).findings if f.rule == "group-linked"
    ]
    assert found
    assert "LINEAR_API_KEY is not set" in found[0].message
    assert "group-linked" in rules_today(
        draft(), {"current_milestone": CURRENT_MILESTONE}
    )
    assert rules_today(draft(themes=""), unread) == []


def test_without_facts_groups_are_not_judged_against_the_milestone() -> None:
    """group_linked is given facts only; the plain checker keeps its contract."""
    assert "group-linked" not in rules_today(draft())


def test_the_operators_factory_groups_fail_when_only_beta_work_is_linked() -> None:
    """The 2026-12-06 draft: factory groups ('the automatic system holds a red change', 'alarms and disk paging')."""
    themes = (
        "*Reliability:* The automatic system now holds a red change. (about 12 changes)\n"
        "*Speed of shipping:* Lab machines get alarms and disk paging. (about 10 changes)"
    )
    facts = with_facts(
        milestone_work={**MILESTONE_WORK, "linked_changes": 3, "merged_total": 60}
    )
    assert rules_today(draft(themes=themes), facts).count("group-linked") == 2


def test_zero_groups_warns_only_when_the_facts_link_merges(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    quiet = draft(themes="")
    code, output, _ = facts_cli(
        monkeypatch,
        capsys,
        with_facts(milestone_work={**MILESTONE_WORK, "linked_changes": 0}),
        text=quiet,
    )
    assert code == 0
    assert "no groups of work" not in output
    code, output, _ = facts_cli(monkeypatch, capsys, with_facts(), text=quiet)
    assert code == 0
    assert "STANDUP-CHECK WARN no groups of work" in output


def test_a_failing_milestone_with_nothing_being_done_warns() -> None:
    bare = draft(
        milestone="Milestone: Cloud dev working. It does not work yet: sign-in fails."
    )
    result = HandlerStandupDraftCheck().handle(
        ModelStandupDraftCheckRequest(text=bare, facts=with_facts(), today="2026-12-06")
    )
    assert result.ok
    assert any("nothing about what is being done" in w for w in result.warnings)
    assert not any(
        "nothing about what is being done" in w
        for w in HandlerStandupDraftCheck()
        .handle(
            ModelStandupDraftCheckRequest(
                text=draft(), facts=with_facts(), today="2026-12-06"
            )
        )
        .warnings
    )


def test_cli_takes_today_and_judges_dates_against_it() -> None:
    text = draft(
        milestone="Milestone: Cloud dev working. It does not work yet: sign-in fails. Ready by Dec 4."
    )
    assert cli("--today", "2026-12-06", text=text).returncode == 1
    assert cli("--today", "2026-12-01", text=text).returncode == 0
    bad = cli("--today", "nonsense", text=text)
    assert bad.returncode == 2
    assert "--today must be YYYY-MM-DD" in bad.stderr


def test_cli_reads_a_request_with_the_facts_on_stdin() -> None:
    request = json.dumps(
        {"text": draft(), "facts": with_facts(), "today": "2026-12-06"}
    )
    ok = cli("--request", "--json", text=request)
    assert ok.returncode == 0, ok.stderr
    data = json.loads(ok.stdout)
    assert data["ok"] is True
    assert data["warnings"] == []
    renamed = json.dumps(
        {
            "text": draft(
                milestone=MILESTONE_LINE.replace("Cloud dev working", "Other")
            ),
            "facts": with_facts(),
        }
    )
    failed = cli("--request", "--json", "--today", "2026-12-06", text=renamed)
    assert failed.returncode == 1
    assert "milestone-name" in failed.stdout
    for bad in ("not json", '{"facts": {}}', '{"text": "x", "today": "nonsense"}'):
        broken = cli("--request", text=bad)
        assert broken.returncode == 2, bad
        assert "cannot read facts" in broken.stderr
        assert "Traceback" not in broken.stderr
