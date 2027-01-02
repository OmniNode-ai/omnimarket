# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the Agent Hub relay pilot (OMN-26583): room to topic, then topic to room.

Room to topic: a room message after the saved cursor that mentions ``@<relay handle>`` and was not
posted by the relay is sent to ``bus_to`` on ``thread`` as ``bus_sender``, the one registered relay
sender. The room handle goes into the text as ``[agent-hub #<channel> @<handle> seq=<n>]``; the hub
does not prove who a handle is, so the relay never sends as that handle. The bus id comes from the
room message and from an id this relay made for its own saved state, so one sent again after a process that
ended before it saved is the same message to every reader, and the same words under the same number of another hub
are another message.

Topic to room: a message addressed to ``bus_sender`` on ``thread`` from a sender on ``bus_peers`` is
posted into the channel under the relay handle, prefixed ``[onex bus from=<sender> id=<id>]``. A
sender that is not on the peer list is counted and left in the topic. The read already drops records
whose sender proof fails (``rejections``); the peer list keeps the relay to registered senders.

The first pass relays nothing: it starts the room cursor at the room's latest message and the topic
cursor at now, so that pass replays no history into either side. That start is saved before any bus call, so a
first pass that is refused does not move it forward past what is written meanwhile.

A message dated ahead of the relay's clock does not move the topic cursor (OMN-28236). It is read again
on each pass until its time comes, so its id is kept that long, outside the bound on the other ids. A
saved cursor ahead of that clock comes back to it, so a clock that is set back can read older messages.
"""

from __future__ import annotations

import errno
import hashlib
import re
import time
import urllib.error
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_hub_relay import (
    ModelAgentHubRelayConfig,
    ModelAgentHubRelayReport,
    ModelAgentHubRelayRequest,
    ModelAgentHubRelayState,
    ModelAgentHubRoomMessage,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message_request import (
    ModelAgentMessageReadRequest,
    ModelAgentMessageReadResult,
    ModelAgentMessageSendRequest,
)
from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_agent_hub_room import (
    ProtocolAgentHubRoom,
)
from omnimarket.nodes.node_agent_message_client_effect.runtime import (
    AgentMessageRuntime,
    caller_identity,
)

_HANDLE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_READ_LIMIT = 200
_KEEP_IDS = 500
#: Not a bus id: the entry of ``relayed_bus_ids`` that names this saved state. It is an entry and not a field of its
#: own because the state refuses an unknown field, and the relay before this change must still read the file.
_RELAY_ID = "relay-id:"
BACKOFF_CAP_SECONDS = 300.0


def hub_unreachable(exc: BaseException) -> bool:
    """True when ``exc`` means the loopback hub refused or did not answer (OMN-27631).

    An HTTP answer such as a 401 is not unreachable: the hub spoke, so the caller must see it.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, urllib.error.URLError | ConnectionError | TimeoutError):
        return True
    return isinstance(exc, OSError) and exc.errno == errno.ECONNREFUSED


def next_backoff(
    previous: float, floor: float, cap: float = BACKOFF_CAP_SECONDS
) -> float:
    """The next wait: ``floor`` first, then doubled each attempt, never above ``cap``."""
    if previous <= 0:
        return min(floor, cap)
    return min(previous * 2, cap)


class AgentHubRelayRefusalError(ValueError):
    """A relay setting the caller must fix; nothing was read or sent."""

    exit_code = 2


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _mentions(body: str, handle: str) -> bool:
    return re.search(rf"(?<![\w-])@{re.escape(handle)}(?![\w-])", body) is not None


def room_to_bus_text(message: ModelAgentHubRoomMessage) -> str:
    return f"[agent-hub #{message.channel} @{message.sender} seq={message.seq}] {message.body}"


def bus_to_room_text(sender: str, message_id: str, text: str) -> str:
    return f"[onex bus from={sender} id={message_id[:12]}] {text}"


