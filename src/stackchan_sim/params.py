"""Physical parameters for the Stack-chan dynamics simulator.

Single source of truth, anchored on
``reference/stackchan_physics_param_identification_report.md`` (the report).

Two kinds of data are kept deliberately separate, mirroring the report:

* **Facts** taken from primary sources (servo catalog specs, official total
  mass, joint range of motion).
* **Estimates** required to build a runnable model (per-link mass split, link
  geometry). Estimates reuse the ``Ar-Ray-code/rostack-chan`` CAD model, which
  the report (section 4.2) recommends as the reusable skeleton. Only the shape of
  the official M5Stack product comes from M5Stack's own files (``K151_SHAPE``).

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
# Shape and kinematics
# --------------------------------------------------------------------------- #
MESH_SCALE = 0.001  # STL files are in millimetres

Vec3 = tuple[float, float, float]
Quat = tuple[float, float, float, float]  # (w, x, y, z)
_NO_TURN: Quat = (1.0, 0.0, 0.0, 0.0)


@dataclass(frozen=True)
class Part:
    """One mesh and its pose in the frame of the link that it belongs to."""

    mesh: str
    pos: Vec3 = (0.0, 0.0, 0.0)
    quat: Quat = _NO_TURN


@dataclass(frozen=True)
class LinkKinematics:
    body_pos: Vec3
    body_quat: Quat
    joint_axis: Vec3
    parts: tuple[Part, ...]


@dataclass(frozen=True)
class Screen:
    """The display, facing the head's +z; sizes are (width, height)."""

    pos: Vec3  # centre
    size: tuple[float, float]
    glass: float  # side of the square cover glass around it


@dataclass(frozen=True)
class LightBar:
    """A row of LEDs along the head's z axis."""

    pos: Vec3  # centre
    length: float


@dataclass(frozen=True)
class RobotShape:
    """Meshes and joints. A link's mass is spread over its parts by volume.

    Without ``screen``, the dashboard puts the face on the front of the head mesh.
    """

    base: tuple[Part, ...]
    pan: LinkKinematics
    tilt: LinkKinematics
    screen: Screen | None = None
    light_bars: tuple[LightBar, ...] = ()  # left, right


# Orientation of the link frames, common to all shapes: at pan 0 the head looks
# along world +x, and its own axes are x = left, y = up, z = forward. From the
# rostack-chan URDF joint rpy values (extrinsic xyz, i.e. R = Rz*Ry*Rx).
_PAN_QUAT: Quat = (0.707107, 0.0, 0.0, -0.707107)  # rpy (0, 0, -pi/2)
_PAN_AXIS: Vec3 = (0.0, 0.0, -1.0)
_TILT_QUAT: Quat = (0.0, 0.0, 0.707107, 0.707107)  # rpy (-pi/2, pi, 0)
_TILT_AXIS: Vec3 = (-1.0, 0.0, 0.0)

# rostack-chan. The report flags the kinematics as "unknown" from primary sources;
# values come from the rostack-chan URDF (CAD-derived).
ROSTACK_SHAPE = RobotShape(
    base=(Part("feet_SCS0009.stl"),),
    pan=LinkKinematics(
        body_pos=(0.0, 0.0, -0.005),
        body_quat=_PAN_QUAT,
        joint_axis=_PAN_AXIS,
        parts=(Part("bracket_SCS0009_marged.stl", pos=(0.0, 0.0, 0.019)),),
    ),
    tilt=LinkKinematics(
        body_pos=(0.0, -0.005, 0.045),
        body_quat=_TILT_QUAT,
        joint_axis=_TILT_AXIS,
        parts=(Part("stackchan_shell.stl", pos=(0.0, 0.0, -0.003)),),
    ),
)


# Official M5Stack product (K151), from the STL files that M5Stack publishes:
# m5stack/M5_Hardware 474c5e4, Products/K151_StackChan/Structures and
# Products/K128_CoreS3/Structures.
#
# Each file has its own origin, and no assembly drawing gives dimensions, so the
# offsets below are DERIVED from features that mate, measured in the files:
#   base cover    4 screw holes on the base's 4 screw posts
#   servo body    round recess (r 22.3) over the base's round rim (r 21.8)
#   covers        2 screw holes each on those of the servo body
#   main body     its 2 bosses (r 1.8) in the dimples (r 1.9) of the servo arm and
#                 the bearing fixture, whose shaft holes are the tilt axis
#   CoreS3        flat back on the main body's front edge
#   light bars    tip in the slits of the main body
# Check: this gives the official 54.0 mm width and 61.5 mm depth, but a height of
# 69.1 mm where the official figure is 70.5 mm (the difference is unexplained).
# ASSUMED: at pan 0 the longer side of the base points forward.
#
# Offsets are in mm, in a frame with x = left, y = back, z = up, whose origin is
# where the pan and tilt axes cross (they do, to within 0.01 mm).
_K151_AXIS_HEIGHT_MM = 42.09  # above the underside of the base cover


