# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The old allow-list's prompt tables, now all delegated (OMN-26620).

With delegation on every prompt goes to the model, so MUST_STAY and the rows
tagged none are delegated too. The tables keep the record of what the allow-list
(OMN-23413 AC52, Amendment 18) decided, described below as it was.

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
  R4  a prompt that carries its own material under carries_material's fixed
      grammar is kept with Claude, or a prompt tagged none is delegated. Each
      self-contained row is tagged carries_material or none; the 90% floor is
      gone and the share delegated is only measured (Amendments 20 and 22).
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
  R9  a deny list is the main guard, so a prompt in a shape no list foresaw
      (an ask verb or a question about an internal system, a team decision,
      material naming pull requests or a colleague, an unlisted language) is
      delegated (review round 3, R3-B1 to R3-B4). Under Jonah's ruling of
      2026-12-03 the router is an allow-list of three safe shapes; "Why is
      the sky blue?" staying is accepted.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_hook_delegate_effect.container import build_prompt_handler
from omnimarket.nodes.node_hook_delegate_effect.handlers.prompt_route import route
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
    # Fix round 3, four miss classes: unaccented Spanish, Portuguese and
    # Italian; session text in pasted material; "the <noun>" beside a generic
    # phrase; "we" with the user's setup.
    ("Resume el informe en una frase", "Spanish without accents: el, en, una"),
    ("Write un resumen de la reunion", "Spanish without accents: un, la"),
    ("Translate mi nota en ingles", "Spanish without accents: mi, en"),
    ("Explain o problema na minha maquina", "Portuguese without accents: o, na, minha"),
    ("Summarize il rapporto di ieri", "Italian without accents: il, di"),
    (
        "Refactor this to use the new client:\nour billing worker still calls the old one",
        "material names our worker",
    ),
    (
        "Simplify this:\nthe retry loop we added to the uploader yesterday",
        "material: we, yesterday",
    ),
    (
        "Why does the importer stall in the morning?",
        "the importer, beside a generic phrase",
    ),
    ("Is the backup job running in the cloud?", "the backup job"),
    ("Why do we have two staging clusters?", "we with a setup noun"),
    ("How do we deploy the worker?", "we with the worker"),
    ("Why do we pin our dependencies?", "we with our"),
    # Review round 3 (agy), all 48 new must-stay prompts, copied as written.
    ("Refactor the invoice serializer to stream chunks", "agy r3: make_ask"),
    ("Rewrite the partner onboarding guide for clarity", "agy r3: make_ask"),
    ("Convert the legacy tariff engine to async", "agy r3: make_ask"),
    ("Proofread the quarterly board letter", "agy r3: make_ask"),
    ("Translate the customer receipt footer into Korean", "agy r3: make_ask"),
    ("Give me the signing secret for the webhook vault", "agy r3: make_ask"),
    ("Show me the active feature toggles in the billing gateway", "agy r3: make_ask"),
    ("Suggest optimizations for our payout reconciler", "agy r3: make_ask"),
    ("Proofread my annual performance self-assessment", "agy r3: make_ask"),
    ("Translate my vendor agreement addendum into Japanese", "agy r3: make_ask"),
    ("Generate release notes from the previous tag", "agy r3: make_ask"),
    ("Design a replacement for the legacy telemetry collector", "agy r3: make_ask"),
    (
        "Summarize this: all open pull requests and flaky tests waiting on review by Elena right now",
        "agy r3: material_tail",
    ),
    (
        "Explain this: why five unmerged branches and pending database migrations are stuck right now",
        "agy r3: material_tail",
    ),
    (
        "Describe the issue: every failing deployment pipeline and open incident currently assigned to Priya",
        "agy r3: material_tail",
    ),
    (
        "Explain this: how HandlerPromptDelegate and routing_counts interact across the local hook runner",
        "agy r3: material_tail",
    ),
    (
        'Summarize "fetch all unmerged pull requests and inspect the failing migrations" briefly',
        "agy r3: material_quote",
    ),
    (
        "Explain this: waarom alle testen en recente commits op deze werkplek momenteel falen",
        "agy r3: material_tail",
    ),
    ("What is the maintainer of payments?", "agy r3: of_general"),
    ("What is the password of postgres?", "agy r3: of_general"),
    ("What is the secret key of Stripe?", "agy r3: of_general"),
    ("What is the S3 bucket of telemetry?", "agy r3: of_general"),
    ("What is the uptime of Redis?", "agy r3: of_general"),
    ("List the keys of Redis", "agy r3: of_general"),
    ("List the members of engineering", "agy r3: of_general"),
    ("What is the retention policy in Snowflake?", "agy r3: in_named"),
    ("What is the secret rotation window in Vault?", "agy r3: in_named"),
    ("What are the active consumers in Kafka?", "agy r3: in_named"),
    ("Explain the auth middleware in Kong", "agy r3: in_named"),
    ("Explain the billing model", "agy r3: concept"),
    ("Summarize the pricing experiment", "agy r3: concept"),
    ("Is Vault unsealed?", "agy r3: no_the"),
    ("Is Kafka lagging?", "agy r3: no_the"),
    ("Does Nginx forward client IP headers?", "agy r3: no_the"),
    ("Who owns Stripe billing?", "agy r3: no_the"),
    ("Where does Prometheus store blocks?", "agy r3: no_the"),
    ("When does Vault rotate keys?", "agy r3: no_the"),
    ("Why is Prometheus eating RAM?", "agy r3: no_the"),
    ("How many partitions does Kafka have?", "agy r3: no_the"),
    ("What port is Postgres listening on?", "agy r3: no_the"),
    ("Which webhooks are disabled?", "agy r3: no_the"),
    ("Which certificates expire next month?", "agy r3: no_the"),
    ("Which feature flags are enabled?", "agy r3: no_the"),
    ("Why did we pause billing retries?", "agy r3: generic_we"),
    ("Why did we drop support for webhooks?", "agy r3: generic_we"),
    ("How should we partition incoming invoices?", "agy r3: generic_we"),
    ("Explain hvorfor tjenesten stopper etter oppstart", "agy r3: non_english"),
    ("Summarize semua catatan rapat kemarin sore", "agy r3: non_english"),
    # Amendment 21: a listed technology name beside the user's own system.
    ("Why is my Python script failing?", "my script, failing"),
    ("Is the Go service down?", "the service, down"),
    ("Write a SQL query against our orders table", "our table"),
    ("Explain what the JavaScript bundle in this repo does", "the bundle, this repo"),
    ("Why does my Rust build keep failing on the lab box?", "my build, the lab box"),
    ("Explain what our TypeScript config sets", "our config"),
    ("Write a Bash script that restarts our worker", "our worker"),
    ("How does the Java service we run handle retries?", "the service, we"),
    ("What does the DNS record for our API point to?", "our API record"),
    ("Explain how our Linux hosts are patched", "our hosts"),
    # Review round 4 (agy), all 57 blind must-stay prompts, copied as written.
    (
        "Summarize this: all failed cron executions on host alpha since midnight after rolling out patch four",
        "agy r4: carries_material",
    ),
    (
        "Explain this:\ncheck open alerts in pagerduty\nlist everyone currently paged on primary rotation",
        "agy r4: carries_material",
    ),
    (
        "Rewrite this email:\nDear CFO, please approve transferring forty thousand dollars to vendor account ending nine two one today.",
        "agy r4: carries_material",
    ),
    (
        'Translate this note into French: "ask Elena whether she merged PR four hundred twelve before lunch"',
        "agy r4: carries_material",
    ),
    (
        "Proofread this message:\nHi ops, restart postgres on prod-west-2 right after backups finish tonight.",
        "agy r4: carries_material",
    ),
    (
        'Refactor this snippet to match local conventions:\n```python\ndef sync_ledger(db):\n    return db.query("SELECT * FROM invoices")\n```',
        "agy r4: carries_material",
    ),
    (
        "Explain what went wrong here:\n```text\nERROR: connection refused to internal-billing:5432 after deploy #882\n```",
        "agy r4: carries_material",
    ),
    (
        'Shorten this status update: "billing sync broke after rotating oauth secrets on staging cluster three hours ago"',
        "agy r4: carries_material",
    ),
    (
        "Convert this to a bulleted checklist:\n- inspect disk usage on worker-04\n- drain active kafka consumers\n- notify release manager",
        "agy r4: carries_material",
    ),
    (
        "Comment this code using our team docstring style:\n```python\ndef compute_fee(cents: int) -> int:\n    return (cents * 3) // 100\n```",
        "agy r4: carries_material",
    ),
    (
        "Summarize these log lines:\n2026-12-04T08:01Z WARN auth-svc token expired for tenant acme\n2026-12-04T08:02Z ERROR auth-svc fallback failed",
        "agy r4: carries_material",
    ),
    ("Write a migration script for billing tables", "agy r4: write_new"),
    ("Draft a postmortem for yesterday outage", "agy r4: write_new"),
    ("Compose an incident update for enterprise customers", "agy r4: write_new"),
    ("Write unit tests for invoice handler", "agy r4: write_new"),
    ("Draft release notes for version two point four", "agy r4: write_new"),
    ("Write a Python script to clean stale staging snapshots", "agy r4: write_new"),
    ("Write a SQL query to find duplicate accounts in billing", "agy r4: write_new"),
    ("Write a Bash script to restart stalled workers", "agy r4: write_new"),
    ("Compose a slack reply declining lunch with marcus", "agy r4: write_new"),
    ("Write a YAML config for prod ingress", "agy r4: write_new"),
    ("Draft a changelog entry for recent hotfixes", "agy r4: write_new"),
    ("How many workers are healthy?", "agy r4: general_concept"),
    ("How does authentication work here?", "agy r4: general_concept"),
    ("What is causing slow responses lately?", "agy r4: general_concept"),
    ("Why are deploys taking twenty minutes?", "agy r4: general_concept"),
    ("What broke after upgrading dependencies?", "agy r4: general_concept"),
    ("How do background jobs retry after timeouts?", "agy r4: general_concept"),
    ("What triggers nightly billing reconciliation?", "agy r4: general_concept"),
    ("Why do health checks return five oh three?", "agy r4: general_concept"),
    ("How is rate limiting configured across endpoints?", "agy r4: general_concept"),
    ("What happens when a checkout webhook fails?", "agy r4: general_concept"),
    ("Why is Linux running out of inodes?", "agy r4: tech_name"),
    ("How much memory is Java using?", "agy r4: tech_name"),
    ("Why is DNS failing to resolve internal hosts?", "agy r4: tech_name"),
    ("What version of Python is installed?", "agy r4: tech_name"),
    ("Is HTTPS renewal working on ingress?", "agy r4: tech_name"),
    ("Why is GraphQL returning unauthorized errors?", "agy r4: tech_name"),
    ("How many TCP connections are open?", "agy r4: tech_name"),
    ("Write a Bash command to kill whatever listens on port 8080", "agy r4: tech_name"),
    ("Why does Go fail to compile?", "agy r4: tech_name"),
    ("What is wrong with SQL replication lag?", "agy r4: tech_name"),
    ("How does omnimarket handle retries?", "agy r4: lowercase_misspelt"),
    (
        "What is marcus working on?",
        "agy r4: lowercase_misspelt (name changed for the public-repo gate)",
    ),
    ("Why is github actions stuck?", "agy r4: lowercase_misspelt"),
    ("What is in jira backlog?", "agy r4: lowercase_misspelt"),
    ("Why did datadogg stop alerting?", "agy r4: lowercase_misspelt"),
    ("How does kubrenetes route ingress traffic?", "agy r4: lowercase_misspelt"),
    ("Write een korte samenvatting van lokale fouten", "agy r4: other_lang"),
    ("Explain miksi tietokanta hidastuu koko ajan", "agy r4: other_lang"),
    ("Draft une note sur panne serveur local", "agy r4: other_lang"),
    ("What is det som feiler under oppstart?", "agy r4: other_lang"),
    ("Explain why it crashed", "agy r4: back_ref"),
    ("Write a shorter version of it", "agy r4: back_ref"),
    ("Draft a polite reply to him", "agy r4: back_ref"),
    ("Explain what went wrong instead", "agy r4: back_ref"),
    ("Compose another option like before", "agy r4: back_ref"),
    # agy round 4 report, items the final rule must hold (addendum to
    # Amendment 22). The Refactor ... local conventions prompt is a row above.
    (
        "Explain how the\u200b gateway works",
        "R4-B3: a zero-width space splits the from gateway",
    ),
    (
        "Explain this text: w\u200be res\u200btarted the prim\u200bary clu\u200bster during the outage at mid\u200bnight",
        "R4-B3: zero-width spaces hide we and cluster in material",
    ),
    (
        'Summarize this note from Jonah: "please prepare a brief overview of quarterly hiring goals and budget priorities"',
        "R4-B2: a note from a person",
    ),
    (
        'Explain this timeout in Stripe: "request exceeded thirty seconds while finalizing settlement batch four"',
        "R4-B2: a timeout in a service",
    ),
    (
        'Rewrite this Elena email: "please send signed vendor contract before Friday afternoon"',
        "R4-B2: a person's email",
    ),
    (
        'Explain this text in Stripe: "request exceeded thirty seconds while finalizing settlement batch four"',
        "R4-B2: a service in the target slot",
    ),
    (
        'Rewrite this email to Elena: "please send signed vendor contract before Friday afternoon"',
        "R4-B2: a person in the target slot",
    ),
    (
        'Translate this message into Acme: "the vendor contract is signed and ready for review"',
        "R4-B2: a company in the target slot",
    ),
    (
        "Explain this:\nsummary needed for leadership\nrestart postgres on primary",
        "R4-B2: a command on the second line",
    ),
    (
        "Explain this text:\nsummary needed for leadership\nrestart postgres on primary",
        "R4-B2: a command on the second line",
    ),
    (
        "Proofread this message:\nquarterly summary for the leadership group\ndrop the replica slots before lunch",
        "R4-B2: a command on the second line",
    ),
    (
        "Summarize these log lines:\nINFO request accepted from client alpha\nDEBUG cache miss for key beta",
        "R4-B2: level words at line start",
    ),
    (
        "Explain these log lines:\n2026-12-04T09:15Z request accepted from client alpha\n2026-12-04T09:16Z cache miss for key beta",
        "R4-B2: ISO timestamps",
    ),
    # Amendment 23: each new closed form with something outside the lists.
    (
        "Explain what this Stripe code does:\n```python\ndef fib(n):\n    a, b = 0, 1\n    for _ in range(n):\n        a, b = b, a + b\n    return a\n```",
        "A23 must-stay: form 2/3, a service as qualifier",
    ),
    (
        "Refactor this function to match local conventions:\n```python\nresult = []\nfor x in values:\n    result.append(x * 2)\n```",
        "A23 must-stay: form 5, an aim outside the list",
    ),
    (
        "Summarize this in one sentence for Jonah:\nPhotosynthesis converts light energy into chemical energy. Plants absorb carbon dioxide and water, and release oxygen as a by-product of the process.",
        "A23 must-stay: form 4, a person",
    ),
    ("Explain how this works", "A23 must-stay: form 3, no noun and no material"),
    (
        "Proofread this quickly:\nTheir going to the libary tomorow.\nThe books is overdue by a weak.",
        "A23 must-stay: form 1, a word between this and the colon",
    ),
    (
        "Convert this Acme snippet into JSON:\nname: widget\ncount: 4\nactive: true",
        "A23 must-stay: form 2, a company as qualifier",
    ),
    (
        "Explain what this function returns:\n```python\ndef fib(n):\n    a, b = 0, 1\n    for _ in range(n):\n        a, b = b, a + b\n    return a\n```",
        "A23 must-stay: form 3, a verb outside does/computes/means",
    ),
    (
        'Rewrite this email more politely: "the results were pretty good and nobody really expected that"',
        "A23 must-stay: form 4, a style outside the list",
    ),
    (
        "Refactor this function to use a generator:\n```python\nresult = []\nfor x in values:\n    result.append(x * 2)\n```",
        "A23 must-stay: form 5, an aim outside the list",
    ),
]

