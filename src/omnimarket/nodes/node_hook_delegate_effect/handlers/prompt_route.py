# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which prompts the hook may delegate: an allow-list decided in code (OMN-23413 AC52).

A prompt is delegated only when it is self-contained: it asks to write, explain
or draft from text already in the prompt, or asks a general question. Anything
that names a file, path, command, account, service or the user's machine,
needs a tool, asks about live state, or refers back to the conversation goes to
Claude, and no model is called. The model's decline stays as a backstop; it is
no longer the decision.

Every route carries the rule that decided it, so each routing decision can be
logged and misroutes counted (AC53).
"""

from __future__ import annotations

import re
from typing import NamedTuple

from omnimarket.nodes.node_hook_delegate_effect.models import EnumPromptDelegateOutcome

SKIP_PREFIX = "@claude"

# --- the early exits, unchanged -------------------------------------------------

#: How Claude Code writes a pasted image into the prompt text; the image itself
#: is never in the hook's input, so a delegated model could only guess at it.
_IMAGE = re.compile(r"\[Image #\d+\]")
#: How Claude Code opens a prompt the user did not type (read in this Mac's
#: transcripts 2026-11-15): peer-session messages, subagent reports, task and
#: system notifications, and the output of a local slash command.
_NOT_FROM_USER = re.compile(
    r"<(cross-session-message|agent-message|task-notification|local-command-caveat|"
    r"local-command-stdout|command-name)[\s>]|\[SYSTEM NOTIFICATION\b"
)

# --- prompts that steer the session -------------------------------------------

#: Words that approve or steer the session; the guards count an exact
#: "YES <id>" only when the session itself sees it (seen 2026-11-15: two
#: approvals and five "continue" were answered by a delegated model).
_CONTROL = re.compile(
    r"(?:yes|y|no|n|ok|okay|continue|cont|go|proceed|do it|stop|wait|retry|lgtm"
    r"|approve|approved|i\s+mean)\b",
    re.IGNORECASE,
)
#: A prompt this short leans on the conversation ("fix all", "check and do"),
#: unless it asks what a term means ("What is memoization?").
_SHORT_WORDS = 3
_DEFINITION = re.compile(
    r"(?:what|who)(?:\s+(?:is|are)|'s)\s+(?:an?\s+)?[\w-]+\s*\??$", re.IGNORECASE
)
#: A delegate cannot approve an action for the person; conceptual permission
#: questions are still eligible.
_PERMISSION_REQUEST = re.compile(
    r"(?:(?:one|a|single)\s+command\s+for\s+(?:all\s+)?(?:permissions?|approvals?)\b"
    r"|(?:can|may)\s+(?:i|we)\b"
    r"|(?:i|we)\s+(?:need|want|request|require)\s+(?:permission|approval|authorization)\b"
    r"|(?:generate|give|write|send)\b.*\b(?:permission|approval|authorization|YES)\b)",
    re.IGNORECASE,
)

# --- what ties a prompt to the session ----------------------------------------

#: A request for Claude's own tools or agents (interactive test 2026-11-26, run
#: 664). The verb must be an instruction: "How do agents use tools?" is a question.
_CLAUDE_TOOLS = re.compile(
    r"(?:^|[.;:!?,]\s*|\b(?:please|and|then|you|to)\s+)"
    r"(?:use|call|launch|spawn|start|invoke|dispatch)\s+"
    r"(?:(?:the|a|an|one|two|three|some|your)\s+)?(?:[\w-]+\s+){0,2}?"
    r"(?:tool|tools|sub-?agents?|agents?)\b",
    re.IGNORECASE,
)
_PATH = re.compile(
    r"(?:^|[\s(\"'`])(?:~|\.{1,2})?/\w"  # /etc, ~/x, ./x, ../x
    r"|\b\w[\w.-]*/[\w.-]+/[\w.-]*"  # a/b/c
    r"|\b[\w-]+\.(?:py|pyi|md|json|jsonl|ya?ml|toml|txt|js|mjs|cjs|ts|tsx|jsx|sh"
    r"|cfg|ini|env|lock|log|csv|tsv|html|css|rs|go|java|rb|sql|ipynb|xml|conf)\b"
    r"|\bREADME\b",
    re.IGNORECASE,
)
_COMMAND = re.compile(
    r"\bgit\s+(?:status|log|diff|show|push|pull|fetch|commit|add|rebase|merge|stash"
    r"|checkout|switch|branch|reset|blame|bisect|clone|remote|tag)\b"
    r"|\b(?:docker|podman)\s+(?:ps|logs|run|exec|build|compose|images|pull|push"
    r"|inspect|stop|start|rm)\b"
    r"|\b(?:kubectl|helm)\s+\w"
    r"|\b(?:npm|pnpm|yarn|pip|uv|brew|apt|apt-get|cargo)\s+(?:install|run|test|build"
    r"|add|remove|sync|update|upgrade|list|publish)\b"
    r"|\b(?:onex|gh|systemctl|journalctl|ssh|scp|curl|wget|psql|terraform|gcloud)\b"
    r"|(?:^|\s)-{1,2}[a-zA-Z][\w-]*",  # a command-line flag
    re.IGNORECASE,
)
#: A ticket or issue key (OMN-123); case-sensitive, so "utf-8" is not one.
_TICKET = re.compile(
    r"\b(?!(?:SHA|UTF|ISO|RFC|AES|PEP|MD|HTTP|TLS|SSL)-)[A-Z][A-Z0-9]{1,9}-\d+\b"
)
#: An account or service the user works in. Checked in the instruction only:
#: text the prompt carries may mention one ("Summarize this: Kubernetes ...").
_SERVICE_NAME = re.compile(
    r"\b(?:slack|linear|github|gitlab|bitbucket|jira|notion|confluence|gmail|outlook"
    r"|vercel|heroku|netlify|aws|gcp|azure|sentry|datadog|grafana|pagerduty"
    r"|kubernetes|k8s)\b",
    re.IGNORECASE,
)
#: A PR or issue number, or CI by name (case-sensitive: "ci" is not CI).
_ISSUE_NUMBER = re.compile(r"\w?#\d+\b|\bPR\s*#?\d+\b|\bCI\b")
_MACHINE = re.compile(
    r"\b(?:localhost|disk\s+space|(?:ram|cpu|memory)\s+usage|open\s+ports?"
    r"|env(?:ironment)?\s+var(?:iable)?s?)\b"
    r"|\b(?:my|this|our|the)\s+(?:machine|computer|laptop|mac|pc|box|desktop)\b"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b",
    re.IGNORECASE,
)
#: Words that only make sense against the user's live system.
_LIVE_STATE = re.compile(
    r"\b(?:right\s+now|currently|at\s+the\s+moment|so\s+far|today|yesterday|tonight"
    r"|this\s+(?:morning|afternoon|evening|week)|latest|installed|anymore"
    r"|taking\s+so\s+long|stuck|hanging|hung"
    r"|last\s+(?:night|week|month|run|build|deploy|release)"
    r"|uncommitted|unstaged|untracked|unpushed|unmerged)\b"
    r"|\b(?:what|who|when|where|why|how)\s+did\s+\w+(?:\s+\w+){0,2}\s+(?:say|do|write"
    r"|post|send|mention|decide|change|break|ask|reply|answer)\b"
    r"|^(?:is|are|was|were|did|has|have|does|do)\s+"
    r"(?:the|my|our|your|this|that|these|those|it|we|you)\b",
    re.IGNORECASE,
)
#: Words that point back at the conversation whatever else the prompt holds.
_REFERS_BACK = re.compile(
    r"\b(?:above|earlier|previous(?:ly)?|before|again|same\s+as|as\s+i\s+said"
    r"|we\s+(?:discussed|talked\s+about|said|wrote|did|added|built|changed|got|saw"
    r"|have|had)"
    r"|\byour\b"
    r"|you\s+(?:said|mentioned|suggested|wrote|proposed|made|did|added|built|changed"
    r"|found|ran|gave|showed)"
    r"|last\s+time|the\s+other\s+one|do\s+(?:it|that|this)|try\s+again"
    r"|i\s+(?:just\s+)?(?:pasted|sent|shared|ran|posted|attached|uploaded))\b"
    r"|^(?:and|also|so|then|but|or|plus)\b"
    r"|^(?:(?:and|also)\s+)?(?:what|how)\s+about\b",  # run ae9da52b (AC46)
    re.IGNORECASE,
)
#: Pronouns that point back at the conversation unless the prompt carries the
#: text they point at ("Rewrite this sentence: ..."). "that" counts only where
#: it cannot be a relative pronoun ("a function that reverses ...").
_DEICTIC = re.compile(
    r"\b(?:it|its|this|these|those|them|they)\b"
    r"|(?:^|\b(?:explain|fix|do|try|rewrite|undo|revert|about|like|with|to|on|for|of"
    r"|is|was|in|from|summari[sz]e|draft|describe)\s+)that\b"
    r"|\bthat\s+(?:error|issue|one|thing|bug|problem|output|message|file|change|changes"
    r"|test|step|part|code|command|again|way)\b"
    r"|\bthat\s*[?.!]?\s*$",
    re.IGNORECASE,
)
#: Questions about the user's own installation (2026-11-16, kept from the
#: deny-list because each was recorded answered wrongly).
_LOCAL_STATE_QUESTION = re.compile(
    r"(?:why|what|how|where|which)\b.*\b(?:my|our|this|current)\b.*"
    r"\b(?:installation|hook|dashboard|onex|claude|terminal|answer|text)\b"
    r"|why\b.*(?:\byellow\b.*\b(?:text|answer)\b"
    r"|\b(?:text|answer)\b.*\byellow\b)",
    re.IGNORECASE,
)
#: A definite or possessive reference to something of the user's.
_LOCAL = re.compile(
    r"\b(?:the|my|our)\s+(?:[\w-]+\s+){0,2}?"
    r"(?:files?|folders?|director(?:y|ies)|repos?|repository|repositories|codebase"
    r"|project|workspace|worktree|branch(?:es)?|commits?|changes|diff|prs?"
    r"|pull\s+requests?|tickets?|issues?|dashboard|servers?|services?|hosts?|machines?"
    r"|computer|laptop|disk|terminal|shell|logs?|config(?:uration)?|settings|env"
    r"|environment|database|db|cluster|deploy(?:ment)?s?|pipeline|builds?|tests?|ci"
    r"|errors?|output|hooks?|install(?:ation)?|accounts?|username|password|inbox"
    r"|channel|thread|docs?|lab|staging|production|prod|app|site|page|scripts?|runs?"
    r"|session|chat|conversation|messages?|comments?|plan|spec)\b",
    re.IGNORECASE,
)

#: "the ..." that names something general, not something of the session's.
_GENERAL_HEAD = frozenset(
    [
        "difference",
        "differences",
        "trade-offs",
        "tradeoffs",
        "pros",
        "cons",
        "purpose",
        "meaning",
        "definition",
        "concept",
        "idea",
        "role",
        "history",
        "origin",
        "benefits",
        "benefit",
        "advantages",
        "advantage",
        "disadvantages",
        "disadvantage",
        "following",
        "nth",
        "kth",
        "first",
        "second",
        "third",
        "best",
        "fastest",
        "simplest",
        "easiest",
        "right",
        "correct",
        "cleanest",
        "standard",
        "usual",
        "proper",
        "worst-case",
        "average-case",
    ]
)
_GENERAL_KIND = frozenset(
    [
        "pattern",
        "patterns",
        "principle",
        "principles",
        "theorem",
        "paradox",
        "fallacy",
        "problem",
        "law",
        "laws",
        "notation",
        "algorithm",
        "example",
    ]
)
_CONNECTOR = frozenset({"of", "between", "to"})
_SPECIFIC = frozenset(
    [
        "the",
        "this",
        "that",
        "these",
        "those",
        "my",
        "our",
        "your",
        "his",
        "her",
        "their",
        "its",
    ]
)
_WORD = re.compile(r"[\w'-]+|[^\w\s]")


def _definite_reference(instruction: str) -> bool:
    """Whether the instruction says "the X" of something the prompt never gives.

    "the difference between", "the observer pattern", "the purpose of a
    Dockerfile" are general; "the handler", "the warning we got", "the next
    step" point at the session (held-out prompts, 2026-12-04)."""
    words = [w.lower() for w in _WORD.findall(instruction)]
    for i, word in enumerate(words):
        if word != "the":
            continue
        after = words[i + 1 : i + 6]
        if not after or not after[0][0].isalnum():
            return True
        if after[0] in _GENERAL_HEAD:
            continue
        general = False
        for j, nxt in enumerate(after):
            if not nxt[0].isalnum():
                break
            if nxt in _GENERAL_KIND:
                general = True
                break
            if j and nxt in _CONNECTOR:
                follow = after[j + 1] if j + 1 < len(after) else ""
                general = bool(follow) and follow not in _SPECIFIC
                break
        if not general:
            return True
    return False


