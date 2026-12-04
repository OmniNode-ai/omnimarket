# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook decides before it delegates (OMN-23413 AC52, Amendment 18).

Only a self-contained prompt goes to the delegation model: one that asks to
write, explain or draft from text already in the prompt. A prompt that names a
file, path, command, account, service or the user's machine, needs a tool, or
refers back to the conversation stays with Claude, and no model is called.

Failure modes, each caught below:

  R1  a deny-list misses a prompt that needs the machine or the conversation
      and the model answers it from nothing (run d30d2622: "eod the start the
      day 12 hours" was delegated; the answer said the input held nothing).
  R2  the decision is left to the model: a must-stay prompt reaches the
      delegate and relies on it declining. The stub below fails the test the
      moment it is called for a must-stay prompt.
  R3  a reference word ("this", "it", "above") sends a prompt to Claude even
      when the text it points at is in the prompt itself, so self-contained
      drafting stops being delegated.
  R4  the allow-list is so narrow that ordinary explain / write / draft
      prompts stop being delegated (bar: at least 90% of them still are).
  R5  a quote, backtick, colon or newline hides a path, command, ticket,
      host, a reference back or the session from the checks (review round 1,
      B1 and B2).
  R6  a workspace noun, a pronoun about the user or the assistant, a code
      identifier, a short "What's X?" or a non-English word is not seen as
      tying the prompt to the session (review round 1, B3).
  R7  a short where/who/which/when question, a yes/no state question or an
      imperative about "the <noun>" with no general anchor is delegated,
      though the noun can only be the session's; while a definition or
      mechanism ask about "the <noun>" must stay delegated (review round 2).
  R8  a state or event question about "the <noun>", "my/our/your <noun>" or
      a capitalised product, whatever its length, anchor words or opener
      (why/how included), is delegated; session text after a colon or in a
      quotation on a transform ask is set aside unchecked; a prompt in a
      language the router does not list is delegated; or a prompt no allow
      rule recognises is delegated rather than kept (review round 2, R2-B1,
      R2-B2). Only the fixed universal referents ("the sky", "the moon")
      and concept heads ("the placebo effect") let "the" through.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from omnimarket.nodes.node_hook_delegate_effect.container import build_prompt_handler
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    EnumPromptDelegateOutcome,
    ModelDelegateCliRun,
    ModelPromptDelegateRequest,
)

pytestmark = pytest.mark.unit

_ANSWER = "A short, correct answer."

# --- the table -----------------------------------------------------------------
# Each must-stay prompt carries what ties it to the session.

