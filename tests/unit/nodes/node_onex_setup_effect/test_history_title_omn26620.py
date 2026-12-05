"""OMN-26620: Recent tasks and /resume name a task by the user's words.

The Claude Code plugin stores the prompt it delegated, which starts with
"Recent conversation (may be partial):" and puts the user's message after a
"User message:" line (seen on a test Mac 2026-12-05 12:12). Failure modes:
the list shows the header for every plugin task; a session's first prompt has
no conversation, so the prompt starts with "User message:" and the list showed
that line (e2e 2026-12-05 07:19Z); a plain task (onex delegate)
loses its first line; a message that itself spans lines is cut to nothing.
"""

from __future__ import annotations

from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask

_PLUGIN = (
    "Recent conversation (may be partial):\nUSER: What can you do for me?\n\n"
    "User message:\nSummarize this text in one sentence.\nThe library opened.\n"
)


def _task(prompt: str) -> PastTask:
    return PastTask(
        at=None, prompt=prompt, answer="", model="m", ok=True, saved_usd=None
    )


def test_a_plugin_task_is_named_by_the_users_message() -> None:
    task = _task(_PLUGIN)
    assert task.title == "Summarize this text in one sentence."
    assert task.asked == "Summarize this text in one sentence.\nThe library opened."
    assert "Recent conversation" not in task.asked


def test_a_plain_task_keeps_its_first_line() -> None:
    task = _task("  Reply with exactly one word: hello\nsecond line\n")
    assert task.title == "Reply with exactly one word: hello"
    assert task.asked == "Reply with exactly one word: hello\nsecond line"


def test_the_last_user_message_wins() -> None:
    task = _task(
        _PLUGIN.replace("USER: What", "USER: x\n\nUser message:\nold ask\nUSER: What")
    )
    assert task.title == "Summarize this text in one sentence."


def test_a_first_prompt_starts_with_the_marker() -> None:
    task = _task(
        "User message:\nSummarize this text in one sentence:\nThe library opened.\n"
    )
    assert task.title == "Summarize this text in one sentence:"
    assert task.asked == "Summarize this text in one sentence:\nThe library opened."
