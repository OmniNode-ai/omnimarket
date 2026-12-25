# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one-line help ``onex --help`` prints for each omnimarket command (OMN-26615).

``[project.entry-points."onex.cli.help"]`` names each string below by ``module:ATTRIBUTE``,
so the help page imports this small module and not the command. Each string must equal what
the command prints for its own help; ``tests/unit/cli/test_onex_cli_help_table_omn26615.py``
enforces it. The entry value is a reference and not the text because ``importlib_metadata``
8.x parses every entry point value as ``module:attr`` and raises ValueError on help text
(OMN-24239: ``import cognee`` failed on it in the memory pilot venv).
"""

from __future__ import annotations

MCP_SERVER = "Serve a trusted composed ONEX profile over stdio."
PERFORMANCE_REVIEW = "Manage local performance-review settings and the review service."
MARKET = "Discover and install ONEX market packages."
TUI = "Open the full-screen onex terminal UI."
METERING = "Read this install's own delegation metering and savings."
CLOUD = "Delegate to the OmniNode platform with a dashboard API key."
LOCAL = "Manage this local onex deployment."
TEST_LOOP = "Run the delegated test loop; serve its focused runs on a lab host."
PR_STATE = "Read pull request state from the projection, never from GitHub."
AGENT_MESSAGE = (
    "Send and read messages between agents on any platform, over the event bus."
)
DASHBOARD = "Start, stop or open your onex dashboard."
STACK = "The self-hosted stack that /docker starts."
CODE_EDIT = "Run the delegated code edit loop over a git worktree."
LAB_WORK = (
    "Place heavy work on the pool host with the most free capacity, over the bus."
)
REPO_STATE = "Answer repository state from this host's mirror, pulling first only when it is behind."
REPO_STATE_REFRESH = "Refresh this host's PR watcher state; print the result; exit 0 when it moved forward."
WORK_LEDGER = "Append exact lab-host rows to the ledger host over the declared bus."
JOB_LOG_FILL = (
    "Fill the job-log cache from the merge-relevant runs of open pull requests."
)
BUS_BINDING = "The bus binding a command used, and the outbox it holds while degraded."
SECRET = "Manage the provider credentials this computer resolves references to."
MODELS = "Set up the models delegation can use: Google Gemini, OpenRouter, OpenAI, Reflection AI, Anthropic, Z.AI, OpenCode, OpenCode Go, a Local Provider (a server you run, by its address, with no key) or OpenAI-Compatible (any hosted address that speaks the OpenAI API, with a key)."
SEED = "Seed labelled fixture delegations through the real projection."
TENANT = "Create a tenant and mint and revoke its gateway keys, over the event bus."
SCM = "GitHub work through the source-control nodes: one verb, one typed answer."
SETTINGS = "Show your signed-in account, environment and dashboard address."
TICKET = (
    "Create, read, search, comment on or transition Linear tickets over the event bus."
)
CI = "CI operations over the event bus."
MCP_ADAPTER = "Generate MCP adapter nodes over the event bus."
WORK_LEDGER_RUNTIME = "Send ledger rows to the runtime-hosted append node."
LAB_ARCHIVE = (
    "Archive lab history older than seven days to Drive, then free the local copy."
)
LAB_STORY_LOG = "Write one ISO week of the work ledger as a sanitized lab story log."
SETUP = "Set up this computer for onex: the first command for a new developer."
DELEGATION = "Claude Code delegation, for every folder you run claude in."
PLUGINS = "Manage onex capability plugins; Claude bundles keep their host's format."
LAB = "Lab host operations."
TRAJECTORY_EVAL = "Publish trajectory evaluation commands by hand."
LOGIN = "Sign in to OmniNode with an API key (no browser), or with a code, or in your browser."
LOGOUT = "Sign out of OmniNode on this computer and at the sign-in server."
UPDATE = "Update onex in place; your settings and login stay."
UNINSTALL = "Remove onex; --all also removes settings, --dry-run shows what would go."
