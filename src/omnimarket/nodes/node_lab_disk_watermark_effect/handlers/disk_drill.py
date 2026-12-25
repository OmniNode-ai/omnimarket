# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A drill of the disk alarms on a small volume of its own (OMN-28174).

Three faults filled the lab's disks unseen: a volume nobody watched was written to, a volume passed its mark, and an upkeep
timer had stopped. The drill makes each of them on a small volume and a timer it creates, runs the same reading the host
runs every five minutes, and asks whether the alarm named the fault, wrote its ledger row and reached the alert channel.
Nothing of the host is touched, and the volume, the timer and the drill's own state are gone when it ends.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import yaml

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    CONTRACT,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_disk_drill import (
    ModelDiskDrillResult,
    ModelDiskDrillSettings,
    ModelDiskDrillStep,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelDiskAlarm,
    ModelLabDiskWatermarkOverlay,
    ModelWatermarkHost,
    ModelWatermarkVolume,
)

UNIT = "onex-disk-drill-upkeep"
#: Reads the drill's own row, given as an overlay file, and returns the alarms of that run.
Read = Callable[[str, str], Sequence[ModelDiskAlarm]]
Run = Callable[[Sequence[str]], None]


def load_drill() -> ModelDiskDrillSettings:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return ModelDiskDrillSettings(**document["disk_drill"])


def runner(settings: ModelDiskDrillSettings) -> Run:
    """Runs one command and raises when it fails: a drill that could not make its fault proves nothing."""

    def run(argv: Sequence[str]) -> None:
        subprocess.run(
            list(argv),
            check=True,
            capture_output=True,
            timeout=settings.command_timeout_seconds,
        )

    return run


class DiskAlarmDrill:
    """Makes the three faults on one host and reads what the alarm did."""

    def __init__(self, settings: ModelDiskDrillSettings, read: Read, run: Run) -> None:
        self._settings = settings
        self._folder = Path(settings.state_folder).expanduser()
        self._units = Path(settings.unit_folder).expanduser()
        self._read = read
        self._run = run

    def drill(self, row: ModelWatermarkHost) -> ModelDiskDrillResult:
        shutil.rmtree(self._folder, ignore_errors=True)
        self._folder.mkdir(parents=True)
        name = f"{row.name}-drill"
        with self._volume() as volume:
            undeclared = self._step(
                "a writer on a volume no setting declares",
                f"undeclared:{volume}",
                name,
                row,
            )
            declared = row.model_copy(
                update={
                    "volumes": (
                        *row.volumes,
                        ModelWatermarkVolume(
                            path=str(volume),
                            warn_percent=self._settings.warn_percent,
                            page_percent=self._settings.page_percent,
                        ),
                    )
                }
            )
            filler = volume / "filler"
            size = self._settings.size_mib * self._settings.page_percent // 100
            self._run(["fallocate", "-l", f"{size}M", str(filler)])
            full = self._step("a full volume", f"mark:{volume}", name, declared)
            filler.unlink()
            with self._stopped_timer():
                stopped = self._step(
                    "a stopped upkeep timer", f"cleanup:{UNIT}.service", name, declared
                )
            left = {alarm.key for alarm in self._alarms(name, declared)}
        steps = (undeclared, full, stopped)
        result = ModelDiskDrillResult(
            host=row.name,
            steps=steps,
            cleared=not left.intersection(step.key for step in steps),
        )
        shutil.rmtree(self._folder, ignore_errors=True)
        return result

    def _step(
        self, fault: str, key: str, name: str, row: ModelWatermarkHost
    ) -> ModelDiskDrillStep:
        found = {alarm.key: alarm for alarm in self._alarms(name, row)}.get(key)
        return ModelDiskDrillStep(
            fault=fault,
            key=key,
            raised=found is not None,
            written=found is not None and found.written,
            posted=found is not None and found.posted,
            note=found.note if found is not None else "the reading named no such fault",
        )

    def _alarms(self, name: str, row: ModelWatermarkHost) -> Sequence[ModelDiskAlarm]:
        """One reading of the drill's row: the host's volumes, a state of its own, no class scan and no bus event."""
        drilled = row.model_copy(
            update={
                "name": name,
                "reading_file": str(self._folder / "reading.json"),
                # The floor is a share of the drill's own small volume, not the host's.
                "admission_floor_gb": 0.001,
                "class_roots": (),
                "docker": None,
                "growth": None,
                "day_verdict": None,
            }
        )
        overlay = self._folder / "overlay.yaml"
        document = ModelLabDiskWatermarkOverlay(hosts=(drilled,))
        overlay.write_text(
            yaml.safe_dump(document.model_dump(mode="json", exclude_none=True)),
            encoding="utf-8",
        )
        return self._read(name, str(overlay))

    @contextmanager
    def _volume(self) -> Iterator[Path]:
        """A small ext4 volume in a file. Making and mounting it needs root, as for every volume."""
        image, point = self._folder / "volume.img", self._folder / "volume"
        point.mkdir()
        self._run(["truncate", "-s", f"{self._settings.size_mib}M", str(image)])
        # Through sudo for its path as well: mkfs is in no user unit's PATH.
        self._run(["sudo", "-n", "mkfs.ext4", "-q", "-F", "-m", "0", str(image)])
        self._run(["sudo", "-n", "mount", "-o", "loop", str(image), str(point)])
        try:
            self._run(["sudo", "-n", "chmod", "0777", str(point)])
            yield point
        finally:
            self._run(["sudo", "-n", "umount", str(point)])

    @contextmanager
    def _stopped_timer(self) -> Iterator[None]:
        """An enabled timer that somebody stopped. Its service does nothing."""
        service, timer = (
            self._units / f"{UNIT}.{kind}" for kind in ("service", "timer")
        )
        self._units.mkdir(parents=True, exist_ok=True)
        service.write_text(
            "[Unit]\nDescription=disk drill, does nothing\n[Service]\nType=oneshot\nExecStart=/bin/true\n",
            encoding="utf-8",
        )
        timer.write_text(
            "[Unit]\nDescription=disk drill\n[Timer]\nOnCalendar=yearly\n[Install]\nWantedBy=timers.target\n",
            encoding="utf-8",
        )
        try:
            self._run(["systemctl", "--user", "daemon-reload"])
            self._run(["systemctl", "--user", "enable", "--now", timer.name])
            self._run(["systemctl", "--user", "stop", timer.name])
            yield
        finally:
            self._run(["systemctl", "--user", "disable", "--now", timer.name])
            service.unlink()
            timer.unlink()
            self._run(["systemctl", "--user", "daemon-reload"])


__all__ = ["UNIT", "DiskAlarmDrill", "load_drill", "runner"]
