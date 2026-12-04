# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which prompts the hook may delegate: an allow-list decided in code (OMN-23413 AC52).

A prompt is delegated only when it is self-contained: it asks to write, explain
or draft from text already in the prompt, or asks a general question. Anything
that names a file, path, command, ticket, account, service, host or code
identifier, needs a tool, asks about live state, speaks about the user or the
assistant, or refers back to the conversation goes to Claude, and no model is
called. When unsure, the prompt stays with Claude. The model's decline stays as
a backstop; it is no longer the decision.

Paths, commands, tickets and hosts are looked for everywhere, quoted and
backticked spans and pasted code included. The session checks (reference back,
the user, workspace nouns, services, live state) read the whole prompt except
fenced code (review round 1, B1 and B2).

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
#: A prompt this short leans on the conversation ("fix all", "What's next?"),
#: unless it asks what a general term means ("What is a monad?", "Define
#: memoization"). A bare name ("What is omnimarket?") may be the user's own.
_SHORT_WORDS = 3
_DEFINITION = re.compile(
    r"(?:(?:what|who)\s+(?:is|are)\s+an?\s+[\w-]+|define\s+[a-z][\w-]*)\s*[?.]?$",
    re.IGNORECASE,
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

# --- what ties a prompt to the machine (read everywhere, quotes and code too) --

#: A request for Claude's own tools or agents (interactive test 2026-11-26, run
#: 664). The verb must be an instruction: "How do agents use tools?" is a question.
_CLAUDE_TOOLS = re.compile(
    r"(?:^|[.;:!?,]\s*|\b(?:please|and|then|you|to)\s+)"
    r"(?:use|call|launch|spawn|start|invoke|dispatch)\s+"
    r"(?:(?:the|a|an|one|two|three|some|your)\s+)?(?:[\w-]+\s+){0,2}?"
    r"(?:tool|tools|sub-?agents?|agents?)\b",
    re.IGNORECASE,
)
_EXT = (
    r"py|pyi|md|rst|json|jsonl|ya?ml|toml|txt|js|mjs|cjs|ts|tsx|jsx|sh|bash|zsh"
    r"|cfg|ini|env|lock|log|csv|tsv|html?|css|scss|rs|go|java|kt|swift|scala|rb|php"
    r"|lua|pl|c|h|cc|cpp|hpp|cs|sql|ipynb|xml|conf|tf|hcl|proto|gradle|mk|cmake"
    r"|bat|ps1|vue|svelte|zig|ex|exs|dart|plist|pem|key|crt|db|sqlite|parquet"
)
#: Libraries named like a file ("Node.js") are not files.
_NAMED_LIKE_A_FILE = (
    r"(?<!\bnode)(?<!\bnext)(?<!\bvue)(?<!\breact)(?<!\bexpress)(?<!\bnuxt)"
    r"(?<!\bthree)(?<!\bd3)(?<!\bchart)(?<!\bember)(?<!\bangular)(?<!\bdeno)"
)
_PATH = re.compile(
    r"(?:^|[\s(\"'`=:])(?:~|\.{1,2})?/[\w.~-]"  # /etc, ~/x, ~/.bashrc, ./x, ../x
    r"|(?:^|[\s(\"'`=])~(?:[\s\"'`)]|$)"  # ~ alone, the home folder
    r"|\b\w[\w.-]*/[\w.-]+/[\w.-]*"  # a/b/c
    r"|\b(?:src|lib|libs|tests?|docs?|scripts?|bin|app|apps|pkg|cmd|internal|config"
    r"|configs|packages|node_modules|build|dist|tmp|var|etc|usr|home)/[\w.-]+"
    rf"|\b[\w-]+/[\w.-]+\.(?:{_EXT})\b"  # dir/file.ext
    rf"|\b[\w-]+{_NAMED_LIKE_A_FILE}\.(?:{_EXT})\b"  # file.ext
    # a dotfile (.env, .gitignore); "a .txt file" or "all .py files" is a type
    r"|(?<!\ba\s)(?<!\ban\s)(?<!\ball\s)(?<!\bany\s)(?<!\bevery\s)(?<!\beach\s)"
    r"(?:^|(?<=[\s(\"'`]))\.(?!net\b)[a-z][\w.-]*"
    r"|\b(?:README|CHANGELOG|LICENSE|CODEOWNERS|CONTRIBUTING)\b",
    re.IGNORECASE,
)
#: A file named without an extension; "a Dockerfile" is the general idea.
_EXTENSIONLESS = re.compile(
    r"(?<!\ban\s)(?<!\ba\s)\b(?:Makefile|Dockerfile|Containerfile|Jenkinsfile"
    r"|Procfile|Gemfile|Rakefile|Vagrantfile|Brewfile|Pipfile|Justfile|Taskfile"
    r"|Caddyfile|Tiltfile)\b",
    re.IGNORECASE,
)
#: Commands that read or change the user's own state. A conceptual git verb
#: ("git merge and git rebase") is a general question; a state-reading one
#: ("git status") is not.
_COMMAND = re.compile(
    r"\bgit\s+(?:status|log|diff|show|stash|branch|blame|reflog|remote|ls-files"
    r"|shortlog|describe)\b"
    r"|\b(?:docker|podman)\s+(?:ps|logs|images|inspect|stats|volume|network"
    r"|compose\s+(?:ps|logs))\b"
    r"|\b(?:kubectl|helm|systemctl|journalctl|launchctl|brew|apt|apt-get|dnf|yum"
    r"|gh|onex|wf|ssh|scp|rsync|curl|wget|psql|redis-cli|terraform|gcloud"
    r"|az|aws\s+[a-z]|lsof|netstat|htop|nvidia-smi|crontab|tmux)\b"
    r"|\b(?:npm|pnpm|yarn|pip|pipx|uv|cargo|poetry|make|pytest|ruff|mypy|tox|nox"
    r"|pre-commit)\s+(?:install|run|test|build|add|remove|sync|update|upgrade|list"
    r"|publish|lint|check|format|freeze|show|lock|-)"
    r"|(?:^|[\s\"'`(])-{1,2}[a-zA-Z][\w-]*",  # a command-line flag
    re.IGNORECASE,
)
#: A command quoted or backticked is the user's own invocation.
_QUOTED_COMMAND = re.compile(
    r"[`\"'](?:git|docker|podman|npm|pnpm|yarn|pip|uv|cargo|make|pytest|python3?"
    r"|node|go|ls|cd|cat|rm|mv|cp|grep|find|sed|awk|chmod|chown|sudo|kill|ps"
    r"|top|df|du|tail|head|echo|export|source)\b[^`\"'\n]*[`\"']",
    re.IGNORECASE,
)
#: A backticked span that holds more than one word, a path or a flag.
_BACKTICKED = re.compile(r"`[^`\n]*(?:\s|/|^-|\.\w)[^`\n]*`|`-[^`\n]*`")
#: A ticket key in any case (OMN-123, omn-123); not a standard or a version.
_TICKET = re.compile(
    r"\b(?!(?:sha|utf|iso|rfc|aes|pep|md|http|https|tls|ssl|ipv|covid|gpt|llama"
    r"|qwen|claude|gemini|mp|ucs|ecma|ieee|ansi|wcag|pci|level|tier|type|phase|step"
    r"|day|web|top|page|chapter|version|base|ascii|cve|win|x|f|ms|es|vs|dvd|cd)-)"
    r"[a-z][a-z0-9]{1,9}-\d+\b",
    re.IGNORECASE,
)
#: A PR, issue or ticket number, or CI, in any case.
_ISSUE_NUMBER = re.compile(
    r"(?:^|[\s(\"'`])#\d+\b|\w#\d+\b"
    r"|\b(?:prs?|pull\s+requests?|issues?|tickets?|mrs?|bugs?)\s*#?\s*\d+\b"
    r"|\bci\b",
    re.IGNORECASE,
)
_MACHINE = re.compile(
    r"\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0|disk\s+space"
    r"|(?:ram|cpu|memory|disk|gpu)\s+usage|open\s+ports?"
    r"|env(?:ironment)?\s+var(?:iable)?s?)\b"
    r"|\b(?:my|this|our|the|your)\s+(?:machine|computer|laptop|mac|pc|box|desktop"
    r"|nuc|server|vm|host)\b"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b"  # an IP address
    r"|\bhttps?://\S+"  # a URL the model cannot open
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|io|dev|app|local|internal|lan|ai|co)"
    r"(?::\d+)?\b"
    r"|\b[\w-]+:\d{2,5}\b",  # host:port
    re.IGNORECASE,
)
#: A code identifier: CamelCase with a hump past the first word, or snake_case.
_SNAKE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\b__\w+__\b")
#: "gRPC", "eBPF", "mRNA" are names; "routingCounts" is code.
_CAMEL = re.compile(
    r"\b[A-Za-z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b|\b[a-z]+[A-Z][a-z0-9]\w*\b"
)
#: Names written in CamelCase that are products or languages, not code.
_KNOWN_CAMEL = frozenset(
    {
        "javascript",
        "typescript",
        "coffeescript",
        "actionscript",
        "postgresql",
        "mysql",
        "nosql",
        "graphql",
        "sqlite",
        "mongodb",
        "dynamodb",
        "couchdb",
        "cockroachdb",
        "influxdb",
        "mariadb",
        "github",
        "gitlab",
        "youtube",
        "linkedin",
        "powershell",
        "powerpoint",
        "websocket",
        "websockets",
        "webassembly",
        "webgl",
        "webrtc",
        "oauth",
        "iphone",
        "ipad",
        "ios",
        "macos",
        "devops",
        "pytorch",
        "tensorflow",
        "numpy",
        "scipy",
        "fastapi",
        "openai",
        "chatgpt",
        "rabbitmq",
        "zeromq",
        "intellij",
        "latex",
        "bigquery",
        "wifi",
        "ebay",
        "paypal",
        "dropbox",
        "wordpress",
        "openshift",
        "openstack",
        "jupyter",
        "matplotlib",
        "redhat",
        "objectivec",
        "phd",
        "mcdonald",
        "mcdonalds",
        "airbnb",
        "doordash",
        "spacex",
        "blackrock",
        "playstation",
        "xbox",
        "visualbasic",
        "cplusplus",
    }
)

