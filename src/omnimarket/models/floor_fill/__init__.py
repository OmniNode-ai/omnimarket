# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared models of the floor fill nodes (OMN-22931).

The candidates compute, the lines compute, the reducer and the orchestrator
import their models from here and from no sibling node package.
"""

from __future__ import annotations

from omnimarket.models.floor_fill.enum_floor_fill_command import (
    EnumFloorFillCommand,
)
from omnimarket.models.floor_fill.enum_floor_fill_drop_reason import (
    EnumFloorFillDropReason,
)
from omnimarket.models.floor_fill.enum_floor_fill_entry_state import (
    EnumFloorFillEntryState,
)
from omnimarket.models.floor_fill.enum_floor_fill_lines_entry_state import (
    EnumFloorFillLinesEntryState,
)
from omnimarket.models.floor_fill.enum_floor_fill_lines_level import (
    EnumFloorFillLinesLevel,
)
from omnimarket.models.floor_fill.enum_floor_fill_lines_source import (
    EnumFloorFillLinesSource,
)
from omnimarket.models.floor_fill.enum_floor_fill_lines_start_kind import (
    EnumFloorFillLinesStartKind,
)
from omnimarket.models.floor_fill.enum_floor_fill_lines_verdict import (
    EnumFloorFillLinesVerdict,
)
from omnimarket.models.floor_fill.enum_floor_fill_status import (
    EXIT_CODE_BY_STATUS,
    EXIT_CODE_UNREACHABLE,
    LINE_REFUSED_TICK,
    LINE_UNREACHABLE,
    EnumFloorFillStatus,
)
from omnimarket.models.floor_fill.enum_floor_fill_trigger import (
    EnumFloorFillTrigger,
)
from omnimarket.models.floor_fill.model_floor_fill_alarm import (
    EnumFloorFillAlarmKind,
    ModelFloorFillAlarmRequest,
    ModelFloorFillAlarmResult,
    ModelFloorFillAlarmRow,
    ModelFloorFillPoolRead,
    ModelFloorFillRun,
    ModelFloorFillSentLane,
    ModelFloorFillSourceUnread,
)
from omnimarket.models.floor_fill.model_floor_fill_alarm_check import (
    ModelFloorFillAlarmCheckRequest,
    ModelFloorFillAlarmCheckResult,
)
from omnimarket.models.floor_fill.model_floor_fill_alarm_settings import (
    ALARM_OVERLAY_SECTION,
    FloorFillAlarmConfigError,
    ModelFloorFillAlarmSettings,
    load_floor_fill_alarm_settings,
)
from omnimarket.models.floor_fill.model_floor_fill_answer import (
    ModelFloorFillAnswer,
    ModelFloorFillKeyResult,
    ModelFloorFillStoredAnswer,
)
from omnimarket.models.floor_fill.model_floor_fill_candidates import (
    ModelFloorEntryTicketVerdict,
    ModelFloorFillCandidate,
    ModelFloorFillCandidatesRequest,
    ModelFloorFillCandidatesResult,
    ModelFloorFillLine,
    ModelFloorFillNotReady,
    ModelFloorFillStateEntry,
    ModelFloorFillStopped,
    ModelFloorFillStoppedNotReady,
    ModelFloorFillUnticketable,
    ModelFloorRecordRead,
    ModelFloorTaskPayloadVerdict,
    ModelStoppedLaneReport,
    parse_stamp,
)
from omnimarket.models.floor_fill.model_floor_fill_command import (
    ModelFloorFillCommandRequest,
    ModelFloorFillEntryResult,
)
from omnimarket.models.floor_fill.model_floor_fill_intent import (
    ModelFloorFillIntent,
)
from omnimarket.models.floor_fill.model_floor_fill_lines_request import (
    ModelFloorFillLinesEntry,
    ModelFloorFillLinesLine,
    ModelFloorFillLinesRequest,
    ModelFloorFillLinesStartResult,
    ModelFloorFillLinesUntickable,
    line_of_key,
)
from omnimarket.models.floor_fill.model_floor_fill_lines_result import (
    ModelFloorFillLinesFinding,
    ModelFloorFillLinesResult,
)
from omnimarket.models.floor_fill.model_floor_fill_observation import (
    ModelFloorFillObservation,
    ModelFloorFillReservedChecked,
    ModelFloorFillReserveRequested,
    ModelFloorFillSentChecked,
    ModelFloorFillStartFailed,
    ModelFloorFillTicketStored,
)
from omnimarket.models.floor_fill.model_floor_fill_reduce_input import (
    ModelFloorFillReduceInput,
)
from omnimarket.models.floor_fill.model_floor_fill_reduce_output import (
    ModelFloorFillReduceOutput,
)
from omnimarket.models.floor_fill.model_floor_fill_state import (
    FloorKey,
    ModelFloorFillEntry,
    ModelFloorFillState,
    line_and_task,
)
from omnimarket.models.floor_fill.model_start_criterion import (
    ModelFloorStartCriterion,
    ModelStartCriterionParse,
    ModelStartPrerequisite,
)

__all__: list[str] = [
    "ALARM_OVERLAY_SECTION",
    "EXIT_CODE_BY_STATUS",
    "EXIT_CODE_UNREACHABLE",
    "LINE_REFUSED_TICK",
    "LINE_UNREACHABLE",
    "EnumFloorFillAlarmKind",
    "EnumFloorFillCommand",
    "EnumFloorFillDropReason",
    "EnumFloorFillEntryState",
    "EnumFloorFillLinesEntryState",
    "EnumFloorFillLinesLevel",
    "EnumFloorFillLinesSource",
    "EnumFloorFillLinesStartKind",
    "EnumFloorFillLinesVerdict",
    "EnumFloorFillStatus",
    "EnumFloorFillTrigger",
    "FloorFillAlarmConfigError",
    "FloorKey",
    "ModelFloorEntryTicketVerdict",
    "ModelFloorFillAlarmCheckRequest",
    "ModelFloorFillAlarmCheckResult",
    "ModelFloorFillAlarmRequest",
    "ModelFloorFillAlarmResult",
    "ModelFloorFillAlarmRow",
    "ModelFloorFillAlarmSettings",
    "ModelFloorFillAnswer",
    "ModelFloorFillCandidate",
    "ModelFloorFillCandidatesRequest",
    "ModelFloorFillCandidatesResult",
    "ModelFloorFillCommandRequest",
    "ModelFloorFillEntry",
    "ModelFloorFillEntryResult",
    "ModelFloorFillIntent",
    "ModelFloorFillKeyResult",
    "ModelFloorFillLine",
    "ModelFloorFillLinesEntry",
    "ModelFloorFillLinesFinding",
    "ModelFloorFillLinesLine",
    "ModelFloorFillLinesRequest",
    "ModelFloorFillLinesResult",
    "ModelFloorFillLinesStartResult",
    "ModelFloorFillLinesUntickable",
    "ModelFloorFillNotReady",
    "ModelFloorFillObservation",
    "ModelFloorFillPoolRead",
    "ModelFloorFillReduceInput",
    "ModelFloorFillReduceOutput",
    "ModelFloorFillReserveRequested",
    "ModelFloorFillReservedChecked",
    "ModelFloorFillRun",
    "ModelFloorFillSentChecked",
    "ModelFloorFillSentLane",
    "ModelFloorFillSourceUnread",
    "ModelFloorFillStartFailed",
    "ModelFloorFillState",
    "ModelFloorFillStateEntry",
    "ModelFloorFillStopped",
    "ModelFloorFillStoppedNotReady",
    "ModelFloorFillStoredAnswer",
    "ModelFloorFillTicketStored",
    "ModelFloorFillUnticketable",
    "ModelFloorRecordRead",
    "ModelFloorStartCriterion",
    "ModelFloorTaskPayloadVerdict",
    "ModelStartCriterionParse",
    "ModelStartPrerequisite",
    "ModelStoppedLaneReport",
    "line_and_task",
    "line_of_key",
    "load_floor_fill_alarm_settings",
    "parse_stamp",
]
