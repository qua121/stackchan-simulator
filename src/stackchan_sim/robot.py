"""High-level wrapper around the MuJoCo Stack-chan model."""

from __future__ import annotations

import numpy as np
import mujoco

from . import model, params


class StackchanRobot:
    """Loads the MJCF model and exposes the 2-DOF (pan, tilt) head.

    The base link is fixed to the world; only the pan and tilt joints move.
    Joint zero for pan looks along world +x; the gaze direction is the head's
    local +z axis (see :mod:`stackchan_sim.ik`).
    """

    def __init__(
        self,
        profile: str = params.DEFAULT_PROFILE,
        servo: str = params.DEFAULT_SERVO,
        *,
        kp: float = 3.0,
        kv: float = 0.05,
    ):
        self.profile = profile
        self.servo_spec = params.SERVOS[servo]
        self.limits = params.MASS_PROFILES[profile].limits
        xml = model.build_mjcf(profile, servo, kp=kp, kv=kv)
        self.model = mujoco.MjModel.from_xml_string(xml)
        self.data = mujoco.MjData(self.model)

        self.pan_jid = self._jid("pan")
        self.tilt_jid = self._jid("tilt")
        self.pan_qadr = self.model.jnt_qposadr[self.pan_jid]
        self.tilt_qadr = self.model.jnt_qposadr[self.tilt_jid]
        self.pan_aid = self._aid("pan_act")
        self.tilt_aid = self._aid("tilt_act")
        self.head_bid = mujoco.mj_name2id(
            self.model, mujoco.mjtObj.mjOBJ_BODY, "head"
        )
        self.gaze_sid = mujoco.mj_name2id(
            self.model, mujoco.mjtObj.mjOBJ_SITE, "gaze"
        )
        self.reset()

    # -- id helpers -------------------------------------------------------- #
    def _jid(self, name: str) -> int:
        return mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_JOINT, name)

    def _aid(self, name: str) -> int:
        return mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_ACTUATOR, name)

    # -- state ------------------------------------------------------------- #
    def reset(self, pan: float = 0.0, tilt: float | None = None) -> None:
        mujoco.mj_resetData(self.model, self.data)
        if tilt is None:
            tilt = params.TILT_NEUTRAL
        self.data.qpos[self.pan_qadr] = pan
        self.data.qpos[self.tilt_qadr] = tilt
        self.data.ctrl[self.pan_aid] = pan
        self.data.ctrl[self.tilt_aid] = tilt
        mujoco.mj_forward(self.model, self.data)

    @property
    def dt(self) -> float:
        return self.model.opt.timestep

    @property
    def pan(self) -> float:
        return float(self.data.qpos[self.pan_qadr])

    @property
    def tilt(self) -> float:
        return float(self.data.qpos[self.tilt_qadr])

    @property
    def qvel(self) -> tuple[float, float]:
        return (
            float(self.data.qvel[self.model.jnt_dofadr[self.pan_jid]]),
            float(self.data.qvel[self.model.jnt_dofadr[self.tilt_jid]]),
        )

    @property
    def joint_torque(self) -> tuple[float, float]:
        """Actuator torque actually applied (after force-limit clamping), N*m."""
        return (
            float(self.data.actuator_force[self.pan_aid]),
            float(self.data.actuator_force[self.tilt_aid]),
        )

    def head_pivot(self) -> np.ndarray:
        """World position of the head/tilt pivot (gaze ray origin)."""
        return self.data.site_xpos[self.gaze_sid].copy()

    def gaze_direction(self) -> np.ndarray:
        """World unit vector the head is looking along (head local +z)."""
        return self.data.site_xmat[self.gaze_sid].reshape(3, 3)[:, 2].copy()

    # -- control ----------------------------------------------------------- #
    def set_target(self, pan: float, tilt: float) -> None:
        self.data.ctrl[self.pan_aid] = pan
        self.data.ctrl[self.tilt_aid] = tilt

    def place(self, pan: float | None, tilt: float | None) -> None:
        """Put the joints at these angles and stop them there; None leaves one alone."""
        for angle, joint, address in (
            (pan, self.pan_jid, self.pan_qadr), (tilt, self.tilt_jid, self.tilt_qadr)
        ):
            if angle is not None:
                self.data.qpos[address] = angle
                self.data.qvel[self.model.jnt_dofadr[joint]] = 0.0

    def free_pan(self) -> None:
        """Let the pan joint turn on and on, beyond its range."""
        self.model.jnt_limited[self.pan_jid] = 0
        self.model.actuator_ctrllimited[self.pan_aid] = 0

    def unwind_pan(self) -> float:
        """Count whole turns off the pan angle; returns by how much it changed (rad)."""
        change = -2 * np.pi * round(self.pan / (2 * np.pi))
        self.data.qpos[self.pan_qadr] += change
        self.data.ctrl[self.pan_aid] += change
        return change

    def step(self, n: int = 1) -> None:
        for _ in range(n):
            mujoco.mj_step(self.model, self.data)