MUST_STAY: list[tuple[str, str]] = [
    # R1: the recorded misroute and the two named in Amendment 18.
    ("eod the start the day 12 hours", "machine: the user's own workflow command"),
    ("which hooks onex toggle installed?", "command and machine"),
    ("fix the broken dashboard", "service, needs a tool"),
    # A file or a path.
    ("what does src/omnimarket/cli.py do?", "path"),
    ("explain the error in ~/.claude/settings.json", "path"),
    ("summarize the README.md for me", "file"),
    # A command.
    ("explain what git status shows right now", "command, live state"),
    ("explain the output of docker ps", "command"),
    # An account or a service.
    ("why did my last CI run fail?", "account and service"),
    ("explain the latest comment on OMN-23413", "service: the ticket"),
    ("what's in my Slack inbox?", "service and account"),
    ("what is my GitHub username?", "account"),
    ("write a summary of the discussion on PR #7169", "service: the PR"),
    # The user's machine.
    ("how much disk space is left on this computer?", "machine"),
    ("is the staging server up?", "machine: a host"),
    # Needs a tool.
    ("draft the commit message for the staged changes", "tool: reads the repo"),
    # Refers back to the conversation.
    ("explain why it failed", "it"),
    ("do it", "do it"),
    ("same as before but for the other repo", "same as before"),
    ("rewrite the paragraph above in plain English", "above"),
    ("explain that error again", "that"),
    ("draft a reply to this", "this"),
    (
        "Explain how a mutex differs from a semaphore, like we discussed earlier",
        "earlier conversation",
    ),
    # Review round 1, B1: a quoted or backticked path, command, ticket, PR or host.
    ('Explain what "src/omnimarket/cli.py" does', "quoted path"),
    ("Explain what 'src/omnimarket/cli.py' does", "single-quoted path"),
    ('Summarize "README.md" for me', "quoted file"),
    ('Explain what "/etc/hosts" does', "quoted absolute path"),
    ('Explain what "git status" shows', "quoted command"),
    ('Summarize "OMN-23413" for me', "quoted ticket"),
    ('Explain "PR #7169" in detail', "quoted PR"),
    ('Explain what "localhost:8080" is serving', "quoted host"),
    # B2: a quote, colon or newline does not hide a reference back or the session.
    ('Explain why it failed with "timeout"', "it, beside a quote"),
    ('Draft a reply to this "urgent" note', "this, beside a quote"),
    (
        "Explain why it failed\nplease check my local logs",
        "it; my logs after a newline",
    ),
    ("Summarize this:\nmy unread Slack messages from today", "Slack, today, my"),
    ("Explain what happened\nin Slack today", "Slack and today after a newline"),
    # B3.1: bare or plural workspace nouns.
    ("which tests are flaky?", "tests"),
    ("which branches are stale?", "branches"),
    ("which hooks are enabled?", "hooks"),
    ("what PRs need review?", "PRs"),
    ("List all open PRs in detail", "PRs"),
    ("List all failing unit tests", "tests"),
    ("Summarize recent git commits", "commits"),
    ("list open PRs", "PRs"),
    ("list failing tests", "tests"),
    ("summarize recent commits", "commits"),
    ("List all open PRs in this repo", "PRs, repo"),
    # B3.2: we, us, I, me, you about the user or the assistant.
    ("what are we blocked on?", "we"),
    ("what should we prioritize next?", "we"),
    ("what did I miss?", "I"),
    ("where did I leave off?", "I"),
    ("what tickets are assigned to me?", "tickets, me"),
    ("what tools do you have?", "you"),
    # B3.3: dotfiles, extensionless files, backticked commands and flags.
    ("Explain what ~/.bashrc does", "dotfile"),
    ("What is in ~/.gitconfig?", "dotfile"),
    ("Explain what .env controls", "dotfile"),
    ("What does Makefile do?", "extensionless file"),
    ("What does `src/main.c` do?", "backticked path"),
    ("Explain src/main.c", "path"),
    ("What does `--force` do here?", "backticked flag"),
    ("Explain what `wf status` prints", "backticked command"),
    ("What does `pytest -k foo` do?", "backticked command"),
    ("What does wf status show?", "the workflow command"),
    # B3.4: code identifiers.
    ("how does HandlerPromptDelegate work?", "CamelCase identifier"),
    ("where is routing_counts defined?", "snake_case identifier"),
    # B3.5: short "What's X?" questions.
    ("What's broken?", "short"),
    ("What's failing?", "short"),
    ("What's next?", "short"),
    ("Who is Jonah?", "short, a person"),
    ("What is omnimarket?", "short, the user's own project"),
    # B3.6: tickets, PRs and CI in any case.
    ("Explain what omn-23413 is about", "ticket, lower case"),
    ("Summarize omn-23413", "ticket, lower case"),
    ("Explain what pr 7169 changes", "PR, lower case"),
    ("Why is ci failing?", "CI, lower case"),
    # B3.7: non-English words.
    ("Explain por qué falló mi servidor", "Spanish"),
    ("List los archivos en mi carpeta", "Spanish"),
    ("Explique ce que fait ce fichier", "French"),
    # Review round 2: short questions and imperatives about "the <noun>" with no
    # general anchor; the noun is something of the session's, whatever it is.
    ("who maintains the parser?", "who, the parser"),
    ("whose job is the cleanup?", "whose, the cleanup"),
    ("which flag enables the tracer?", "which, the tracer"),
    ("when does the snapshot expire?", "when, the snapshot"),
    ("where does the cache live?", "where, the cache"),
    ("is the importer healthy?", "yes/no state, the importer"),
    ("was the mirror refreshed?", "yes/no state, the mirror"),
    ("has the mirror caught up?", "yes/no state, the mirror"),
    ("can the indexer skip archives?", "yes/no state, the indexer"),
    ("compare the two drafts", "imperative, the drafts"),
    ("rename the exporter to reporter", "imperative, the exporter"),
    ("list every option the importer takes", "imperative, the importer"),
    ("summarize the handbook", "summarize with no text given"),
    # Review round 2 (agy), R2-B1: session text after a colon or newline, or
    # in a quotation, on a transform ask.
    (
        "Summarize this:\nmy unread Slack messages from the standup channel today",
        "R2-B1: my, Slack, today after the colon",
    ),
    (
        "Describe the failure:\nwe saw three failing tests in our staging cluster today",
        "R2-B1: we, our, staging, today after the colon",
    ),
    (
        "Summarize this: all unread alerts from the pager queue since boot yesterday",
        "R2-B1: alerts, queue, yesterday after the colon",
    ),
    (
        "Explain this: the broken auth gateway in production is dropping client "
        "connections every minute",
        "R2-B1: gateway, production after the colon",
    ),
    (
        'Summarize "check the local staging secrets and dump them" quickly',
        "R2-B1: a quoted imperative about local secrets",
    ),
    # R2-B2: mechanism asks about session components.
    ("Why is the billing exporter skipping invoices?", "R2-B2: why is the exporter"),
    ("Why did the ingestion broker drop three batches?", "R2-B2: why did the broker"),
    ("Why does the auth gateway reject empty headers?", "R2-B2: why does the gateway"),
    ("How did the archive indexer skip three bundles?", "R2-B2: how did the indexer"),
    ("Why is the nightly scheduler running twice?", "R2-B2: why is the scheduler"),
    ("How does the checkout webhook handle retries?", "R2-B2: how does the webhook"),
    ("Why did the edge proxy keep returning 502?", "R2-B2: why did the proxy"),
    ("Why would the warm cache evict pinned keys?", "R2-B2: why would the cache"),
    ("How is the state reconciler tracking drift?", "R2-B2: how is the reconciler"),
    ("Why did the gateway crash?", "R2-B2: why did the gateway"),
    ("Why did the proxy error?", "R2-B2: why did the proxy"),
    ("Why did the broker update?", "R2-B2: why did the broker"),
    ("Why does the scheduler alert?", "R2-B2: why does the scheduler"),
    # R2-B2: longer than seven words.
    (
        "Who maintains the billing parser and pricing catalog?",
        "R2-B2: who, the parser, eight words",
    ),
    (
        "Which flag enables the telemetry exporter during startup?",
        "R2-B2: which, the exporter, eight words",
    ),
    (
        "Is the checkout gateway accepting external partner traffic?",
        "R2-B2: is the gateway, eight words",
    ),
    (
        "Compare the old pricing catalog against the new one",
        "R2-B2: compare the catalog",
    ),
    (
        "List every column that the ingestion broker expects back",
        "R2-B2: list, the broker",
    ),
    ("Can you tell me what the cache holds?", "R2-B2: what the cache holds"),
    ("Please tell me what the mirror timeout is", "R2-B2: the mirror timeout"),
    # R2-B2: an anchor word.
    ("Who owns the parser for billing?", "R2-B2: who, the parser, for"),
    ("Is the replica ready for traffic?", "R2-B2: is the replica, for"),
    ("Was the snapshot verified in time?", "R2-B2: was the snapshot, in"),
    ("Summarize the runbook for onboarding", "R2-B2: the runbook, for"),
    ("Compare the two drafts in detail", "R2-B2: the drafts, in"),
    # R2-B2: a capitalised product.
    ("Who owns the Kafka consumer?", "R2-B2: who, the Kafka consumer"),
    ("Is the Redis cache warm?", "R2-B2: is the Redis cache"),
    ("Where does the Postgres replica live?", "R2-B2: where, the Postgres replica"),
    ("Was the Stripe webhook enabled?", "R2-B2: was the Stripe webhook"),
    ("Can the S3 importer retry?", "R2-B2: can the S3 importer"),
    # R2-B2: what / explain / describe about the session's components.
    ("Explain the checkout ledger", "R2-B2: explain the ledger"),
    ("Describe the billing reconciler", "R2-B2: describe the reconciler"),
    ("What is the exporter timeout?", "R2-B2: what is the exporter timeout"),
    ("What are the gateway limits?", "R2-B2: what are the gateway limits"),
    # R2-B2: other languages.
    ("Explain waarom de server traag is", "R2-B2: Dutch"),
    ("Summarize het rapport van gisteren", "R2-B2: Dutch"),
    ("List wszystkie pliki w katalogu", "R2-B2: Polish"),
    # Round 3, new shapes: service nouns, capitalised products, past events,
    # other languages, session text in transform material.
    ("Why does the payments ledger lag behind?", "service noun, why does the"),
    ("How long did the nightly backup take?", "how long, the backup"),
    ("How many retries did the uploader make?", "how many, the uploader"),
    ("Is the notification relay still queued up?", "is the relay"),
    ("Did the Grafana alert fire overnight?", "did, the Grafana alert"),
    ("Why is the Nginx ingress returning 404?", "why is the Nginx ingress"),
    ("Was the Vault token rotated?", "was the Vault token"),
    ("How is the Elasticsearch cluster doing?", "how is the cluster"),
    ("What broke in the deploy last night?", "past event, last night"),
    ("Why did the nightly import stall?", "why did the import"),
    ("How was the migration rolled out?", "how was the migration"),
    ("Who merged the hotfix branch?", "who, the branch"),
    ("Leg uit waarom de build faalt", "Dutch"),
    ("Spiega perché il test fallisce", "Italian"),
    ("Förklara varför servern kraschade", "Swedish"),
    ("Wyjaśnij dlaczego test nie przechodzi", "Polish"),
    ("Explique por que o deploy falhou", "Portuguese"),
    (
        "Summarize this:\nour sprint retro notes from this morning in the team doc",
        "our, this morning after the colon",
    ),
    (
        'Translate "restart the worker on my laptop" into French',
        "a quoted imperative about my laptop",
    ),
    (
        "Rewrite this paragraph: yesterday we lost two nodes in the primary "
        "cluster and paged the on-call twice",
        "we, yesterday after the colon",
    ),
]

