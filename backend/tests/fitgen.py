"""Minimal FIT *encoder* for tests (fitdecode only decodes).

Writes file_id, record, lap, and session messages with correct header and file CRCs.
Field numbers/scales follow the FIT profile (checked against fitdecode.profile).
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from fitdecode.utils import compute_crc

FIT_EPOCH = datetime(1989, 12, 31, tzinfo=UTC)

ENUM, UINT8, UINT16, UINT32 = 0x00, 0x02, 0x84, 0x86
_FORMATS = {ENUM: "B", UINT8: "B", UINT16: "H", UINT32: "I"}
SPORTS = {"generic": 0, "running": 1, "cycling": 2, "swimming": 5, "training": 10}


def _ts(value: datetime) -> int:
    return int((value - FIT_EPOCH).total_seconds())


@dataclass
class Record:
    time: datetime
    heart_rate: int | None = None
    distance_m: float | None = None


class _Writer:
    def __init__(self) -> None:
        self.body = bytearray()
        self.defined: dict[int, tuple[int, ...]] = {}

    def message(self, local: int, global_num: int, fields: Sequence[tuple[int, int, int]]) -> None:
        """fields: (field number, base type, raw value)."""
        signature = tuple(num for num, _bt, _v in fields)
        if self.defined.get(local) != (global_num, *signature):
            self.body += struct.pack("<BBBHB", 0x40 | local, 0, 0, global_num, len(fields))
            for num, base_type, _value in fields:
                size = struct.calcsize(_FORMATS[base_type])
                self.body += struct.pack("<BBB", num, size, base_type)
            self.defined[local] = (global_num, *signature)
        self.body += struct.pack("<B", local)
        for _num, base_type, value in fields:
            self.body += struct.pack("<" + _FORMATS[base_type], value)

    def finish(self) -> bytes:
        header = struct.pack("<BBHI4s", 14, 0x20, 2132, len(self.body), b".FIT")
        header += struct.pack("<H", compute_crc(header))
        data = header + bytes(self.body)
        return data + struct.pack("<H", compute_crc(data))


def build_fit(
    start: datetime,
    *,
    sport: str = "running",
    duration_s: int = 1800,
    distance_m: float = 5000.0,
    heart_rates: Sequence[int] = (120, 140, 150, 160, 170),
    laps: int = 2,
    ascent_m: int = 42,
    training_effect: float = 3.2,
    include_session: bool = True,
) -> bytes:
    """A small activity: evenly spaced HR records, `laps` equal laps, one session."""
    w = _Writer()
    w.message(0, 0, [(0, ENUM, 4), (1, UINT16, 1), (4, UINT32, _ts(start))])
    step = duration_s / max(len(heart_rates) - 1, 1)
    for i, hr in enumerate(heart_rates):
        t = _ts(start) + round(i * step)
        dist = round(distance_m * i / max(len(heart_rates) - 1, 1) * 100)
        w.message(1, 20, [(253, UINT32, t), (3, UINT8, hr), (5, UINT32, dist)])
    lap_len = duration_s // laps
    for i in range(laps):
        lap_start = _ts(start) + i * lap_len
        w.message(
            2,
            19,
            [
                (253, UINT32, lap_start + lap_len),
                (2, UINT32, lap_start),
                (7, UINT32, lap_len * 1000),
                (8, UINT32, lap_len * 1000),
                (9, UINT32, round(distance_m / laps * 100)),
                (15, UINT8, 140 + i),
                (16, UINT8, 170),
            ],
        )
    if include_session:
        w.message(
            3,
            18,
            [
                (253, UINT32, _ts(start) + duration_s),
                (2, UINT32, _ts(start)),
                (5, ENUM, SPORTS[sport]),
                (7, UINT32, duration_s * 1000),
                (8, UINT32, duration_s * 1000),
                (9, UINT32, round(distance_m * 100)),
                (14, UINT16, round(distance_m / duration_s * 1000)),
                (16, UINT8, round(sum(heart_rates) / len(heart_rates))),
                (17, UINT8, max(heart_rates)),
                (22, UINT16, ascent_m),
                (24, UINT8, round(training_effect * 10)),
            ],
        )
    return w.finish()
