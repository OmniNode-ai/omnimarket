# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The token pool's command line: which verb was asked and with which values (OMN-27099).

The words of one call in, the parsed values out. A call argparse refuses ends the process the
way it always did, with the usage text on stderr.
"""

from __future__ import annotations

import argparse

from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool_command_line import (
    ModelPoolCommandLineRequest,
    ModelPoolCommandLineResult,
)

_ACTOR_HELP = (
    "who asked for this change, written on its mark event; left out, the variable the overlay's mark_events.actor_env "
    "names says, and without one the event reads unattributed"
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="node_claude_token_pool_effect")
    verbs = parser.add_subparsers(dest="verb", required=True)
    add = verbs.add_parser(
        "add", help="store a token from `claude setup-token` output read on stdin"
    )
    add.add_argument("--label", required=True, help="the account the token belongs to")
    add.add_argument(
        "--force", action="store_true", help="replace the token stored under this label"
    )
    resolve = verbs.add_parser(
        "resolve", help="write the first unlimited token to stdout (never a terminal)"
    )
    resolve.add_argument(
        "--drain-labels",
        default="",
        help="comma-separated labels a new lane start stays off while another is usable",
    )
    resolve.add_argument(
        "--lanes",
        default=None,
        help="the lanes running under each label, as <label>=<n>,...; empty means none are running",
    )
    export = verbs.add_parser(
        "export",
        help="write the stored token of --label to stdout, for a pipe into the secret store (never a terminal)",
    )
    export.add_argument("--label", required=True)
    export.add_argument(
        "--name",
        default=None,
        help="write NAME=value instead of the bare value, the dotenv line the secret seed node reads from stdin",
    )
    mark = verbs.add_parser(
        "mark-limited", help="the account behind --label hit its usage limit"
    )
    mark.add_argument("--label", required=True)
    mark.add_argument("--actor", default=None, help=_ACTOR_HELP)
    mark.add_argument("--seconds", required=True, type=float)
    mark.add_argument(
        "--exact",
        action="store_true",
        help="--seconds is the reset the limit notice itself names: it replaces the label's stamp, even an earlier one",
    )
    # --hold: --seconds is a reset named while the login still answers; the mark is held until then.
    mark.add_argument("--hold", action="store_true")
    usage = verbs.add_parser(
        "record-usage",
        help="store the usage a lane's stream reported for --label",
    )
    usage.add_argument("--label", required=True)
    usage.add_argument("--window", required=True, choices=("five_hour", "seven_day"))
    usage.add_argument(
        "--utilization",
        type=float,
        default=None,
        help="the fraction of the window used, 0 to 1; left out when the report states none",
    )
    usage.add_argument(
        "--resets-at",
        type=float,
        default=None,
        help="when the window resets, in epoch seconds; left out when the report states none",
    )
    revoke = verbs.add_parser(
        "mark-revoked",
        help="the OAuth token behind --label was revoked; skip it until re-added",
    )
    revoke.add_argument("--label", required=True)
    revoke.add_argument("--actor", default=None, help=_ACTOR_HELP)
    revoke.add_argument(
        "--evidence-stdin",
        action="store_true",
        help=(
            "the failing engine's closing output is read on stdin; the pool decides "
            "whether the mark is a real revoke or a 403 challenge page"
        ),
    )
    order = verbs.add_parser(
        "reorder", help="draw --labels first, in order, then every other token"
    )
    order.add_argument("--labels", required=True, help="comma-separated labels")
    verbs.add_parser(
        "release",
        help="drop the pin an assign or the spread rule set, so the tick's draw order stands",
    )
    tick = verbs.add_parser(
        "tick",
        help="re-sync marks, spread the draw order, swap a limited or revoked login",
    )
    tick.add_argument("--host", required=True, help="this host's name in the overlay")
    tick.add_argument("--dry-run", action="store_true")
    assign = verbs.add_parser(
        "assign", help="install the pool token named --label on this host's login"
    )
    assign.add_argument("--host", required=True, help="this host's name in the overlay")
    assign.add_argument(
        "--label", required=True, help="the account to put on this host"
    )
    assign.add_argument("--dry-run", action="store_true")
    login = verbs.add_parser(
        "login", help="name the pool token whose fingerprint equals this host's login"
    )
    login.add_argument("--host", required=True, help="this host's name in the overlay")
    login.add_argument(
        "--record",
        action="store_true",
        help="also count the use of that token in the pool",
    )
    status = verbs.add_parser(
        "status",
        help=(
            "print the pool status line; on a host the overlay does not declare it reads the marks from the "
            "overlay's marks source, or says plainly it reads an unsynced local copy and names no limited or "
            "revoked label"
        ),
    )
    status.add_argument(
        "--json", action="store_true", help="the whole result as JSON (no token)"
    )
    status.add_argument(
        "--labels",
        dest="show_labels",
        action="store_true",
        help=(
            "print the one line naming every account label with its limit state, the reset it reads and the "
            "hosts whose login is on it, and rewrite the labels mirror from that fresh read"
        ),
    )
    status.add_argument(
        "--usage",
        action="store_true",
        help=(
            "print one line per label from this host's pool: percent used and reset of each window, the "
            "reading's age and the login's age"
        ),
    )
    status.add_argument(
        "--entries",
        action="store_true",
        help=(
            "print this host's own pool entries (labels, fingerprints, marks) as the pool "
            "holds them, with no marks-source view; with --json the whole pool result"
        ),
    )
    return parser


class HandlerPoolCommandLine:
    """Parses one call of the pool's command line."""

    def handle(
        self, request: ModelPoolCommandLineRequest
    ) -> ModelPoolCommandLineResult:
        parsed = _parser().parse_args(list(request.argv))
        return ModelPoolCommandLineResult(values=vars(parsed))


__all__ = ["HandlerPoolCommandLine"]