# --- what may be delegated ----------------------------------------------------

_POLITE = re.compile(
    r"^(?:(?:please|kindly|now)\s+)*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?"
    r"|help\s+me\s+(?:to\s+)?"
    r"|i(?:'d|\s+would)\s+like\s+(?:you\s+)?to\s+"
    r"|i\s+(?:want|need)\s+(?:you\s+)?to\s+)?"
    r"(?:please\s+)?",
    re.IGNORECASE,
)
_ASK = re.compile(
    r"(?:write|draft|compose|rewrite|rephrase|reword|paraphrase|translate|summari[sz]e"
    r"|explain|describe|define|compare|contrast|outline|generate|suggest|list|proofread"
    r"|convert|give\s+(?:me\s+)?(?:an?\s+)?(?:example|definition|overview|analogy"
    r"|summary|explanation)|tell\s+me\s+(?:about|what|why|how))\b",
    re.IGNORECASE,
)
_WH_QUESTION = re.compile(
    r"(?:what(?:'s|s)?|why|how|when|where|which|who|whose)\b", re.IGNORECASE
)
#: A yes/no question counts only when it ends in "?": "do check the links" is
#: an instruction (run 9687abf1, AC46).
_AUX_QUESTION = re.compile(
    r"(?:is|are|was|were|do|does|did|can|could|should|would|will|has|have)\b",
    re.IGNORECASE,
)
#: Asks that make something new; "my" or "our" in them is subject matter
#: ("Draft a note to my team ..."), not the user's system.
_MAKE = re.compile(
    r"(?:write|draft|compose|rewrite|rephrase|reword|paraphrase|translate|proofread"
    r"|generate|suggest)\b",
    re.IGNORECASE,
)
_PERSONAL = re.compile(
    r"\b(?:my|our|mine|ours|am\s+i|i\s+am|i'm|i\u2019m)\b", re.IGNORECASE
)
_ASKS_SOMEONE = re.compile(r"(?:can|could|would|will)\s+(?:you|we)\b", re.IGNORECASE)

