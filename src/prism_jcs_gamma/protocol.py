"""RMS30-102ASx ASCII framing and CRC, independent of the message bus."""

from dataclasses import dataclass
from enum import IntEnum
import math
import re


class HealthFlag(IntEnum):
    UNKNOWN = 0
    OK = 1
    FAULT = 2


# Order is the four health bits in the manufacturer's ASCII frame.
HEALTH_TOPICS = {
    "overload": "OverloadOK",
    "lifetime_counts": "LifetimeCountsOK",
    "ht_fault": "HTOK",
    "no_counts": "CountsOK",
}
HEALTH_NAMES = tuple(HEALTH_TOPICS)
MAX_FRAME_BYTES = 128
_FRAME = re.compile(rb"\$06,([0-9]{4}),([01]{4}),([0-9]+(?:\.[0-9]+)?)\*([0-9a-fA-F]{4})")


@dataclass(frozen=True)
class ProbeFrame:
    serial_number: str
    health: tuple[HealthFlag, ...]
    dose_usvh: float
    raw: bytes


def crc_ccitt(data: str | bytes) -> int:
    """CRC-CCITT, polynomial 0x1021, initial value 0x1D0F.

    Includes the opening '$' and closing '*', excludes checksum and terminator.
    The manufacturer's example ends in 96CE; '123456789' yields E5CC.
    """
    if isinstance(data, str):
        data = data.encode("ascii")
    crc = 0x1D0F
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def parse_frame(raw: bytes | str, verify_crc: bool = True) -> ProbeFrame:
    """Validate a complete frame; malformed or non-finite data raises ValueError."""
    if isinstance(raw, str):
        try:
            raw = raw.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("Probe frame must contain ASCII bytes") from exc
    if not isinstance(raw, bytes):
        raise ValueError("Probe frame must be bytes or ASCII text")
    raw = raw.strip(b"\r\n")
    if len(raw) > MAX_FRAME_BYTES:
        raise ValueError("Probe frame exceeds maximum length")
    match = _FRAME.fullmatch(raw)
    if match is None:
        raise ValueError("Malformed probe frame: expected $06,SSSS,HHHH,dose*CCCC")
    serial, health, dose_text, checksum = match.groups()
    if verify_crc and crc_ccitt(raw[:raw.rfind(b"*") + 1]) != int(checksum, 16):
        raise ValueError("Probe CRC mismatch")
    dose = float(dose_text)
    if not math.isfinite(dose) or dose < 0:
        raise ValueError("Probe dose must be finite and non-negative")
    return ProbeFrame(
        serial.decode("ascii"),
        tuple(HealthFlag.OK if digit == ord("1") else HealthFlag.FAULT for digit in health),
        dose,
        raw,
    )


class FrameBuffer:
    """Bounded CR/LF stream decoder, including CR-only probes and TCP splits.

    An oversized frame produces an empty invalid frame at its terminator so the
    caller reports bad input, without retaining unbounded bytes. CRLF is treated
    as one terminator and blank separator lines are ignored.
    """

    def __init__(self, max_bytes: int = MAX_FRAME_BYTES):
        self.max_bytes = max_bytes
        self.buffer = bytearray()
        self.discarding = False
        self.discarded_frames = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        frames = []
        for byte in chunk:
            if byte in (10, 13):
                if self.discarding:
                    frames.append(b"")
                    self.discarded_frames += 1
                elif self.buffer:
                    frames.append(bytes(self.buffer))
                self.buffer.clear()
                self.discarding = False
            elif not self.discarding:
                self.buffer.append(byte)
                if len(self.buffer) > self.max_bytes:
                    self.buffer.clear()
                    self.discarding = True
        return frames
