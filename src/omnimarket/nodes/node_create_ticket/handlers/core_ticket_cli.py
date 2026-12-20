"""Argument parser of the ticket node's command line (OMN-27958).

The parser lives here, in the node's handlers package, so the node's
``__main__`` entry point only parses, runs the handler and prints: the file-shape
ratchet (OMN-20304) lets a baselined file only shrink.
"""

from __future__ import annotations

import argparse

from omnimarket.models.model_ticket_io import DEFAULT_SEARCH_LIMIT, MAX_SEARCH_LIMIT
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    EnumTicketOperation,
)

# Every option that takes a string and defaults to empty: (flag, help).
_TEXT_ARGS = (
    ("--title", "Ticket title (create)."),
    ("--description", "Ticket description body (create)."),
    (
        "--description-file",
        "Read the description (create) from this file, byte for byte.",
    ),
    (
        "--ticket-id",
        "Ticket id, e.g. OMN-1234 (read, comment, transition, clear_project).",
    ),
    ("--body", "Comment body (comment)."),
    ("--body-file", "Read the comment body from this file."),
    (
        "--state",
        "Workflow state, e.g. Canceled: the target of a transition or the state a search is limited to.",
    ),
    (
        "--query",
        "Text a search matches against ticket titles and descriptions (search).",
    ),
    ("--assignee", "Assignee name a search is limited to (search)."),
    ("--day", "One UTC day, YYYY-MM-DD (repair_project)."),
    (
        "--from-project",
        "The project to clear from the day's lane-created tickets (repair_project).",
    ),
    ("--repo", "Primary repository label (e.g. omniclaude, omnibase_core)."),
    ("--parent", "Parent ticket ID for epic relationship (OMN-XXXX)."),
    ("--blocked-by", "Comma-separated blocking ticket IDs (OMN-XXXX,...)."),
    (
        "--pillar",
        "Ticket pillar (dashboard, onboarding); sets the assignee from the shared owner map.",
    ),
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create, read or comment on a Linear ticket."
    )
    parser.add_argument(
        "--operation",
        default=EnumTicketOperation.CREATE.value,
        choices=[op.value for op in EnumTicketOperation],
        help="create (default), read, read_batch, search, comment, transition, clear_project, repair_project, list_open or append_criteria.",
    )
    for flag, help_text in _TEXT_ARGS:
        parser.add_argument(flag, default="", help=help_text)
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_SEARCH_LIMIT,
        help=f"Most tickets a search returns, 1 to {MAX_SEARCH_LIMIT} (search).",
    )
    parser.add_argument(
        "--team",
        default="Omninode",
        help="Linear team name (default: Omninode).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Validate and run the guard without issuing any Linear write.",
    )
    return parser