class HandlerAgentHubRelay:
    """Relay one pass between an Agent Hub room channel and the agent message topic."""

    def __init__(
        self,
        room: ProtocolAgentHubRoom | None = None,
        runtime: AgentMessageRuntime | None = None,
        clock: Callable[[], datetime] = _utc_now,
        checkpoint: Callable[[ModelAgentHubRelayState], None] = lambda _state: None,
        timer: Callable[[], float] = time.monotonic,
    ) -> None:
        self._room_or_none = room
        self._runtime_or_none = runtime
        self._clock = clock
        self._checkpoint = checkpoint
        self._timer = timer

    @property
    def _room(self) -> ProtocolAgentHubRoom:
        if self._room_or_none is None:
            raise RuntimeError("HandlerAgentHubRelay was built without a room")
        return self._room_or_none

    @property
    def _runtime(self) -> AgentMessageRuntime:
        if self._runtime_or_none is None:
            raise RuntimeError("HandlerAgentHubRelay was built without a runtime")
        return self._runtime_or_none

    def _checked(self, config: ModelAgentHubRelayConfig) -> ModelAgentHubRelayConfig:
        sender = config.bus_sender.strip() or caller_identity(self._runtime.environ)
        if not sender:
            raise AgentHubRelayRefusalError(
                "the relay sender is unset: pass --bus-sender or set $ONEX_LANE to the registered relay sender"
            )
        if not config.bus_to.strip():
            raise AgentHubRelayRefusalError(
                "--bus-to names the lane the room's messages go to"
            )
        if not config.thread.strip():
            raise AgentHubRelayRefusalError("--thread names the relay's conversation")
        if not _HANDLE.match(config.relay_handle):
            raise AgentHubRelayRefusalError(
                f"{config.relay_handle!r} is not a room handle (lowercase letters, digits, - and _)"
            )
        peers = tuple(p.strip() for p in config.bus_peers if p.strip()) or (
            config.bus_to.strip(),
        )
        return config.model_copy(
            update={
                "bus_sender": sender,
                "bus_to": config.bus_to.strip(),
                "thread": config.thread.strip(),
                "bus_peers": peers,
            }
        )

    def handle(self, request: ModelAgentHubRelayRequest) -> ModelAgentHubRelayReport:
        return self.relay_once(request.config, request.state)

    def relay_once(
        self, config: ModelAgentHubRelayConfig, state: ModelAgentHubRelayState
    ) -> ModelAgentHubRelayReport:
        cfg = self._checked(config)
        now = self._clock()
        if state.bus_since is not None and state.bus_since > now:
            # Kept before any call: a pass that fails must not leave the cursor ahead of the clock.
            state = state.model_copy(update={"bus_since": now})
            self._checkpoint(state)
        page = self._room.read_after(cfg.channel, state.room_seq)
        first = state.room_seq is None
        start = page.latest_seq if state.room_seq is None else state.room_seq
        relay_id = next(
            (i for i in state.relayed_bus_ids if i.startswith(_RELAY_ID)), None
        )
        if first or relay_id is None:
            # Kept before any bus call: the start is where this relay began, stopped or not, and a message
            # sent again must find the id it was first sent under.
            relay_id = f"{_RELAY_ID}{uuid.uuid4().hex}"
            others = (i for i in state.relayed_bus_ids if not i.startswith(_RELAY_ID))
            state = state.model_copy(
                update={
                    "room_seq": start,
                    "bus_since": state.bus_since or now,
                    "relayed_bus_ids": (*others, relay_id),
                }
            )
            self._checkpoint(state)
        room_seq, room_to_bus = self._room_to_bus(
            cfg, state, start, () if first else page.messages, relay_id
        )
        # The clock may step back during a pass, so it is read again right before the topic and before
        # the cursor is saved. The messages between the clock and the old cursor are read in this pass:
        # by the next one the clock may have recovered, and an old message would look like a new one.
        # How long a read took comes from a timer, which a clock change does not touch: a message dated
        # up to the clock before the read plus that time may be new.
        old = state.bus_since or now
        earliest, began = self._clock(), self._timer()
        bus_since = min(old, earliest)
        result = self._read(cfg, bus_since)
        relayed = list(state.relayed_bus_ids)
        relayed += self._older_ids(result, earliest, began, old, relayed)
        bus_to_room: list[int] = []
        skipped: list[str] = []
        for message in result.messages:
            if message.message_id in relayed or message.sender == cfg.bus_sender:
                continue
            if message.sender not in cfg.bus_peers:
                skipped.append(message.sender)
                continue
            seq = self._room.post(
                cfg.channel,
                cfg.relay_handle,
                bus_to_room_text(message.sender, message.message_id, message.text),
            )
            bus_to_room.append(seq)
            relayed.append(message.message_id)
        last, began = self._clock(), self._timer()
        earliest = min(earliest, last)
        after = self._after(
            result, max([room_seq, *bus_to_room]), bus_since, relayed, earliest
        )
        if bus_since > earliest:
            # It stepped back since. What was posted is kept first.
            self._checkpoint(after)
            older = self._older_ids(
                self._read(cfg, earliest), earliest, began, bus_since, relayed
            )
            after = after.model_copy(
                update={
                    "bus_since": earliest,
                    "relayed_bus_ids": (*after.relayed_bus_ids, *older),
                }
            )
        self._checkpoint(after)
        return ModelAgentHubRelayReport(
            room_to_bus=tuple(room_to_bus),
            bus_to_room=tuple(bus_to_room),
            skipped_senders=tuple(skipped),
            unverified=result.unverified,
            rejections=len(result.rejections),
            state=after,
        )

    @staticmethod
    def _after(
        result: ModelAgentMessageReadResult,
        room_seq: int,
        bus_since: datetime,
        relayed: list[str],
        clock: datetime,
    ) -> ModelAgentHubRelayState:
        ahead = {m.message_id for m in result.messages if m.sent_at > clock}
        return ModelAgentHubRelayState(
            room_seq=room_seq,
            bus_since=max(
                [bus_since, *(m.sent_at for m in result.messages if m.sent_at <= clock)]
            ),
            relayed_bus_ids=(
                *[i for i in relayed if i not in ahead][-_KEEP_IDS:],
                *[i for i in relayed if i in ahead],
            ),
        )

    def _read(
        self, cfg: ModelAgentHubRelayConfig, since: datetime
    ) -> ModelAgentMessageReadResult:
        return self._runtime.read(
            ModelAgentMessageReadRequest(
                to=cfg.bus_sender,
                thread=cfg.thread,
                since=since.isoformat(),
                limit=_READ_LIMIT,
            )
        )

    def _older_ids(
        self,
        result: ModelAgentMessageReadResult,
        clock: datetime,
        began: float,
        old: datetime,
        relayed: list[str],
    ) -> list[str]:
        """Messages dated after the read ended by the stepped clock, before the old cursor: never posted."""
        at = clock + timedelta(seconds=self._timer() - began)
        return [
            m.message_id
            for m in result.messages
            if at < m.sent_at < old and m.message_id not in relayed
        ]

    def _room_to_bus(
        self,
        cfg: ModelAgentHubRelayConfig,
        state: ModelAgentHubRelayState,
        room_seq: int,
        messages: tuple[ModelAgentHubRoomMessage, ...],
        relay_id: str,
    ) -> tuple[int, list[str]]:
        sent: list[str] = []
        cursor = room_seq
        for message in sorted(messages, key=lambda m: m.seq):
            if message.seq <= cursor:
                continue
            cursor = message.seq
            if message.sender == cfg.relay_handle or not _mentions(
                message.body, cfg.relay_handle
            ):
                continue
            text = room_to_bus_text(message)
            # One id for this room message in this relay's state. The hub gives a message a number and no id or
            # time, and a hub whose store was replaced counts from 1 again, so the number alone names nothing.
            key = "\0".join((relay_id, cfg.bus_to, cfg.thread, text))
            result = self._runtime.send(
                ModelAgentMessageSendRequest(
                    to=cfg.bus_to,
                    thread=cfg.thread,
                    kind="message",
                    platform=cfg.platform,
                    text=text,
                    sender=cfg.bus_sender,
                    stable_id=f"agent-hub-relay:{hashlib.sha256(key.encode()).hexdigest()}",
                )
            )
            sent.append(result.message.message_id)
            # Kept after each send: what comes next may be refused, and a reader that sees this message again
            # much later no longer knows its id.
            self._checkpoint(state.model_copy(update={"room_seq": cursor}))
        return cursor, sent
