# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The requirements of the writing part's window settlement (OMN-28719).

Declared callers: ``handle`` calls ``HandlerPrLandingGithubEffect.run_window_settle``; ``_window_merge`` calls
``window_bound_facts``, ``window_ended_row`` and ``sender_own_end``;
``_send_window_merge`` calls ``observed_merge_commit`` and ``window_merge_word``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal, Protocol

from omnimarket.models.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_event import (
    EnumPrLandingWindowEvent,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_grant import (
    ModelPrLandingWindowGrant,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)
from omnimarket.nodes.node_pr_landing_github_effect.protocols.protocol_pr_landing_window_store import (
    ProtocolPrLandingWindowStore,
)


class ProtocolPrLandingWindowSettleRules(Protocol):
    """One method per decision of the writing part."""

    def window_bound_facts(
        self, command: ModelPrLandingGithubRequest, grant: ModelPrLandingWindowGrant
    ) -> dict[str, object]:
        """The facts of the admitted change the window row carries from its claim on.

        Return exactly three entries: ``pr_number`` (the command's pr_number), ``head_sha``
        (the command's full head) and ``base_ref`` (the grant's base_ref; the admission that
        follows refuses a change on any other base). The node id is on the row already. The
        entries are written by the same write that claims the row (state consumed), so a
        sender that dies before the mark leaves them behind, and the mark keeps them."""
        ...

    def window_step(
        self, state: EnumPrLandingWindowState, event: EnumPrLandingWindowEvent
    ) -> EnumPrLandingWindowState | None:
        """The next window state, or None when the event is refused in that state.

        Accepted, and nothing else:
        closed + open = open; open + consume = consumed; consumed + mark = may_be_sent;
        consumed + refuse = unsent (asked only by the living owner that knows positively that
        it withheld the request); may_be_sent + withhold = unsent;
        may_be_sent + answer_merged = reconciled; may_be_sent + answer_unknown = uncertain;
        may_be_sent + recover = uncertain;
        uncertain, may_be_sent or consumed + observed_merge = reconciled;
        unsent or reconciled + close = closed.

        consumed + recover is refused: a cleared flight proves nothing about a sender.
        consumed + close is refused. Every other pair is refused."""
        ...

    def observed_merge_commit(
        self,
        body: object,
        *,
        pr_number: int,
        pr_node_id: str,
        head_sha: str,
        base_ref: str,
    ) -> str | None:
        """The full merge commit only when one read of a pull request shows the named change merged.

        Return body["merge_commit_sha"] when all of these hold, else None: body is an object;
        body["merged"] is the boolean True; body["number"] equals pr_number; body["node_id"]
        equals pr_node_id; body["head"]["sha"] equals head_sha; body["base"]["ref"] equals
        base_ref; body["merge_commit_sha"] is a string of exactly 40 lowercase hexadecimal
        characters. A missing, null or differently typed field gives None. ``state`` is not
        asked: a change that is open, or closed without a merge, proves nothing. The same
        predicate serves the settlement read and the read after an unusable merge answer. It
        never says that this execution caused the merge."""
        ...

    def window_row_may_settle(
        self,
        row: ModelPrLandingWindowRow | None,
        version: int,
        command: ModelPrLandingGithubRequest,
    ) -> bool:
        """Whether the stored row is the one this settle command may observe.

        True only when all hold: row is not None; version equals command.window_row_version
        (a row written since is another version, and settles nothing); row.repository equals
        command.repository; row.window_number equals command.window_number; row.state is
        consumed, may_be_sent or uncertain; row.pr_number, row.head_sha and row.base_ref are
        all present (a row missing any one of them is never settled by program).
        command.pr_number and command.head_sha are the asking change's and are not compared."""
        ...

    def window_merge_word(
        self, answered_commit: str | None, read_commit: str | None
    ) -> tuple[str | None, Literal["answered", "observed"] | None]:
        """Which commit and which word the sending road stores.

        (answered_commit, "answered") when the merge request's own answer named a commit;
        else (read_commit, "observed") when the independent read showed the merge; else
        (None, None). "answered" and "observed" stay two different words, and neither says
        that this execution caused the merge."""
        ...

    def window_ended_row(
        self,
        row: ModelPrLandingWindowRow,
        event: EnumPrLandingWindowEvent,
        *,
        commit: str | None,
        word: Literal["answered", "observed"] | None,
    ) -> ModelPrLandingWindowRow:
        """The row as an ending writes it.

        state is window_step(row.state, event), merge_commit_sha is commit, merge_word is
        word, and reason is None when a commit is given, else "outcome_uncertain". Every other
        field (window number, repository, node id, execution id, dispatch id and the three
        bound facts) is the row's, unchanged. Raise ValueError when window_step refuses the
        event: a refused step writes nothing.

        Calls: window_step"""
        ...

    def late_sender_accepts(
        self, row: ModelPrLandingWindowRow | None, marked: ModelPrLandingWindowRow
    ) -> bool:
        """Whether a sender that lost its conditional ending write may take ``row`` as its end.

        ``row`` is the current row, or the kept copy of the sender's own number; ``marked`` is
        the row the sender marked. True only when row is not None; its state is reconciled;
        window_number, repository, dispatch_id, pr_number, pr_node_id and head_sha each equal
        marked's; and merge_commit_sha is a string of exactly 40 lowercase hexadecimal
        characters. Either merge_word is accepted. Anything else is the refusal of today."""
        ...

    def sender_own_end(
        self,
        store: ProtocolPrLandingWindowStore,
        window_key: str,
        marked: ModelPrLandingWindowRow,
    ) -> bool:
        """After the sender lost its conditional ending write, say whether its own end is stored.

        Load the row at window_key. When its window_number is not marked.window_number (a
        later window holds the key) or it cannot be parsed, load the kept copy at
        ``<window_key>|<marked.window_number>`` instead. Return
        late_sender_accepts(that row, marked). Write nothing, to either key, and send
        nothing. A store that cannot be read gives False.

        Calls: late_sender_accepts"""
        ...

    async def settle_window_row(
        self,
        store: ProtocolPrLandingWindowStore,
        command: ModelPrLandingGithubRequest,
        read_pull: Callable[[int], Awaitable[object | None]],
    ) -> None:
        """The settlement of one earlier window: one load, at most one read, at most one write.

        Load ``landing_window|row|<command.repository>`` and parse it. When
        window_row_may_settle(row, the loaded version, command) is False, read nothing and
        write nothing. Else await read_pull(row.pr_number) once: the row's own number, never
        command.pr_number. read_pull gives the body of one unconditional read of that pull
        request, or None when there is no usable answer. commit is
        observed_merge_commit(body, pr_number=row.pr_number, pr_node_id=row.pr_node_id,
        head_sha=row.head_sha, base_ref=row.base_ref). When it is None, write nothing. Else
        write window_ended_row(row, observed_merge, commit=commit, word="observed") by one
        compare_and_set from the loaded version to that version plus one. A lost or failed
        write is left as it is: no second write and no other key is written, so a kept copy
        and a successor row are never touched. From may_be_sent or consumed nothing else is
        ever written: not uncertain and not unsent. A store that cannot be read or written
        raises nothing out of this function.

        Calls: window_row_may_settle, observed_merge_commit, window_ended_row"""
        ...

    async def run_window_settle(self, command: ModelPrLandingGithubRequest) -> None:
        """The settle_window operation. It answers nothing and can send no change to GitHub.

        Return None and raise nothing: the writing part publishes neither a completed nor a
        failed event for this operation, and the store is the only way the result is seen. In
        dry_run: no request and no store read or write. Otherwise read the landing_window
        document through self._setting_for_merge()() and take the store from
        self._window_store(document); an absent or unreadable document: nothing more.
        Whether the window is active is not asked. The read goes out with self._transport,
        or the live read transport when there is none, never with the writer App's identity,
        through one _Exchange. read_pull(number) sends
        pull_request_request(command.repository, number, etag=None), so no If-None-Match is
        sent, and gives the response body when the status is 200, else None; a refusal under
        the quota floor or a failed send gives None. Then await
        settle_window_row(the store, command, read_pull). The merge road is never entered.

        Calls: settle_window_row"""
        ...
