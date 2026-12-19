import pytest

from cell.historian.deadband import DeadbandFilter
from cell.historian.logger import load_tags
from cell.mes import isa95, oee
from cell.opcua.server import tag_paths


def test_deadband_absolute_and_max_interval():
    f = DeadbandFilter(deadband=10, max_interval=5)
    stored = [f.offer(t, v) for t, v in [(0, 100), (1, 105), (2, 111), (3, 112), (8, 112), (9, 112)]]
    assert stored == [True, False, True, False, True, False]
    assert f.received == 6 and f.stored == 3 and f.reduction == 0.5


def test_deadband_zero_stores_every_change_and_quality_change():
    f = DeadbandFilter(0, 60)
    assert [f.offer(t, v) for t, v in [(0, 1), (1, 1), (2, 2), (3, 2)]] == [True, False, True, False]
    assert f.offer(4, 2, quality=1) is True


def test_historian_tags_exist_on_opcua_server():
    assert set(load_tags()) <= set(tag_paths())


def test_state_durations_and_oee():
    tr = [(0, "IDLE"), (10, "RUNNING"), (70, "FAULTED"), (80, "IDLE"), (85, "RUNNING"), (110, "COMPLETE")]
    d = oee.state_durations(tr, 10, 110)
    assert d == {"RUNNING": 85, "FAULTED": 10, "IDLE": 5}
    r = oee.compute(tr, 10, 110, good=18, scrap=2, ideal_cycle_s=4.0)
    assert r.availability == pytest.approx(0.85)
    assert r.performance == pytest.approx(80 / 85)
    assert r.quality == pytest.approx(0.9)
    assert r.oee == pytest.approx(0.85 * 80 / 85 * 0.9)


def test_oee_state_before_window_is_carried_in():
    assert oee.state_durations([(0, "RUNNING"), (50, "IDLE")], 20, 60) == {"RUNNING": 30, "IDLE": 10}


def test_work_order_transitions():
    isa95.check_transition("CREATED", "RELEASED")
    isa95.check_transition("RUNNING", "COMPLETED")
    for a, b in [("CREATED", "RUNNING"), ("COMPLETED", "RUNNING"), ("ABORTED", "RELEASED")]:
        with pytest.raises(isa95.TransitionError):
            isa95.check_transition(a, b)


def test_recipe_validation_and_words():
    r = isa95.Recipe(101, 500, 300, 1)
    r.validate()
    assert r.words(120, 7) == [101, 500, 120, 300, 1, 7]
    for bad in (isa95.Recipe(1, 50, 300, 1), isa95.Recipe(1, 500, 10, 1), isa95.Recipe(1, 500, 300, 2)):
        with pytest.raises(ValueError):
            bad.validate()
