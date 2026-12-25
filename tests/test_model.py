"""Mesh-derived mass properties, checked against an independent integration."""

import mujoco
import numpy as np
import pytest

from stackchan_sim import model, params
from stackchan_sim.robot import StackchanRobot

_STL_TRIANGLE = np.dtype([("normal", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])


def _solid_properties(mesh_file: str, mass: float):
    """Centre of mass and inertia tensor of a uniform solid bounded by an STL."""
    raw = (model._MESHES_DIR / mesh_file).read_bytes()
    count = int.from_bytes(raw[80:84], "little")
    tri = np.frombuffer(raw, _STL_TRIANGLE, count, offset=84)["v"].astype(float)
    tri = tri * params.MESH_SCALE

    # Signed tetrahedra from the origin: concave regions cancel out.
    vol = np.linalg.det(tri) / 6
    total = vol.sum()
    com = (vol[:, None] * tri.sum(axis=1)).sum(axis=0) / (4 * total)
    s = tri.sum(axis=1)
    second = (
        np.einsum("i,ija,ijb->ab", vol, tri, tri) + np.einsum("i,ia,ib->ab", vol, s, s)
    ) / 20
    cov = mass * (second / total - np.outer(com, com))
    return com, np.trace(cov) * np.eye(3) - cov


@pytest.mark.parametrize(
    "body, mesh_file, geom_pos",
    [
        ("base", params.BASE_MESH, params.BASE_GEOM_POS),
        ("pan_link", params.KINEMATICS["pan"].mesh, params.KINEMATICS["pan"].geom_pos),
        ("head", params.KINEMATICS["tilt"].mesh, params.KINEMATICS["tilt"].geom_pos),
    ],
)
def test_link_inertia_is_uniform_solid(body, mesh_file, geom_pos):
    m = StackchanRobot().model
    bid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, body)
    com, tensor = _solid_properties(mesh_file, m.body_mass[bid])

    np.testing.assert_allclose(m.body_ipos[bid], com + geom_pos, atol=1e-6)

    rot = np.zeros(9)
    mujoco.mju_quat2Mat(rot, m.body_iquat[bid])
    rot = rot.reshape(3, 3)
    actual = rot @ np.diag(m.body_inertia[bid]) @ rot.T
    np.testing.assert_allclose(actual, tensor, atol=1e-4 * np.abs(tensor).max())
