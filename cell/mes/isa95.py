"""ISA-95-style objects and the work order state machine (pure logic).

Names follow ISA-95 Part 2 loosely:
  ProductDefinition  - what to make + the recipe (parameters for the cell)
  WorkOrder          - an operations request for N units of a product
  ProductionResponse - what the cell reported back (good / scrap / times)

Work order states:
  CREATED -> RELEASED (recipe accepted by the PLC) -> RUNNING -> COMPLETED
  CREATED/RELEASED/RUNNING -> ABORTED
"""

from __future__ import annotations

from dataclasses import dataclass

from cell import iomap

TRANSITIONS = {
    "CREATED": {"RELEASED", "ABORTED"},
    "RELEASED": {"RUNNING", "ABORTED"},
    "RUNNING": {"COMPLETED", "ABORTED"},
    "COMPLETED": set(),
    "ABORTED": set(),
}


class TransitionError(ValueError):
    pass


def check_transition(current: str, new: str) -> None:
    if new not in TRANSITIONS.get(current, set()):
        raise TransitionError(f"work order cannot go from {current} to {new}")


@dataclass
class Recipe:
    recipe_id: int
    speed_mm_s: int
    pick_timeout_ds: int  # robot pick/place timeout, 0.1 s
    reject_bad: int  # 1 = parts failing inspection go to the reject bin

    def validate(self) -> None:
        lo, hi = iomap.RECIPE_LIMITS["speed"]
        if not lo <= self.speed_mm_s <= hi:
            raise ValueError(f"speed {self.speed_mm_s} outside {lo}..{hi} mm/s")
        lo, hi = iomap.RECIPE_LIMITS["pick_timeout"]
        if not lo <= self.pick_timeout_ds <= hi:
            raise ValueError(f"pick timeout {self.pick_timeout_ds} outside {lo}..{hi} x 0.1 s")
        if self.reject_bad not in (0, 1):
            raise ValueError("reject_bad must be 0 or 1")

    def words(self, qty: int, work_order: int) -> list[int]:
        """Recipe block %MW30..%MW35 as written to the PLC."""
        return [self.recipe_id, self.speed_mm_s, qty, self.pick_timeout_ds, self.reject_bad, work_order]