def _quat_mul(a: Quat, b: Quat) -> Quat:
    (aw, ax, ay, az), (bw, bx, by, bz) = a, b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def _k151_parts(to_link: Quat, *parts: Part, up_mm: float = 0.0) -> tuple[Part, ...]:
    """Turn parts from the frame above into a link's frame."""
    w, x, y, z = to_link
    placed = []
    for part in parts:
        pos = _quat_mul(
            _quat_mul(to_link, (0.0, *(v * MESH_SCALE for v in part.pos))),
            (w, -x, -y, -z),
        )
        pos = (pos[1], pos[2], pos[3] + up_mm * MESH_SCALE)
        placed.append(Part(part.mesh, pos, _quat_mul(to_link, part.quat)))
    return tuple(placed)


_R = math.sqrt(0.5)
_COS, _SIN = math.cos(math.pi / 8), math.sin(math.pi / 8)

K151_SHAPE = RobotShape(
    base=_k151_parts(
        (_R, 0.0, 0.0, _R),
        Part("StackChan-Base.stl", (-106.73, 320.56, -9.3)),
        Part("StackChan-BaseCover.stl", (0.0, -17.87, 0.7)),
        up_mm=_K151_AXIS_HEIGHT_MM,
    ),
    pan=LinkKinematics(
        body_pos=(0.0, 0.0, _K151_AXIS_HEIGHT_MM * MESH_SCALE),
        body_quat=_PAN_QUAT,
        joint_axis=_PAN_AXIS,
        parts=_k151_parts(
            (0.0, 0.0, 0.0, 1.0),
            Part("StackChan-ServoBody.stl", (-229.73, 320.56, -9.3)),
            Part("StackChan-ServoCover.stl", (-229.73, 320.56, -21.3)),
            Part("StackChan-ServoSideCover.stl", (-229.73, 320.56, -9.3)),
        ),
    ),
    tilt=LinkKinematics(
        body_pos=(0.0, 0.0, 0.0),
        body_quat=_TILT_QUAT,
        joint_axis=_TILT_AXIS,
        parts=_k151_parts(
            (_R, -_R, 0.0, 0.0),
            Part("StackChan-MainBody.stl", (-475.73, 333.61, -9.3)),
            Part("CoreS3-Frame.stl", (-248.39, -39.9, 0.0), (0.0, 1.0, 0.0, 0.0)),
            Part(
                "StackChan-ServoArm.stl", (352.33, 443.61, 9.3), (0.0, 0.0, 1.0, 0.0)
            ),
            Part("StackChan-BearingFixture.stl", (-352.33, 443.61, -9.3)),
            Part(
                "StackChan-LightGuideBar-A.stl",
                (-25.64, 1.5, 25.64),
                (_COS, 0.0, _SIN, 0.0),
            ),
            Part(
                "StackChan-LightGuideBar-B.stl",
                (25.64, 1.3, 25.64),
                (0.0, -_SIN, 0.0, _COS),
            ),
        ),
    ),
    # FACT: 2.0 inch, 320x240 (docs.m5stack.com/en/core/CoreS3), so 40.64 x 30.48 mm.
    # DERIVED from the STL files: the front face of the CoreS3 frame and its 51 mm
    # opening. ASSUMED: the glass fills the opening, with the display in its middle.
    screen=Screen(pos=(0.0, 0.0, 0.0332), size=(0.04064, 0.03048), glass=0.051),
    # DERIVED from the STL files: the visible tips of the light bars.
    light_bars=(
        LightBar(pos=(0.0255, 0.0255, -0.0014), length=0.0293),
        LightBar(pos=(-0.0255, 0.0255, -0.0014), length=0.0293),
    ),
)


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
    """Per-link masses (kg), shape and joint limits of one robot configuration.

    Inertia is computed from mesh geometry by MuJoCo. ``m5stack_motion`` selects
    the official firmware's motion (:mod:`stackchan_sim.m5stack_motion`).
    """

    name: str
    base: float
    pan: float
    head: float
    limits: JointLimits = LIMITS
    m5stack_motion: bool = False
    shape: RobotShape = ROSTACK_SHAPE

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
    # StackChan). The per-link split is still the rostack-chan estimate.
    "m5stack": _scaled_profile(
        "M5Stack 製品版",
        TOTAL_MASS_STANDARD_KG,
        limits=M5STACK_LIMITS,
        m5stack_motion=True,
        shape=K151_SHAPE,
    ),
    # RT version: official 145 g total.
    "rt": _scaled_profile("rt", TOTAL_MASS_RT_KG),
    # Raw CAD masses as measured in rostack-chan (~316 g total).
    "cad": MassProfile("cad", **_CAD_LINK_MASS_KG),
}

DEFAULT_PROFILE = "report"
