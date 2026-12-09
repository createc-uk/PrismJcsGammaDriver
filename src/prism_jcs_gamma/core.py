"""Per-probe measurement, alarm and freshness state, independent of transport."""

from collections import deque
from dataclasses import dataclass
from enum import IntEnum
import math
import time

from .config import ProbeConfig, validate_probe
from .protocol import HealthFlag, parse_frame


class AlarmState(IntEnum):
    UNKNOWN = 0
    INACTIVE = 1
    ACTIVE = 2


class ProbeStatus(IntEnum):
    UNKNOWN = 0
    WAITING = 1
    OK = 2
    WARNING = 3
    STALE = 4
    ERROR = 5


@dataclass(frozen=True)
class Reading:
    serial_number: str
    raw_dose_usvh: float
    dose_usvh: float
    average_usvh: float
    sample_count: int
    health: tuple[HealthFlag, ...]
    alarm_state: AlarmState
    sequence: int
    unix_ns: int
    raw: bytes


@dataclass(frozen=True)
class Status:
    state: ProbeStatus
    alarm_state: AlarmState
    health: tuple[HealthFlag, ...]
    reason: str
    last_sample_age: float | None
    sequence: int
    serial_number: str


class ProbeState:
    def __init__(self, config: ProbeConfig, stale_timeout: float = 5.0):
        validate_probe(config)
        if isinstance(stale_timeout, bool) or not math.isfinite(stale_timeout) or stale_timeout <= 0:
            raise ValueError("stale_timeout must be finite and positive")
        self.config = config
        self.stale_timeout = stale_timeout
        self.state = ProbeStatus.WAITING
        self.alarm_state = AlarmState.UNKNOWN
        self.health = (HealthFlag.UNKNOWN,) * 4
        self.reason = "Waiting for fresh probe data"
        self.last_valid = None
        self.waiting_since = time.monotonic()
        self.sequence = 0
        self.serial_number = ""
        self.doses = deque(maxlen=10)

    def process(self, raw: bytes | str, wall_ns: int, monotonic: float) -> Reading:
        try:
            frame = parse_frame(raw, self.config.verify_crc)
            if self.config.expected_serial and frame.serial_number != self.config.expected_serial:
                raise ValueError("Probe serial does not match expected_serial")
            dose = frame.dose_usvh * self.config.calibration_factor
            if not math.isfinite(dose):
                raise ValueError("Calibrated dose must be finite")
            if self.last_valid is not None and monotonic - self.last_valid >= self.stale_timeout:
                self.doses.clear()
            # Do not partially mutate accepted state when arithmetic is invalid.
            candidates = list(self.doses)[-9:] + [dose]
            average = math.fsum(value / len(candidates) for value in candidates)
            if not math.isfinite(average):
                raise ValueError("Calibrated average must be finite")
        except (ValueError, OverflowError) as exc:
            self.mark_error(str(exc), clear_average=False)
            raise ValueError(str(exc)) from exc

        if dose >= self.config.dose_threshold_usvh:
            self.alarm_state = AlarmState.ACTIVE
        elif self.alarm_state != AlarmState.ACTIVE or dose < self.config.dose_threshold_usvh - self.config.alarm_hysteresis_usvh:
            self.alarm_state = AlarmState.INACTIVE
        self.doses.append(dose)
        self.last_valid = monotonic
        self.health = frame.health
        self.serial_number = frame.serial_number
        self.sequence += 1
        if HealthFlag.FAULT in frame.health:
            self.state = ProbeStatus.WARNING
            self.reason = "Probe health fault"
        elif self.alarm_state == AlarmState.ACTIVE:
            self.state = ProbeStatus.WARNING
            self.reason = "Dose threshold exceeded"
        else:
            self.state = ProbeStatus.OK
            self.reason = "Fresh probe data"
        return Reading(frame.serial_number, frame.dose_usvh, dose, average, len(candidates),
                       frame.health, self.alarm_state, self.sequence, wall_ns, frame.raw)

    def mark_waiting(self, reason="Waiting for fresh probe data", monotonic=None):
        self.state = ProbeStatus.WAITING
        self.reason = reason
        self.health = (HealthFlag.UNKNOWN,) * 4
        self.waiting_since = time.monotonic() if monotonic is None else monotonic
        self.doses.clear()

    def mark_error(self, reason: str, clear_average=True):
        self.state = ProbeStatus.ERROR
        self.reason = reason
        self.health = (HealthFlag.UNKNOWN,) * 4
        if clear_average:
            self.doses.clear()

    def check_stale(self, monotonic: float) -> bool:
        reference = self.last_valid if self.last_valid is not None else self.waiting_since
        if monotonic - reference >= self.stale_timeout:
            changed = self.state != ProbeStatus.STALE
            self.state = ProbeStatus.STALE
            self.reason = "No fresh valid probe data"
            self.health = (HealthFlag.UNKNOWN,) * 4
            self.doses.clear()
            return changed
        return False

    def status(self, monotonic: float) -> Status:
        age = None if self.last_valid is None else max(0.0, monotonic - self.last_valid)
        return Status(self.state, self.alarm_state, self.health, self.reason,
                      age, self.sequence, self.serial_number)