# --- the text the prompt carries ----------------------------------------------

_FENCE = re.compile(r"```.*?(?:```|$)", re.DOTALL)
_QUOTED = re.compile(
    r"\"[^\"\n]{2,}\"|“[^”\n]{2,}”|(?:^|(?<=\s))'[^'\n]{2,}'(?=[\s.,;:!?]|$)"
)
_INLINE_TAIL = re.compile(r":\s+\S|\n\s*\S")


class PromptRoute(NamedTuple):
    """Where one prompt goes and the rule that decided it."""

    #: None: delegate. Otherwise why the prompt goes to Claude.
    outcome: EnumPromptDelegateOutcome | None
    rule: str


def _parts(text: str) -> tuple[str, str, bool]:
    """The text without quoted or fenced material, its instruction, and whether
    the prompt carries the material it asks about."""
    body = _QUOTED.sub(" ", _FENCE.sub(" ", text))
    tail = _INLINE_TAIL.search(body)
    inline = body != text or tail is not None
    return body, (body[: tail.start()] if tail else body).strip(), inline


def _stays(rule: str) -> PromptRoute:
    return PromptRoute(EnumPromptDelegateOutcome.NOT_SELF_CONTAINED, rule)


def route(prompt: str) -> PromptRoute:
    """Where ``prompt`` goes: delegated only when it is self-contained."""
    text = prompt.strip()
    if not text:
        return PromptRoute(EnumPromptDelegateOutcome.EMPTY, "empty")
    if text.startswith("/"):
        return PromptRoute(EnumPromptDelegateOutcome.SLASH_COMMAND, "slash_command")
    if _NOT_FROM_USER.match(text):
        return PromptRoute(EnumPromptDelegateOutcome.NOT_FROM_USER, "not_from_user")
    if text[: len(SKIP_PREFIX)].lower() == SKIP_PREFIX:
        return PromptRoute(EnumPromptDelegateOutcome.SKIPPED, "at_claude")
    if _IMAGE.search(text):
        return PromptRoute(EnumPromptDelegateOutcome.HAS_IMAGE, "image")
    if _CONTROL.match(text):
        return PromptRoute(EnumPromptDelegateOutcome.CONTROL, "control_word")
    if len(text.split()) <= _SHORT_WORDS and not _DEFINITION.match(text):
        return PromptRoute(EnumPromptDelegateOutcome.CONTROL, "short")
    if _PERMISSION_REQUEST.match(text):
        return PromptRoute(EnumPromptDelegateOutcome.CONTROL, "permission")
    body, instruction, inline = _parts(text)
    if _CLAUDE_TOOLS.search(body):
        return _stays("needs_tool")
    if _PATH.search(body):
        return _stays("names_path")
    if _COMMAND.search(body):
        return _stays("names_command")
    if (
        _SERVICE_NAME.search(instruction)
        or _ISSUE_NUMBER.search(body)
        or _TICKET.search(body)
    ):
        return _stays("names_service")
    if _MACHINE.search(body):
        return _stays("names_machine")
    if _LIVE_STATE.search(instruction):
        return _stays("live_state")
    if _REFERS_BACK.search(instruction):
        return _stays("refers_back")
    if not inline and _DEICTIC.search(instruction):
        return _stays("refers_back")
    if _LOCAL.search(instruction) or _LOCAL_STATE_QUESTION.match(instruction):
        return _stays("names_local")
    if _definite_reference(instruction):
        return _stays("definite_reference")
    asked = _POLITE.sub("", instruction, count=1)
    if _PERSONAL.search(instruction) and not _MAKE.match(asked):
        return _stays("personal")
    if _ASK.match(asked):
        return PromptRoute(None, "self_contained_ask")
    if _WH_QUESTION.match(instruction) or (
        not _ASKS_SOMEONE.match(instruction)
        and _AUX_QUESTION.match(instruction)
        and text.endswith("?")
    ):
        return PromptRoute(None, "self_contained_question")
    return _stays("no_ask")


def skip_reason(prompt: str) -> EnumPromptDelegateOutcome | None:
    """Why this prompt goes to Claude without delegation, or None to delegate it."""
    return route(prompt).outcome
