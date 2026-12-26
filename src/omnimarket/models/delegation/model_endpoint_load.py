# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""One model server's waiting-request count, as read at decision time (OMN-26534)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelEndpointLoad(BaseModel):
    """What one declared backend's server reported about its own queue.

    ``waiting`` is the count of requests the server holds without having started
    them (vLLM ``vllm:num_requests_waiting``, llama.cpp
    ``llamacpp:requests_deferred``). ``None`` means the server could not be read
    (unreachable, an error status, or no known counter in its scrape), and
    ``reason`` says which: an unreadable endpoint is never chosen on load while
    a readable one is available.

    ``running`` is the count it is working on. A server with every slot taken and
    nobody waiting yet reads ``waiting`` 0, the same as an idle one, so the pick
    needs both (OMN-28167). ``None`` when the scrape carries no such counter.

    ``answering`` is ``False`` only when the server gave no HTTP answer at all
    (refused or timed out). Such a server is not taken by order either while
    another eligible one can be read (OMN-19215); an unreadable server that did
    answer keeps its place.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_ref: str = Field(
        min_length=1, description="The routing backend_ref this reading is for."
    )
    waiting: int | None = Field(
        default=None,
        ge=0,
        description="Requests waiting on the server, or None when it was unreadable.",
    )
    running: int | None = Field(
        default=None,
        ge=0,
        description="Requests the server is working on, or None when it does not say.",
    )
    house_places: int | None = Field(
        default=None,
        ge=1,
        description="Slots a house request can use (slot count less the customer reserve), or None when none is taken off.",
    )
    answering: bool = Field(
        default=True,
        description="False when the server gave no HTTP answer to the read.",
    )
    reason: str = Field(
        default="",
        description="Why the server was unreadable; empty when it was read.",
    )

    @property
    def readable(self) -> bool:
        return self.waiting is not None

    @property
    def full(self) -> bool:
        """Whether every house place is taken by a running or waiting request (OMN-18925)."""
        return (
            self.house_places is not None
            and (self.running or 0) + (self.waiting or 0) >= self.house_places
        )


__all__: list[str] = ["ModelEndpointLoad"]
