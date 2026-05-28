"""Check that derived parameters match the report's stated values."""

import math

from stackchan_sim import params


def test_servo_si_conversions():
    # Report section 3.2 catalog -> SI conversions.
    scs = params.SERVOS["SCS0009"]
    assert math.isclose(scs.stall_torque_Nm, 0.225, abs_tol=0.001)
    assert math.isclose(scs.no_load_speed_rad_s, 10.47, abs_tol=0.01)

    sg90 = params.SERVOS["SG90"]
    assert math.isclose(sg90.stall_torque_Nm, 0.176, abs_tol=0.001)

    rs = params.SERVOS["RS304MD"]
    assert math.isclose(rs.stall_torque_Nm, 0.490, abs_tol=0.001)
    assert math.isclose(rs.no_load_speed_rad_s, 6.54, abs_tol=0.01)

    xl = params.SERVOS["XL330-M288-T"]
    assert math.isclose(xl.stall_torque_Nm, 0.52, abs_tol=0.001)
    assert math.isclose(xl.no_load_speed_rad_s, 10.79, abs_tol=0.01)


def test_tilt_limits_match_report():
    # 5deg..85deg -> 0.0873..1.4835 rad.
    assert math.isclose(params.LIMITS.tilt_min, 0.0873, abs_tol=1e-4)
    assert math.isclose(params.LIMITS.tilt_max, 1.4835, abs_tol=1e-4)


def test_pan_is_300deg_travel():
    span = params.LIMITS.pan_max - params.LIMITS.pan_min
    assert math.isclose(math.degrees(span), 300.0, abs_tol=0.1)


def test_mass_profiles_match_official_totals():
    assert math.isclose(params.MASS_PROFILES["report"].total, 0.1872, abs_tol=1e-4)
    assert math.isclose(params.MASS_PROFILES["rt"].total, 0.145, abs_tol=1e-4)


def test_robot_is_top_heavy():
    # The report's headline: the head dominates the mass distribution.
    assert params.MASS_PROFILES["report"].head_fraction > 0.35
