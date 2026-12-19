"""Exception (deadband) filter for historian logging.

A new value is stored when
  * it is the first value of the tag, or
  * its quality differs from the last stored value, or
  * |value - last stored value| > deadband   (deadband 0: any change), or
  * max_interval has passed since the last stored value (a "keep-alive"
    row, so a flat signal still shows up in range queries).

This is the classic process-historian exception test; it is not swinging-door
compression (no slope reasoning). The logger re-offers the current value once
a second so the max_interval rule can fire for tags that never change.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DeadbandFilter:
    deadband: float = 0.0
    max_interval: float = 60.0
    last_value: float | None = None
    last_quality: int | None = None
    last_ts: float | None = None
    received: int = 0
    stored: int = 0

    def offer(self, ts: float, value: float, quality: int = 0) -> bool:
        self.received += 1
        store = (
            self.last_value is None
            or quality != self.last_quality
            or (self.deadband == 0.0 and value != self.last_value)
            or (self.deadband > 0.0 and abs(value - self.last_value) > self.deadband)
            or (self.last_ts is not None and ts - self.last_ts >= self.max_interval)
        )
        if store:
            self.last_value, self.last_quality, self.last_ts = value, quality, ts
            self.stored += 1
        return store

    @property
    def reduction(self) -> float:
        """Fraction of received values that were not stored."""
        return 0.0 if self.received == 0 else 1.0 - self.stored / self.received
