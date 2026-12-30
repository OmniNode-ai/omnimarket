# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a roll that brings new schema steps waits for: the schema sources and the database backups (OMN-27589)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelSchemaSource(BaseModel):
    """One image of the roll that can carry schema steps; with no ``clone_name`` only its layers are compared."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    image: str = Field(min_length=1)
    """The logical name of the image, a key of the contract's ``settings_store``."""
    clone_name: str | None = None
    revision_label: str = ""
    revision_from_tag: bool = False
    paths: tuple[str, ...] = ()


class ModelBackupRequirement(BaseModel):
    """One database that must have a restored backup of the day, as the rolled namespace declares it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    namespace: str = Field(min_length=1)
    job_label: str = Field(min_length=1)
    """The ``app.kubernetes.io/name`` label of its backup Jobs."""
    container: str = Field(min_length=1)


class ModelLabSchemaBackupSettings(BaseModel):
    """The contract's ``config.lab_schema_backup`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    day_timezone: str
    log_tail_lines: int = Field(ge=1)
    declaration_configmap: str = Field(min_length=1)
    restore_lines: tuple[str, ...] = Field(min_length=1)
    """Regular expressions; a backup Job prints a line matching one only after its restore was read back."""
    schema_sources: tuple[ModelSchemaSource, ...] = Field(min_length=1)


class ModelSchemaBackupRequest(BaseModel):
    """The roll about to be applied, asked at ``at``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str
    from_tag: str
    to_tag: str
    at: AwareDatetime


class ModelSchemaBackupResult(BaseModel):
    """The roll may apply when ``missing`` is empty. ``unreadable`` marks a wait caused by a read that failed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    new_steps: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    unreadable: bool = False


__all__: list[str] = [
    "ModelBackupRequirement",
    "ModelLabSchemaBackupSettings",
    "ModelSchemaBackupRequest",
    "ModelSchemaBackupResult",
    "ModelSchemaSource",
]
