"""OEE (overall equipment effectiveness) from cell state intervals and counts.

    planned time  = order window (start command -> order complete)
    run time      = time the PLC reported RUNNING or STOPPING in that window
    availability  = run time / planned time
    performance   = ideal cycle time x total count / run time
    quality       = good / total
    OEE           = availability x performance x quality

The ideal cycle time comes from the product definition (a stated design
value, not measured). Performance is reported uncapped so a too-generous
ideal cycle time is visible as performance > 1.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

RUN_STATES = {"RUNNING", "STOPPING"}


@dataclass
class Oee:
    planned_s: float
    run_s: float
    down_s: float
    total: int
    good: int
    scrap: int
    ideal_cycle_s: float
    availability: float
    performance: float
    quality: float
    oee: float

    def as_dict(self) -> dict:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def state_durations(transitions: list[tuple[float, str]], t0: float, t1: float) -> dict[str, float]:
    """Time per state in [t0, t1] from (timestamp, new state) transitions.
    The state before the first transition inside the window is taken from the
    last transition at or before t0 (or the first one, if none)."""
    if t1 <= t0:
        return {}
    ts = sorted(transitions)
    if not ts:
        return {}
    before = [s for t, s in ts if t <= t0]
    state = before[-1] if before else ts[0][1]
    cur = t0
    out: dict[str, float] = {}
    for t, s in ts:
        if t <= t0:
            continue
        if t >= t1:
            break
        out[state] = out.get(state, 0.0) + (t - cur)
        state, cur = s, t
    out[state] = out.get(state, 0.0) + (t1 - cur)
    return out


def compute(transitions: list[tuple[float, str]], t0: float, t1: float, good: int, scrap: int,
            ideal_cycle_s: float) -> Oee:
    dur = state_durations(transitions, t0, t1)
    planned = max(t1 - t0, 0.0)
    run = sum(v for k, v in dur.items() if k in RUN_STATES)
    total = good + scrap
    a = run / planned if planned > 0 else 0.0
    p = ideal_cycle_s * total / run if run > 0 else 0.0
    q = good / total if total > 0 else 0.0
    return Oee(planned, run, planned - run, total, good, scrap, ideal_cycle_s, a, p, q, a * p * q)
