import math

import pytest

from stackchan_sim.m5stack_animation import TICK_S, Fade, NeonLights, Spring
from stackchan_sim.m5stack_motion import spring_for_speed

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


def _device_path(
    options: tuple[float, float], start: float, goal: float, times: list[float]
) -> list[float]:
    """From rest, as ``Spring::calc_position`` of the device's UI toolkit computes it."""
    stiffness, damping = options
    delta = goal - start
    free = math.sqrt(stiffness)
    ratio = damping / (2 * free)
    path = []
    for t in times:
        envelope = math.exp(-ratio * free * t)
        if ratio < 1:
            freq = free * math.sqrt(1 - ratio**2)
            wave = ratio * free * delta / freq * math.sin(freq * t) + delta * math.cos(freq * t)
        elif ratio == 1:
            wave = delta + free * delta * t
        else:
            # It divides by the frequency twice, unlike the solution of the equation.
            freq = free * math.sqrt(ratio**2 - 1)
            first, second = ratio * free * delta / freq, freq * delta
            wave = (first * math.sinh(freq * t) + second * math.cosh(freq * t)) / freq
        path.append(goal - envelope * wave)
    return path


@pytest.mark.parametrize(
    "options", [(30.0, 6.0), SPRING, (169.0, 26.0), (100.0, 40.0), (170.0, 27.0), (4.0, 5.0)]
)
def test_a_spring_moves_as_the_device_computes_it(options) -> None:
    value = _moving(100, options)
    path = [_run(value, 1) for _ in range(20)]
    times = [TICK_S * i for i in range(1, 21)]
    assert path == pytest.approx(_device_path(options, 0, 100, times))


def test_it_tells_critical_damping_as_precisely_as_the_device() -> None:
    values = [_moving(100, (10.0, damping)) for damping in (2 * math.sqrt(10), 6.3245554)]
    assert _run(values[0], 5) == pytest.approx(_run(values[1], 5), abs=1e-4)


@pytest.mark.parametrize("options", [(30.0, 6.0), (169.0, 26.0), (100.0, 40.0)])
def test_the_speed_of_a_spring_is_that_of_its_path(options) -> None:
    value = _moving(100, options)
    _run(value, 5)
    value.advance(1e-5)
    before = value.value
    value.advance(1e-5)
    speed = value._velocity
    value.advance(1e-5)
    assert speed == pytest.approx((value.value - before) / 2e-5, rel=1e-4)


@pytest.mark.parametrize("speed", range(0, 1001, 50))
def test_a_speed_gives_a_critically_damped_spring(speed) -> None:
    options = spring_for_speed(speed)
    value = _moving(100, options)
    rate = math.sqrt(options[0])
    t = TICK_S * 5
    assert _run(value, 5) == pytest.approx(100 - 100 * math.exp(-rate * t) * (1 + rate * t))


def test_without_stiffness_it_stays() -> None:
    assert _run(_moving(100, (0.0, 26.0)), 5) == 0


def test_a_strongly_damped_spring_does_not_overflow() -> None:
    value = _moving(100, (1.0, 10_000.0))
    assert 0 <= _run(value, 2000) <= 100


def test_a_fade_takes_its_time_evenly() -> None:
    value = Fade(10)
    value.move(110, now=0.0)
    assert [round(_run(value, 5)) for _ in range(4)] == [43, 77, 110, 110]
    assert value.done and value.value == 110


def test_at_rest_nothing_changes_and_the_clock_never_goes_back() -> None:
    value = Fade(5)
    assert (_run(value, 3), value.done) == (5, True)
    value.move(105, now=10.0)
    _run(value, 5)
    value.move(205, now=9.0)  # the clock was set back
    assert value.value == pytest.approx(5 + 100 / 3)


def test_a_teleport_at_rest_begins_a_way_of_no_length() -> None:
    value = Fade(5)
    value.move(105, now=0.0)
    _run(value, 20)
    value.teleport(50, now=1.0)
    assert (value.value, value.end, value.done) == (50, 50, False)
    assert (_run(value, 14), value.done) == (50, False)
    assert (_run(value, 2), value.done) == (50, True)
    # On its way it keeps the time that has passed.
    value.move(150, now=2.0)
    _run(value, 10)
    value.teleport(70, now=2.0)
    _run(value, 6)
    assert value.done
    value.move(150, now=2.0)
    value.teleport(70, now=2.2)
    _run(value, 6)
    assert value.done


def test_a_color_that_is_reached_is_shown_once_more() -> None:
    lights = NeonLights(2)
    lights.move_side(0, (9, 0, 0), now=0.0)
    lights.update(0.295, TICK_S)
    assert lights.colors[0] == (9, 0, 0)
    for color in ((9, 0, 0), (1, 1, 1)):
        lights.set(0, (1, 1, 1))
        lights.update(lights._next_update, TICK_S)
        assert lights.colors[0] == color


def test_a_teleport_keeps_the_speed_with_which_the_last_goal_began() -> None:
    value = _moving(100)
    _run(value, 5)
    value.move(300, now=1.0)
    began = value._velocity
    _run(value, 3)
    value.teleport(0, now=1.0)
    value.advance(0.0)
    assert value._start_velocity == began and began > 100


def test_a_spring_rests_only_when_it_is_both_near_and_slow() -> None:
    value = _moving(100, (30.0, 1.0))  # swings through its goal
    passes = 0
    while not value.done:
        value.advance(0.002)
        near, slow = abs(value.value - 100) <= 0.1, abs(value._velocity) <= 0.1
        assert value.done == (near and slow)
        passes += near != slow
    assert passes > 3
    assert abs(value.value - 100) <= 0.1 and abs(value._velocity) <= 0.1


def test_a_side_can_change_at_its_own_pace() -> None:
    lights = NeonLights(4, now=5.0)
    lights.update(4.9, TICK_S)
    lights.set_duration(0, 1.0, now=5.0)
    lights.move_side(0, (99, 0, 0), now=5.0)
    lights.move_side(1, (0, 100, 0), now=5.0)
    lights.update(5.49, TICK_S)
    left, right = lights.colors[0], lights.colors[3]
    assert left == (49, 0, 0) and right == (0, 100, 0)
    # Colours are cut to whole numbers.
    lights.update(5.51, TICK_S)
    assert lights.colors[0] == (51, 0, 0)
    # A change under way ends where it is.
    lights.set_duration(0, 0.5, now=5.51)
    lights.update(9.0, TICK_S)
    assert lights.colors[0] == (51, 0, 0)
