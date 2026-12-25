"""Mesh-derived mass properties, checked against an independent integration."""

import mujoco
import numpy as np
import pytest

from stackchan_sim import model, params
from stackchan_sim.robot import StackchanRobot

_STL_TRIANGLE = np.dtype([("normal", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])


def _solid_properties(parts: tuple[params.Part, ...], mass: float):
    """Centre of mass and inertia tensor of a uniform solid made of several STLs."""
    placed = []
    for part in parts:
        raw = (model._MESHES_DIR / part.mesh).read_bytes()
        count = int.from_bytes(raw[80:84], "little")
        tri = np.frombuffer(raw, _STL_TRIANGLE, count, offset=84)["v"].astype(float)
        rot = np.zeros(9)
        mujoco.mju_quat2Mat(rot, part.quat)
        placed.append(tri * params.MESH_SCALE @ rot.reshape(3, 3).T + part.pos)
    tri = np.concatenate(placed)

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


@pytest.mark.parametrize("body", ["base", "pan_link", "head"])
@pytest.mark.parametrize("profile", ["report", "m5stack"])
def test_link_inertia_is_uniform_solid(profile, body):
    shape = params.MASS_PROFILES[profile].shape
    parts = {"base": shape.base, "pan_link": shape.pan.parts, "head": shape.tilt.parts}
    m = StackchanRobot(profile).model
    bid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, body)
    com, tensor = _solid_properties(parts[body], m.body_mass[bid])

    np.testing.assert_allclose(m.body_ipos[bid], com, atol=1e-6)

    rot = np.zeros(9)
    mujoco.mju_quat2Mat(rot, m.body_iquat[bid])
    rot = rot.reshape(3, 3)
    actual = rot @ np.diag(m.body_inertia[bid]) @ rot.T
    np.testing.assert_allclose(actual, tensor, atol=1e-4 * np.abs(tensor).max())


def _mesh_vertices(robot: StackchanRobot, body: str) -> np.ndarray:
    """World positions (mm) of the vertices of a body's meshes."""
    m, d = robot.model, robot.data
    bid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, body)
    vertices = []
    for geom in np.flatnonzero(m.geom_bodyid == bid):
        mesh = m.geom_dataid[geom]
        start = m.mesh_vertadr[mesh]
        v = m.mesh_vert[start : start + m.mesh_vertnum[mesh]]
        vertices.append(v @ d.geom_xmat[geom].reshape(3, 3).T + d.geom_xpos[geom])
    return np.concatenate(vertices) * 1000


def test_product_parts_are_assembled_to_the_official_size():
    robot = StackchanRobot("m5stack")
    robot.reset(0.0, 0.0)
    head = _mesh_vertices(robot, "head")
    size = np.ptp(head, axis=0)
    base = _mesh_vertices(robot, "base")
    # Official size: 61.5 (depth) x 54.0 (width) mm; see params for the height.
    np.testing.assert_allclose(size[:2], (61.5, 54.0), atol=0.05)
    assert base[:, 2].min() == pytest.approx(0.0, abs=0.01)
    # The display is on the front, which faces world +x.
    screen = params.K151_SHAPE.screen.pos[2] * 1000
    assert head[:, 0].max() == pytest.approx(screen, abs=0.05)


def test_committed_snapshot_is_up_to_date(tmp_path):
    fresh = model.write_model(tmp_path / "stackchan.xml").read_text(encoding="utf-8")
    snapshot = model._MESHES_DIR.parent / "stackchan.xml"
    assert snapshot.read_text(encoding="utf-8") == fresh