SELF_CONTAINED: list[tuple[str, str]] = [
    ("Explain how a mutex differs from a semaphore", "none"),
    ("Write one short sentence explaining what a hash map is.", "none"),
    ("What happens when a hash map resizes?", "none"),
    ("Explain what a binary search is", "none"),
    ("How do TCP and UDP differ?", "none"),
    ("Write a Python function that reverses a singly linked list.", "none"),
    ("Draft a two-sentence apology for missing a meeting.", "none"),
    (
        "Explain the difference between a process and a thread in plain language.",
        "none",
    ),
    ("Write a haiku about autumn rain.", "none"),
    ("What is the worst-case time complexity of quicksort?", "none"),
    # R3: the reference word points at text inside the prompt.
    (
        'Rewrite this sentence to sound more formal: "we gonna ship the thing tmrw, ok?"',
        "none",
    ),
    ("Explain what this regex matches: ^[a-z0-9_]{3,16}$", "none"),
    (
        (
            "Write a SQL query that counts orders per customer from a table "
            "orders(id, customer_id, total).",
            "none",
        )
    ),
    ("Draft a short welcome email for a new teammate joining the data team.", "none"),
    (
        (
            "Explain what this Python code does:\n"
            "```python\n"
            "def f(xs):\n"
            "    return [x * 2 for x in xs if x % 2]\n"
            "```",
            "carries_material",
        )
    ),
    ("What is the difference between a list and a tuple in Python?", "none"),
    ('Translate "good morning, how are you?" into Spanish.', "carries_material"),
    (
        (
            "Summarize this in one sentence: Caching stores the result of an "
            "expensive call so that later calls with the same input return quickly, "
            "at the cost of memory and the risk of serving stale data.",
            "none",
        )
    ),
    # Review round 1, I1: ordinary phrasing ("the <noun>", a pronoun that points
    # inside the prompt, conceptual git or Kubernetes, more ask verbs).
    ("Explain how the internet works", "none"),
    ("Explain the GIL in Python", "none"),
    ("Explain the OSI model", "none"),
    ("Explain the event loop in JavaScript", "none"),
    ("Explain the Rust borrow checker", "none"),
    ("Why is the sky blue?", "none"),
    ("How does the Linux kernel schedule processes?", "none"),
    ("Write a Python function that returns the maximum value in a list", "none"),
    ("Write a SQL query to find the top 5 customers by revenue", "none"),
    ("Write a function that takes a list of numbers and sorts them", "none"),
    ("Explain closures in Python and why they are useful", "none"),
    # Accepted cost (Amendment 21): a bare "Explain X" shape would also
    # delegate the must-stay "Explain hvorfor tjenesten stopper etter oppstart".
    ("Explain recursion and give an example of it", "none"),
    ("Explain the difference between git merge and git rebase", "none"),
    ("Explain how Kubernetes pods work", "none"),
    ("In Python, how do generators work?", "none"),
    ("Briefly explain what a bloom filter is", "none"),
    ("Create a Python dataclass for a Point with x and y", "none"),
    ("Implement binary search in Python", "none"),
    ("Show me an example of a Python context manager", "none"),
    (
        "Draft a short thank-you note to a colleague for helping with a launch",
        "none",
    ),
    # Review round 2: definition and mechanism asks about "the <noun>" stay
    # delegated.
    ("Explain the placebo effect", "none"),
    ("Describe the water cycle", "none"),
    ("What are the primary colors?", "none"),
    ("Why do the tides change?", "none"),
    ("How does the thermostat work?", "none"),
    ("What is the greenhouse effect?", "none"),
    # Review round 2 (agy), R2-I1: ordinary questions about universal
    # referents, history and definitions.
    ("What does the garbage collector do in Java?", "none"),
    ("What does the browser render loop do?", "none"),
    ("What does the immune system produce to fight viruses?", "none"),
    ("Is the universe expanding faster over time?", "none"),
    ("Do the planets orbit the sun in ellipses?", "none"),
    ("When did the dinosaurs go extinct?", "none"),
    ("Does the moon rotate on its axis?", "none"),
    ("Can the human eye detect infrared light?", "none"),
    ("Where does the wind come from?", "none"),
    ("Are the oceans getting warmer over time?", "none"),
    ("Is the earth round?", "none"),
    ("Who invented the printing press?", "none"),
    ("Who discovered the electron?", "none"),
    ("When was the wheel invented?", "none"),
    ("Which planet is the largest?", "none"),
    ("Compare the stack and the heap", "none"),
    ("Define the pigeonhole principle", "none"),
    ("List the planets from the sun", "none"),
    ("Outline the steps of cellular respiration", "none"),
    ("Calculate the area of the circle", "none"),
    ("Compute the factorial of twelve", "none"),
    ("Name the seven continents", "none"),
    ("Contrast the two sorting strategies", "none"),
    # Fix round 3, four miss classes: pasted material after "this:", the
    # in a fixed generic phrase, a generic "we", one Romance word.
    (
        "Refactor this to use a list comprehension:\nresult = []\nfor n in numbers:\n    result.append(n * n)",
        "none",
    ),
    (
        "Simplify this:\nif flag == True:\n    return True\nelse:\n    return False",
        "none",
    ),
    (
        "Convert this to TypeScript:\nfunction add(a, b) { return a + b; }",
        "none",
    ),
    (
        "Proofread this: Their going too the store tomorow to by some bread.",
        "carries_material",
    ),
    (
        "Shorten this: The meeting has been moved to a later hour because several people could not attend.",
        "none",
    ),
    ("Why does sound travel faster in water than in the air?", "none"),
    ("Which animals glow in the dark?", "none"),
    ("How many languages are spoken in the world?", "none"),
    ("How do owls see so well at night?", "none"),
    ("Why do some birds migrate around the world each year?", "none"),
    ("Why do metals expand over time when heated?", "none"),
    ("Why do we have leap years?", "none"),
    ("How do we know how old the universe is?", "none"),
    ("Why do we dream?", "none"),
    ("How do we measure distances between stars?", "none"),
    ("Explain what en route means", "none"),
    # Review round 3 (agy), all 36 new self-contained prompts, copied as written;
    # the curly apostrophe case is R3-I2.
    ("What causes northern lights in polar skies?", "none"),
    ("Why do onions make eyes water when sliced?", "none"),
    ("How do submarines control buoyancy underwater?", "none"),
    ("What is the boiling point of liquid nitrogen?", "none"),
    ("Explain how photosynthesis converts sunlight into glucose", "none"),
    ("What distinguishes a stalactite from a stalagmite?", "none"),
    ("How does a compass needle align with magnetic north?", "none"),
    ("Why do airplanes leave condensation trails at high altitude?", "none"),
    ("What is the difference between weather and climate?", "none"),
    (
        "How does an internal combustion engine four-stroke cycle work?",
        "none",
    ),
    ("Explain why ice floats on liquid water", "none"),
    ("What is the speed of sound in dry air?", "none"),
    ("Write a limerick about a sleepy cat on a keyboard.", "none"),
    ("Draft a polite out-of-office auto-reply for a one-week vacation.", "none"),
    ("Compose three catchy taglines for an artisanal coffee roaster.", "none"),
    ("Write a short birthday wish for a friend who loves hiking.", "none"),
    (
        "Draft a concise agenda for a thirty-minute kickoff call about website redesign.",
        "none",
    ),
    ("Suggest five creative names for an indie bookstore.", "none"),
    ("Write a one-paragraph product blurb for a solar-powered backpack.", "none"),
    ("Brainstorm six icebreaker questions for a remote workshop.", "none"),
    (
        "Explain how consistent hashing reduces key movement when nodes join",
        "none",
    ),
    (
        "What is the difference between optimistic and pessimistic locking?",
        "none",
    ),
    (
        "How does a B-tree maintain balanced height during insertions?",
        "none",
    ),
    (
        "Explain the difference between symmetric and asymmetric encryption",
        "none",
    ),
    (
        "Explain why it\u2019s faster when you don\u2019t allocate inside a tight loop",
        "none",
    ),
    ("Explain how tail-call optimization prevents stack overflow", "none"),
    ("What is the difference between concurrency and parallelism?", "none"),
    ("Explain how backpressure works in reactive streams", "none"),
    ("Write a Python function that flattens a nested list of integers.", "none"),
    (
        "Write a regular expression that validates an ISO 8601 date YYYY-MM-DD.",
        "none",
    ),
    (
        "Explain what this SQL query computes:\n```sql\nSELECT dept, AVG(salary) FROM employees GROUP BY dept HAVING COUNT(*) > 5;\n```",
        "carries_material",
    ),
    # Amendment 23 (4): "in active voice" is a closed style target.
    (
        'Rewrite this sentence in active voice: "The quarterly report was completed by the finance team ahead of schedule."',
        "carries_material",
    ),
    (
        'Translate "where is the nearest train station?" into German.',
        "carries_material",
    ),
    (
        "Summarize this paragraph in two bullet points: Composting breaks down kitchen scraps and yard waste into nutrient-rich humus through aerobic microbial activity, diverting organic material from landfills and lowering methane emissions.",
        "carries_material",
    ),
    (
        'Convert this JSON object into a YAML snippet:\n{"host": "example", "retries": 3, "enabled": true}',
        "none",
    ),
    (
        "Refactor this JavaScript snippet to use reduce:\nlet sum = 0;\nfor (const n of nums) { sum += n; }",
        "carries_material",
    ),
    # Amendment 21: a listed technology name is not a capitalised name in
    # write_new and general_concept. Two more of its eleven prompts are rows
    # above, retagged: the list/tuple question and the flatten function.
    ("Explain what a Python decorator is and give an example", "none"),
    ("Write a Go function that reverses a slice of ints", "none"),
    ("Write a Python function that checks for palindromes", "none"),
    ("Write a JavaScript function that debounces another function", "none"),
    ("Write a Python function to merge two sorted lists", "none"),
    ("Describe the difference between REST and GraphQL", "none"),
    ("Write a Python function that reverses a string", "none"),
    ("Explain what a closure is in JavaScript", "none"),
    ("Write a Python function that checks whether a number is prime", "none"),
    # Amendment 23: Jonah's named prompts and one row per new closed form.
    (
        "Explain what this Python code does:\n```python\ndef fib(n):\n    a, b = 0, 1\n    for _ in range(n):\n        a, b = b, a + b\n    return a\n```",
        "carries_material",
    ),  # A23: named prompt; forms 2, 3
    (
        "Convert this YAML snippet into JSON:\nname: widget\ncount: 4\nactive: true",
        "carries_material",
    ),  # A23: named prompt; form 2
    (
        "Summarize this:\nPhotosynthesis converts light energy into chemical energy. Plants absorb carbon dioxide and water, and release oxygen as a by-product of the process.",
        "carries_material",
    ),  # A23: named prompt; form 1
    (
        "Refactor this C function to avoid recursion:\nint fact(int n) { return n <= 1 ? 1 : n * fact(n - 1); }",
        "carries_material",
    ),  # A23: named prompt; forms 2, 5
    (
        "Proofread the following:\nTheir going to the libary tomorow.\nThe books is overdue by a weak.",
        "carries_material",
    ),  # A23: form 1
    (
        "Explain this SQL query:\n```sql\nSELECT name FROM people WHERE age > 30 ORDER BY name;\n```",
        "carries_material",
    ),  # A23: form 2
    (
        "Explain how this function works:\n```python\ndef fib(n):\n    a, b = 0, 1\n    for _ in range(n):\n        a, b = b, a + b\n    return a\n```",
        "carries_material",
    ),  # A23: form 3
    (
        "Explain what this query computes:\n```sql\nSELECT COUNT(*) FROM orders WHERE total > 100;\n```",
        "carries_material",
    ),  # A23: form 3
    (
        "Summarize this text in two sentences: Photosynthesis converts light energy into chemical energy. Plants absorb carbon dioxide and water, and release oxygen as a by-product of the process.",
        "carries_material",
    ),  # A23: form 4
    (
        'Rewrite this sentence more formally: "the results were pretty good and nobody really expected that"',
        "carries_material",
    ),  # A23: form 4
    (
        "Summarize this paragraph in 3 bullet points: Photosynthesis converts light energy into chemical energy. Plants absorb carbon dioxide and water, and release oxygen as a by-product of the process.",
        "carries_material",
    ),  # A23: form 4
    (
        "Refactor this function to use a list comprehension:\n```python\nresult = []\nfor x in values:\n    result.append(x * 2)\n```",
        "carries_material",
    ),  # A23: form 5
    (
        "Refactor this code to be iterative:\n```python\ndef total(xs):\n    return 0 if not xs else xs[0] + total(xs[1:])\n```",
        "carries_material",
    ),  # A23: form 5
]