# --- what ties a prompt to the session (read outside fenced code) --------------

#: An account or service the user works in.
_SERVICE_NAME = re.compile(
    r"\b(?:slack|linear|github|gitlab|bitbucket|jira|notion|confluence|gmail|outlook"
    r"|vercel|heroku|netlify|sentry|datadog|grafana|pagerduty|discord|teams|zoom"
    r"|calendar|inbox|dms?)\b",
    re.IGNORECASE,
)
#: Words that only make sense against the user's live system.
_LIVE_STATE = re.compile(
    r"\b(?:right\s+now|currently|at\s+the\s+moment|so\s+far|today|yesterday|tonight"
    r"|this\s+(?:morning|afternoon|evening|week|month|sprint)|latest|installed"
    r"|anymore|taking\s+so\s+long|stuck|hanging|hung|unread"
    r"|last\s+(?:night|week|month|run|build|deploy|release|commit|time)"
    r"|since\s+(?:yesterday|monday|tuesday|wednesday|thursday|friday|last)"
    r"|uncommitted|unstaged|untracked|unpushed|unmerged|overnight|recently"
    r"|restarted|rebooted|crashed|went\s+(?:down|offline)|came\s+back"
    r"|next\s+steps?|what(?:'s|\s+is)\s+next|what\s+now"
    r"|still\s+(?:\w+ing|up|down|there|open|broken|red|green|backed|blocked|stuck))\b"
    r"|\b(?:what|who|when|where|why|how)\s+did\s+\w+(?:\s+\w+){0,2}\s+(?:say|do|write"
    r"|post|send|mention|decide|change|break|ask|reply|answer|find|fix|report"
    r"|conclude|see|get|return|run|test|merge|push|approve|review|flag|propose"
    r"|suggest|recommend|finish|miss|try|pick|choose)\b"
    r"|\b(?:the|this|that|these|those)\s+(?:failing|failed|broken|flaky|crashing"
    r"|hanging|erroring|stale|pending|open|current|existing|red)\s+\w+"
    r"|\b(?:why|when|how|where)\s+(?:the|my|our|this|that|it)\s+(?:[\w-]+\s+){0,2}"
    r"(?:timed\s+out|failed|broke|crashed|errored|hung|stopped|died|exited|declined"
    r"|returned|changed|restarted|regressed)\b"
    r"|\bnow\s*[?.!]?\s*$|\bon\s+call\b"
    r"|\b(?:what|which)\s+(?:changed|broke|happened|failed)\b"
    r"|\b(?:is|are)\s+\w+(?:\s+\w+)?\s+(?:up|down|running|online|offline|broken"
    r"|failing)\s*\??$",
    re.IGNORECASE,
)
#: A question whose subject is one thing of the session doing something: "what
#: did the probe print?", "is the probe passing?". A mechanism ask ("Why do the
#: tides change?", "How does the thermostat work?") is a general question and is
#: not read by it (review round 2).
_SESSION_SUBJECT = re.compile(
    r"\b(?:does|did|do|will|would|can|could|should|has|have)\s+the\s+(?-i:[a-z][a-z-]*)"
    r"\s+(?!(?:of|in|and|or|to|for|on|with|at|by)\b)(?-i:[a-z]+)\b"
    r"|\b(?:is|are|was|were)\s+the\s+(?-i:[a-z][a-z-]*)\s+(?-i:[a-z]+ing)\b",
    re.IGNORECASE,
)
_MECHANISM_SUBJECT = re.compile(
    r"\s*(?:why|how)\s+(?:does|do|did|can|could|would)\s+the\b", re.IGNORECASE
)
_MECHANISM = re.compile(
    r"(?:why|how\s+(?:does|do|is|are|can|could|would|did))\b", re.IGNORECASE
)
#: Short prompts about "the <noun>" (or "my", "our"): seven words or fewer,
#: with no general anchor (a capitalised term, "a"/"an", "in"/"with"/"using"/
#: "for"). Such a noun can only be the session's when the prompt is a
#: where/who/whose/which/when question, a yes/no state question or an
#: imperative other than an ask to write or explain (review round 2: fresh
#: orchestrator sets leaked 3 and 5 of 30 this way).
_SHORT_SESSION_WORDS = 7
_DEFINITE = re.compile(r"\b(?:the|my|our)\s+[a-z]", re.IGNORECASE)
_ANCHOR = re.compile(r"\b(?:a|an|in|with|using|for)\s+\S", re.IGNORECASE)
_PLACE_QUESTION = re.compile(r"(?:where|who|whose|which|when)\b", re.IGNORECASE)
_STATE_QUESTION = re.compile(
    r"(?:is|are|was|were|did|does|do|has|have|can|could)\b", re.IGNORECASE
)
_QUESTION_WORD = re.compile(
    r"(?:what(?:'s|s)?|why|how|where|who|whose|which|when|is|are|was|were|did|does"
    r"|do|has|have|can|could|should|would|will|shall|may|might|must)\b",
    re.IGNORECASE,
)
_WRITE_OR_EXPLAIN = re.compile(
    r"(?:write|explain|describe|draft|translate)\b", re.IGNORECASE
)
_SUMMARIZE = re.compile(r"summari[sz]e\b", re.IGNORECASE)


