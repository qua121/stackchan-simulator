"""Build the Stack-chan MJCF model from :mod:`stackchan_sim.params`.

The kinematic skeleton (link transforms, joint axes, meshes) comes from the shape of
the profile (the rostack-chan CAD model, or the official product's); masses, joint ranges, and actuator force limits are
overridden with the report-derived values. Link inertia is left to MuJoCo's
``inertiafromgeom`` with exact mesh integration so that each link's centre of mass and inertia tensor are
integrated from the actual mesh volume (the report's uniform-density-solid
method).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from . import params

# Repo-relative location of the mesh directory.
_MESHES_DIR = (Path(__file__).resolve().parents[2] / "models" / "stackchan" / "meshes")


_STL_TRIANGLE = np.dtype([("normal", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])


def mesh_volume(name: str) -> float:
    """Volume enclosed by a mesh file, in the file's units (mm^3)."""
    raw = (_MESHES_DIR / name).read_bytes()
    count = int.from_bytes(raw[80:84], "little")
    triangles = np.frombuffer(raw, _STL_TRIANGLE, count, offset=84)["v"]
    return float(np.linalg.det(triangles.astype(float)).sum() / 6)


def _names(link: str, count: int) -> list[str]:
    return [link] + [f"{link}_{i}" for i in range(1, count)]


def _mesh_assets(link: str, parts: tuple[params.Part, ...]) -> str:
    scale = _fmt((params.MESH_SCALE,) * 3)
    return "\n".join(
        f'    <mesh name="{name}" file="{part.mesh}" scale="{scale}"/>'
        for name, part in zip(_names(link, len(parts)), parts)
    )


def _geoms(
    link: str, geom: str, parts: tuple[params.Part, ...], mass: float, indent: int
) -> str:
    """The parts of a link; its mass is spread over them by volume."""
    volumes = [mesh_volume(part.mesh) for part in parts] if len(parts) > 1 else [1.0]
    return "\n".join(
        " " * indent
        + f'<geom name="{geom_name}" type="mesh" mesh="{mesh}" pos="{_fmt(part.pos)}" '
        f'quat="{_fmt(part.quat)}" mass="{mass * volume / sum(volumes):.6g}" '
        'material="shell"/>'
        for geom_name, mesh, part, volume in zip(
            _names(geom, len(parts)), _names(link, len(parts)), parts, volumes
        )
    )


def _fmt(values) -> str:
    return " ".join(f"{v:.6g}" for v in values)


def build_mjcf(
    profile: str = params.DEFAULT_PROFILE,
    servo: str = params.DEFAULT_SERVO,
    meshdir: str | Path | None = None,
    *,
    kp: float = 3.0,
    kv: float = 0.05,
) -> str:
    """Return the MJCF XML text for the requested mass profile and servo.

    Parameters
    ----------
    profile : key into :data:`params.MASS_PROFILES` (default ``"report"``).
    servo : key into :data:`params.SERVOS` (default ``"SCS0009"``).
    meshdir : directory holding the STL files. Defaults to the repo's
        ``models/stackchan/meshes`` (absolute), so the model loads regardless of
        the current working directory.
    kp : position-actuator stiffness (P gain) for the built-in actuators.
    kv : position-actuator damping (D gain).
    """
    mp = params.MASS_PROFILES[profile]
    sv = params.SERVOS[servo]
    md = Path(meshdir) if meshdir is not None else _MESHES_DIR

    shape = mp.shape
    pan, tilt = shape.pan, shape.tilt
    lim = mp.limits
    force = sv.stall_torque_Nm

    return f"""<mujoco model="stackchan-{profile}-{servo}">
  <compiler angle="radian" meshdir="{md.as_posix()}" autolimits="true"
            inertiafromgeom="true"/>
  <option gravity="0 0 -9.80665" integrator="implicitfast"/>

  <default>
    <!-- "exact" integrates the solid volume. The default ("legacy") overcounts
         concave meshes, which misplaces the centre of mass of the hollow head. -->
    <mesh inertia="exact"/>
    <joint damping="0.02" armature="0.001"/>
    <!-- Robot meshes are visual/inertial only (contype=0). MuJoCo collides
         meshes as convex hulls, so the concave head shell spuriously overlaps
         the base/floor. The report's joint limits already encode self-collision
         avoidance, so range-of-motion safety is enforced there, not by contact. -->
    <geom contype="0" conaffinity="0" friction="1 0.05 0.001"/>
  </default>

  <asset>
{_mesh_assets("base", shape.base)}
{_mesh_assets("pan", pan.parts)}
{_mesh_assets("tilt", tilt.parts)}
    <texture name="grid" type="2d" builtin="checker" rgb1="0.2 0.3 0.4"
             rgb2="0.1 0.15 0.2" width="300" height="300"/>
    <material name="grid" texture="grid" texrepeat="8 8" reflectance="0.1"/>
    <material name="shell" rgba="0.85 0.85 0.88 1"/>
  </asset>

  <worldbody>
    <light pos="0 0 1.2" dir="0 0 -1" diffuse="0.8 0.8 0.8"/>
    <geom name="floor" type="plane" size="0 0 0.05" material="grid"
          contype="1" conaffinity="1"/>

    <body name="base" pos="0 0 0">
{_geoms("base", "base_geom", shape.base, mp.base, 6)}

      <body name="pan_link" pos="{_fmt(pan.body_pos)}" quat="{_fmt(pan.body_quat)}">
        <joint name="pan" type="hinge" axis="{_fmt(pan.joint_axis)}"
               range="{lim.pan_min:.6g} {lim.pan_max:.6g}"/>
{_geoms("pan", "pan_geom", pan.parts, mp.pan, 8)}

        <body name="head" pos="{_fmt(tilt.body_pos)}" quat="{_fmt(tilt.body_quat)}">
          <joint name="tilt" type="hinge" axis="{_fmt(tilt.joint_axis)}"
                 range="{lim.tilt_min:.6g} {lim.tilt_max:.6g}"/>
{_geoms("tilt", "head_geom", tilt.parts, mp.head, 10)}
          <!-- Frame marking the head's gaze direction (forward = +x of this site). -->
          <site name="gaze" pos="0 0 0" size="0.005"/>
        </body>
      </body>
    </body>
  </worldbody>

  <actuator>
    <position name="pan_act"  joint="pan"  kp="{kp:.6g}" kv="{kv:.6g}"
              ctrlrange="{lim.pan_min:.6g} {lim.pan_max:.6g}"
              forcerange="{-force:.6g} {force:.6g}"/>
    <position name="tilt_act" joint="tilt" kp="{kp:.6g}" kv="{kv:.6g}"
              ctrlrange="{lim.tilt_min:.6g} {lim.tilt_max:.6g}"
              forcerange="{-force:.6g} {force:.6g}"/>
  </actuator>
</mujoco>
"""


def write_model(
    path: str | Path,
    profile: str = params.DEFAULT_PROFILE,
    servo: str = params.DEFAULT_SERVO,
    **kwargs,
) -> Path:
    """Write an MJCF file to ``path`` using a mesh path relative to that file.

    The committed ``models/stackchan/stackchan.xml`` uses ``meshdir="meshes"`` so
    it can be opened directly (e.g. ``python -m mujoco.viewer``).
    """
    path = Path(path)
    xml = build_mjcf(profile, servo, meshdir="meshes", **kwargs)
    path.write_text(xml, encoding="utf-8")
    return path
