"""Estimate the position of covers that do not report one.

Positions use the Home Assistant convention: 0 is closed, 100 is open.
This module has no dependency on Home Assistant, so it can be tested on its own.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .const import MAX_TRAVEL_TIME

OPENING = 1
CLOSING = -1

# What the storage has for each cover, with the highest value that makes sense
STORED_VALUES = {
    "opening": MAX_TRAVEL_TIME,
    "closing": MAX_TRAVEL_TIME,
    "position": 100,
    "saved_position_1": 100,
    "saved_position_2": 100,
    "motor_position_1": 100,
    "motor_position_2": 100,
}


def clean_storage(raw: Any) -> dict[str, dict[str, float | None]]:
    """Return only what is valid in a storage that may be damaged.

    Values that an older version did not know are simply missing.
    """
    if not isinstance(raw, Mapping):
        return {}
    return {
        key: _clean_entry(entry)
        for key, entry in raw.items()
        if isinstance(entry, Mapping)
    }


def _clean_entry(entry: Mapping[str, Any]) -> dict[str, float | None]:
    cleaned: dict[str, float | None] = {}
    for name, highest in STORED_VALUES.items():
        if name not in entry:
            continue
        value = entry[name]
        # True is a number for Python
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if value is None or (is_number and 0 <= value <= highest):
            cleaned[name] = value
        elif name == "position":
            # Without it, the cover would be taken to be at its reported end
            cleaned[name] = None
    return cleaned


@dataclass(frozen=True, slots=True, kw_only=True)
class TravelTimes:
    """Seconds a cover needs for the full way. 0 means not configured."""

    opening: float = 0
    closing: float = 0

    @property
    def configured(self) -> bool:
        """Return True if both directions are known."""
        return self.opening > 0 and self.closing > 0


class TravelEstimator:
    """Track a cover by the time it has been moving."""

    def __init__(self, position: float | None = None) -> None:
        """Start at a known position, or None if it is unknown."""
        self._position = position
        self._times = TravelTimes()
        self._direction = 0
        self._started = 0.0
        self._target: float | None = None

    @property
    def direction(self) -> int:
        """Return OPENING, CLOSING, or 0 while the cover stands still."""
        return self._direction

    def set_position(self, position: float | None) -> None:
        """Set a position that is known from elsewhere."""
        self._position = position
        self._direction = 0

    def start(
        self,
        direction: int,
        times: TravelTimes,
        now: float,
        target: float | None = None,
    ) -> float:
        """Start moving and return the seconds until the target is reached.

        Without a target, or with an unknown start, the cover runs to its end.
        """
        self.stop(now)
        self._times = times
        self._direction = direction
        self._started = now
        end = 100.0 if direction == OPENING else 0.0
        self._target = end if target is None or self._position is None else target
        return self.remaining(now)

    def stop(self, now: float, tolerance: float = 0) -> None:
        """Stop where the cover is now.

        If the target would have been reached within the tolerance in seconds, the
        cover is taken to have arrived.
        """
        if self._direction and self.remaining(now) <= tolerance:
            self._position = self._target
        else:
            self._position = self.position(now)
        self._direction = 0

    def stop_by_command(self, now: float, tolerance: float) -> None:
        """Stop a cover that does not know its target, and runs until it is told.

        If the command comes later than the tolerance in seconds, the cover has moved
        on past its target in the meantime. If it comes earlier than that, the cover
        has not reached it yet.
        """
        is_late = self._direction and now - self._arrival > tolerance
        # From an unknown start, the target is always the end
        if is_late and self._position is not None:
            self.set_position(self._travelled(now))
        else:
            self.stop(now, tolerance)

    def position(self, now: float) -> float | None:
        """Return the position, or None as long as it is unknown."""
        if not self._direction:
            return self._position
        if self.remaining(now) <= 0:
            return self._target
        return self._travelled(now)

    def remaining(self, now: float) -> float:
        """Return the seconds until the current movement ends."""
        if not self._direction:
            return 0.0
        return max(0.0, self._arrival - now)

    def _travelled(self, now: float) -> float | None:
        """Return the position after the time since the start, whatever the target."""
        if self._position is None:
            return None
        moved = (now - self._started) / self._full_time * 100
        return min(100.0, max(0.0, self._position + self._direction * moved))

    @property
    def _arrival(self) -> float:
        """Return the time at which the current movement reaches its target."""
        if self._position is None or self._target is None:
            duration = self._full_time
        else:
            duration = abs(self._target - self._position) / 100 * self._full_time
        return self._started + duration

    @property
    def _full_time(self) -> float:
        if self._direction == OPENING:
            return self._times.opening
        return self._times.closing
