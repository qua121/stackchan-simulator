"""Physical parameters for the Stack-chan dynamics simulator.

Single source of truth, anchored on
``reference/stackchan_physics_param_identification_report.md`` (the report).

Two kinds of data are kept deliberately separate, mirroring the report:

* **Facts** taken from primary sources (servo catalog specs, official total
  mass, joint range of motion).
* **Estimates** required to build a runnable model (per-link mass split, link
  geometry). Estimates reuse the ``Ar-Ray-code/rostack-chan`` CAD model, which
  the report (section 4.2) recommends as the reusable skeleton.

Units are SI throughout: kg, m, N*m, rad, rad/s.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# --------------------------------------------------------------------------- #
# Actuators (report section 3.2)
# --------------------------------------------------------------------------- #
# Conversion logic from the report:
#   torque:  1 kgf*cm = 0.0980665 N*m   (g = 9.80665 m/s^2)
#   speed:   from "sec/60deg" T  ->  omega = pi / (3*T)   [rad/s]
#            from rpm           ->  omega = rpm * 2*pi/60  [rad/s]
KGFCM_TO_NM = 0.0980665


@dataclass(frozen=True)
class ServoSpec:
    """Catalog specifications for a servo, converted to SI (report 3.2)."""

    name: str
    stall_torque_Nm: float
    no_load_speed_rad_s: float
    mass_kg: float
    note: str = ""


# Values reproduced from the report's per-servo analysis.
SERVOS: dict[str, ServoSpec] = {
    # Current official BOM-recommended serial servo. Default.
    "SCS0009": ServoSpec(
        name="Feetech SCS0009",
        stall_torque_Nm=2.3 * KGFCM_TO_NM,          # ~0.225 N*m
        no_load_speed_rad_s=math.pi / (3 * 0.1),    # ~10.47 rad/s @ 0.1s/60deg
        mass_kg=0.0132,
        note="Rated (continuous) torque only ~0.073 N*m; use that as the "
        "thermal safety threshold for sustained operation.",
    ),
    # Cheap legacy PWM servo; prone to oscillation at high gains (report).
    "SG90": ServoSpec(
        name="TowerPro SG90",
        stall_torque_Nm=1.8 * KGFCM_TO_NM,          # ~0.176 N*m
        no_load_speed_rad_s=math.pi / (3 * 0.10),   # ~10.47 rad/s
        mass_kg=0.009,
        note="Low torque limit; high PD gains hit the effort limit and oscillate.",
    ),
    "RS304MD": ServoSpec(
        name="Futaba RS304MD",
        stall_torque_Nm=5.0 * KGFCM_TO_NM,          # ~0.490 N*m
        no_load_speed_rad_s=math.pi / (3 * 0.16),   # ~6.54 rad/s
        mass_kg=0.021,
        note="High torque, slow; physically larger - enlarge collision geometry.",
    ),
    "XL330-M288-T": ServoSpec(
        name="ROBOTIS XL330-M288-T",
        stall_torque_Nm=0.52,                       # catalog value (already N*m)
        no_load_speed_rad_s=103 * 2 * math.pi / 60, # ~10.79 rad/s @ 103 rpm
        mass_kg=0.018,
        note="Used on the RT (アールティ) version; best for RL/robust control.",
    ),
}

DEFAULT_SERVO = "SCS0009"


# --------------------------------------------------------------------------- #
# Joint range of motion (report section 2)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class JointLimits:
    pan_min: float
    pan_max: float
    tilt_min: float
    tilt_max: float


# Pan: report states "no angle restriction" -> continuous. With the SCS0009
# (300deg mechanical travel) it becomes a revolute joint of +/-150deg.
# Tilt: report's recommended URDF limits, 5deg..85deg.
LIMITS = JointLimits(
    pan_min=-math.radians(150.0),   # -2.618 rad
    pan_max=math.radians(150.0),    # +2.618 rad
    tilt_min=math.radians(5.0),     # 0.0873 rad
    tilt_max=math.radians(85.0),    # 1.4835 rad
)

# FACT: angle limits enforced by the official M5Stack StackChan (K151) firmware,
# m5stack/StackChan 0ba4c6b, firmware/main/hal/hal_servo.cpp: yaw +/-128.0 deg,
# pitch 3.0..87.0 deg. These are software limits, not the mechanical range. (The
# product page recommends 5..85 deg; the Arduino BSP allows 0..90 deg.)
M5STACK_LIMITS = JointLimits(
    pan_min=-math.radians(128.0),
    pan_max=math.radians(128.0),
    tilt_min=math.radians(3.0),
    tilt_max=math.radians(87.0),
)

# A safe neutral tilt (mid-range) for initialisation; pan neutral is 0.
TILT_NEUTRAL = 0.5 * (LIMITS.tilt_min + LIMITS.tilt_max)


# --------------------------------------------------------------------------- #
# Mass (report section 3.1 facts + CAD-derived distribution)
# --------------------------------------------------------------------------- #
# FACTS from the report:
TOTAL_MASS_STANDARD_KG = 0.1872   # standard model (CoreS3), official
TOTAL_MASS_RT_KG = 0.145          # RT version, official
HEAD_MODULE_MASS_KG = 0.0727      # M5Stack CoreS3 (DinBase set) alone

# ESTIMATE: per-link mass distribution from the rostack-chan CAD model
# (fusion2urdf-derived). The report's exact per-part masses are "unknown", so we
# reuse this distribution and rescale it to match the official total mass.
# Link order: base/feet, pan bracket, head (shell + electronics).
_CAD_LINK_MASS_KG = {
    "base": 0.0791,
    "pan": 0.0984,
    "head": 0.1385,
}
_CAD_TOTAL_KG = sum(_CAD_LINK_MASS_KG.values())  # ~0.3160 kg


@dataclass(frozen=True)
class MassProfile:
    """Per-link masses (kg) and joint limits of one robot configuration.

    Inertia is computed from mesh geometry by MuJoCo. ``m5stack_motion`` selects
    the official firmware's motion (:mod:`stackchan_sim.m5stack_motion`).
    """

    name: str
    base: float
    pan: float
    head: float
    limits: JointLimits = LIMITS
    m5stack_motion: bool = False

    @property
    def total(self) -> float:
        return self.base + self.pan + self.head

    @property
    def head_fraction(self) -> float:
        return self.head / self.total


def _scaled_profile(name: str, total_kg: float, **extra) -> MassProfile:
    s = total_kg / _CAD_TOTAL_KG
    return MassProfile(
        name=name,
        base=_CAD_LINK_MASS_KG["base"] * s,
        pan=_CAD_LINK_MASS_KG["pan"] * s,
        head=_CAD_LINK_MASS_KG["head"] * s,
        **extra,
    )


MASS_PROFILES: dict[str, MassProfile] = {
    # Authoritative: official 187.2 g total, CAD-derived distribution.
    "report": _scaled_profile("report", TOTAL_MASS_STANDARD_KG),
    # Official M5Stack product (K151). FACT: 187.2 g total (docs.m5stack.com/en/
    # StackChan). The per-link split and the meshes are still the rostack-chan
    # estimate, not the product's own geometry.
    "m5stack": _scaled_profile(
        "M5Stack 製品版",
        TOTAL_MASS_STANDARD_KG,
        limits=M5STACK_LIMITS,
        m5stack_motion=True,
    ),
    # RT version: official 145 g total.
    "rt": _scaled_profile("rt", TOTAL_MASS_RT_KG),
    # Raw CAD masses as measured in rostack-chan (~316 g total).
    "cad": MassProfile("cad", **_CAD_LINK_MASS_KG),
}

DEFAULT_PROFILE = "report"


# --------------------------------------------------------------------------- #
# Kinematics (rostack-chan URDF, scaled mm -> m)
# --------------------------------------------------------------------------- #
# The report flags these as "unknown" from primary sources; values come from the
# rostack-chan URDF (CAD-derived). Quaternions (w,x,y,z) were computed from the
# URDF joint rpy values (extrinsic xyz, i.e. R = Rz*Ry*Rx).
MESH_SCALE = 0.001  # STL files are in millimetres


@dataclass(frozen=True)
class LinkKinematics:
    body_pos: tuple[float, float, float]
    body_quat: tuple[float, float, float, float]  # (w, x, y, z)
    joint_axis: tuple[float, float, float]
    geom_pos: tuple[float, float, float]
    mesh: str


KINEMATICS: dict[str, LinkKinematics] = {
    # Pan link: rpy (0,0,-pi/2) about parent.
    "pan": LinkKinematics(
        body_pos=(0.0, 0.0, -0.005),
        body_quat=(0.707107, 0.0, 0.0, -0.707107),
        joint_axis=(0.0, 0.0, -1.0),
        geom_pos=(0.0, 0.0, 0.019),
        mesh="bracket_SCS0009_marged.stl",
    ),
    # Tilt link: rpy (-pi/2, pi, 0) about pan link.
    "tilt": LinkKinematics(
        body_pos=(0.0, -0.005, 0.045),
        body_quat=(0.0, 0.0, 0.707107, 0.707107),
        joint_axis=(-1.0, 0.0, 0.0),
        geom_pos=(0.0, 0.0, -0.003),
        mesh="stackchan_shell.stl",
    ),
}

BASE_MESH = "feet_SCS0009.stl"
BASE_GEOM_POS = (0.0, 0.0, 0.0)