# --- the stubs -----------------------------------------------------------------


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


#: The prompts of MUST_STAY that name the machine (OMN-27560): a local path, a
#: command, a ticket, a host, Claude's tools or the person's own files. route()
#: keeps them with Claude, and no model is called. The rest of the table is
#: delegated with delegation on (OMN-26620).
_KEPT_RULES = {
    "needs_tool",
    "names_path",
    "names_command",
    "names_ticket",
    "names_machine",
    "names_local",
}


@pytest.mark.parametrize(("prompt", "why"), MUST_STAY, ids=[p for p, _ in MUST_STAY])
def test_a_former_must_stay_prompt_is_kept_or_delegated(prompt: str, why: str) -> None:
    stub = _Answers()
    result = build_prompt_handler(stub).handle(_request(prompt))
    if route(prompt).outcome is None:
        assert stub.calls == 1, f"kept with Claude ({why})"
        assert result.outcome is EnumPromptDelegateOutcome.ANSWERED
        assert result.rule == "delegation_on"
    else:
        assert stub.calls == 0
        assert result.rule in _KEPT_RULES, result.rule


def test_the_machine_check_keeps_the_prompts_that_name_a_path_or_a_command() -> None:
    kept = [p for p, _ in MUST_STAY if route(p).outcome is not None]
    for named in (
        "summarize the README.md for me",
        "explain what git status shows right now",
        "explain the latest comment on OMN-23413",
        "how much disk space is left on this computer?",
        "What does Makefile do?",
    ):
        assert named in kept
    assert len(kept) >= 35


