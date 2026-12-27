"""Test the calculation of positions."""

from __future__ import annotations

import pytest

from custom_components.selve_home_server.cover import STOP_TOLERANCE
from custom_components.selve_home_server.travel import (
    CLOSING,
    OPENING,
    TravelEstimator,
    TravelTimes,
    clean_storage,
)

TIMES = TravelTimes(opening=20, closing=10)


@pytest.mark.parametrize(
    ("start", "direction", "target", "late", "position"),
    [
        # On time, or so little too late that it does not matter
        (0, OPENING, 50, 0, 50),
        (0, OPENING, 50, 0.05, 50),
        (100, CLOSING, 50, 0.05, 50),
        # The motor went on during the delay
        (0, OPENING, 50, 2, 60),
        (100, CLOSING, 50, 2, 30),
        # It cannot go further than to its end
        (0, OPENING, 90, 60, 100),
        (100, CLOSING, 10, 60, 0),
        # A full run ends at the end
        (0, OPENING, None, 60, 100),
        (100, CLOSING, None, 60, 0),
        # From an unknown start, only the end is known
        (None, OPENING, None, 60, 100),
    ],
)
def test_stop_by_command(
    start: float | None,
    direction: int,
    target: float | None,
    late: float,
    position: float,
) -> None:
    """The time of the command decides where the motor is."""
    estimator = TravelEstimator(start)
    duration = estimator.start(direction, TIMES, 1000, target)
    now = 1000 + duration + late
    estimator.stop_by_command(now, 0.1)
    assert estimator.direction == 0
    assert estimator.position(now + 100) == pytest.approx(position)


@pytest.mark.parametrize(
    ("late", "opened", "closed"),
    [
        # Before the arrival
        (-2, 40, 70),
        # At the arrival
        (0, 50, 50),
        # Inside and outside the tolerance
        (-STOP_TOLERANCE / 2, 50, 50),
        (-STOP_TOLERANCE * 2, 49, 52),
        (STOP_TOLERANCE / 2, 50, 50),
        (STOP_TOLERANCE * 2, 51, 48),
        # Long after the arrival
        (2, 60, 30),
    ],
)
def test_stop_around_the_arrival(late: float, opened: float, closed: float) -> None:
    """Only a stop within the tolerance of the integration counts as on time."""
    for start, direction, position in ((0, OPENING, opened), (100, CLOSING, closed)):
        estimator = TravelEstimator(start)
        now = 1000 + estimator.start(direction, TIMES, 1000, 50) + late
        estimator.stop_by_command(now, STOP_TOLERANCE)
        assert estimator.position(now) == pytest.approx(position)


@pytest.mark.parametrize("target", [None, 50])
@pytest.mark.parametrize(
    ("late", "position"),
    [
        (-2, None),
        (-STOP_TOLERANCE * 2, None),
        (-STOP_TOLERANCE / 2, 100),
        (0, 100),
        (STOP_TOLERANCE / 2, 100),
        (STOP_TOLERANCE * 2, 100),
    ],
)
def test_stop_after_an_unknown_start(
    target: float | None, late: float, position: float | None
) -> None:
    """The position stays unknown, unless the cover has reached its end."""
    estimator = TravelEstimator()
    duration = estimator.start(OPENING, TIMES, 1000, target)
    assert duration == TIMES.opening
    estimator.stop_by_command(1000 + duration + late, STOP_TOLERANCE)
    assert estimator.position(2000) == position


def test_stop_by_command_before_the_target() -> None:
    """A stop on the way keeps the position."""
    estimator = TravelEstimator(0)
    estimator.start(OPENING, TIMES, 1000, 50)
    estimator.stop_by_command(1005, 0.1)
    assert estimator.position(1005) == pytest.approx(25)


def test_stop_by_command_while_standing_still() -> None:
    """The position of a cover that does not move stays."""
    estimator = TravelEstimator(40)
    estimator.stop_by_command(1000, 0.1)
    assert estimator.position(1000) == 40


@pytest.mark.parametrize("late", [-2, 0, 5])
def test_other_stops_end_at_the_target(late: float) -> None:
    """A motor that finds its target by itself is there, even if it is noticed late."""
    estimator = TravelEstimator(0)
    duration = estimator.start(OPENING, TIMES, 1000, 50)
    estimator.stop(1000 + duration + late, tolerance=3)
    assert estimator.position(2000) == 50


@pytest.mark.parametrize("raw", [None, [], "text", 5])
def test_storage_that_is_no_mapping(raw: object) -> None:
    """There is nothing to use."""
    assert clean_storage(raw) == {}


def test_storage_with_invalid_values() -> None:
    """Every valid value stays, whatever is next to it."""
    raw = {
        "a": {"opening": 20, "closing": 18.5, "position": 0, "saved_position_1": 0},
        "b": {"opening": True, "closing": 301, "position": 101, "future": 1},
        "c": {"saved_position_1": -1, "motor_position_2": float("nan"), "opening": 0},
        "d": {"position": None, "motor_position_1": 100},
        "e": [],
    }
    assert clean_storage(raw) == {
        "a": raw["a"],
        "b": {"position": None},
        "c": {"opening": 0},
        "d": raw["d"],
    }
