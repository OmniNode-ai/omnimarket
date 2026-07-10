"""ModelKafkaProbeResult — output model for the Kafka topic emit probe node."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelKafkaProbeResult(BaseModel):
    """Result summary returned by the Kafka topic emit probe handler."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    probes_emitted: int = Field(
        default=0, description="Number of synthetic probe events emitted."
    )
    consumers_advanced: int = Field(
        default=0, description="Number of consumer groups observed advancing."
    )
    failures: list[str] = Field(
        default_factory=list,
        description="Topics/consumer groups that failed verification.",
    )
    probe_interval_seconds: int = Field(
        default=3600, description="Interval between probes in seconds."
    )


__all__ = ["ModelKafkaProbeResult"]
