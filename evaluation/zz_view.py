import sys, time, mujoco.viewer
sys.path.insert(0, "src")
from stackchan_sim import sim
from stackchan_sim.robot import StackchanRobot
r = StackchanRobot(); real = mujoco.viewer.launch_passive
class V:
    def __init__(s, *a): s.v = real(*a); s.n = 0
    def __enter__(s): s.t = time.perf_counter(); return s
    def __exit__(s, *a): print("viewer speed", r.data.time / s.e, "fps", s.n / s.e, flush=True); s.v.close()
    def is_running(s): s.e = time.perf_counter() - s.t; return s.e < 8
    def sync(s): s.n += 1; s.v.sync()
mujoco.viewer.launch_passive = V
sim.launch_viewer(r, lambda *_: None)