def _short_session_ask(checked: str, asked: str, carried: bool) -> bool:
    """A short question or imperative about "the <noun>" with no general anchor."""
    words = checked.split()
    if len(words) > _SHORT_SESSION_WORDS or not _DEFINITE.search(checked):
        return False
    if _ANCHOR.search(checked):
        return False
    if any(w[:1].isupper() and w.strip("?.!,") != "I" for w in words[1:]):
        return False
    if _PLACE_QUESTION.match(asked) or _STATE_QUESTION.match(asked):
        return True
    if _QUESTION_WORD.match(asked) or _WRITE_OR_EXPLAIN.match(asked):
        return False
    # An imperative: only "summarize" of text the prompt gives may go.
    return not (_SUMMARIZE.match(asked) and carried)


#: Questions about the user's own installation (2026-11-16, kept from the
#: deny-list because each was recorded answered wrongly).
_LOCAL_STATE_QUESTION = re.compile(
    r"(?:why|what|how|where|which)\b.*\b(?:my|our|this|current)\b.*"
    r"\b(?:installation|hook|dashboard|onex|claude|terminal|answer|text)\b"
    r"|why\b.*(?:\byellow\b.*\b(?:text|answer)\b"
    r"|\b(?:text|answer)\b.*\byellow\b)",
    re.IGNORECASE,
)
#: Someone the user works with, and what they did: "what <Name> approved".
#: Case-sensitive, so the name must be capitalised and not open the prompt.
_PERSON_DID = re.compile(
    r"(?<!^)(?<![.!?]\s)\b[A-Z][a-z]+\s+(?:said|approved|asked|wants|wanted|wrote"
    r"|mentioned|thinks|replied|posted|sent|decided|needs|suggested|reviewed|merged"
    r"|pushed|assigned|requested|rejected|flagged|shared|meant)\b"
    # "<Name>'s quality note"; "Moore's law" and "Dijkstra's algorithm" are ideas
    r"|(?<!^)\b[A-Z][a-z]+(?:'|\u2019)s\s+(?!(?:[\w-]+\s+)?(?:law|laws|algorithm"
    r"|theorem|principle|rule|razor|paradox|constant|equation|formula|method|number"
    r"|conjecture|lemma|identity|test|problem|dilemma|hierarchy|model|theory)\b)\w+"
)
#: Words that point back at the conversation whatever else the prompt holds.
_REFERS_BACK = re.compile(
    r"\b(?:above|earlier|previous(?:ly)?|again|same\s+as|as\s+i\s+said"
    r"|as\s+before|before\s*[?.!]?$"
    r"|last\s+time|the\s+other\s+(?:one|file|repo|branch|way)|do\s+(?:it|that|this)"
    r"|try\s+again|from\s+before|like\s+(?:before|last\s+time))\b"
    r"|^(?:and|also|so|then|but|or|plus|same|again|continue|ditto|now)\b"
    r"|^(?:(?:and|also)\s+)?(?:what|how)\s+about\b",  # run ae9da52b (AC46)
    re.IGNORECASE,
)
#: The user, their team, or the assistant. Generic uses are allowed below.
_PERSON = re.compile(
    r"(?<![\w-])(?:i|me|my|mine|myself|we|(?-i:us|Us)|our|ours|ourselves|you|your"
    r"|yours|yourself|i'm|i've|i'd|i'll|we're|we've|we'd|we'll|you're|you've|you'd"
    r"|you'll|i\u2019[a-z]+)(?![\w-])",
    re.IGNORECASE,
)
#: The person's words that are only a way of asking: "Show me", "Give me",
#: "Tell me", "for me", "How do I ...", "How do you ..." (generic you).
_GENERIC_PERSON = re.compile(
    r"\b(?:show|give|tell|teach|help|let|remind)\s+me\b"
    r"|\bfor\s+me\s*[.?!]?$"
    r"|\b(?:how|when|why|where)\s+(?:do|would|can|could|should|might)\s+(?:i|you)"
    r"\s+(?!have\b|know\b|think\b|feel\b|see\b)"
    r"|\bwhat\s+(?:do|would|should)\s+you\s+call\b",
    re.IGNORECASE,
)
#: Asks that make something new; "my" or "our" in them is subject matter
#: ("Draft a note to my team ..."), not the user's system.
_MAKE = re.compile(
    r"(?:write|draft|compose|rewrite|rephrase|reword|paraphrase|translate|proofread"
    r"|generate|suggest|create)\b",
    re.IGNORECASE,
)
_POSSESSIVE = re.compile(r"\b(?:my|our)\b", re.IGNORECASE)
#: Things in the user's workspace. Bare or plural, or after the/this/that, they
#: point at the user's own (review round 1, B3.1).
_WORKSPACE_PLURAL = (
    r"tests|branches|hooks|prs|pull\s+requests|commits|tickets|logs|files|folders"
    r"|repos|repositories|builds|deploys|deployments|migrations|worktrees|sessions"
    r"|jobs|runs|pipelines|workflows|alerts|incidents|dashboards|notifications"
    r"|todos|tasks|changes|diffs|errors|warnings|failures|reviews|approvals"
)
_WORKSPACE_SINGULAR = (
    r"test|branch|hook|pr|pull\s+request|commit|ticket|log|file|folder|directory"
    r"|repo|repository|codebase|project|workspace|worktree|build|deploy|deployment"
    r"|migration|dashboard|server|service|host|cluster|database|db|config"
    r"|configuration|settings|env|environment|pipeline|job|run|workflow|linter"
    r"|ci|error|warning|failure|output|traceback|stack\s+trace|crash|bug|issue"
    r"|script|function|method|class|module|handler|code|query|table|schema"
    r"|install|installation|setup|account|channel|thread|doc|docs|spec|plan|task"
    r"|session|chat|conversation|message|comment|review|diff|patch|change"
    r"|app|site|page|endpoint|api|staging|production|prod|lab|sprint|backlog"
    r"|team|status|result|results|version|release|note|draft|email|reply"
    r"|queue|todo|to-do|standup|stand-up|roadmap|board|agenda|meeting|notes|update"
    r"|incident|alert|deadline|demo|retro|handoff|inbox|report|user|reviewer"
    r"|assignee|owner|worker|daemon|agent|agents|delegate|classifier|router"
    r"|container|bot|cron|watcher|runner|sha|hash|coverage|probe|suite|orchestrator"
)
_BARE_WORKSPACE = re.compile(
    # not after "a"/"an", and not a verb ("a cron line that runs ...")
    r"(?<!\ba\s)(?<!\ban\s)(?<!\bthat\s)(?<!\bwho\s)(?<!\bit\s)"
    rf"\b(?:{_WORKSPACE_PLURAL}|ci|repo|dashboard|folder"
    r"|codebase|worktree|staging|backlog|slack)\b",
    re.IGNORECASE,
)
#: Nouns that name an idea, so a bare plural of them is general, as in
#: "commit messages" or "unit tests for a function" when made from the prompt.
_DETERMINED_WORKSPACE = re.compile(
    rf"\b(?P<det>the|this|that|these|those)\s+"
    r"(?:(?!(?:a|an|the|of|to|for|in|on|at|with|and|or|by|from|every|each)\b)"
    r"[\w-]+\s+){0,2}?"
    rf"(?P<noun>{_WORKSPACE_PLURAL}|{_WORKSPACE_SINGULAR})\b",
    re.IGNORECASE,
)
#: A workspace noun before one of these names an idea, not a thing of the user's.
_CONCEPT_TAIL = re.compile(
    r"[\s-]+(?:protocol|pattern|algorithm|model|theory|principle|prediction|problem"
    r"|strategy|paradigm|technique|pyramid|semantics|isolation|anomaly|anomalies"
    r"|lemma|theorem|fallacy|tradeoff|trade-off|abstraction)s?\b",
    re.IGNORECASE,
)
#: Words that point at something; checked for an antecedent in the prompt.
_POINTER = re.compile(
    r"\b(?:it|its|this|that|these|those|them|they|their|theirs|there|here)\b",
    re.IGNORECASE,
)
#: Where "that" points rather than relates: after a verb or preposition, before
#: a thing, or at the end ("explain that", "that error", "like that").
_THAT_POINTS = re.compile(
    r"(?:^|\b(?:explain|fix|do|try|rewrite|undo|revert|about|like|with|to|on|for|of"
    r"|is|was|in|from|summari[sz]e|draft|describe|check|see|read|run|use|show|and"
    r"|after|before|why|did)\s+)that\b"
    r"|\bthat\s+(?:error|issue|one|thing|bug|problem|output|message|file|change|changes"
    r"|test|step|part|code|command|again|way|link|page|doc|note|email|reply|idea"
    r"|function|script|ticket|pr|branch|commit|log|run|build|list|plan|answer|draft)\b"
    r"|\bthat\s*[?.!]?\s*$",
    re.IGNORECASE,
)
#: A demonstrative standing alone, not before a noun: "is this using", "fix that".
_PRONOUN_USE = re.compile(
    r"\s*(?:[?.!,;]|$|(?:is|are|was|were|does|do|did|has|have|had|using|uses|use"
    r"|means?|works?|happens?|happened|returns?|returned|says?|said|shows?|showed"
    r"|failed|fails|broke|breaks|needs?|in|for|to|on|from|again|now|here)\b)",
    re.IGNORECASE,
)
#: Prompts that open with a pointer ("this", "it", "that one") or are one.
_OPENS_WITH_POINTER = re.compile(
    r"^(?:it|its|this|that|these|those|them|they|here|there)\b(?!\s*:)",
    re.IGNORECASE,
)
#: A colon or newline that brings the material the prompt asks about.
_CARRIED = re.compile(r"[:\n]\s*(?:(?:\S+\s+){3,}\S|\S{8,})")
_FENCE = re.compile(r"```.*?(?:```|$)", re.DOTALL)
#: Asks that work on text the prompt gives.
_TRANSFORM = re.compile(
    r"(?:rewrite|rephrase|reword|paraphrase|translate|proofread|summari[sz]e|shorten"
    r"|simplify|correct|polish|edit|convert|explain|describe|tl;?dr)\b",
    re.IGNORECASE,
)
#: Eight or more words after a colon or a new line: text, not a description.
_MATERIAL_TAIL = re.compile(r"[:\n]\s*(?:\S+\s+){7,}\S")
_QUOTED_MATERIAL = re.compile(
    r"\"[^\"\n]*\s[^\"\n]*\"|\u201c[^\u201d\n]*\s[^\u201d\n]*\u201d|(?:^|(?<=\s))'[^'\n]*\s[^'\n]*'"
    r"(?=[\s.,;:!?]|$)"
)
#: A table or call written out in the prompt: "orders(id, customer_id, total)".
_INLINE_SCHEMA = re.compile(r"\b\w+\((?:\s*\w+\s*,)+\s*\w+\s*\)")
_WORD = re.compile(r"[a-z0-9][\w'-]*", re.IGNORECASE)
#: Words that cannot be what a pointer refers to: asks, question words,
#: helpers, and the generic nouns of a request ("an example of it").
_NOT_ANTECEDENT = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "so",
        "then",
        "also",
        "to",
        "of",
        "in",
        "on",
        "at",
        "by",
        "for",
        "from",
        "with",
        "about",
        "into",
        "onto",
        "over",
        "under",
        "as",
        "than",
        "like",
        "via",
        "per",
        "please",
        "kindly",
        "now",
        "just",
        "only",
        "really",
        "exactly",
        "still",
        "me",
        "us",
        "you",
        "we",
        "i",
        "my",
        "our",
        "your",
        "him",
        "her",
        "his",
        "hers",
        "them",
        "they",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "am",
        "do",
        "does",
        "did",
        "done",
        "doing",
        "have",
        "has",
        "had",
        "having",
        "can",
        "could",
        "would",
        "should",
        "will",
        "shall",
        "may",
        "might",
        "must",
        "not",
        "no",
        "yes",
        "what",
        "whats",
        "what's",
        "why",
        "how",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "whose",
        "whether",
        "if",
        "explain",
        "describe",
        "write",
        "draft",
        "compose",
        "rewrite",
        "rephrase",
        "reword",
        "paraphrase",
        "translate",
        "summarize",
        "summarise",
        "define",
        "compare",
        "contrast",
        "outline",
        "generate",
        "suggest",
        "list",
        "proofread",
        "convert",
        "give",
        "tell",
        "show",
        "create",
        "implement",
        "refactor",
        "design",
        "teach",
        "help",
        "make",
        "add",
        "fix",
        "check",
        "review",
        "read",
        "look",
        "see",
        "find",
        "say",
        "said",
        "happen",
        "happened",
        "happens",
        "fail",
        "failed",
        "fails",
        "break",
        "broke",
        "broken",
        "work",
        "works",
        "worked",
        "working",
        "mean",
        "means",
        "meant",
        "go",
        "goes",
        "went",
        "run",
        "ran",
        "briefly",
        "quickly",
        "simply",
        "concisely",
        "clearly",
        "short",
        "shortly",
        "quick",
        "simple",
        "brief",
        "example",
        "examples",
        "summary",
        "overview",
        "explanation",
        "version",
        "reply",
        "response",
        "answer",
        "note",
        "message",
        "email",
        "description",
        "translation",
        "analogy",
        "definition",
        "rewrite",
        "line",
        "lines",
        "sentence",
        "sentences",
        "paragraph",
        "word",
        "words",
        "bit",
        "more",
        "less",
        "detail",
        "details",
        "one",
        "ones",
        "sense",
        "meaning",
        "way",
        "kind",
        "sort",
        "couple",
        "few",
        "some",
        "all",
        "everything",
        "anything",
        "something",
        "nothing",
        "thing",
        "things",
        "stuff",
        "part",
        "parts",
        "test",
        "tests",
        "comment",
        "comments",
        "docstring",
        "docstrings",
        "function",
        "code",
        "why",
        "reason",
        "reasons",
        "cause",
        "causes",
    ]
)

