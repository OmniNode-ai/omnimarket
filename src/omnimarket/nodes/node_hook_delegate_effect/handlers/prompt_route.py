# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which prompts the hook may delegate: an allow-list decided in code (OMN-23413 AC52).

Jonah's ruling, 2026-12-03: only self-contained prompts go to the delegation
model (write, explain, or draft code from text that is already in the prompt);
anything that names a file, path, command, account or the user's machine, or
that would need a tool, stays with Claude. A prompt is delegated only by rule
carries_material (Amendment 22), and every other prompt stays (rule
unrecognised); no model is called for it.

carries_material: the instruction is one verb from a fixed list (explain,
summarize, translate, rewrite, proofread, convert, refactor, fix, review),
optionally "this", "these" or "the following" and one plain material noun
(code, text, sentence, paragraph, email, message, snippet, function, query,
list, table, log lines), optionally a target ("into French", "in plain
English", "to Python"), and nothing else. The material is a code fence, a
quoted span, or text after a colon or new line of two or more lines or eight
or more words, and it holds no session marker.

The checks before that rule (paths, commands, tickets, hosts, identifiers,
services, live state, references back, workspace nouns, the user, another
language) only keep more prompts with Claude, and name why. Paths, commands,
tickets and hosts are looked for everywhere, quoted and backticked spans and
pasted code included.

Every route carries the rule that decided it, so each routing decision can be
logged and misroutes counted (AC53).
"""

from __future__ import annotations

import re
import unicodedata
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
_BACKTICKED = re.compile(r"`[^`\n]*(?:\s|/|\.\w)[^`\n]*`|`-[^`\n]*`")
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
#: did the probe print?", "is the probe passing?", "why do the tides change?".
#: Mechanism asks are read too (review round 2, R2-B2).
_SESSION_SUBJECT = re.compile(
    r"\b(?:does|did|do|will|would|can|could|should|has|have)\s+(?P<the>the)\s+"
    r"(?-i:[a-z][a-z-]*)\s+(?!(?:of|in|and|or|to|for|on|with|at|by)\b)(?-i:[a-z]+)\b"
    r"|\b(?:is|are|was|were)\s+(?P<the2>the)\s+(?-i:[a-z][a-z-]*)\s+(?-i:[a-z]+ing)\b",
    re.IGNORECASE,
)


def _session_subject(checked: str) -> bool:
    """A "does the X ..." / "is the X ...ing" question."""
    return bool(_SESSION_SUBJECT.search(checked))


#: Questions about the user's own installation (2026-11-16, kept from the
#: deny-list because each was recorded answered wrongly): an opener, then
#: my/our/this/current, then one of these, on the first line. Searched one
#: after the other, never with two ".*" (review round 3, R3-I3).
_LOCAL_OPENER = re.compile(r"(?:why|what|how|where|which)\b", re.IGNORECASE)
_LOCAL_OWNER = re.compile(r"\b(?:my|our|this|current)\b", re.IGNORECASE)
_LOCAL_THING = re.compile(
    r"\b(?:installation|hook|dashboard|onex|claude|terminal|answer|text)\b",
    re.IGNORECASE,
)
_YELLOW = re.compile(r"\byellow\b", re.IGNORECASE)
_TEXT_OR_ANSWER = re.compile(r"\b(?:text|answer)\b", re.IGNORECASE)


def _local_state_question(checked: str) -> bool:
    line = checked.split("\n", 1)[0]
    if not _LOCAL_OPENER.match(line):
        return False
    owner = _LOCAL_OWNER.search(line)
    if owner is not None and _LOCAL_THING.search(line, owner.end()):
        return True
    if not re.match(r"why\b", line, re.IGNORECASE):
        return False
    yellow = _YELLOW.search(line, 3)
    said = _TEXT_OR_ANSWER.search(line, 3)
    if yellow is None or said is None:
        return False
    return bool(
        _TEXT_OR_ANSWER.search(line, yellow.end()) or _YELLOW.search(line, said.end())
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
    r"|as\s+before"
    r"|last\s+time|the\s+other\s+(?:one|file|repo|branch|way)|do\s+(?:it|that|this)"
    r"|try\s+again|from\s+before|like\s+(?:before|last\s+time))\b"
    r"|\bbefore\s*[?.!]?\s*$"  # CodeQL on #7354: outside the \b group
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
#: A colon or newline that brings the material the prompt asks about. Bounded
#: repeats, so one try costs a few words, never the rest of the prompt (R3-I3).
_CARRIED = re.compile(r"[:\n]\s*(?:(?:\S+\s+){3}\S|\S{8})")
_MARK = re.compile(r"[:\n]")
_FENCE = re.compile(r"```.*?(?:```|$)", re.DOTALL)
#: A quoted span: text given to work on.
_QUOTED_MATERIAL = re.compile(
    r"\"[^\"\n]*\S[^\"\n]*\"|\u201c[^\u201d\n]*\S[^\u201d\n]*\u201d"
    r"|(?:^|(?<=\s))'[^'\n]*\S[^'\n]*'(?=[\s.,;:!?]|$)"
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

#: carries_material, the only rule that delegates (Amendment 22): one verb
#: from a fixed list, optionally "this", "these" or "the following" and one
#: plain material noun, optionally a target ("into French", "in plain English",
#: "to Python"), and nothing else; the material follows in the prompt.
#: Amendment 23 adds five closed forms and nothing else: a bare determiner
#: right before the colon or the material; one programming-language or format
#: qualifier before the noun; "explain what this <noun> does/computes/means"
#: and "explain how this <noun> works"; closed style targets; closed refactor
#: aims.
_MATERIAL_VERB = (
    r"(?:explain|summari[sz]e|translate|rewrite|proofread|convert|refactor|fix"
    r"|review)"
)
_MATERIAL_ASK = re.compile(_MATERIAL_VERB + r"\b", re.IGNORECASE)
#: The nouns a programming-language or format qualifier may precede (R5-B3):
#: "this Ruby email" is a person's email, not code.
_CODE_NOUN = r"(?:code|snippets?|functions?|query|queries)"
#: The target is a closed list (agy round 4, R4-B2): a natural language, or a
#: programming language or format, never any other word, so "from Jonah",
#: "in Stripe" and "to Elena" keep the prompt with Claude.
_NATURAL_LANGUAGE = (
    r"(?:english|french|spanish|german|italian|portuguese|dutch|swedish"
    r"|norwegian|danish|finnish|polish|czech|greek|turkish|russian|ukrainian"
    r"|arabic|hebrew|hindi|bengali|urdu|chinese|mandarin|cantonese|japanese"
    r"|korean|vietnamese|thai|indonesian|malay|swahili|latin)"
)
#: Programming languages and formats: a target, or (Amendment 23, form 2) the
#: one qualifier allowed before the material noun ("this YAML snippet").
_CODE_NAME = (
    r"(?:python|javascript|typescript|java|kotlin|swift|go|rust|ruby|php|perl"
    r"|scala|haskell|lua|r|c|c\+\+|c#|bash|shell|powershell|sql"
    r"|json|yaml|toml|xml|csv|html|css|markdown)(?![\w+#])"
)
#: A natural language is a target for any material; a programming language or
#: format only for fenced code (agy round 5, R5-B3): "to Ruby" before a quoted
#: email names a person.
_PROSE_TARGET = (
    rf"(?:into|in|to)\s+(?:(?:plain|simple)\s+)?{_NATURAL_LANGUAGE}(?![\w+#])"
)
_CODE_TARGET = (
    rf"(?:into|in|to)\s+(?:(?:plain|simple)\s+)?"
    rf"(?:{_NATURAL_LANGUAGE}(?![\w+#])|{_CODE_NAME})"
)
_PROSE_NOUN = r"(?:text|sentences?|paragraphs?|emails?|messages?|lists?|tables?)"
_DETERMINER = r"(?:this|these|the\s+following)"
#: Amendment 23, form 4: the closed style targets.
_HOW_MANY = r"(?:[1-9]|10|one|two|three|four|five|six|seven|eight|nine|ten)"
_STYLE = (
    rf"(?:in\s+(?:one\s+sentence|two\s+sentences|three\s+sentences"
    rf"|{_HOW_MANY}\s+bullet\s+points|plain\s+english|simple\s+terms"
    rf"|active\s+voice|passive\s+voice)"
    rf"|more\s+concisely|to\s+be\s+more\s+concise|more\s+formally|more\s+casually"
    rf"|shorter)"
)
#: Amendment 23, form 5: the closed refactor aims.
_AIM = (
    r"(?:to\s+use\s+(?:a\s+list\s+comprehension|a\s+dictionary\s+comprehension"
    r"|reduce|map|async/await)|to\s+avoid\s+recursion|to\s+be\s+iterative"
    r"|to\s+be\s+recursive)"
)
_END = r"\s*[:.!]?"
#: A noun with the targets it may take: code nouns take a qualifier and any
#: target, prose nouns only a natural language.
_NOUN_WITH_TARGET = (
    rf"(?:(?:{_CODE_NAME}\s+)?{_CODE_NOUN}(?:\s+(?:{_CODE_TARGET}|{_STYLE}))?"
    rf"|{_PROSE_NOUN}(?:\s+(?:{_PROSE_TARGET}|{_STYLE}))?)"
)
_ANY_NOUN = rf"(?:(?:{_CODE_NAME}\s+)?{_CODE_NOUN}|{_PROSE_NOUN})"


def _grammar(bare_target: str) -> re.Pattern[str]:
    """The closed carries_material instruction (Amendments 22 and 23).
    agy round 5: a bare verb ("Explain:") is not an instruction, it needs a
    determiner, a target or a style (R5-B4); a programming language or format
    goes only with a code noun, or with no noun before fenced code (R5-B3)."""
    tail = rf"(?:\s+(?:{bare_target}|{_STYLE}))"
    return re.compile(
        # Amendment 23, form 1: a bare determiner right before the colon.
        rf"{_MATERIAL_VERB}\s+{_DETERMINER}{_END}"
        rf"|{_MATERIAL_VERB}(?:\s+{_DETERMINER}\s+{_NOUN_WITH_TARGET}|{tail}){_END}"
        rf"|refactor(?:\s+{_DETERMINER}\s+{_ANY_NOUN})?\s+{_AIM}{_END}"
        # Amendment 23, form 3.
        rf"|explain\s+(?:what\s+this\s+{_ANY_NOUN}\s+(?:does|computes|means)"
        rf"|how\s+this\s+{_ANY_NOUN}\s+works){tail}?{_END}",
        re.IGNORECASE,
    )


#: With no noun, a code target needs fenced code ("Translate this to Go:");
#: before any other material only a natural language.
_INSTRUCTION_CODE = _grammar(_CODE_TARGET)
_INSTRUCTION_PROSE = _grammar(_PROSE_TARGET)
#: A quoted span in the instruction stands in as one placeholder (R5-B1): the
#: span right after the verb ('Translate "..." into French') or at the end
#: ('Proofread this sentence: "..."'), never anywhere else.
_QUOTE_TOKEN = "\x00"
_VERB_QUOTE = re.compile(
    rf"{_MATERIAL_VERB}\s+{_QUOTE_TOKEN}(?:\s+(?:{_PROSE_TARGET}|{_STYLE}))?\s*[.!]?",
    re.IGNORECASE,
)
_ENDS_QUOTE = re.compile(rf"(.*?)\s*:?\s*{_QUOTE_TOKEN}\s*[.!]?", re.DOTALL)


# --- words that are not English ----------------------------------------------

#: Function words of the languages seen most; an English opener over them does
#: not make the prompt English (review round 1, B3.7).
_FOREIGN = re.compile(
    r"\b(?:por|porque|qu[eé]|c[oó]mo|d[oó]nde|cu[aá]l|los|las|mis|est[aá]|esto|ese"
    r"|esta|este|archivos?|carpeta|servidor|tambi[eé]n|fall[oó]|explique"
    r"|expl[ií]calo|explica|ce|cette|ces|une|des|les|mes|fichier|pourquoi|quoi"
    r"|avec|und|ist|bitte|diese[rsmn]?|nicht|ich|mein|meine|mir|warum|wie|datei"
    r"|ordner|erkl[aä]re?|n[aã]o|voc[eê]|isso|esse|arquivo|perch[eé]|questo"
    r"|questa|della|sono"
    # Dutch, Polish, Italian, Swedish, Portuguese (fix round 3, R2-B2).
    r"|waarom|niet|mijn|wordt|gisteren|rapport|traag|faalt|uitleggen|deze"
    r"|dlaczego|wszystkie|pliki|plik|katalogu|jest|czy|nie|wyja[sś]nij|kt[oó]ry"
    r"|gdzie|spiega|fallisce|cosa|dove|perch[eè]|gli|anche|varf[oö]r|f[oö]rklara"
    r"|inte|och|jag|hur|vad|filen|servern|falhou|explique|voc[eê]s|est[aã]o)\b"
    r"|[^\x00-\u024f\u2000-\u206f\u20a0-\u20cf\u2190-\u22ff\U0001f000-\U0001faff]",
    re.IGNORECASE,
)


#: A word with a letter English does not use (fix round 3): two of them, not
#: capitalised as a name, make the prompt not English. Only letters count, not
#: a typographic apostrophe or dash (review round 3, R3-I2).
_ACCENTED_WORD = re.compile(
    r"(?<![\w'\u2019])(?-i:[a-z])\w*[^\W\d_\x00-\x7f]\w*"
    r"|(?<![\w'\u2019])[^\W\d_\x00-\x7f]\w*"
)


#: Short function words of Spanish, Portuguese and Italian, written without
#: accents (fix round 3, class 1). One may be English ("en route", "em dash");
#: two in one prompt are not.
_ROMANCE_WORD = re.compile(
    r"(?<![\w'-])(?:el|en|mi|la|los|las|por|que|un|una|del|de|lo|il|di|gli|della"
    r"|um|uma|na|em|meu|minha|os)(?![\w'-])",
    re.IGNORECASE,
)


def _not_english(checked: str) -> bool:
    if _FOREIGN.search(checked):
        return True
    romance = [
        m.group()
        for m in _ROMANCE_WORD.finditer(checked)
        if m.start() == 0 or not m.group()[:1].isupper()
    ]
    if len(romance) >= 2:
        return True
    words = [w for w in _ACCENTED_WORD.findall(checked) if not w[:1].isupper()]
    return len(words) >= 2


class PromptRoute(NamedTuple):
    """Where one prompt goes and the rule that decided it."""

    #: None: delegate. Otherwise why the prompt goes to Claude.
    outcome: EnumPromptDelegateOutcome | None
    rule: str


def _stays(rule: str) -> PromptRoute:
    return PromptRoute(EnumPromptDelegateOutcome.NOT_SELF_CONTAINED, rule)


def _first_antecedent(prose: str) -> int:
    """Where the first word a pointer could mean starts, or len(prose). Found
    once per prompt, not once per pointer (review round 3, R3-I3)."""
    for w in _WORD.finditer(prose):
        word = w.group()
        if word.lower() not in _NOT_ANTECEDENT and not word.isdigit():
            return w.start()
    return len(prose)


def _last_carry(prose: str) -> int:
    """The last place a colon or a new line brings material, or -1. Tried from
    the end, so the first hit stops the scan (R3-I3)."""
    for mark in reversed([m.start() for m in _MARK.finditer(prose)]):
        if _CARRIED.match(prose, mark):
            return mark
    return -1


def _pointing_that(prose: str) -> set[int]:
    """Where "that" points at something, not where it opens a relative clause."""
    return {
        t.start() + hit.start()
        for hit in _THAT_POINTS.finditer(prose)
        for t in re.finditer(r"\bthat\b", hit.group(), re.IGNORECASE)
    }


_THERE_IS = re.compile(r"\s+(?:is|are|was|were)\b")
_HERE_IS = re.compile(r"\s*(?:is|are|'s)\b")


def _refers_back(prose: str, has_code: bool) -> bool:
    """A pointer with nothing in the prompt for it to point at. A pointer is
    carried when the prompt brings material at or after it."""
    first = _first_antecedent(prose)
    last = len(prose) if has_code else _last_carry(prose)
    if _OPENS_WITH_POINTER.match(prose) and last < 0:
        return True
    pointing_that = _pointing_that(prose)
    for m in _POINTER.finditer(prose):
        word = m.group().lower()
        antecedent = first < m.start()
        carried = last >= m.start()
        if word == "that" and m.start() not in pointing_that:
            continue  # a relative "that": "a function that reverses ..."
        if word == "there" and antecedent:
            continue  # "is there a way"
        if word == "there" and _THERE_IS.match(prose, m.end()):
            continue
        if word == "here" and _HERE_IS.match(prose, m.end()):
            continue  # "here is the text: ..."
        if word == "here" and not carried:
            return True  # "what does the user want here?"
        if (
            word in {"this", "that", "these", "those"}
            and not has_code
            and _PRONOUN_USE.match(prose, m.end())
            and (word != "that" or m.start() in pointing_that)
        ):
            return True  # "which model answered that?", "what is this using?"
        if antecedent or carried:
            continue
        return True
    return False


def _names_workspace(prose: str, has_code: bool) -> bool:
    """A workspace noun the prompt does not itself give: bare or plural
    ("which tests"), or after the/this/that ("the broken dashboard")."""
    if _BARE_WORKSPACE.search(prose):
        return True
    pointing_that = _pointing_that(prose)
    last = len(prose) if has_code else _last_carry(prose)
    lowered = prose.lower()
    first_seen: dict[str, int] = {}
    for m in _DETERMINED_WORKSPACE.finditer(prose):
        if m.group("det").lower() == "that" and m.start() not in pointing_that:
            continue  # "a regex that matches an email"
        if _CONCEPT_TAIL.match(prose, m.end()):
            continue  # "the two-phase commit protocol", "the test pyramid"
        stem = m.group("noun").lower().rstrip("s")
        if stem not in first_seen:
            hit = re.search(rf"\b{re.escape(stem)}", lowered)
            first_seen[stem] = hit.start() if hit else len(prose)
        if first_seen[stem] < m.start():
            continue  # "Write a function ... the function"
        if last >= m.start():
            continue  # "Explain this code:\n```...```"
        return True
    return False


def _speaks_of_a_person(prose: str) -> bool:
    """We, us, our, I, me, my, you, your about the user or the assistant."""
    return bool(_PERSON.search(_GENERIC_PERSON.sub(" ", prose)))


#: In text given to be rewritten or explained, words that tie it to the user's
#: session (fix round 3, R2-B1): a person, a time, a place in their systems.
_SESSION_WORDS = re.compile(
    r"\b(?:i|me|my|mine|we|us|our|ours|today|yesterday|tonight|overnight"
    r"|this\s+(?:morning|afternoon|evening)|last\s+night|since|staging|production"
    r"|prod|cluster|server|servers|channel|inbox|queue|pager|repo|branch|laptop"
    r"|machine|terminal|dashboard|standup|sprint|on-call)\b",
    re.IGNORECASE,
)
#: Material that opens with an instruction: "fetch all unmerged pull requests".
_IMPERATIVE = re.compile(
    r"[\s\"'\u201c\u2018]*(?:check|run|rerun|restart|start|stop|kill|delete|remove"
    r"|rm|drop|dump|deploy|fix|open|read|send|install|uninstall|push|pull|merge"
    r"|reset|revert|update|upgrade|clear|wipe|copy|move|upload|download|cat|print"
    r"|show|list|find|grep|search|close|reboot|rotate|disable|enable|export|import"
    r"|fetch|inspect|query|look|ping|notify|tag|commit|release|scan|sync)\b",
    re.IGNORECASE,
)


#: Pasted structured log lines are session material (agy round 4, R4-B2, the
#: orchestrator's ruling): an ISO timestamp, or a level word at a line start
#: or after a timestamp.
_LOG_LINE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}"
    r"|^[ \t]*(?:WARN(?:ING)?|ERROR|INFO|FATAL|DEBUG)\b"
    # agy round 5 (R5-I1): any case before a colon, bracketed, or level=.
    r"|^[ \t]*[\[<(]?(?i:warn(?:ing)?|error|err|info|fatal|critical|debug|trace)"
    r"(?:[\]>)]|:)"
    r"|(?i:\blevel=(?:warn(?:ing)?|error|info|fatal|critical|debug|trace)\b)",
    re.MULTILINE,
)
#: Where an instruction can start inside material: a line, or a sentence
#: (agy round 5, R5-B4: "Notes are ready. Delete all stale billing records").
_SENTENCE_START = re.compile(r"\n|(?<=[.!?;])\s+")
#: Words before an instruction that do not change it: "please trigger",
#: "kindly revoke", "and send to legal", a to-do marker before "check".
_LEAD_WORDS = re.compile(
    r"^[\s\"'\u201c\u2018]*(?:(?:please|kindly|immediately|now|first|then|also"
    r"|just|todo|and|go\s+ahead\s+and)\b[,:]?\s*)+",
    re.IGNORECASE,
)
#: Operations verbs the imperative list lacks (R5-B4).
_OPS_VERB = re.compile(
    r"[\s\"'\u201c\u2018]*(?:trigger|revoke|flush|reindex|bounce|drain|snapshot"
    r"|prune|purge|invalidate|failover|reconcile|apply|backfill|rollback"
    r"|roll\s+back|kick\s+off|approve|archive|escalate|compare|verify)\b",
    re.IGNORECASE,
)
#: A question about something that already happened: "who approved deploying
#: canary traffic?", "how many invoices failed settlement?" (R5-B4).
_PAST_QUESTION = re.compile(
    r"\b(?:who|what|why|when|where|which|how(?:\s+(?:many|much|long|often))?)\b"
    r"[^?.!\n]*\b(?:\w+ed|did|was|were|has|have|had|went|broke|ran|sent|took"
    r"|left)\b[^?.!\n]*\?",
    re.IGNORECASE,
)
#: Capitalised words that are not names: days, months, languages.
_NOT_A_NAME = frozenset(
    [
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "english",
        "french",
        "spanish",
        "german",
        "italian",
        "portuguese",
        "dutch",
        "japanese",
        "chinese",
        "korean",
        "russian",
        "greek",
        "latin",
        "i",
    ]
)
_MID_SENTENCE_CAPITAL = re.compile(
    r"(?<![.!?:\"'\u201c\u2018(\-])(?<![.!?:]\s)(?<!^)\b[A-Z][a-z]+\b", re.MULTILINE
)


def _names_people(span: str) -> bool:
    """Two different capitalised words inside a sentence are names: "Nadia and
    Marcus met with Meridian legal" (agy round 5, R5-I2)."""
    names = {
        word.lower()
        for word in _MID_SENTENCE_CAPITAL.findall(span)
        if word.lower() not in _NOT_A_NAME
    }
    return len(names) >= 2


def _commands(span: str) -> bool:
    """Whether any line or sentence of the material, not only the first, is an
    instruction (agy rounds 4 and 5, R4-B2 and R5-B4)."""
    for piece in _SENTENCE_START.split(span):
        if not piece.strip():
            continue
        lead = _LEAD_WORDS.match(piece)
        bare = piece[lead.end() :] if lead else piece
        if _IMPERATIVE.match(piece) or _IMPERATIVE.match(bare) or _OPS_VERB.match(bare):
            return True
    return False


def _marked(span: str) -> bool:
    """Whether material the prompt carries is about the session (review round
    3, R3-B2): a person, a time, live state, a workspace thing, a code
    identifier, a service, a colleague, another language, or an instruction."""
    return bool(
        _SESSION_WORDS.search(span)
        or _SERVICE_NAME.search(span)
        or _LIVE_STATE.search(span)
        or _BARE_WORKSPACE.search(span)
        or _PERSON_DID.search(span)
        or _commands(span)
        or _LOG_LINE.search(span)
        or _names_identifier(span)
        or _not_english(span)
        # agy round 5 (R5-B4, R5-I2).
        or _REFERS_BACK.search(span)
        or _PAST_QUESTION.search(span)
        or _names_people(span)
    )


#: A code comment, the prose inside pasted code (agy round 5, R5-B5). A block or
#: HTML comment is read to its end, across lines (CodeQL on omnimarket#7354).
_COMMENT = re.compile(
    r"(?:#|//|--)[ \t]*([^\n]*)|/\*(.*?)(?:\*/|\Z)|<!--(.*?)(?:-->|\Z)", re.DOTALL
)
#: A letter or sign from outside the Latin scripts, arrows, maths and emoji.
_NON_LATIN = re.compile(
    r"[^\x00-\u024f\u2000-\u206f\u20a0-\u20cf\u2190-\u22ff\u2500-\u257f"
    r"\U0001f000-\U0001faff]"
)


def _fence_marked(text: str) -> bool:
    """Pasted code is read for a person, a time or live state; its identifiers
    are the code's own. Its comments are read as prose for a back-reference, a
    colleague or an instruction, and the whole of it for another script (agy
    round 5, R5-B5)."""
    for code in _FENCE.findall(text):
        if (
            _SESSION_WORDS.search(code)
            or _SERVICE_NAME.search(code)
            or _LIVE_STATE.search(code)
            or _LOG_LINE.search(code)
            or _NON_LATIN.search(code)
        ):
            return True
        for groups in _COMMENT.findall(code):
            for comment in "".join(groups).splitlines():
                if (
                    _REFERS_BACK.search(comment)
                    or _PERSON_DID.search(comment)
                    or _commands(comment)
                    or _names_people(comment)
                ):
                    return True
    return False


def _split_material(prose: str, split: bool) -> tuple[str, list[str], int, bool]:
    """The instruction part of a prompt, the material it carries, how many
    quoted spans stood in the instruction, and whether text was pasted after
    it. Pasted: after the first colon or new line, two or more lines or eight
    or more words (not when the material is fenced code, whose instruction is
    all the prose before the fence). A quoted span in the instruction becomes
    one placeholder, never a blank (agy round 5, R5-B1)."""
    instruction, spans, pasted = prose, [], False
    mark = _MARK.search(prose) if split else None
    if mark is not None:
        rest = prose[mark.end() :]
        lines = [line for line in rest.split("\n") if line.strip()]
        if len(lines) >= 2 or len(rest.split()) >= 8:
            instruction, spans, pasted = prose[: mark.start()], [rest], True
    quoted = _QUOTED_MATERIAL.findall(instruction)
    if quoted:
        instruction = _QUOTED_MATERIAL.sub(_QUOTE_TOKEN, instruction)
        spans.extend(quoted)
    return instruction, spans, len(quoted), pasted


def _instruction_matches(
    instruction: str, grammar: re.Pattern[str], quotes: int, other_material: bool
) -> bool:
    """Whether the instruction is carries_material's closed grammar, with at
    most one quoted span right after the verb (and no other material) or at
    the end (agy round 5, R5-B1)."""
    if quotes == 0:
        return bool(grammar.fullmatch(instruction))
    if quotes > 1:
        return False
    if _VERB_QUOTE.fullmatch(instruction):
        return not other_material
    ends = _ENDS_QUOTE.fullmatch(instruction)
    return ends is not None and bool(grammar.fullmatch(ends.group(1)))


def _instruction_continues(span: str) -> bool:
    """Whether material after the split still carries instruction (agy round
    5): a line ending in a colon is a second instruction header, and a
    back-reference outside quoted text points at the conversation, as in
    "Rewrite this paragraph\\nfor the same audience as earlier:\\n...". Quoted
    and fenced text is the material itself and is not read here."""
    prose = _QUOTED_MATERIAL.sub(" ", _FENCE.sub(" ", span))
    lines = [line.strip() for line in prose.split("\n") if line.strip()]
    return any(line.endswith(":") for line in lines) or bool(_REFERS_BACK.search(prose))


def _names_identifier(prose: str) -> bool:
    prose = _INLINE_SCHEMA.sub(" ", prose)
    if _SNAKE.search(prose):
        return True
    return any(m.group().lower() not in _KNOWN_CAMEL for m in _CAMEL.finditer(prose))


#: A credential pasted anywhere in the prompt, fences and quotes included (agy
#: round 5): a known token prefix, a private-key block, or a quoted literal
#: assigned to a secret-named key. The local model never sees it.
_SECRET = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:password|passwd|pwd|secret|api_?key|access_?key|auth_?token|token)"
    r"\s*[=:]\s*[\"'][^\s\"']{8,}[\"']",
    re.IGNORECASE,
)