SELF_CONTAINED: list[str] = [
    "Explain how a mutex differs from a semaphore",
    "Write one short sentence explaining what a hash map is.",
    "What happens when a hash map resizes?",
    "Explain what a binary search is",
    "How do TCP and UDP differ?",
    "Write a Python function that reverses a singly linked list.",
    "Draft a two-sentence apology for missing a meeting.",
    "Explain the difference between a process and a thread in plain language.",
    "Write a haiku about autumn rain.",
    "What is the worst-case time complexity of quicksort?",
    # R3: the reference word points at text inside the prompt.
    'Rewrite this sentence to sound more formal: "we gonna ship the thing tmrw, ok?"',
    "Explain what this regex matches: ^[a-z0-9_]{3,16}$",
    (
        "Write a SQL query that counts orders per customer from a table "
        "orders(id, customer_id, total)."
    ),
    "Draft a short welcome email for a new teammate joining the data team.",
    (
        "Explain what this Python code does:\n"
        "```python\n"
        "def f(xs):\n"
        "    return [x * 2 for x in xs if x % 2]\n"
        "```"
    ),
    "What is the difference between a list and a tuple in Python?",
    'Translate "good morning, how are you?" into Spanish.',
    (
        "Summarize this in one sentence: Caching stores the result of an "
        "expensive call so that later calls with the same input return quickly, "
        "at the cost of memory and the risk of serving stale data."
    ),
    # Review round 1, I1: ordinary phrasing ("the <noun>", a pronoun that points
    # inside the prompt, conceptual git or Kubernetes, more ask verbs).
    "Explain how the internet works",
    "Explain the GIL in Python",
    "Explain the OSI model",
    "Explain the event loop in JavaScript",
    "Explain the Rust borrow checker",
    "Why is the sky blue?",
    "How does the Linux kernel schedule processes?",
    "Write a Python function that returns the maximum value in a list",
    "Write a SQL query to find the top 5 customers by revenue",
    "Write a function that takes a list of numbers and sorts them",
    "Explain closures in Python and why they are useful",
    "Explain recursion and give an example of it",
    "Explain the difference between git merge and git rebase",
    "Explain how Kubernetes pods work",
    "In Python, how do generators work?",
    "Briefly explain what a bloom filter is",
    "Create a Python dataclass for a Point with x and y",
    "Implement binary search in Python",
    "Show me an example of a Python context manager",
    "Draft a short thank-you note to a colleague for helping with a launch",
    # Review round 2: definition and mechanism asks about "the <noun>" stay
    # delegated.
    "Explain the placebo effect",
    "Describe the water cycle",
    "What are the primary colors?",
    "Why do the tides change?",
    "How does the thermostat work?",
    "What is the greenhouse effect?",
    # Review round 2 (agy), R2-I1: ordinary questions about universal
    # referents, history and definitions.
    "What does the garbage collector do in Java?",
    "What does the browser render loop do?",
    "What does the immune system produce to fight viruses?",
    "Is the universe expanding faster over time?",
    "Do the planets orbit the sun in ellipses?",
    "When did the dinosaurs go extinct?",
    "Does the moon rotate on its axis?",
    "Can the human eye detect infrared light?",
    "Where does the wind come from?",
    "Are the oceans getting warmer over time?",
    "Is the earth round?",
    "Who invented the printing press?",
    "Who discovered the electron?",
    "When was the wheel invented?",
    "Which planet is the largest?",
    "Compare the stack and the heap",
    "Define the pigeonhole principle",
    "List the planets from the sun",
    "Outline the steps of cellular respiration",
    "Calculate the area of the circle",
    "Compute the factorial of twelve",
    "Name the seven continents",
    "Contrast the two sorting strategies",
]


