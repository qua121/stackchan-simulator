import pytest

from stackchan_sim.m5stack_animation import TICK_S, Fade, NeonLights, Spring

SPRING = (170.0, 26.0)


def _run(value: Spring | Fade, updates: int) -> float:
    for _ in range(updates):
        value.advance(TICK_S)
    return value.value


def _moving(goal: float, options: tuple[float, float] = SPRING) -> Spring:
    value = Spring(0, options)
    value.move(goal, now=1.0)
    return value


def test_a_new_goal_counts_the_time_twice() -> None:
    value = _moving(100)
    _run(value, 5)
    value.move(200, now=1.1)
    assert value.value == pytest.approx(_run(_moving(100), 10))


def test_the_same_goal_changes_nothing() -> None:
    value = _moving(100)
    _run(value, 5)
    value.options = (10.0, 6.0)
    value.move(100, now=1.1)
    assert _run(value, 5) == pytest.approx(_run(_moving(100), 10))


def test_a_spring_comes_to_rest_at_its_goal() -> None:
    value = _moving(100)
    assert _run(value, 200) == pytest.approx(100, abs=0.1)
    assert value.done


def test_teleport_goes_on_from_the_given_value() -> None:
    value = _moving(100)
    _run(value, 5)
    value.teleport(50, now=1.1)
    value.move(0, now=1.1)
    assert value.value == 50
    assert _run(value, 200) == pytest.approx(0, abs=0.1)


def test_colors_fade_and_keep_single_leds_until_the_next_change() -> None:
    lights = NeonLights(4)
    lights.move((100, 0, 0), (0, 0, 0), now=0.0)
    lights.update(0.13, TICK_S)
    assert 0 < lights.colors[0][0] < 100
    # The unchanged red goes on; it does not begin again.
    lights.move((100, 50, 0), (0, 0, 0), now=0.14)
    lights.update(0.33, TICK_S)
    assert lights.colors[0][0] == 100
    lights.update(1.0, TICK_S)
    assert lights.colors == [(100, 50, 0)] * 2 + [(0, 0, 0)] * 2
    lights.set(0, (1, 2, 3))
    lights.update(2.0, TICK_S)
    assert lights.colors[:2] == [(1, 2, 3), (100, 50, 0)]