# --- what may be delegated ----------------------------------------------------

_POLITE = re.compile(
    r"^(?:(?:please|kindly|now|hey|hi|hello|ok|okay|so)[,!]?\s+)*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?"
    r"|help\s+me\s+(?:to\s+)?"
    r"|i(?:'d|\s+would)\s+like\s+(?:you\s+)?to\s+"
    r"|i\s+(?:want|need)\s+(?:you\s+)?to\s+)?"
    r"(?:please\s+)?"
    r"(?:(?:briefly|quickly|simply|concisely|clearly|carefully)\s+)?",
    re.IGNORECASE,
)
#: "In Python, ..." or "For a beginner, ...": a lead-in before the ask.
_LEAD_IN = re.compile(
    r"^(?:in|for|using|with|from|regarding|about)\s+[^,]{1,40},\s*", re.IGNORECASE
)
_ASK = re.compile(
    r"(?:write|draft|compose|rewrite|rephrase|reword|paraphrase|translate|summari[sz]e"
    r"|explain|describe|define|compare|contrast|outline|generate|suggest|list|proofread"
    r"|convert|create|implement|refactor|design|sketch|brainstorm|calculate|compute"
    r"|solve|simplify|recommend|name|teach\s+me|show\s+me|give\s+me"
    r"|give\s+(?:an?|one|two|three|some|\d+)\b|tell\s+me\s+(?:about|what|why|how)"
    r"|walk\s+me\s+through)\b",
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

# --- words that are not English ----------------------------------------------

#: Function words of the languages seen most; an English opener over them does
#: not make the prompt English (review round 1, B3.7).
_FOREIGN = re.compile(
    r"\b(?:por|porque|qu[eé]|c[oó]mo|d[oó]nde|cu[aá]l|los|las|mis|est[aá]|esto|ese"
    r"|esta|este|archivos?|carpeta|servidor|tambi[eé]n|fall[oó]|explique"
    r"|expl[ií]calo|explica|ce|cette|ces|une|des|les|mes|fichier|pourquoi|quoi"
    r"|avec|und|ist|bitte|diese[rsmn]?|nicht|ich|mein|meine|mir|warum|wie|datei"
    r"|ordner|erkl[aä]re?|n[aã]o|voc[eê]|isso|esse|arquivo|perch[eé]|questo"
    r"|questa|della|sono)\b"
    r"|[^\x00-\u024f\u2000-\u206f\u20a0-\u20cf\u2190-\u22ff\U0001f000-\U0001faff]",
    re.IGNORECASE,
)


class PromptRoute(NamedTuple):
    """Where one prompt goes and the rule that decided it."""

    #: None: delegate. Otherwise why the prompt goes to Claude.
    outcome: EnumPromptDelegateOutcome | None
    rule: str


def _stays(rule: str) -> PromptRoute:
    return PromptRoute(EnumPromptDelegateOutcome.NOT_SELF_CONTAINED, rule)


def _has_antecedent(prose: str, at: int) -> bool:
    """Whether a word before ``at`` names something a pointer there can mean."""
    return any(
        w.lower() not in _NOT_ANTECEDENT and not w.isdigit()
        for w in _WORD.findall(prose[:at])
    )


def _carried_after(prose: str, at: int, has_code: bool) -> bool:
    """Whether the prompt brings the material from ``at`` on: a colon or a new
    line followed by text, or pasted code ("Rewrite this sentence: ...")."""
    return has_code or bool(_CARRIED.search(prose, at))


def _pointing_that(prose: str) -> set[int]:
    """Where "that" points at something, not where it opens a relative clause."""
    return {
        t.start() + hit.start()
        for hit in _THAT_POINTS.finditer(prose)
        for t in re.finditer(r"\bthat\b", hit.group(), re.IGNORECASE)
    }


def _refers_back(prose: str, has_code: bool) -> bool:
    """A pointer with nothing in the prompt for it to point at."""
    if _OPENS_WITH_POINTER.match(prose) and not _carried_after(prose, 0, has_code):
        return True
    pointing_that = _pointing_that(prose)
    for m in _POINTER.finditer(prose):
        word = m.group().lower()
        if word == "that" and m.start() not in pointing_that:
            continue  # a relative "that": "a function that reverses ..."
        if word == "there" and _has_antecedent(prose, m.start()):
            continue  # "is there a way"
        if word == "there" and re.match(r"\s+(?:is|are|was|were)\b", prose[m.end() :]):
            continue
        if word == "here" and re.match(r"\s*(?:is|are|'s)\b", prose[m.end() :]):
            continue  # "here is the text: ..."
        if word == "here" and not _carried_after(prose, m.start(), has_code):
            return True  # "what does the user want here?"
        if (
            word in {"this", "that", "these", "those"}
            and not has_code
            and _PRONOUN_USE.match(prose, m.end())
            and (word != "that" or m.start() in pointing_that)
        ):
            return True  # "which model answered that?", "what is this using?"
        if _has_antecedent(prose, m.start()):
            continue
        if _carried_after(prose, m.start(), has_code):
            continue
        return True
    return False


def _names_workspace(prose: str, has_code: bool) -> bool:
    """A workspace noun the prompt does not itself give: bare or plural
    ("which tests"), or after the/this/that ("the broken dashboard")."""
    if _BARE_WORKSPACE.search(prose):
        return True
    pointing_that = _pointing_that(prose)
    for m in _DETERMINED_WORKSPACE.finditer(prose):
        if m.group("det").lower() == "that" and m.start() not in pointing_that:
            continue  # "a regex that matches an email"
        noun = m.group("noun").lower()
        if _CONCEPT_TAIL.match(prose, m.end()):
            continue  # "the two-phase commit protocol", "the test pyramid"
        before = prose[: m.start()].lower()
        if re.search(rf"\b{re.escape(noun.rstrip('s'))}", before):
            continue  # "Write a function ... the function"
        if _carried_after(prose, m.start(), has_code):
            continue  # "Explain this code:\n```...```"
        if (
            _MECHANISM_SUBJECT.match(prose)
            and m.group("noun") != m.group().split()[1]
            and re.match(r"\s*[?.!]*\s*$", prose[m.end() :])
        ):
            continue  # "Why do the tides change?": the last word is the verb
        return True
    return False


def _speaks_of_a_person(prose: str, asked: str) -> bool:
    """We, us, our, I, me, my, you, your about the user or the assistant."""
    generic = _GENERIC_PERSON.sub(" ", prose)
    if not _PERSON.search(generic):
        return False
    if _MAKE.match(asked):
        # "Draft a note to my team": only my/our, as subject matter.
        rest = _POSSESSIVE.sub(" ", generic)
        return bool(_PERSON.search(rest))
    return True


def _material(prose: str, asked: str) -> tuple[str, bool]:
    """The part of the prompt the session checks read, and whether the prompt
    carries text to work on.

    Only an ask that works on given text ("Rewrite ...", "Translate ...",
    "Summarize ...", "Explain ...") carries material, and only material long
    enough to be text rather than a description of it: a quoted span of two or
    more words, or eight or more words after a colon or a new line.
    "Summarize this:\\nmy unread Slack messages from today" carries none, so
    every word of it is checked (review round 1, B2)."""
    if not _TRANSFORM.match(asked):
        return prose, False
    head = prose
    carried = False
    tail = _MATERIAL_TAIL.search(prose)
    if tail is not None:
        head, carried = prose[: tail.start()], True
    quoted = _QUOTED_MATERIAL.sub(" ", head)
    return quoted, carried or quoted != head


def _names_identifier(prose: str) -> bool:
    prose = _INLINE_SCHEMA.sub(" ", prose)
    if _SNAKE.search(prose):
        return True
    return any(m.group().lower() not in _KNOWN_CAMEL for m in _CAMEL.finditer(prose))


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
    # The machine: read everywhere, quoted, backticked and pasted text included.
    if _CLAUDE_TOOLS.search(text):
        return _stays("needs_tool")
    if _PATH.search(text) or _EXTENSIONLESS.search(text):
        return _stays("names_path")
    if (
        _COMMAND.search(text)
        or _QUOTED_COMMAND.search(text)
        or _BACKTICKED.search(text)
    ):
        return _stays("names_command")
    if _TICKET.search(text) or _ISSUE_NUMBER.search(text):
        return _stays("names_ticket")
    if _MACHINE.search(text):
        return _stays("names_machine")
    # The session: read in the whole prompt except fenced code, and except
    # text the prompt gives to be rewritten, translated or explained.
    prose = _FENCE.sub(" ", text).strip()
    asked = _POLITE.sub("", _LEAD_IN.sub("", prose, count=1), count=1)
    checked, carried = _material(prose, asked)
    carried = carried or bool(_FENCE.search(text))
    if _names_identifier(checked):
        return _stays("names_identifier")
    if _FOREIGN.search(checked):
        return _stays("not_english")
    if _SERVICE_NAME.search(checked):
        return _stays("names_service")
    if _LIVE_STATE.search(checked) or (
        _SESSION_SUBJECT.search(checked) and not _MECHANISM.match(asked)
    ):
        return _stays("live_state")
    if _PERSON_DID.search(checked):
        return _stays("names_person")
    if _REFERS_BACK.search(checked) or _refers_back(checked, carried):
        return _stays("refers_back")
    if _names_workspace(checked, carried) or _LOCAL_STATE_QUESTION.match(checked):
        return _stays("names_local")
    if _speaks_of_a_person(_POLITE.sub("", checked, count=1), asked):
        return _stays("personal")
    if _short_session_ask(checked, asked, carried):
        return _stays("short_session_ask")
    if _ASK.match(asked):
        return PromptRoute(None, "self_contained_ask")
    if _WH_QUESTION.match(asked) or (_AUX_QUESTION.match(asked) and text.endswith("?")):
        return PromptRoute(None, "self_contained_question")
    return _stays("no_ask")


def skip_reason(prompt: str) -> EnumPromptDelegateOutcome | None:
    """Why this prompt goes to Claude without delegation, or None to delegate it."""
    return route(prompt).outcome