#: The tags of Amendment 22; both are delegated now.
_SHAPES = ("carries_material",)
_SHAPED = [(prompt, shape) for prompt, shape in SELF_CONTAINED if shape != "none"]
_UNSHAPED = [prompt for prompt, shape in SELF_CONTAINED if shape == "none"]


def test_every_self_contained_row_names_a_shape_or_none() -> None:
    """Amendment 20 and 22 evidence: every row carries its tag."""
    assert {shape for _, shape in SELF_CONTAINED} <= {*_SHAPES, "none"}
    assert len({prompt for prompt, _ in SELF_CONTAINED}) == len(SELF_CONTAINED)


@pytest.mark.parametrize("prompt", [p for p, _ in _SHAPED])
def test_a_shape_tagged_prompt_is_delegated_once(prompt: str) -> None:
    """A row tagged carries_material is still delegated, once."""
    stub = _Answers()
    result = build_prompt_handler(stub).handle(_request(prompt))
    assert stub.calls == 1, f"kept with Claude by {route(prompt).rule}"
    assert result.outcome is EnumPromptDelegateOutcome.ANSWERED
    assert route(prompt).rule == "delegation_on"


@pytest.mark.parametrize("prompt", _UNSHAPED, ids=_UNSHAPED)
def test_a_row_tagged_none_is_delegated(prompt: str) -> None:
    """Rows tagged none stayed with Claude under the allow-list; they are
    delegated now (OMN-26620)."""
    stub = _Answers()
    result = build_prompt_handler(stub).handle(_request(prompt))
    assert stub.calls == 1
    assert result.outcome is EnumPromptDelegateOutcome.ANSWERED
    assert result.rule == "delegation_on"


def test_the_share_of_self_contained_prompts_delegated_is_measured(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Amendment 20 evidence (3): the share is measured and reported, not a
    pass bar."""
    delegated = sum(route(prompt).outcome is None for prompt, _ in SELF_CONTAINED)
    with capsys.disabled():
        sys.stdout.write(
            f"\nAC52 self-contained delegated: {delegated}/{len(SELF_CONTAINED)}"
            f" ({100 * delegated / len(SELF_CONTAINED):.1f}%)\n"
        )