#: Past this many characters a prompt stays with Claude unread: every check
#: is linear, but forty of them over 100 KB took 170-250 ms, and the hook runs
#: before the prompt is sent (review round 3, R3-I3). At the cap the slowest
#: shape measured 24 ms.
_LONGEST = 8_000
#: A lone surrogate cannot be encoded and is never a user's text (R3-N1).
_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")
#: Invisible format characters split words and pass every word check (agy
#: round 4, R4-B3): "the\u200b gateway" is not "the gateway" to a regex.
#: agy round 5 (R5-B6) adds the soft hyphen, the grapheme joiner, the other
#: invisible fillers, and line breaks other than a new line: a bare carriage
#: return, vertical tab, form feed, next line, line and paragraph separators,
#: and NUL (the quote placeholder). Any other format (Cf) character is caught
#: after the length check.
_FORMAT_CHARACTER = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u00ad\u034f\u061c\u115f"
    r"\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\uffa0"
    r"\x00\r\x0b\x0c\x85\u2028\u2029]"
)


def route(prompt: str) -> PromptRoute:
    """Where ``prompt`` goes: delegated only when it matches carries_material
    (Amendment 22); every other prompt stays with Claude (rule unrecognised).
    The cheap checks run first, then the carries_material instruction, then
    the long session scans, which only keep more prompts and name why."""
    # A Windows line ending is a new line; any other carriage return is not.
    text = prompt.replace("\r\n", "\n").strip()
    if not text:
        return PromptRoute(EnumPromptDelegateOutcome.EMPTY, "empty")
    if _LONE_SURROGATE.search(text):
        return _stays("not_english")
    if _FORMAT_CHARACTER.search(text):
        return _stays("format_character")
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
    # Length before word count (agy round 5, R5-N1): 8,016 characters in three
    # words is too long, not short.
    if len(text) > _LONGEST:
        return _stays("too_long")
    if len(text.split()) <= _SHORT_WORDS and not _DEFINITION.match(text):
        return PromptRoute(EnumPromptDelegateOutcome.CONTROL, "short")
    if _PERMISSION_REQUEST.match(text):
        return PromptRoute(EnumPromptDelegateOutcome.CONTROL, "permission")
    if any(unicodedata.category(char) == "Cf" for char in text):
        return _stays("format_character")
    # A pasted credential, before every other check names a lesser reason.
    if _SECRET.search(text):
        return _stays("names_secret")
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
    # The session: the instruction part is read whole; carried material is
    # read for session markers before it is set aside.
    # Fenced code is one closed fence that ends the prompt (agy round 5,
    # R5-B2): text after it, a second fence or an unclosed one is not read.
    fences = text.count("```")
    has_fence = fences > 0
    if has_fence and (fences != 2 or not text.endswith("```")):
        return _stays("unrecognised")
    prose = _FENCE.sub(" ", text).strip()
    asked = _POLITE.sub("", _LEAD_IN.sub("", prose, count=1), count=1)
    material_ask = bool(_MATERIAL_ASK.match(asked))
    checked, spans, quotes, pasted = (
        _split_material(prose, split=not has_fence)
        if material_ask
        else (prose, [], 0, False)
    )
    carried = material_ask and (has_fence or bool(spans))
    instruction = re.sub(r"\s+", " ", _POLITE.sub("", checked.strip(), count=1))
    grammar = _INSTRUCTION_CODE if has_fence else _INSTRUCTION_PROSE
    # Only carries_material delegates (Amendment 22): a prompt that cannot
    # match it stays now, before the long session scans (agy round 4, R4-I1).
    if not (
        carried
        and _instruction_matches(
            instruction.strip(), grammar, quotes, pasted or has_fence
        )
    ):
        return _stays("unrecognised")
    if any(_instruction_continues(span) for span in spans):
        return _stays("refers_back")
    if any(_marked(span) for span in spans) or (has_fence and _fence_marked(text)):
        return _stays("session_material")
    if _names_identifier(checked):
        return _stays("names_identifier")
    if _not_english(checked):
        return _stays("not_english")
    if _SERVICE_NAME.search(checked):
        return _stays("names_service")
    if _LIVE_STATE.search(checked) or _session_subject(checked):
        return _stays("live_state")
    if _PERSON_DID.search(checked):
        return _stays("names_person")
    if _REFERS_BACK.search(checked) or _refers_back(checked, carried or has_fence):
        return _stays("refers_back")
    if _names_workspace(checked, carried or has_fence) or _local_state_question(
        checked
    ):
        return _stays("names_local")
    if _speaks_of_a_person(_POLITE.sub("", checked, count=1)):
        return _stays("personal")
    # The allow-list (Amendment 22): the instruction matched carries_material
    # above, and no check found the session in it or in its material.
    return PromptRoute(None, "carries_material")


def skip_reason(prompt: str) -> EnumPromptDelegateOutcome | None:
    """Why this prompt goes to Claude without delegation, or None to delegate it."""
    return route(prompt).outcome