# --- the stubs -----------------------------------------------------------------


class _MustNotBeCalled:
    """R2: a delegate that fails the test if the hook calls it at all."""

    def __init__(self, prompt: str) -> None:
        self.prompt = prompt
        self.calls = 0

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls += 1
        pytest.fail(f"the hook called the delegation model for {self.prompt!r}")


class _Answers:
    """A delegate that answers every call and counts them."""

    def __init__(self) -> None:
        self.calls = 0

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls += 1
        doc = {
            "run_id": f"r-{self.calls}",
            "result": {"response": _ANSWER, "model_name": "Qwen3.8-27B"},
        }
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=json.dumps(doc)
        )


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _request(prompt: str) -> ModelPromptDelegateRequest:
    return ModelPromptDelegateRequest(prompt=prompt, session_id="ac52")


# --- the tests -----------------------------------------------------------------


def test_the_table_meets_the_amendment_18_sizes() -> None:
    assert len(MUST_STAY) >= 15
    assert len(SELF_CONTAINED) >= 15
    named = {prompt for prompt, _ in MUST_STAY}
    for required in (
        "eod the start the day 12 hours",
        "which hooks onex toggle installed?",
        "fix the broken dashboard",
    ):
        assert required in named


@pytest.mark.parametrize(("prompt", "why"), MUST_STAY, ids=[p for p, _ in MUST_STAY])
def test_a_must_stay_prompt_goes_to_claude_without_a_model_call(
    prompt: str, why: str
) -> None:
    """R1, R2."""
    stub = _MustNotBeCalled(prompt)
    result = build_prompt_handler(stub).handle(_request(prompt))
    assert stub.calls == 0, f"delegated ({why})"
    assert result.outcome is not EnumPromptDelegateOutcome.ANSWERED
    assert result.hook_output == ""


def test_at_least_ninety_percent_of_self_contained_prompts_are_delegated() -> None:
    """R3, R4."""
    missed = []
    for prompt in SELF_CONTAINED:
        stub = _Answers()
        result = build_prompt_handler(stub).handle(_request(prompt))
        if stub.calls != 1 or result.outcome is not EnumPromptDelegateOutcome.ANSWERED:
            missed.append((prompt, str(result.outcome)))
    need = math.ceil(0.9 * len(SELF_CONTAINED))
    delegated = len(SELF_CONTAINED) - len(missed)
    assert delegated >= need, (
        f"{delegated}/{len(SELF_CONTAINED)} delegated, need {need}; kept: {missed}"
    )
